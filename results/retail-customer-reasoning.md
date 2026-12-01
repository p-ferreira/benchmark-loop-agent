# Correction to historical retail customer reasoning

December 1, 2026. The simulated `gpt-6-sol` customer used **provider-default reasoning** in the historical retail
runs. The old `run.json` and report files say `low` because they recorded the configured value. The pinned
LiteLLM client had `drop_params` enabled and omitted the setting for this model. Captures with dummy credentials
at the runner used for #334 showed no reasoning field in either the API's Chat Completions body or the subscription
proxy's Responses body.

Both arms of the #334 sealed comparison used the same customer on the subscription route. The saved scores
and comparisons still describe their original runs. A comparison to an upstream result with explicit low
effort must account for the difference in customer configuration.

New runs omit the effort and record `"customer_reasoning": {"mode": "provider-default"}`. The current
report command gives the corrected label when reading old `gpt-6-sol` manifests. Resuming one of those runs
updates its manifest. For another historical customer model, the report marks the reasoning request as
unverified and the runner requires a new output directory to use provider-default reasoning.

[Lab issue #302](https://github.com/p-ferreira/agent-system-lab/issues/302)
