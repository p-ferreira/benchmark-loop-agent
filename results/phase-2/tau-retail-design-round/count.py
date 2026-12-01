"""The counts of p-ferreira/agent-system-lab#334 from the records in this directory: python3 count.py [round1 ...]

Reads records.jsonl only: for each conversation its task, trial, outcome, the rules' holds and the agent's tokens. No
conversation is opened. The reference figures of the design round are #301's runs in ../tau-retail-evaluation-driven."""
import json, sys
from collections import Counter
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent
OLD = HERE.parent / "tau-retail-evaluation-driven"
RELEASED = set("1 3 4 5 9 10 12 29 33 44 51 55 57 67 69 72 73 76 81 82 91 93 95 98 99 100 101 108 109 110 111 113".split())


def read(directory, keep=None):
    rows = {}
    for line in open(directory / "records.jsonl"):
        record = json.loads(line)
        if keep is None or str(record["task_id"]) in keep:
            rows[(str(record["task_id"]), record["trial"])] = record  # the last record of a slot is its current one
    passes = Counter({task: 0 for task, _ in rows})
    passes.update(task for (task, _), record in rows.items() if record["outcome"] == "pass")
    holds = Counter(name for record in rows.values() for name in (record.get("agent_rules") or {}).get("holds", []))
    return {"passed": sum(passes.values()), "full": sum(n == 4 for n in passes.values()), "of": len(rows), "by_task": passes, "holds": holds,
            "unscored": sum(record["outcome"] not in ("pass", "fail") for record in rows.values()),
            "searches": sum(len((record.get("agent_rules") or {}).get("searches", [])) for record in rows.values())}


def line(label, run):
    return f"{label}: {run['passed']} of {run['of']} passed, {run['full']} tasks in all four trials, {run['unscored']} unscored"


def against(run, reference):
    moved = {task: run["by_task"][task] - reference["by_task"][task] for task in sorted(run["by_task"], key=int)}
    up = {task: f"{reference['by_task'][task]}>{run['by_task'][task]}" for task, d in moved.items() if d > 0}
    down = {task: f"{reference['by_task'][task]}>{run['by_task'][task]}" for task, d in moved.items() if d < 0}
    return f"  tasks up {len(up)}: {up}\n  tasks down {len(down)}: {down}"


for name in sys.argv[1:] or sorted(p.name[:-len("-design50")] for p in HERE.glob("round*-design50")):
    fifty, released = read(HERE / f"{name}-design50"), read(HERE / f"{name}-released32")
    old_fifty, old_released = read(OLD / "round1-design-seed300"), read(OLD / "test-design-seed300", RELEASED)
    print(line(f"{name}, the 50, seed 300", fifty), "| reference", old_fifty["passed"], "and", old_fifty["full"], "| bars 166 and 37")
    print(against(fifty, old_fifty))
    print(line(f"{name}, the released 32, seed 300", released), "| reference", old_released["passed"], "and", old_released["full"], "| bars 103 and 15")
    print(against(released, old_released))
    print("  replies held, by rule:", dict(fifty["holds"] + released["holds"]), "| searches:", fifty["searches"] + released["searches"])

if all((HERE / f"test-{arm}-seed{seed}" / "records.jsonl").exists() for arm in ("candidate", "reference") for seed in (300, 301, 302)):
    differences, reliability = [], []
    for seed in (300, 301, 302):
        reference, candidate = read(HERE / f"test-reference-seed{seed}"), read(HERE / f"test-candidate-seed{seed}")
        print(line(f"test, reference, seed {seed}", reference))
        print(line(f"test, candidate, seed {seed}", candidate), "| held:", dict(candidate["holds"]))
        differences.append(candidate["passed"] - reference["passed"])
        reliability.append(candidate["full"] - reference["full"])
    print(f"d = {differences}, S = {sum(differences)}, sums of two = {[a + b for a, b in combinations(differences, 2)]}, A = {sum(reliability)}")
    print("bars: shown at S >= 13 with every sum of two above zero and A >= 0; material at S >= 15")
