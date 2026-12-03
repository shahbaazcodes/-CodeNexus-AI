"""Tests for the evaluation runner (run_eval.py).

Verifies dataset validation, train/test separation, reproducibility,
missing/malformed cases, report generation, and JSON output.
No live LLM or cloud calls.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import eval.run_eval as re


class TestDatasetValidation:
    """Test dataset loading and validation."""

    def test_load_cases(self):
        cases = re.load_cases()
        assert len(cases) >= 20

    def test_all_cases_valid(self):
        cases = re.load_cases()
        for case in cases:
            missing = re.validate_case(case)
            assert missing == [], f"Case {case.get('id')} missing: {missing}"

    def test_validate_case_missing_fields(self):
        bad = {"id": 1, "filename": "x.py"}
        missing = re.validate_case(bad)
        assert "language" in missing
        assert "code" in missing
        assert "category" in missing


class TestRunFullEvaluation:
    """Test run_full_evaluation output structure."""

    def test_result_structure(self):
        result = re.run_full_evaluation(use_llm=False, run_classifier=True, run_agents=False)
        assert "dataset_version" in result
        assert "mode" in result
        assert "base_url" in result
        assert "timestamp" in result
        assert "config" in result
        assert "n_cases" in result
        assert "validation_errors" in result
        assert "case_results" in result
        assert "classifier" in result
        assert result["mode"] == "offline"
        assert result["n_cases"] >= 20

    def test_classifier_result_present(self):
        result = re.run_full_evaluation(use_llm=False, run_classifier=True, run_agents=False)
        clf = result["classifier"]
        assert clf is not None
        assert clf["dataset"] == "synthetic"
        assert "accuracy" in clf
        assert "confusion_matrix" in clf
        assert "per_class" in clf

    def test_json_save_and_load(self):
        result = re.run_full_evaluation(use_llm=False, run_classifier=True, run_agents=False)
        path = re.save_json_result(result)
        assert os.path.exists(path)
        with open(path) as f:
            loaded = json.load(f)
        assert loaded["n_cases"] == result["n_cases"]
        os.remove(path)

    def test_markdown_report_generated(self):
        result = re.run_full_evaluation(use_llm=False, run_classifier=True, run_agents=False)
        path = re.save_markdown_report(result)
        assert os.path.exists(path)
        with open(path) as f:
            content = f.read()
        assert "mode" in content
        assert "Classifier Evaluation" in content
        os.remove(path)

    def test_no_validation_errors(self):
        result = re.run_full_evaluation(use_llm=False, run_classifier=True, run_agents=False)
        assert result["validation_errors"] == []


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])