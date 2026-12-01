# τ-bench retail report: openai `gpt-6-luna`

- upstream: `sierra-research/tau2-bench` v2.0.0 (`989d3285ae669e49503324bdb9981bf14fccedeb`), benchmark `text-v1`, language `en`, subset `retail_50` (SHA-256 `dc7490f023d1bf9c345edf9c37a8e658298ac3a5be884e012bfb271b3678f2be`)
- agent `gpt-6-luna` (openai); customer `gpt-6-sol` with reasoning `low`; judges: upstream's defaults
- trials 4, seed 300
- subscription proxy: the customer was served by a subscription sign-in through a local proxy; the judges by the API key
- instructions: none (upstream's policy only)
- rules in code: address, handover-once, offers, order-lock, receipt; replies held and asked again: handover-once 27, unsearched 7, same-item 0, order-lock 26, payment 0, state 20; searches run in code: 238; address calls corrected: 0

## Conversations

- tasks: 50; trials: 4; conversations asked for: 200
- scored: 200; unscored: 0; no record yet: 0

## Pass rate

**86.0%** (172 of 200 scored conversations)

Unscored conversations are left out of this rate; they are listed below.

## Tasks passed in all k trials

pass^k as upstream defines it (the chance that k of a task's trials, drawn together, all pass), averaged over the tasks whose every trial is scored (50 of 50 tasks).

| k | pass^k |
| --- | --- |
| 1 | 86.0% |
| 2 | 81.0% |
| 3 | 77.0% |
| 4 | 74.0% |

Tasks left out for an unscored or missing trial: 0

## Unscored

None.

## Tokens, from the attempts that gave the results

| Component | Calls | Uncached input | Cache write | Cache read | Output |
| --- | --- | --- | --- | --- | --- |
| agent | 2701 | 806254 | 0 | 14549464 | 300923 |
| customer `gpt-6-sol` | 1167 | 1186477 | 0 | 103552 | 55874 |
| judges `gpt-5.4-mini-2026-03-17` | 64 | 232938 | 0 | 0 | 9082 |

## Tokens, from unscored attempts (0 still unscored, 0 earlier unscored attempt(s) of conversations since scored or retried)

| Component | Calls | Uncached input | Cache write | Cache read | Output |
| --- | --- | --- | --- | --- | --- |
| agent | 0 | 0 | 0 | 0 | 0 |
| customer | 0 | 0 | 0 | 0 | 0 |
| judges | 0 | 0 | 0 | 0 | 0 |

## Cost

Rates: `results/phase-2/tau-retail-paragraph/rates-2026-11-26.json` (US dollars per 1 million tokens).

The requests of the customer went to the subscription proxy: not charged, and no dollar figure is made for them. The figures below are for the agent and the judges alone.

- cost per scored conversation: $0.0030
  - agent: $0.0019
  - customer: not charged (subscription)
  - judges: $0.0011

- total spent: $0.5922
  - attempts that gave a result: $0.5922
  - unscored attempts, shown apart (0 still unscored, 0 earlier unscored attempt(s) of conversations since scored or retried): none (no tokens used)

