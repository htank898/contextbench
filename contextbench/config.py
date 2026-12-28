"""Load and validate a benchmark: one TOML config plus one JSONL file of cases."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .sources import CommandSource, FolderSource, SandboxSource, Source

DEFAULT_SYSTEM = (
    "Answer the user's question using only the reference material provided. "
    "If the material does not contain the answer, say so instead of guessing."
)


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Case:
    id: str
    prompt: str
    criteria: str


@dataclass(frozen=True)
class Config:
    name: str
    model: str
    effort: str | None
    judge_model: str
    judge_effort: str | None
    max_tokens: int
    repeats: int
    concurrency: int
    system: str
    prices: dict[str, dict[str, float]]
    a: Source
    b: Source
    cases: list[Case]


def _source(raw: dict, key: str, base: Path) -> Source:
    name = raw.get("name")
    if not name:
        raise ConfigError(f"[library.{key}] needs a name")
    if ("path" in raw) == ("command" in raw):
        raise ConfigError(f"[library.{key}] needs exactly one of path or command")
    setup = {"setup_minutes": raw.get("setup_minutes", 0), "setup_cost": raw.get("setup_cost", 0)}
    access = raw.get("access", "prompt")
    if access not in ("prompt", "files") or (access == "files" and "command" in raw):
        raise ConfigError(f'[library.{key}] access must be "prompt" or, with a path, "files"')
    if "path" in raw:
        kind = SandboxSource if access == "files" else FolderSource
        return kind(name, (base / raw["path"]).resolve(), **setup)
    command = raw["command"]
    if not isinstance(command, list) or not command:
        raise ConfigError(f'[library.{key}] command must be a list, e.g. ["python", "get_context.py"]')
    return CommandSource(name, command, cwd=base, timeout=raw.get("timeout", 60), **setup)


def parse_case(row: dict, where: str) -> Case:
    for field in ("id", "prompt", "criteria"):
        if not isinstance(row.get(field), str) or not row[field].strip():
            raise ConfigError(f"{where}: missing {field}")
    return Case(row["id"], row["prompt"], row["criteria"])


def load_cases(path: Path) -> list[Case]:
    cases: list[Case] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        where = f"{path.name} line {number}"
        try:
            row = json.loads(line)
        except json.JSONDecodeError as error:
            raise ConfigError(f"{where}: not valid JSON ({error})") from None
        case = parse_case(row, where)
        if any(case.id == other.id for other in cases):
            raise ConfigError(f"{where}: duplicate id {case.id!r}")
        cases.append(case)
    if not cases:
        raise ConfigError(f"{path.name} has no cases")
    return cases


def load_config(path: Path) -> Config:
    base = path.resolve().parent
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    return build_config(raw, base, load_cases(base / raw.get("cases", "cases.jsonl")), path.stem)


def build_config(raw: dict, base: Path, cases: list[Case], name: str) -> Config:
    libraries = raw.get("library", {})
    if set(libraries) != {"a", "b"}:
        raise ConfigError("config needs exactly two libraries: [library.a] and [library.b]")
    a, b = (_source(libraries[key], key, base) for key in ("a", "b"))
    if a.name == b.name:
        raise ConfigError("the two libraries need different names")
    model = raw.get("model", "claude-opus-5-6")
    repeats = raw.get("repeats", 1)
    if not isinstance(repeats, int) or repeats < 1:
        raise ConfigError("repeats must be a whole number, 1 or more")
    return Config(
        name=raw.get("name", name),
        model=model,
        effort=raw.get("effort"),
        judge_model=raw.get("judge_model", model),
        judge_effort=raw.get("judge_effort"),
        max_tokens=raw.get("max_tokens", 16000),
        repeats=repeats,
        concurrency=raw.get("concurrency", 4),
        system=raw.get("system", DEFAULT_SYSTEM),
        prices=raw.get("prices", {}),
        a=a,
        b=b,
        cases=cases,
    )
