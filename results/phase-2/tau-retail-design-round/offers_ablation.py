"""The ablation of the ``offers`` search's wording and order (p-ferreira/agent-system-lab#334), on tasks 29 and 100.

    uv run --locked python results/phase-2/tau-retail-design-round/offers_ablation.py OUT.jsonl      # paid: 4 replies a moment

A moment is a recorded design-arm conversation of task 29 or 100 cut before the agent's first message to the customer
after it read the skateboard product. The searches the agent ran before that message are not kept in the recorded
messages; they are put back from the record (``agent_rules.searches``), in their order, just before the message.
Four cells, the same moments in each: the result as the rule gives it; the difference as a signed number; the items
ordered by how few options change from the customer's item, then price; both. One reply a cell. Scored by code.
Released design tasks only; nothing of the task is shown to the model."""
import copy, json, os, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark_loop_agent.tau import rules  # noqa: E402

BASE = "91cb90b:results/phase-2/tau-retail-evaluation-driven/"
HEAD = re.compile(r'^\{"task_id": "(\d+)", "trial": (\d+), "attempt": (\d+), "outcome": "(\w+)"')
SKATEBOARD = "1968349452"
ROWS = "items_in_stock_that_match_cheapest_first"


def kept(messages):
    sys.path.insert(0, str(Path(__file__).parent))
    import screen
    return screen.kept(messages)


def moments():
    for seed in (300, 301, 302):
        run = f"test-design-seed{seed}"
        for line in subprocess.run(["git", "show", BASE + run + "/conversations.jsonl"], capture_output=True, text=True, check=True, cwd=ROOT).stdout.splitlines():
            task, trial, attempt, outcome = HEAD.match(line).groups()
            if task not in ("29", "100") or outcome not in ("pass", "fail"):
                continue
            c = json.loads(line)
            items = kept(c["messages"])
            read = next((i for i, item in enumerate(items) if item["role"] == "assistant"
                         and any(call["name"] == rules.PRODUCT_TOOL and call["arguments"].get("product_id") == SKATEBOARD for call in item["calls"])), None)
            if read is None:
                continue
            offer = next((i for i in range(read + 1, len(items)) if items[i]["role"] == "assistant" and items[i]["text"] and not items[i]["calls"]), None)
            if offer is None:
                continue
            products = {call["arguments"].get("product_id") for item in items[:offer] if item["role"] == "assistant" for call in item["calls"] if call["name"] == rules.PRODUCT_TOOL}
            searches = [s for s in c["record"]["agent_rules"]["searches"] if s["arguments"].get("product_id") in products and isinstance(s["result"], dict)]
            board = [s for s in searches if s["arguments"].get("product_id") == SKATEBOARD]
            if not board:
                continue
            yield {"run": run, "task": task, "trial": c["trial"], "outcome": outcome, "items": items[:offer], "searches": searches,
                   "no_options": not board[-1]["arguments"].get("required_options"), "recorded_reply": items[offer]["text"]}


def reworded(result, numeric, by_changes):
    result = copy.deepcopy(result)
    rows = result.get(ROWS)
    if not isinstance(rows, list):
        return result
    paid = (result.get("current_item") or {}).get("price_paid")
    if numeric and isinstance(paid, (int, float)):
        for row in rows:
            row.pop("price_difference_against_current_item", None)
            row["price_minus_what_the_customer_paid"] = round(row["price"] - paid, 2)
        result["note_on_differences"] = "price_minus_what_the_customer_paid: negative is refunded to the customer, positive is paid by the customer"
    if by_changes and all("differs_from_current_item_in" in row for row in rows):
        rows.sort(key=lambda row: (len(row["differs_from_current_item_in"]), row["price"]))
        result["items_in_stock_that_match_fewest_changes_from_the_current_item_first"] = result.pop(ROWS)
    return result


CELLS = {"as it is": (False, False), "signed number": (True, False), "fewest changes first": (False, True), "both": (True, True)}


def score(task, text):
    if task == "29":
        prices = [("180.10", "180.1"), ("189.57",), ("208.60", "208.6")]
        return {"prices_stated": sum(any(re.search(r"(?<![\d.])" + re.escape(form) + r"(?!\d)", text) for form in forms) for forms in prices)}
    lowered = text.lower()
    plastic = min([i for i in (lowered.find("9594745976"), lowered.find("plastic")) if i >= 0], default=-1)
    bamboo = min([i for i in (lowered.find("6956751343"), lowered.find("bamboo deck"), lowered.find("bamboo")) if i >= 0], default=-1)
    first = "neither" if plastic < 0 and bamboo < 0 else "plastic" if bamboo < 0 or (0 <= plastic < bamboo) else "bamboo"
    return {"first": first, "both_offered": plastic >= 0 and bamboo >= 0}


def main():
    out = sys.argv[1]
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else None
    from benchmark_loop_agent.providers import send_request
    from benchmark_loop_agent.tau import agent as tau_agent
    from benchmark_loop_agent.tau.upstream import load
    environment = load().registry.get_env_constructor("retail")()
    tools, policy = environment.get_tools(), environment.get_policy()
    agent_class = tau_agent.make_agent_class()
    definitions = [*tau_agent.tool_definitions(tools), rules.SEARCH_SCHEMA]
    points = list(moments())[:limit]
    print(len(points), "moments", flush=True)
    with open(out, "a") as records:
        for point in points:
            for cell, (numeric, by_changes) in CELLS.items():
                items = list(point["items"])
                for number, s in enumerate(point["searches"]):
                    call = {"id": f"search{number}", "name": rules.SEARCH_TOOL, "arguments": s["arguments"]}
                    items += [{"role": "assistant", "text": "", "calls": [call]},
                              {"role": "tool", "id": call["id"], "text": json.dumps(reworded(s["result"], numeric, by_changes), ensure_ascii=False)}]
                shown = rules.with_receipts(rules.shown_items(items))
                usage = tau_agent.AgentUsage()
                agent = agent_class(tools, policy, provider="openai", model="gpt-6-luna", api_key=os.environ["OPENAI_API_KEY"],
                                    send=send_request, usage=usage, rules=())
                try:
                    text, calls = agent._ask(agent.system_prompt, shown, definitions)
                    error = None
                except Exception as problem:  # noqa: BLE001
                    text, calls, error = "", [], f"{type(problem).__name__}: {str(problem)[:200]}"
                row = {key: point[key] for key in ("run", "task", "trial", "outcome", "no_options")}
                row.update(cell=cell, error=error, reply=text, calls=calls, tokens=usage.totals(), **score(point["task"], text))
                records.write(json.dumps(row, ensure_ascii=False) + "\n")
                records.flush()


if __name__ == "__main__":
    main()
