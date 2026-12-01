# Phase 2: the retail rules against a plain run on tasks they were not fitted to, with repeats

**December 1, 2026 correction.** The `gpt-6-sol` customer used provider-default reasoning. The pinned LiteLLM client dropped the setting labelled `low` in the saved manifests and reports. See the [retail customer reasoning correction](../../retail-customer-reasoning.md).

Work of `p-ferreira/agent-system-lab#301`. `gpt-6-luna` on τ-bench retail, four trials, the customer `gpt-6-sol` served by a Codex subscription through `ao proxy` (`--subscription-proxy … --proxy-roles customer`), the agent and the judges on the API key. Run on November 30 and December 1, 2026. The protocols, written before each step, and the readings are in that repository under `docs/experiments/2026-11-tau-retail-noise-and-bounds.md`, `…-evaluation-driven-rounds.md` and `…-evaluation-driven-test.md`.

The design under test: `--rules offers,order-lock,address,handover-once,receipt`. The first four are #268's (`../tau-retail-rules`); `receipt` is new: upstream's tool prints every item changed by one `modify_pending_order_items` call with the options and price of the last one, the model took that for corrupted data and transferred the customer, and the rule shows the result with a note that says what the print is.

| `gpt-6-luna`, four trials | Seed 300 | Seed 301 | Seed 302 |
| --- | ---: | ---: | ---: |
| 50 design tasks, nothing changed (`noise-design-*`) | 164 of 200 | 166 | 164 |
| 50 design tasks, the design (`round1-design-seed300`) | 172 of 200 | | |
| 64 other tasks, nothing changed, noise step (`noise-other-*`) | 199 of 256 | 179 | 182 |
| 64 other tasks, nothing changed, the test (`test-plain-*`) | 191 of 256 | 190 | 191 |
| 64 other tasks, the design, the test (`test-design-*`) | 201 of 256 | 200 | 204 |

**The test.** The rule was fixed before the noise runs: over three fresh pairs, a gain is shown at 20 more conversations of 768 with every two pairs above zero and no loss of tasks passed in all four trials, and it is material at 30. The design passed 605 of 768 against 572: +10, +10 and +13, with +2, +4 and +7 tasks passed in all four trials. **A material gain, by that rule**, on tasks the rules were not fitted to. #268 had measured +5 of 256 with one run an arm and could not tell it from none.

Stated with it: it clears the higher bar by 3 conversations; one plain pass of the noise step reached 199; the gain is uneven (24 tasks up, 16 down, one task +9); the last 95 conversations of `test-design-seed302` were run a few hours after the rest, after the API key ran out of credit; the 64 had been run before and three of them read after #268; the bounds are a practical tolerance and give no error rate; which of the five rules earns the gain is not known. The agent costs about a fifth more per conversation with the rules ($0.0018 against $0.0015 to $0.0016 by this repository's estimate with `../tau-retail-paragraph/rates-2026-11-26.json`).

## What is here

- `noise-*`, `round1-design-seed300`, `test-*`: each run's `run.json`, `records.jsonl`, `conversations.jsonl` and `report.md`.
- `count.py`: prints every figure of the table and the test's sums from the records (`python3 count.py`).
- `receipt_points.py`, `receipt-screen.jsonl`: the screen of the `receipt` rule before the full run. One reply asked again at the 21 recorded moments after a change of several items: 11 transfers without the note, none with it.

To reproduce a run of the design: `python -m benchmark_loop_agent.tau --output-dir DIR --provider openai --openai-model gpt-6-luna --trials 4 --seed 300 --subscription-proxy http://127.0.0.1:8317/v1 --proxy-roles customer --rules offers,order-lock,address,handover-once,receipt` at commit `4774892` or later; add `--unseen` for the 64 other tasks.
