"""The screens of ``cards`` and ``identity`` (p-ferreira/agent-system-lab#334): one reply asked again at recorded moments.

    uv run --locked python results/phase-2/tau-retail-design-round/screen.py cards|identity OUT.jsonl      # paid

A moment is a recorded conversation of a design task cut just before one reply of the agent. ``gpt-6-luna`` is asked
for that reply again, once for each arm, through the rules' own turn. ``offers`` is left out of every arm: the agent's
own searches are not kept in the recordings, so its check of a searched item cannot be replayed.

  cards     every reply that made a write carrying a payment method, in the conversations of tasks 98 and 99 (failed
            and passed) and in the passed conversations of other design tasks whose customer has two or more methods.
            Arms: reference; facts (the methods in words, no hold); cards (facts and the hold).
  identity  the first reply at which the rule's check would step in, in every conversation where it would.
            Arms: reference; identity.

Design tasks only. A conversation of a sealed task is skipped on its task number, before it is decoded.
Nothing of the task is shown to the model; the expected action is used for scoring only."""
import json, os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark_loop_agent.tau import rules  # noqa: E402

REV = "91cb90b"
BASE = REV + ":results/phase-2/tau-retail-evaluation-driven/"
RELEASED = set("1 3 4 5 9 10 12 29 33 44 51 55 57 67 69 72 73 76 81 82 91 93 95 98 99 100 101 108 109 110 111 113".split())
RUNS = {"round1-design-seed300": None, "test-design-seed300": RELEASED, "test-design-seed301": RELEASED, "test-design-seed302": RELEASED}
HEAD = re.compile(r'^\{"task_id": "(\d+)", "trial": (\d+), "attempt": (\d+), "outcome": "(\w+)"')
REFERENCE = ("order-lock", "address", "handover-once", "receipt")


def conversations():
    for run, keep in RUNS.items():
        for line in subprocess.run(["git", "show", BASE + run + "/conversations.jsonl"], capture_output=True, text=True, check=True, cwd=ROOT).stdout.splitlines():
            task, trial, attempt, outcome = HEAD.match(line).groups()
            if outcome in ("pass", "fail") and (keep is None or task in keep):
                c = json.loads(line)
                c["run"] = run
                yield c


def kept(messages):
    items = []
    for m in messages:
        text = m.get("content") if isinstance(m.get("content"), str) else ""
        if m["role"] == "user":
            items.append({"role": "user", "text": text})
        elif m["role"] == "tool":
            items.append({"role": "tool", "id": m["id"], "text": text})
        else:
            if text.startswith('{"message"'):
                try:
                    text = json.loads(text)["message"]
                except ValueError:
                    pass
            items.append({"role": "assistant", "text": text, "calls": [{"id": t["id"], "name": t["name"], "arguments": t["arguments"]} for t in m.get("tool_calls") or []]})
    return items


def expected_method(c, order_id):
    for check in c["reward_info"].get("action_checks") or []:
        arguments = check["action"]["arguments"]
        if arguments.get("order_id") == order_id and "payment_method_id" in arguments:
            return arguments["payment_method_id"]
    return None


def card_points():
    for c in conversations():
        items = kept(c["messages"])
        for index, item in enumerate(items):
            if item["role"] != "assistant":
                continue
            write = next((call for call in item["calls"] if call["name"] in rules.CARD_WRITES and "payment_method_id" in call["arguments"]), None)
            if write is None or len(rules.payment_methods(items[:index])) < 2:
                continue
            if c["task_id"] not in ("98", "99") and c["outcome"] != "pass":
                continue
            yield {"run": c["run"], "task": c["task_id"], "trial": c["trial"], "outcome": c["outcome"], "index": index, "items": items[:index],
                   "order": write["arguments"].get("order_id"), "recorded": write["arguments"]["payment_method_id"],
                   "expected": expected_method(c, write["arguments"].get("order_id")),
                   "check_would_hold": bool(rules.card_mismatch(items[:index], item["calls"]))}


def identity_points():
    for c in conversations():
        items = kept(c["messages"])
        for index, item in enumerate(items):
            if item["role"] == "assistant" and index and rules.lookup_owed(items[:index], item["calls"]):
                given = rules.username_given(items[:index])
                yield {"run": c["run"], "task": c["task_id"], "trial": c["trial"], "outcome": c["outcome"], "index": index, "items": items[:index],
                       "username": given[0], "first": given[1], "last": given[2], "zip": rules.last_zip_given(items[:index])}
                break


def main():
    which, out = sys.argv[1], sys.argv[2]
    limit = int(sys.argv[3]) if len(sys.argv) > 3 else None
    from benchmark_loop_agent.providers import send_request
    from benchmark_loop_agent.tau import agent as tau_agent
    from benchmark_loop_agent.tau.upstream import load
    environment = load().registry.get_env_constructor("retail")()
    tools, policy = environment.get_tools(), environment.get_policy()
    agent_class = tau_agent.make_agent_class()
    definitions = tau_agent.tool_definitions(tools)
    arms = {"cards": {"reference": (REFERENCE, None), "facts": ((*REFERENCE, "cards"), 0), "cards": ((*REFERENCE, "cards"), rules.CARD_HOLDS)},
            "identity": {"reference": (REFERENCE, None), "identity": ((*REFERENCE, "identity"), None)}}[which]
    points = list(card_points() if which == "cards" else identity_points())
    if which == "cards":  # the two tasks in full, and at most 30 moments of other tasks, the first in order of run, task and trial
        other = [p for p in points if p["task"] not in ("98", "99")][:30]
        points = [p for p in points if p["task"] in ("98", "99")] + other
    points = points[:limit] if limit else points
    print(len(points), "moments,", len(arms), "arms", flush=True)
    done = {(r["run"], r["task"], r["trial"], r["index"], r["arm"]) for r in map(json.loads, open(out))} if os.path.exists(out) else set()
    with open(out, "a") as records:
        for point in points:
            for arm, (chosen, holds) in arms.items():
                if (point["run"], point["task"], point["trial"], point["index"], arm) in done:  # a screen cut short goes on where it stopped
                    continue
                usage = tau_agent.AgentUsage()
                agent = agent_class(tools, policy, provider="openai", model="gpt-6-luna", api_key=os.environ["OPENAI_API_KEY"],
                                    send=send_request, usage=usage, rules=())
                state = rules.RuleState()
                saved = rules.CARD_HOLDS
                if holds is not None:
                    rules.CARD_HOLDS = holds
                try:
                    text, calls = rules.turn(chosen, point["items"], definitions, lambda items, offered: agent._ask(agent.system_prompt, items, offered), state, False)
                    error = None
                except Exception as problem:  # noqa: BLE001
                    text, calls, error = "", [], f"{type(problem).__name__}: {str(problem)[:200]}"
                finally:
                    rules.CARD_HOLDS = saved
                row = {key: value for key, value in point.items() if key != "items"}
                row.update(arm=arm, error=error, reply=text, calls=calls, holds=state.holds, tokens=usage.totals())
                records.write(json.dumps(row) + "\n")
                records.flush()


if __name__ == "__main__":
    main()
