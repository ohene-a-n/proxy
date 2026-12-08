# Local validation — December 8, 2026

The complete 14-case suite ran through the real C proxy and Python compressor with local Mistral as destination, summarizer, and one judge. All 28 destination calls succeeded. Thirteen cases compressed; the short control remained unchanged. All 14 cases ultimately received valid ratings; two initial malformed judge responses were preserved and retried after enforcing a structured response schema.

Across compressed cases, mean destination input-token reduction was 85.15%. Across all cases, the single judge's mean direct rating was 4.81/5 and proxy rating was 2.43/5. These results expose loss of important historical facts in the existing short-summary strategy. They are evidence from synthetic cases and one judge, not a general quality estimate. The default cloud prices are illustrative projections. No paid cloud calls were made.

Eight automated tests passed, including actual proxy forwarding with deterministic local model servers, summary cache accounting, and fail-open behavior. The C proxy built successfully. Streamlit's AppTest rendered the page and saved-history charts without exceptions; its HTTP health check returned OK. Exported token charts were visually inspected. The full report, figures, raw records, and SQLite database are in the git-ignored `eval/results/` directory.

Support for three configured judges is implemented; this validation used one installed model to keep the run practical. Model-as-judge bias is a limitation when the destination and judge are the same model. Cloud transport is implemented and TLS verification is enabled, but no live cloud account was exercised.
