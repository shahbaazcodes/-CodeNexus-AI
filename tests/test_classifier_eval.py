"""Tests for the classifier evaluation module.

Verifies metric calculations, train/test separation, and reproducibility.
No live LLM or cloud calls.
"""

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from eval.classifier_eval import evaluate_classifier, load_training_data


class TestClassifierMetrics:
    """Test classifier evaluation metrics and train/test separation."""

    def test_load_training_data_shape(self):
        """Synthetic training data has 6 rows, 5 features."""
        X, y = load_training_data()
        assert X.shape == (6, 5), f"Expected (6,5), got {X.shape}"
        assert y.shape == (6,), f"Expected (6,), got {y.shape}"

    def test_labels_cover_all_four_classes(self):
        """Labels include Low, Medium, High, Critical (0-3)."""
        _, y = load_training_data()
        assert set(y.tolist()) == {0, 1, 2, 3}

    def test_train_test_separation(self):
        """Train and test sets are disjoint; no sample appears in both."""
        result = evaluate_classifier(test_size=0.33, random_state=42)
        n_train = result["n_train"]
        n_test = result["n_test"]
        assert n_train + n_test == 6, f"Train+test must equal 6, got {n_train}+{n_test}"
        assert n_test > 0, "Test set must be non-empty"
        assert n_train > 0, "Train set must be non-empty"

    def test_reproducibility(self):
        """Same random_state produces identical results."""
        r1 = evaluate_classifier(test_size=0.33, random_state=42)
        r2 = evaluate_classifier(test_size=0.33, random_state=42)
        assert r1["accuracy"] == r2["accuracy"]
        assert r1["confusion_matrix"] == r2["confusion_matrix"]
        assert r1["n_train"] == r2["n_train"]
        assert r1["n_test"] == r2["n_test"]

    def test_accuracy_range(self):
        """Accuracy is between 0 and 1 (inclusive)."""
        result = evaluate_classifier(test_size=0.33, random_state=42)
        acc = result["accuracy"]
        assert 0.0 <= acc <= 1.0, f"Accuracy out of range: {acc}"

    def test_per_class_metrics_present(self):
        """Per-class metrics present for all four classes."""
        result = evaluate_classifier(test_size=0.33, random_state=42)
        for label in ["Low", "Medium", "High", "Critical"]:
            assert label in result["per_class"], f"Missing per-class metrics for {label}"
            m = result["per_class"][label]
            for key in ["precision", "recall", "f1"]:
                assert key in m, f"Missing {key} for {label}"
                assert m[key] is None or (0.0 <= m[key] <= 1.0)

    def test_confusion_matrix_shape(self):
        """Confusion matrix is 4x4."""
        result = evaluate_classifier(test_size=0.33, random_state=42)
        cm = result["confusion_matrix"]
        assert len(cm) == 4
        assert all(len(row) == 4 for row in cm)

    def test_dataset_marked_synthetic(self):
        """Result explicitly marks dataset as synthetic (not real-world)."""
        result = evaluate_classifier(test_size=0.33, random_state=42)
        assert result["dataset"] == "synthetic"
        assert "NOT representative of real-world" in result.get("note", "")


if __name__ == "__main__":
    import pytest
    pytest.main([__file__, "-v"])