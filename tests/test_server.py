import http.client
import json
import threading
import time

import anthropic
import pytest
from fake_api import serve, verdict
from test_contextbench import OFFICE, by_library, prefers

from contextbench.cli import main
from contextbench.server import config_from, make_server


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    server, url = make_server(tmp_path / "data", 0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    def send(method, path, body=None, **headers):
        link = http.client.HTTPConnection("127.0.0.1", port)
        link.request(method, path, None if body is None else json.dumps(body), headers)
        reply = link.getresponse()
        return reply.status, reply.read().decode()

    page = send("GET", "/")[1]
    token = page.split('TOKEN = "')[1].split('"')[0]

    def api(action, body=None, ok=True):
        status, text = send("POST", f"/api/{action}", body or {}, **{"X-Token": token})
        assert (status == 200) is ok, text
        return json.loads(text)

    api.send = send
    yield api
    server.shutdown()
    server.server_close()


@pytest.fixture
def setup(tmp_path):
    for name, text in (("long", "LONG " * 400), ("short", "SHORT")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "doc.md").write_text(text)
    return {
        "library": {"a": {"name": "Long", "path": str(tmp_path / "long"), "access": "prompt", "setup_minutes": 0},
                    "b": {"name": "", "path": str(tmp_path / "short"), "access": "prompt", "setup_minutes": 5}},
        "cases": [{"prompt": f"question {i}", "criteria": "be right"} for i in range(6)] + [{"prompt": "", "criteria": " "}],
        "model": "claude-opus-5-6", "effort": "low", "repeats": 1,
    }


def finish(api):
    for _ in range(200):
        job = api("job")["job"]
        if job["status"] != "running":
            return job
        time.sleep(0.05)
    raise AssertionError("run did not finish")


def test_setup_estimate_run_and_result(app, setup, monkeypatch):
    app("save", {"setup": setup})
    assert app("state")["setup"] == setup
    with serve(by_library, prefers("short answer")) as (url, _):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        found = app("estimate", {"setup": setup})
        assert found["answer_calls"] == 12 and found["tokens"]["a"] > found["tokens"]["b"]
        assert app("start", {"setup": setup})["total"] == 6
        job = finish(app)
    assert job["status"] == "done" and job["done"] == 6 and job["cost"] > 0
    shown = app("result", {"id": job["id"]})
    assert shown["b"] == "short" and shown["wins"] == {"a": 0, "tie": 0, "b": 6}
    assert "short gave better answers" in shown["verdict"]
    assert app("state")["runs"][0]["id"] == job["id"]
    status, report = app.send("GET", f"/report/{job['id']}")
    assert status == 200 and "short gave better answers" in report


def test_stop_starts_no_new_questions(app, setup, monkeypatch):
    setup["cases"] = [{"prompt": f"question {i}", "criteria": "x"} for i in range(40)]

    def slow(body):
        time.sleep(0.05)
        return by_library(body)

    with serve(slow, prefers("short answer")) as (url, _):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        app("start", {"setup": setup})
        assert "already going" in app("start", {"setup": setup}, ok=False)["error"]
        while not app("job")["job"]["done"]:
            time.sleep(0.02)
        app("stop")
        job = finish(app)
    assert job["status"] == "done" and 0 < job["done"] < 40


def test_problems_are_explained(app, setup, tmp_path):
    def error(**change):
        return app("start", {"setup": {**setup, **change}}, ok=False)["error"]

    assert error(cases=[]) == "Add at least one question"
    assert error(cases=[{"prompt": "hi", "criteria": ""}]) == "Question 1: missing criteria"
    gone = {**setup["library"], "a": {"name": "x", "path": str(tmp_path / "gone")}}
    assert "does not exist" in error(library=gone)
    assert app("job")["job"] is None


def test_convert_makes_a_copy_next_to_the_original(app, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "policy.docx").write_bytes((OFFICE / "original" / "supplier-policy.docx").read_bytes())
    assert app("inspect", {"path": str(tmp_path / "docs")})["office"]
    done = app("convert", {"path": str(tmp_path / "docs")})
    assert done["path"] == str(tmp_path / "docs-markdown")
    assert "comments are dropped" in done["files"][0]["warnings"]
    assert "not empty" in app("convert", {"path": str(tmp_path / "docs")}, ok=False)["error"]


def test_other_websites_are_refused(app):
    assert app.send("POST", "/api/browse", {})[0] == 403
    assert app.send("POST", "/api/browse", {}, **{"X-Token": "wrong"})[0] == 403
    assert app.send("GET", "/", Host="evil.example")[0] == 403
    assert app.send("GET", "/report/../../setup.json")[0] == 404
    assert app.send("GET", "/fonts/../index.html")[0] == 404


def test_missing_sign_in_is_explained(app, setup, tmp_path, monkeypatch):
    def none(*args, **kwargs):
        raise TypeError("Could not resolve authentication method")

    monkeypatch.setattr(anthropic.resources.Models, "retrieve", none)
    assert app("account") == {"ok": False, "missing": True}
    assert "no Claude API sign-in" in app("start", {"setup": setup}, ok=False)["error"]
    with pytest.raises(SystemExit, match="no Claude API sign-in"):
        main(["plan", str(OFFICE / "in-prompt.toml")])


def test_whole_setups(app, setup, monkeypatch, tmp_path):
    (tmp_path / "short" / "CLAUDE.md").write_text("x")
    (tmp_path / "plug").mkdir()
    side = {"path": str(tmp_path / "short"), "access": "setup"}
    setup |= {"max_cost": 0.5, "cases": [{"prompt": "do it", "criteria": "", "check": "true"}],
              "library": {"a": {**side, "name": "Bare", "without": " CLAUDE.md, ", "plugins": ""},
                          "b": {**side, "name": "Full", "plugins": str(tmp_path / "plug")}}}
    config = config_from(setup)
    assert config.agent.max_cost == 0.5 and config.cases[0].check == "true"
    assert config.a.without == ("CLAUDE.md",) and config.b.plugins == (tmp_path / "plug",)
    setup["library"]["b"]["access"] = "files"
    assert "Both sides" in app("start", {"setup": setup}, ok=False)["error"]
