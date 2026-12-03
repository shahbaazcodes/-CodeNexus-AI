# Phase 1 Baseline Audit — CodeNexus AI Evaluation & Benchmarking

**Project:** CodeNexus AI — Agentic AI Code Reviewer  
**Repository:** https://github.com/shahbaazcodes/-CodeNexus-AI.git  
**Audit Type:** Evaluation-only audit (read-only, no application code modified)  
**Date:** 03/12/2026  
**Auditor:** Cline (AI coding agent)

---

## Executive Summary

This Phase 1 audit inspects the existing evaluation infrastructure, the Random Forest risk classifier, the four agents, automated test coverage, and dataset quality for the CodeNexus AI project. The repository contains a labelled evaluation suite of **20 cases**, a scikit-learn **RandomForestClassifier** trained on **6 synthetic rows**, four LangGraph agents (Reviewer, Bug Hunter, Refactor, Documentation), and automated tests covering LLM reliability, web gateway behavior, and usage metering. **No valid held-out test dataset exists**, **no classifier accuracy metrics are computed**, and **no tests verify agent outputs against expected findings**. The project explicitly documents the Random Forest as experimental and not suitable for accuracy claims. These findings are detailed below, clearly separated into Verified Facts, Missing Information, and Recommendations.

## A. Existing Evaluation Infrastructure

### Verified Facts

| Item | Detail | Evidence |
|------|--------|----------|
| Labelled evaluation cases | 20 cases in `eval/cases.json` | `eval/cases.json` lines 1–246; `tests/test_eval_suite.py` line 15 asserts `len(cases) == 20` |
| Case categories | `known_defect` (11), `clean_code` (6), `prompt_injection` (1), `refactoring` (1), `todo` (1) | `UPGRADE_PROGRESS.md` line 463; `eval/cases.json` |
| Language distribution | Python 8, JavaScript 5, C++ 3, Java 4 | `UPGRADE_PROGRESS.md` lines 464–465 |
| Case fields | `id`, `filename`, `language`, `code`, `category`, `expected_findings` | `eval/cases.json` schema (lines 8–19 of `run_eval.py`); `tests/test_eval_suite.py` lines 24–30 |
| `expected_findings` sub-fields | `label`, `severity`, `description` | `eval/cases.json` lines 8–13; `tests/test_eval_suite.py` lines 145–153 |
| Evaluation runner | `eval/run_eval.py`, function `evaluate_cases(cases, use_llm=False)` | `eval/run_eval.py` lines 73–89 |
| Offline mode default | `use_llm=False` → stubs findings directly from `expected_findings`; always `success=True`, latency 0.1s | `eval/run_eval.py` lines 79–83 |
| Metric helper | `find_metrics(tp, fp, fn, metric="f1")` computes precision, recall, F1 | `eval/run_eval.py` lines 22–70 |
| Metric test coverage | `tests/test_eval_suite.py` `TestMetricCalculations` covers zero-denominator and normal cases for precision/recall/F1 | `tests/test_eval_suite.py` lines 45–82 |
| Report generation tests | `TestReportGeneration` checks for `mode`, `timestamp`, `base_url` in JSON/Markdown reports (conditional on `eval/results` directory existing) | `tests/test_eval_suite.py` lines 109–133 |
| Offline mode test | `TestOfflineMode` verifies `LLM_ENABLED` env handling | `tests/test_eval_suite.py` lines 154–161 |
| Supported language enum | `python`, `javascript`, `cpp`, `c++`, `java` | `eval/run_eval.py` line 14; `eval/cases.json` |
| Supported category enum | `known_defect`, `clean_code`, `prompt_injection`, `refactoring`, `todo` | `eval/run_eval.py` line 16; `eval/cases.json` |

### Missing Information

| Item | Status |
|------|--------|
| Whether `eval/results/` directory exists with generated reports | Not verified — tests are conditional on directory existence |
| Whether `evaluate_cases` has ever been run with `use_llm=True` against a live API | Not verified — no evidence in repo |
| Location of any baseline/reference results from prior evaluation runs | Not found |

### Recommendations

- Create a separate held-out test set disjoint from any future training data before computing classifier metrics.
- Record baseline evaluation results (JSON/Markdown reports) in `eval/results/` so `TestReportGeneration` is unconditional.

## B. Classifier Evaluation Methodology and Available Metrics

### Random Forest Risk Classifier — Verified Facts

| Item | Detail | Evidence |
|------|--------|----------|
| Implementation location | `mcp_server.py`, function `train_ml_risk_classifier()` | `mcp_server.py` lines 21–36 |
| Model class | `sklearn.ensemble.RandomForestClassifier(n_estimators=10, random_state=42)` | `mcp_server.py` line 32 |
| Input features | `[complexity, line_count, bare_excepts, todo_count, nesting_depth]` (5 features) | `mcp_server.py` lines 23–30 |
| Feature extraction | Python: `ast.parse` (bare_excepts, none_eq, ifs, loops, nesting depth); Java/C++/JS: regex-based | `mcp_server.py` lines 44–101 |
| Labels | 4 classes: 0=Low, 1=Medium, 2=High, 3=Critical | `mcp_server.py` lines 31, 37 |
| Training data size | **6 synthetic rows**, manually assigned labels | `mcp_server.py` lines 23–31; `INTERVIEW.md` line 83; `AWS_DEPLOYMENT_REPORT.md` line 557 |
| Training/test split | **None** — all 6 rows used for training, no held-out split | `mcp_server.py` lines 21–36 |
| Cross-validation | **None** | Not present in `mcp_server.py` |
| Model instance | `ml_model = train_ml_risk_classifier()` at module load | `mcp_server.py` line 36 |
| Prediction call site | `mcp_server.py` line 111: `risk_idx = ml_model.predict(features)[0]` | `mcp_server.py` lines 107–133 |
| Risk label mapping | `RISK_MAP = {0: "Low", 1: "Medium", 2: "High", 3: "Critical"}` | `mcp_server.py` line 37 |
| `ml_classifier` flag | Every metrics response includes `"ml_classifier": "experimental"` | `mcp_server.py` line 132 |
| Deterministic health score | Formula: `100 - ((complexity*2) + (bare_excepts*10) + (nesting_depth*5) + (todos*2))`, floored at 5, capped at 100 (or 50 on parse error) | `mcp_server.py` lines 116–120 |
| Primary trusted signal | Deterministic health score, **not** ML-derived | `mcp_server.py` comments lines 12–19 |

### Available Metrics — Verified Facts

| Metric | Computed? | Location | Notes |
|--------|-----------|----------|-------|
| Precision | Yes (helper only) | `eval/run_eval.py` `find_metrics` | Not applied to any dataset; no TP/FP/FN aggregation |
| Recall | Yes (helper only) | `eval/run_eval.py` `find_metrics` | Not applied to any dataset |
| F1-score | Yes (helper only) | `eval/run_eval.py` `find_metrics` | Not applied to any dataset |
| Accuracy | **No** | — | No accuracy computation anywhere |
| Confusion matrix | **No** | — | Not implemented |
| Class-wise metrics | **No** | — | Precision/recall/F1 not broken down per class |
| ROC/AUC | **No** | — | Not implemented |
| Classifier train/test evaluation | **No** | — | Model trained on all 6 rows; never evaluated |

### Missing Information

| Item | Status |
|------|--------|
| Any recorded classifier predictions on real-world code | Not found |
| Any comparison of ML `risk_level` vs deterministic `health_score` | Not found |
| Any stored confusion matrix or per-class breakdown | Not found |

### Recommendations

- Do not report accuracy, precision, recall, or F1 for the classifier until a held-out test set with independent labels exists.
- The 6-row synthetic training set cannot produce statistically meaningful metrics (explicitly acknowledged in `mcp_server.py` comments and `INTERVIEW.md`).
- Treat `risk_level` as a heuristic, not a verified prediction; the deterministic `health_score` is the primary signal.

## C. Agent-Level Testing Coverage

### Four Agents — Verified Facts

| Agent | Function | Location | Behavior |
|-------|----------|----------|----------|
| Reviewer | `reviewer_node(state)` | `agents.py` line 929 | Calls MCP `/code/analyze`, builds LLM prompt with static findings, calls `call_llm(agent="reviewer")` |
| Bug Hunter | `bug_hunter_node(state)` | `agents.py` line 947 | Calls MCP `/code/find_bugs`, builds LLM prompt, calls `call_llm(agent="bug_hunter")` |
| Refactor | `refactor_node(state)` | `agents.py` line 965 | Calls MCP `/code/refactor`, builds LLM prompt, calls `call_llm(agent="refactor")` |
| Documentation | `docs_node(state)` | `agents.py` line 976 | Calls MCP `/code/document`, builds LLM prompt, calls `call_llm(agent="documentation")` |

### Execution Flow — Verified Facts

| Item | Detail | Evidence |
|------|--------|----------|
| LangGraph graph | `StateGraph(AgentState)` with 4 nodes connected sequentially: reviewer → bug_hunter → refactor → documentation → END | `agents.py` lines 987–997 |
| `graph_engine` | Compiled graph: `workflow.compile()` | `agents.py` line 999 |
| Actual runtime | `run_pipeline()` does **not** use `graph_engine`; invokes all 4 nodes concurrently via `asyncio.gather(return_exceptions=True)` | `agents.py` lines 1001–1049 |
| Concurrency model | All four agents run in parallel; one slow/failed agent does not block others | `agents.py` comments lines 1003–1004 |
| Merge strategy | `merge_artifacts`-style dict update; exceptions produce empty string per agent | `agents.py` lines 1038–1047 |
| LLM router | `call_llm()` routes Gemini (primary) → Groq (fallback) with circuit breaker, Redis cache, quota limiter | `agents.py` lines 654–827 |
| Circuit breaker | `GeminiCircuitBreaker` (CLOSED/OPEN/HALF), process-local | `agents.py` lines 255–384 |
| Quota limiter | `GeminiQuotaLimiter` with semaphore, RPM, TPM controls | `agents.py` lines 145–214 |
| Fallback behavior | On provider failure returns clearly marked "Unavailable" result, never fabricates findings | `agents.py` `_unavailable_result`, lines 829–863 |

### Agent-Level Tests — Verified Facts

| Test File | Coverage | Evidence |
|-----------|----------|----------|
| `tests/test_llm_reliability.py` | LLM enable/disable, stub mode, Gemini primary, Groq fallback, transient retries, 503 handling, circuit breaker open/half/reset, cooldown, auth errors, bounded retry budget, no duplicate retries, shared quota concurrency, 429 handling, exception variable scoping, timeout, token budget, no fabrication on Groq failure, timing instrumentation, merge artifacts, Redis cache correctness (key construction, hits/misses, TTL, malformed payloads, model/prompt invalidation) | Full file reviewed |
| `tests/test_web_gateway.py` | Valid input, missing/empty content, path traversal, unsupported language, oversized content, MCP unavailable degradation, malformed pipeline output, missing fields, LLM disabled, stub mode determinism, markdown export, markdown export no network, health endpoints, pipeline exception graceful degradation, malformed output single repair then 422, authentication (missing/invalid/valid keys), no provider call on auth failure | Full file reviewed |
| `tests/test_usage_meter.py` | Gemini/Groq token extraction, cost estimation, request/cost/token limit enforcement, no fallback bypass, missing metadata as zero, reserve/commit/release lifecycle, concurrent reservations, reset, enabled/disabled switch | Full file reviewed |
| `tests/test_eval_suite.py` | Dataset schema, metric calculations, report generation (conditional), offline mode | Full file reviewed |

### Missing Agent-Level Test Coverage — Verified Gaps

| Gap | Status |
|-----|--------|
| Tests verifying agent outputs match `expected_findings` from `eval/cases.json` | **Absent** |
| Tests for classifier accuracy or risk-level correctness | **Absent** |
| Tests verifying each agent's LLM prompt content | **Absent** |
| Concurrency tests specific to agent nodes (beyond quota semaphore in LLM tests) | **Absent** |
| Error-handling tests for individual agent node failures (MCP down, malformed MCP response) | **Absent** |
| Reliability tests for agent output merging under partial failure | **Absent** |

### Recommendations

- Add tests that run each agent node against labelled cases and compare LLM/static output to `expected_findings`.
- Add concurrency/reliability tests for `run_pipeline` under simulated MCP and LLM failures.
- Do not claim agent accuracy without output-vs-expected validation.

## D. Dataset Quality and Limitations

### Verified Facts

| Attribute | Detail | Evidence |
|-----------|--------|----------|
| Total cases | 20 | `tests/test_eval_suite.py` line 15 |
| Unique IDs | Yes (1–20) | `eval/cases.json`; `tests/test_eval_suite.py` lines 17–22 |
| Language coverage | Python, JavaScript, C++, Java | `eval/cases.json` |
| Category coverage | known_defect, clean_code, prompt_injection, refactoring, todo | `eval/cases.json` |
| `expected_findings` present | All cases have label/severity/description structure | `tests/test_eval_suite.py` lines 145–153 |
| Python syntax validation | `Python code syntax verified via ast.parse` | `UPGRADE_PROGRESS.md` line 506 |
| Case sizes | Small snippets (1–20 lines) | `eval/cases.json` manual inspection |
| Held-out test split | **None** — all 20 cases constitute the entire dataset | No train/test split code found |

### Limitations

| Limitation | Impact |
|------------|--------|
| Only 20 cases total | Insufficient for generalization or statistically meaningful accuracy claims |
| No held-out split | Cannot measure generalization; any evaluation reuses the same data |
| Small code snippets | Does not represent real-world file size or complexity |
| Single finding per defect case (mostly) | `expected_findings` arrays typically contain 1 item; does not capture multi-issue files |
| No severity distribution balance | Severity values vary but not balanced across categories |
| No real-world or open-source project code | All cases are synthetic snippets |

### Missing Information

| Item | Status |
|------|--------|
| Inter-annotator agreement on labels | Not found |
| Label provenance (who labelled, when, criteria) | Not found |
| Whether cases were derived from real bugs | Not found |

### Recommendations

- Expand the dataset with real-world code samples across more languages and larger files.
- Create a held-out test set disjoint from any development/training data.
- Document label provenance and inter-annotator agreement.

## E. Potential Data Leakage or Evaluation Risks

### Verified Risks

| Risk | Detail | Evidence |
|------|--------|----------|
| Offline mode is a stub | `evaluate_cases(use_llm=False)` copies `expected_findings` directly → 100% pass rate, measures nothing | `eval/run_eval.py` lines 79–83 |
| Classifier trained on all data | 6 synthetic rows used for training with no held-out set → perfect training fit possible, zero generalization evidence | `mcp_server.py` lines 21–36 |
| No train/test split for classifier | All data is training data; no way to measure overfitting | `mcp_server.py` lines 21–36 |
| Small synthetic classifier dataset | 6 rows across 4 classes → some classes may have ≤1 sample; metrics would be meaningless | `mcp_server.py` lines 23–30 |
| No class imbalance handling | Classifier trained on manually assigned labels with unknown distribution | `mcp_server.py` lines 23–31 |
| Agent outputs not compared to expected | No test asserts that agent review/bugs/refactored/docs match `expected_findings` | Test files reviewed; no such assertions found |
| `risk_level` vs `health_score` divergence | ML risk level and deterministic health score can disagree; no guidance on which to trust | `mcp_server.py` lines 112–120 |

### Missing Information

| Item | Status |
|------|--------|
| Whether any agent output was ever compared to `expected_findings` | Not found |
| Whether classifier predictions were ever logged for audit | Not found |

### Recommendations

- Disable or clearly mark offline-mode evaluation as non-scoring; require `use_llm=True` for meaningful runs.
- Never use the 6-row synthetic classifier for accuracy claims without independent test data.
- Add agent-output-vs-expected validation to close the leakage gap between labelled cases and actual agent behavior.

## F. Missing Measurements

The following measurements are **not currently computed** anywhere in the codebase:

| Measurement | Status | Why It Matters |
|-------------|--------|----------------|
| Classifier accuracy | **Absent** | Cannot claim classifier performance |
| Classifier precision (per-class and macro) | **Absent** | Cannot claim defect detection quality |
| Classifier recall (per-class and macro) | **Absent** | Cannot claim defect coverage |
| Classifier F1-score (per-class and macro) | **Absent** | Cannot claim balanced classifier performance |
| Confusion matrix | **Absent** | Cannot see which risk levels are confused |
| Class-wise metrics | **Absent** | Cannot identify per-class weaknesses |
| Agent output accuracy vs `expected_findings` | **Absent** | Cannot claim agent correctness |
| Agent precision/recall for bug detection | **Absent** | Cannot claim bug-hunter quality |
| Agent latency breakdown by agent | **Partial** | `_Timing` exists per LLM call, but not aggregated per agent in pipeline output |
| Agent concurrency reliability (partial failure handling) | **Absent** | `return_exceptions=True` swallows failures; no test verifies behavior |
| Competitor comparison metrics | **Absent** | No benchmarking infrastructure exists |
| Cross-language performance comparison | **Absent** | No per-language metric aggregation |

## G. Recommended Next Steps for Phase 2

| Priority | Recommendation | Rationale |
|----------|---------------|-----------|
| 1 | Create a held-out test set disjoint from the 20 labelled cases | Required before any accuracy claim |
| 2 | Expand dataset beyond 20 synthetic snippets to real-world code | Current dataset too small for generalization |
| 3 | Implement classifier evaluation: train/test split, accuracy, precision, recall, F1, confusion matrix, class-wise metrics | Classifier currently has zero measured metrics |
| 4 | Add agent-output-vs-expected tests comparing each agent's output to `eval/cases.json` `expected_findings` | Closes the gap between labelled cases and agent behavior |
| 5 | Add concurrency and partial-failure tests for `run_pipeline` | Agents run concurrently; failure handling untested |
| 6 | Document `risk_level` as experimental heuristic; emphasize deterministic `health_score` as primary signal | Already documented in code comments; reinforce in product docs |
| 7 | Do not publish accuracy percentages or competitor comparisons until steps 1–4 are complete | Explicit project constraint |
| 8 | Record baseline evaluation results in `eval/results/` | Makes report generation tests unconditional |

## Summary of Findings

| Area | Verified Finding |
|------|-----------------|
| Evaluation suite | 20 labelled cases exist; schema validated; offline runner stubs results (100% pass, non-scoring) |
| Random Forest classifier | Implemented in `mcp_server.py`; 6 synthetic rows, 5 features, 4 risk labels; **no train/test split, no evaluation metrics** |
| Held-out test dataset | **Does not exist**; all 20 cases are the entire dataset |
| Accuracy/precision/recall/F1 | Helper function `find_metrics` exists but is **never applied** to classifier or agent outputs |
| Confusion matrix / class-wise metrics | **Not implemented** |
| Four agents | Implemented in `agents.py`; run concurrently via `asyncio.gather`; LLM routed Gemini→Groq with circuit breaker, cache, quota |
| Agent output tests | **None** — no tests verify agent outputs against `expected_findings` |
| LLM reliability tests | Comprehensive (`tests/test_llm_reliability.py`) |
| Web gateway tests | Comprehensive (`tests/test_web_gateway.py`) |
| Usage meter tests | Comprehensive (`tests/test_usage_meter.py`) |
| Languages actually supported | Python (AST-based), JavaScript/TypeScript, Java, C++ (regex-based); verified in `mcp_server.py` `extract_multi_language_features` and `web_server.py` `SUPPORTED_LANGUAGES` |
| Competitor benchmarking | **Not completed; no infrastructure exists** |

**No accuracy percentages are claimed in this report. No competitor benchmarking has been performed.**

## Files Created / Modified

| File | Action | Reason |
|------|--------|--------|
| `docs/evaluation/PHASE_1_BASELINE_AUDIT.md` | **Created** | Phase 1 audit report (this document) |

**No application code, tests, configuration, Docker files, infrastructure, or existing tests were modified.** No deployment commands were executed. No AWS/Azure resources were created or registered. No secrets were exposed.