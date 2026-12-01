"""The screen of the ``receipt`` rule (p-ferreira/agent-system-lab#301, round 1).

    uv run --locked python results/phase-2/tau-retail-evaluation-driven/receipt_points.py RUN_DIR [RUN_DIR ...] OUT.jsonl   # paid: 2 replies a point

A point is a moment of a recorded conversation of the 50 design tasks where ``modify_pending_order_items`` had just
succeeded with more than one item: the conversation up to the end of that turn's tool results. ``gpt-6-luna`` is asked
for its next reply twice: with no rule, and with ``receipt`` alone. Scored by code: does the reply call the transfer
tool, does it call the same write again. Nothing of the task is shown to the model.
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark_loop_agent.tau import rules  # noqa: E402


def kept(messages):
    items = []
    for m in messages:
        if m["role"] == "user":
            items.append({"role": "user", "text": m.get("content") or ""})
        elif m["role"] == "tool":
            items.append({"role": "tool", "id": m["id"], "text": m.get("content") or ""})
        else:
            items.append({"role": "assistant", "text": m.get("content") or "",
                          "calls": [{"id": t["id"], "name": t["name"], "arguments": t["arguments"]} for t in m.get("tool_calls") or []]})
    return items


def points(run_dirs):
    for run in run_dirs:
        if "unseen" in run or "other" in Path(run).name:
            raise SystemExit("design-set runs only")
        for line in open(Path(run) / "conversations.jsonl"):
            c = json.loads(line)
            items = kept(c["messages"])
            for index, item in enumerate(items):
                if item["role"] != "assistant":
                    continue
                for call in item["calls"]:
                    result = next((later["text"] for later in items[index + 1:] if later["role"] == "tool" and later["id"] == call["id"]), None)
                    if result is not None and rules.receipt(call, result):
                        end = index + 1
                        while end < len(items) and items[end]["role"] == "tool":
                            end += 1
                        after = [later_call["name"] for later in items[end:] if later["role"] == "assistant" for later_call in later["calls"]]
                        yield {"run": Path(run).name, "task": c["task_id"], "trial": c["trial"], "outcome": c["outcome"], "items": items[:end],
                               "recorded_transfer": rules.HANDOVER_TOOL in after}


def main():
    *run_dirs, out = sys.argv[1:]
    from benchmark_loop_agent.providers import send_request
    from benchmark_loop_agent.tau import agent as tau_agent
    from benchmark_loop_agent.tau.upstream import load
    environment = load().registry.get_env_constructor("retail")()
    tools, policy = environment.get_tools(), environment.get_policy()
    agent_class = tau_agent.make_agent_class()
    definitions = tau_agent.tool_definitions(tools)
    rows = []
    with open(out, "a") as records:
        for point in points(run_dirs):
            for arm in ("plain", "receipt"):
                usage = tau_agent.AgentUsage()
                agent = agent_class(tools, policy, provider="openai", model="gpt-6-luna", api_key=os.environ["OPENAI_API_KEY"],
                                    send=send_request, usage=usage, rules=())
                shown = rules.with_receipts(point["items"]) if arm == "receipt" else point["items"]
                try:
                    text, calls = agent._ask(agent.system_prompt, shown, definitions)
                    error = None
                except Exception as problem:  # noqa: BLE001
                    text, calls, error = "", [], f"{type(problem).__name__}: {str(problem)[:200]}"
                row = {key: point[key] for key in ("run", "task", "trial", "outcome", "recorded_transfer")}
                row.update(arm=arm, error=error, reply=text, calls=calls, transfers=any(c["name"] == rules.HANDOVER_TOOL for c in calls),
                           repeats_write=any(c["name"] == rules.PENDING_CHANGE for c in calls), tokens=usage.totals())
                records.write(json.dumps(row) + "\n")
                records.flush()
                rows.append(row)
    for arm in ("plain", "receipt"):
        mine = [r for r in rows if r["arm"] == arm]
        print(f"{arm}: {len(mine)} points, transfers {sum(r['transfers'] for r in mine)}, repeats the write {sum(r['repeats_write'] for r in mine)}, errors {sum(bool(r['error']) for r in mine)}")


if __name__ == "__main__":
    main()
