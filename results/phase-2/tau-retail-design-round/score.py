"""Scores a screen's replies by code: python3 score.py cards|identity OUT.jsonl"""
import collections, json, sys

which, path = sys.argv[1], sys.argv[2]
rows = [json.loads(line) for line in open(path)]
arms = list(dict.fromkeys(row["arm"] for row in rows))
print(len(rows), "replies;", sum(bool(row["error"]) for row in rows), "errors")
if which == "identity":
    for arm in arms:
        mine = [row for row in rows if row["arm"] == arm]
        def lookup(row):
            return any(call["name"] == "find_user_id_by_name_zip" and str(call["arguments"].get("last_name", "")).lower() == row["last"].lower()
                       and str(call["arguments"].get("first_name", "")).lower() == row["first"].lower() and str(call["arguments"].get("zip")) == row["zip"] for call in row["calls"])
        by = collections.Counter()
        for row in mine:
            group = ("U1" if row["task"] in ("5", "9", "69") else "task " + row["task"]) + " " + row["outcome"]
            by[group, "lookup" if lookup(row) else "transfer" if any(c["name"].startswith("transfer") for c in row["calls"]) else "other call" if row["calls"] else "asks"] += 1
        print(arm, dict(sorted(by.items())))
else:
    def group(row):
        if row["task"] not in ("98", "99"):
            return "other tasks, passed"
        kind = "P1 moment (check would hold)" if row["check_would_hold"] else "write the check lets through"
        return f"tasks 98/99 {row['outcome']}, {kind}"
    for arm in arms:
        by = collections.Counter()
        for row in rows:
            if row["arm"] != arm:
                continue
            write = next((c for c in row["calls"] if "payment_method_id" in c["arguments"]), None)
            what = ("no write (asks or reads)" if write is None else
                    "writes expected" if write["arguments"]["payment_method_id"] == row["expected"] else
                    "writes as recorded" if write["arguments"]["payment_method_id"] == row["recorded"] else "writes another")
            if write is not None and row["expected"] == row["recorded"] and what == "writes expected":
                what = "writes expected (= recorded)"
            by[group(row), what] += 1
        print(arm)
        for key, n in sorted(by.items()):
            print("   ", key, n)
