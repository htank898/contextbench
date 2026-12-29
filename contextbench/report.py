"""Render a run as one self-contained HTML file, plus a short text version for the terminal."""

from __future__ import annotations

from collections import defaultdict
from html import escape

ROWS = [
    ("checks", "Checks passed", "{:.0%}"),
    ("quality", "Quality score (1 to 5)", "{:.2f}"),
    ("correctness", "Correctness", "{:.2f}"),
    ("completeness", "Completeness", "{:.2f}"),
    ("clarity", "Clarity", "{:.2f}"),
    ("input_tokens", "Input tokens per answer", "{:,.0f}"),
    ("output_tokens", "Output tokens per answer", "{:,.0f}"),
    ("cost", "Cost per answer", "${:.4f}"),
    ("seconds", "Seconds per answer", "{:.1f}"),
    ("tool_calls", "Tool steps per answer", "{:.1f}"),
    ("refused_calls", "Tool steps refused", "{:.1f}"),
]
OPTIONAL = {"tool_calls", "refused_calls"}  # left out when neither side has any
SUBROWS = {"correctness", "completeness", "clarity"}

CSS = """
:root{color-scheme:light;--bg:#fff;--ink:#191919;--soft:#666;--line:#e2e2e2;--wash:#f6f6f6;--a:#c0281a;--b:#2a55c4;--tie:#b5b5b5}
@media(prefers-color-scheme:dark){:root{color-scheme:dark;--bg:#191919;--ink:#efefef;--soft:#9c9c9c;--line:#383838;--wash:#232323;--a:#e2604f;--b:#5b86ea;--tie:#6b6b6b}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:960px;margin:0 auto;padding:40px 16px 64px}h1{font-size:28px;line-height:1.25;margin:0 0 4px}
h2{font-size:18px;margin:40px 0 12px}p{margin:0 0 12px;max-width:70ch}.soft{color:var(--soft);font-size:14px}
.note{border:1px solid var(--line);background:var(--wash);padding:10px 14px;margin:0 0 24px;border-radius:6px}
.verdict{font-size:20px;line-height:1.45;margin:24px 0}.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:15px}th,td{text-align:right;padding:8px 10px;border-bottom:1px solid var(--line);white-space:nowrap;font-variant-numeric:tabular-nums}
th{font-weight:600;font-size:14px}th:first-child,td:first-child{text-align:left;padding-left:0}td:last-child,th:last-child{text-align:left}.sub td:first-child{padding-left:18px;color:var(--soft)}
.key{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}.legend{display:flex;flex-wrap:wrap;gap:6px 20px;margin:0 0 10px;font-size:15px}
.bar{display:flex;gap:2px;height:20px}.bar i{border-radius:4px;min-width:4px}
details{border-bottom:1px solid var(--line);padding:10px 0}summary{cursor:pointer}summary b{margin-right:10px}
.pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:20px;margin:12px 0}.pair h3{font-size:15px;margin:0 0 4px}
pre{margin:0 0 12px;font:13px/1.45 ui-monospace,monospace}.text{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--wash);padding:12px;border-radius:6px;font-size:14px}pre.text{font-size:13px}
"""


def _names(meta: dict) -> dict[str, str]:
    return {"a": meta["a"], "b": meta["b"]}


def _call(metric: dict, names: dict[str, str]) -> str:
    return {"a higher": f"{names['a']} higher", "b higher": f"{names['b']} higher"}.get(metric["call"], metric["call"])


def percent(metric: dict) -> str:
    return f"{metric['diff'] / metric['a']:+.0%}" if metric["a"] else "n/a"


def shown(key: str, metric: dict | None) -> bool:
    return bool(metric) and (key not in OPTIONAL or bool(metric["a"] or metric["b"]))


def verdict(meta: dict, summary: dict) -> str:
    names, metrics = _names(meta), summary["metrics"]
    quality = metrics["quality"]
    if not summary["compared"]:
        return "No case got a usable answer from both sides, so there is nothing to compare."
    checks, parts = metrics.get("checks"), []
    if checks:
        rates = f"{names['a']} passed {checks['a']:.0%} of the checks and {names['b']} passed {checks['b']:.0%}"
        tail = {"no clear difference": ", which is no clear difference", "too few cases": f", on only {checks['cases']} cases"}
        parts.append(f"{rates}{tail.get(checks['call'], '')}.")
    if quality is None and checks and not summary["judge_failures"]:
        first = ""  # nothing was meant to be judged
    elif quality is None:
        first = "No answer pair could be judged, so quality is unknown."
    elif quality["call"] == "too few cases":
        first = f"Only {quality['cases']} cases were judged, too few to call a quality winner."
    elif quality["call"] == "no clear difference":
        first = "The test found no clear quality difference between the two sides."
    else:
        side = quality["call"][0]
        other = "b" if side == "a" else "a"
        first = (f"{names[side]} gave better answers, scoring {quality[side]:.2f} "
                 f"against {quality[other]:.2f} for {names[other]}.")
    parts += [first] if first else []
    for key, label, wording in (
        ("cost", "cost", "cost {:.0%} less per answer"),
        ("seconds", "time per answer", "took {:.0%} less time per answer"),
        ("input_tokens", "input tokens", "used {:.0%} fewer input tokens"),
        ("output_tokens", "output tokens", "used {:.0%} fewer output tokens"),
    ):
        metric = metrics[key]
        if not metric:
            continue
        if metric["call"] in ("a higher", "b higher"):
            low = "b" if metric["call"] == "a higher" else "a"
            high = "a" if low == "b" else "b"
            parts.append(f"{names[low]} {wording.format(1 - metric[low] / metric[high])}.")
        elif metric["call"] == "no clear difference":
            parts.append(f"There was no clear difference in {label}.")
    return " ".join(parts)


def pay_off(meta: dict, summary: dict) -> list[str]:
    """One sentence each for time and cost: when does the extra setup pay for itself?"""
    names, out = _names(meta), []
    for key, setup, unit in (("time", "{:g} minutes", "time"), ("cost", "${:.2f}", "money")):
        found = summary["break_even"][key]
        if not found:
            continue
        name = names[found["side"]]
        extra = setup.format(found["extra"] / 60 if key == "time" else found["extra"])
        if found["questions"]:
            low, high = found["range"]
            out.append(f"{name} took {extra} more to set up. It pays that back in {unit} after about "
                       f"{found['questions']:,} questions (likely range {low:,} to {high:,}).")
        elif found["call"] in ("too few cases", "no clear difference"):
            out.append(f"{name} took {extra} more to set up, and this run can't show that it saves {unit} per question.")
        else:
            out.append(f"{name} took {extra} more to set up and also takes more {unit} per question, so it never pays back.")
    return out


def caveats(meta: dict, summary: dict) -> list[str]:
    names, out = _names(meta), []
    for side in "ab":
        failed = summary["failures"][side]
        if failed:
            listed = ", ".join(f"{count} {kind}" for kind, count in failed.items())
            out.append(f"{names[side]} failed to answer in {sum(failed.values())} of {summary['runs']} runs "
                       f"({listed}). Those runs are left out of every average, so read this as a result too.")
    if summary["judge_failures"]:
        out.append(f"The judge failed on {summary['judge_failures']} answer pairs, which have no quality score.")
    if summary["order_flips"]:
        out.append(f"The judge changed its pick when the answer order was swapped in {summary['order_flips']} of "
                   f"{summary['judged']} pairs. Those count as ties.")
    return out


def text_report(meta: dict, summary: dict) -> str:
    names = _names(meta)
    lines = [verdict(meta, summary), ""]
    width = max(12, len(names["a"]), len(names["b"])) + 2
    lines.append(f"{'':<28}{names['a']:>{width}}{names['b']:>{width}}{'change':>10}  call")
    for key, label, form in ROWS:
        metric = summary["metrics"].get(key)
        if shown(key, metric):
            lines.append(f"{label:<28}{form.format(metric['a']):>{width}}{form.format(metric['b']):>{width}}"
                         f"{percent(metric):>10}  {_call(metric, names)}")
    wins = summary["wins"]
    lines.append("")
    if summary["judged"]:
        lines.append(f"Head to head: {names['a']} {wins['a']}, ties {wins['tie']}, {names['b']} {wins['b']}")
    lines += pay_off(meta, summary)
    if summary["total_cost"] is not None:
        lines.append(f"This run cost about ${summary['total_cost']:.2f} at list price, judging included.")
    return "\n".join(lines + caveats(meta, summary))


def _metric_table(names: dict[str, str], metrics: dict) -> str:
    rows = []
    for key, label, form in ROWS:
        metric = metrics.get(key)
        if not shown(key, metric):
            continue
        span = "n/a"
        if metric["interval"]:
            sign = form.replace("{:", "{:+").replace("$", "")
            span = " to ".join(sign.format(v) for v in metric["interval"])
        rows.append(
            f'<tr{" class=sub" if key in SUBROWS else ""}><td>{label}</td><td>{form.format(metric["a"])}</td>'
            f'<td>{form.format(metric["b"])}</td><td>{percent(metric)}</td><td>{span}</td>'
            f"<td>{escape(_call(metric, names))}</td></tr>"
        )
    return (
        '<div class="scroll"><table><thead><tr><th>Average</th>'
        f'<th><span class="key" style="background:var(--a)"></span>{escape(names["a"])}</th>'
        f'<th><span class="key" style="background:var(--b)"></span>{escape(names["b"])}</th>'
        f"<th>Change</th><th>Likely range</th><th>Call</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
    )


def _wins(names: dict[str, str], wins: dict[str, int]) -> str:
    parts = [("a", names["a"], "--a"), ("tie", "Tie", "--tie"), ("b", names["b"], "--b")]
    legend = "".join(
        f'<span><span class="key" style="background:var({color})"></span>{escape(label)}: {wins[key]}</span>'
        for key, label, color in parts)
    bar = "".join(
        f'<i style="flex:{wins[key]};background:var({color})" title="{escape(label, quote=True)}: {wins[key]}"></i>'
        for key, label, color in parts if wins[key])
    return f'<div class="legend">{legend}</div><div class="bar" aria-hidden="true">{bar}</div>'


def _side(name: str, result: dict, scores: dict | None) -> str:
    facts = []
    if result.get("input_tokens") is not None:
        facts.append(f"{result['input_tokens']:,} in, {result['output_tokens']:,} out, {result['seconds']:.1f} s")
    if scores:
        facts.append(", ".join(f"{key} {value:g}" for key, value in scores.items()))
    check = result.get("check")
    if check:
        facts.append("check passed" if check["passed"] else "check failed")
    if result["status"] != "ok":
        facts.append(f"{result['status']}: {result['detail']}")
    return (f"<div><h3>{escape(name)}</h3><p class=soft>{escape('. '.join(facts))}</p>"
            f"<div class=text>{escape(result.get('text') or 'No answer')}</div>"
            + (f"<p class=soft>Changes</p><pre class=text>{escape(result['diff'] or 'None')}</pre>" if "diff" in result else "")
            + (f"<p class=soft>The check said</p><pre class=text>{escape(check['output'])}</pre>"
               if check and check["output"] else "") + "</div>")


def _case(names: dict[str, str], record: dict, repeats: int) -> str:
    judged = record["judge"]
    ok = bool(judged) and judged["status"] == "ok"
    if ok:
        outcome = "Tie" if judged["winner"] == "tie" else f"{names[judged['winner']]} better"
    else:
        outcome = "Judge failed" if judged else "Not judged"
    if record["a"].get("check") and record["b"].get("check"):
        passed = [names[s] for s in "ab" if record[s]["check"]["passed"]]
        checked = {0: "Both failed the check", 1: f"Only {passed[0]} passed the check" if passed else "",
                   2: "Both passed the check"}[len(passed)]
        outcome = f"{checked}. {outcome}" if judged else checked
    label = record["case"] + (f" (run {record['repeat'] + 1})" if repeats > 1 else "")
    reasons = ""
    if ok:
        first, second = judged["calls"]
        reasons = (f"<p class=soft>Judge, {escape(names['a'])} shown first: {escape(first['reason'])}</p>"
                   f"<p class=soft>Judge, {escape(names['b'])} shown first: {escape(second['reason'])}</p>")
    elif judged:
        reasons = f"<p class=soft>{escape(judged.get('detail') or '')}</p>"
    sides = "".join(_side(names[s], record[s], judged[s] if ok else None) for s in "ab")
    return (f"<details><summary><b>{escape(label)}</b>{escape(outcome)}</summary>"
            f"<p style='margin-top:12px'>{escape(record['prompt'])}</p>"
            f"<p class=soft>{escape('Criteria: ' + record['criteria']) if record['criteria'] else ''}</p><div class=pair>{sides}</div>{reasons}</details>")


def html_report(meta: dict, records: list[dict], summary: dict) -> str:
    names = _names(meta)
    grouped: dict[str, list[dict]] = defaultdict(list)
    for record in records:
        grouped[record["case"]].append(record)
    cases = "".join(_case(names, r, meta["repeats"]) for rs in grouped.values() for r in rs)
    judged = f", judged by {meta['judge_model']}" if summary["judged"] or summary["judge_failures"] else ""
    note = f"<p class=note>{escape(meta['note'])}</p>" if meta.get("note") else ""
    warnings = "".join(f"<p>{escape(line)}</p>" for line in caveats(meta, summary))
    spent = (f" The run cost about ${summary['total_cost']:.2f} at list price{', judging included' if judged else ''}."
             if summary["total_cost"] is not None else "")
    paid = "".join(f"<p>{escape(line)}</p>" for line in pay_off(meta, summary))
    paid = f"<h2>When the setup pays off</h2>{paid}" if paid else ""
    head_to_head = f"<h2>Head to head</h2>{_wins(names, summary['wins'])}" if summary["judged"] else ""
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(meta['name'])}</title><style>{CSS}</style></head><body><main>
{note}<h1>{escape(meta['name'])}</h1>
<p class="soft">{escape(meta['started'])}. Answers by {escape(meta['model'])}{escape(judged)}. \
{len(grouped)} cases, {meta['repeats']} run{'s' if meta['repeats'] > 1 else ''} each.{spent}</p>
<p class="verdict">{escape(verdict(meta, summary))}</p>{warnings}
{_metric_table(names, summary['metrics'])}
<p class="soft" style="margin-top:12px">Change is {escape(names['b'])} compared with {escape(names['a'])}. The likely range is a \
95% interval for that change, in the row's own units. A row is called only when its range excludes zero.</p>
{paid}
{head_to_head}
<h2>Every case</h2>{cases}
</main></body></html>
"""
