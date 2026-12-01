"""The counts of p-ferreira/agent-system-lab#301 from the records in this directory.

    python3 count.py            # from this directory
"""
import json
from collections import Counter
from itertools import combinations
from pathlib import Path

HERE = Path(__file__).resolve().parent


def read(name):
    rows = {}
    for line in open(HERE / name / "records.jsonl"):
        record = json.loads(line)
        rows[(str(record["task_id"]), record["trial"])] = record  # the last record of a slot is its current one
    passes = Counter(task for (task, _), record in rows.items() if record["outcome"] == "pass")
    tasks = {task for task, _ in rows}
    return {"passed": sum(passes.values()), "full": sum(passes[task] == 4 for task in tasks), "of": len(rows),
            "unscored": sum(record["outcome"] not in ("pass", "fail") for record in rows.values())}


def line(label, run):
    return f"{label}: {run['passed']} of {run['of']} passed, {run['full']} tasks in all four trials, {run['unscored']} unscored"


for kind in ("design", "other"):
    runs = [read(f"noise-{kind}-seed{seed}") for seed in (300, 301, 302)]
    for seed, run in zip((300, 301, 302), runs):
        print(line(f"noise, {kind} tasks, seed {seed}", run))
    counts = [run["passed"] for run in runs]
    print(f"  highest minus lowest: {max(counts) - min(counts)}; median {sorted(counts)[1]}")
print(line("round 1, design tasks, seed 300", read("round1-design-seed300")))
differences, reliability = [], []
for seed in (300, 301, 302):
    plain, design = read(f"test-plain-seed{seed}"), read(f"test-design-seed{seed}")
    print(line(f"test, plain, seed {seed}", plain))
    print(line(f"test, design, seed {seed}", design))
    differences.append(design["passed"] - plain["passed"])
    reliability.append(design["full"] - plain["full"])
print(f"d = {differences}, S = {sum(differences)}, sums of two = {[a + b for a, b in combinations(differences, 2)]}, A = {sum(reliability)}")
