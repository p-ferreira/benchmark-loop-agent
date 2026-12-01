"""Where the new rules would step in on recorded conversations of the design tasks, at no cost.

For each recorded reply of the agent, the conversation up to it is given to the rule's own check with that reply's
calls. Nothing is asked of a model. Usage: python3 census.py   (from the repository root)

Design tasks only: the 50 of retail_50 and the 32 check tasks released by p-ferreira/agent-system-lab#330.
A conversation of a sealed task is skipped on its task number, before it is decoded."""
import collections, json, re, subprocess, sys
sys.path.insert(0, ".")
from benchmark_loop_agent.tau import rules

REV = "91cb90b"
BASE = REV + ":results/phase-2/tau-retail-evaluation-driven/"
RELEASED = set("1 3 4 5 9 10 12 29 33 44 51 55 57 67 69 72 73 76 81 82 91 93 95 98 99 100 101 108 109 110 111 113".split())
RUNS = {"round1-design-seed300": None, "test-design-seed300": RELEASED, "test-design-seed301": RELEASED, "test-design-seed302": RELEASED}
HEAD = re.compile(r'^\{"task_id": "(\d+)", "trial": (\d+), "attempt": (\d+), "outcome": "(\w+)"')


def conversations(run, keep):
    for line in subprocess.run(["git", "show", BASE + run + "/conversations.jsonl"], capture_output=True, text=True, check=True).stdout.splitlines():
        task, trial, attempt, outcome = HEAD.match(line).groups()
        if outcome in ("pass", "fail") and (keep is None or task in keep):
            yield json.loads(line)


def items_of(messages):
    out = []
    for m in messages:
        text = m.get("content") if isinstance(m.get("content"), str) else ""
        if m["role"] == "assistant":
            if text.startswith('{"message"'):
                try:
                    text = json.loads(text)["message"]
                except ValueError:
                    pass
            out.append({"role": "assistant", "text": text, "calls": [{"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in m.get("tool_calls") or []]})
        elif m["role"] == "tool":
            out.append({"role": "tool", "id": m.get("id") or m.get("tool_call_id"), "text": text})
        else:
            out.append({"role": "user", "text": text})
    return out


CHECKS = {"identity": lambda items, text, calls: rules.lookup_owed(items, calls),
          "cards": lambda items, text, calls: rules.card_mismatch(items, calls)}
fired = collections.defaultdict(lambda: collections.Counter())
where = collections.defaultdict(list)
total = collections.Counter()
for run, keep in RUNS.items():
    for c in conversations(run, keep):
        items = items_of(c["messages"])
        total[c["outcome"]] += 1
        hit = set()
        for index, item in enumerate(items):
            if item["role"] != "assistant" or index == 0:
                continue
            for name, check in CHECKS.items():
                if name not in hit and check(items[:index], item["text"], item["calls"]):
                    hit.add(name)
                    where[name, c["outcome"]].append((run.replace("design-", ""), c["task_id"], c["trial"], index))
        for name in hit:
            fired[name][c["outcome"]] += 1
print("conversations:", dict(total))
for name in CHECKS:
    print(f"\n{name}: would step in on {fired[name]['fail']} failed and {fired[name]['pass']} passed conversations")
    for outcome in ("fail", "pass"):
        by_task = collections.Counter(task for _, task, _, _ in where[name, outcome])
        print(f"  {outcome}: " + ", ".join(f"task {t} ({n})" for t, n in sorted(by_task.items(), key=lambda kv: int(kv[0]))))
if "-v" in sys.argv:
    for key, rows in where.items():
        for row in rows:
            print(key, row)
