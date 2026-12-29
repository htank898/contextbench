"""A local HTTP stand-in for the Claude API, so tests exercise the real SDK for free."""

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


@contextmanager
def serve(answer, judge):
    """answer(body) and judge(body, payload) return (text, stop_reason, output_tokens).

    answer may instead return a whole response body. Streamed requests, which Claude Code makes, get the
    same content as events."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["content-length"]))
            if self.path.startswith("/v1/files"):
                seen.append((self.path, raw))
                name = raw.split(b'filename="')[1].split(b'"')[0].decode()
                return self.reply(200, {"id": f"file_{name}", "type": "file", "filename": name, "size_bytes": len(raw),
                                        "mime_type": "text/plain", "created_at": "2026-01-01T00:00:00Z"})
            body = json.loads(raw)
            seen.append((self.path, body))
            if body.get("stream"):
                return self.stream(body, answer(body))
            size = len(json.dumps([body.get("system"), body["messages"]])) // 4
            if "count_tokens" in self.path:
                return self.reply(200, {"input_tokens": size})
            if "format" in body.get("output_config", {}):
                text, stop, output = judge(body, json.loads(body["messages"][0]["content"]))
            else:
                result = answer(body)
                if isinstance(result, dict):  # a full response body
                    return self.reply(200, result)
                text, stop, output = result
            if stop == "http_400":
                return self.reply(400, {"type": "error", "error": {"type": "invalid_request_error", "message": text}})
            self.reply(200, {
                "id": "msg_test", "type": "message", "role": "assistant", "model": body["model"],
                "content": [{"type": "text", "text": text}] if text else [],
                "stop_reason": stop, "stop_sequence": None,
                "usage": {"input_tokens": size, "output_tokens": output},
            })

        def stream(self, body, content):
            """content is one content block: text, or a tool to use."""
            tool = content["type"] == "tool_use"
            start = {**content, "input": {}} if tool else {"type": "text", "text": ""}
            delta = ({"type": "input_json_delta", "partial_json": json.dumps(content["input"])} if tool
                     else {"type": "text_delta", "text": content["text"]})
            usage = {"input_tokens": 100, "cache_creation_input_tokens": 1000, "cache_read_input_tokens": 2000, "output_tokens": 1}
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for kind, data in (
                ("message_start", {"message": {"id": "msg_test", "type": "message", "role": "assistant", "model": body["model"],
                                               "content": [], "stop_reason": None, "stop_sequence": None, "usage": usage}}),
                ("content_block_start", {"index": 0, "content_block": start}),
                ("content_block_delta", {"index": 0, "delta": delta}),
                ("content_block_stop", {"index": 0}),
                ("message_delta", {"delta": {"stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None},
                                   "usage": {"output_tokens": 50}}),
                ("message_stop", {}),
            ):
                self.wfile.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **data})}\n\n".encode())

        def do_HEAD(self):
            self.send_response(200)
            self.end_headers()

        def do_GET(self):  # a model lookup, which contextbench uses to check the sign-in
            self.reply(200, {"id": self.path.split("/")[-1], "type": "model", "display_name": "Test",
                             "created_at": "2026-01-01T00:00:00Z"})

        def do_DELETE(self):
            seen.append((self.path, None))
            self.reply(200, {"id": self.path.split("/")[-1].split("?")[0], "type": "file_deleted"})

        def reply(self, status, data):
            raw = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", seen
    finally:
        server.shutdown()


def verdict(first, second, better, reason="test"):
    def scores(n):
        return {"correctness": n, "completeness": n, "clarity": n}
    return json.dumps({"reason": reason, "first": scores(first), "second": scores(second), "better": better})
