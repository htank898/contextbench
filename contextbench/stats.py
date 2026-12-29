"""Turn run records into the comparison. Everything is paired: same prompt, both libraries."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from statistics import mean

QUALITY = ("correctness", "completeness", "clarity")
MIN_CASES = 5


def paired_interval(by_case: dict[str, list[float]], draws: int = 5000) -> tuple[float, float] | None:
    """95% bootstrap interval for the mean difference, resampling whole cases.

    Repeats of one case are not independent, so they are averaged first."""
    values = [mean(v) for v in by_case.values()]
    if len(values) < MIN_CASES:
        return None
    rng = random.Random(0)
    means = sorted(mean(rng.choices(values, k=len(values))) for _ in range(draws))
    return means[int(draws * 0.025)], means[int(draws * 0.975) - 1]


def compare(pairs: list[tuple[str, float, float]]) -> dict | None:
    """pairs is (case id, value for A, value for B). The difference is B minus A."""
    if not pairs:
        return None
    sides: dict[str, tuple[list, list]] = defaultdict(lambda: ([], []))
    for case, a, b in pairs:
        sides[case][0].append(a)
        sides[case][1].append(b)
    diffs = {case: [y - x for x, y in zip(*ab)] for case, ab in sides.items()}
    interval = paired_interval(diffs)
    if interval is None:
        call = "too few cases"
    elif interval[0] > 0:
        call = "b higher"
    elif interval[1] < 0:
        call = "a higher"
    else:
        call = "no clear difference"
    return {
        "a": mean(mean(ab[0]) for ab in sides.values()),
        "b": mean(mean(ab[1]) for ab in sides.values()),
        "diff": mean(mean(v) for v in diffs.values()),
        "interval": interval, "call": call, "cases": len(sides),
    }


def cost(record: dict, price: dict | None) -> float | None:
    if "cost_usd" in record:  # Claude Code adds up its own, over every model it used
        return record["cost_usd"]
    if not price or record.get("input_tokens") is None:
        return None
    write, read = record["cache_write_tokens"], record["cache_read_tokens"]
    fresh = record["input_tokens"] - write - read
    return (
        fresh * price["input"]
        + write * price.get("cache_write", price["input"])
        + read * price.get("cache_read", price["input"])
        + record["output_tokens"] * price["output"]
    ) / 1e6


def break_even(setup: dict[str, float], metric: dict | None) -> dict | None:
    """How many questions until the library with more setup has paid it back.

    setup and metric must share a unit. None when neither library has extra setup."""
    if setup["a"] == setup["b"] or not metric:
        return None
    side = "a" if setup["a"] > setup["b"] else "b"
    extra = abs(setup["a"] - setup["b"])
    other = "b" if side == "a" else "a"
    if metric["call"] != f"{other} higher":
        return {"side": side, "extra": extra, "questions": None, "call": metric["call"]}
    ends = sorted(abs(v) for v in metric["interval"])
    return {"side": side, "extra": extra, "questions": math.ceil(extra / abs(metric["diff"])),
            "range": [math.ceil(extra / ends[1]), math.ceil(extra / ends[0])], "call": metric["call"]}


def quality(scores: dict) -> float:
    return mean(scores[key] for key in QUALITY)


def summarize(meta: dict, records: list[dict]) -> dict:
    price = meta["prices"].get(meta["model"])
    judge_price = meta["prices"].get(meta["judge_model"])
    both = [r for r in records if r["a"]["status"] == r["b"]["status"] == "ok"]
    judged = [r for r in both if r["judge"] and r["judge"]["status"] == "ok"]

    def answers(value) -> dict | None:
        return compare([(r["case"], value(r["a"]), value(r["b"])) for r in both])

    metrics = {
        "input_tokens": answers(lambda x: x["input_tokens"]),
        "output_tokens": answers(lambda x: x["output_tokens"]),
        "seconds": answers(lambda x: x["seconds"]),
        "tool_calls": answers(lambda x: x["tool_calls"]),
        "cost": answers(lambda x: cost(x, price)) if both and cost(both[0]["a"], price) is not None else None,
        "refused_calls": answers(lambda x: x.get("refused_calls", 0)),
        "checks": compare([(r["case"], *(float(r[s]["check"]["passed"]) for s in "ab")) for r in both if r["a"].get("check")]),
        "quality": compare([(r["case"], quality(r["judge"]["a"]), quality(r["judge"]["b"])) for r in judged]),
    }
    for key in QUALITY:
        metrics[key] = compare([(r["case"], r["judge"]["a"][key], r["judge"]["b"][key]) for r in judged])

    winners = [r["judge"]["winner"] for r in judged]
    answer_costs = [cost(r[s], price) for r in records for s in "ab"]
    judge_costs = [cost(c, judge_price) for r in records if r["judge"] for c in r["judge"]["calls"]]
    known = [c for c in answer_costs + judge_costs if c is not None]
    priced = price or any("cost_usd" in r[s] for r in records for s in "ab")
    return {
        "metrics": metrics,
        "break_even": {
            "time": break_even({s: meta["setup"][s]["minutes"] * 60 for s in "ab"}, metrics["seconds"]),
            "cost": break_even({s: meta["setup"][s]["cost"] for s in "ab"}, metrics["cost"]),
        },
        "wins": {k: winners.count(k) for k in ("a", "tie", "b")},
        "order_flips": sum(r["judge"]["order_flipped"] for r in judged),
        "runs": len(records), "compared": len(both), "judged": len(judged),
        "failures": {
            s: {k: n for k in ("error", "truncated", "refusal") if (n := sum(r[s]["status"] == k for r in records))}
            for s in "ab"
        },
        "judge_failures": sum(bool(r["criteria"]) for r in both) - len(judged),
        "total_cost": sum(known) if known and priced and (judge_price or not judge_costs) else None,
    }
