"""Load and validate a benchmark: one TOML config plus one JSONL file of cases.

A config compares two libraries of context, or two whole setups for Claude Code."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .setups import AgentOptions, Setup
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
    criteria: str = ""
    check: str | None = None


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
    a: Source | Setup
    b: Source | Setup
    cases: list[Case]
    agent: AgentOptions | None = None  # set when a and b are setups
    home: Path = Path()  # where check commands find their files

    @property
    def judged(self) -> bool:
        return any(case.criteria for case in self.cases)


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


def _paths(raw: dict, key: str, name: str) -> list[str]:
    value = raw.get(key, [])
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        raise ConfigError(f"{name}: {key} must be a list of paths")
    return value


def _setup(raw: dict, key: str, base: Path) -> Setup:
    name = raw.get("name")
    if not name or "path" not in raw:
        raise ConfigError(f"[setup.{key}] needs a name and a path")
    setup = Setup(
        name, (base / raw["path"]).resolve(),
        plugins=tuple((base / p).resolve() for p in _paths(raw, "plugins", name)),
        without=tuple(_paths(raw, "without", name)),
        setup_minutes=raw.get("setup_minutes", 0), setup_cost=raw.get("setup_cost", 0),
    )
    setup.verify()
    return setup


def _agent(raw: dict) -> AgentOptions:
    unknown = set(raw) - {"permission_mode", "allowed_tools", "max_cost", "timeout_minutes"}
    if unknown:
        raise ConfigError(f"[agent] does not have {', '.join(sorted(unknown))}")
    options = AgentOptions(**{**raw, "allowed_tools": tuple(raw.get("allowed_tools", []))})
    for key in ("max_cost", "timeout_minutes"):
        value = getattr(options, key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ConfigError(f"[agent] {key} must be a number above 0")
    return options


def parse_case(row: dict, where: str) -> Case:
    check = row.get("check") or None
    if check is not None and not isinstance(check, str):
        raise ConfigError(f"{where}: check must be a command")
    for field in ("id", "prompt") if check else ("id", "prompt", "criteria"):
        if not isinstance(row.get(field), str) or not row[field].strip():
            raise ConfigError(f"{where}: missing {field}")
    return Case(row["id"], row["prompt"], str(row.get("criteria") or "").strip() and row["criteria"], check)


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
    if "library" in raw and "setup" in raw:
        raise ConfigError("compare two libraries or two setups, not one of each")
    kind, make = ("setup", _setup) if "setup" in raw else ("library", _source)
    sides = raw.get(kind, {})
    if set(sides) != {"a", "b"}:
        raise ConfigError(f"config needs exactly two sides: [{kind}.a] and [{kind}.b]")
    a, b = (make(sides[key], key, base) for key in ("a", "b"))
    if a.name == b.name:
        raise ConfigError("the two sides need different names")
    if kind == "setup":
        if (a.path, a.plugins, a.without) == (b.path, b.plugins, b.without):
            raise ConfigError("the two setups are the same. Give them different folders, plugins or files to leave out")
        if "system" in raw:
            raise ConfigError("system is only for libraries. Setups use Claude Code's own instructions")
    elif any(case.check for case in cases):
        raise ConfigError("check is only for setups, because a library's answer changes no files")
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
        concurrency=raw.get("concurrency", 2 if kind == "setup" else 4),
        system=raw.get("system", DEFAULT_SYSTEM),
        prices=raw.get("prices", {}),
        a=a,
        b=b,
        cases=cases,
        agent=_agent(raw.get("agent", {})) if kind == "setup" else None,
        home=base,
    )
