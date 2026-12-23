import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from options_harness.workspace import Workspace, WorkspaceServer
from options_harness.agent.sessions import Sessions
from options_harness.agent.tasks import Worker, Tasks
from options_harness.agent.skills import Skills
from options_harness.agent.builtin import build_registry


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Workspace(str(Path(self.temp.name) / "state.sqlite"))
        self.server = WorkspaceServer(self.workspace)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.sid = self.workspace.dispatch("POST", "/api/sessions", {}, {"title": "<script>unsafe</script>"})["session_id"]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.workspace.close()
        self.temp.cleanup()

    def request(self, path, body=None, token=True, origin=None, host=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + self.server.token
        if body is not None or origin:
            headers["Origin"] = origin or self.server.origin
        if host:
            headers["Host"] = host
        connection.request("POST" if body is not None else "GET", path,
                           json.dumps(body) if body is not None else None, headers)
        result = connection.getresponse()
        data = result.read()
        status, response_headers = result.status, dict(result.getheaders())
        connection.close()
        return status, data, response_headers

    def test_host_token_origin_boundaries_and_static_csp(self):
        self.assertEqual(self.request("/api/status", token=False)[0], 403)
        self.assertEqual(self.request("/api/status", host="evil.test")[0], 403)
        self.assertEqual(self.request("/api/status", origin="https://evil.test")[0], 403)
        self.assertEqual(self.request("/api/sessions", {"title": "bad"}, origin="https://evil.test")[0], 403)
        status, body, headers = self.request("/", token=False)
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertNotIn(self.server.token.encode(), body)
        self.assertNotIn("Access-Control-Allow-Origin", headers)

    def test_bounded_session_and_artifact_reads_and_cross_scope(self):
        store = Sessions(self.workspace.db)
        other = store.create("other")
        artifact, _ = store.artifact(self.sid, "portfolio_stress", {"private": "evidence"})
        store.close()
        status, body, _ = self.request("/api/artifact?session=%s&id=%s" % (other, artifact))
        self.assertEqual(status, 400)
        self.assertNotIn(b"evidence", body)
        status, body, _ = self.request("/api/artifacts?session=" + self.sid)
        self.assertEqual(json.loads(body)["items"][0]["artifact_id"], artifact)
        self.assertEqual(self.request("/api/sessions?limit=51")[0], 400)
        self.assertEqual(self.request("/api/sessions?limit=1&limit=2")[0], 400)
        status, body, _ = self.request("/api/sessions?limit=1")
        self.assertTrue(json.loads(body)["next_before"])

    def test_queue_run_inspect_cancel_and_retry_end_to_end(self):
        body = {"session": self.sid, "prompt": "Synthetic pricing example", "demo": True, "mode": "read"}
        status, data, _ = self.request("/api/tasks", body)
        self.assertEqual(status, 200)
        task = json.loads(data)
        store = Sessions(self.workspace.db)
        skills = Skills()
        result = Worker(store, build_registry(skills), skills).once()
        self.assertEqual(result["status"], "completed")
        status, data, _ = self.request("/api/task?session=%s&id=%s" % (self.sid, task["id"]))
        self.assertEqual(json.loads(data)["runs"][0]["status"], "completed")
        status, data, _ = self.request("/api/tasks", body)
        pending = json.loads(data)
        status, data, _ = self.request("/api/tasks/cancel", {"session": self.sid, "task_id": pending["id"]})
        self.assertEqual(json.loads(data)["state"], "cancelled")
        status, data, _ = self.request("/api/tasks/retry", {"session": self.sid, "task_id": pending["id"]})
        self.assertEqual(json.loads(data)["retry_of"], pending["id"])
        status, data, _ = self.request("/api/status")
        self.assertGreater(json.loads(data)["overview"]["artifacts"], 0)
        store.close()

    def test_cannot_redirect_provider_or_cancel_another_session(self):
        body = {"session": self.sid, "prompt": "test", "demo": True, "mode": "read",
                "provider": {"base_url": "http://evil.test"}}
        self.assertEqual(self.request("/api/tasks", body)[0], 400)
        store = Sessions(self.workspace.db)
        other = store.create("other")
        task = Tasks(store).enqueue("other", {"provider": "demo"}, other)
        self.assertEqual(self.request("/api/tasks/cancel", {"session": self.sid, "task_id": task["id"]})[0], 400)
        self.assertEqual(Tasks(store).get(task["id"])["state"], "queued")
        store.close()

    def test_worker_shutdown_signal_stops_before_claim(self):
        store = Sessions(self.workspace.db)
        task = Tasks(store).enqueue("queued", {"provider": "demo"}, self.sid)
        skills = Skills()
        result = Worker(store, build_registry(skills), skills).once(cancelled=lambda: True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(Tasks(store).get(task["id"])["state"], "queued")
        store.close()
