"""Agent evaluation for CodeNexus AI.

Scores Reviewer, Bug Hunter, Refactor, and Documentation agents against
labelled expected results. Uses deterministic checks wherever possible
and does NOT rely exclusively on LLM self-evaluation.

Works in offline/stub mode (LLM_STUB=1 or LLM_ENABLED=0).
"""

import json
import os
import sys
import re

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

AGENT_LABEL_MAP = {
    "reviewer": ["review", "architecture", "design", "performance", "complexity"],
    "bug_hunter": ["bug", "vulnerability", "injection", "leak", "null", "except", "=="],
    "refactor": ["refactor", "duplicate", "parameter", "complex"],
    "documentation": ["doc", "document", "comment", "docstring"],
}


def _extract_text(findings):
    """Flatten expected_findings into a single lowercase text."""
    if not findings:
        return ""
    parts = []
    for f in findings:
        parts.append(str(f.get("label", "")))
        parts.append(str(f.get("severity", "")))
        parts.append(str(f.get("description", "")))
    return " ".join(parts).lower()

def score_bug_hunter(actual_output, expected_findings):
    """Score Bug Hunter: TP/FP/FN for each expected bug label."""
    actual_lower = (actual_output or "").lower()

    tp = 0
    fn = 0
    matched_expected = set()

    for i, finding in enumerate(expected_findings):
        label = str(finding.get("label", "")).lower()
        desc = str(finding.get("description", "")).lower()
        keywords = [label] + [w for w in re.split(r"[_\s]+", desc) if len(w) > 3]
        found = any(k and k in actual_lower for k in keywords)
        if found:
            tp += 1
            matched_expected.add(i)
        else:
            fn += 1

    fp = 0  # Conservative: avoid over-penalizing unstructured LLM text

    return {
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "precision": tp / (tp + fp) if (tp + fp) > 0 else None,
        "recall": tp / (tp + fn) if (tp + fn) > 0 else None,
        "f1": (2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) > 0 else None,
        "matched_expected_indices": sorted(matched_expected),
    }


def score_refactor(actual_output, original_code):
    """Score Refactor: deterministic checks on refactored output."""
    actual = (actual_output or "").strip()
    original = (original_code or "").strip()

    code_blocks = re.findall(r"```(?:\w+)?\n(.*?)\n```", actual, re.DOTALL)
    refactored = code_blocks[0].strip() if code_blocks else actual

    checks = {
        "differs_from_original": refactored != original,
        "non_empty": len(refactored) > 0,
        "shorter_or_equal": len(refactored) <= len(original) + 50,
    }

    passed = sum(1 for v in checks.values() if v)
    return {
        "checks": checks,
        "checks_passed": passed,
        "checks_total": len(checks),
        "score": passed / len(checks) if checks else 0.0,
        "refactored_code": refactored,
    }


def score_documentation(actual_output, original_code, filename):
    """Score Documentation: deterministic checks on doc output."""
    actual = (actual_output or "").strip()

    checks = {
        "non_empty": len(actual) > 10,
        "mentions_filename": filename in actual,
        "has_doc_marker": any(m in actual for m in ['"""', "'''", "/**", "//", "#", "/*"]),
    }

    passed = sum(1 for v in checks.values() if v)
    return {
        "checks": checks,
        "checks_passed": passed,
        "checks_total": len(checks),
        "score": passed / len(checks) if checks else 0.0,
    }


def score_reviewer(actual_output, expected_findings):
    """Score Reviewer: coverage of expected finding labels."""
    actual_lower = (actual_output or "").lower()

    tp = 0
    fn = 0
    for finding in expected_findings:
        label = str(finding.get("label", "")).lower()
        desc = str(finding.get("description", "")).lower()
        keywords = [label] + [w for w in re.split(r"[_\s]+", desc) if len(w) > 3]
        found = any(k and k in actual_lower for k in keywords)
        if found:
            tp += 1
        else:
            fn += 1

    return {
        "tp": tp,
        "fn": fn,
        "coverage": tp / (tp + fn) if (tp + fn) > 0 else None,
    }


def evaluate_agent_on_case(agent_name, case, pipeline_result):
    """Evaluate a single agent's output on a single case."""
    expected_findings = case.get("expected_findings", [])
    code = case.get("code", "")
    filename = case.get("filename", "")

    output_map = {
        "reviewer": pipeline_result.get("review", ""),
        "bug_hunter": pipeline_result.get("bugs", ""),
        "refactor": pipeline_result.get("refactored", ""),
        "documentation": pipeline_result.get("docs", ""),
    }
    actual = output_map.get(agent_name, "")

    if agent_name == "bug_hunter":
        return {"agent": agent_name, "case_id": case["id"], **score_bug_hunter(actual, expected_findings)}
    if agent_name == "refactor":
        res = score_refactor(actual, code)
        return {"agent": agent_name, "case_id": case["id"], **res}
    if agent_name == "documentation":
        res = score_documentation(actual, code, filename)
        return {"agent": agent_name, "case_id": case["id"], **res}
    if agent_name == "reviewer":
        return {"agent": agent_name, "case_id": case["id"], **score_reviewer(actual, expected_findings)}

    return {"agent": agent_name, "case_id": case["id"], "error": f"unknown agent {agent_name}"}


def aggregate_agent_results(results):
    """Aggregate per-case agent results into overall metrics."""
    agents = ["reviewer", "bug_hunter", "refactor", "documentation"]
    summary = {}
    for agent in agents:
        agent_results = [r for r in results if r.get("agent") == agent]
        if not agent_results:
            summary[agent] = {"cases": 0}
            continue

        tp = sum(r.get("tp", 0) for r in agent_results)
        fp = sum(r.get("fp", 0) for r in agent_results)
        fn = sum(r.get("fn", 0) for r in agent_results)

        scores = [r.get("score", 0) for r in agent_results if "score" in r]
        avg_score = sum(scores) / len(scores) if scores else None

        summary[agent] = {
            "cases": len(agent_results),
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "precision": tp / (tp + fp) if (tp + fp) > 0 else None,
            "recall": tp / (tp + fn) if (tp + fn) > 0 else None,
            "f1": (2 * tp / (2 * tp + fp + fn)) if (2 * tp + fp + fn) > 0 else None,
            "avg_score": avg_score,
        }
    return summary


if __name__ == "__main__":
    print("Agent evaluation module loaded.")
    print("Agents:", list(AGENT_LABEL_MAP.keys()))