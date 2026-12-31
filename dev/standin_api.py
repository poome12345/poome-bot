"""A local stand-in for the model API, so the real Claude Code can be tested without the internet or a plan.

    python dev/standin_api.py <logfile> [port]        listens on 127.0.0.1, port 8972 unless given

It writes one JSON line for each model request and keeps the whole last request in <logfile>.last. The first part
of the address picks how it behaves, for example ANTHROPIC_BASE_URL=http://127.0.0.1:8972/rejected:

    (nothing)   answers, and reports a meter of 47% of the week and 31% of the five hours
    rise        answers, and the weekly meter climbs by 0.3 points a call, the five-hour one by 1.5
    whole       the same climb, but shown in whole points only
    nometer     answers without any meter
    credits     answers, and reports that paid usage credits are in use
    rejected    refuses with 429 because the week is used up
    overloaded  refuses with 529
    badtoken    refuses with 401
    cutoff      the answer stops at the output limit
    hang        never answers
"""

import http.server
import json
import math
import sys
import threading
import time

LOG = sys.argv[1]
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8972
ANSWER = "The base rate and the facts point the same way.\nProbability: 42%"
REFUSALS = {
    "rejected": (429, "rate_limit_error"),
    "overloaded": (529, "overloaded_error"),
    "badtoken": (401, "authentication_error"),
}
served = 0
lock = threading.Lock()


def meter(mode, number):
    if mode in ("nometer", "overloaded", "badtoken"):
        return {}
    week, session = 0.47, 0.31
    if mode in ("rise", "whole"):
        week, session = 0.10 + 0.003 * number, 0.05 + 0.015 * number
        if mode == "whole":
            week, session = math.floor(week * 100) / 100, math.floor(session * 100) / 100
    status = "rejected" if mode in ("rejected", "credits") else "allowed"
    if status == "rejected":
        week = 1.0
    now = int(time.time())
    prefix = "anthropic-ratelimit-unified"
    return {
        f"{prefix}-status": status,
        f"{prefix}-5h-status": "allowed",
        f"{prefix}-5h-utilization": f"{session:.4g}",
        f"{prefix}-5h-reset": str(now + 3 * 3600),
        f"{prefix}-7d-status": status,
        f"{prefix}-7d-utilization": f"{week:.4g}",
        f"{prefix}-7d-reset": str(now + 4 * 86400),
        f"{prefix}-representative-claim": "seven_day" if status == "rejected" else "five_hour",
        f"{prefix}-reset": str(now + (4 * 86400 if status == "rejected" else 3 * 3600)),
        f"{prefix}-overage-status": "allowed" if mode == "credits" else "rejected",
        **({} if mode == "credits" else {f"{prefix}-overage-disabled-reason": "org_level_disabled"}),
    }


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, headers=(), kind="application/json"):
        self.send_response(status)
        self.send_header("content-type", kind)
        for name, value in dict(headers).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.reply(200, b"{}")

    def do_POST(self):
        global served
        raw = self.rfile.read(int(self.headers.get("content-length", 0)) or 0)
        try:
            request = json.loads(raw)
        except ValueError:
            request = {}
        if "/messages" not in self.path or "count_tokens" in self.path:
            return self.reply(200, b'{"input_tokens":1}')
        mode = self.path.strip("/").split("/")[0]
        with lock:
            number, served = served, served + 1
            self.record(request, mode)
        if mode == "hang":
            time.sleep(600)
        if mode in REFUSALS:
            status, kind = REFUSALS[mode]
            body = {"type": "error", "error": {"type": kind, "message": "refused by the stand-in"}}
            return self.reply(status, json.dumps(body).encode(), meter(mode, number))
        stop = "max_tokens" if mode == "cutoff" else "end_turn"
        message = {"id": f"msg_{number}", "type": "message", "role": "assistant", "model": request.get("model")}
        if not request.get("stream"):
            body = {
                **message,
                "content": [{"type": "text", "text": ANSWER}],
                "stop_reason": stop,
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 5},
            }
            return self.reply(200, json.dumps(body).encode(), meter(mode, number))
        start = {
            **message,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": {"input_tokens": 10, "output_tokens": 1},
        }
        events = [
            {"type": "message_start", "message": start},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": ANSWER}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {"output_tokens": 5}},
            {"type": "message_stop"},
        ]
        body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)
        self.reply(200, body.encode(), meter(mode, number), "text/event-stream")

    def record(self, request, mode):
        headers = {name.lower(): value for name, value in self.headers.items()}
        bearer = headers.pop("authorization", "")
        row = {
            "mode": mode,
            "model": request.get("model"),
            "system_chars": len(json.dumps(request.get("system") or "")),
            "tools": len(request.get("tools") or []),
            "message_chars": len(json.dumps(request.get("messages") or [])),
            "max_tokens": request.get("max_tokens"),
            "effort": (request.get("output_config") or {}).get("effort"),
            "signed_in_with": "token" if bearer.startswith("Bearer ") else "nothing",
            "headers": headers,
        }
        with open(LOG, "a", encoding="utf-8") as log:
            log.write(json.dumps(row) + "\n")
        with open(f"{LOG}.last", "w", encoding="utf-8") as last:
            json.dump(request, last, indent=1)


if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
