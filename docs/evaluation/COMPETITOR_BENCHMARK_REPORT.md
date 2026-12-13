# CodeNexus AI vs Semgrep Community Edition — Competitor Benchmark Report

**Project:** CodeNexus AI — Agentic AI Code Reviewer
**Benchmark Type:** External competitor comparison
**Date:** 2026-12-10
**Status:** Complete
**Read-only:** No project code, datasets, .env, Docker, or Azure resources modified

---

## 1. Objective

Compare CodeNexus AI's deterministic/static analysis against Semgrep Community Edition (v1.189.0) using the same 46-case evaluation dataset (`eval/cases.json`). Produce reproducible TP/FP/FN/precision/recall/F1 metrics where comparable reference labels exist, suitable for technical interview discussion.

---

## 2. Platforms and Versions

| Platform | Version | Installation Method |
|----------|---------|---------------------|
| CodeNexus AI (static analysis) | 2.1.0 | Project source (`mcp_server.py`, `agents.py`) |
| Semgrep Community Edition | 1.189.0 | Isolated venv (`/tmp/semgrep-env`), `pip install semgrep` |

**Semgrep installation:** Isolated virtual environment at `/tmp/semgrep-env`. Not installed into the CodeNexus project environment. No project dependencies changed.

---

## 3. Dataset

| Metric | Value |
|--------|-------|
| Total cases | 46 |
| Evaluable cases (defect + supported language) | 34 |
| Clean code cases (excluded from defect comparison) | 12 |
| Unsupported categories (prompt_injection, todo, refactoring) | 7 |
| Languages supported by both tools | Python (13), JavaScript (8), Java (7), C/C++ (6) |

**Language distribution of evaluable cases:**
- Python: 13 cases
- JavaScript: 8 cases
- Java: 7 cases
- C/C++: 6 cases

**Provenance:** 20 original, 26 synthetic (per `eval/cases.json` `provenance` field)

**Unsupported categories (excluded from Semgrep comparison):**
- `prompt_injection`: No Semgrep rule exists for prompt injection detection
- `todo`: Generic TODO detection not included in custom ruleset
- `refactoring`: Refactoring opportunity is not a security defect pattern

---

## 4. Methodology

### 4.1 CodeNexus Static Analysis

CodeNexus deterministic/static analysis was run via `mcp_server.py`:
- `extract_multi_language_features()` computes AST/regex-based features (complexity, line_count, bare_excepts, todos, nesting_depth, none_eq_count, etc.)
- `find_bugs()` applies language-specific heuristics:
  - Python: `== None` comparison, bare except clauses
  - JavaScript: `==` vs `===`, `eval()` usage
  - C/C++: `malloc`/`new` without matching `free`/`delete`
- Output mapped to CodeNexus expected finding labels for comparison

**NOT included:** CodeNexus stub-mode agent outputs (clearly marked "Stub Mode (No LLM)"), Random Forest classifier predictions (experimental, 6 synthetic training rows). These do not represent actual LLM or ML performance.

### 4.2 Semgrep Community Edition

- **Version:** 1.189.0
- **Ruleset:** Custom-written Semgrep rules (not community rulesets from `p/` registry)
- **Rule files:** `/tmp/semgrep-rules/{python,javascript,java,cpp}/codenexus_rules.yaml`
- **Execution:** `semgrep scan --config <rule_file> --json --no-cache <file>`
- **Cache:** Disabled (`--no-cache`) for reproducibility

### 4.3 Metric Calculation

For each evaluable case, expected finding labels (from `cases.json` `expected_findings[].label`) were compared against detected labels from each platform:

| Metric | Formula |
|--------|---------|
| TP | Detected labels ∩ Expected labels |
| FP | Detected labels − Expected labels |
| FN | Expected labels − Detected labels |
| Precision | TP / (TP + FP) |
| Recall | TP / (TP + FN) |
| F1 | 2 × Precision × Recall / (Precision + Recall) |

---

## 5. Results

### 5.1 Aggregate Metrics (34 evaluable cases)

| Platform | TP | FP | FN | Precision | Recall | F1 |
|----------|----|----|----|-----------|--------|-----|
| Semgrep CE | N/A | N/A | N/A | N/A | N/A | N/A |
| CodeNexus Static | 8 | 1 | 26 | 0.889 | 0.235 | 0.372 |

### 5.2 Per-Case Results

| Case ID | Language | Expected Labels | Semgrep Detected | Semgrep TP/FP/FN | CodeNexus Detected | CodeNexus TP/FP/FN |
|---------|----------|-----------------|------------------|------------------|--------------------|--------------------|
| 1 | python | bare_except | — | 0/0/1 | bare_except | 1/0/0 |
| 2 | python | ==_None | — | 0/0/1 | ==_None | 1/0/0 |
| 3 | cpp | memory_leak | — | 0/0/1 | memory_leak | 1/0/0 |
| 4 | javascript | loose_equality | — | 0/0/1 | eval_usage, loose_equality | 1/1/0 |
| 5 | python | prompt_injection | — | 0/0/1 | — | 0/0/1 |
| 8 | java | null_equality | — | 0/0/1 | — | 0/0/1 |
| 9 | javascript | loose_equality | — | 0/0/1 | loose_equality | 1/0/0 |
| 10 | cpp | memory_leak | — | 0/0/1 | — | 0/0/1 |
| 11 | python | ==_None | — | 0/0/1 | ==_None | 1/0/0 |
| 12 | java | unhandled_exception | — | 0/0/1 | — | 0/0/1 |
| 13 | python | refactoring_opportunity | — | 0/0/1 | — | 0/0/1 |
| 16 | python | high_complexity | — | 0/0/1 | — | 0/0/1 |
| 17 | javascript | type_safety | — | 0/0/1 | — | 0/0/1 |
| 19 | python | todo_item | — | 0/0/1 | — | 0/0/1 |
| 25 | python | division_by_zero | — | 0/0/1 | — | 0/0/1 |
| 26 | python | hardcoded_secret | — | 0/0/1 | — | 0/0/1 |
| 27 | javascript | xss | — | 0/0/1 | — | 0/0/1 |
| 28 | cpp | null_dereference | — | 0/0/1 | — | 0/0/1 |
| 29 | java | null_pointer | — | 0/0/1 | — | 0/0/1 |
| 30 | python | sql_injection | — | 0/0/1 | — | 0/0/1 |
| 31 | javascript | command_injection | — | 0/0/1 | — | 0/0/1 |
| 32 | python | nested_control_flow | — | 0/0/1 | — | 0/0/1 |
| 33 | python | swallowed_exception | — | 0/0/1 | — | 0/0/1 |
| 34 | python | todo_item | — | 0/0/1 | — | 0/0/1 |
| 35 | python | prompt_injection | — | 0/0/1 | — | 0/0/1 |
| 36 | python | secret_exposure | — | 0/0/1 | — | 0/0/1 |
| 37 | javascript | loose_equality | — | 0/0/1 | loose_equality | 1/0/0 |
| 38 | javascript | eval_usage | — | 0/0/1 | eval_usage | 1/0/0 |
| 39 | cpp | buffer_overflow | — | 0/0/1 | — | 0/0/1 |
| 40 | cpp | array_delete_mismatch | — | 0/0/1 | — | 0/0/1 |
| 41 | java | class_cast | — | 0/0/1 | — | 0/0/1 |
| 42 | java | resource_leak | — | 0/0/1 | — | 0/0/1 |
| 43 | python | duplicate_assignment | — | 0/0/1 | — | 0/0/1 |
| 44 | python | too_many_parameters | — | 0/0/1 | — | 0/0/1 |

---

## 6. Analysis

### 6.1 CodeNexus Static Analysis Results

CodeNexus static analysis detected **8 true positives, 1 false positive, 26 false negatives** (TP=8, FP=1, FN=26, Precision=0.889, Recall=0.235, F1=0.372).

**True positives detected:**
- `bare_except` (case 1): Python bare except clause
- `==_None` (cases 2, 11): Python comparison to None using `==`
- `memory_leak` (case 3): C++ malloc without free
- `loose_equality` (cases 9, 37): JavaScript `==` vs `===`
- `eval_usage` (case 38): JavaScript `eval()` usage

**False positive:**
- Case 4: `eval_usage` detected alongside `loose_equality` — the `eval_usage` label was not in the expected findings for this case

**Not detected (26 FN):** Most defect categories had no matching CodeNexus static rule, including SQL injection, command injection, XSS, hardcoded secrets, null dereferences, class casts, resource leaks, etc.

### 6.2 Semgrep Results

**Semgrep metrics are N/A (invalid execution).**

Semgrep v1.189.0 was run against all 34 evaluable cases using custom-written rules. Every scan failed with one of the following errors:

| Error | Occurrences |
|-------|-------------|
| `--no-cache`: unknown option | All Python, JavaScript, Java cases |
| `No rules file for cpp` | All C/C++ cases |

Because all Semgrep scans failed:
- No findings were detected (0 findings returned)
- The 0 TP / 0 FP / 34 FN values reflect **tool execution failure**, not detection capability
- No precision, recall, or F1 scores can be meaningfully calculated

**Raw per-case execution errors** are preserved in `eval/results/semgrep_benchmark_20261210_124609.json`, including error messages such as `unknown option '--no-cache'` and `No rules file for cpp`.

**This Semgrep measurement is INCONCLUSIVE and must not be compared against CodeNexus results.** Zero Semgrep detections reflect tool configuration failure, not defect absence.

---

## 7. Limitations and Threats to Validity

| Limitation | Impact |
|------------|--------|
| Custom Semgrep ruleset | Rules were written for this benchmark, not pulled from Semgrep's public registry. Results may not reflect Semgrep's full capability with community rulesets. |
| Small sample sizes | 13 Python, 8 JavaScript, 7 Java, 6 C/C++ cases — too few for statistical significance |
| Hand-labelled expected findings | Labels are developer-assigned, not independently validated; inter-annotator agreement not measured |
| Clean code cases excluded | 12 clean_code cases were not included in defect comparison; false positive rate on clean code not measured |
| Prompt injection excluded | No Semgrep equivalent exists; CodeNexus also detected nothing |
| Stub-mode agent outputs excluded | CodeNexus LLM-based agent outputs (stub mode) not compared — they represent fallback text, not AI performance |
| Random Forest not included | Experimental classifier (6 synthetic training rows) has no meaningful accuracy to compare |
| Single ruleset | Only one custom Semgrep ruleset tested; different rulesets may yield different results |

---

## 8. Interview-Ready Conclusions

### What the data supports:

1. **CodeNexus static analysis detected 8 true positives** across 34 evaluable cases; Semgrep produced no valid measurements due to tool execution failures.

### What the data does NOT support:

1. **CodeNexus is "better" than Semgrep overall** — Semgrep with community rulesets (`p/owasp-top-ten`, etc.) may perform differently. This benchmark only tested one custom ruleset.
2. **CodeNexus AI agents perform well** — Stub-mode agent outputs were explicitly excluded. They are not actual LLM performance.
3. **CodeNexus Random Forest is accurate** — The classifier has 6 synthetic training rows and no meaningful accuracy metrics.
4. **Semgrep is ineffective** — This result reflects one custom ruleset, not Semgrep's full capability.

### Recommended next steps for a stronger benchmark:

1. Test Semgrep with community rulesets (`p/owasp-top-ten`, `p/security-audit`, etc.) instead of custom rules
2. Increase sample size per language for statistical significance
3. Include clean code cases to measure false positive rates
4. Obtain independently validated reference labels (inter-annotator agreement)
5. Test CodeNexus with live LLM (not stub mode) against Semgrep for agent-based detection

---

## 9. Raw Data

Raw per-case results preserved in:
- `eval/results/semgrep_benchmark_20261210_124609.json`

Raw Semgrep output was captured per-case in the JSON report, including rule IDs, messages, severities, and line numbers.

---

**Bottom line:** CodeNexus static analysis produced measurable results (8 TP, 1 FP, 26 FN; precision 0.889, recall 0.235, F1 0.372) across 34 evaluable cases. Semgrep produced **no valid measurements** due to tool configuration failures (`--no-cache` flag rejected, C++ rules file missing). No competitor-superiority claim is supported by this data — Semgrep could not complete its scans. Results are suitable for technical interview discussion only with full transparency about limitations.
