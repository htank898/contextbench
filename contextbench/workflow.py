"""The steps both front ends share: connect, estimate, run, write the report."""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import anthropic

from .config import Config, ConfigError
from .report import html_report
from .runner import run, system_prompt
from .setups import claude_command
from .stats import summarize


def connect_for(config: Config) -> anthropic.Anthropic | None:
    """Everything the config needs, known to work. Setups with only checks never use the API directly."""
    if config.agent:
        claude_command()
        return connect(config.judge_model) if config.judged else None
    return connect(config.model)


def connect(model: str) -> anthropic.Anthropic:
    """A client that is known to work. Looking up a model is free."""
    try:
        client = anthropic.Anthropic(max_retries=5)
        client.models.retrieve(model)
    except TypeError:  # what the SDK raises when it finds no credentials at all
        raise ConfigError("no Claude API sign-in found. Run `ant auth login`, or set ANTHROPIC_API_KEY, "
                          "then start contextbench again") from None
    return client


def estimate(client: anthropic.Anthropic | None, config: Config) -> dict:
    """Exact input tokens where the context is known. Token counting is free; output can't be known ahead."""
    tokens: dict[str, float | None] = {}
    for side, source in (("a", config.a), ("b", config.b)):
        if config.agent or source.files():
            tokens[side] = None  # Claude decides how much to do
            continue
        tokens[side] = sum(
            client.messages.count_tokens(
                model=config.model,
                system=system_prompt(config, source.context_for(case.prompt)),
                messages=[{"role": "user", "content": case.prompt}],
            ).input_tokens
            for case in config.cases
        ) / len(config.cases)
    runs = len(config.cases) * config.repeats
    known = [t for t in tokens.values() if t is not None]
    price = config.prices.get(config.model)
    return {
        "tokens": tokens, "answer_calls": runs * 2, "judge_calls": sum(bool(c.criteria) for c in config.cases) * config.repeats * 2,
        "limit": runs * 2 * config.agent.max_cost if config.agent else None,
        "known_input_cost": sum(known) * runs * price["input"] / 1e6 if price and known else None,
        "complete": len(known) == 2,
    }


def load_run(folder: Path) -> tuple[dict, list[dict]]:
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    lines = (folder / "results.jsonl").read_text(encoding="utf-8").splitlines()
    return meta, [json.loads(line) for line in lines if line.strip()]


def write_report(folder: Path) -> tuple[dict, dict]:
    meta, records = load_run(folder)
    if not records:
        raise ConfigError(f"{folder} has no results yet")
    summary = summarize(meta, records)
    (folder / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    (folder / "report.html").write_text(html_report(meta, records, summary), encoding="utf-8")
    return meta, summary


def start_run(client: anthropic.Anthropic | None, config: Config, out: Path, note: str | None = None,
              log: Callable[[str], None] = print, on_record: Callable[[dict, list[dict]], None] | None = None,
              stop: threading.Event | None = None) -> Path:
    """Run and report. on_record gets the run's details and every record so far."""
    now = datetime.now()
    folder = out / now.strftime("%Y-%m-%d-%H%M%S")
    folder.mkdir(parents=True)
    meta = {
        "kind": "setups" if config.agent else "libraries", "name": config.name, "started": now.strftime("%Y-%m-%d %H:%M"), "note": note,
        "setup": {s: {"minutes": x.setup_minutes, "cost": x.setup_cost} for s, x in (("a", config.a), ("b", config.b))},
        "a": config.a.name, "b": config.b.name, "model": config.model, "effort": config.effort,
        "judge_model": config.judge_model, "judge_effort": config.judge_effort,
        "repeats": config.repeats, "system": config.system, "prices": config.prices,
    }
    (folder / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    records: list[dict] = []
    with (folder / "results.jsonl").open("a", encoding="utf-8") as results:
        def save(record: dict) -> None:
            results.write(json.dumps(record, ensure_ascii=False) + "\n")
            results.flush()
            records.append(record)
            if on_record:
                on_record(meta, records)

        run(client, config, save, log, stop)
    write_report(folder)
    return folder
