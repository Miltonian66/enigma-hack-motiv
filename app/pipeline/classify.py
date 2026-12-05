"""C1. Классификатор намерений: TF-IDF (char+word) + LogisticRegression.

CLF=tfidf (по умолчанию) | e5 (нужен sentence-transformers и models/clf_e5.joblib).
CLF_THRESHOLD — порог p_max, ниже которого uncertain=True.
"""
import os
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_THRESHOLD = 0.35  # подобран по CV (см. models/train_clf.py)
_model = None
_embedder = None


def threshold() -> float:
    try:
        return float(os.environ["CLF_THRESHOLD"])
    except (KeyError, ValueError):
        pth = ROOT / "models" / "threshold.txt"
        if pth.exists():
            return float(pth.read_text().strip())
        return DEFAULT_THRESHOLD


def build_pipeline():
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import FeatureUnion, Pipeline
    feats = FeatureUnion([
        ("char", TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 5), sublinear_tf=True, min_df=1)),
        ("word", TfidfVectorizer(analyzer="word", ngram_range=(1, 2), sublinear_tf=True, token_pattern=r"(?u)\b\w+\b")),
    ])
    return Pipeline([("f", feats), ("lr", LogisticRegression(C=20, max_iter=3000, class_weight="balanced"))])


def _path():
    return ROOT / "models" / ("clf_e5.joblib" if os.environ.get("CLF") == "e5" else "clf.joblib")


def embed(texts):
    global _embedder
    if _embedder is None:
        from sentence_transformers import SentenceTransformer
        _embedder = SentenceTransformer(os.environ.get("E5_MODEL", "intfloat/multilingual-e5-small"))
    return _embedder.encode(["query: " + t for t in texts], normalize_embeddings=True)


def load():
    global _model
    if _model is None:
        import joblib
        _model = joblib.load(_path())
    return _model


def predict(text: str) -> dict:
    """text — уже нормализованный. -> {top3:[(intent,p)], intent, p_max, margin, uncertain}"""
    m = load()
    x = embed([text]) if os.environ.get("CLF") == "e5" else [text]
    proba = m.predict_proba(x)[0]
    classes = m.classes_
    idx = np.argsort(-proba)[:3]
    top3 = [(int(classes[i]), float(proba[i])) for i in idx]
    p_max = top3[0][1]
    margin = p_max - (top3[1][1] if len(top3) > 1 else 0.0)
    return {
        "top3": top3, "intent": top3[0][0], "p_max": p_max, "margin": margin,
        "uncertain": p_max < threshold(),
    }
