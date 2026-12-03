"""Tests for the agent evaluation module.

Verifies metric calculations, agent scoring, and aggregation.
No live LLM or cloud calls.
"""

import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from eval.agent_eval import (
    score_bug_hunter,
    score_refactor,
    score_documentation,
    score_reviewer,
    evaluate_agent_on_case,
    aggregate_agent_results,
)


class TestBugHunterScoring:
    """Test Bug Hunter TP/FP/FN scoring."""

    def test_tp_when_label_in_output(self):
        result = score_bug_hunter("Found bare_except in code", [{"label": "bare_except", "severity": "medium", "description": "Bare except"}])
        assert result["tp"] == 1
        assert result["fn"] == 0

    def test_fn_when_label_missing(self):
        result = score_bug_hunter("No issues found", [{"label": "bare_except", "severity": "medium", "description": "Bare except"}])
        assert result["tp"] == 0
        assert result["fn"] == 1

    def test_empty_findings(self):
        result = score_bug_hunter("some output", [])
        assert result["tp"] == 0
        assert result["fn"] == 0
        assert result["recall"] is None

    def test_precision_when_tp_fp(self):
        result = score_bug_hunter("Found bare_except", [{"label": "bare_except", "severity": "medium", "description": "Bare except"}])
        # fp=0 by design, so precision=1.0 when tp>0
        assert result["precision"] == 1.0


class TestRefactorScoring:
    """Test Refactor deterministic checks."""

    def test_same_code_score_less_than_1(self):
        code = "x = 1\nprint(x)"
        result = score_refactor(code, code)
        assert result["checks"]["differs_from_original"] is False
        assert result["score"] < 1.0

    def test_different_code_score(self):
        code = "x = 1\nprint(x)"
        result = score_refactor("x = 1\n# refactored\nprint(x)", code)
        assert result["checks"]["differs_from_original"] is True

    def test_empty_output_score(self):
        result = score_refactor("", "x = 1")
        # "" != "x = 1" (differs True), non_empty False, shorter True => 2/3
        assert abs(result["score"] - (2 / 3)) < 0.001


class TestDocumentationScoring:
    """Test Documentation deterministic checks."""

    def test_mentions_filename(self):
        result = score_documentation("File: foo.py\ndef bar(): pass", "def bar(): pass", "foo.py")
        assert result["checks"]["mentions_filename"] is True

    def test_has_doc_marker(self):
        result = score_documentation("""\"\"\"Module doc.\"\"\"\ndef foo(): pass""", "def foo(): pass", "foo.py")
        assert result["checks"]["has_doc_marker"] is True

    def test_empty_output_score_zero(self):
        result = score_documentation("", "x = 1", "foo.py")
        assert result["score"] == 0.0


class TestReviewerScoring:
    """Test Reviewer coverage scoring."""

    def test_coverage_when_label_present(self):
        result = score_reviewer("Found bare_except issue", [{"label": "bare_except", "severity": "medium", "description": "Bare except"}])
        assert result["tp"] == 1
        assert result["fn"] == 0

    def test_coverage_when_label_absent(self):
        result = score_reviewer("No issues", [{"label": "bare_except", "severity": "medium", "description": "Bare except"}])
        assert result["tp"] == 0
        assert result["fn"] == 1


class TestAggregate:
    """Test aggregation of agent results."""

    def test_aggregate_bug_hunter(self):
        results = [
            {"agent": "bug_hunter", "case_id": 1, "tp": 2, "fp": 0, "fn": 1},
            {"agent": "bug_hunter", "case_id": 2, "tp": 1, "fp": 0, "fn": 0},
        ]
        summary = aggregate_agent_results(results)
        assert summary["bug_hunter"]["cases"] == 2
        assert summary["bug_hunter"]["tp"] == 3
        assert summary["bug_hunter"]["fn"] == 1
        assert summary["bug_hunter"]["precision"] == 1.0
        assert summary["bug_hunter"]["recall"] == 3 / 4

    def test_aggregate_unknown_agent(self):
        summary = aggregate_agent_results([])
        for agent in ["reviewer", "bug_hunter", "refactor", "documentation"]:
            assert agent in summary


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])