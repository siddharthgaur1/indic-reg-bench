"""
Score saved predictions against labels, with intervals.

`run_baseline.py` writes predictions keyed by order id so that scoring is a join
rather than a re-run. This is that join. It needs no order text, so anyone can
recompute the leaderboard from the committed label and prediction files.

The gold set is small, so every score carries a 95% bootstrap interval, and two
systems are compared by the interval of their *paired* difference. Orders are
the resampling unit: the rows inside one order are not independent.
"""

from __future__ import annotations

import json
import random
import re
import statistics
from collections.abc import Callable
from pathlib import Path

from .scoring import score_extraction

SEED = 42
RESAMPLES = 10_000

# Same pattern as scripts/build_test_queue.py, which caps this family in the
# labelling queue. tests/test_compare.py checks the two agree on every order.
_ILLIQUID = re.compile(r"il(?:l[\s-]+)?liquid", re.I)

# Reported by default; `--all-metrics` prints the rest.
HEADLINE = ["noticee_name_f1", "penalty_attribution_f1", "full_triple_f1",
            "provisions_f1", "penalty_type_exact", "total_penalty_exact"]


def is_illiquid_options(order_id: str) -> bool:
    """Whether an order belongs to the illiquid stock options family."""
    return bool(_ILLIQUID.search(order_id.rsplit("/", 1)[-1]))


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_gold(path: Path) -> dict[str, dict]:
    """Human labels only. Model output and assisted labels are refused."""
    gold = {}
    for r in read_jsonl(path):
        if "gold" not in r:
            raise ValueError(f"{path}: not a label file (no 'gold' field)")
        if r.get("label_source", "human") != "human" or r.get("provenance", "scratch") != "scratch":
            raise ValueError(f"{r['id']}: not a from-scratch human label, so it cannot be scored against")
        if r["id"] in gold:
            raise ValueError(f"{r['id']}: labelled twice in {path}")
        gold[r["id"]] = r["gold"]
    return gold


def per_order_scores(gold: dict[str, dict], predictions: list[dict]) -> dict[str, dict[str, float]]:
    """{order id: metrics} for labelled orders the system was run on.

    A prediction that errored scores as a miss. An order the system was never
    run on is absent, not zero; callers compare systems on shared orders.
    """
    out = {}
    for r in predictions:
        if r["id"] in gold:
            out[r["id"]] = score_extraction(r.get("prediction") or {}, gold[r["id"]])
    return out


def bootstrap(values: list[float], seed: int = SEED, resamples: int = RESAMPLES) -> tuple[float, float, float]:
    """(mean, low, high): percentile 95% interval over resampled orders."""
    if not values:
        raise ValueError("nothing to score")
    n, rng = len(values), random.Random(seed)
    means = sorted(statistics.fmean(rng.choices(values, k=n)) for _ in range(resamples))
    return statistics.fmean(values), means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1]


def _table(names: list[str], scores: dict[str, dict], ids: list[str], metrics: list[str],
           resamples: int) -> list[str]:
    lines = ["| Metric | " + " | ".join(names) + " |", "|---|" + "---|" * len(names)]
    for m in metrics:
        cells = []
        for name in names:
            mean, lo, hi = bootstrap([scores[name][i][m] for i in ids], resamples=resamples)
            cells.append(f"{mean:.2f} ({lo:.2f}–{hi:.2f})")
        lines.append(f"| {m} | " + " | ".join(cells) + " |")
    return lines


def _differences(names: list[str], scores: dict[str, dict], ids: list[str], metrics: list[str],
                 resamples: int) -> list[str]:
    base = names[0]
    lines = [f"| Metric | " + " | ".join(f"{n} − {base}" for n in names[1:]) + " |",
             "|---|" + "---|" * (len(names) - 1)]
    for m in metrics:
        cells = []
        for name in names[1:]:
            mean, lo, hi = bootstrap([scores[name][i][m] - scores[base][i][m] for i in ids],
                                     resamples=resamples)
            clear = "" if lo <= 0 <= hi else " *"
            cells.append(f"{mean:+.2f} ({lo:+.2f} to {hi:+.2f}){clear}")
        lines.append(f"| {m} | " + " | ".join(cells) + " |")
    return lines


def report(labels: Path, prediction_files: list[Path], metrics: list[str] | None = None,
           resamples: int = RESAMPLES) -> str:
    """Markdown: every system on the same orders, with and without the capped family."""
    gold = load_gold(labels)
    scores: dict[str, dict[str, dict[str, float]]] = {}
    errors: dict[str, int] = {}
    for path in prediction_files:
        rows = read_jsonl(path)
        if not rows or "prediction" not in rows[0]:
            raise ValueError(f"{path}: not a predictions file")
        name = rows[0].get("system", path.stem)
        if name in scores:
            raise ValueError(f"two prediction files for system {name!r}")
        scores[name] = per_order_scores(gold, rows)
        errors[name] = sum(1 for r in rows if r["id"] in gold and r.get("error"))
    names = list(scores)
    shared = sorted(set.intersection(*(set(s) for s in scores.values())))
    if not shared:
        raise ValueError(f"no labelled order has a prediction from every system ({len(gold)} labelled)")
    metrics = metrics or HEADLINE

    lines = [f"{len(gold)} labelled orders, {len(shared)} scored by every system. "
             "Mean over orders, 95% bootstrap interval in brackets."]
    for name in names:
        missing = len(gold) - len(scores[name])
        if missing or errors[name]:
            lines.append(f"- {name}: {missing} labelled orders not run, {errors[name]} errors scored as misses")

    subsets: list[tuple[str, Callable[[str], bool]]] = [
        ("All orders", lambda _: True),
        ("Without illiquid stock options", lambda i: not is_illiquid_options(i)),
    ]
    for title, keep in subsets:
        ids = [i for i in shared if keep(i)]
        lines += ["", f"### {title} (n={len(ids)})", ""]
        if len(ids) < 2:
            lines.append("Too few orders to score.")
            continue
        lines += _table(names, scores, ids, metrics, resamples)
        if len(names) > 1:
            lines += ["", "Paired difference on the same orders; `*` marks an interval that excludes zero.", ""]
            lines += _differences(names, scores, ids, metrics, resamples)
    return "\n".join(lines) + "\n"
