"""Bonsai ownership and stream boundaries, without loading model weights."""
import http.server
import json
from pathlib import Path
import socket
import sys
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "session"))
import kilix_avatar_bonsai as bonsai
import kilix_avatar_session as session


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.path = self.path
        prompt = self.server.payload["messages"][-1]["content"]
        if prompt == "stall":
            self.server.waiting.set()
            self.connection.settimeout(3)
            try:
                if self.connection.recv(1) == b"":
                    self.server.disconnected.set()
            except OSError:
                pass
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        if prompt == "oversized":
            self.wfile.write(b"data: " + b"x" * 65537 + b"\n")
            return
        def event(delta, finish=None):
            self.wfile.write(b"data: " + json.dumps({"choices": [
                {"delta": delta, "finish_reason": finish}]}).encode() + b"\n\n")
        event({"reasoning_content": "private reasoning"})
        event({"content": "Hello, 猫."})
        if prompt == "truncated":
            return
        event({}, "length" if prompt == "length" else "stop")
        self.wfile.write(b"data: [DONE]\n\n")


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.waiting = threading.Event()
        self.server.disconnected = threading.Event()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.runtime = mock.Mock()
        self.runtime.start.return_value = f"http://127.0.0.1:{self.server.server_port}"
        with mock.patch.object(session, "BonsaiRuntime", return_value=self.runtime):
            self.backend = session.LocalBonsai()

    def tearDown(self):
        self.backend.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def stream(self, prompt, request=None):
        return self.backend.stream("bonsai-8b", [{"role": "user", "content": prompt}], request or session.Request())

    def test_complete_unicode_content_and_exact_model(self):
        self.assertEqual(self.backend.models(session.Request()), ["bonsai-8b"])
        self.assertEqual("".join(self.stream("hello")), "Hello, 猫.")
        self.assertEqual(self.server.path, "/v1/chat/completions")
        self.assertEqual(self.server.payload["model"], "bonsai-8b")
        with self.assertRaises(session.SessionError):
            list(self.backend.stream("unrequested", [], session.Request()))

    def test_incomplete_or_oversized_reply_is_not_accepted(self):
        for prompt in ("length", "truncated", "oversized"):
            with self.subTest(prompt=prompt), self.assertRaises(session.SessionError):
                list(self.stream(prompt))

    def test_cancel_during_response_headers_closes_transport(self):
        request = session.Request()
        finished = threading.Event()
        def read():
            try:
                list(self.stream("stall", request))
            except (OSError, session.Cancelled):
                pass
            finally:
                finished.set()
        worker = threading.Thread(target=read, daemon=True)
        worker.start()
        self.assertTrue(self.server.waiting.wait(2))
        request.cancel()
        self.assertTrue(finished.wait(1))
        self.assertTrue(self.server.disconnected.wait(1))
        worker.join(timeout=1)


class RuntimeTests(unittest.TestCase):
    def modules(self, server):
        models = SimpleNamespace(resolve_runnable=mock.Mock(return_value="/model.gguf"),
            binary=mock.Mock(return_value="/llama-server"), physical_cores=lambda: 6)
        return models, SimpleNamespace(ChatServer=mock.Mock(return_value=server))

    def test_resident_reuse_and_child_cleanup(self):
        server = mock.Mock(base_url="http://127.0.0.1:9999")
        server.process.poll.return_value = None
        server.start.side_effect = lambda on_progress: on_progress("loading")
        models, module = self.modules(server)
        runtime = bonsai.BonsaiRuntime()
        with mock.patch.object(bonsai, "installation", return_value=(models, module)):
            self.assertEqual(runtime.start(session.Request()), server.base_url)
            self.assertEqual(runtime.start(session.Request()), server.base_url)
            server.start.assert_called_once()
            models.resolve_runnable.assert_called_once_with("bonsai-8b")
            self.assertEqual(module.ChatServer.call_args.kwargs["threads"], 5)
            directory = Path(runtime.directory.name)
            runtime.close()
            runtime.close()
            server.stop.assert_called_once()
            self.assertFalse(directory.exists())

    def test_cancel_during_load_stops_only_owned_child(self):
        server = mock.Mock()
        request = session.Request()
        def start(on_progress):
            request.cancel()
            on_progress("loading")
        server.start.side_effect = start
        runtime = bonsai.BonsaiRuntime()
        with mock.patch.object(bonsai, "installation", return_value=self.modules(server)):
            with self.assertRaises(session.Cancelled):
                runtime.start(request)
        server.stop.assert_called_once()
        self.assertIsNone(runtime.server)
        runtime.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
