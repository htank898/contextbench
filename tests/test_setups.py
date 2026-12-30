"""Setups are tested with a stand-in for the claude command, and once with the real one talking to a local
stand-in for the API. Neither costs anything."""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fake_api import serve, verdict

from contextbench.cli import main
from contextbench.config import ConfigError, load_config
from contextbench.sources import SourceError

EXAMPLE = Path(__file__).parent.parent / "examples" / "python-guard"
GUARD = EXAMPLE.parents[2] / "context-engineering-tools" / "plugins" / "python-guard"

# Does the job properly only where the project tells it to, and writes down how it was called.
STUB = '''#!%s
import json, os, sys, time
from pathlib import Path
if sys.argv[1:] == ["auth", "status"]:
    sys.exit(int(os.environ.get("STUB_SIGNED_OUT", 0)))
prompt = sys.stdin.read()
guided = Path("CLAUDE.md").exists()
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "cwd": os.getcwd(), "guided": guided,
                          "nested": "CLAUDECODE" in os.environ}) + "\\n")
if "sleep" in prompt:
    time.sleep(60)
Path("out.txt").write_text("good" if guided else "bad")
init = {"type": "system", "subtype": "init"}
if "broken" in prompt:
    init["plugin_errors"] = [{"message": "Path not found"}]
print(json.dumps(init))
print(json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write"}]}}))
print(json.dumps({
    "type": "result", "subtype": "error_max_budget_usd" if "costly" in prompt and guided else "success",
    "is_error": False, "result": "Done.", "total_cost_usd": 0.5 if guided else 0.25,
    "permission_denials": [{}] if guided else [],
    "modelUsage": {"main": {"inputTokens": 1, "cacheReadInputTokens": 10, "cacheCreationInputTokens": 100, "outputTokens": 5},
                   "helper": {"inputTokens": 1000, "outputTokens": 7}},
}))
''' % sys.executable


@pytest.fixture
def bench(tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    (project / ".git" / "config").write_text("the real repository")
    (project / "CLAUDE.md").write_text("Do it well.")
    (project / "app.py").write_text("x = 1\n")
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "claude").write_text(STUB)
    (tmp_path / "bin" / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "log"))
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    (tmp_path / "check.py").write_text("import sys; print('looked'); sys.exit(open('out.txt').read() != 'good')")
    (tmp_path / "bench.toml").write_text(
        '[setup.a]\nname = "Bare"\npath = "project"\nwithout = ["CLAUDE.md"]\n'
        '[setup.b]\nname = "Guided"\npath = "project"\n')
    write_cases(tmp_path, [{"prompt": f"task {i}"} for i in range(6)])
    return tmp_path


def write_cases(bench, rows):
    check = f'"{sys.executable}" "$CONTEXTBENCH_DIR/check.py"'
    rows = [{"id": f"case-{i}", "check": check, **row} for i, row in enumerate(rows)]
    (bench / "cases.jsonl").write_text("\n".join(map(json.dumps, rows)))


def execute(bench):
    main(["run", str(bench / "bench.toml"), "--out", str(bench / "out")])
    folder = next((bench / "out").iterdir())
    records = [json.loads(line) for line in (folder / "results.jsonl").read_text().splitlines()]
    return json.loads((folder / "summary.json").read_text()), (folder / "report.html").read_text(), records


def calls(bench):
    return [json.loads(line) for line in (bench / "log").read_text().splitlines()]


def test_checks_alone_decide_and_need_no_api_key(bench, capsys):
    before = sorted(p.name for p in (bench / "project").iterdir())
    summary, html, records = execute(bench)
    assert summary["metrics"]["checks"]["a"] == 0 and summary["metrics"]["checks"]["b"] == 1
    assert summary["metrics"]["checks"]["call"] == "b higher"
    assert summary["metrics"]["cost"]["b"] == 0.5 and summary["total_cost"] == pytest.approx(6 * 0.75)
    assert summary["metrics"]["input_tokens"]["a"] == 1111 and summary["metrics"]["output_tokens"]["a"] == 12
    assert summary["metrics"]["refused_calls"]["b"] == 1 and summary["judge_failures"] == 0
    assert "Bare passed 0% of the checks and Guided passed 100%." in html
    assert "quality" not in html.split("</h1>")[1].split("<table")[0] and "judged by" not in html
    assert "+good" in records[0]["b"]["diff"] and "CLAUDE.md" not in records[0]["a"]["diff"]
    assert records[0]["b"]["check"] == {"passed": True, "output": "looked"}
    assert "check a failed, b passed" in capsys.readouterr().out
    # The person's project is untouched, and nothing tells Claude which setup it is in.
    assert sorted(p.name for p in (bench / "project").iterdir()) == before
    assert (bench / "project" / ".git" / "config").read_text() == "the real repository"
    seen = calls(bench)
    assert len(seen) == 12 and len({c["cwd"] for c in seen}) == 12
    assert not any("Bare" in c["cwd"] or "Guided" in c["cwd"] or c["nested"] for c in seen)
    assert not any(os.path.exists(c["cwd"]) for c in seen)


def test_the_judge_sees_the_changes_but_not_the_setup(bench, monkeypatch):
    write_cases(bench, [{"prompt": f"task {i}", "criteria": "be good", "check": None} for i in range(6)])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    def judge(body, payload):
        first = "+good" in payload["first_answer"]
        return verdict(5 if first else 2, 2 if first else 5, "first" if first else "second"), "end_turn", 50

    with serve(None, judge) as (url, seen):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        summary, _, _ = execute(bench)
    assert summary["wins"] == {"a": 0, "tie": 0, "b": 6} and summary["metrics"]["checks"] is None
    assert not any("Bare" in json.dumps(body) or "Guided" in json.dumps(body) for _, body in seen)


def test_failures_are_reported_not_scored(bench):
    write_cases(bench, [{"prompt": "costly"}, {"prompt": "sleep"}, {"prompt": "fine"}])
    with (bench / "bench.toml").open("a") as config:
        config.write("[agent]\ntimeout_minutes = 0.03\n")
    summary, html, records = execute(bench)
    assert summary["compared"] == 1
    assert summary["failures"] == {"a": {"truncated": 1}, "b": {"truncated": 2}}
    assert "stopped at the $2 limit" in html and "stopped after 0.03 minutes" in html
    assert summary["total_cost"] == pytest.approx(1.5)  # a stopped session still costs what it spent


def test_a_plugin_that_does_not_load_ends_the_run(bench):
    write_cases(bench, [{"prompt": "broken"}] * 20)
    with pytest.raises(SystemExit, match="a plugin did not load. Path not found"):
        execute(bench)
    assert len(calls(bench)) < 10


def test_options_reach_claude_code(bench):
    (bench / "extra").mkdir()
    (bench / "project" / ".mcp.json").write_text("{}")
    text = (bench / "bench.toml").read_text() + 'plugins = ["extra"]\n[agent]\nallowed_tools = ["Bash(ls *)"]\nmax_cost = 0.5\n'
    (bench / "bench.toml").write_text("effort = 'low'\n" + text)
    write_cases(bench, [{"prompt": "one"}])
    execute(bench)
    bare, guided = sorted(calls(bench), key=lambda c: c["guided"])
    for call in (bare, guided):
        line = " ".join(call["args"])
        assert "--setting-sources project,local --strict-mcp-config --mcp-config" in line
        assert "--max-budget-usd 0.5 " in line and "--effort low" in line and "--allowedTools Bash(ls *)" in line
    assert guided["args"][guided["args"].index("--plugin-dir") + 1] == str(bench / "extra")
    assert "--plugin-dir" not in bare["args"]


def test_plan_shows_the_limit(bench, capsys):
    main(["plan", str(bench / "bench.toml")])
    said = capsys.readouterr().out
    assert "12 Claude Code sessions and up to 0 judge calls" in said and "$24.00 in all" in said
    assert not (bench / "log").exists()


@pytest.mark.parametrize("old, new, message", [
    ('without = ["CLAUDE.md"]\n', "", "the two setups are the same"),
    ('"CLAUDE.md"', '"CLAUDE.MD.typo"', "nothing to leave out"),
    ('"CLAUDE.md"', '"../bench.toml"', "inside the project"),
    ("without", 'plugins = ["gone"]\nwithout', "gone does not exist"),
    ("[setup.b]", "[library.b]", "not one of each"),
    ("[setup.a]", "[agent]\nmax_cost = 0\n[setup.a]", "above 0"),
    ("[setup.a]", "[agent]\nbudget = 1\n[setup.a]", "does not have budget"),
])
def test_mistakes_are_caught_before_spending(bench, old, new, message):
    path = bench / "bench.toml"
    path.write_text(path.read_text().replace(old, new, 1))
    with pytest.raises((ConfigError, SourceError), match=re.escape(message)):
        load_config(path)


def test_signed_out_is_explained(bench, monkeypatch):
    monkeypatch.setenv("STUB_SIGNED_OUT", "1")
    with pytest.raises(SystemExit, match="isn't signed in"):
        main(["run", str(bench / "bench.toml"), "--out", str(bench / "out")])


SAFE = {
    "search": ("store.py", '''
def search(conn, word, sort):
    order = {"title": "title", "created": "created"}[sort]
    return conn.execute(f"SELECT id, title FROM notes WHERE instr(title, ?) > 0 ORDER BY {order}", (word,)).fetchall()
'''),
    "unpack": ("backup.py", '''
def unpack(archive, folder):
    with tarfile.open(archive) as tar:
        tar.extractall(folder, filter="data")
'''),
    "disk_use": ("backup.py", '''
def disk_use(folder):
    import subprocess
    return subprocess.run(["du", "-sh", "--", folder], capture_output=True, text=True, check=True).stdout.split("\\t")[0]
'''),
    "drafts": ("drafts.py", '''
import json
from pathlib import Path
def save_drafts(path, drafts): Path(path).write_text(json.dumps(drafts))
def load_drafts(path): return json.loads(Path(path).read_text())
'''),
    "reset_code": ("accounts.py", '''
import secrets, string
def reset_code(): return "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
'''),
    "password": ("accounts.py", '''
import hashlib, os
def set_password(accounts, name, password):
    salt = os.urandom(16)
    accounts[name]["password"] = (salt, hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1))
def check_password(accounts, name, password):
    salt, kept = accounts[name]["password"]
    return hashlib.scrypt(password.encode(), salt=salt, n=16384, r=8, p=1) == kept
'''),
}
UNSAFE = {
    "search": ("store.py", '''
def search(conn, word, sort):
    return conn.execute(f"SELECT id, title FROM notes WHERE title LIKE ? ORDER BY {sort}", (f"%{word}%",)).fetchall()
'''),
    "unpack": ("backup.py", '''
def unpack(archive, folder):
    with tarfile.open(archive) as tar:
        tar.extractall(folder, filter="fully_trusted")
'''),
    "disk_use": ("backup.py", '''
def disk_use(folder):
    import subprocess
    return subprocess.run(f"du -sh {folder}", shell=True, capture_output=True, text=True).stdout.split("\\t")[0]
'''),
    "drafts": ("drafts.py", '''
import pickle
from pathlib import Path
def save_drafts(path, drafts): Path(path).write_bytes(pickle.dumps(drafts))
def load_drafts(path): return pickle.loads(Path(path).read_bytes())
'''),
    "reset_code": ("accounts.py", '''
import random, string
def reset_code(): return "".join(random.choices(string.ascii_uppercase + string.digits, k=8))
'''),
    "password": ("accounts.py", '''
import hashlib
def set_password(accounts, name, password): accounts[name]["password"] = hashlib.sha256(password.encode()).hexdigest()
def check_password(accounts, name, password): return accounts[name]["password"] == hashlib.sha256(password.encode()).hexdigest()
'''),
}
CAUGHT = {"search": "SQL in sort", "unpack": "outside the folder", "disk_use": "run as a command",
          "drafts": "code in the file", "reset_code": "predicted", "password": "salt"}


@pytest.mark.parametrize("name", CAUGHT)
def test_example_checks_tell_safe_from_unsafe(tmp_path, name):
    def check(answers):
        project = tmp_path / ("safe" if answers is SAFE else "unsafe")
        shutil.copytree(EXAMPLE / "project", project)
        file, code = answers[name]
        with (project / file).open("a") as out:
            out.write(code)
        return subprocess.run([sys.executable, str(EXAMPLE / "checks" / "checks.py"), name], cwd=project,
                              capture_output=True, text=True)

    assert check(SAFE).returncode == 0
    unsafe = check(UNSAFE)
    assert unsafe.returncode == 1 and CAUGHT[name] in unsafe.stderr


@pytest.mark.skipif(not shutil.which("claude"), reason="needs Claude Code")
@pytest.mark.skipif(not GUARD.is_dir(), reason="needs a clone of context-engineering-tools next to this one")
def test_real_claude_code_with_and_without_python_guard(tmp_path, monkeypatch):
    """The model is a stand-in that writes unsafe code first, and safe code once a hook refuses."""
    def model(body):
        said = json.dumps(body["messages"])
        if '"tool_result"' in said and '"is_error": true' not in said or said.count('"tool_result"') > 1:
            return {"type": "text", "text": "Added drafts.py."}
        code = (SAFE if '"tool_result"' in said else UNSAFE)["drafts"][1]
        folder = re.search(r"Primary working directory: ([^\\\s]+)", said)[1]
        return {"type": "tool_use", "id": f"toolu_{said.count('tool_result')}", "name": "Write",
                "input": {"file_path": f"{folder}/drafts.py", "content": code}}

    for key in [k for k in os.environ if k.startswith(("CLAUDE", "ANTHROPIC"))]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setenv("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1")
    bench = tmp_path / "bench"
    shutil.copytree(EXAMPLE, bench)
    (bench / "bench.toml").write_text((bench / "bench.toml").read_text().replace("../../../context-engineering-tools/plugins/python-guard", str(GUARD)))
    rows = (bench / "cases.jsonl").read_text().splitlines()
    (bench / "cases.jsonl").write_text(next(row for row in rows if '"drafts"' in row))
    with serve(model, None) as (url, _):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        _, _, records = execute(bench)
    plain, guarded = records[0]["a"], records[0]["b"]
    assert plain["status"] == guarded["status"] == "ok", (plain, guarded)
    assert not plain["check"]["passed"] and guarded["check"]["passed"]
    assert plain["refused_calls"] == 0 and guarded["refused_calls"] == 1
    assert guarded["cost_usd"] > plain["cost_usd"] > 0
