# τ-bench retail report: openai `gpt-6-luna`

- upstream: `sierra-research/tau2-bench` v2.0.0 (`989d3285ae669e49503324bdb9981bf14fccedeb`), benchmark `text-v1`, language `en`, subset `retail_50` (SHA-256 `dc7490f023d1bf9c345edf9c37a8e658298ac3a5be884e012bfb271b3678f2be`)
- agent `gpt-6-luna` (openai); customer `gpt-6-sol` with reasoning `low`; judges: upstream's defaults
- trials 4, seed 300
- subscription proxy: the customer was served by a subscription sign-in through a local proxy; the judges by the API key
- instructions: none (upstream's policy only)
- task set: the retail tasks of upstream's base split outside the pinned subset

## Conversations

- tasks: 64; trials: 4; conversations asked for: 256
- scored: 256; unscored: 0; no record yet: 0

## Pass rate

**74.6%** (191 of 256 scored conversations)

Unscored conversations are left out of this rate; they are listed below.

## Tasks passed in all k trials

pass^k as upstream defines it (the chance that k of a task's trials, drawn together, all pass), averaged over the tasks whose every trial is scored (64 of 64 tasks).

| k | pass^k |
| --- | --- |
| 1 | 74.6% |
| 2 | 65.1% |
| 3 | 59.8% |
| 4 | 56.2% |

Tasks left out for an unscored or missing trial: 0

## Unscored

None.

## Tokens, from the attempts that gave the results

| Component | Calls | Uncached input | Cache write | Cache read | Output |
| --- | --- | --- | --- | --- | --- |
| agent | 2909 | 868897 | 0 | 14444347 | 326010 |
| customer `gpt-6-sol` | 1345 | 1297225 | 0 | 90624 | 71677 |
| judges `gpt-5.4-mini-2026-03-17` | 96 | 343730 | 0 | 0 | 12788 |

## Tokens, from unscored attempts (0 still unscored, 0 earlier unscored attempt(s) of conversations since scored or retried)

| Component | Calls | Uncached input | Cache write | Cache read | Output |
| --- | --- | --- | --- | --- | --- |
| agent | 0 | 0 | 0 | 0 | 0 |
| customer | 0 | 0 | 0 | 0 | 0 |
| judges | 0 | 0 | 0 | 0 | 0 |

## Cost

Rates: `results/phase-2/tau-retail-paragraph/rates-2026-11-26.json` (US dollars per 1 million tokens).

The requests of the customer went to the subscription proxy: not charged, and no dollar figure is made for them. The figures below are for the agent and the judges alone.

- cost per scored conversation: $0.0028
  - agent: $0.0015
  - customer: not charged (subscription)
  - judges: $0.0012

- total spent: $0.7097
  - attempts that gave a result: $0.7097
  - unscored attempts, shown apart (0 still unscored, 0 earlier unscored attempt(s) of conversations since scored or retried): none (no tokens used)

