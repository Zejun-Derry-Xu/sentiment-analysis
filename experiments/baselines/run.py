"""Compare the deployed classifiers with simple baselines on the same test sets.

Baselines (trained only on each dataset's official train split, no test tuning):
  * majority: always predict the most frequent train label(s)
  * tfidf-lr: TF-IDF word 1-2 grams + logistic regression

The deployed models are scored from their saved full-test predictions
(docs/results/*/predictions.jsonl), so they are not re-run here.

    python run.py DATA_DIR            # DATA_DIR holds ge-{train,test}.parquet, te-{train,test}.parquet
Writes docs/results/baselines/metrics.json. No raw text is written.
"""

import hashlib
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score, recall_score
from sklearn.multiclass import OneVsRestClassifier

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "docs/results"
EMOTIONS = json.loads((RESULTS / "dataset-manifest.json").read_text())["labels"]
SENTIMENTS = ["negative", "neutral", "positive"]


def tfidf():
    return TfidfVectorizer(ngram_range=(1, 2), min_df=2, sublinear_tf=True, max_features=200_000)


def emotion_scores(y_true, y_pred):
    return {
        "micro_f1": f1_score(y_true, y_pred, average="micro", zero_division=0),
        "macro_f1": f1_score(y_true, y_pred, average="macro", zero_division=0),
        "exact_match": float((y_true == y_pred).all(axis=1).mean()),
    }


def sentiment_scores(y_true, y_pred):
    return {
        "accuracy": accuracy_score(y_true, y_pred),
        "macro_f1": f1_score(y_true, y_pred, average="macro", labels=SENTIMENTS, zero_division=0),
        "macro_recall": recall_score(y_true, y_pred, average="macro", labels=SENTIMENTS, zero_division=0),
    }


def multi_hot(rows):
    out = np.zeros((len(rows), len(EMOTIONS)), dtype=int)
    for i, ids in enumerate(rows):
        out[i, list(ids)] = 1
    return out


def emotion(data):
    train, test = (pd.read_parquet(data / f"ge-{s}.parquet") for s in ("train", "test"))
    saved = [json.loads(l) for l in (RESULTS / "local-evaluation/predictions.jsonl").open()]
    assert [r["id"] for r in saved] == list(test["id"]), "saved predictions must follow test order"
    y_train, y_test = multi_hot(train["labels"]), multi_hot(test["labels"])

    deployed = multi_hot([[EMOTIONS.index(l) for l in r["labels"]] for r in saved])
    majority = np.zeros_like(y_test)
    majority[:, y_train.sum(axis=0).argmax()] = 1  # "neutral"
    vec = tfidf()
    clf = OneVsRestClassifier(LogisticRegression(max_iter=2000, C=4.0), n_jobs=-1)
    clf.fit(vec.fit_transform(train["text"]), y_train)
    lr = (clf.predict_proba(vec.transform(test["text"])) > 0.5).astype(int)  # same rule as deployed
    return {
        "dataset": "GoEmotions simplified test (5,427 posts, 28 labels)",
        "train_rows": len(train),
        "majority_label": EMOTIONS[int(y_train.sum(axis=0).argmax())],
        "models": {
            "majority": emotion_scores(y_test, majority),
            "tfidf-lr": emotion_scores(y_test, lr),
            "deployed: RoBERTa GoEmotions (ONNX)": emotion_scores(y_test, deployed),
        },
    }


def sentiment(data):
    train, test = (pd.read_parquet(data / f"te-{s}.parquet") for s in ("train", "test"))
    saved = [json.loads(l) for l in (RESULTS / "cardiff-cpu-local/predictions.jsonl").open()]
    hashes = [hashlib.sha256(t.encode()).hexdigest() for t in test["text"]]
    assert [r["text_sha256"] for r in saved] == hashes, "saved predictions must match the test texts"
    y_train = [SENTIMENTS[i] for i in train["label"]]
    y_test = [SENTIMENTS[i] for i in test["label"]]
    assert y_test == [r["true_label"] for r in saved]

    top = max(SENTIMENTS, key=y_train.count)
    vec = tfidf()
    clf = LogisticRegression(max_iter=2000, C=4.0)
    clf.fit(vec.fit_transform(train["text"]), y_train)
    lr = clf.predict(vec.transform(test["text"]))
    return {
        "dataset": "TweetEval sentiment test (12,284 tweets, 3 classes)",
        "train_rows": len(train),
        "majority_label": top,
        "models": {
            "majority": sentiment_scores(y_test, [top] * len(y_test)),
            "tfidf-lr": sentiment_scores(y_test, lr),
            "deployed: Cardiff Twitter RoBERTa": sentiment_scores(y_test, [r["label"] for r in saved]),
        },
    }


if __name__ == "__main__":
    data = Path(sys.argv[1])
    report = {"emotion": emotion(data), "sentiment": sentiment(data)}
    out = RESULTS / "baselines/metrics.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    for task, r in report.items():
        print(f"\n{task}: {r['dataset']}")
        for name, scores in r["models"].items():
            print(f"  {name:40s} " + "  ".join(f"{k} {v:.1%}" for k, v in scores.items()))
