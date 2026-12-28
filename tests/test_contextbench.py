import json
import sys
from pathlib import Path

import pytest
from fake_api import serve, verdict

from contextbench.cli import main
from contextbench.config import ConfigError, load_config
from contextbench.sources import CommandSource, FolderSource, SourceError
from contextbench.convert import convert_folder, tidy
from contextbench.stats import break_even, compare, cost


@pytest.fixture
def bench(tmp_path, monkeypatch):
    for name, text in (("long", "LONG " * 400), ("short", "SHORT")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "doc.md").write_text(text)
    rows = [{"id": f"case-{i}", "prompt": f"question {i} <b>", "criteria": "be right"} for i in range(6)]
    (tmp_path / "cases.jsonl").write_text("\n".join(map(json.dumps, rows)))
    (tmp_path / "bench.toml").write_text(
        'name="t"\n[library.a]\nname="Long"\npath="long"\n[library.b]\nname="Short"\npath="short"\n'
        '[prices."claude-opus-5-6"]\ninput=4\noutput=20\n')
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    return tmp_path


def by_library(body):
    return ("long answer", "end_turn", 300) if "LONG" in body["system"] else ("short answer", "end_turn", 100)


def prefers(text):
    def judge(body, payload):
        first = payload["first_answer"] == text
        return verdict(5 if first else 2, 2 if first else 5, "first" if first else "second"), "end_turn", 50
    return judge


def execute(bench, monkeypatch, answer, judge):
    with serve(answer, judge) as (url, seen):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        main(["run", str(bench / "bench.toml"), "--out", str(bench / "out")])
    folder = next((bench / "out").iterdir())
    return json.loads((folder / "summary.json").read_text()), (folder / "report.html").read_text(), seen


def test_full_run_finds_the_better_and_cheaper_library(bench, monkeypatch):
    summary, html, seen = execute(bench, monkeypatch, by_library, prefers("short answer"))
    assert summary["wins"] == {"a": 0, "tie": 0, "b": 6}
    assert summary["metrics"]["quality"]["call"] == "b higher"
    assert summary["metrics"]["quality"]["b"] == 5
    assert summary["metrics"]["output_tokens"]["diff"] == -200
    assert summary["metrics"]["input_tokens"]["call"] == "a higher"
    assert "Short gave better answers" in html
    assert "question 0 &lt;b&gt;" in html and "question 0 <b>" not in html
    judged = [body for _, body in seen if "format" in body.get("output_config", {})]
    assert len(judged) == 12
    # The judge must not learn which library, or what context, produced an answer.
    assert not any("Long" in json.dumps(b) or "Short" in json.dumps(b) or "LONG" in json.dumps(b) for b in judged)


def test_judge_that_always_picks_first_yields_ties(bench, monkeypatch):
    summary, _, _ = execute(bench, monkeypatch, by_library, lambda b, p: (verdict(5, 2, "first"), "end_turn", 50))
    assert summary["wins"] == {"a": 0, "tie": 6, "b": 0}
    assert summary["order_flips"] == 6
    assert summary["metrics"]["quality"]["diff"] == 0


def test_failures_are_reported_not_scored(bench, monkeypatch):
    def answer(body):
        question = body["messages"][0]["content"]
        if "LONG" in body["system"]:
            for n, result in {"0": ("too long", "http_400", 0), "1": ("cut", "max_tokens", 9), "2": ("", "refusal", 0)}.items():
                if question.startswith(f"question {n}"):
                    return result
        return by_library(body)

    summary, html, _ = execute(bench, monkeypatch, answer, prefers("short answer"))
    assert summary["failures"] == {"a": {"error": 1, "truncated": 1, "refusal": 1}, "b": {}}
    assert summary["compared"] == 3
    assert summary["metrics"]["quality"]["call"] == "too few cases"
    assert "failed to answer in 3 of 6 runs" in html


def test_judge_failure_does_not_end_the_run(bench, monkeypatch):
    summary, html, _ = execute(bench, monkeypatch, by_library, lambda b, p: ('{"rea', "max_tokens", 50))
    assert summary["judged"] == 0 and summary["judge_failures"] == 6
    assert summary["metrics"]["output_tokens"]["diff"] == -200
    assert "quality is unknown" in html


def test_every_answer_failing_still_writes_a_report(bench, monkeypatch):
    _, html, _ = execute(bench, monkeypatch, lambda b: ("no", "http_400", 0), prefers("x"))
    assert "nothing to compare" in html


def test_plan_only_counts_tokens(bench, monkeypatch, capsys):
    with serve(by_library, prefers("x")) as (url, seen):
        monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
        main(["plan", str(bench / "bench.toml")])
    assert len(seen) == 12 and all("count_tokens" in path for path, _ in seen)
    assert "12 answer calls" in capsys.readouterr().out


def test_command_source_gets_the_prompt(tmp_path):
    code = "import sys; print('context for ' + sys.stdin.read())"
    assert CommandSource("c", [sys.executable, "-c", code], tmp_path).context_for("hi") == "context for hi"
    with pytest.raises(SourceError, match="exited 3"):
        CommandSource("c", [sys.executable, "-c", "raise SystemExit(3)"], tmp_path).context_for("hi")


def test_empty_folder_is_an_error(tmp_path):
    with pytest.raises(SourceError, match="no text files"):
        FolderSource("empty", tmp_path).context_for("hi")


def test_mixed_results_are_not_called():
    pairs = [(str(i), 3, 3 + (1 if i % 2 else -1)) for i in range(10)]
    assert compare(pairs)["call"] == "no clear difference"


def test_bad_case_names_the_line(bench):
    (bench / "cases.jsonl").write_text('{"id": "x", "prompt": "p"}')
    with pytest.raises(ConfigError, match="line 1: missing criteria"):
        load_config(bench / "bench.toml")


OFFICE = Path(__file__).parent.parent / "contextbench" / "examples" / "office"


def test_files_are_uploaded_opened_in_the_sandbox_and_deleted(bench, monkeypatch):
    toml = (bench / "bench.toml").read_text()
    (bench / "bench.toml").write_text(toml.replace('path="long"', 'path="long"\naccess="files"\nsetup_minutes=0'))

    def usage(n):
        return {"input_tokens": n, "output_tokens": 10, "cache_read_input_tokens": 5}

    def answer(body):
        if "tools" not in body:
            return "short answer", "end_turn", 100
        base = {"id": "m", "type": "message", "role": "assistant", "model": body["model"], "stop_sequence": None,
                "container": {"id": "box", "expires_at": "2026-01-01T00:00:00Z"}}
        call = {"type": "server_tool_use", "id": "t", "name": "bash_code_execution", "input": {}}
        if len(body["messages"]) == 1:
            assert body["messages"][0]["content"][1] == {"type": "container_upload", "file_id": "file_doc.md"}
            return base | {"stop_reason": "pause_turn", "usage": usage(100),
                           "content": [{"type": "text", "text": "Let me look."}, call]}
        assert body["container"] == "box" and body["messages"][1]["content"][1]["id"] == "t"
        return base | {"stop_reason": "end_turn", "usage": usage(200), "content": [
            {"type": "bash_code_execution_tool_result", "tool_use_id": "t", "content": {
                "type": "bash_code_execution_result", "stdout": "x", "stderr": "", "return_code": 0, "content": []}},
            {"type": "text", "text": "long answer"}]}

    summary, html, seen = execute(bench, monkeypatch, answer, prefers("long answer"))
    assert summary["failures"] == {"a": {}, "b": {}}
    assert summary["wins"]["a"] == 6  # so "Let me look." was not taken as part of the answer
    assert summary["metrics"]["input_tokens"]["a"] == 310
    assert summary["metrics"]["tool_calls"]["a"] == 1
    paths = [path.split("?")[0] for path, _ in seen]
    assert paths.count("/v1/files") == 1 and paths[-1] == "/v1/files/file_doc.md"


def test_office_files_cannot_silently_go_missing_from_a_prompt(tmp_path):
    (tmp_path / "notes.md").write_text("hi")
    (tmp_path / "plan.docx").write_bytes(b"x")
    with pytest.raises(SourceError, match="plan.docx can't go in a prompt"):
        FolderSource("mixed", tmp_path).context_for("hi")


def test_convert_keeps_text_and_reports_losses(tmp_path):
    results = {r.source: r for r in convert_folder(OFFICE / "original", tmp_path / "md")}
    policy = (tmp_path / "md" / "supplier-policy.docx.md").read_text()
    assert "| Order value | Approver | Turnaround |\n| --- | --- | --- |" in policy
    assert "comments are dropped" in results["supplier-policy.docx"].warnings
    assert any("chart" in w for w in results["orders.xlsx"].warnings)
    assert not any("NaN" in w for w in results["orders.xlsx"].warnings)
    assert "supplier-policy.docx.md" in (tmp_path / "md" / "INDEX.md").read_text()
    with pytest.raises(SourceError, match="not empty"):
        convert_folder(OFFICE / "original", tmp_path / "md")


def test_tidy_leaves_real_headers_alone():
    table = "| A | B |\n| --- | --- |\n| 1 | 2 |\n"
    assert tidy(table) == table


def test_break_even():
    saving = {"call": "a higher", "diff": -12, "interval": (-20, -10)}
    assert break_even({"a": 0, "b": 600}, saving) == {
        "side": "b", "extra": 600, "questions": 50, "range": [30, 60], "call": "a higher"}
    assert break_even({"a": 0, "b": 600}, {**saving, "call": "no clear difference"})["questions"] is None
    assert break_even({"a": 5, "b": 5}, saving) is None


def test_cached_tokens_use_their_own_price():
    record = {"input_tokens": 1_000_000, "cache_write_tokens": 0, "cache_read_tokens": 1_000_000, "output_tokens": 0}
    assert cost(record, {"input": 4, "output": 20, "cache_read": 0.2}) == pytest.approx(0.2)
