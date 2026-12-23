"""Single-user loopback workspace and bounded operator API."""

import json
import secrets
import sqlite3
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .agent.builtin import build_registry
from .agent.memory import Memory
from .agent.operations import overview
from .agent.providers import configured_model
from .agent.sessions import Sessions, RunBusy, now
from .agent.skills import Skills
from .agent.tasks import Tasks, Worker
from .agent.tools import loads, validate, object_schema


def integer(query, key, default, maximum):
    value = int(query.get(key, default))
    if not 0 <= value <= maximum:
        raise ValueError("Invalid pagination")
    return value


class Workspace:
    def __init__(self, db, provider=None):
        if str(db) == ":memory:":
            raise ValueError("Workspace requires a persistent database")
        self.db = str(Path(db).resolve())
        if provider is not None:
            if not isinstance(provider, dict) or set(provider) != {"provider", "model", "base_url"}:
                raise ValueError("Invalid workspace provider configuration")
            configured_model(provider["provider"], provider["model"], provider["base_url"], from_env=False)
        self.provider = provider
        self.stop = threading.Event()
        self.worker_thread = None
        self.worker_state = {"enabled": False, "status": "not_started", "updated_at": now()}
        sessions = Sessions(self.db)
        sessions.close()

    def worker_loop(self):
        sessions = Sessions(self.db)
        skills = Skills()
        worker = Worker(sessions, build_registry(skills), skills)
        try:
            while not self.stop.is_set():
                self.worker_state = {"enabled": True, "status": "checking_or_running", "updated_at": now()}
                result = worker.once(cancelled=self.stop.is_set)
                self.worker_state = {"enabled": True, "status": result["status"],
                                     "task_id": result.get("task_id"), "updated_at": now()}
                if result["status"] in ("idle", "busy", "cancelled"):
                    self.stop.wait(1)
        except Exception:
            self.worker_state = {"enabled": False, "status": "failed", "updated_at": now()}
        finally:
            sessions.close()
            if self.worker_state["status"] != "failed":
                self.worker_state = {"enabled": False, "status": "stopped", "updated_at": now()}

    def start_worker(self):
        if self.worker_thread:
            raise ValueError("Worker already started")
        self.worker_thread = threading.Thread(target=self.worker_loop, name="harness-worker", daemon=True)
        self.worker_thread.start()

    def close(self):
        self.stop.set()
        if self.worker_thread:
            self.worker_thread.join(timeout=190)

    def dispatch(self, method, path, query, body=None):
        sessions = Sessions(self.db)
        try:
            if method == "GET":
                return self.read(sessions, path, query)
            if method != "POST" or not isinstance(body, dict):
                raise ValueError("Unsupported request")
            return self.write(sessions, path, body)
        finally:
            sessions.close()

    def read(self, sessions, path, query):
        db = sessions.db
        if path == "/api/status":
            return {"overview": overview(sessions), "worker": self.worker_state,
                    "configured_provider": self.provider, "api_version": 1}
        limit = integer(query, "limit", 20, 50)
        if limit < 1:
            raise ValueError("Page size must be positive")
        before = integer(query, "before", 2**63 - 1, 2**63 - 1)
        sid = query.get("session")
        if path == "/api/sessions":
            rows = db.execute("SELECT rowid AS cursor,id,title,created_at FROM sessions "
                              "WHERE rowid<? ORDER BY rowid DESC LIMIT ?", (before, limit + 1)).fetchall()
            return self.page(rows, limit)
        sessions.require(sid)
        if path == "/api/turns":
            rows = db.execute("SELECT rowid AS cursor,id,status,created_at FROM turns "
                              "WHERE session_id=? AND rowid<? ORDER BY rowid DESC LIMIT ?",
                              (sid, before, limit + 1)).fetchall()
            return self.page(rows, limit)
        if path == "/api/turn":
            row = db.execute("SELECT messages,metadata,status FROM turns WHERE session_id=? AND id=?",
                             (sid, query.get("id"))).fetchone()
            if row is None:
                raise ValueError("Turn not found in this session")
            offset = integer(query, "offset", 0, 100_000_000)
            text = row["messages"]
            return {"status": row["status"], "metadata": json.loads(row["metadata"]),
                    "text": text[offset:offset + 12000], "total_characters": len(text),
                    "next_offset": offset + 12000 if offset + 12000 < len(text) else None}
        if path == "/api/events":
            rows = db.execute("SELECT id AS cursor,at,kind,data FROM agent_events WHERE session_id=? "
                              "AND id<? ORDER BY id DESC LIMIT ?", (sid, before, limit + 1)).fetchall()
            # Return trace metadata without injecting arbitrary tool arguments into overview pages.
            page = self.page(rows, limit)
            for item in page["items"]:
                data = json.loads(item.pop("data"))
                item["data"] = {k: v for k, v in data.items() if k in (
                    "name", "ok", "error", "artifact_id", "step", "status", "tool_calls", "usage",
                    "context_size", "omitted_history_turns", "compacted_tool_results", "retained_evidence_references")}
            return page
        if path == "/api/artifacts":
            return sessions.list_artifacts(sid, query.get("tool") or None, query.get("cursor") or None, limit)
        if path == "/api/artifact":
            return sessions.read_artifact(sid, query.get("id"), integer(query, "offset", 0, 100_000_000), 12000)
        if path == "/api/tasks":
            rows = db.execute("SELECT rowid AS cursor,id,state,created_at,updated_at,next_run_at,run_count,"
                              "max_runs,cancel_requested FROM tasks WHERE session_id=? AND rowid<? "
                              "ORDER BY rowid DESC LIMIT ?", (sid, before, limit + 1)).fetchall()
            return self.page(rows, limit)
        if path == "/api/task":
            return Tasks(sessions).inspect(query.get("id"), sid)
        if path == "/api/memory":
            return {"items": Memory(sessions).search(sid, query.get("query", ""), limit=limit)}
        if path == "/api/alerts":
            rows = db.execute("SELECT id AS cursor,at,rule,status,previous_status,snapshot_id,report_id "
                              "FROM risk_alerts WHERE session_id=? AND id<? ORDER BY id DESC LIMIT ?",
                              (sid, before, limit + 1)).fetchall()
            return self.page(rows, limit)
        raise ValueError("Unknown workspace endpoint")

    @staticmethod
    def page(rows, limit):
        items = [dict(row) for row in rows[:limit]]
        return {"items": items, "next_before": items[-1]["cursor"] if len(rows) > limit else None}

    def write(self, sessions, path, body):
        text = {"type": "string", "minLength": 1, "maxLength": 64}
        if path == "/api/sessions":
            validate(body, object_schema({"title": {"type": "string", "minLength": 1, "maxLength": 160}}, ["title"]))
            with sessions.lock():
                return {"session_id": sessions.create(body["title"])}
        if path == "/api/tasks":
            validate(body, object_schema({
                "session": text, "prompt": {"type": "string", "minLength": 1, "maxLength": 16000},
                "demo": {"type": "boolean"}, "mode": {"type": "string", "enum": ["read", "paper"]},
                "max_runs": {"type": "integer", "minimum": 1, "maximum": 100},
                "interval_seconds": {"type": "integer", "minimum": 60, "maximum": 86400},
            }, ["session", "prompt", "demo", "mode"]))
            provider = {"provider": "demo"} if body["demo"] else self.provider
            if provider is None:
                raise ValueError("Configure a model provider when starting the workspace, or select demo")
            return Tasks(sessions).enqueue(body["prompt"], provider, body["session"], body["mode"],
                                           max_runs=body.get("max_runs", 1),
                                           interval_seconds=body.get("interval_seconds"))
        if path in ("/api/tasks/cancel", "/api/tasks/retry"):
            validate(body, object_schema({"session": text, "task_id": text}, ["session", "task_id"]))
            tasks = Tasks(sessions)
            tasks.get(body["task_id"], body["session"])
            return (tasks.cancel if path.endswith("/cancel") else tasks.retry)(body["task_id"])
        raise ValueError("Unknown workspace endpoint")


class WorkspaceServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, workspace, port=0):
        super().__init__(("127.0.0.1", port), WorkspaceHandler)
        self.workspace = workspace
        self.token = secrets.token_urlsafe(32)
        self.origin = "http://127.0.0.1:%d" % self.server_port

    def handle_error(self, request, client_address):
        pass


class WorkspaceHandler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, *args):
        pass

    def reply(self, status, body, kind="application/json"):
        data = body.encode() if isinstance(body, str) else json.dumps(body, allow_nan=False).encode()
        if len(data) > 2_000_000:
            status, data, kind = 413, b'{"error":"response_too_large"}', "application/json"
        self.send_response(status)
        for key, value in {
            "Content-Type": kind, "Content-Length": str(len(data)), "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                                       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'",
        }.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self):
        if self.headers.get("Host") != self.server.origin.removeprefix("http://"):
            return self.reply(403, {"error": "invalid_host"})
        parsed = urlsplit(self.path)
        static = {"/": ("index.html", "text/html; charset=utf-8"),
                  "/app.js": ("app.js", "text/javascript; charset=utf-8"),
                  "/style.css": ("style.css", "text/css; charset=utf-8")}
        if self.command == "GET" and parsed.path in static:
            name, kind = static[parsed.path]
            return self.reply(200, (Path(__file__).parent / "workspace_ui" / name).read_text(), kind)
        origin = self.headers.get("Origin")
        if ((origin is not None and origin != self.server.origin) or
                (self.command == "POST" and origin != self.server.origin) or
                not secrets.compare_digest(self.headers.get("Authorization", ""), "Bearer " + self.server.token)):
            return self.reply(403, {"error": "workspace_access_denied"})
        try:
            values = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=10)
            if any(len(value) != 1 for value in values.values()):
                raise ValueError("Duplicate query fields")
            query = {key: value[0] for key, value in values.items()}
            body = None
            if self.command == "POST":
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 32000 or self.headers.get("Content-Type") != "application/json" \
                        or self.headers.get("Transfer-Encoding"):
                    raise ValueError("Invalid body")
                body = loads(self.rfile.read(length).decode())
            result = self.server.workspace.dispatch(self.command, parsed.path, query, body)
        except RunBusy:
            return self.reply(409, {"error": "writer_busy"})
        except sqlite3.OperationalError:
            return self.reply(503, {"error": "database_unavailable"})
        except (ValueError, TypeError, KeyError, UnicodeError):
            return self.reply(400, {"error": "invalid_request"})
        except Exception:
            return self.reply(500, {"error": "workspace_error"})
        return self.reply(200, result)

    do_GET = handle_request
    do_POST = handle_request


def serve(db, provider=None, port=0, worker=False, open_browser=True):
    workspace = Workspace(db, provider)
    server = WorkspaceServer(workspace, port)
    if worker:
        workspace.start_worker()
    url = server.origin + "/#token=" + server.token
    print("Workspace: " + url, flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        workspace.close()
    return 0
