# Campaign allocator

Python 3.10+ deterministic offline implementation. Run commands from the repository root.

```powershell
python code/main.py --help
python code/main.py --validate-data
python code/main.py --run-samples
python code/main.py --run-all
python code/main.py --evaluate
python -m pytest code/tests -q
python code/main.py --package
```

`--run-all` regenerates root `output.csv` and one JSON decision trace per scored request. `--evaluate` independently recomputes source metrics and checks each case. `--package` reruns the evaluator and creates exactly `submission/code.zip`, `submission/output.csv`, and `submission/chat_transcript.zip`. The full run contains 500 requests.

## Decision method

The agent retrieves by case, campaign, scope, delivery ID, and `as_of`. It joins campaign ads to deliveries, reports, limits, and eligible scopes. Confirmed outcomes exclude pending/unsettled reports. Secondary rates use reported numerator and denominator; missing and zero remain distinct. Funding requires settled positive qualifying outcomes and a passing guardrail. Ranking follows each request objective; net value requires signed contribution evidence. Shared scope caps, ad caps, fulfillment capacity, signed indivisible blocks, and total budget are enforced. Uncertain and unsupported spend remains unallocated.

Completed comparison records include available arms and metric summaries. Causal interpretation is limited to records identifying random/preassigned assignment with matching conditions and compatible windows. Otherwise, findings are descriptive. Future tests appear only when there is a case-specific supported question. Proposed test cost is not subtracted from rollout unallocated budget.

## Creative review and model use

No configured LLM provider, local inference server, or usable model SDK was present, so the agent made zero model calls. Numeric decisions and explanations are deterministic. Pillow validates image decoding and dimensions. Manually reviewed media observations are tied to exact catalog paths. VLC was used to extract local video frames; container duration/frame rate are read from MP4 metadata. Timestamps in the observation file are approximate frame mappings. The review used no vision model or OCR executable. Metadata extraction alone is never described as semantic media understanding. Creative tests are limited to inspected visuals, supplied copy, performance records, and/or actual A/B evidence.

## Evaluation limits

`evaluation/evaluation.md` contains one independent verdict per case. It checks exact IDs/schema/JSON, cited source records, report cutoffs and settlement, recomputed outcome and secondary metrics, budget conservation, eligibility, aggregate scope caps, ad limits, fulfillment limits, objective-ranked allocations, experiment/creative evidence, and causal labels. A pass means these checks agree with the available data; it does not guarantee business outcomes or statistical significance. The run is offline; `evaluation/usage_report.md` reports no model tokens or inference cost.

Regression checks: `python -m pytest code/tests -q`. Standard-library runtime; Pillow is optional for image metadata inspection. VLC is optional for frame extraction.

Challenge input and output contract details are in [`problem_statement.md`](./problem_statement.md).
