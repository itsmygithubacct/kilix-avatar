#!/usr/bin/env python3
"""Opt-in tests against the actual Kilix managed client, with an isolated UNIX server."""
from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import socket
import socketserver
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from test_session import session

if os.environ.get("KVA_OLLAMA_PACKAGE"):
    sys.path.insert(0, os.environ["KVA_OLLAMA_PACKAGE"])
try:
    from kilix_ollama.client import OllamaClient
    from kilix_ollama.paths import RuntimePaths
    from kilix_ollama.adapter import CANDIDATE_VERSION, Compatibility
except ImportError:
    OllamaClient = None


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.respond()

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        self.respond()

    def respond(self):
        self.server.routes.append(self.path)
        if self.path == self.server.stall:
            self.server.waiting.set()
            self.connection.settimeout(2)
            try:
                if self.connection.recv(1) == b"":
                    self.server.disconnected.set()
            except OSError:
                pass
            return
        values = {
            "/api/version": {"version": CANDIDATE_VERSION},
            "/api/tags": {"models": [{"name": "test:local", "size": 123, "digest": "a" * 64}]},
            "/api/chat": {"model": "test:local", "message": {"role": "assistant", "content": "Answer"},
                          "done": True, "done_reason": self.server.finish_reason},
        }
        body = json.dumps(values[self.path]).encode() + b"\n"
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson" if self.path == "/api/chat" else "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipIf(OllamaClient is None, "Supply KVA_OLLAMA_PACKAGE or install kilix_ollama")
class ManagedTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="m-", dir=os.environ.get("KVA_VOICE_TEST_ROOT"))
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.paths = RuntimePaths.from_environment({"XDG_RUNTIME_DIR": str(root), "HOME": str(root)})
        self.paths.runtime_dir.mkdir(mode=0o700)
        self.server = Server(str(self.paths.mediation_socket), Handler)
        self.paths.mediation_socket.chmod(0o600)
        self.server.stall = ""
        self.server.finish_reason = "stop"
        self.server.routes = []
        self.server.waiting = threading.Event()
        self.server.disconnected = threading.Event()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close_server)
        self.backend = object.__new__(session.ManagedOllama)
        self.backend.client_type, self.backend.paths = OllamaClient, self.paths

    def close_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_cancellation_while_waiting_for_response_headers(self):
        self.server.stall = "/api/tags"
        request = session.Request()
        errors = []
        finished = threading.Event()

        def run():
            try:
                self.backend.models(request)
            except Exception as error:
                errors.append(error)
            finally:
                finished.set()

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        self.assertTrue(self.server.waiting.wait(2))
        started = time.monotonic()
        request.cancel()
        self.assertTrue(finished.wait(0.5))
        self.assertTrue(self.server.disconnected.wait(0.5))
        self.assertLess(time.monotonic() - started, 0.5)
        worker.join(timeout=1)
        self.assertTrue(errors)

    def test_parent_candidate_admission_remains_closed(self):
        request = session.Request()
        self.assertEqual(self.backend.models(request), ["test:local"])
        with self.assertRaisesRegex(session.SessionError, "read-only"):
            self.backend.prepare_chat(request)
        with self.assertRaisesRegex(Exception, "not release-qualified"):
            list(self.backend.stream("test:local", [{"role": "user", "content": "hello"}], request))
        self.assertNotIn("/api/chat", self.server.routes)

    def test_discovery_does_not_announce_ready_for_unadmitted_runtime(self):
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        parent.settimeout(2)
        controller = session.Session(child, self.backend, "test:local", session.History(None))
        worker = threading.Thread(target=controller.run, daemon=True)
        worker.start()
        try:
            events = []
            while True:
                event = session.unpack(parent.recv(session.MAX_PACKET + 17))
                events.append(event)
                if event[0] == session.ERROR:
                    break
            self.assertIn(session.MODELS, [e[0] for e in events])
            self.assertNotIn(session.READY, [e[0] for e in events])
            self.assertNotIn("/api/chat", self.server.routes)
        finally:
            parent.send(session.packet(session.SHUTDOWN, 1))
            worker.join(timeout=3)
            parent.close()
        self.assertFalse(worker.is_alive())

    def test_callback_bridge_under_explicit_mock_qualified_policy(self):
        # This is a synthetic future-eligible profile, never a waiver applied
        # to an installed runtime or an assertion of actual release admission.
        compatibility = Compatibility(CANDIDATE_VERSION, "test-fixture", ("/api/chat", "/api/tags"), True, "fixture")
        with mock.patch("kilix_ollama.client.compatibility_for_version", return_value=compatibility):
            request = session.Request()
            self.assertEqual(list(self.backend.stream("test:local", [{"role": "user", "content": "hello"}], request)), ["Answer"])
            self.assertFalse(request.stopped.is_set(), "Successful completion was mistaken for cancellation")

    def test_terminal_failures_reach_controller_without_history_commit(self):
        # The real managed client decodes final metadata on a private UNIX
        # fixture. Eligibility is mocked only here; product admission is intact.
        compatibility = Compatibility(CANDIDATE_VERSION, "test-fixture", ("/api/chat", "/api/tags"), True, "fixture")
        for reason in ("length", "unexpected", 1):
            with self.subTest(reason=reason):
                self.server.finish_reason = reason
                parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                history = session.History(None)
                controller = session.Session(child, self.backend, "test:local", history)
                controller.turn = 1
                try:
                    with mock.patch("kilix_ollama.client.compatibility_for_version", return_value=compatibility), \
                            mock.patch.object(controller, "send") as send:
                        controller.generate(1, "hello", controller.request)
                    events = [call.args[0] for call in send.call_args_list]
                    self.assertEqual(events[-1], session.ERROR)
                    self.assertNotIn(session.DONE, events)
                    if reason == "length":
                        self.assertIn("token limit", send.call_args_list[-1].args[2])
                    self.assertEqual(history.messages, [])
                    self.assertFalse(controller.request.stopped.is_set())
                finally:
                    controller.speech.close()
                    history.close()
                    parent.close()
                    child.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
