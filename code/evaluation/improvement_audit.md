# Improvement audit

## Baseline inspected

I inspected the current `code/main.py`, evaluator, all 500 existing output rows, the campaign/ads/scope/delivery/outcome/secondary/limit/A-B/video schemas, the sample outputs, and the per-case trace format. The existing solution is a standard-library, deterministic retrieval-and-allocation script. It is not an LLM agent: no SDK, configured provider, environment credential name, local model package, Ollama CLI, or local endpoint was found. The final run must remain honestly labeled offline.

The old evaluator's 500 passes established CSV shape, presence of evidence IDs, eligible inventory, per-placement caps, and arithmetic budget reconciliation. It did not recompute the cited records' metrics, check shared scope caps across multiple allocations, independently validate cutoff behavior, or establish that the selected ads served the objective. Its passing count was therefore too broad to report as decision-quality validation.

## Reproducible defects found in the previous output

1. **Shared scope caps were applied per ad, not in total.** The request for case_37 had two $65 allocations in `scope_655`, while that scope's total cap was $65. The same issue affected 35 requests; case_150 allocated $124 against a $62 scope cap. The old evaluator checked each line separately and passed these rows.
2. **Net-value terms were only partially parsed.** In case_36 the request states `$22 per qualifying unit for ad_09 and $25 for ad_11`. The old regex found only ad_09, reported ad_11 net value as `-$1,340.64` (zero contribution minus spend), and preferred ad_09 on invalid evidence. Both signed per-unit values must be parsed before comparing the products.
3. **Allocation ranked net-value ads by historical total dollars.** This rewards historical volume rather than expected net contribution per rollout dollar. The improved ranking uses expected contribution yield per dollar from each ad's observed rate and parsed signed value, with historical spend treated as cost.
4. **The evaluator did not verify reported metrics against source records.** It only checked JSON and source-ID existence. It would accept incorrect counts/rates and future-report leakage as long as the row reconciled financially.
5. **Creative recommendations were always empty.** There was no image/video inspector or connection from media, copy, segment metrics, and A/B results to a plan.
6. **A/B findings were serialized JSON strings.** They did not explain the arms in readable text, did not distinguish a randomized isolated change from a bundle or confounded comparison, and did not validate consistent measurement windows.
7. **Secondary metrics lost their underlying denominator and observation window in the metric result.** The old calculation could label a zero denominator as confirmed and could divide a null numerator by a denominator.

## Local capability and creative review

- The catalog has `ad_id`, `campaign_id`, `ad_copy`, `cta`, `media_path`, `ad_source`, and `brand`; there are 60 JPEG assets and 28 MP4 assets. Some catalog rows point to multiple newline-separated images.
- Pillow and the Python `pytesseract` wrapper are installed, but the Tesseract executable, OpenCV, FFmpeg, imageio, torch, transformers, local vision model, OpenAI/Anthropic SDKs, Ollama, and provider environment variables are absent.
- I opened the actual Starbucks MP4 in VLC. The 00:00 opening shows a customer holding a drink under “Coffee break?”; at 00:05 the phone UI says “Pick the time that works for you” and shows “3–6 mins or schedule”; the end card says “Download the app and join”. This is a direct visual observation, not a filename inference or model claim.
- I opened all provided JPEG media through image contact sheets. Observed examples include IKEA's dresser/child safety imagery, Target's watch and AirPods product stills, CHAGEE drink/menu cards, Postman's API-sprawl guide layout, Nvidia's server-rack imagery, and DailyObjects' phone-case color/material shots. The code will persist specific observations with their asset paths and will only surface one where the request's evidence makes it relevant.

## Corrections implemented and verification

- The allocator now tracks combined spend per scope and per ad, and limits spend by fulfillment capacity.
- Signed contribution terms are parsed per ad; net-value candidates without a supplied contribution value are not funded. Net-value ranking compares expected net return per rollout dollar. Full-price indivisible commitments are treated as one-block choices.
- Each output metric retains its delivery ID, reported numerator/denominator, observation window, settlement status, and evidence IDs. Pending outcomes stay unknown; report publication and delivery dates are checked against the request cutoff.
- The evaluator independently reloads challenge databases, recomputes primary and secondary metrics, validates citations and cutoff, then checks budget, aggregate caps, eligibility, ad/fulfillment limits, whole-block cases, A/B coverage and causal labels, and output integrity. Verdicts are not assigned from structural validity alone.
- Comparison output includes both arms when the design has multiple delivery rows, with arm totals and windows. The system does not claim causality unless assignment and comparison conditions support it.
- The output generation now records media inspection, metrics, evidence references, comparisons, creative recommendations, and final decisions in per-case JSON traces.
- Regression coverage was expanded for the discovered ad-specific-value parsing defect, missing versus zero rate denominators, shared scope caps, exact case coverage/schema, and local media metadata/observation linkage.

## Media review performed

Pillow contact sheets were opened for all 60 JPEG catalog files. VLC was used to extract frames from 10 unique MP4 assets (representing ads whose files are reused in the catalog); the frames were reviewed in contact sheets. A separate direct VLC review covered the Starbucks scheduled-pickup clip. The resulting manually observed notes are mapped to exact catalog asset paths in `code/media_observations.json`; they were not generated by a vision model. MP4 frame rates and duration are read from the files' sample-timing metadata, and frame-to-second references are approximate. The sampled clips include AT&T phone/offer cards, Calico Critters playset scenes, Bose headphone product/lifestyle frames, Cursor speaker shots, Amazon Grocery app/household scenes, and Cadbury Secret Santa scenes. The remaining MP4 assets were not semantically reviewed; for those, output is limited to available catalog text and database metrics. There is no OCR executable or local vision model.

The allocator uses inspected media only when an allocation and case-specific question make it relevant. Creative recommendations are selective (not filled for every case) and identify the exact source, proposal, and performance/test evidence. Segment engagement is not represented as completed-outcome lift. The regenerated scored output contains 73 creative recommendations (completed A/B treatment retention and case-specific proposals), 95 completed comparisons, and 2 proposed experiments. The remaining 18 of 28 unique MP4 assets were not semantically reviewed.

## LLM and reproducibility

No provider, model, SDK, local inference server, or usable inference endpoint was configured or available in the local runtime. No LLM calls occurred. The offline allocator and evaluator are deterministic for fixed input/database files. `evaluation/usage_report.md` reports zero calls and no token counts.

## Known limits

- The offline deterministic engine does not use a language model for open-ended request interpretation; the rules cover the supplied structured fields and explicit question phrases in this challenge dataset.
- A manually reviewed subset of video assets is documented; 18 of 28 unique MP4 assets were not semantically reviewed. These assets are still path-checked and their MP4 metadata may be inspected, but are not described as visually inspected.
- The challenge provides synthetic historical observations. Passing evaluator checks demonstrates consistency with these records and rules, not statistical significance, forecast certainty, or guaranteed business results.
- The raw Codex rollout/session export is not exposed by this runtime. The transcript package includes the required append-only `log.txt` plus machine-generated per-case evidence/decision traces and a note stating this limitation.
