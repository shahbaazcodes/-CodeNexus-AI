"""Classifier evaluation for CodeNexus AI Random Forest risk classifier.

Provides train/test split, accuracy, precision, recall, F1-score,
confusion matrix, and per-class metrics for the 4 risk labels:
Low, Medium, High, Critical.

All evaluation data is SYNTHETIC. Results MUST NOT be represented
as real-world accuracy.
"""

import json
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.metrics import (
    accuracy_score,
    precision_score,
    recall_score,
    f1_score,
    confusion_matrix,
)
from sklearn.ensemble import RandomForestClassifier
from mcp_server import RISK_MAP

CASES_PATH = os.path.join(os.path.dirname(__file__), "cases.json")

LABELS = [0, 1, 2, 3]  # Low, Medium, High, Critical
LABEL_NAMES = ["Low", "Medium", "High", "Critical"]


def load_training_data():
    """Load the synthetic training rows used by mcp_server.train_ml_risk_classifier.

    Returns (X, y) as numpy arrays. Same 6-row synthetic dataset.
    """
    X = np.array([
        [1, 10, 0, 0, 1],   # Low
        [2, 25, 0, 1, 2],   # Low
        [5, 50, 1, 0, 3],   # Medium
        [8, 80, 2, 2, 4],   # Medium
        [14, 150, 3, 4, 6], # High
        [22, 300, 5, 8, 8], # Critical
    ])
    y = np.array([0, 0, 1, 1, 2, 3])
    return X, y


def evaluate_classifier(test_size=0.33, random_state=42):
    """Train/test split the synthetic data and compute metrics.

    Because the dataset has only 6 rows, the test set will have 2 samples.
    Results are indicative only and MUST NOT be claimed as real-world accuracy.
    """
    X, y = load_training_data()

    # Train/test split with stratification if possible; with 6 rows and
    # 4 classes, stratification may not be possible. Fall back to non-stratified.
    try:
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state, stratify=y
        )
    except ValueError:
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=test_size, random_state=random_state
        )

    # Train model on training split only (no leakage from test)
    model = RandomForestClassifier(n_estimators=10, random_state=random_state)
    model.fit(X_train, y_train)

    y_pred = model.predict(X_test)

    accuracy = accuracy_score(y_test, y_pred)
    precision = precision_score(y_test, y_pred, labels=LABELS, average=None, zero_division=0)
    recall = recall_score(y_test, y_pred, labels=LABELS, average=None, zero_division=0)
    f1 = f1_score(y_test, y_pred, labels=LABELS, average=None, zero_division=0)
    cm = confusion_matrix(y_test, y_pred, labels=LABELS)

    per_class = {}
    for i, name in enumerate(LABEL_NAMES):
        per_class[name] = {
            "precision": float(precision[i]),
            "recall": float(recall[i]),
            "f1": float(f1[i]),
        }

    result = {
        "dataset": "synthetic",
        "n_train": int(len(X_train)),
        "n_test": int(len(X_test)),
        "random_state": int(random_state),
        "accuracy": float(accuracy),
        "precision_macro": float(np.mean(precision)),
        "recall_macro": float(np.mean(recall)),
        "f1_macro": float(np.mean(f1)),
        "confusion_matrix": cm.tolist(),
        "per_class": per_class,
        "labels": LABEL_NAMES,
        "note": "Evaluated on 6-row synthetic dataset; NOT representative of real-world performance.",
    }
    return result


def save_report(result, path=None):
    if path is None:
        path = os.path.join(os.path.dirname(__file__), "results", "classifier_eval.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(result, f, indent=2)
    return path


if __name__ == "__main__":
    result = evaluate_classifier()
    print(json.dumps(result, indent=2))
    p = save_report(result)
    print(f"\nReport saved to {p}")