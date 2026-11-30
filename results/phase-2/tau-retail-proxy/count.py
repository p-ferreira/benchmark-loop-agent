"""Conversations passed and tasks passed in all four trials, per run, with the tasks won and lost against each API run.

    python3 count.py            # from this directory
"""
import json
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONTROLS = {
    "API key, phase 1": HERE.parents[1] / "phase-1/tau-retail/luna",
    "API key, phase 2": HERE.parent / "tau-retail-paragraph/control-luna",
}
PROXIED = {
    "agent and customer through the proxy": HERE / "comparison",
    "customer alone through the proxy": HERE / "customer-only",
}


def read(directory):
    trials, calls, output = defaultdict(list), 0, 0
    for line in open(directory / "records.jsonl"):
        record = json.loads(line)
        if record["outcome"] == "unscored":
            raise SystemExit(f"{directory}: unscored conversation, task {record['task_id']}")
        trials[str(record["task_id"])].append(record["reward"] == 1)
        calls += record["agent_calls"]
        output += record["agent_tokens"]["output"]
    passed = sum(sum(t) for t in trials.values())
    return passed, {task for task, t in trials.items() if len(t) == 4 and all(t)}, calls, output / calls


runs = {name: read(directory) for name, directory in {**CONTROLS, **PROXIED}.items()}
for name, (passed, full, calls, per_call) in runs.items():
    print(f"{name}: {passed} of 200 passed, {len(full)} tasks in all four trials, {calls} agent calls, {per_call:.1f} output tokens per call")
for name in PROXIED:
    for control in CONTROLS:
        print(f"{name} against {control}: passes in all four {len(runs[name][1] - runs[control][1])} tasks the control does not, "
              f"misses {len(runs[control][1] - runs[name][1])} it does")
