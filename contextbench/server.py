"""The web app's local server. It listens on this computer only and needs no extra packages."""

from __future__ import annotations

import json
import re
import secrets
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import anthropic

from .config import Config, ConfigError, build_config, load_cases, parse_case
from .convert import convert_folder
from .report import ROWS, caveats, pay_off, percent, shown, verdict
from .setups import Setup
from .sources import OFFICE_SUFFIXES, TEXT_SUFFIXES, SourceError, list_files
from .stats import summarize
from .workflow import connect, connect_for, estimate, load_run, start_run

WEB = Path(__file__).parent / "web"
SAMPLE = Path(__file__).parent / "examples" / "office"
RUN_ID = re.compile(r"\d{4}-\d{2}-\d{2}-\d{6}")
# Dollars per million tokens. Checked 2026-12-28:
# https://platform.claude.com/docs/en/about-claude/pricing
PRICES = {
    "claude-opus-5-6": {"input": 4, "output": 20, "cache_write": 5, "cache_read": 0.2},
    "claude-sonnet-5-6": {"input": 2, "output": 10, "cache_write": 2.5, "cache_read": 0.1},
}
JUDGE = "claude-opus-5-6"
MAX_BODY = 5_000_000


def config_from(setup: dict) -> Config:
    """Turn what the page sends into the same Config a TOML file makes."""
    access = {setup["library"][side].get("access") for side in "ab"}
    whole = access == {"setup"}
    if "setup" in access and not whole:
        raise ConfigError("Both sides must be whole setups, or neither")
    libraries = {}
    for side, label in (("a", "red"), ("b", "blue")):
        raw = setup["library"][side]
        path = str(raw.get("path") or "").strip()
        if not path:
            raise ConfigError(f"Choose a folder for the {label} side")
        if not Path(path).expanduser().exists():
            raise ConfigError(f"{path} does not exist")
        try:
            minutes = float(raw.get("setup_minutes") or 0)
        except ValueError:
            raise ConfigError("Minutes to prepare must be a number") from None
        libraries[side] = {
            "name": str(raw.get("name") or "").strip() or Path(path).name,
            "path": str(Path(path).expanduser().resolve()),
            "setup_minutes": max(minutes, 0),
        }
        if whole:
            for key in ("plugins", "without"):
                listed = [x.strip() for x in str(raw.get(key) or "").split(",") if x.strip()]
                libraries[side][key] = [str(Path(x).expanduser()) for x in listed] if key == "plugins" else listed
        else:
            libraries[side]["access"] = raw.get("access", "prompt")
    cases = [
        parse_case({**row, "id": f"question-{number}", "check": row.get("check") if whole else None}, f"Question {number}")
        for number, row in enumerate(setup.get("cases", []), 1)
        if str(row.get("prompt") or "").strip() or str(row.get("criteria") or "").strip()
        or (whole and str(row.get("check") or "").strip())
    ]
    if not cases:
        raise ConfigError("Add at least one question")
    model = setup.get("model")
    if model not in PRICES:
        raise ConfigError("Choose a model")
    names = [libraries[s]["name"] for s in "ab"]
    raw = {
        "name": f"{names[0]} vs {names[1]}", "setup" if whole else "library": libraries, "model": model, "effort": setup.get("effort"),
        "judge_model": JUDGE, "judge_effort": "medium", "repeats": setup.get("repeats", 1), "prices": PRICES,
    }
    if whole:
        try:
            raw["agent"] = {"max_cost": float(setup.get("max_cost") or 2)}
        except ValueError:
            raise ConfigError("The limit for each task must be a number") from None
    return build_config(raw, Path.cwd(), cases, "comparison")


def inspect(path: str) -> dict:
    folder = Path(path).expanduser()
    files = list_files("folder", folder)
    kinds: dict[str, int] = {}
    for _, p in files:
        kinds[p.suffix.lower() or "other"] = kinds.get(p.suffix.lower() or "other", 0) + 1
    return {
        "files": len(files), "bytes": sum(p.stat().st_size for _, p in files), "kinds": kinds,
        "office": any(k in OFFICE_SUFFIXES for k in kinds), "text": any(k in TEXT_SUFFIXES for k in kinds),
        "copy": str(folder.resolve().with_name(folder.resolve().name + "-markdown")),
    }


def browse(path: str | None) -> dict:
    folder = Path(path).expanduser().resolve() if path else Path.home()
    if not folder.is_dir():
        raise ConfigError(f"{folder} is not a folder")
    entries = [p for p in folder.iterdir() if not p.name.startswith((".", "~$"))]
    folders = []
    for p in entries:
        try:
            if p.is_dir():
                folders.append(p.name)
        except OSError:
            continue
    return {
        "path": str(folder), "parent": str(folder.parent) if folder.parent != folder else None,
        "folders": sorted(folders, key=str.lower), "files": len(entries) - len(folders),
    }


def result(folder: Path) -> dict:
    meta, records = load_run(folder)
    summary = summarize(meta, records)
    rows = []
    for key, label, form in ROWS:
        metric = summary["metrics"][key]
        if shown(key, metric):
            rows.append({"key": key, "label": label, "a": form.format(metric["a"]), "b": form.format(metric["b"]),
                         "change": percent(metric), "call": metric["call"]})
    return {
        "id": folder.name, "name": meta["name"], "started": meta["started"], "note": meta.get("note"),
        "a": meta["a"], "b": meta["b"], "verdict": verdict(meta, summary), "rows": rows, "wins": summary["wins"],
        "judged": summary["judged"], "pay_off": pay_off(meta, summary), "caveats": caveats(meta, summary),
        "cost": summary["total_cost"],
    }


class App:
    """What the page can ask for. One run at a time."""

    def __init__(self, data: Path):
        self.data = data
        self.setup_file = data / "setup.json"
        self.runs = data / "results"
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.job: dict | None = None

    def state(self, _: dict) -> dict:
        setup = json.loads(self.setup_file.read_text(encoding="utf-8")) if self.setup_file.exists() else None
        folders = sorted(self.runs.glob("*/report.html"), reverse=True) if self.runs.exists() else []
        past = []
        for report in folders[:50]:
            meta = json.loads((report.parent / "meta.json").read_text(encoding="utf-8"))
            past.append({"id": report.parent.name, "name": meta["name"], "started": meta["started"]})
        return {"setup": setup, "runs": past, "job": self.job, "sample": SAMPLE.exists()}

    def save(self, body: dict) -> dict:
        self.data.mkdir(parents=True, exist_ok=True)
        partial = self.setup_file.with_suffix(".tmp")
        partial.write_text(json.dumps(body["setup"], indent=2, ensure_ascii=False), encoding="utf-8")
        partial.replace(self.setup_file)
        return {}

    def sample(self, _: dict) -> dict:
        return {
            "library": {
                "a": {"name": "Original files", "path": str(SAMPLE / "original"), "access": "files", "setup_minutes": 0},
                "b": {"name": "Markdown", "path": str(SAMPLE / "markdown"), "access": "files", "setup_minutes": 5},
            },
            "cases": [{"prompt": c.prompt, "criteria": c.criteria} for c in load_cases(SAMPLE / "cases.jsonl")],
            "model": "claude-opus-5-6", "effort": "medium", "repeats": 1,
        }

    def account(self, _: dict) -> dict:
        try:
            connect(JUDGE)
        except ConfigError:
            return {"ok": False, "missing": True}
        except anthropic.AuthenticationError:
            return {"ok": False, "problem": "Claude rejected the API key or sign-in on this computer."}
        except anthropic.APIConnectionError:
            return {"ok": False, "problem": "Can't reach the Claude API. Check your internet connection."}
        except anthropic.AnthropicError as error:
            return {"ok": False, "problem": str(error)}
        return {"ok": True}

    def inspect(self, body: dict) -> dict:
        return inspect(body["path"])

    def browse(self, body: dict) -> dict:
        return browse(body.get("path"))

    def convert(self, body: dict) -> dict:
        source = Path(body["path"]).expanduser().resolve()
        target = Path(inspect(str(source))["copy"])
        done = convert_folder(source, target)
        return {"path": str(target), "seconds": sum(r.seconds for r in done),
                "files": [{"name": r.source, "warnings": r.warnings} for r in done]}

    def estimate(self, body: dict) -> dict:
        config = config_from(body["setup"])
        return estimate(connect_for(config), config)

    def start(self, body: dict) -> dict:
        config = config_from(body["setup"])
        # Fail on an unreadable library now, not after the run has started.
        for source in (config.a, config.b):
            if not isinstance(source, Setup):
                source.context_for(config.cases[0].prompt)
        client = connect_for(config)
        with self.lock:
            if self.job and self.job["status"] == "running":
                raise ConfigError("A run is already going")
            self.stop.clear()
            self.job = {"status": "running", "done": 0, "total": len(config.cases) * config.repeats,
                        "cost": 0, "stopping": False, "id": None, "error": None}
        threading.Thread(target=self._work, args=(client, config, self.job), daemon=True).start()
        return self.job

    def _work(self, client: anthropic.Anthropic, config: Config, job: dict) -> None:
        def on_record(meta: dict, records: list[dict]) -> None:
            job.update(done=len(records), cost=summarize(meta, records)["total_cost"])

        try:
            folder = start_run(client, config, self.runs, log=lambda _: None, on_record=on_record, stop=self.stop)
            job.update(status="done", id=folder.name)
        except Exception as error:  # shown on the page, which has no other way to learn of it
            stopped = self.stop.is_set() and not job["done"]
            job.update(status="stopped" if stopped else "failed", error=None if stopped else str(error))

    def halt(self, _: dict) -> dict:
        self.stop.set()
        if self.job:
            self.job["stopping"] = True
        return {}

    def job_state(self, _: dict) -> dict:
        return {"job": self.job}

    def result(self, body: dict) -> dict:
        if not RUN_ID.fullmatch(str(body.get("id"))):
            raise ConfigError("No such run")
        return result(self.runs / body["id"])


def make_server(data: Path, port: int) -> tuple[ThreadingHTTPServer, str]:
    app = App(data)
    token = secrets.token_urlsafe(24)
    page = (WEB / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token).encode()
    actions = {
        "state": app.state, "save": app.save, "sample": app.sample, "account": app.account, "inspect": app.inspect,
        "browse": app.browse, "convert": app.convert, "estimate": app.estimate, "start": app.start,
        "stop": app.halt, "job": app.job_state, "result": app.result,
    }

    class Handler(BaseHTTPRequestHandler):
        def allowed(self) -> bool:
            # Refuse other host names, so a website can't reach this server by pointing a domain at it.
            bound = self.server.server_address[1]
            return self.headers.get("Host") in (f"127.0.0.1:{bound}", f"localhost:{bound}")

        def do_GET(self) -> None:
            if not self.allowed():
                return self.reply(403, b"", "text/plain")
            path = self.path.split("?")[0]
            if path == "/":
                return self.reply(200, page, "text/html; charset=utf-8")
            if match := re.fullmatch(r"/fonts/([a-z0-9-]+\.woff2)", path):
                file, kind = WEB / "fonts" / match[1], "font/woff2"
            elif match := re.fullmatch(rf"/report/({RUN_ID.pattern})", path):
                file, kind = app.runs / match[1] / "report.html", "text/html; charset=utf-8"
            else:
                return self.reply(404, b"Not found", "text/plain")
            if not file.is_file():
                return self.reply(404, b"Not found", "text/plain")
            self.reply(200, file.read_bytes(), kind)

        def do_POST(self) -> None:
            # Other websites can't read the page, so they can't know the token.
            if not self.allowed() or not secrets.compare_digest(self.headers.get("X-Token", ""), token):
                return self.reply(403, b"{}", "application/json")
            action = actions.get(self.path.removeprefix("/api/"))
            length = int(self.headers.get("Content-Length") or 0)
            if not action or length > MAX_BODY:
                return self.reply(404, b"{}", "application/json")
            try:
                status, answer = 200, action(json.loads(self.rfile.read(length) or b"{}"))
            except (ConfigError, SourceError, OSError, ValueError, KeyError, anthropic.AnthropicError) as error:
                status, answer = 400, {"error": str(error)}
            self.reply(status, json.dumps(answer).encode(), "application/json")

        def reply(self, status: int, body: bytes, kind: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    return server, f"http://127.0.0.1:{server.server_address[1]}/"


def serve(data: Path, port: int, open_browser: bool = True) -> None:
    try:
        server, url = make_server(data, port)
    except OSError as error:
        raise ConfigError(f"can't use port {port} ({error}). Try --port {port + 1}") from None
    print(f"contextbench is open at {url}\nYour setup and results are kept in {data.resolve()}\nPress Ctrl+C to quit.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
