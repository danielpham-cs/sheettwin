# Benchmarks

[← README](../README.md)

## Summary

| What | Data | Result | Details |
|---|---|---|---|
| Python twin: translation | 325 real workbooks with formulas (Enron corpus, 275,603 formula cells) | 97.0% of formula cells translated | [twin.md](twin.md#python-twin-and-verification-v1--v2) |
| Python twin: V1 against Excel | same | 267,261 of 267,262 cells match Excel cell by cell; 267,262 of 267,262 end to end | [twin.md](twin.md#python-twin-and-verification-v1--v2) |
| Python twin: V2 against pycel | same, 3 random scenarios each | 183,404 of 183,404 comparisons agree | [twin.md](twin.md#python-twin-and-verification-v1--v2) |
| Totals that stop short (`range_omits_adjacent`) | Enron Errors Corpus: 36 documented errors in 29 workbooks | 7 of the 15 range errors found at the documented cells (earlier rules: 2); of the 43 such issues raised over the corpus's 57 workbooks, 38 are at documented errors | [how-it-works.md](how-it-works.md#detected-issues) |
| Questions about the data | 30 generated messy workbooks, 180 questions, `gpt-5.4-mini` | 100% correct, against 38.3% for the workbook dumped into the prompt and 73.3% for the same agent on raw sheets | [eval-results.md](eval-results.md) (Vietnamese) |
| Grounded Q&A | the sample workbook, 14 questions × 2 runs, `qwen3:30b-a3b` | 28/28 with SheetIR's checks, 23/28 without | [chat.md](chat.md#structure-and-issue-questions-grounded-qa) |
| Table detection | StatSheets: 257 sheets, 294 tables, held out | F1 78.0% at IoU ≥ 0.8 (learned scorer), 71.5% (hand weights) | [below](#table-detection-benchmark) |
| Local model on Intel Arc | the sample workbook, 3 questions, Qwen3.6-35B-A3B FP8 on 2× Arc Pro B70 (vLLM 0.33, XPU graph) | 86 tokens/s decoding; each answer in 2.3–6.2 s (vLLM 0.26 without the XPU graph: 3.5 tokens/s, 78–115 s). Measured in November 2026; with today's agent (a median of three steps per question) the median answer over three question sets is 6.3 to 7.8 s | [deploy/intel-cloud](../deploy/intel-cloud/README.md#measured-here-quotation_samplexlsx-3-questions) |
| Large files | synthetic CSVs | 100,000 rows × 13 columns (1.3 M cells) imported in 174 s; 148,654 × 13 stopped at the test's 6.5 GB memory limit | [stress-test.md](stress-test.md) (Chinese) |

Each figure comes from the run described under its link, on the data named there.

## Parse verification

`bench/verify_parse.py` checks a SheetIR database against its workbook re-read with plain openpyxl, using none of
SheetIR's parsing code: every non-empty cell is present with the same value or formula (and nothing extra); a workbook
rebuilt from the IR alone has the same cells; the cells each formula reads, found with openpyxl's tokenizer (defined
names and structured references resolved by the checker itself), are its precedents in the IR; translating each
group's anchor formula to every member reproduces the member's formula; planted problems are reported; detected tables
match hand-labeled ranges. A `tamper` run damages the IR first (a value, a cell, a formula, a dependency) and must
fail. `tests/test_verify.py` runs both on the sample.

```bash
uv run python bench/verify_parse.py spec.json -o report.json
```

## Table detection benchmark

`bench/eval_statsheets.py` scores table detection against [StatSheets](https://doi.org/10.5281/zenodo.21967189)
(737 sheets from 14 statistical agencies, table ranges labeled by hand). SheetIR reads only `.xlsx`, so 263 sheets
with 300 labeled tables are used. Download and unzip the dataset, then:

```bash
uv run --with numpy python bench/eval_statsheets.py <path-to>/dataset --jobs 6
```

Predicted ranges (header through total row) are matched one-to-one to labeled ranges by IoU. `--scorer hand|model`
picks the header scorer. Results at the time of writing, on all 263 sheets:

| Detector | P (IoU ≥ 0.8) | R (IoU ≥ 0.8) | F1 (IoU ≥ 0.8) | F1 (exact range) |
|---|---|---|---|---|
| Rule: text header over numbers (v0.1) | 43.6% | 39.7% | 41.5% | 21.3% |
| Hand-scored header, stub/spacer columns, sections, header blocks | 49.6% | 76.0% | 60.0% | 45.8% |

The hand weights and rules were tuned on these same sheets, so that row is optimistic. One OECD codebook sheet,
labeled as a single table, is detected as 118 blocks and accounts for most surplus predictions.

**Learned scorer.** `bench/train_table_model.py` trains two LightGBM classifiers on the features in
`sheetir/tablemodel.py`: is a candidate run a header row, and is a row above a header row part of that header.
Labels come from StatSheets' per-cell annotations, mapped back from its compressed grid (the mapping is checked
against the paired compressed/original table ranges; 2 sheets fail the check and 4 files do not open, leaving 257).
A row counts as a header row when it lies in an annotated table above the table's first `DATA` row and its cells
are mostly `HEADER`. Five-fold cross-validation, split by file; both scorers run on the same held-out sheets:

```bash
uv run --with numpy --with lightgbm python bench/train_table_model.py <path-to>/dataset --jobs 6 [--export sheetir/models]
```

| Scorer (257 sheets, 294 tables, held out) | P (IoU ≥ 0.8) | R (IoU ≥ 0.8) | F1 (IoU ≥ 0.8) | P / R / F1 (exact range) |
|---|---|---|---|---|
| Hand weights | 66.6% | 77.2% | 71.5% | 50.7% / 58.8% / 54.5% |
| Learned (LightGBM) | 81.5% | 74.8% | 78.0% | 64.1% / 58.8% / 61.3% |

The learned scorer mostly removes false tables (surplus predictions drop from 58 to 11) at a small cost in recall
(18 sheets with no table found, against 6). The hand row is still not held out for its rules. `--export` trains
the final models on all 257 sheets; the exported trees match LightGBM's probabilities to within 1e-7.

For reference, the StatSheets paper reports exact-range precision of 76.8% (micro) for its trained LightGBM+CRF
pipeline on all 737 sheets with 5-fold cross-validation. That is not directly comparable: different sheets
(all formats, while SheetIR reads `.xlsx` only) and different folds.
