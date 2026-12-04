# v1 milestones

Full plan: <https://claude.ai/artifact/TPsxmSUaunj8f3A2kgNKv9> ("v1 build: manuscript" tab).

| Milestone | Deliverables | Exit gate |
| --- | --- | --- |
| 1. Foundations (week 1) — done | uv project, hash manifest, check-files.ps1; DOCX integrity checks and parser; round-trip test | Truncated DOCX rejected; 200 pages round-trip intact; check-files.ps1 passes |
| 2. Fast signals (week 2) — done (Windows scan with model: 329 s) | Segmentation, chapters, exclusions; surprisal, style baseline, lexicon; edit-trail reader | Fast scan ≤ 15 min on CPU; every window scored; exclusions listed |
| 3. Calibrate (week 3) — code built; needs your data and a calibration run | Calibration set from your writing and sent email; fusion + isotonic calibration; HMM smoothing | FPR ≤ 1% on your writing (strict); recall ≥ 85% on unedited AI and ≥ 60% on lightly edited AI, judged at the balanced setting (3% of your own windows); passage F1 ≥ 0.80; ECE ≤ 0.05. False flags on long-form prose are reported, not graded |
| 4. Remediate (weeks 4–5) — code built; needs a real-manuscript check in Word | Word comments with 3 fix options; ledger and re-scan; HTML report | Opens in Word without repair; re-scan ≤ 2 min; works with no API key |
| 5. Manuscript run (week 6) | Deep mode; disclose and check-ready; full scan and revision | All acceptance tests pass; dismiss rate ≤ 15%; check-ready passes |
