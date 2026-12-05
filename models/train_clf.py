"""Обучение C1: python models/train_clf.py [--e5]. Печатает 5-fold CV macro-F1 (16 классов)."""
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import joblib
import numpy as np
from sklearn.metrics import f1_score
from sklearn.model_selection import StratifiedKFold

from app.pipeline import classify
from app.pipeline.normalize import normalize


def load():
    X, y, grp = [], [], []
    for r in csv.DictReader(open(ROOT / "data/labeled.csv", encoding="utf-8")):
        X.append(normalize(r["text"]).text); y.append(int(r["intent_id"])); grp.append(1)
    n_real = len(X)
    for r in csv.DictReader(open(ROOT / "data/aug.csv", encoding="utf-8")):
        X.append(normalize(r["text"]).text); y.append(int(r["intent_id"]))
    return X, np.array(y), n_real


def main():
    e5 = "--e5" in sys.argv
    X, y, n_real = load()
    feats = classify.embed(X) if e5 else np.array(X, dtype=object)
    Xr, yr = feats[:n_real], y[:n_real]
    Xa, ya = feats[n_real:], y[n_real:]
    # CV: тест — только реальные размеченные; aug всегда в обучении.
    skf = StratifiedKFold(5, shuffle=True, random_state=0)
    oof = np.zeros((n_real, 16))
    pred = np.zeros(n_real, dtype=int)
    for tr, te in skf.split(Xr, yr):
        m = classify.build_pipeline() if not e5 else _lr()
        xtr = np.concatenate([Xr[tr], Xa]); ytr = np.concatenate([yr[tr], ya])
        m.fit(xtr if e5 else list(xtr), ytr)
        pr = m.predict_proba(Xr[te] if e5 else list(Xr[te]))
        for k, c in enumerate(m.classes_):
            oof[te, c] = pr[:, k]
        pred[te] = m.classes_[pr.argmax(1)]
    f1 = f1_score(yr, pred, average="macro", labels=list(range(16)))
    acc = (pred == yr).mean()
    print(f"5-fold CV (только реальные 150, aug в обучении): macro-F1={f1:.3f} acc={acc:.3f}")
    # порог: максимизируем точность на уверенных при доле уверенных >= 70%
    pm = oof.max(1)
    best = (0.35, 0)
    for th in np.arange(0.15, 0.8, 0.05):
        sure = pm >= th
        if sure.mean() < 0.7:
            continue
        a = (pred[sure] == yr[sure]).mean()
        print(f"  th={th:.2f} уверены {sure.mean():.0%} acc_среди_уверенных={a:.3f}")
        best = (th, a) if a >= best[1] else best
    th = float(best[0])
    print(f"порог CLF_THRESHOLD={th:.2f}")
    m = classify.build_pipeline() if not e5 else _lr()
    m.fit(np.concatenate([Xr, Xa]) if e5 else list(np.concatenate([Xr, Xa])), np.concatenate([yr, ya]))
    out = ROOT / "models" / ("clf_e5.joblib" if e5 else "clf.joblib")
    joblib.dump(m, out, compress=3)
    (ROOT / "models" / "threshold.txt").write_text(f"{th:.2f}\n")
    print("сохранено", out, out.stat().st_size // 1024, "КБ")


def _lr():
    from sklearn.linear_model import LogisticRegression
    return LogisticRegression(C=10, max_iter=3000, class_weight="balanced")


if __name__ == "__main__":
    main()
