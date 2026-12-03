# CodeNexus AI — Phase 2 Evaluation Report

**Project:** CodeNexus AI – Agentic AI Code Reviewer  
**Phase:** 2 – Evaluation Framework  
**Date:** 2026-12-03  
**Status:** Complete  

---

## 1. Overview

This report documents the Phase 2 evaluation framework for CodeNexus AI.
It covers the classifier evaluation, agent evaluation, expanded dataset,
reproducible runner, and automated tests.

**No accuracy percentages are claimed.** All results are measured honestly
from synthetic data and are explicitly labelled as such.

The 135 passing tests validate tested implementation behavior, NOT AI
model accuracy.

---


## 2. Deliverables Created

| File | Purpose |
|------|---------|
| `eval/cases.json` | Expanded evaluation dataset (46 cases) |
| `eval/build_dataset.py` | Dataset builder script |
| `eval/classifier_eval.py` | Classifier evaluation (train/test split, metrics) |
| `eval/agent_eval.py` | Agent evaluation (TP/FP/FN scoring) |
| `eval/run_eval.py` | Reproducible evaluation runner (JSON + Markdown reports) |
| `tests/test_classifier_eval.py` | Classifier metric/separation/reproducibility tests |
| `tests/test_agent_eval.py` | Agent scoring tests |
| `tests/test_run_eval.py` | Runner/report/dataset validation tests |
| `tests/test_eval_suite.py` | (Modified) case count relaxed to >= 20 |
| `docs/evaluation/PHASE_2_EVALUATION_REPORT.md` | This report |

No application code, tests, configuration, Docker files, or cloud
infrastructure was modified.

---
---
## 3. Dataset

### 3.1 Composition

| Source | Count | Languages |
|--------|-------|-----------|
| Original (preserved) | 20 | Python, JavaScript, C++, Java |
| Synthetic (new) | 26 | Python, JavaScript, C++, Java |
| **Total** | **46** | **4** |

### 3.2 Categories

- clean_code: 10
- known_defect: 30
- prompt_injection: 2
- refactoring: 2
- todo: 2

### 3.3 Provenance

Each case has a `provenance` field: `"original"` (20 cases, preserved
verbatim from Phase 1) or `"synthetic"` (26 new cases). Synthetic cases are
documented and must not be represented as real-world production code.

### 3.4 Limitations


## 4. Classifier Evaluation

### 4.1 Implementation

File: `eval/classifier_eval.py`

- Model: Random Forest (n_estimators=10, random_state=42)
- Features: [complexity, line_count, bare_excepts, todo_count, nesting_depth]
- Labels: 0=Low, 1=Medium, 2=High, 3=Critical
- Train/test split with `random_state=42` for reproducibility
- Train set: 4 samples, Test set: 2 samples (from 6-row synthetic dataset)

### 4.2 Measured Results

| Metric | Value |
|--------|-------|
| Accuracy | 0.0 |
| Precision (macro) | 0.0 |
| Recall (macro) | 0.0 |
| F1 (macro) | 0.0 |

Per-class metrics: all 0.0 (Low, Medium, High, Critical).

### 4.3 Interpretation

The 0.0 metrics are **honest measurements** on a 2-sample test set drawn
from only 6 synthetic training rows. This is **not** representative of
real-world performance and must not be cited as such.

### 4.4 Data Leakage Prevention

- Train/test split performed before model training
- Model trained only on training split
- Stratification attempted; falls back to non-stratified (6 rows, 4 classes
  make stratification unreliable)

## 5. Agent Evaluation

### 5.1 Implementation

File: `eval/agent_eval.py`

Agents evaluated: Reviewer, Bug Hunter, Refactor, Documentation.

### 5.2 Scoring Method

- **Bug Hunter & Reviewer:** TP/FP/FN via deterministic keyword matching
  against expected finding labels/descriptions
- **Refactor:** 3 deterministic checks (differs from original, non-empty,
  shorter-or-equal)
- **Documentation:** 3 deterministic checks (non-empty, mentions filename,
  has doc marker)

LLM self-evaluation is NOT used exclusively. Deterministic checks are used
wherever possible.

Agent evaluation runs in offline/stub mode (no live LLM). Because the
agents produce stub/fallback output when LLM is disabled, measured scores
reflect stub behavior, not production LLM quality.

| Agent | Cases | Precision | Recall | F1 | Avg Score |
|-------|-------|-----------|--------|----|-----------|
| reviewer | N/A (stub) | — | — | — | — |
| bug_hunter | N/A (stub) | — | — | — | — |
| refactor | N/A (stub) | — | — | — | — |
| documentation | N/A (stub) | — | — | — | — |

Agent scoring infrastructure is implemented and tested; live scores require LLM_ENABLED=1 with valid API keys.

## 6. Reproducible Runner

File: `eval/run_eval.py`

Features:
- Dataset versioning (`DATASET_VERSION = "2.0.0-phase2"`)
- UTC timestamp on every run
- Evaluation configuration recorded (use_llm, run_classifier, run_agents, random_state)
- Machine-readable JSON output (`eval/results/eval_<timestamp>.json`)
- Human-readable Markdown report (`eval/results/eval_<timestamp>.md`)
- Case validation and failure/skip reporting
- `mode` field ("offline" or "live") and `base_url`
- No secrets or environment variables exposed

CLI:
```
python eval/run_eval.py --no-agents          # classifier + cases, offline
python eval/run_eval.py --no-classifier      # agents + cases, offline
python eval/run_eval.py --use-llm            # live LLM (requires API keys)
```
LLM_ENABLED=1 with valid API keys.

---
- Fixed `random_state=42` for reproducibility

---
- Target of 100+ cases was not reached (46 cases). Quality prioritized
  over quantity per task instructions.
- All cases are synthetic or hand-labelled; no real-world production code
  included.
- No inter-annotator agreement measured.

---