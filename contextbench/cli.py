"""Compare two context libraries, or two whole Claude Code setups. ui opens the web app; run spends API credit; the rest are free."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import anthropic

from .config import Config, ConfigError, load_config
from .convert import convert_folder
from .report import text_report
from .server import serve
from .sources import SourceError
from .workflow import connect_for, estimate, start_run, write_report


def _show(folder: Path) -> None:
    meta, summary = write_report(folder)
    print("\n" + text_report(meta, summary))
    print(f"\nReport: {folder / 'report.html'}")


def plan(client: anthropic.Anthropic | None, config: Config) -> None:
    found = estimate(client, config)
    if config.agent:
        print(f"A run makes {found['answer_calls']} Claude Code sessions and up to {found['judge_calls']} judge calls.")
        print(f"Each session stops at ${config.agent.max_cost:.2f}, so the sessions can't cost much more than ${found['limit']:.2f} "
              "in all." + (" Judging comes on top." if found["judge_calls"] else ""))
        return
    for side, source in (("a", config.a), ("b", config.b)):
        if found["tokens"][side] is None:
            print(f"{source.name}: can't be counted ahead, because Claude decides how much of the files to open")
        else:
            print(f"{source.name}: {found['tokens'][side]:,.0f} input tokens per answer on average")
    print(f"A run makes {found['answer_calls']} answer calls and up to {found['judge_calls']} judge calls.")
    if found["complete"] and found["known_input_cost"] is not None:
        print(f"Answer input alone will cost about ${found['known_input_cost']:.2f}. Output and judging come on top.")


def convert(source: Path, target: Path) -> None:
    results = convert_folder(source, target)
    for r in results:
        print(f"{r.source}: {r.characters:,} characters in {r.seconds:.1f} s")
        for warning in r.warnings:
            print(f"  check: {warning}")
    print(f"\n{len(results)} files in {sum(r.seconds for r in results):.1f} s. Start with {target / 'INDEX.md'}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="contextbench", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    sub = commands.add_parser("ui", help="open the web app")
    sub.add_argument("--data", type=Path, default=Path("contextbench-data"), help="where to keep your setup and results")
    sub.add_argument("--port", type=int, default=8765)
    sub.add_argument("--no-browser", action="store_true", help="don't open a browser window")
    for name, text in (("plan", "count input tokens without spending anything"), ("run", "run the benchmark")):
        sub = commands.add_parser(name, help=text)
        sub.add_argument("config", type=Path)
        if name == "run":
            sub.add_argument("--out", type=Path, default=Path("results"))
            sub.add_argument("--note", help="text to show at the top of the report")
    sub = commands.add_parser("convert", help="turn Word, Excel and PowerPoint files into Markdown")
    sub.add_argument("source", type=Path)
    sub.add_argument("target", type=Path)
    commands.add_parser("report", help="rebuild a report from saved results").add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "report":
            _show(args.folder)
            return
        if args.command == "convert":
            convert(args.source, args.target)
            return
        if args.command == "ui":
            serve(args.data, args.port, open_browser=not args.no_browser)
            return
        config = load_config(args.config)
        client = None if args.command == "plan" and config.agent else connect_for(config)
        if args.command == "plan":
            plan(client, config)
        else:
            _show(start_run(client, config, args.out, args.note))
    except (ConfigError, SourceError, OSError, ValueError) as error:
        sys.exit(f"contextbench: {error}")
    except anthropic.AnthropicError as error:
        sys.exit(f"contextbench: {type(error).__name__}: {error}")
