"""Scoring saved predictions against labels.  python -m pytest tests/ -q"""

import json
import sys
from pathlib import Path

import pytest

from indic_reg_bench.cli import main
from indic_reg_bench.compare import bootstrap, is_illiquid_options, load_gold, report
from indic_reg_bench.scoring import score_extraction

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
from build_test_queue import ILLIQUID, load_titles, order_matter  # noqa: E402


def t1(amount, name="Asha Rao"):
    return {"noticees": [{"name": name, "penalty_inr": amount, "charging_section": "15HA"}],
            "violated_provisions": ["PFUTP"], "penalty_type": "monetary", "total_penalty_inr": amount}


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def urls(n, matter="abc-ltd"):
    return [f"https://x/orders/mar-2025/order-in-the-matter-of-{matter}_{i}.html" for i in range(n)]


def preds(ids, amount, system):
    return [{"id": i, "system": system, "prediction": t1(amount), "error": None} for i in ids]


def test_nothing_to_find_and_nothing_claimed_is_correct():
    gold = {**t1(None), "violated_provisions": []}
    assert score_extraction(gold, gold)["provisions_f1"] == 1.0
    assert score_extraction({**gold, "violated_provisions": ["PIT"]}, gold)["provisions_f1"] == 0.0


def test_missing_answer_still_scores_zero():
    assert score_extraction({}, t1(500_000))["full_triple_f1"] == 0.0


def test_family_matches_the_queue_builder():
    titles = load_titles()
    ids = json.loads((REPO / "data/splits/test_ids.json").read_text(encoding="utf-8"))
    assert [i for i in ids if is_illiquid_options(i) != (order_matter(i, titles) == ILLIQUID)] == []


def test_bootstrap_brackets_the_mean_and_is_repeatable():
    values = [1.0] * 30 + [0.0] * 20
    mean, lo, hi = bootstrap(values, resamples=2000)
    assert mean == 0.6 and 0.4 < lo < 0.6 < hi < 0.8
    assert bootstrap(values, resamples=2000) == (mean, lo, hi)
    assert bootstrap([1.0] * 5, resamples=100) == (1.0, 1.0, 1.0)


def test_report_splits_the_family_and_marks_clear_differences(tmp_path):
    ids = urls(6) + urls(4, "illiquid-stock-options-on-bse")
    labels = write(tmp_path / "t1.jsonl", [{"id": i, "gold": t1(500_000), "provenance": "scratch"} for i in ids])
    good = write(tmp_path / "good.jsonl", preds(ids, 500_000, "good"))
    bad = write(tmp_path / "bad.jsonl", preds(ids, 100, "bad"))
    out = report(labels, [bad, good], resamples=200)
    assert "All orders (n=10)" in out and "Without illiquid stock options (n=6)" in out
    assert "| total_penalty_exact | 0.00 (0.00–0.00) | 1.00 (1.00–1.00) |" in out
    assert "| total_penalty_exact | +1.00 (+1.00 to +1.00) * |" in out
    assert "| noticee_name_f1 | +0.00 (+0.00 to +0.00) |" in out


def test_systems_are_compared_on_shared_orders_and_errors_are_misses(tmp_path):
    ids = urls(5)
    labels = write(tmp_path / "t1.jsonl", [{"id": i, "gold": t1(1)} for i in ids])
    a = preds(ids, 1, "a")
    a[0] = {**a[0], "prediction": None, "error": "boom"}
    out = report(labels, [write(tmp_path / "a", a), write(tmp_path / "b", preds(ids[:4], 1, "b"))], resamples=100)
    assert "4 scored by every system" in out
    assert "a: 0 labelled orders not run, 1 errors" in out and "b: 1 labelled orders not run" in out
    assert "| total_penalty_exact | 0.75" in out


@pytest.mark.parametrize("extra", [{"label_source": "model:x"}, {"provenance": "assisted_verified"}])
def test_model_labels_are_refused(tmp_path, extra):
    with pytest.raises(ValueError, match="not a from-scratch human label"):
        load_gold(write(tmp_path / "l", [{"id": "u", "gold": t1(1), **extra}]))


def test_duplicate_labels_are_refused(tmp_path):
    with pytest.raises(ValueError, match="labelled twice"):
        load_gold(write(tmp_path / "l", [{"id": "u", "gold": t1(1)}] * 2))


def test_cli_without_labels_says_what_to_do(tmp_path, capsys):
    assert main(["score", "--labels", str(tmp_path / "none"), "--predictions", "x"]) == 1
    assert "label.py" in capsys.readouterr().err


def test_queue_rows_follow_the_committed_queue():
    pytest.importorskip("pdfplumber")
    from fetch_orders import queue_rows

    rows = queue_rows()
    assert [r[0] for r in rows] == json.loads(
        (REPO / "data/splits/test_queue_ids.json").read_text(encoding="utf-8"))
    assert all(r[1] >= "2023" and r[2] for r in rows)
