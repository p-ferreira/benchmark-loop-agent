# Phase 2: retail through the subscription proxy

**December 1, 2026 correction.** The `gpt-6-sol` customer used provider-default reasoning. The pinned LiteLLM client dropped the setting labelled `low` in the saved manifests and reports. See the [retail customer reasoning correction](../../retail-customer-reasoning.md).

`gpt-6-luna` on the 50 English retail tasks, four trials, without an instruction, with requests answered by a Codex subscription sign-in through `ao proxy` of `p-ferreira/agent-system-lab` (`--subscription-proxy`), run on November 29 and 30, 2026 under the protocol of `p-ferreira/agent-system-lab#300` (`docs/experiments/2026-11-tau-retail-subscription-proxy.md` there). The question: can such a run stand beside the two recorded runs on the API key? Customer `gpt-6-sol`, seed 300, judges on the API key in every run.

| Run | Passed | Tasks passed in all 4 trials | Agent output tokens per call | Charged, by this repository's estimate |
| --- | ---: | ---: | ---: | ---: |
| API key, `phase-1/tau-retail/luna` | 165 of 200 | 35 of 50 | 109.5 | $2.70 |
| API key, `phase-2/tau-retail-paragraph/control-luna` | 165 of 200 | 32 of 50 | 108.8 | $2.66 |
| `comparison`: agent and customer through the proxy | 156 of 200 | 31 of 50 | 65.7 | $0.23 (judges) |
| `customer-only`: customer through the proxy | 159 of 200 | 34 of 50 | 109.6 | $0.52 (agent and judges) |

The bounds fixed beforehand call a run comparable when 158 to 172 conversations pass and 30 to 37 tasks pass in all four trials. **`comparison`: not established** (156). **`customer-only`: comparable** (159 and 34), one conversation above the lower edge.

A difference that may explain the first run, not tested as its cause: on 62 identical agent requests sent to both routes, the subscription's `gpt-6-luna` used 9.5 reasoning tokens per reply against 50.7 on the API, at the same stated effort. The customer `gpt-6-sol` showed no such difference. So the agent stays on the API key. A saved customer reply of these runs has `served_by: subscription` and no `cost`.

Not shown: that the customer's route has no effect (the bands are a practical tolerance from two controls, and 159 is 6 below both); anything beyond one run of each, one day and one seed. No conversation was read. The dollar figures multiply recorded tokens by `../tau-retail-paragraph/rates-2026-11-26.json`; they are not the provider's charge.

Each directory holds `run.json`, `records.jsonl`, `conversations.jsonl` and `report.md`. To regenerate:

    uv run --locked python -m benchmark_loop_agent.tau --report results/phase-2/tau-retail-proxy/customer-only --rates results/phase-2/tau-retail-paragraph/rates-2026-11-26.json
    python3 results/phase-2/tau-retail-proxy/count.py
