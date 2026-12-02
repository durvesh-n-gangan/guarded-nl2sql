# Spider dev with the official evaluator

test-suite-sql-eval (github.com/taoyds/test-suite-sql-eval, commit e97acc5), `--etype all` on the 1,034 Spider dev questions, original dev databases (read-only copies opened read-only behind an authorizer; the separate test-suite databases were not used). Recorded answers, no new model runs, prompt as trained. A question back, a refusal or a non-read counts as wrong. nltk's tokenizer runs with preserve_line=True because the punkt data is not installed; it affects only parsing (levels, exact match), not execution accuracy. Script commit df950ba (uncommitted changes); inputs in runs/official_spider/record.json.

| configuration | execution accuracy | by level: easy / medium / hard / extra | exact set match | answered without SQL |
|---|---|---|---|---|
| base 7B (untuned), greedy | **0.784** | 0.923 / 0.825 / 0.707 / 0.548 | 0.544 | 2 |
| fine-tuned 7B, greedy | **0.826** | 0.935 / 0.886 / 0.741 / 0.590 | 0.761 | 4 |
| fine-tuned 7B, read consensus | **0.830** | 0.935 / 0.892 / 0.753 / 0.584 | 0.765 | 36 |

For comparison, PLAN cites 0.79 for an untuned 7B on Spider dev in one study (its own prompt; research_notes/), and the Spider annotation flaws found by SQLoom (PLAN §7) apply to every row.
