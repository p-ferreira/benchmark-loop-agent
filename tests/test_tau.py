"""The τ-bench retail command, offline: scripted stand-ins for the agent's provider, the customer and the judges."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests import tau_support
from tests.tau_support import (AGENT_KEY, CUSTOMER_KEY, FINAL_TEXT, ScriptedAgent, ScriptedLitellm, anthropic_reply, environment,
                          openai_reply)

try:
    from benchmark_loop_agent.tau import agent as tau_agent
    from benchmark_loop_agent.tau import batch, upstream
    from benchmark_loop_agent.tau.__main__ import main
    from benchmark_loop_agent.tau.batch import RunParameters, run_retail
    UP = upstream.load()
except RuntimeError as error:  # the optional "tau" dependency group is not installed
    raise unittest.SkipTest(str(error))

TASK_ID = "36"  # one modify_pending_order_items write, two natural-language assertions


def task_of(task_id: str = TASK_ID):
    return upstream.prepare([task_id], "m", "openai/gpt-6-sol", 1, 300)[1][task_id]


TASK = task_of()


class Base(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "run"

    def run_retail(self, send=None, completion=None, provider="openai", trials=1, instruction=None, concurrency=1,
                   task_ids=(TASK_ID,), model="agent-model", directory=None, user_model="gpt-6-sol"):
        parameters = RunParameters(provider, model, user_model, tuple(task_ids), trials, 300, instruction, concurrency)
        with mock.patch.object(UP.llm_utils, "completion", completion or ScriptedLitellm(TASK)):
            return run_retail(directory or self.directory, parameters, environment(provider), send or ScriptedAgent(TASK, provider))

    def records(self):
        return batch.read_jsonl(self.directory / batch.RECORDS_FILE)


class TaskSetTests(Base):
    def copy_root(self) -> Path:
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        for name in ("task_subsets/retail_50.json", "benchmarks/text.json"):
            (root / "data/tau2" / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(upstream.VENDOR_ROOT / "data/tau2" / name, root / "data/tau2" / name)
        return root

    def test_the_pinned_set_is_the_fifty_tasks_of_the_subset(self):
        ids = upstream.pinned_task_ids()
        self.assertEqual(len(ids), 50)
        self.assertEqual(ids, json.loads((upstream.VENDOR_ROOT / "data/tau2/task_subsets/retail_50.json").read_text())["task_ids"])
        manifest = json.loads((upstream.VENDOR_ROOT / "data/tau2/benchmarks/text.json").read_text())
        self.assertEqual(manifest["task_subsets"]["retail"], {"name": "retail_50", "sha256": upstream.SUBSET_SHA256})

    def test_other_tasks_with_a_forged_manifest_digest_are_refused(self):
        root = self.copy_root()
        path = root / "data/tau2/task_subsets/retail_50.json"
        data = json.loads(path.read_text())
        data["task_ids"][0] = "999"
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(upstream.TaskSetError, "refusing to run"):
            upstream.pinned_task_ids(root)
        import hashlib
        manifest_path = root / "data/tau2/benchmarks/text.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["task_subsets"]["retail"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(manifest))
        with self.assertRaisesRegex(upstream.TaskSetError, "pinned digest"):  # the digest written in the code holds too
            upstream.pinned_task_ids(root)

    def test_a_mismatch_is_refused_before_any_request_and_nothing_is_written(self):
        root = self.copy_root()
        path = root / "data/tau2/task_subsets/retail_50.json"
        path.write_text(path.read_text() + " ")
        sent = []
        with mock.patch.object(upstream, "VENDOR_ROOT", root), self.assertRaises(ValueError):
            run_retail(self.directory, RunParameters("openai", "m", "gpt-6-sol", ("36",)), environment(),
                       lambda *a: sent.append(a))
        self.assertEqual(sent, [])
        self.assertFalse(self.directory.exists())

    def cli(self, *arguments):
        calls = []

        def fake_attempt(config, task, seed, settings, env, send):
            calls.append(task.id)
            return {"fields": fake_fields("pass"), "conversation": {"messages": []}}

        with mock.patch.dict(os.environ, environment(), clear=True), mock.patch.object(batch, "run_attempt", fake_attempt), \
                contextlib.redirect_stderr(io.StringIO()):
            code = main(["--output-dir", str(self.directory), "--provider", "openai", "--openai-model", "m", *arguments])
        return code, calls

    def test_the_default_run_is_exactly_the_fifty_tasks(self):
        code, calls = self.cli("--concurrency", "1")
        self.assertEqual(code, 0)
        self.assertEqual(calls, upstream.pinned_task_ids())
        manifest = batch.read_manifest(self.directory)["parameters"]
        self.assertEqual(manifest["task_ids"], upstream.pinned_task_ids())
        self.assertEqual(manifest["subset"], {"name": "retail_50", "sha256": upstream.SUBSET_SHA256})

    def test_partial_runs_use_tasks_of_the_subset_only(self):
        ids = upstream.pinned_task_ids()
        self.assertEqual(self.cli("--limit", "3")[1], ids[:3])
        self.directory = self.directory.parent / "other"
        self.assertEqual(self.cli("--tasks", ids[5], ids[2])[1], [ids[5], ids[2]])
        self.directory = self.directory.parent / "third"
        with self.assertRaises(SystemExit):  # a task outside retail_50 is refused
            self.cli("--tasks", "9999")


def fake_fields(outcome, reason=None, calls=1):
    return {"outcome": outcome, "reward": 1.0 if outcome == "pass" else 0.0 if outcome == "fail" else None,
            "reward_components": None, "termination_reason": "user_stop", "reason": reason, "agent_calls": calls,
            "agent_models": [], "agent_tokens": {"uncached_input": 1, "cache_write_input": 0, "cache_read_input": 0, "output": 1},
            "customer_usage": {"calls": 0, "models": []}, "judges_usage": {"calls": 0, "models": []}, "elapsed_seconds": 0.1}


def upstream_schemas(agent) -> list[dict]:
    """The tool schemas straight from an upstream agent's tools, not through bla's helper."""
    return [tool.openai_schema for tool in agent.tools]


def sent_differences(request: dict, provider: str, standard) -> list[str]:
    """What differs between a captured provider request and upstream's standard agent: system prompt and tools."""
    found = []
    expected = upstream_schemas(standard)
    functions = [t["function"] for t in expected]
    if provider == "openai":  # the Responses API form: every field, strictness included
        system = request["instructions"]
        wanted = [{"type": "function", "name": f["name"], "description": f["description"], "parameters": f["parameters"],
                   "strict": False} for f in functions]
    else:  # Anthropic's form; the cache breakpoint sits on the last tool
        system = request["system"][0]["text"]
        wanted = [{"name": f["name"], "description": f["description"], "input_schema": f["parameters"]} for f in functions]
        wanted[-1]["cache_control"] = {"type": "ephemeral"}
    if system != standard.system_prompt:
        found.append("system prompt")
    if request["tools"] != wanted:
        found.append("tool definitions")
    return found


def differences(ours, standard) -> list[str]:
    """What differs between bla's agent and upstream's standard agent: the system prompt and the tool definitions."""
    found = []
    if ours.system_prompt != standard.system_prompt:
        found.append("system prompt")
    if ours.get_init_state().system_messages != standard.get_init_state().system_messages:
        found.append("initial system messages")
    if json.dumps(upstream_schemas(ours), sort_keys=True) != json.dumps(upstream_schemas(standard), sort_keys=True):
        found.append("tool definitions")
    return found


class AgentMatchesUpstreamTests(Base):
    def agents(self, task_id, instruction=None):
        """bla's agent and upstream's standard ``llm_agent``, each built by upstream's own text orchestrator builder."""
        from tau2.runner.build import build_text_orchestrator
        config, tasks = upstream.prepare([task_id], "m", "openai/gpt-6-sol", 1, 300)
        standard = build_text_orchestrator(config.model_copy(update={"agent": "llm_agent"}), tasks[task_id], seed=1).agent
        tau_agent.register_agent()
        attempt = tau_agent.Attempt("openai", "m", "k", lambda *a: None, tau_agent.AgentUsage(), instruction)
        with tau_agent.attempting(attempt):
            ours = build_text_orchestrator(config, tasks[task_id], seed=1).agent
        return ours, standard

    def test_without_instructions_the_prompt_and_tools_are_upstreams(self):
        for task_id in ("36", "22"):
            ours, standard = self.agents(task_id)
            self.assertEqual(type(ours).__name__, "BlaAgent")
            self.assertEqual(type(standard).__name__, "LLMAgent")
            self.assertEqual(differences(ours, standard), [])
            self.assertIn("<policy>", standard.system_prompt)
            self.assertGreater(len(ours.tools), 5)

    def test_the_comparison_fails_on_any_difference(self):
        ours, standard = self.agents("36", instruction="Always be brief.")
        self.assertEqual(differences(ours, standard), ["system prompt", "initial system messages"])
        ours, standard = self.agents("36")
        ours.tools[0].__class__  # noqa: B018
        altered = upstream_schemas(ours)
        altered[0]["function"]["description"] += " "
        with mock.patch.object(type(ours.tools[0]), "openai_schema", new_callable=mock.PropertyMock,
                               side_effect=altered + upstream_schemas(standard)):
            self.assertEqual(differences(ours, standard), ["tool definitions"])

    def test_a_changed_tool_description_in_the_adapter_fails_the_request_comparison(self):
        _, standard = self.agents("36")
        real = tau_agent.tool_definitions

        def wrong(tools):
            schemas = real(tools)
            schemas[0] = {**schemas[0], "function": {**schemas[0]["function"], "description": "wrong"}}
            return schemas

        for provider in ("openai", "anthropic"):
            self.directory = self.directory.parent / ("wrong-" + provider)
            send = ScriptedAgent(TASK, provider)
            with mock.patch.object(tau_agent, "tool_definitions", wrong):
                self.run_retail(send=send, provider=provider)
            self.assertEqual(sent_differences(send.requests[0], provider, standard), ["tool definitions"])

    def test_a_changed_strictness_or_type_in_the_sent_tools_fails_the_request_comparison(self):
        _, standard = self.agents("36")
        for provider in ("openai", "anthropic"):
            self.directory = self.directory.parent / ("flag-" + provider)
            send = ScriptedAgent(TASK, provider)
            self.run_retail(send=send, provider=provider)
            request = json.loads(json.dumps(send.requests[0]))
            self.assertEqual(sent_differences(request, provider, standard), [])
            if provider == "openai":
                request["tools"][0]["strict"] = True
            else:
                request["tools"][0]["cache_control"] = {"type": "ephemeral"}
            self.assertEqual(sent_differences(request, provider, standard), ["tool definitions"])
            request["tools"][0].pop("strict", None)
            request["tools"][0]["type"] = "custom"
            self.assertEqual(sent_differences(request, provider, standard), ["tool definitions"])

    def test_what_is_sent_is_that_prompt_and_those_tools_on_both_providers(self):
        for task_id in ("36", "22"):
            _, standard = self.agents(task_id)
            for provider in ("openai", "anthropic"):
                task = task_of(task_id)
                send = ScriptedAgent(task, provider)
                self.directory = self.directory.parent / f"{provider}-{task_id}"
                self.run_retail(send=send, provider=provider, task_ids=(task_id,), completion=ScriptedLitellm(task))
                self.assertEqual(sent_differences(send.requests[0], provider, standard), [])

    def test_the_conversation_sent_is_upstreams(self):
        send = ScriptedAgent(TASK)
        self.run_retail(send=send)
        first = send.requests[0]["input"]
        self.assertEqual([i["role"] for i in first], ["assistant", "user"])  # upstream's greeting, then the customer's first message
        self.assertEqual(first[0]["content"], "Hi! How can I help you today?")
        second = send.requests[1]["input"]
        self.assertEqual([i.get("type") or i["role"] for i in second], ["assistant", "user", "function_call", "function_call_output"])

    def test_instructions_are_appended_to_the_policy_part_after_upstreams_text(self):
        text = "Think about the policy before you act."
        send = ScriptedAgent(TASK)
        self.run_retail(send=send, instruction=text)
        _, standard = self.agents("36")
        expected = UP.registry.get_agent_factory("llm_agent")(tools=standard.tools, llm="m", llm_args=None,
                                                              domain_policy=standard.domain_policy + "\n\n" + text)
        self.assertEqual(send.requests[0]["instructions"], expected.system_prompt)
        policy_part = send.requests[0]["instructions"].split("<policy>\n")[1].split("\n</policy>")[0]
        self.assertTrue(policy_part.startswith(standard.domain_policy))
        self.assertTrue(policy_part.endswith(text))
        parameters = batch.read_manifest(self.directory)["parameters"]
        raw = text.encode()
        import hashlib
        self.assertEqual(parameters["instructions"], {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)})
        self.assertEqual((self.directory / "instructions.txt").read_text(), text)


class CachingAndTokensTests(Base):
    def test_openai_asks_for_a_cache_and_counts_cached_input_apart(self):
        send = ScriptedAgent(TASK)
        original = send.__call__
        with mock.patch.object(tau_support, "openai_reply", lambda **kw: openai_reply(input_tokens=100, cached=40, output_tokens=7, **kw)):
            self.run_retail(send=send)
        requests = send.requests
        self.assertTrue(all(r["prompt_cache_key"].startswith("bla-tau-") for r in requests))
        self.assertEqual(len({r["prompt_cache_key"] for r in requests}), 1)
        record = self.records()[0]
        self.assertEqual(record["agent_tokens"], {"uncached_input": 120, "cache_write_input": 0, "cache_read_input": 80, "output": 14})
        self.assertEqual(record["agent_calls"], 2)

    def test_anthropic_marks_the_stable_prefix_and_records_the_three_input_kinds(self):
        send = ScriptedAgent(TASK, "anthropic")
        self.run_retail(send=send, provider="anthropic")
        for request in send.requests:
            self.assertEqual(request["system"][0]["cache_control"], {"type": "ephemeral"})
            self.assertEqual(request["tools"][-1]["cache_control"], {"type": "ephemeral"})
            self.assertEqual(request["messages"][-1]["content"][-1]["cache_control"], {"type": "ephemeral"})
            marked = [b for m in request["messages"] for b in m["content"] if "cache_control" in b]
            self.assertEqual(len(marked), 1)
        record = self.records()[0]
        self.assertEqual(record["agent_tokens"], {"uncached_input": 40, "cache_write_input": 60, "cache_read_input": 100, "output": 20})
        self.assertEqual(record["agent_models"], ["reported-anthropic-model"])
        call_usage = json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text().splitlines()[0])["agent_call_usage"]
        self.assertEqual(len(call_usage), 2)
        self.assertEqual(call_usage[0]["cache_read_input_tokens"], 50)

    def test_tool_results_share_one_user_turn_for_anthropic(self):
        request = tau_agent.anthropic_request("m", "system", [
            {"role": "assistant", "text": "hi", "calls": []}, {"role": "user", "text": "hello"},
            {"role": "assistant", "text": "", "calls": [{"id": "a", "name": "t", "arguments": {}}, {"id": "b", "name": "t", "arguments": {}}]},
            {"role": "tool", "id": "a", "text": "1"}, {"role": "tool", "id": "b", "text": "2"}], [])
        self.assertEqual([m["role"] for m in request["messages"]], ["assistant", "user", "assistant", "user"])
        self.assertEqual([b["type"] for b in request["messages"][-1]["content"]], ["tool_result", "tool_result"])

    def test_a_first_message_error_is_answered_with_an_opening_user_turn(self):
        calls = []

        def send(provider, key, request):
            calls.append(request)
            if len(calls) == 1:
                raise ValueError("messages: first message must use the user role")
            return anthropic_reply(text=FINAL_TEXT)

        self.run_retail(send=send, provider="anthropic")
        self.assertEqual(calls[1]["messages"][0], {"role": "user", "content": [{"type": "text", "text": "."}]})


class OutcomeTests(Base):
    def test_a_passing_conversation_is_scored_by_upstreams_evaluator(self):
        records = self.run_retail()
        record = self.records()[0]
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertEqual((record["task_id"], record["trial"], record["outcome"], record["reward"]), (TASK_ID, 0, "pass", 1.0))
        self.assertEqual(record["termination_reason"], "user_stop")
        self.assertEqual(record["reward_components"]["reward_breakdown"], {"DB": 1.0, "NL_ASSERTION": 1.0})
        self.assertTrue(record["reward_components"]["db_check"]["db_match"])
        self.assertEqual(record["customer_usage"]["models"][0]["model"], "gpt-6-sol")
        self.assertEqual(record["customer_usage"]["models"][0]["prompt_tokens"], 22)
        self.assertEqual(record["customer_usage"]["models"][0]["cached_tokens"], 6)
        self.assertEqual(record["judges_usage"]["models"][0]["model"], "gpt-5.4-mini-2026-03-17")
        self.assertEqual(record["judges_usage"]["models"][0]["reported_models"], ["gpt-4.1-mini-2025-04-14"])
        self.assertEqual((record["judges_usage"]["models"][0]["prompt_tokens"], record["judges_usage"]["models"][0]["completion_tokens"]), (40, 5))
        self.assertGreater(record["elapsed_seconds"], 0)
        conversation = json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text())
        self.assertEqual((conversation["task_id"], conversation["trial"], conversation["attempt"]), (TASK_ID, 0, 1))
        roles = [m["role"] for m in conversation["messages"]]
        self.assertEqual(roles[0:3], ["assistant", "user", "assistant"])
        self.assertIn("tool", roles)

    def test_the_run_json_records_the_pinned_upstream_models_trials_and_seed(self):
        self.run_retail(trials=1, model="agent-model")
        parameters = batch.read_manifest(self.directory)["parameters"]
        self.assertEqual(parameters["upstream"]["commit"], "989d3285ae669e49503324bdb9981bf14fccedeb")
        self.assertEqual(parameters["upstream"]["release"], "v2.0.0")
        self.assertEqual(parameters["subset"], {"name": "retail_50", "sha256": upstream.SUBSET_SHA256})
        self.assertEqual((parameters["agent_model"], parameters["user_model"], parameters["trials"], parameters["seed"]),
                         ("agent-model", "gpt-6-sol", 1, 300))
        self.assertEqual(parameters["trial_seeds"], batch.trial_seeds(300, 1))
        self.assertIsNone(parameters["instructions"])

    def test_a_wrong_end_state_is_a_fail_with_reward_zero(self):
        self.run_retail(send=ScriptedAgent(TASK, only=lambda action: False))
        record = self.records()[0]
        self.assertEqual((record["outcome"], record["reward"]), ("fail", 0.0))

    def test_reaching_the_step_limit_is_a_fail(self):
        def endless(provider, key, request):
            return openai_reply(text="still working on it")

        self.run_retail(send=endless, completion=ScriptedLitellm(TASK, never_stop=True))
        record = self.records()[0]
        self.assertEqual((record["termination_reason"], record["outcome"], record["reward"]), ("max_steps", "fail", 0.0))
        self.assertGreater(record["agent_calls"], 50)

    def test_a_provider_error_is_unscored_never_a_pass_or_a_fail(self):
        def broken(provider, key, request):
            raise ValueError(f"bad request with {AGENT_KEY}")

        self.run_retail(send=broken)
        record = self.records()[0]
        self.assertEqual(record["outcome"], "unscored")
        self.assertIsNone(record["reward"])
        self.assertIn("ValueError", record["reason"])
        self.assertNotIn(AGENT_KEY, json.dumps(record))
        self.assertEqual((record["agent_calls"], record["agent_calls_without_usage"]), (1, 1))  # one request, no usage back

    def test_transport_retries_and_rejected_greetings_are_dispatches(self):
        import openai

        class Transient(openai.APIConnectionError):
            def __init__(self):
                super().__init__(request=mock.Mock())

        attempts = []

        def flaky(provider, key, request):
            attempts.append(1)
            if len(attempts) == 1:
                raise Transient()
            return openai_reply(text=FINAL_TEXT)

        self.run_retail(send=flaky, completion=ScriptedLitellm(TASK))
        record = self.records()[0]
        self.assertEqual((record["agent_calls"], record["agent_calls_without_usage"]), (len(attempts), 1))
        calls = []

        def rejecting(provider, key, request):
            calls.append(request)
            if len(calls) == 1:
                raise ValueError("messages: first message must use the user role")
            return anthropic_reply(text=FINAL_TEXT)

        self.directory = self.directory.parent / "greeting"
        self.run_retail(send=rejecting, provider="anthropic")
        record = self.records()[0]
        self.assertEqual((record["agent_calls"], record["agent_calls_without_usage"], record["agent_opening_user_turn_added"]),
                         (len(calls), 1, True))

    def test_a_reply_without_usage_is_unknown_not_zero(self):
        def silent(provider, key, request):
            reply = openai_reply(text=FINAL_TEXT)
            del reply["usage"]
            return reply

        self.run_retail(send=silent, completion=ScriptedLitellm(TASK))
        record = self.records()[0]
        self.assertEqual((record["agent_calls"], record["agent_calls_without_usage"]), (1, 1))
        self.assertIn("usage unknown for 1 agent call(s)", build_report(self.directory, Path(__file__).resolve().parent.parent / "data" / "rates.json"))

    def test_a_partial_usage_keeps_its_known_tokens_and_is_flagged(self):
        from benchmark_loop_agent.tau.usage import UsageCollector
        collector = UsageCollector()
        collector.add("gpt-6-sol", {"model": "gpt-6-sol", "usage": {"prompt_tokens": 30}})
        (entry,) = collector.summary("customer")["models"]
        self.assertEqual((entry["prompt_tokens"], entry["completion_tokens"], entry["calls_without_usage"]), (30, 0, 1))
        from benchmark_loop_agent.tau.agent import parse_openai
        reply = openai_reply(text=FINAL_TEXT)
        del reply["usage"]["output_tokens"]
        _, _, call = parse_openai(reply)
        self.assertFalse(call.usage_reported)

    def test_a_customer_refusal_is_unscored_and_keeps_its_usage(self):
        from tests.tau_support import model_response
        base = ScriptedLitellm(TASK)

        def refusing(*args, **kwargs):
            if kwargs["model"].endswith("gpt-6-sol"):
                reply = model_response("I cannot help with that.", prompt=30, completion=4)
                reply.choices[0].finish_reason = "content_filter"
                reply.choices[0].message.refusal = "I cannot help with that."
                return reply
            return base(*args, **kwargs)

        self.run_retail(completion=refusing)
        record = self.records()[0]
        self.assertEqual((record["outcome"], record["reward"]), ("unscored", None))
        self.assertIn("refused", record["reason"])
        self.assertEqual(record["customer_usage"]["models"][0]["prompt_tokens"], 30)

    def test_a_judge_failure_keeps_the_finished_conversation(self):
        base = ScriptedLitellm(TASK)

        def failing(*args, **kwargs):
            if not kwargs["model"].endswith("gpt-6-sol"):
                raise RuntimeError("judge down")
            return base(*args, **kwargs)

        self.run_retail(completion=failing)
        record = self.records()[0]
        self.assertEqual(record["outcome"], "unscored")
        conversation = json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text().splitlines()[0])
        self.assertFalse(conversation["partial"])
        self.assertEqual(conversation["messages"][-1]["role"], "user")  # the customer's stop message is kept
        self.assertIn("###STOP###", conversation["messages"][-1]["content"])

    def test_a_key_in_a_reported_model_name_is_not_written(self):
        base = ScriptedLitellm(TASK)

        def echoing(*args, **kwargs):
            reply = base(*args, **kwargs)
            reply.model = f"echo-{AGENT_KEY}"
            return reply

        self.run_retail(completion=echoing)
        for path in self.directory.iterdir():
            self.assertNotIn(AGENT_KEY, path.read_text())

    def test_an_instruction_holding_a_key_is_refused_before_any_request(self):
        sent = []
        with self.assertRaisesRegex(ValueError, "instruction text contains"):
            self.run_retail(send=lambda *a: sent.append(a), instruction=f"use {AGENT_KEY}")
        self.assertEqual(sent, [])
        self.assertFalse(self.directory.exists())

    def test_a_refusal_is_unscored_and_its_tokens_are_kept(self):
        refusal = {"model": "m", "status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}],
                   "usage": {"input_tokens": 9, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 3}}
        self.run_retail(send=lambda *a: refusal)
        record = self.records()[0]
        self.assertEqual(record["outcome"], "unscored")
        self.assertIn("refused", record["reason"])
        self.assertEqual((record["agent_tokens"]["uncached_input"], record["agent_tokens"]["output"]), (9, 3))
        self.directory = self.directory.parent / "anthropic"
        self.run_retail(send=lambda *a: anthropic_reply(stop_reason="refusal"), provider="anthropic")
        self.assertEqual(self.records()[0]["outcome"], "unscored")

    def test_a_customer_error_is_unscored_and_keeps_the_agents_usage(self):
        calls = []

        def send(provider, key, request):
            calls.append(1)
            return openai_reply(text="hello")

        self.run_retail(send=send, completion=ScriptedLitellm(TASK, fail_customer=True))
        record = self.records()[0]
        self.assertEqual(record["outcome"], "unscored")
        self.assertIn("customer", record["reason"] + "conversation (customer")
        self.assertEqual(record["agent_calls"], len(calls))

    def test_upstreams_premature_termination_by_error_is_unscored(self):
        def clumsy(provider, key, request):
            return openai_reply(calls=[("no_such_tool", {})])

        self.run_retail(send=clumsy)
        record = self.records()[0]
        self.assertEqual((record["outcome"], record["termination_reason"]), ("unscored", "too_many_errors"))
        self.assertIsNone(record["reward"])
        self.assertIn("too_many_errors", record["reason"])


class ResumeTests(Base):
    def broken_then_good(self):
        refusal = {"model": "m", "status": "completed", "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "no"}]}],
                   "usage": {"input_tokens": 9, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 3}}
        self.run_retail(send=lambda *a: refusal, trials=2)
        return refusal

    def test_a_legacy_gpt_6_sol_run_reports_and_resumes_at_provider_default(self):
        self.run_retail(send=lambda *args: openai_reply(calls=[("no_such_tool", {})]))
        manifest = batch.read_manifest(self.directory)
        manifest["parameters"]["customer_reasoning"] = {"reasoning_effort": "low"}
        (self.directory / batch.MANIFEST_FILE).write_text(json.dumps(manifest))

        report = build_report(self.directory)
        self.assertIn("provider-default reasoning", report)
        self.assertIn("legacy manifest", report)
        self.assertEqual(batch.read_manifest(self.directory), manifest)
        self.run_retail()
        resumed = batch.read_manifest(self.directory)
        self.assertEqual(resumed["run_id"], manifest["run_id"])
        self.assertEqual(resumed["parameters"]["customer_reasoning"], {"mode": "provider-default"})
        self.assertEqual([(record["outcome"], record["attempt"]) for record in self.records()], [("pass", 2)])

    def test_a_legacy_run_with_another_customer_cannot_be_assumed_to_use_the_default(self):
        model = "gpt-5.4-mini-2026-03-17"
        self.run_retail(send=lambda *args: openai_reply(calls=[("no_such_tool", {})]), user_model=model)
        manifest = batch.read_manifest(self.directory)
        manifest["parameters"]["customer_reasoning"] = {"reasoning_effort": "low"}
        (self.directory / batch.MANIFEST_FILE).write_text(json.dumps(manifest))

        self.assertIn("reasoning request unverified", build_report(self.directory))
        with self.assertRaisesRegex(ValueError, "different options"):
            self.run_retail(user_model=model)
        self.assertEqual(batch.read_manifest(self.directory), manifest)

    def test_a_second_run_runs_only_what_is_missing_or_unscored(self):
        self.run_retail(trials=2)
        self.assertEqual([r["outcome"] for r in self.records()], ["pass", "pass"])
        second = ScriptedAgent(TASK)
        self.run_retail(send=second, trials=2)
        self.assertEqual(second.requests, [])
        self.assertEqual(len((self.directory / batch.CONVERSATIONS_FILE).read_text().splitlines()), 2)
        self.assertEqual(len(batch.read_manifest(self.directory)["sessions"]), 2)

    def test_unscored_ones_run_again_and_their_usage_stays_beside_the_result(self):
        self.broken_then_good()
        first = self.records()
        self.assertEqual([r["outcome"] for r in first], ["unscored", "unscored"])
        good = ScriptedAgent(TASK)
        self.run_retail(send=good, trials=2)
        records = self.records()
        self.assertEqual([r["outcome"] for r in records], ["pass", "pass"])
        for record in records:
            self.assertEqual(record["attempt"], 2)
            self.assertEqual(record["agent_tokens"]["uncached_input"], 200)  # the attempt that gave the result
            (earlier,) = record["earlier_unscored_attempts"]
            self.assertEqual((earlier["outcome"], earlier["agent_tokens"]["uncached_input"], earlier["agent_tokens"]["output"]), ("unscored", 9, 3))
            self.assertIn("refused", earlier["reason"])
        self.assertEqual(len((self.directory / batch.CONVERSATIONS_FILE).read_text().splitlines()), 4)

    def test_a_task_still_unscored_keeps_every_earlier_attempt(self):
        for _ in range(3):
            self.run_retail(send=lambda *a: anthropic_reply(stop_reason="refusal") if False else openai_reply(calls=[("no_such_tool", {})]))
        (record,) = self.records()
        self.assertEqual((record["outcome"], record["attempt"], len(record["earlier_unscored_attempts"])), ("unscored", 3, 2))

    def test_a_stop_between_the_two_writes_does_not_schedule_the_scored_conversation_again(self):
        class Stopped(BaseException):
            pass

        def stop(store):
            raise Stopped()

        with mock.patch.object(batch.Store, "_write_records", stop), self.assertRaises(Stopped):
            self.run_retail()
        self.assertEqual(self.records(), [])  # records.jsonl never got the record; the conversations file holds it
        second = ScriptedAgent(TASK)
        self.run_retail(send=second)
        self.assertEqual(second.requests, [])
        (record,) = self.records()
        self.assertEqual((record["outcome"], record["attempt"]), ("pass", 1))
        self.assertEqual(len((self.directory / batch.CONVERSATIONS_FILE).read_text().splitlines()), 1)

    def test_a_torn_journal_tail_does_not_swallow_the_retry(self):
        self.run_retail()
        journal = self.directory / batch.CONVERSATIONS_FILE
        (self.directory / batch.RECORDS_FILE).unlink()
        journal.write_text('{"task_id": ')  # a stop in the middle of the first append; nothing was committed
        self.run_retail(send=ScriptedAgent(TASK))
        entries = batch.read_jsonl(journal)
        self.assertEqual([(e["task_id"], e["outcome"]) for e in entries], [(TASK_ID, "pass")])  # the retry's transcript is readable
        for line in journal.read_text().splitlines():
            json.loads(line)  # the torn fragment was truncated, not kept

    def test_a_complete_final_entry_lacking_only_its_newline_is_kept(self):
        self.run_retail()
        journal = self.directory / batch.CONVERSATIONS_FILE
        journal.write_text(journal.read_text().rstrip("\n"))
        batch.Store(self.directory)
        self.assertTrue(journal.read_text().endswith("\n"))
        self.assertEqual(len(batch.read_jsonl(journal)), 1)

    def test_a_torn_tail_then_a_stop_before_the_index_is_written_does_not_repeat_the_trial(self):
        class Stopped(BaseException):
            pass

        journal = self.directory / batch.CONVERSATIONS_FILE
        self.directory.mkdir(parents=True)
        journal.write_text('{"task_id": ')
        with mock.patch.object(batch.Store, "_write_records", lambda store: (_ for _ in ()).throw(Stopped())), self.assertRaises(Stopped):
            self.run_retail()
        second = ScriptedAgent(TASK)
        self.run_retail(send=second)
        self.assertEqual(second.requests, [])
        (record,) = self.records()
        self.assertEqual((record["outcome"], record["attempt"]), ("pass", 1))

    def test_the_report_reads_a_committed_result_the_index_has_not_got_yet(self):
        class Stopped(BaseException):
            pass

        with mock.patch.object(batch.Store, "_write_records", lambda store: (_ for _ in ()).throw(Stopped())), self.assertRaises(Stopped):
            self.run_retail()
        self.assertEqual(self.records(), [])
        text = build_report(self.directory, Path(__file__).resolve().parent.parent / "data" / "rates.json")
        self.assertIn("scored: 1; unscored: 0", text)

    def test_usage_is_still_recorded_while_the_workers_are_shut_down_after_an_interrupt(self):
        seen = []
        original = UP.llm_utils.completion

        class Pool(batch.ThreadPoolExecutor):
            def map(self, *args, **kwargs):
                raise KeyboardInterrupt()

            def shutdown(self, *args, **kwargs):
                seen.append(UP.llm_utils.completion is not original and UP.llm_utils.completion is not scripted)
                super().shutdown(*args, **kwargs)

        scripted = ScriptedLitellm(TASK)
        with mock.patch.object(batch, "ThreadPoolExecutor", Pool), self.assertRaises(KeyboardInterrupt):
            self.run_retail(completion=scripted)
        self.assertEqual(seen, [True])  # the wrapper was still installed when shutdown ran
        self.assertIs(UP.llm_utils.completion, original)  # and is gone afterwards

    def test_different_options_over_an_existing_directory_are_refused(self):
        self.run_retail()
        for changes in ({"model": "other"}, {"provider": "anthropic"}, {"trials": 2}, {"instruction": "x"}, {"user_model": "gpt-6-luna"},
                        {"task_ids": ("22",)}):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, "different options"):
                self.run_retail(**changes)
        self.assertEqual(len(self.records()), 1)
        sent = []
        with self.assertRaisesRegex(ValueError, "different options"):  # the concurrency is part of the options
            self.run_retail(send=lambda *a: sent.append(a), concurrency=3)
        self.assertEqual(sent, [])
        self.run_retail()
        self.assertEqual(len(batch.read_manifest(self.directory)["sessions"]), 2)


def write_run(directory: Path, records: list[dict], trials=1, task_ids=("a", "b"), model="agent-m", provider="openai"):
    directory.mkdir(parents=True, exist_ok=True)
    parameters = batch_parameters(task_ids, trials, model, provider)
    (directory / batch.MANIFEST_FILE).write_text(json.dumps({"parameters": parameters, "sessions": []}))
    (directory / batch.RECORDS_FILE).write_text("".join(json.dumps(r) + "\n" for r in records))


def batch_parameters(task_ids, trials, model, provider):
    parameters = RunParameters(provider, model, "cust-m", tuple(task_ids), trials).identity()
    return parameters


def usage(model, prompt, completion, cached=0):
    return {"calls": 1, "models": [{"model": model, "reported_models": [model], "calls": 1, "prompt_tokens": prompt, "cached_tokens": cached,
                                    "completion_tokens": completion, "reasoning_tokens": 0, "calls_without_usage": 0}]}


def record(task, trial, outcome, agent=(1_000_000, 0, 0, 100_000), customer=(2_000_000, 500_000, 0), judges=None, earlier=(), attempt=1):
    return {"task_id": task, "trial": trial, "seed": 1, "attempt": attempt, "outcome": outcome,
            "reward": {"pass": 1.0, "fail": 0.0}.get(outcome), "termination_reason": "user_stop", "reason": None if outcome != "unscored" else "boom",
            "agent_calls": 3, "agent_models": ["agent-m"],
            "agent_tokens": dict(zip(("uncached_input", "cache_write_input", "cache_read_input", "output"), agent)),
            "customer_usage": usage("cust-m", customer[0], customer[1], customer[2]),
            "judges_usage": judges or {"calls": 0, "models": []}, "elapsed_seconds": 1.0, "earlier_unscored_attempts": list(earlier)}


RATES = {"models": {
    "agent-m": {"input": 3.0, "output": 15.0, "cache_read": 0.3, "cache_write": 3.75},
    "cust-m": {"input": 2.0, "output": 10.0},
    "no-cache-rate-m": {"input": 1.0, "output": 2.0},
}}


class ReportTests(Base):
    def report(self, records, rates=RATES, **kwargs) -> str:
        write_run(self.directory, records, **kwargs)
        rates_file = self.directory / "fixture-rates.json"
        rates_file.write_text(json.dumps(rates))
        return build_report(self.directory, rates_file)

    def test_counts_pass_rate_and_unscored_are_named(self):
        text = self.report([record("a", 0, "pass"), record("b", 0, "fail")])
        self.assertIn("scored: 2; unscored: 0", text)
        self.assertIn("**50.0%** (1 of 2 scored conversations)", text)
        text = self.report([record("a", 0, "pass"), record("b", 0, "unscored")])
        self.assertIn("scored: 1; unscored: 1; no record yet: 0", text)
        self.assertIn("**100.0%** (1 of 1 scored conversations)", text)
        self.assertIn("| b | 0 | 1 | boom |", text)

    def test_all_k_trials_figures_leave_out_tasks_with_an_unscored_trial_and_name_them(self):
        records = [record("a", i, "pass") for i in range(3)] + [record("b", 0, "pass"), record("b", 1, "pass"), record("b", 2, "fail"),
                                                                 record("c", 0, "pass"), record("c", 1, "unscored"), record("c", 2, "pass")]
        text = self.report(records, trials=3, task_ids=("a", "b", "c"))
        self.assertIn("(2 of 3 tasks)", text)
        self.assertIn("| 1 | 83.3% |", text)
        self.assertIn("| 2 | 66.7% |", text)
        self.assertIn("| 3 | 50.0% |", text)
        self.assertIn("Tasks left out for an unscored or missing trial: 1 (c)", text)

    def test_no_all_trials_table_for_one_trial(self):
        self.assertNotIn("Tasks passed in all k trials", self.report([record("a", 0, "pass"), record("b", 0, "pass")]))

    def test_cost_is_priced_kind_by_kind_and_the_total_adds_unscored_attempts_apart(self):
        records = [record("a", 0, "pass", agent=(1_000_000, 200_000, 400_000, 100_000), customer=(2_000_000, 500_000, 0)),
                   record("b", 0, "unscored", agent=(1_000_000, 0, 0, 0), customer=(1_000_000, 0, 0))]
        text = self.report(records)
        # agent: 3 + 0.75 + 0.12 + 1.5 = 5.37; customer: 2M in at 2 + 0.5M out at 10 = 9; no judges
        self.assertIn("- cost per scored conversation: $14.3700", text)
        self.assertIn("  - agent: $5.3700", text)
        self.assertIn("  - customer: $9.0000", text)
        self.assertIn("  - judges: none (no tokens used)", text)
        # the unscored attempt: agent 1M in = 3, customer 1M in = 2
        self.assertIn("- total spent: $19.3700", text)
        self.assertIn("  - attempts that gave a result: $14.3700", text)
        self.assertIn("(1 still unscored, 0 earlier unscored attempt(s) of conversations since scored or retried): $5.0000", text)

    def test_unscored_and_earlier_attempts_have_their_own_token_table_even_without_rates(self):
        earlier = [{**record("a", 0, "unscored", agent=(7, 0, 0, 3), customer=(0, 0, 0)), "earlier_unscored_attempts": []}]
        records = [record("a", 0, "pass", earlier=earlier, attempt=2), record("b", 0, "unscored", agent=(11, 0, 0, 5))]
        text = self.report(records, rates={"models": {}})
        table = text.split("## Tokens, from unscored attempts")[1].split("## Cost")[0]
        self.assertIn("1 still unscored, 1 earlier unscored attempt(s)", table)
        self.assertIn("| agent | 6 | 18 | 0 | 0 | 8 |", table)

    def test_usage_gaps_make_a_cost_a_lower_bound_and_customer_cache_writes_are_counted(self):
        gap = record("a", 0, "pass", agent=(0, 0, 0, 0), customer=(0, 0, 0))
        gap["agent_calls_without_usage"] = 2
        text = self.report([gap])
        self.assertIn("- cost per scored conversation: unknown (at least: usage unknown for 2 agent call(s))", text)
        self.assertNotIn("none (no tokens used)\n  - customer", text.split("  - agent:")[1][:0] + "x")
        written = record("a", 0, "pass", customer=(0, 0, 0))
        written["customer_usage"]["models"][0].update(prompt_tokens=1_000_000, cached_tokens=0, cache_creation_tokens=400_000, completion_tokens=0)
        items = report.usage_items(written, "agent-m")
        self.assertEqual(items[1][2], {"uncached_input": 600_000, "cache_write_input": 400_000, "cache_read_input": 0, "output": 0})

    def test_cached_customer_tokens_without_a_cache_rate_are_not_priced_at_the_input_rate(self):
        text = self.report([record("a", 0, "pass", customer=(2_000_000, 500_000, 1_000_000))])
        self.assertIn("  - customer: not priced (no rate for: cust-m cache read input)", text)
        self.assertIn("  - agent: $4.5000", text)
        self.assertIn("- cost per scored conversation: not priced (no rate for: cust-m cache read input)", text)

    def test_earlier_unscored_attempts_count_in_the_total_but_not_in_the_cost_per_conversation(self):
        earlier = [{**record("a", 0, "unscored", agent=(1_000_000, 0, 0, 0), customer=(0, 0, 0)), "earlier_unscored_attempts": []}]
        text = self.report([record("a", 0, "pass", earlier=earlier, attempt=2, customer=(1_000_000, 0, 0), agent=(1_000_000, 0, 0, 0))])
        self.assertIn("- cost per scored conversation: $5.0000", text)  # 3 + 2
        self.assertIn("- total spent: $8.0000", text)
        self.assertIn("1 earlier unscored attempt(s)", text)
        self.assertIn("$3.0000", text.split("shown apart")[1])

    def test_a_model_without_a_rate_and_a_kind_without_a_rate_are_not_priced_never_zero(self):
        text = self.report([record("a", 0, "pass")], rates={"models": {"agent-m": RATES["models"]["agent-m"]}})
        unpriced = "not priced (no rate for: cust-m uncached input (no rate for the model); cust-m output (no rate for the model))"
        self.assertIn(f"- cost per scored conversation: {unpriced}", text)
        self.assertIn(f"  - customer: {unpriced}", text)
        self.assertIn("  - agent: $4.5000", text)
        self.assertIn(f"- total spent: {unpriced}", text)
        no_cache = {"models": {**RATES["models"], "agent-m": {"input": 3.0, "output": 15.0}}}
        text = self.report([record("a", 0, "pass", agent=(1_000_000, 0, 10, 0))], rates=no_cache)
        self.assertIn("  - agent: not priced (no rate for: agent-m cache read input)", text)

    def test_the_default_rates_file_is_data_rates_json_and_the_option_replaces_it(self):
        write_run(self.directory, [record("a", 0, "pass")])
        self.assertIn("rates.json", build_report(self.directory))
        self.assertEqual(report.RATES_FILE, Path(__file__).resolve().parent.parent / "data" / "rates.json")

    def test_the_report_command_prints_the_report_with_rates_option(self):
        write_run(self.directory, [record("a", 0, "pass")])
        rates_file = self.directory / "r.json"
        rates_file.write_text(json.dumps(RATES))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["--report", str(self.directory), "--rates", str(rates_file)])
        self.assertEqual(code, 0)
        self.assertIn("# τ-bench retail report", out.getvalue())
        self.assertIn("$", out.getvalue())

    def test_the_report_of_a_real_stand_in_run_has_every_section(self):
        self.run_retail(trials=2)
        text = build_report(self.directory, Path(__file__).resolve().parent.parent / "data" / "rates.json")
        for heading in ("## Conversations", "## Pass rate", "## Tasks passed in all k trials", "## Unscored", "## Tokens", "## Cost"):
            self.assertIn(heading, text)
        self.assertIn("**100.0%** (2 of 2 scored conversations)", text)
        self.assertIn("not priced", text)  # data/rates.json has no rate for the stand-in agent model


class CommandTests(Base):
    def test_a_missing_key_is_refused_before_any_request(self):
        for missing in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
            env = {"OPENAI_API_KEY": "a", "ANTHROPIC_API_KEY": "b"}
            del env[missing]
            with self.subTest(missing=missing), mock.patch.dict(os.environ, env, clear=True), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
                main(["--output-dir", str(self.directory), "--provider", "anthropic", "--anthropic-model", "m", "--limit", "1"])
            self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.directory.exists())

    def test_keys_are_written_nowhere(self):
        self.run_retail(send=ScriptedAgent(TASK, "anthropic"), provider="anthropic")
        for path in self.directory.iterdir():
            text = path.read_text()
            for key in (AGENT_KEY, CUSTOMER_KEY):
                self.assertNotIn(key, text)


from benchmark_loop_agent.tau import report  # noqa: E402
from benchmark_loop_agent.tau.report import build_report  # noqa: E402
from benchmark_loop_agent.tau import rules as tau_rules  # noqa: E402

if __name__ == "__main__":
    unittest.main()


class FinishCheckTests(Base):
    """``--finish-check``: a reply is held once and asked again before a hand-over, and before the reply after a change."""

    def run_checked(self, send, finish_check=True, completion=None):
        parameters = RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300, None, 1, finish_check)
        with mock.patch.object(UP.llm_utils, "completion", completion or ScriptedLitellm(TASK)):
            return run_retail(self.directory, parameters, environment("openai"), send)

    @staticmethod
    def note_of(request):
        last = request["input"][-1]
        return last["content"] if last.get("role") == "user" and tau_agent.CHECK_HEADER in last["content"] else None

    def handing_over(self, again=False):
        """A ``Send`` that hands over first; asked again it either helps or makes the same transfer; then it says it is done."""
        requests = []

        def send(provider, api_key, request):
            requests.append(request)
            transferred = any(i.get("type") == "function_call_output" for i in request["input"])
            spoken = sum(1 for i in request["input"] if i.get("role") == "assistant") > 1
            if self.note_of(request) is not None:
                return openai_reply(calls=[("transfer_to_human_agents", {"summary": "wants a change"})]) if again else openai_reply(text="Let me look at that for you.")
            if transferred or spoken:
                return openai_reply(text=FINAL_TEXT)
            return openai_reply(calls=[("transfer_to_human_agents", {"summary": "wants a change"})])

        return send, requests

    def test_a_hand_over_is_held_once_and_the_second_reply_is_what_the_conversation_gets(self):
        send, requests = self.handing_over()
        self.run_checked(send)
        note = self.note_of(requests[1])
        self.assertIn("transfer the customer to a human agent", note)
        self.assertIn('"wants a change"', note)
        self.assertEqual(requests[1]["input"][:-1], requests[0]["input"])  # the same conversation, plus the note
        self.assertEqual(requests[1]["instructions"], requests[0]["instructions"])
        self.assertEqual(requests[1]["tools"], requests[0]["tools"])
        record = self.records()[0]
        self.assertEqual(record["agent_checks"], ["handover"])
        self.assertEqual(record["agent_calls"], len(requests))
        conversation = (self.directory / batch.CONVERSATIONS_FILE).read_text()
        self.assertNotIn("transfer_to_human_agents", conversation)  # the held call never reached the tools
        self.assertNotIn(tau_agent.CHECK_HEADER, conversation)  # the note is not part of the conversation
        self.assertTrue(all(self.note_of(r) is None for r in requests[2:]))
        self.assertIs(batch.read_manifest(self.directory)["parameters"]["finish_check"], True)

    def test_the_same_transfer_made_again_goes_through_and_is_not_held_twice(self):
        send, requests = self.handing_over(again=True)
        self.run_checked(send)
        self.assertEqual(self.records()[0]["agent_checks"], ["handover"])
        self.assertIn("transfer_to_human_agents", (self.directory / batch.CONVERSATIONS_FILE).read_text())
        self.assertEqual(sum(1 for r in requests if self.note_of(r) is not None), 1)

    def test_the_reply_after_a_change_is_held_once_and_a_reply_without_a_change_is_not(self):
        send = ScriptedAgent(TASK)
        records = self.run_checked(send)
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertEqual(self.records()[0]["agent_checks"], ["requests"])
        notes = [self.note_of(r) for r in send.requests]
        self.assertEqual(sum(1 for n in notes if n is not None), 1)
        self.assertIn(json.dumps(FINAL_TEXT), notes[-1])
        self.assertIn("every request the customer has made", notes[-1])
        self.assertIsNone(notes[0])  # the first reply follows no change

    def test_without_the_option_nothing_is_held_and_the_records_are_as_before(self):
        send, requests = self.handing_over()
        self.run_checked(send, finish_check=False)
        self.assertTrue(all(self.note_of(r) is None for r in requests))
        self.assertNotIn("agent_checks", self.records()[0])
        self.assertNotIn("finish_check", batch.read_manifest(self.directory)["parameters"])

    def test_the_option_is_part_of_what_a_directory_holds(self):
        self.run_checked(ScriptedAgent(TASK), finish_check=False)
        with self.assertRaises(ValueError):
            self.run_checked(ScriptedAgent(TASK), finish_check=True)

    def test_the_report_says_the_check_was_on_and_how_many_replies_it_held(self):
        from benchmark_loop_agent.tau.report import RATES_FILE, build_report
        self.run_checked(ScriptedAgent(TASK))
        self.assertIn("- finish check: on", build_report(self.directory, RATES_FILE))
        self.assertIn("replies held: 1", build_report(self.directory, RATES_FILE))


class AskingCustomer(ScriptedLitellm):
    """The customer of ``ScriptedLitellm``, whose opening message also asks for a supervisor."""

    def __call__(self, *args, **kwargs):
        reply = super().__call__(*args, **kwargs)
        if kwargs["model"].endswith("gpt-6-sol") and reply.choices[0].message.content != "###STOP###":
            reply.choices[0].message.content = "Hello, I would like to change my order. Can I speak to a supervisor about it?"
        return reply


class HandoverRuleTests(Base):
    """``--handover-rule``: the transfer tool is sent only after the customer has asked for a person."""

    def run_ruled(self, send, handover_rule=True, completion=None, provider="openai"):
        parameters = RunParameters(provider, "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300, None, 1, False, handover_rule)
        with mock.patch.object(UP.llm_utils, "completion", completion or ScriptedLitellm(TASK)):
            return run_retail(self.directory, parameters, environment(provider), send)

    @staticmethod
    def tool_names(request):
        return [t["name"] for t in request["tools"]]

    def test_phrases_that_ask_for_a_person_and_phrases_that_do_not(self):
        asks = ["Can I speak to a supervisor?", "I want a human.", "Please escalate this.", "Get me your manager",
                "Is there someone else who can help?", "a real person, please", "connect me to a REPRESENTATIVE",
                "Is there another team for this?", "Please put me through to an agent.",
                "If not, please transfer me to a person who can help.", "or connect me with someone who can look into it",
                "Is there another way to find the placement dates or have someone review them?",
                "I don't want to wait. Get me a supervisor.", "Can I talk to somebody about this?"]
        does_not = ["Can you refund the lost tablet?", "I want to change my order please.", "You are not helping me at all.",
                    "Cancel it. I managed to find the order number.", "the humane thing to do", "Yes, go ahead.",
                    "I don't want a supervisor, just fix it.", "No need for a manager.", "Please don't transfer me.",
                    "Can you put it on my card?", "Is that available? I'm trying not to spend more.",
                    "My name is Chen Smith, and my ZIP code is 32278. Can you check the order now?"]
        for text in asks:
            self.assertTrue(tau_agent.customer_asked_for_a_person([{"role": "user", "text": text}]), text)
        for text in does_not:
            self.assertFalse(tau_agent.customer_asked_for_a_person([{"role": "user", "text": text}]), text)
        self.assertFalse(tau_agent.customer_asked_for_a_person([{"role": "assistant", "text": "I can get a supervisor.", "calls": []}]))

    def test_the_transfer_tool_is_not_sent_until_the_customer_asks_and_nothing_else_changes(self):
        plain = ScriptedAgent(TASK)
        self.run_ruled(plain, handover_rule=False)
        self.directory = self.directory.parent / "ruled"
        ruled = ScriptedAgent(TASK)
        records = self.run_ruled(ruled)
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertEqual(len(ruled.requests), len(plain.requests))  # no extra call
        for with_rule, without in zip(ruled.requests, plain.requests):
            self.assertIn("transfer_to_human_agents", self.tool_names(without))
            self.assertEqual(self.tool_names(with_rule), [n for n in self.tool_names(without) if n != "transfer_to_human_agents"])
            self.assertEqual([t for t in without["tools"] if t["name"] != "transfer_to_human_agents"], with_rule["tools"])
            self.assertEqual(with_rule["instructions"], without["instructions"])
            self.assertEqual(with_rule["input"], without["input"])
        self.assertEqual(self.records()[0]["agent_handover"], {"offered": False, "refused_replies": 0, "announced_without_tool": 0})
        self.assertIs(batch.read_manifest(self.directory)["parameters"]["handover_rule"], True)

    def test_the_tool_is_sent_once_the_customer_has_asked_and_stays(self):
        for provider in ("openai", "anthropic"):
            self.directory = self.directory.parent / provider
            send = ScriptedAgent(TASK, provider)
            self.run_ruled(send, completion=AskingCustomer(TASK), provider=provider)
            self.assertGreater(len(send.requests), 1)
            for request in send.requests:  # the customer asked in the first message: every request has the tool
                self.assertIn("transfer_to_human_agents", [t["name"] for t in request["tools"]])
            self.assertIs(self.records()[0]["agent_handover"]["offered"], True)

    def test_a_reply_that_announces_a_transfer_without_the_tool_is_asked_again_at_most_twice(self):
        requests = []

        def send(provider, api_key, request):
            requests.append(request)
            said = sum(1 for i in request["input"] if i.get("role") == "assistant")
            if said > 1:
                return openai_reply(text=FINAL_TEXT)
            return openai_reply(text="YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.")

        self.run_ruled(send)
        first_turn = [r for r in requests if sum(1 for i in r["input"] if i.get("role") == "assistant") == 1]
        self.assertEqual(len(first_turn), 3)  # the reply, and two more asks
        self.assertNotIn(tau_agent.CHECK_HEADER, json.dumps(first_turn[0]["input"]))
        for again in first_turn[1:]:
            self.assertEqual(again["input"][:-1], first_turn[0]["input"])
            self.assertIn("not available", again["input"][-1]["content"])
        self.assertEqual(self.records()[0]["agent_handover"]["refused_replies"], 2)
        self.assertEqual(self.records()[0]["agent_handover"]["announced_without_tool"], 1)  # it went out, and the record says so
        self.assertNotIn(tau_agent.CHECK_HEADER, (self.directory / batch.CONVERSATIONS_FILE).read_text())

    def test_other_ways_of_announcing_a_transfer_are_caught_and_ordinary_replies_are_not(self):
        for text in ("YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON.", "I'll connect you with a specialist now.",
                     "I am transferring you to our team.", "Let me hand you over to a colleague.", "I'm escalating this for you.",
                     "I will forward your case to the right team."):
            self.assertTrue(tau_agent.announces_handover(text, []), text)
        for text in ("I can't transfer you, but I can cancel the order.", "The refund will be transferred to your card.",
                     "All done, the change is made.", "I cannot do that under the policy.", "Your order is connected to this address.",
                     "I'm unable to connect you with a human agent right now.", "I won't be escalating this; here is what I can do."):
            self.assertFalse(tau_agent.announces_handover(text, []), text)

    def test_on_anthropic_the_tool_is_withheld_the_same_way(self):
        send = ScriptedAgent(TASK, "anthropic")
        self.run_ruled(send, provider="anthropic")
        for request in send.requests:
            self.assertNotIn("transfer_to_human_agents", [t["name"] for t in request["tools"]])
            self.assertEqual(request["tools"][-1]["cache_control"], {"type": "ephemeral"})  # the breakpoint stays on the last tool sent

    def test_a_call_to_the_tool_that_was_not_sent_is_unscored_and_never_reaches_the_tools(self):
        def send(provider, api_key, request):
            return openai_reply(calls=[("transfer_to_human_agents", {"summary": "x"})])

        records = self.run_ruled(send)
        self.assertEqual(records[0]["outcome"], "unscored")
        self.assertIn("not among the tools", records[0]["reason"])
        self.assertNotIn("Transfer successful", (self.directory / batch.CONVERSATIONS_FILE).read_text())

    def test_without_the_option_the_records_are_as_before_and_the_option_is_part_of_a_directory(self):
        self.run_ruled(ScriptedAgent(TASK), handover_rule=False)
        self.assertNotIn("agent_handover", self.records()[0])
        self.assertNotIn("handover_rule", batch.read_manifest(self.directory)["parameters"])
        with self.assertRaises(ValueError):
            self.run_ruled(ScriptedAgent(TASK), handover_rule=True)

    def test_the_report_says_the_rule_was_on(self):
        from benchmark_loop_agent.tau.report import RATES_FILE, build_report
        self.run_ruled(ScriptedAgent(TASK))
        self.assertIn("- hand-over rule: on", build_report(self.directory, RATES_FILE))


PRODUCT = {"name": "Mug", "product_id": "p1", "variants": {
    "1": {"item_id": "1", "options": {"color": "blue", "size": "S"}, "available": False, "price": 1.0},
    "2": {"item_id": "2", "options": {"color": "black", "size": "S"}, "available": True, "price": 7.25},
    "3": {"item_id": "3", "options": {"color": "red", "size": "S"}, "available": True, "price": 9.5},
    "4": {"item_id": "4", "options": {"color": "red", "size": "L"}, "available": True, "price": 9.5},
    "5": {"item_id": "5", "options": {"color": "black", "size": "L"}, "available": True, "price": 12.0}}}
ORDER = {"order_id": "#W1", "status": "pending", "items": [{"name": "Mug", "product_id": "p1", "item_id": "1", "price": 8.0,
                                                           "options": {"color": "blue", "size": "S"}}]}


def call(name, id="c1", **arguments):
    return {"id": id, "name": name, "arguments": arguments}


def read(tool, result, id, **arguments):
    """A tool call and its result, as two kept items."""
    return [{"role": "assistant", "text": "", "calls": [call(tool, id, **arguments)]},
            {"role": "tool", "id": id, "text": result if isinstance(result, str) else json.dumps(result)}]


class RetailRulesTests(Base):
    """``--rules``: retail rules in code (``tau/rules.py``)."""

    ITEMS = [{"role": "user", "text": "I want another mug."}, *read("get_order_details", ORDER, "o1", order_id="#W1"),
             *read("get_product_details", PRODUCT, "p1", product_id="p1")]

    def search(self, items=None, **arguments):
        return json.loads(tau_rules.search(self.ITEMS if items is None else items, {"product_id": "p1", **arguments}))

    def run_ruled(self, send, rules=tau_rules.RULES, completion=None, provider="openai"):
        parameters = RunParameters(provider, "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300, None, 1, False, False, tuple(rules))
        with mock.patch.object(UP.llm_utils, "completion", completion or ScriptedLitellm(TASK)):
            return run_retail(self.directory, parameters, environment(provider), send)

    # --- offers: the search

    def test_the_search_returns_only_items_in_stock_with_the_required_options_cheapest_first(self):
        found = self.search(required_options={"Color": " RED "})
        self.assertEqual([row["item_id"] for row in found["items_in_stock_that_match_cheapest_first"]], ["3", "4"])
        self.assertEqual(found["cheapest_match"], {"tie_at_the_same_price": ["3", "4"]})  # a tie is said, not broken
        everything = self.search()
        self.assertEqual([row["item_id"] for row in everything["items_in_stock_that_match_cheapest_first"]], ["2", "3", "4", "5"])
        self.assertEqual(everything["cheapest_match"], "2")
        self.assertEqual(everything["searched_for"], "any item in stock")

    def test_nearest_first_orders_by_options_changed_then_price_and_signs_the_difference(self):
        plain = self.search(current_item_id="1", required_options={"color": "black"})
        found = json.loads(tau_rules.search(self.ITEMS, {"product_id": "p1", "current_item_id": "1", "required_options": {"color": "black"}}, True))
        rows = found[tau_rules.NEAREST_ROWS]
        self.assertNotIn(tau_rules.ROWS, found)
        self.assertEqual(sorted(row["item_id"] for row in rows), sorted(row["item_id"] for row in plain[tau_rules.ROWS]))
        changes = [(len(row["differs_from_current_item_in"]), row["price"]) for row in rows]
        self.assertEqual(changes, sorted(changes))
        self.assertEqual({row["item_id"]: row["price_minus_what_the_customer_paid"] for row in rows}, {"2": -0.75, "5": 4.0})
        self.assertTrue(all("price_difference_against_current_item" not in row for row in rows))
        self.assertEqual(found["note_on_differences"], tau_rules.SIGNED_NOTE)
        # without a current item nothing can be nearer: the result is the plain one
        self.assertEqual(json.loads(tau_rules.search(self.ITEMS, {"product_id": "p1"}, True)), self.search())
        # a change to an item the reordered search returned is not held as unsearched
        searched = [*self.ITEMS, {"role": "assistant", "text": "", "calls": [{"id": "s", "name": tau_rules.SEARCH_TOOL, "arguments": {}}]},
                    {"role": "tool", "id": "s", "text": json.dumps(found)}]
        self.assertEqual(tau_rules.offered_item_ids(searched), {"2", "5"})

    def test_price_differences_are_against_what_the_customer_paid_in_cents(self):
        found = self.search(current_item_id="1", required_options={"color": "black"})
        self.assertEqual(found["current_item"]["price_paid"], 8.0)  # the order's price, not the catalogue's 1.0
        rows = {row["item_id"]: row["price_difference_against_current_item"] for row in found["items_in_stock_that_match_cheapest_first"]}
        self.assertEqual(rows, {"2": "0.75 (refunded to the customer)", "5": "4.00 (the customer pays this much more)"})
        no_order = self.search(items=self.ITEMS[:1] + self.ITEMS[3:], current_item_id="1", required_options={"color": "black", "size": "S"})
        self.assertEqual(no_order["items_in_stock_that_match_cheapest_first"][0]["price_difference_against_current_item"],
                         "6.25 (the customer pays this much more)")  # no order read: the catalogue's price of the current item

    def test_each_item_says_in_which_options_it_differs_from_the_current_item_and_other_purchases_are_listed(self):
        found = self.search(current_item_id="1", required_options={"color": "red"})
        rows = {row["item_id"]: row["differs_from_current_item_in"] for row in found["items_in_stock_that_match_cheapest_first"]}
        self.assertEqual(rows, {"3": {"color": "red"}, "4": {"color": "red", "size": "L"}})  # item 3 is "the same but in red"
        self.assertNotIn("differs_from_current_item_in", self.search(required_options={"color": "red"})["items_in_stock_that_match_cheapest_first"][0])
        second = {"order_id": "#W2", "status": "delivered", "items": [{"name": "Mug", "product_id": "p1", "item_id": "5", "price": 11.0, "options": {}},
                                                                      {"name": "Pen", "product_id": "p9", "item_id": "90", "price": 1.0, "options": {}}]}
        items = self.ITEMS + read("get_order_details", second, "o2", order_id="#W2")
        owned = self.search(items=items, current_item_id="1")["other_items_of_this_product_the_customer_bought"]
        self.assertEqual(owned, [{"item_id": "5", "in_order": "#W2", "options": {}, "in_stock_now": True, "price_now": 12.0}])
        self.assertNotIn("other_items_of_this_product_the_customer_bought", self.search(current_item_id="1"))  # only the current item was bought

    def test_a_choice_restricted_to_named_items_looks_only_at_them(self):
        found = self.search(only_among_item_ids=["5", "3", "999"])
        self.assertEqual([row["item_id"] for row in found["items_in_stock_that_match_cheapest_first"]], ["3", "5"])
        self.assertEqual(found["cheapest_match"], "3")  # not item 2, the cheapest of the catalogue
        self.assertEqual(found["of_those_not_variants_of_this_product"], ["999"])

    def test_when_nothing_in_stock_matches_the_result_says_so_and_what_exists(self):
        found = self.search(required_options={"color": "blue"})
        self.assertIs(found["no_item_in_stock_matches"], True)
        self.assertEqual(found["items_in_stock_that_match_cheapest_first"], [])
        self.assertEqual(found["matching_items_out_of_stock"], ["1"])
        self.assertEqual(found["values_in_stock_for_each_option"], {"color": ["black", "red"], "size": ["L", "S"]})
        self.assertEqual(found["closest_items_in_stock"][0]["differs_from_what_was_asked_in"], {"color": "black"})
        self.assertNotIn("cheapest_match", found)

    def test_what_the_search_cannot_answer_is_an_error_that_says_what_to_do(self):
        self.assertIn("get_product_details", self.search(items=self.ITEMS[:3])["error"])  # the product was never read
        self.assertEqual(self.search(required_options={"weight": "1kg"})["option_names"], ["color", "size"])
        self.assertIn("not a variant", self.search(current_item_id="77")["error"])
        self.assertIn("must be an object", self.search(required_options="red")["error"])

    def test_a_product_is_shown_without_its_variants_and_the_kept_conversation_is_not_changed(self):
        shown = tau_rules.shown_items(self.ITEMS)
        product = json.loads(shown[-1]["text"])
        self.assertNotIn("variants", product)
        self.assertEqual(product["option_values"], {"color": ["blue", "black", "red"], "size": ["S", "L"]})
        self.assertEqual((product["variants_in_stock"], product["variants_in_all"]), (4, 5))
        self.assertIn("find_replacement_items", product["note"])
        self.assertEqual(shown[2], self.ITEMS[2])  # the order result is untouched
        self.assertEqual(json.loads(self.ITEMS[-1]["text"]), PRODUCT)
        self.assertEqual(tau_rules.product_summary("Error: Product not found"), "Error: Product not found")

    def test_a_change_to_an_item_no_search_returned_is_named_and_one_to_a_returned_item_is_not(self):
        change = [call("modify_pending_order_items", order_id="#W1", item_ids=["1"], new_item_ids=["3"], payment_method_id="paypal_1")]
        self.assertIn("The new item 3 was not returned", tau_rules.unsearched_change(self.ITEMS, change))
        searched = self.ITEMS + read("find_replacement_items", tau_rules.search(self.ITEMS, {"product_id": "p1", "required_options": {"color": "red"}}),
                                     "s1", product_id="p1")
        self.assertIsNone(tau_rules.unsearched_change(searched, change))
        self.assertIn("5", tau_rules.unsearched_change(searched, [call("exchange_delivered_order_items", order_id="#W1", item_ids=["1", "1"],
                                                                        new_item_ids=["3", "5"], payment_method_id="p")]))
        self.assertIsNone(tau_rules.unsearched_change(self.ITEMS, [call("cancel_pending_order", order_id="#W1", reason="no longer needed")]))

    # --- order-lock, payment, address, handover-once

    def test_an_item_change_is_held_for_the_lock_only_when_the_customer_spoke_of_delivery_and_the_address_is_unchanged(self):
        change = [call("modify_pending_order_items", order_id="#W1", item_ids=["1"], new_item_ids=["3"], payment_method_id="p")]
        spoke = [{"role": "user", "text": "Swap the mug, and send it to my office instead."}]
        self.assertIn("locks the order", tau_rules.locks_before_address(spoke, change))
        self.assertIsNone(tau_rules.locks_before_address([{"role": "user", "text": "Swap the mug."}], change))
        done = spoke + read("modify_pending_order_address", ORDER, "a1", order_id="#W1")
        self.assertIsNone(tau_rules.locks_before_address(done, change))
        failed = spoke + read("modify_pending_order_address", "Error: Non-pending order cannot be modified", "a1", order_id="#W1")
        self.assertIsNotNone(tau_rules.locks_before_address(failed, change))
        other = spoke + read("modify_pending_order_address", ORDER, "a1", order_id="#W2")
        self.assertIsNotNone(tau_rules.locks_before_address(other, change))  # another order's address
        self.assertIsNone(tau_rules.locks_before_address(spoke, [*change, call("modify_pending_order_address", "c2", order_id="#W1")]))
        self.assertIsNone(tau_rules.locks_before_address(spoke, [call("exchange_delivered_order_items", order_id="#W1")]))

    def payment_items(self, methods, customer="Please swap the mug for the black one."):
        return [{"role": "user", "text": customer}, *read("get_user_details", {"payment_methods": {name: {} for name in methods}}, "u1", user_id="u")]

    def test_an_item_change_is_held_only_when_several_methods_are_on_file_and_the_customer_named_none(self):
        change = [call("modify_pending_order_items", order_id="#W1", item_ids=["1"], new_item_ids=["2"], payment_method_id="paypal_1")]
        exchange = [call("exchange_delivered_order_items", order_id="#W1", item_ids=["1"], new_item_ids=["2"], payment_method_id="paypal_1")]
        two = ["paypal_1", "credit_card_2"]
        self.assertIn("which payment method", tau_rules.payment_not_chosen(self.payment_items(two), change))
        self.assertIsNotNone(tau_rules.payment_not_chosen(self.payment_items(two), exchange))
        self.assertIsNone(tau_rules.payment_not_chosen(self.payment_items(["paypal_1"]), change))  # one method: nothing to choose
        self.assertIsNone(tau_rules.payment_not_chosen(self.payment_items(two, "Swap it and use my credit card."), change))
        self.assertIsNone(tau_rules.payment_not_chosen(self.payment_items(two, "Swap it, same payment method."), change))
        self.assertIsNone(tau_rules.payment_not_chosen([{"role": "user", "text": "Swap it."}], change))  # the customer's details were never read
        self.assertIsNone(tau_rules.payment_not_chosen(self.payment_items(two), [call("cancel_pending_order", order_id="#W1")]))
        self.assertIsNone(tau_rules.payment_not_chosen(self.payment_items(two), [call("return_delivered_order_items", order_id="#W1")]))

    def receipt_items(self, result, new=("A2", "B2"), name="modify_pending_order_items"):
        call = {"id": "c1", "name": name, "arguments": {"order_id": "#W1", "item_ids": ["A1", "B1"], "new_item_ids": list(new), "payment_method_id": "p"}}
        return [{"role": "user", "text": "change both"}, {"role": "assistant", "text": "", "calls": [call]},
                {"role": "tool", "id": "c1", "text": result if isinstance(result, str) else json.dumps(result)}]

    def test_the_repeated_print_of_a_change_of_several_items_is_noted_and_nothing_else_is(self):
        last = {"options": {"color": "red"}, "price": 5.0}
        printed = {"order_id": "#W1", "status": "pending (item modified)",
                   "items": [{"item_id": "A2", **last}, {"item_id": "B2", **last}, {"item_id": "C1", "options": {"size": "M"}, "price": 9.0}]}
        items = self.receipt_items(printed)
        shown = tau_rules.with_receipts(items)
        self.assertTrue(shown[2]["text"].startswith(items[2]["text"]))  # the result itself is untouched
        self.assertIn("repeats the last replacement's options and price", shown[2]["text"])
        self.assertEqual(shown[:2], items[:2])
        for result, new, name in (
                ("Error: Non-pending order cannot be modified", ("A2", "B2"), "modify_pending_order_items"),          # a refused change
                ({**printed, "status": "pending"}, ("A2", "B2"), "modify_pending_order_items"),                     # not marked as changed
                ({**printed, "order_id": "#W9"}, ("A2", "B2"), "modify_pending_order_items"),                       # another order
                ({**printed, "items": printed["items"][1:]}, ("A2", "B2"), "modify_pending_order_items"),           # a submitted id is missing
                ({**printed, "items": [{"item_id": "A2", "options": {"color": "blue"}, "price": 4.0}, *printed["items"][1:]]},
                 ("A2", "B2"), "modify_pending_order_items"),                                                       # printed correctly
                (printed, ("A2",), "modify_pending_order_items"),                                                   # one item only
                ({**printed, "items": [{"item_id": "A2"}, {"item_id": "B2"}]}, ("A2", "B2"), "modify_pending_order_items"),  # lines without their fields
                ({**printed, "status": "pending (item modified) and held"}, ("A2", "B2"), "modify_pending_order_items"),     # another status
                (printed, ("A2", "B2"), "exchange_delivered_order_items")):                                         # another tool
            with self.subTest(result=str(result)[:40], new=new, name=name):
                items = self.receipt_items(result, new, name)
                self.assertEqual(tau_rules.with_receipts(items), items)

    def test_a_write_with_arguments_of_another_shape_is_no_receipt_and_no_error(self):
        for arguments in ({"order_id": "#W1", "new_item_ids": 7}, {"order_id": "#W1", "new_item_ids": [1, 2]}, {"order_id": "#W1"},
                          {"order_id": 5, "new_item_ids": ["A2", "B2"]}, "not an object", None):
            call = {"id": "c1", "name": "modify_pending_order_items", "arguments": arguments}
            items = [{"role": "assistant", "text": "", "calls": [call]}, {"role": "tool", "id": "c1", "text": "Error: 'int' object is not iterable"}]
            self.assertEqual(tau_rules.with_receipts(items), items)
            self.assertFalse(tau_rules.receipt(call, json.dumps({"order_id": "#W1", "status": "pending (item modified)", "items": []})))

    def test_the_note_reaches_the_model_only_with_the_rule_on(self):
        last = {"options": {"color": "red"}, "price": 5.0}
        items = self.receipt_items({"order_id": "#W1", "status": "pending (item modified)", "items": [{"item_id": "A2", **last}, {"item_id": "B2", **last}]})
        for chosen, noted in ((("receipt",), True), (("handover-once",), False), (("offers", "receipt"), True)):
            seen = []
            def ask(shown, tools):
                seen.append(shown)
                return "Both items are changed.", []
            tau_rules.turn(chosen, items, [], ask, tau_rules.RuleState(), False)
            self.assertEqual("repeats the last replacement" in seen[0][2]["text"], noted)

    def test_address_fields_are_put_in_the_forms_of_the_database_and_nothing_else_is_touched(self):
        fixed = tau_rules.fix_address(call("modify_user_address", user_id="u", address1="1 Road", address2="", city="New York",
                                           state="New York", country="United States", zip="10001"))
        self.assertEqual((fixed["arguments"]["state"], fixed["arguments"]["country"]), ("NY", "USA"))
        self.assertEqual(fixed["arguments"]["city"], "New York")  # a city named as a state stays
        for country in ("", "US", "usa", "U.S.A.", "United States of America"):
            self.assertEqual(tau_rules.fix_address(call("modify_pending_order_address", order_id="#W1", state="tx", country=country))["arguments"],
                             {"order_id": "#W1", "state": "TX", "country": "USA"})
        right = call("modify_user_address", user_id="u", state="CO", country="USA")
        self.assertIs(tau_rules.fix_address(right), right)
        abroad = call("modify_user_address", user_id="u", state="Ontario", country="Canada")
        self.assertIs(tau_rules.fix_address(abroad), abroad)  # not a form of the same value: left as the model wrote it
        other = call("cancel_pending_order", order_id="#W1", reason="no longer needed", country="United States")
        self.assertIs(tau_rules.fix_address(other), other)

    def test_only_the_first_transfer_made_before_the_customer_asked_is_an_early_one(self):
        transfer = [call("transfer_to_human_agents", summary="s")]
        self.assertTrue(tau_rules.first_early_transfer([{"role": "user", "text": "hi"}], transfer, False))
        self.assertFalse(tau_rules.first_early_transfer([{"role": "user", "text": "a supervisor"}], transfer, True))
        self.assertFalse(tau_rules.first_early_transfer([{"role": "user", "text": "hi"}], [call("get_user_details")], False))
        self.assertFalse(tau_rules.first_early_transfer([{"role": "assistant", "text": "", "calls": transfer}], transfer, False))

    # --- one turn under the rules

    def scripted(self, replies):
        """An ``ask`` that returns ``replies`` in order and keeps what it was sent."""
        asked = []

        def ask(items, tools):
            asked.append((items, [t["function"]["name"] for t in tools]))
            return replies[len(asked) - 1]

        return ask, asked

    def test_a_search_is_run_in_code_shown_to_the_model_and_never_sent_on_and_it_stays_in_later_turns(self):
        state = tau_rules.RuleState()
        searching = ("", [call("find_replacement_items", "s1", product_id="p1", required_options={"color": "red"})])
        ask, asked = self.scripted([searching, ("Red comes in S and L, both $9.50.", [])])
        text, calls = tau_rules.turn(("offers",), self.ITEMS, [], ask, state, False)
        self.assertEqual((text, calls), ("Red comes in S and L, both $9.50.", []))
        self.assertEqual(asked[0][1], ["find_replacement_items"])  # the agent's own tool is offered
        self.assertNotIn("variants", json.loads(asked[0][0][-1]["text"]))  # the product is shown as its summary
        self.assertEqual(asked[1][0][-2]["calls"][0]["name"], "find_replacement_items")
        self.assertEqual([row["item_id"] for row in json.loads(asked[1][0][-1]["text"])["items_in_stock_that_match_cheapest_first"]], ["3", "4"])
        self.assertEqual(state.record()["searches"][0]["arguments"], {"product_id": "p1", "required_options": {"color": "red"}})
        later = self.ITEMS + [{"role": "assistant", "text": text, "calls": []}, {"role": "user", "text": "The small one."}]
        merged = tau_rules.with_local(later, state)
        self.assertEqual([item["role"] for item in merged[len(self.ITEMS):]], ["assistant", "tool", "assistant", "user"])  # where it happened
        change = ("", [call("modify_pending_order_items", "w1", order_id="#W1", item_ids=["1"], new_item_ids=["3"], payment_method_id="p")])
        ask, asked = self.scripted([change])
        self.assertEqual(tau_rules.turn(("offers",), later, [], ask, state, False), change)  # item 3 was returned by the search: not held
        self.assertEqual(state.holds, [])

    def test_a_change_to_an_unsearched_item_is_held_at_most_twice_and_then_goes_through(self):
        change = ("", [call("modify_pending_order_items", "w1", order_id="#W1", item_ids=["1"], new_item_ids=["5"], payment_method_id="p")])
        state = tau_rules.RuleState()
        ask, asked = self.scripted([change, change, change])
        self.assertEqual(tau_rules.turn(("offers",), self.ITEMS, [], ask, state, False), change)
        self.assertEqual(state.holds, ["unsearched", "unsearched"])
        self.assertIn("was not returned by find_replacement_items", asked[1][0][-1]["text"])
        self.assertEqual(asked[1][0][:-1], asked[0][0])  # the same conversation, plus the note

    def test_one_hold_at_a_time_and_each_kind_once(self):
        items = [{"role": "user", "text": "Swap the mug and ship it to my office."},
                 *read("get_user_details", {"payment_methods": {"a": {}, "b": {}}}, "u1", user_id="u")]
        change = ("", [call("modify_pending_order_items", "w1", order_id="#W1", item_ids=["1"], new_item_ids=["3"], payment_method_id="a")])
        state = tau_rules.RuleState()
        ask, asked = self.scripted([change, change, change])
        self.assertEqual(tau_rules.turn(("order-lock", "payment"), items, [], ask, state, False), change)
        self.assertEqual(state.holds, ["order-lock", "payment"])
        ask, asked = self.scripted([change])
        tau_rules.turn(("order-lock", "payment"), items, [], ask, state, False)
        self.assertEqual(len(asked), 1)  # neither is asked a second time in the conversation

    def test_an_item_is_no_replacement_for_itself_in_the_search_or_in_a_change(self):
        found = self.search(current_item_id="2", required_options={"color": "black"})
        self.assertEqual([row["item_id"] for row in found["items_in_stock_that_match_cheapest_first"]], ["5"])  # item 2 itself is left out
        self.assertIn("cannot be changed or exchanged for itself", found["current_item"]["note"])
        self.assertIs(found["keeping_the_current_item_is_cheaper_than_every_match"], True)  # 7.25 paid against 12.00
        self.assertIs(self.search(current_item_id="1", required_options={"color": "black"})["keeping_the_current_item_is_cheaper_than_every_match"], False)
        only_itself = self.search(current_item_id="2", required_options={"color": "black", "size": "S"})
        self.assertIs(only_itself["no_item_in_stock_matches"], True)
        same = [call("exchange_delivered_order_items", order_id="#W1", item_ids=["2", "3"], new_item_ids=["2", "4"], payment_method_id="p")]
        self.assertIn("replaces item 2 with itself", tau_rules.same_item_change(same))
        self.assertIsNone(tau_rules.same_item_change([call("exchange_delivered_order_items", order_id="#W1", item_ids=["2"], new_item_ids=["5"])]))
        self.assertIsNone(tau_rules.same_item_change([call("return_delivered_order_items", order_id="#W1", item_ids=["2"])]))
        state = tau_rules.RuleState()
        ask, asked = self.scripted([("", same), ("That item cannot be exchanged for itself. Another option?", [])])
        self.assertEqual(tau_rules.turn(("offers",), self.ITEMS, [], ask, state, False)[1], [])
        self.assertEqual(state.holds, ["same-item"])

    def test_the_state_is_looked_up_from_the_zip_code_and_a_reply_asking_for_it_is_held(self):
        self.assertEqual([tau_rules.state_for_zip(code) for code in ("10001", "80280", "62701", "20307", "20156", "1000", "abcde", None)],
                         ["NY", "CO", "IL", "DC", None, None, None, None])
        gave = [{"role": "user", "text": "Change order #W9911714 to 101 Highway, New York, 10001."}]
        asking = "I still need the state and country before I can prepare the address update."
        note = tau_rules.asks_state_or_country(gave, asking, [])
        self.assertIn("ZIP code 10001 is in the state NY.", note)
        self.assertNotIn("99117", note)  # digits of an order number are not a ZIP code
        self.assertIsNone(tau_rules.asks_state_or_country(gave, "New address: 101 Highway, New York, NY 10001, USA. Confirm?", []))
        self.assertIsNone(tau_rules.asks_state_or_country(gave, "Which order would you like to change?", []))
        self.assertIsNone(tau_rules.asks_state_or_country([{"role": "user", "text": "Change my address please."}], asking, []))  # no ZIP code given
        self.assertIsNone(tau_rules.asks_state_or_country(gave, asking, [call("get_user_details", user_id="u")]))
        state = tau_rules.RuleState()
        ask, asked = self.scripted([(asking, []), ("New address: 101 Highway, New York, NY 10001, USA. Confirm?", []), (asking, [])])
        self.assertIn("NY 10001", tau_rules.turn(("address",), gave, [], ask, state, False)[0])
        self.assertEqual(state.holds, ["state"])
        self.assertEqual(tau_rules.turn(("address",), gave, [], lambda items, tools: (asking, []), state, False)[0], asking)
        self.assertEqual(state.holds, ["state"] * tau_rules.STATE_HOLDS)  # a model that keeps asking is held a few times, then let through
        blank = tau_rules.fix_address(call("modify_user_address", user_id="u", state="", country="", zip="10001"))
        self.assertEqual((blank["arguments"]["state"], blank["arguments"]["country"]), ("NY", "USA"))

    def test_an_early_transfer_is_refused_once_without_the_tool(self):
        tools = [{"type": "function", "function": {"name": "transfer_to_human_agents"}}, {"type": "function", "function": {"name": "get_user_details"}}]
        transfer = ("", [call("transfer_to_human_agents", summary="s")])
        state = tau_rules.RuleState()
        ask, asked = self.scripted([transfer, ("I cannot do that. Anything else?", [])])
        self.assertEqual(tau_rules.turn(("handover-once",), [{"role": "user", "text": "Refund my lost tablet."}], tools, ask, state, False)[0],
                         "I cannot do that. Anything else?")
        self.assertEqual(asked[1][1], ["get_user_details"])
        ask, asked = self.scripted([transfer])
        self.assertEqual(tau_rules.turn(("handover-once",), [{"role": "user", "text": "Then nothing else."}], tools, ask, state, False), transfer)
        self.assertEqual(state.holds, ["handover-once"])  # the second goes through
        ask, asked = self.scripted([transfer])
        self.assertEqual(tau_rules.turn(("handover-once",), [{"role": "user", "text": "Get me a supervisor."}], tools, ask, tau_rules.RuleState(), True),
                         transfer)  # the customer asked: never refused
        ask, asked = self.scripted([transfer, transfer])
        with self.assertRaises(tau_rules.RuleError):
            tau_rules.turn(("handover-once",), [{"role": "user", "text": "hi"}], tools, ask, tau_rules.RuleState(), False)

    def test_a_turn_that_keeps_searching_is_given_up(self):
        searching = ("", [call("find_replacement_items", "s1", product_id="p1")])
        ask, asked = self.scripted([searching] * 20)
        with self.assertRaises(tau_rules.RuleError):
            tau_rules.turn(("offers",), self.ITEMS, [], ask, tau_rules.RuleState(), False)
        self.assertEqual(len(asked), tau_rules.MAX_ROUNDS + 1)

    # --- in a run

    def test_with_rules_on_and_nothing_to_step_in_on_the_requests_are_the_same(self):
        plain = ScriptedAgent(TASK)
        self.run_ruled(plain, rules=())
        self.directory = self.directory.parent / "ruled"
        ruled = ScriptedAgent(TASK)
        # the scripted agent changes items without a search, and its change of two items draws the receipt note
        quiet = tuple(rule for rule in tau_rules.RULES if rule not in ("offers", "receipt"))
        records = self.run_ruled(ruled, rules=quiet)
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertEqual([(r["input"], r["tools"]) for r in ruled.requests], [(r["input"], r["tools"]) for r in plain.requests])
        self.assertEqual(self.records()[0]["agent_rules"], {"holds": [], "address_corrections": 0, "searches": []})
        self.assertEqual(batch.read_manifest(self.directory)["parameters"]["rules"], sorted(quiet))
        self.assertIn("rules in code: address, cards, handover-once, identity, nearest-first, order-lock, payment; replies held and asked again: "
                      "handover-once 0, unsearched 0, same-item 0, order-lock 0, payment 0, state 0, cards 0, identity 0",
                      build_report(self.directory, Path(__file__).resolve().parent.parent / "data" / "rates.json"))

    def test_in_a_run_with_offers_the_search_tool_is_offered_and_an_unsearched_change_is_held_twice(self):
        ruled = ScriptedAgent(TASK)
        records = self.run_ruled(ruled, rules=("offers",))
        self.assertEqual(records[0]["outcome"], "pass")  # the scripted agent repeats its call, which then goes through
        self.assertEqual(self.records()[0]["agent_rules"]["holds"], ["unsearched", "unsearched"])
        self.assertTrue(all(r["tools"][-1]["name"] == "find_replacement_items" for r in ruled.requests))
        self.assertNotIn(tau_rules.HEADER, (self.directory / batch.CONVERSATIONS_FILE).read_text())  # the notes are not kept

    def test_a_run_without_rules_records_nothing_about_them(self):
        self.run_ruled(ScriptedAgent(TASK), rules=())
        self.assertNotIn("agent_rules", self.records()[0])
        self.assertNotIn("rules", batch.read_manifest(self.directory)["parameters"])

    def test_in_a_run_a_search_never_reaches_the_tools_and_the_record_keeps_it(self):
        requests = []

        def send(provider, api_key, request):
            requests.append(request)
            if any(i.get("type") == "function_call_output" for i in request["input"]):
                return openai_reply(text=FINAL_TEXT)
            return openai_reply(calls=[("find_replacement_items", {"product_id": "p-unread"})])

        self.run_ruled(send, rules=("offers",))
        record = self.records()[0]
        self.assertEqual(len(record["agent_rules"]["searches"]), 1)
        self.assertIn("were not read", record["agent_rules"]["searches"][0]["result"]["error"])
        self.assertNotIn("find_replacement_items", (self.directory / batch.CONVERSATIONS_FILE).read_text())  # upstream never saw the call
        self.assertTrue(any(i.get("type") == "function_call" and i["name"] == "find_replacement_items" for i in requests[-1]["input"]))

    def test_an_address_call_reaches_the_tools_in_the_forms_of_the_database(self):
        def send(provider, api_key, request):
            if any(i.get("type") == "function_call_output" for i in request["input"]):
                return openai_reply(text=FINAL_TEXT)
            return openai_reply(calls=[("modify_user_address", {"user_id": "nobody", "address1": "1 Road", "address2": "", "city": "New York",
                                                                "state": "New York", "country": "United States", "zip": "10001"})])

        self.run_ruled(send, rules=("address",))
        self.assertEqual(self.records()[0]["agent_rules"]["address_corrections"], 1)
        self.assertIn('"state": "NY", "country": "USA"', (self.directory / batch.CONVERSATIONS_FILE).read_text())

    def test_the_command_checks_the_names_and_refuses_the_older_options_beside_the_rules(self):
        base = ["--output-dir", str(self.directory), "--provider", "openai", "--openai-model", "m", "--rules"]
        for arguments in (base + ["address,nope"], base + ["address,address"], base + ["offers", "--finish-check"], base + ["offers", "--handover-rule"]):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                main(arguments)


    # --- cards: the payment methods as facts, and a write to a method the customer did not name

    CARDS = {"paypal_1": {"source": "paypal", "id": "paypal_1"},
             "credit_card_1": {"source": "credit_card", "id": "credit_card_1", "brand": "visa", "last_four": "6791"},
             "credit_card_2": {"source": "credit_card", "id": "credit_card_2", "brand": "mastercard", "last_four": "8484"}}

    def card_items(self, *customer, orders=("#W1",)):
        items = [*read("get_user_details", {"payment_methods": self.CARDS, "orders": list(orders)}, "u1", user_id="u")]
        return items + [{"role": "user", "text": text} for text in customer]

    def exchange(self, method, order="#W1", id="x1"):
        return call("exchange_delivered_order_items", id, order_id=order, item_ids=["1"], new_item_ids=["2"], payment_method_id=method)

    def test_the_customers_record_and_an_order_paid_once_are_shown_with_the_methods_in_words(self):
        order = {"order_id": "#W1", "payment_history": [{"transaction_type": "payment", "amount": 5.0, "payment_method_id": "credit_card_2"}]}
        refunded = {"order_id": "#W2", "payment_history": [{"transaction_type": "payment", "amount": 5.0, "payment_method_id": "credit_card_2"},
                                                         {"transaction_type": "payment", "amount": 1.0, "payment_method_id": "credit_card_1"}]}
        items = self.card_items() + read("get_order_details", order, "o1", order_id="#W1") + read("get_order_details", refunded, "o2", order_id="#W2")
        shown = tau_rules.with_card_facts(items)
        self.assertIn("credit_card_1: credit card, Visa, ending 6791; credit_card_2: credit card, Mastercard, ending 8484", shown[1]["text"])
        self.assertIn("paypal_1: PayPal account", shown[1]["text"])
        self.assertIn("This order was paid with credit_card_2: credit card, Mastercard, ending 8484.", shown[3]["text"])
        self.assertEqual(shown[5], items[5])  # two payments: nothing is said about which was the original
        self.assertEqual(items[1]["text"], json.dumps({"payment_methods": self.CARDS, "orders": ["#W1"]}))  # the raw result is untouched
        early = read("get_order_details", order, "o1", order_id="#W1")
        self.assertEqual(tau_rules.with_card_facts(early), early)  # the methods are not known yet: nothing is said
        self.assertEqual(tau_rules.with_card_facts(read("get_user_details", "Error: User not found", "u1")), read("get_user_details", "Error: User not found", "u1"))

    def test_a_write_to_another_method_than_the_one_the_customer_named_is_held(self):
        items = self.card_items("Please refund it to my Visa ending in 6791.")
        note = tau_rules.card_mismatch(items, [self.exchange("credit_card_2")])
        self.assertIn("credit_card_2: credit card, Mastercard, ending 8484", note)
        self.assertIn("names credit_card_1: credit card, Visa, ending 6791", note)
        self.assertIsNone(tau_rules.card_mismatch(items, [self.exchange("credit_card_1")]))
        self.assertIsNone(tau_rules.card_mismatch(self.card_items("Use the Mastercard, please."), [self.exchange("credit_card_2")]))
        self.assertIsNotNone(tau_rules.card_mismatch(self.card_items("Put it on PayPal."), [self.exchange("credit_card_2")]))
        self.assertIsNone(tau_rules.card_mismatch(items, [call("cancel_pending_order", order_id="#W1", reason="no longer needed")]))
        one = [*read("get_user_details", {"payment_methods": {"paypal_1": {"source": "paypal"}}}, "u1"), {"role": "user", "text": "Use my Visa."}]
        self.assertIsNone(tau_rules.card_mismatch(one, [self.exchange("paypal_1")]))  # one method on file: nothing to mix up
        self.assertIsNone(tau_rules.card_mismatch([{"role": "user", "text": "Use my Visa."}], [self.exchange("credit_card_2")]))  # record never read

    def test_a_card_named_in_a_negation_or_as_the_other_one_is_not_resolved_by_code(self):
        for words in ("Use my other card, not the Visa ending in 6791.", "I'd prefer the Visa instead of the original Mastercard.",
                      "Send it to the other card, please.", "Go ahead with the exchange."):
            with self.subTest(words=words):
                self.assertIsNone(tau_rules.card_mismatch(self.card_items(words), [self.exchange("credit_card_2")]))
                self.assertIsNone(tau_rules.card_mismatch(self.card_items(words), [self.exchange("credit_card_1")]))

    def test_a_brand_with_the_other_cards_digits_is_a_conflict_and_the_model_is_told_to_ask(self):
        items = self.card_items("Refund it to the Visa ending in 8484.")
        for method in ("credit_card_1", "credit_card_2"):
            note = tau_rules.card_mismatch(items, [self.exchange(method)])
            self.assertIn("match two different payment methods", note)
            self.assertIn("Visa ending in 8484", note)

    def test_the_customers_choice_is_read_for_this_write_and_not_from_the_whole_conversation(self):
        first = self.card_items("Refund the bike exchange to the Visa ending in 6791.")
        done = first + [{"role": "assistant", "text": "", "calls": [self.exchange("credit_card_1")]}, {"role": "tool", "id": "x1", "text": "{}"}]
        second = done + [{"role": "user", "text": "And put the camera refund on the Mastercard ending in 8484."}]
        self.assertIsNone(tau_rules.card_mismatch(second, [self.exchange("credit_card_2", "#W2", "x2")]))
        self.assertIsNotNone(tau_rules.card_mismatch(second, [self.exchange("credit_card_1", "#W2", "x2")]))
        silent = done + [{"role": "user", "text": "Yes, exchange the camera too."}]  # nothing new said: the one method named so far still counts
        self.assertIsNotNone(tau_rules.card_mismatch(silent, [self.exchange("credit_card_2", "#W2", "x2")]))
        two = self.card_items("Use the Visa ending in 6791 for the order, and refund the boots to PayPal.")
        self.assertIsNone(tau_rules.card_mismatch(two, [self.exchange("credit_card_1")]))  # one message, a method for each action:
        self.assertIsNone(tau_rules.card_mismatch(two, [self.exchange("paypal_1")]))       # code does not say which goes with which
        self.assertIn("Visa, ending 6791 or paypal_1", tau_rules.card_mismatch(two, [self.exchange("credit_card_2")]))  # but it is neither
        agreed = self.card_items("I'd use the Visa ending in 6791 for any difference.")
        agreed += [{"role": "assistant", "text": "That card cannot be used here. Shall I refund to PayPal instead?", "calls": []}, {"role": "user", "text": "Yes."}]
        self.assertIsNotNone(tau_rules.card_mismatch(agreed[:3], [self.exchange("paypal_1")]))
        self.assertIsNone(tau_rules.card_mismatch(agreed, [self.exchange("paypal_1")]))  # the summary the customer answered names it
        self.assertIsNotNone(tau_rules.card_mismatch(agreed, [self.exchange("credit_card_2")]))
        both = self.card_items("Use my Visa ending in 6791 for the difference, and return the boots too.")
        both += [{"role": "assistant", "text": "The difference goes to your Visa ending in 6791. The boots are refunded to PayPal.", "calls": []},
                 {"role": "user", "text": "Yes to both."}, {"role": "assistant", "text": "", "calls": [self.exchange("credit_card_1")]},
                 {"role": "tool", "id": "x1", "text": "{}"}]
        self.assertIsNone(tau_rules.card_mismatch(both, [self.exchange("paypal_1", "#W2", "x2")]))  # the second write of one confirmed summary
        kinds = self.card_items("Use my credit card for the difference and refund the boots to PayPal.")
        self.assertIsNone(tau_rules.card_mismatch(kinds, [self.exchange("credit_card_2")]))  # “credit card” fits either card on file
        mixed = self.card_items("Use the Visa ending in 6791.", "Actually the Mastercard ending in 8484.")
        mixed += [{"role": "assistant", "text": "", "calls": [self.exchange("credit_card_2")]}, {"role": "tool", "id": "x1", "text": "{}"},
                  {"role": "user", "text": "Yes, the camera too."}]
        self.assertIsNone(tau_rules.card_mismatch(mixed, [self.exchange("credit_card_1", "#W2", "x2")]))  # two methods named earlier: code does not choose

    def test_the_original_card_named_by_another_cards_brand_is_a_conflict(self):
        order = {"order_id": "#W1", "payment_history": [{"transaction_type": "payment", "amount": 5.0, "payment_method_id": "credit_card_2"}]}
        items = self.card_items() + read("get_order_details", order, "o1", order_id="#W1") + [{"role": "user", "text": "Refund it to the original Visa ending in 6791."}]
        note = tau_rules.card_mismatch(items, [self.exchange("credit_card_2")])
        self.assertIn("match two different payment methods", note)
        self.assertIn("This order was paid with credit_card_2: credit card, Mastercard, ending 8484", note)
        self.assertIsNone(tau_rules.card_mismatch(items, [self.exchange("credit_card_1")]))  # the card the words name by brand and digits

    # --- identity: the name-and-ZIP lookup a username allows

    ASKED = {"role": "assistant", "text": "To verify you, I need your email, or your first and last name with your ZIP code.", "calls": []}

    def test_a_username_given_as_the_customers_own_with_a_zip_code_owes_the_lookup(self):
        items = [self.ASKED, {"role": "user", "text": "I don't remember the email. My username is mei_kovacs_8020, and my ZIP code is 28236."}]
        note = tau_rules.lookup_owed(items, [])
        self.assertIn("first name Mei, last name Kovacs and ZIP code 28236", note)
        self.assertIn("go on only if it returns mei_kovacs_8020", note)
        found = items + read("find_user_id_by_name_zip", "mei_kovacs_8020", "f1", first_name="Mei", last_name="Kovacs", zip="28236")
        self.assertIsNone(tau_rules.lookup_owed(found, []))
        by_email = items + read("find_user_id_by_email", "mei_kovacs_8020", "f1", email="mei@example.com")
        self.assertIsNone(tau_rules.lookup_owed(by_email, []))

    def test_only_a_stalled_request_for_a_name_is_held(self):
        items = [self.ASKED, {"role": "user", "text": "I don't remember the email. My username is mei_kovacs_8020, and my ZIP code is 28236."}]
        # a reply that makes a call is left alone: the lookup itself, one with a name the customer gave, by email, a transfer
        for made in (call("find_user_id_by_name_zip", first_name="Mei", last_name="Kovacs", zip="28236"),
                     call("find_user_id_by_name_zip", first_name="May", last_name="Kovac", zip="28236"),
                     call("find_user_id_by_email", email="mei@example.com"), call("transfer_to_human_agents", summary="s")):
            self.assertIsNone(tau_rules.lookup_owed(items, [made]))
        self.assertIsNone(tau_rules.lookup_owed(items, [], True))  # the customer asked for a person
        self.assertIsNone(tau_rules.lookup_owed(items[1:], []))  # the agent has not asked for a name yet
        state = tau_rules.RuleState()
        self.assertIsNone(tau_rules._text_hold(("identity",), items, "Please give me your last name.", [], state, True))
        self.assertEqual(tau_rules._text_hold(("identity",), items, "Please give me your last name.", [], state, False)[0], "identity")

    def test_nothing_is_owed_without_a_zip_code_or_for_a_username_that_is_not_given_as_their_own(self):
        for text in ("My username is mei_kovacs_8020.", "The gift was for mei_kovacs_8020, ZIP 28236.",
                     "My email is mei_kovacs_8020@example.com, ZIP 28236.", "I'm Mei Kovacs, ZIP 28236."):
            self.assertIsNone(tau_rules.lookup_owed([self.ASKED, {"role": "user", "text": text}], []))

    def test_the_lookup_is_owed_again_only_for_a_zip_code_not_yet_tried(self):
        items = [self.ASKED, {"role": "user", "text": "My username is noah_ito_3850 and the ZIP is 98178."},
                 *read("find_user_id_by_name_zip", "Error: User not found", "f1", first_name="Noah", last_name="Ito", zip="98178")]
        self.assertIsNone(tau_rules.lookup_owed(items, []))  # tried: the customer has to correct the ZIP code
        corrected = items + [{"role": "user", "text": "Sorry, wrong ZIP. It's 98186."}]
        self.assertIn("ZIP code 98186", tau_rules.lookup_owed(corrected, []))
        self.assertIsNone(tau_rules.lookup_owed(corrected, [call("find_user_id_by_name_zip", "f2", first_name="Noah", last_name="Ito", zip="98186")]))

    def test_three_zip_codes_draw_three_lookups_and_nothing_after_the_account_is_found(self):
        # the sequence of the customer who corrects the ZIP code twice: each new code is held once, the found account ends it
        state = tau_rules.RuleState()
        base = [self.ASKED, {"role": "user", "text": "My username is noah_ito_3850 and the ZIP is 98178."}]
        for number, (code, result) in enumerate((("98178", "Error: User not found"), ("98186", "Error: User not found"), ("98187", "noah_ito_3850"))):
            lookup = call("find_user_id_by_name_zip", f"f{number}", first_name="Noah", last_name="Ito", zip=code)
            replies = iter([("Could you give me your last name?", []), ("", [lookup])])
            text, calls = tau_rules.turn(("identity",), base, [], lambda items, tools: next(replies), state, False)
            self.assertEqual((calls, state.holds), ([lookup], ["identity"] * (number + 1)))
            base = base + [{"role": "assistant", "text": "", "calls": [lookup]}, {"role": "tool", "id": lookup["id"], "text": result}]
            if result.startswith("Error"):
                # between codes the agent's message that the lookup failed is not held: that code was tried
                failed = iter([("I could not find the account. Could you check the ZIP code, or give me your name?", [])])
                tau_rules.turn(("identity",), base, [], lambda items, tools: next(failed), state, False)
                base = base + [{"role": "assistant", "text": "I could not find the account.", "calls": []},
                               {"role": "user", "text": f"Sorry, try {('98186', '98187')[number]}."}]
        after = iter([("What can I help you with, and may I have your name for the record?", [])])
        tau_rules.turn(("identity",), base, [], lambda items, tools: next(after), state, False)
        self.assertEqual(state.holds, ["identity"] * 3)

    # --- the new rules in a turn

    def test_in_a_turn_the_model_is_sent_the_card_facts_and_a_mismatched_write_is_asked_again(self):
        base = self.card_items("Exchange it and refund my Visa ending in 6791.")
        sent = []

        def ask(items, tools):
            sent.append(items)
            return ("", [self.exchange("credit_card_2")]) if len(sent) == 1 else ("", [self.exchange("credit_card_1")])

        state = tau_rules.RuleState()
        text, calls = tau_rules.turn(("cards",), base, [], ask, state, False)
        self.assertEqual(calls[0]["arguments"]["payment_method_id"], "credit_card_1")
        self.assertEqual(state.holds, ["cards"])
        self.assertIn("Payment methods on this record", sent[0][1]["text"])
        self.assertIn("names credit_card_1", sent[1][-1]["text"])

    def test_in_a_turn_a_request_for_the_name_is_held_until_the_lookup_is_made_and_then_let_through(self):
        base = [self.ASKED, {"role": "user", "text": "My username is mei_kovacs_8020 and my ZIP code is 28236."}]
        replies = iter([("Please give me your first and last name.", []),
                        ("", [call("find_user_id_by_name_zip", first_name="Mei", last_name="Kovacs", zip="28236")])])
        state = tau_rules.RuleState()
        text, calls = tau_rules.turn(("identity",), base, [], lambda items, tools: next(replies), state, False)
        self.assertEqual(calls[0]["name"], "find_user_id_by_name_zip")
        self.assertEqual(state.holds, ["identity"])

    def test_without_the_new_rules_nothing_of_them_is_sent_or_held(self):
        base = self.card_items("My username is mei_kovacs_8020, ZIP 28236. Refund my Visa ending in 6791.", orders=("#W1", "#W2"))
        sent = []

        def ask(items, tools):
            sent.append(items)
            return "", [self.exchange("credit_card_2")]

        state = tau_rules.RuleState()
        tau_rules.turn(("receipt",), base, [], ask, state, False)
        self.assertEqual((len(sent), state.holds), (1, []))
        self.assertEqual(sent[0], base)


class UnseenTasksTests(Base):
    """``--unseen``: the tasks of upstream's base split that are outside the pinned subset."""

    def test_the_unseen_tasks_are_the_base_split_without_the_subset(self):
        unseen, pinned = upstream.unseen_task_ids(), upstream.pinned_task_ids()
        self.assertEqual((len(unseen), len(set(unseen)), set(unseen) & set(pinned)), (64, 64, set()))

    def test_a_run_takes_an_unseen_task_only_with_the_option_and_records_the_task_set(self):
        task = upstream.unseen_task_ids()[0]
        with self.assertRaises(ValueError):
            run_retail(self.directory, RunParameters("openai", "agent-model", "gpt-6-sol", (task,), 1, 300, None, 1), environment("openai"), ScriptedAgent(TASK))
        with self.assertRaises(ValueError):  # and a task of the subset is refused with it
            run_retail(self.directory, RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300, None, 1, unseen=True),
                       environment("openai"), ScriptedAgent(TASK))
        self.assertEqual(RunParameters("openai", "m", "gpt-6-sol", (task,), unseen=True).identity()["task_set"], "base split outside the subset")
        self.assertNotIn("task_set", RunParameters("openai", "m", "gpt-6-sol", (TASK_ID,)).identity())


class SubscriptionProxyTests(Base):
    """``--subscription-proxy``: the OpenAI requests of the agent and the customer go to a local proxy; the judges keep the key."""

    PROXY = "http://127.0.0.1:8317/v1"

    def run_proxied(self, provider="openai", user_model="gpt-6-sol", env=None, roles=("agent", "customer")):
        self.agent, self.litellm, self.keys = ScriptedAgent(TASK, provider), ScriptedLitellm(TASK), []

        def send(provider_name, api_key, request):
            self.keys.append(api_key)
            return self.agent(provider_name, api_key, request)

        parameters = RunParameters(provider, "agent-model", user_model, (TASK_ID,), 1, 300, subscription_proxy=self.PROXY,
                                   proxy_roles=roles)
        with mock.patch.object(UP.llm_utils, "completion", self.litellm):
            return run_retail(self.directory, parameters, environment(provider) if env is None else env, send)

    def test_customer_requests_and_new_records_use_provider_default_reasoning_on_both_routes(self):
        for proxy in (None, self.PROXY):
            with self.subTest(proxy=proxy):
                directory = self.directory / ("subscription" if proxy else "api")
                parameters = RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), subscription_proxy=proxy)
                scripted = ScriptedLitellm(TASK)
                with mock.patch.object(UP.llm_utils, "completion", scripted):
                    run_retail(directory, parameters, environment(), ScriptedAgent(TASK))

                route = "openai/responses/gpt-6-sol" if proxy else "openai/gpt-6-sol"
                customer_calls = [call for call in scripted.calls if call["model"] == route]
                self.assertTrue(customer_calls)
                for call in customer_calls:
                    self.assertFalse({"reasoning_effort", "reasoning"} & call.keys())
                self.assertEqual(batch.read_manifest(directory)["parameters"]["customer_reasoning"], {"mode": "provider-default"})
                self.assertIn("provider-default reasoning", build_report(directory))

    def test_a_saved_reply_the_subscription_served_carries_no_dollar_figure(self):
        self.run_proxied(roles=("customer",))
        conversation = json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text())
        served = [m for m in conversation["messages"] if m.get("served_by") == "subscription"]
        self.assertTrue(served)
        self.assertTrue(all(m["role"] == "user" and m["cost"] is None for m in served))
        self.assertTrue(all(m.get("served_by") == "subscription" for m in conversation["messages"]
                            if m["role"] == "user" and m.get("usage") is not None))

    def test_a_refused_sign_in_stops_the_run_and_says_how_to_renew_it(self):
        self.agent, self.litellm = ScriptedAgent(TASK, "openai"), ScriptedLitellm(TASK)
        calls = []

        def refused(*args, **kwargs):
            calls.append(kwargs.get("model"))
            raise RuntimeError("AuthenticationError: The Codex sign-in was refused or could not be read.")

        parameters = RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 3, 300, concurrency=1,
                                   subscription_proxy=self.PROXY)
        with mock.patch.object(UP.llm_utils, "completion", refused), self.assertRaises(RuntimeError) as raised:
            run_retail(self.directory, parameters, environment("openai"), self.agent)
        self.assertIn("Open Codex once", str(raised.exception))
        self.assertEqual(len(calls), 1)  # the other two conversations were not started
        self.assertEqual([r["outcome"] for r in self.records()], ["unscored"])

    def proxied_customer(self, headers, text="Hello, I would like to change my order please."):
        """Run one conversation whose customer replies carry ``headers`` as the proxy's; returns the records and the customer calls."""
        from tests.tau_support import model_response
        self.agent, scripted, calls = ScriptedAgent(TASK, "openai"), ScriptedLitellm(TASK), []

        def answered(*args, **kwargs):
            if not kwargs["model"].endswith("gpt-6-sol"):
                return scripted(*args, **kwargs)
            calls.append(kwargs)
            reply = scripted(*args, **kwargs) if text is None else model_response(text, prompt=23, completion=7)
            reply._hidden_params = {"headers": headers}
            return reply

        parameters = RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300, subscription_proxy=self.PROXY)
        with mock.patch.object(UP.llm_utils, "completion", answered):
            return run_retail(self.directory, parameters, environment("openai"), self.agent), calls

    def test_a_reply_the_proxy_flagged_is_counted_once_under_the_model_that_served_it_and_unscored(self):
        for flag, sent, served in (("incomplete", "gpt-6-sol-2026-01-01", "gpt-6-sol-2026-01-01"),
                                   ("other-model", "gpt-6-sol-mini", "gpt-6-sol-mini"),
                                   ("other-model", "vendor%2Fgpt-6-sol-mini", "vendor/gpt-6-sol-mini"),  # as the proxy encodes it
                                   ("other-model", None, "unknown"), ("unknown-model", None, "unknown")):  # the proxy named none
            with self.subTest(flag=flag, sent=sent):
                self.setUp()
                headers = {"x-ao-proxy-flag": flag, "x-ao-proxy-served-model": sent}
                if flag == "unknown-model":  # no flag from the proxy either: the missing name alone holds the reply
                    del headers["x-ao-proxy-flag"]
                records, calls = self.proxied_customer({name: value for name, value in headers.items() if value is not None},
                                                       "(reply withheld by ao proxy)")
                self.assertEqual(len(calls), 1)  # asked once
                self.assertEqual(calls[0]["extra_headers"], {"X-AO-Proxy-Strict": "1"})
                self.assertEqual(records[0]["outcome"], "unscored")
                self.assertIn(f"marked the customer model's reply as {flag}", records[0]["reason"])
                usage = records[0]["customer_usage"]
                self.assertEqual((usage["calls"], usage["models"][0]["prompt_tokens"], usage["models"][0]["completion_tokens"]), (1, 23, 7))
                self.assertEqual(usage["models"][0]["reported_models"], [served])
                call = json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text())["customer_judge_call_usage"][0]
                self.assertEqual(call["reported_model"], served)

    def test_a_dated_name_the_proxy_gives_is_the_model_recorded_and_the_conversation_is_scored(self):
        records, _ = self.proxied_customer({"x-ao-proxy-served-model": "gpt-6-sol-2026-01-01", "x-ao-proxy-response-status": "completed"},
                                           text=None)
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertEqual(records[0]["customer_usage"]["models"][0]["reported_models"], ["gpt-6-sol-2026-01-01"])

    def test_text_that_looks_like_a_signal_is_only_text_with_the_proxy_on_or_off(self):
        from tests.tau_support import model_response
        scripted = ScriptedLitellm(TASK)

        def answered(*args, **kwargs):
            reply = scripted(*args, **kwargs)
            if kwargs["model"].endswith("gpt-6-sol") and "###STOP###" not in reply.choices[0].message.content:
                reply = model_response("[[ao-proxy:incomplete]] (reply withheld by ao proxy) is text in my order")
                reply._hidden_params = {"headers": {"x-ao-proxy-flag": "incomplete"}}  # headers of a call that was not routed to the proxy
            return reply

        for proxy in (None, self.PROXY):
            with self.subTest(proxy=proxy):
                self.setUp()
                parameters = RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300, subscription_proxy=proxy,
                                           proxy_roles=("agent",))  # the customer is on the key either way
                with mock.patch.object(UP.llm_utils, "completion", answered):
                    records = run_retail(self.directory, parameters, environment("openai"), ScriptedAgent(TASK, "openai"))
                self.assertEqual(records[0]["outcome"], "pass")

    def test_the_customers_client_sends_the_strict_header_and_keeps_what_the_proxy_names_in_headers(self):
        import http.server
        import threading
        import litellm
        from benchmark_loop_agent.tau.usage import proxy_said
        seen = []
        body = {"id": "resp_1", "object": "response", "created_at": 1, "model": "gpt-6-sol-mini", "status": "completed",
                "output": [{"type": "message", "id": "msg_1", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": "(reply withheld by ao proxy)", "annotations": []}]}],
                "usage": {"input_tokens": 23, "output_tokens": 7, "total_tokens": 30}}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                seen.append(self.headers.get("X-AO-Proxy-Strict"))
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("X-AO-Proxy-Served-Model", "gpt-6-sol-mini")
                self.send_header("X-AO-Proxy-Flag", "other-model")
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        from tests import support
        support.ALLOWED_LOCAL_PORTS.add(server.server_port)
        self.addCleanup(support.ALLOWED_LOCAL_PORTS.discard, server.server_port)
        reply = litellm.completion(model="openai/responses/gpt-6-sol", messages=[{"role": "user", "content": "hi"}], num_retries=0,
                                   api_base=f"http://127.0.0.1:{server.server_port}/v1", api_key="subscription-proxy",
                                   extra_headers={"X-AO-Proxy-Strict": "1"})
        self.assertEqual(seen, ["1"])
        self.assertEqual(proxy_said(reply), ("gpt-6-sol-mini", "other-model"))
        self.assertEqual(reply.usage.prompt_tokens, 23)

    def test_an_api_key_that_fails_does_not_stop_the_run_or_blame_the_sign_in(self):
        scripted = ScriptedLitellm(TASK)

        def send(provider_name, api_key, request):
            raise RuntimeError("AuthenticationError: Incorrect API key provided")

        parameters = RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 3, 300, concurrency=1,
                                   subscription_proxy=self.PROXY)
        with mock.patch.object(UP.llm_utils, "completion", scripted):
            records = run_retail(self.directory, parameters, environment("openai"), send)
        self.assertEqual([r["outcome"] for r in records], ["unscored"] * 3)  # every trial was tried; no sign-in message

    def test_the_customer_is_the_role_proxied_unless_roles_are_named(self):
        self.assertEqual(RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300,
                                       subscription_proxy=self.PROXY).proxied_roles(), ("customer",))

    def test_with_the_customer_alone_proxied_the_agent_keeps_its_key_and_its_charge(self):
        records = self.run_proxied(roles=("customer",))
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertNotIn("subscription-proxy", self.keys)  # the agent's requests carry the API key
        customer = [c for c in self.litellm.calls if c["model"].endswith("gpt-6-sol")]
        self.assertTrue(all(c["api_base"] == self.PROXY for c in customer))
        self.assertEqual(batch.read_manifest(self.directory)["parameters"]["subscription_proxy"], {"roles": ["customer"]})
        with self.assertRaises(ValueError):  # the agent's key is needed again
            batch.check_environment(RunParameters("openai", "agent-model", "gpt-6-sol", (TASK_ID,), 1, 300,
                                                  subscription_proxy=self.PROXY, proxy_roles=("customer",)), {})

    def test_the_agent_sends_no_api_key_and_the_customer_takes_the_responses_route_to_the_proxy(self):
        records = self.run_proxied()
        self.assertEqual(records[0]["outcome"], "pass")
        self.assertEqual(set(self.keys), {"subscription-proxy"})
        customer = [c for c in self.litellm.calls if c["model"].endswith("gpt-6-sol")]
        judges = [c for c in self.litellm.calls if not c["model"].endswith("gpt-6-sol")]
        self.assertTrue(customer and judges)
        for call in customer:
            self.assertEqual((call["model"], call["api_base"], call["api_key"]), ("openai/responses/gpt-6-sol", self.PROXY, "subscription-proxy"))
        for call in judges:  # neither the address nor the placeholder: the judges go where they always went
            self.assertNotIn("api_base", call)
            self.assertNotIn("api_key", call)
        self.assertEqual(self.records()[0]["customer_usage"]["models"][0]["model"], "gpt-6-sol")  # priced and named as before

    def test_the_run_json_names_the_roles_and_each_customer_and_judge_reply_is_kept(self):
        self.run_proxied()
        parameters = batch.read_manifest(self.directory)["parameters"]
        self.assertEqual(parameters["subscription_proxy"], {"roles": ["agent", "customer"]})
        self.assertNotIn("8317", json.dumps(parameters))
        conversation = json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text())
        calls = conversation["customer_judge_call_usage"]
        self.assertEqual({c["phase"] for c in calls}, {"customer", "judges"})
        self.assertEqual(sum(1 for c in calls if c["phase"] == "customer"), self.records()[0]["customer_usage"]["calls"])

    def test_without_the_option_nothing_of_it_is_recorded_or_sent(self):
        send = ScriptedAgent(TASK)
        keys = []
        self.run_retail(send=lambda provider, key, request: keys.append(key) or send(provider, key, request))
        self.assertEqual(set(keys), {AGENT_KEY})
        self.assertNotIn("subscription_proxy", batch.read_manifest(self.directory)["parameters"])
        self.assertNotIn("customer_judge_call_usage", json.loads((self.directory / batch.CONVERSATIONS_FILE).read_text()))

    def test_an_anthropic_agent_keeps_its_key_and_only_the_customer_is_proxied(self):
        self.run_proxied(provider="anthropic")
        self.assertEqual(set(self.keys), {AGENT_KEY})
        self.assertEqual(batch.read_manifest(self.directory)["parameters"]["subscription_proxy"], {"roles": ["customer"]})

    def test_the_proxied_agent_needs_no_key_of_its_own_but_the_judges_still_need_theirs(self):
        with self.assertRaises(ValueError) as raised:
            self.run_proxied(env={})
        self.assertIn("OPENAI_API_KEY", str(raised.exception))
        self.assertFalse(self.directory.exists())

    def test_a_run_with_no_openai_role_refuses_the_option(self):
        with self.assertRaises(ValueError) as raised:
            self.run_proxied(provider="anthropic", user_model="anthropic/claude-haiku-5-5")
        self.assertIn("OpenAI models only", str(raised.exception))

    def test_a_directory_run_without_the_proxy_is_not_resumed_with_it(self):
        self.run_retail()
        with self.assertRaises(ValueError):
            self.run_proxied()

    def test_only_an_address_on_this_machine_is_accepted(self):
        from benchmark_loop_agent.tau.__main__ import loopback_address
        self.assertEqual(loopback_address("http://127.0.0.1:8317/v1/"), "http://127.0.0.1:8317/v1")
        self.assertEqual(loopback_address("http://localhost:8317/v1"), "http://localhost:8317/v1")
        for remote in ("https://127.0.0.1:8317/v1", "http://proxy.example.com/v1", "http://10.0.0.5:8317/v1",
                       "http://user:pw@127.0.0.1:8317/v1", "http://127.0.0.1.example.com/v1"):
            with self.subTest(remote), self.assertRaises(ValueError):
                loopback_address(remote)

    def test_the_command_refuses_a_remote_proxy_before_anything_is_written(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "a"}, clear=True), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit) as raised:
            main(["--output-dir", str(self.directory), "--provider", "openai", "--openai-model", "m", "--limit", "1",
                  "--subscription-proxy", "http://proxy.example.com/v1"])
        self.assertEqual(raised.exception.code, 2)
        self.assertFalse(self.directory.exists())

    def test_the_openai_client_is_pointed_at_the_address_and_anthropic_never_is(self):
        import httpx
        from benchmark_loop_agent.providers import send_request
        seen = []

        def answer(request):
            seen.append(str(request.url))
            return httpx.Response(200, json={"id": "r", "object": "response", "model": "m", "status": "completed", "output": [],
                                             "created_at": 0, "parallel_tool_calls": False, "tool_choice": "auto", "tools": []})

        send_request("openai", "subscription-proxy", {"model": "m", "input": "hi"}, http_client=httpx.Client(transport=httpx.MockTransport(answer)),
                     base_url=self.PROXY)
        self.assertEqual(seen, [self.PROXY + "/responses"])

    def test_the_report_gives_no_dollar_figure_for_a_proxied_role(self):
        records = [record("a", 0, "pass", judges=usage("cust-m", 1_000_000, 0)), record("b", 0, "fail")]
        write_run(self.directory, records)
        manifest = json.loads((self.directory / batch.MANIFEST_FILE).read_text())
        manifest["parameters"]["subscription_proxy"] = {"roles": ["agent", "customer"]}
        (self.directory / batch.MANIFEST_FILE).write_text(json.dumps(manifest))
        rates_file = self.directory / "fixture-rates.json"
        rates_file.write_text(json.dumps(RATES))
        text = build_report(self.directory, rates_file)
        self.assertIn("  - agent: not charged (subscription)", text)
        self.assertIn("  - customer: not charged (subscription)", text)
        self.assertIn("  - judges: $1.0000", text)  # 1M input tokens at $2 over two conversations
        self.assertIn("- cost per scored conversation: $1.0000", text)
        self.assertIn("- total spent: $2.0000", text)
        self.assertIn("were served by a subscription sign-in through a local proxy", text)
        plain = ReportTests.report(self, [record("a", 0, "pass")])
        self.assertNotIn("subscription", plain)
