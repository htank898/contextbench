"""Run a task with Claude Code in a fresh copy of a project, and see what it did.

A setup is a project folder as Claude Code finds it: its CLAUDE.md, hooks, skills and settings,
plus any plugins added and minus anything left out."""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from .sources import SourceError

CHECK_SECONDS = 120
# The start commit must work whatever the person's own git settings say.
GIT = ["git", "-c", "user.name=contextbench", "-c", "user.email=contextbench@localhost", "-c", "commit.gpgsign=false",
       "-c", "core.hooksPath=/dev/null", "-c", "core.autocrlf=false"]


@dataclass(frozen=True)
class AgentOptions:
    """What both setups share."""

    permission_mode: str = "acceptEdits"
    allowed_tools: tuple[str, ...] = ()
    max_cost: float = 2
    timeout_minutes: float = 30


@dataclass
class Setup:
    name: str
    path: Path
    plugins: tuple[Path, ...] = ()
    without: tuple[str, ...] = ()
    setup_minutes: float = 0
    setup_cost: float = 0

    def files(self) -> list[tuple[str, Path]]:
        return []

    def verify(self) -> None:
        """Catch the mistakes that would quietly make both setups the same."""
        if not self.path.is_dir():
            raise SourceError(f"{self.name}: {self.path} is not a folder")
        for plugin in self.plugins:
            if not plugin.exists():
                raise SourceError(f"{self.name}: plugin {plugin} does not exist")
        for entry in self.without:
            target = self.path / entry
            if Path(entry).is_absolute() or ".." in Path(entry).parts or target == self.path:
                raise SourceError(f"{self.name}: {entry} must be a path inside the project")
            if not target.exists():
                raise SourceError(f"{self.name}: nothing to leave out at {target}")

    def copy_to(self, target: Path) -> str:
        """Copy the project with new git history, so a task can't reach the real repository. Returns the start commit."""
        shutil.copytree(self.path, target, symlinks=True, ignore=shutil.ignore_patterns(".git"))
        for entry in self.without:
            path = target / entry
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        _git(target, "init", "-q")
        _git(target, "add", "-A")
        _git(target, "commit", "-q", "--allow-empty", "-m", "Start")
        return _git(target, "rev-parse", "HEAD").strip()


def _git(folder: Path, *args: str) -> str:
    done = subprocess.run([*GIT, *args], cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if done.returncode:
        raise SourceError(f"git {args[0]} failed: {done.stderr.strip()[-300:]}")
    return done.stdout


def claude_command() -> str:
    """Where Claude Code is, once it is known to be signed in. Costs nothing."""
    command = shutil.which("claude")
    if not command:
        raise SourceError("comparing setups needs Claude Code: https://code.claude.com/docs/en/setup")
    if not shutil.which("git"):
        raise SourceError("comparing setups needs git")
    if subprocess.run([command, "auth", "status"], capture_output=True, env=_environment()).returncode:
        raise SourceError("Claude Code isn't signed in. Run `claude auth login`, then start contextbench again")
    return command


def _environment() -> dict[str, str]:
    # Without CLAUDECODE, contextbench also works when Claude Code itself started it.
    env = {key: value for key, value in os.environ.items() if key != "CLAUDECODE"}
    return {**env, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}


def _arguments(setup: Setup, options: AgentOptions, model: str, effort: str | None, project: Path) -> list[str]:
    args = ["-p", "--output-format", "stream-json", "--verbose", "--model", model, "--no-session-persistence",
            "--permission-mode", options.permission_mode, "--permission-prompts", "none",
            "--max-budget-usd", str(options.max_cost),
            # Only what the project brings: nothing from the person's own settings, plugins or MCP servers.
            "--setting-sources", "project,local", "--strict-mcp-config"]
    if (project / ".mcp.json").is_file():
        args += ["--mcp-config", str(project / ".mcp.json")]
    if effort:
        args += ["--effort", effort]
    for plugin in setup.plugins:
        args += ["--plugin-dir", str(plugin)]
    if options.allowed_tools:
        args += ["--allowedTools", *options.allowed_tools]
    return args


def _run_claude(args: list[str], prompt: str, project: Path, minutes: float) -> tuple[list[dict], str, bool]:
    process = subprocess.Popen(args, cwd=project, env=_environment(), text=True, encoding="utf-8", errors="replace",
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    timed_out = False
    try:
        out, err = process.communicate(prompt, timeout=minutes * 60)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.terminate()  # Claude Code stops its own commands on this signal
        try:
            out, err = process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            out, err = "", ""
    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return events, err, timed_out


def _usage(result: dict) -> dict:
    """Totals over every model used, so subagents count too."""
    models = list((result.get("modelUsage") or {}).values())

    def total(key: str) -> int:
        return sum(m.get(key) or 0 for m in models)

    write, read = total("cacheCreationInputTokens"), total("cacheReadInputTokens")
    return {
        "input_tokens": total("inputTokens") + write + read, "cache_write_tokens": write, "cache_read_tokens": read,
        "output_tokens": total("outputTokens"), "thinking_tokens": total("thinkingTokens"),
        "cost_usd": result.get("total_cost_usd"),
    }


def run_check(command: str, project: Path, home: Path) -> dict:
    """Run a case's own test in the finished project. Exit code 0 is a pass."""
    env = {**os.environ, "CONTEXTBENCH_DIR": str(home)}
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(command, shell=True, cwd=project, env=env, stdin=subprocess.DEVNULL,
                                   stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            passed = process.wait(timeout=CHECK_SECONDS) == 0
            note = ""
        except subprocess.TimeoutExpired:
            passed, note = False, f"\nstopped after {CHECK_SECONDS} seconds"
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait()
        output.seek(0)
        said = output.read().decode("utf-8", "replace").strip()
    return {"passed": passed, "output": (said[-2000:] + note).strip()}


def run_setup(command: str, setup: Setup, options: AgentOptions, model: str, effort: str | None,
              prompt: str, check: str | None, home: Path) -> dict:
    """One task in one setup. Failures are recorded, never raised, unless the setup itself is broken."""
    # Claude can see where it works, so the folder's name must not give the setup away.
    with tempfile.TemporaryDirectory(prefix="contextbench-", ignore_cleanup_errors=True) as temporary:
        project = Path(temporary).resolve() / "project"
        try:
            start = setup.copy_to(project)
            started = time.perf_counter()
            events, err, timed_out = _run_claude(
                [command, *_arguments(setup, options, model, effort, project)], prompt, project, options.timeout_minutes)
            seconds = time.perf_counter() - started
        except (SourceError, OSError, shutil.Error) as error:
            return {"status": "error", "detail": str(error)}
        opening = next((e for e in events if e.get("subtype") == "init"), {})
        result = next((e for e in reversed(events) if e.get("type") == "result"), None)
        if broken := opening.get("plugin_errors"):
            # Every later task would fail the same way and still cost money, so this ends the run.
            raise SourceError(f"{setup.name}: a plugin did not load. {broken[0].get('message')}")
        if timed_out:
            return {"status": "truncated", "detail": f"stopped after {options.timeout_minutes:g} minutes. Its cost is not known, so no total includes it"}
        if result is None:
            return {"status": "error", "detail": f"Claude Code gave no result: {err.strip()[-500:]}"}
        text = "\n\n".join([*(result.get("earlier_results") or []), result.get("result") or ""]).strip()
        status, detail = "ok", None
        if result.get("subtype") == "error_max_budget_usd":
            status, detail = "truncated", f"stopped at the ${options.max_cost:g} limit"
        elif result.get("stop_reason") == "refusal":
            status, detail = "refusal", "Claude declined the task"
        elif result.get("is_error") or result.get("subtype") != "success":
            status, detail = "error", text or f"stopped with {result.get('subtype')}"
        measured = {"seconds": round(seconds, 3), **_usage(result)}
        try:
            _git(project, "add", "-A")
            diff = _git(project, "diff", "--cached", "--no-ext-diff", start)
        except SourceError as error:
            return {"status": "error", "detail": str(error), **measured}
        return {
            "status": status, "detail": detail, "text": text, "diff": diff,
            "tool_calls": sum(block.get("type") == "tool_use" for e in events if e.get("type") == "assistant"
                              for block in e["message"]["content"]),
            "refused_calls": len(result.get("permission_denials") or []),
            "check": run_check(check, project, home) if check and status == "ok" else None,
            **measured,
        }
