import json

from harness import metrics


def rep(tmp_path, name, rub, extra=None):
    m = {"cost_rub_per_dialog_mean": {"value": rub, "latency": True}, "total_p50_ms": {"value": 1000, "latency": True}}
    m.update(extra or {})
    p = tmp_path / name
    p.write_text(json.dumps({"metrics": m, "results": []}), encoding="utf-8")
    return p


def test_diff_money_relative_only(tmp_path):
    a = rep(tmp_path, "a.json", 0.00005)
    same, text = _run(a, rep(tmp_path, "b.json", 0.00005 * 1.10))
    assert same and "≈ cost_rub" in text
    same, text = _run(a, rep(tmp_path, "c.json", 0.0139))      # 0,0139 ₽ против 0,00005: раньше проходило как «≈»
    assert not same and "! cost_rub" in text


def test_diff_time_keeps_abs_100ms(tmp_path):
    a = rep(tmp_path, "a.json", 1.0)
    b = tmp_path / "b.json"
    b.write_text(json.dumps({"metrics": {"cost_rub_per_dialog_mean": {"value": 1.0, "latency": True},
                                         "total_p50_ms": {"value": 1090, "latency": True}}, "results": []}), encoding="utf-8")
    assert _run(a, b)[0]


def test_diff_metric_missing_in_one_is_info(tmp_path):
    a = rep(tmp_path, "a.json", 1.0)
    b = rep(tmp_path, "b.json", 1.0, {"llm_failed_calls": {"value": 0}})
    same, text = _run(a, b)
    assert same and "? llm_failed_calls" in text


def _run(a, b):
    return metrics.diff(a, b)
