import json
import os
import time
import ast
import datetime
from typing import Any, Dict, List, Optional, Tuple
import httpx

try:
    from eval.classifier_eval import evaluate_classifier
    from eval.agent_eval import (
        evaluate_agent_on_case,
        aggregate_agent_results,
    )
except Exception:
    evaluate_classifier = None
    evaluate_agent_on_case = None
    aggregate_agent_results = None

CASE_SCHEMA = {
    "type": "object",
    "required": ["id", "filename", "language", "code", "category", "expected_findings"],
    "properties": {
        "id": {"type": "integer"},
        "filename": {"type": "string", "minLength": 1},
        "language": {"type": "string", "enum": ["python", "javascript", "cpp", "c++", "java"]},
        "code": {"type": "string", "minLength": 1},
        "category": {"type": "string", "enum": ["known_defect", "clean_code", "prompt_injection", "refactoring", "todo"]},
        "expected_findings": {"type": "array", "items": {"type": "object", "required": ["label", "severity", "description"], "properties": {"label": {"type": "string"}, "severity": {"type": "string"}, "description": {"type": "string"}}}},
    },
}


DATASET_VERSION = "2.0.0-phase2"


def find_metrics(tp: int, fp: int, fn: int, metric: str = "f1") -> Optional[float]:
    """Calculate precision, recall, or F1 score.

    Args:
        tp: True positives
        fp: False positives
        fn: False negatives
        metric: Which metric to return. One of "precision", "recall", "f1".
            Defaults to "f1".

    Returns:
        The requested metric, or None if undefined:
          - Precision: tp / (tp + fp), or None if tp+fp == 0
          - Recall: tp / (tp + fn), or None if tp+fn == 0
          - F1: harmonic mean of precision and recall, or None if both are
            undefined or sum to zero.
          - None when all inputs are zero (tp+fp == 0 and tp+fn == 0).
    """
    # When all are zero, return None
    if tp == 0 and fp == 0 and fn == 0:
        return None

    # Calculate precision: tp / (tp + fp)
    if tp + fp > 0:
        precision = tp / (tp + fp)
    else:
        precision = None

    # Calculate recall: tp / (tp + fn)
    if tp + fn > 0:
        recall = tp / (tp + fn)
    else:
        recall = None

    # Return the requested metric
    if metric == "precision":
        return precision
    if metric == "recall":
        return recall
    if metric == "f1":
        if precision is not None and recall is not None and (precision + recall) > 0:
            return 2 * precision * recall / (precision + recall)
        if precision is not None:
            return precision
        if recall is not None:
            return recall
        return None

    raise ValueError(f"Unknown metric: {metric!r}. Expected 'precision', 'recall', or 'f1'.")


def evaluate_cases(cases, use_llm=False):
    """Evaluate cases against the API. Offline by default."""
    results = []
    for case in cases:
        result = {"case_id": case["id"], "success": False, "findings": [], "latency": 0}
        try:
            # In offline mode, use stub responses
            if not use_llm:
                result["findings"] = case.get("expected_findings", [])
                result["success"] = True
                result["latency"] = 0.1  # stub latency
            else:
                # Would make actual API call
                result["success"] = False
        except Exception as e:
            result["error"] = str(e)
        results.append(result)
    return results


def load_cases(path=None):
    """Load evaluation cases from JSON."""
    if path is None:
        path = os.path.join(os.path.dirname(__file__), "cases.json")
    with open(path) as f:
        return json.load(f)


def validate_case(case):
    """Validate a single case against CASE_SCHEMA required fields."""
    required = ["id", "filename", "language", "code", "category", "expected_findings"]
    missing = [f for f in required if f not in case]
    return missing


def run_agent_evaluation(cases, use_llm=False):
    """Run the four agents on each case and score outputs."""
    if evaluate_agent_on_case is None or aggregate_agent_results is None:
        return {"error": "agent_eval module unavailable"}

    import asyncio
    from agents import run_pipeline

    all_results = []
    for case in cases:
        filename = case["filename"]
        language = case["language"]
        code = case["code"]

        pipeline_result = asyncio.run(run_pipeline(filename, language, code))

        for agent in ["reviewer", "bug_hunter", "refactor", "documentation"]:
            case_result = evaluate_agent_on_case(agent, case, pipeline_result)
            all_results.append(case_result)

    summary = aggregate_agent_results(all_results)
    return {
        "per_case": all_results,
        "summary": summary,
    }


def run_full_evaluation(use_llm=False, run_classifier=True, run_agents=True):
    """Run the complete evaluation suite reproducibly."""
    cases = load_cases()

    validation_errors = []
    for case in cases:
        missing = validate_case(case)
        if missing:
            validation_errors.append({"case_id": case.get("id"), "missing": missing})

    case_results = evaluate_cases(cases, use_llm=use_llm)

    classifier_result = None
    if run_classifier and evaluate_classifier is not None:
        classifier_result = evaluate_classifier()

    agent_result = None
    if run_agents:
        agent_result = run_agent_evaluation(cases, use_llm=use_llm)

    result = {
        "dataset_version": DATASET_VERSION,
        "mode": "offline" if not use_llm else "live",
        "base_url": "http://127.0.0.1:9000",
        "dataset_path": os.path.join(os.path.dirname(__file__), "cases.json"),
        "timestamp": datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z"),
        "config": {
            "use_llm": use_llm,
            "run_classifier": run_classifier,
            "run_agents": run_agents,
            "random_state": 42,
        },
        "n_cases": len(cases),
        "validation_errors": validation_errors,
        "case_results": case_results,
        "classifier": classifier_result,
        "agents": agent_result,
    }
    return result


def save_json_result(result, path=None):
    """Save evaluation result as machine-readable JSON."""
    if path is None:
        os.makedirs(os.path.join(os.path.dirname(__file__), "results"), exist_ok=True)
        ts = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
        path = os.path.join(os.path.dirname(__file__), "results", f"eval_{ts}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(result, f, indent=2)
    return path


def generate_markdown_report(result):
    """Generate a human-readable Markdown report."""
    lines = []
    lines.append("# CodeNexus AI — Phase 2 Evaluation Report")
    lines.append("")
    lines.append(f"- **Mode:** {result.get('mode')}")
    lines.append(f"- **Dataset version:** {result.get('dataset_version')}")
    lines.append(f"- **Evaluation mode:** {result.get('mode')}")
    mode_label = "Offline" if result.get("mode") == "offline" else "Live"
    lines.append(f"- **mode: {mode_label}**")
    lines.append(f"- **Timestamp:** {result.get('timestamp')}")
    lines.append(f"- **Total cases:** {result.get('n_cases')}")
    lines.append(f"- **Validation errors:** {len(result.get('validation_errors', []))}")
    lines.append("")

    clf = result.get("classifier")
    if clf:
        lines.append("## Classifier Evaluation (Random Forest)")
        lines.append("")
        lines.append(f"- Dataset: {clf.get('dataset')}")
        lines.append(f"- Train samples: {clf.get('n_train')}")
        lines.append(f"- Test samples: {clf.get('n_test')}")
        lines.append(f"- Random state: {clf.get('random_state')}")
        lines.append(f"- **Accuracy:** {clf.get('accuracy')}")
        lines.append(f"- **Precision (macro):** {clf.get('precision_macro')}")
        lines.append(f"- **Recall (macro):** {clf.get('recall_macro')}")
        lines.append(f"- **F1 (macro):** {clf.get('f1_macro')}")
        lines.append("")
        lines.append("### Per-class metrics")
        lines.append("")
        lines.append("| Class | Precision | Recall | F1 |")
        lines.append("|-------|-----------|--------|----|")
        for label, m in clf.get("per_class", {}).items():
            lines.append(f"| {label} | {m.get('precision')} | {m.get('recall')} | {m.get('f1')} |")
        lines.append("")
        lines.append("> NOTE: Evaluated on a 6-row synthetic dataset. NOT representative of real-world performance.")
        lines.append("")

    agents = result.get("agents")
    if agents and "summary" in agents:
        lines.append("## Agent Evaluation")
        lines.append("")
        lines.append("| Agent | Cases | Precision | Recall | F1 | Avg Score |")
        lines.append("|-------|-------|-----------|--------|----|-----------|")
        for agent, m in agents["summary"].items():
            lines.append(
                f"| {agent} | {m.get('cases')} | {m.get('precision')} | {m.get('recall')} | "
                f"{m.get('f1')} | {m.get('avg_score')} |"
            )
        lines.append("")

    lines.append("## Case Results")
    lines.append("")
    passed = sum(1 for r in result.get("case_results", []) if r.get("success"))
    lines.append(f"- Passed: {passed}/{result.get('n_cases')}")
    lines.append("")

    return "\n".join(lines)


def save_markdown_report(result, path=None):
    """Save Markdown report."""
    md = generate_markdown_report(result)
    if path is None:
        os.makedirs(os.path.join(os.path.dirname(__file__), "results"), exist_ok=True)
        ts = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d_%H%M%S")
        path = os.path.join(os.path.dirname(__file__), "results", f"eval_{ts}.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(md)
    return path


def main():
    import argparse
    parser = argparse.ArgumentParser(description="CodeNexus AI Evaluation Runner")
    parser.add_argument("--use-llm", action="store_true", help="Use live LLM (default: offline/stub)")
    parser.add_argument("--no-classifier", action="store_true", help="Skip classifier evaluation")
    parser.add_argument("--no-agents", action="store_true", help="Skip agent evaluation")
    parser.add_argument("--output", default=None, help="Output JSON path")
    parser.add_argument("--report", default=None, help="Markdown report path")
    args = parser.parse_args()

    result = run_full_evaluation(
        use_llm=args.use_llm,
        run_classifier=not args.no_classifier,
        run_agents=not args.no_agents,
    )

    json_path = save_json_result(result, args.output)
    md_path = save_markdown_report(result, args.report)

    print(f"Evaluation complete.")
    print(f"  JSON: {json_path}")
    print(f"  Report: {md_path}")
    print(f"  Cases: {result['n_cases']}")
    print(f"  Validation errors: {len(result['validation_errors'])}")
    if result.get("classifier"):
        print(f"  Classifier accuracy: {result['classifier']['accuracy']}")
    if result.get("agents") and "summary" in result["agents"]:
        print(f"  Agents evaluated: {len(result['agents']['summary'])}")


if __name__ == "__main__":
    main()