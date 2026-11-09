#!/usr/bin/env python3
"""Isolated controller tests. No installed model, voice service or user state."""
from __future__ import annotations

import contextlib
import http.server
import importlib.util
import json
import os
from pathlib import Path
import pty
import fcntl
import re
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import termios
from types import SimpleNamespace
from types import ModuleType
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1]
HELPER = Path(os.environ.get("KVA_CHAT_SESSION", str(SOURCE / "session/kilix_avatar_session.py")))
sys.path.insert(0, str(HELPER.parent))
import kilix_avatar_models as avatar_models
spec = importlib.util.spec_from_file_location("avatar_session", HELPER)
session = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(session)


class FakeServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests = []
        self.stalled = threading.Event()
        self.disconnected = threading.Event()
        self.release = threading.Event()
        self.models = ["test:local", "second:local", "remote:cloud"]
        self.stall_discovery = False


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.server.stall_discovery:
            self.server.stalled.set()
            self.connection.settimeout(3)
            try:
                if self.connection.recv(1) == b"":
                    self.server.disconnected.set()
            except OSError:
                pass
            return
        body = json.dumps({"models": [{"name": name} for name in self.server.models]}).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(body)
        prompt = body["messages"][-1]["content"]
        self.send_response(500 if prompt == "http-error" else 200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if prompt == "http-error":
            return
        if prompt == "stall":
            self.wfile.flush()
            self.server.stalled.set()
            self.connection.settimeout(3)
            try:
                if self.connection.recv(1) == b"":
                    self.server.disconnected.set()
            except (TimeoutError, OSError):
                pass
            return
        if prompt == "broken":
            self.wfile.write(b'{invalid JSON}\n')
            return
        if prompt == "cut-off":
            self.wfile.write(b'{"message":{"content":"partial"}}\n')
            return
        if prompt.startswith("finish:"):
            self.wfile.write(b'{"message":{"content":"Partial "},"done":false}\n')
            self.wfile.write(json.dumps({"message": {"content": "answer"}, "done": True,
                                        "done_reason": json.loads(prompt[7:])}).encode() + b"\n")
            return
        if prompt == "oversized":
            self.wfile.write(b'{"message":{"content":"' + b'x' * 17000 + b'"},"done":true}\n')
            return
        if prompt == "unicode":
            chunks = ["<thi", "nk>private", "</th", "ink>", "Caf", "é — ", "猫.", "\x1b[", "31m Red", "\x1b[0m"]
        elif prompt == "remember":
            chunks = ["Earlier: ", body["messages"][-3]["content"] if len(body["messages"]) >= 4 else "nothing"]
        elif prompt == "flood":
            chunks = ["x"] * 2048
        elif prompt == "large":
            chunks = ["x" * 1024] * 15
        else:
            chunks = ["Hello", " from ", "Kilix."]
        try:
            for chunk in chunks:
                self.wfile.write(json.dumps({"message": {"content": chunk, "thinking": "hidden"}, "done": False}).encode() + b"\n")
                self.wfile.flush()
            self.wfile.write(b'{"message":{"content":""},"done":true}\n')
        except (BrokenPipeError, ConnectionResetError):
            pass


class PullServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *, complete_on_attempt=None):
        super().__init__(("127.0.0.1", 0), PullHandler)
        self.started = threading.Event()
        self.second_started = threading.Event()
        self.disconnected = threading.Event()
        self.complete_on_attempt = complete_on_attempt
        self.attempts = 0
        self.installed = False
        self.state_lock = threading.Lock()


class PullHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        with self.server.state_lock:
            installed = self.server.installed
        if installed:
            name = session.DEFAULT_MODEL
            evaluated = avatar_models.EVALUATED[name]
            body = json.dumps({"models": [{"name": name, "digest": evaluated["digest"],
                                           "size": evaluated["model_bytes"]}]}).encode()
        else:
            body = b'{"models":[]}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        with self.server.state_lock:
            self.server.attempts += 1
            attempt = self.server.attempts
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if attempt == self.server.complete_on_attempt:
            with self.server.state_lock:
                self.server.installed = True
            self.wfile.write(b'{"status":"success"}\n')
            self.wfile.flush()
            self.server.second_started.set()
            return
        self.wfile.write(b'{"status":"downloading","total":100,"completed":1}\n')
        self.wfile.flush()
        self.server.started.set()
        self.connection.settimeout(10)
        try:
            while self.connection.recv(1):
                pass
        except OSError:
            pass
        self.server.disconnected.set()


class Helper:
    def __init__(self, endpoint, extra=(), env=None, *, voice=False):
        self.parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.parent.settimeout(4)
        self.process = subprocess.Popen([sys.executable, "-B", str(HELPER), "--fd", str(child.fileno()),
                                         *(["--ollama", endpoint] if endpoint else []),
                                         *([] if voice else ["--no-voice"]), *extra], pass_fds=(child.fileno(),),
                                        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        env=env)
        child.close()
        self.turn = 0
        self.events = []
        self.stdout = b""
        self.stderr = b""

    def send(self, kind, text=""):
        self.turn += 1
        self.parent.send(session.packet(kind, self.turn, text))
        return self.turn

    def until(self, kind, turn=None):
        target = self.turn if turn is None else turn
        seen = []
        while True:
            raw = self.parent.recv(session.MAX_PACKET + 17)
            if not raw:
                raise AssertionError("Helper disconnected")
            event = session.unpack(raw)
            self.events.append(event)
            seen.append(event)
            if event[0] == kind and event[1] == target:
                return seen
            if event[0] == session.ERROR and kind != session.ERROR:
                raise AssertionError(event)

    def close(self):
        with contextlib.suppress(OSError):
            self.send(session.SHUTDOWN)
        self.parent.close()
        try:
            self.stdout, self.stderr = self.process.communicate(timeout=4)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.stdout, self.stderr = self.process.communicate()
            raise AssertionError("Helper did not exit promptly")


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = FakeServer()
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.endpoint = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def helper(self, extra=(), env=None):
        helper = Helper(self.endpoint, extra, env)
        self.addCleanup(helper.close)
        helper.until(session.READY)
        return helper

    def answer(self, helper, prompt):
        helper.send(session.SUBMIT, prompt)
        events = helper.until(session.DONE)
        return "".join(e[2] for e in events if e[0] == session.DELTA)

    def test_stream_unicode_reasoning_and_terminal_controls(self):
        helper = self.helper()
        self.assertEqual(self.answer(helper, "unicode"), "Café — 猫. Red")
        self.assertFalse(self.server.requests[-1]["think"])

    def test_default_sized_model_uses_cpu_without_changing_explicit_models(self):
        backend = session.LocalOllama(self.endpoint, cpu_default=True)
        messages = [{"role": "user", "content": "hello"}]
        self.assertTrue("".join(backend.stream(session.DEFAULT_MODEL, messages, session.Request())))
        self.assertEqual(self.server.requests[-1]["options"]["num_gpu"], 0)
        self.assertTrue("".join(backend.stream("test:local", messages, session.Request())))
        self.assertNotIn("num_gpu", self.server.requests[-1]["options"])
        explicit = session.LocalOllama(self.endpoint)
        self.assertTrue("".join(explicit.stream(session.DEFAULT_MODEL, messages, session.Request())))
        self.assertNotIn("num_gpu", self.server.requests[-1]["options"])

    def test_default_after_inventory_limit_is_discovered_without_pull(self):
        expected = avatar_models.EVALUATED[session.DEFAULT_MODEL]
        records = [{"name": f"other-{index}:latest"} for index in range(70)]
        records.append({"name": session.DEFAULT_MODEL, "digest": expected["digest"],
                        "size": expected["model_bytes"]})
        backend = session.LocalOllama(self.endpoint, cpu_default=True)
        connection = mock.Mock()
        connection.getresponse.return_value = SimpleNamespace(
            status=200, read=lambda _limit: json.dumps({"models": records}).encode())
        with mock.patch.object(backend, "connect", return_value=connection):
            names = backend.models(session.Request())
        self.assertEqual(len(names), 64)
        self.assertIn(session.DEFAULT_MODEL, names)
        self.assertTrue(avatar_models.exact_installed(backend.model_records))
        self.assertNotIn("other-63:latest", names)
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, None, session.History(None),
                                     voice_options={"enabled": False}, lazy_default=True)
        try:
            with mock.patch.object(backend, "connect", return_value=connection), \
                 mock.patch.object(backend, "pull_default") as pull, \
                 mock.patch.object(session, "sizer_executable", return_value="/sizer"), \
                 mock.patch.object(session, "fitted_default", return_value=session.DEFAULT_MODEL), \
                 mock.patch.object(session, "select_default_model", return_value=session.DEFAULT_MODEL):
                controller.discover(0, session.Request())
            pull.assert_not_called()
            self.assertTrue(controller.available)
            self.assertEqual(controller.model, session.DEFAULT_MODEL)
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_conflicting_default_after_inventory_limit_is_not_pulled(self):
        records = [{"name": f"other-{index}:latest"} for index in range(70)]
        records.append({"name": session.DEFAULT_MODEL, "digest": "0" * 64, "size": 123})
        backend = session.LocalOllama(self.endpoint, cpu_default=True)
        connection = mock.Mock()
        connection.getresponse.return_value = SimpleNamespace(
            status=200, read=lambda _limit: json.dumps({"models": records}).encode())
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, None, session.History(None),
                                     voice_options={"enabled": False}, lazy_default=True)
        try:
            with mock.patch.object(backend, "connect", return_value=connection), \
                 mock.patch.object(backend, "pull_default") as pull:
                controller.discover(0, session.Request())
            pull.assert_not_called()
            error = None
            for _ in range(3):
                event = session.unpack(right.recv(session.MAX_PACKET + session.HEADER.size))
                if event[0] == session.ERROR:
                    error = event
                    break
            self.assertIsNotNone(error)
            self.assertEqual(error[0], session.ERROR)
            self.assertIn("different identity", error[2])
            self.assertFalse(controller.available)
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_explicit_model_after_inventory_limit_remains_selectable(self):
        selected = "other-69:latest"
        records = [{"name": f"other-{index}:latest"} for index in range(70)]
        backend = session.LocalOllama(self.endpoint)
        connection = mock.Mock()
        connection.getresponse.return_value = SimpleNamespace(
            status=200, read=lambda _limit: json.dumps({"models": records}).encode())
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, selected, session.History(None),
                                     voice_options={"enabled": False})
        try:
            with mock.patch.object(backend, "connect", return_value=connection):
                controller.discover(0, session.Request())
            self.assertTrue(controller.available)
            self.assertEqual(controller.model, selected)
            self.assertEqual(len(controller.models), 64)
            self.assertIn(selected, controller.models)
            self.assertIn(selected, backend.model_records)
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_duplicate_default_inventory_entries_are_rejected(self):
        expected = avatar_models.EVALUATED[session.DEFAULT_MODEL]
        entry = {"name": session.DEFAULT_MODEL, "digest": expected["digest"],
                 "size": expected["model_bytes"]}
        backend = session.LocalOllama(self.endpoint, cpu_default=True)
        connection = mock.Mock()
        connection.getresponse.return_value = SimpleNamespace(
            status=200, read=lambda _limit: json.dumps({"models": [entry, entry]}).encode())
        with mock.patch.object(backend, "connect", return_value=connection):
            with self.assertRaisesRegex(session.SessionError, "duplicate entries"):
                backend.models(session.Request())

    def test_close_with_unread_status_exits_cleanly(self):
        # RESET can enqueue a voice-state packet just after READY. Closing
        # without draining it must be normal client loss, not exit status 1.
        for _ in range(25):
            helper = Helper(self.endpoint)
            try:
                helper.until(session.READY)
                helper.send(session.RESET)
                helper.until(session.READY)
            finally:
                helper.close()
            self.assertEqual(helper.process.returncode, 0, helper.stderr)

    def test_renderer_disconnect_cancels_active_request(self):
        self.server.stalled.clear()
        self.server.disconnected.clear()
        helper = Helper(self.endpoint)
        try:
            helper.until(session.READY)
            helper.send(session.SUBMIT, "stall")
            self.assertTrue(self.server.stalled.wait(2))
            # Crash-style closure: no explicit SHUTDOWN and unread STATUS.
            helper.parent.close()
            self.assertTrue(self.server.disconnected.wait(0.5))
            helper.process.wait(timeout=3)
            self.assertEqual(helper.process.returncode, 0)
        finally:
            helper.close()

    def test_context_and_reset(self):
        helper = self.helper()
        self.answer(helper, "remember this")
        self.assertEqual(self.answer(helper, "remember"), "Earlier: remember this")
        helper.send(session.RESET)
        helper.until(session.READY)
        self.assertEqual(self.answer(helper, "remember"), "Earlier: nothing")

    def test_interrupt_blocked_network_read_closes_connection(self):
        self.server.stalled.clear()
        self.server.disconnected.clear()
        helper = self.helper()
        helper.send(session.SUBMIT, "stall")
        self.assertTrue(self.server.stalled.wait(2))
        before = time.monotonic()
        helper.send(session.CANCEL)
        self.assertEqual(helper.until(session.CANCELLED)[-1][2], "partial")
        self.assertTrue(self.server.disconnected.wait(0.5))
        self.assertLess(time.monotonic() - before, 0.5)
        self.assertEqual(self.answer(helper, "remember"), "Earlier: nothing")

    def test_errors_are_not_committed_and_retry_works(self):
        for prompt in ("broken", "cut-off", "http-error", "oversized"):
            with self.subTest(prompt=prompt):
                helper = self.helper()
                helper.send(session.SUBMIT, prompt)
                helper.until(session.ERROR)
                self.assertEqual(self.answer(helper, "remember"), "Earlier: nothing")

    def test_incomplete_finish_reasons_preserve_partial_and_allow_retry(self):
        for reason in ("length", "load", "unload", "unexpected", 1, [], {}):
            with self.subTest(reason=reason):
                helper = self.helper()
                helper.send(session.SUBMIT, "finish:" + json.dumps(reason))
                events = helper.until(session.ERROR)
                self.assertEqual("".join(e[2] for e in events if e[0] == session.DELTA), "Partial answer")
                self.assertFalse(any(e[0] == session.DONE for e in events))
                if reason == "length":
                    self.assertIn("token limit", events[-1][2])
                self.assertEqual(self.answer(helper, "remember"), "Earlier: nothing")
        for reason in ("stop", "", None):
            with self.subTest(reason=reason):
                self.assertEqual(self.answer(self.helper(), "finish:" + json.dumps(reason)), "Partial answer")

    def test_token_limit_does_not_change_saved_history(self):
        with tempfile.TemporaryDirectory() as root:
            env = dict(os.environ, XDG_STATE_HOME=root)
            helper = Helper(self.endpoint, ("--conversation", "limited"), env)
            try:
                helper.until(session.READY)
                self.answer(helper, "saved")
                path = Path(root) / "kilix-avatar/conversations/limited.json"
                before = path.read_bytes()
                helper.send(session.SUBMIT, 'finish:"length"')
                self.assertIn("token limit", helper.until(session.ERROR)[-1][2])
                self.assertEqual(path.read_bytes(), before)
                helper.send(session.CANCEL)
                self.assertEqual(helper.until(session.CANCELLED)[-1][2], "partial")
            finally:
                helper.close()
            restored = Helper(self.endpoint, ("--conversation", "limited"), env)
            try:
                events = restored.until(session.READY)
                self.assertEqual([e[2] for e in events if e[0] == session.RESTORE_USER], ["saved"])
                self.assertEqual(self.answer(restored, "remember"), "Earlier: saved")
            finally:
                restored.close()

    def test_models_and_explicit_switch(self):
        helper = self.helper()
        models = next(e[2] for e in helper.events if e[0] == session.MODELS)
        self.assertNotIn("cloud", models)
        helper.send(session.SELECT, "test:local")
        helper.until(session.READY)
        self.answer(helper, "hello")
        self.assertEqual(self.server.requests[-1]["model"], "test:local")

    def test_missing_selected_model_can_be_changed_without_restart(self):
        helper = Helper(self.endpoint, ("--model", "missing:local"))
        self.addCleanup(helper.close)
        self.assertIn("not installed", helper.until(session.ERROR)[-1][2])
        helper.send(session.SELECT, "test:local")
        helper.until(session.READY)
        self.assertEqual(self.answer(helper, "hello"), "Hello from Kilix.")

    def test_no_models_then_refresh_recovers(self):
        original = self.server.models
        self.server.models = []
        self.addCleanup(setattr, self.server, "models", original)
        helper = Helper(self.endpoint)
        self.addCleanup(helper.close)
        self.assertIn("No installed", helper.until(session.ERROR)[-1][2])
        self.server.models = original
        helper.send(session.REFRESH)
        helper.until(session.READY)
        self.assertEqual(self.answer(helper, "hello"), "Hello from Kilix.")

    def test_cancel_discovery_before_headers_then_refresh(self):
        self.server.stalled.clear()
        self.server.disconnected.clear()
        self.server.stall_discovery = True
        self.addCleanup(setattr, self.server, "stall_discovery", False)
        helper = Helper(self.endpoint)
        self.addCleanup(helper.close)
        self.assertTrue(self.server.stalled.wait(2))
        started = time.monotonic()
        helper.send(session.CANCEL)
        self.assertEqual(helper.until(session.CANCELLED)[-1][2], "partial")
        self.assertTrue(self.server.disconnected.wait(0.5))
        self.assertLess(time.monotonic() - started, 0.5)
        self.server.stall_discovery = False
        helper.send(session.REFRESH)
        helper.until(session.READY)
        self.assertEqual(self.answer(helper, "hello"), "Hello from Kilix.")

    def test_refresh_preserves_context(self):
        helper = self.helper()
        self.answer(helper, "first")
        helper.send(session.REFRESH)
        events = helper.until(session.READY)
        self.assertFalse(any(e[0] in (session.RESTORE_USER, session.RESTORE_ANSWER) for e in events))
        self.assertEqual(self.answer(helper, "remember"), "Earlier: first")

    def test_nonreading_renderer_is_disconnected_not_left_waiting(self):
        helper = self.helper()
        helper.send(session.SUBMIT, "flood")
        # Deliberately do not drain the bounded IPC receive buffer.
        helper.process.wait(timeout=3)
        saw_done = False
        while True:
            raw = helper.parent.recv(session.MAX_PACKET + 17)
            if not raw:
                break
            saw_done |= session.unpack(raw)[0] == session.DONE
        self.assertFalse(saw_done)

    def test_history_restart_and_lock(self):
        with tempfile.TemporaryDirectory() as root:
            env = dict(os.environ, XDG_STATE_HOME=root)
            helper = Helper(self.endpoint, ("--conversation", "test"), env)
            try:
                helper.until(session.READY)
                self.answer(helper, "saved")
                locked = Helper(self.endpoint, ("--conversation", "test"), env)
                try:
                    self.assertIn("another avatar", locked.until(session.ERROR)[-1][2])
                finally:
                    locked.close()
            finally:
                helper.close()
            restored = Helper(self.endpoint, ("--conversation", "test"), env)
            try:
                events = restored.until(session.READY)
                self.assertEqual([e[2] for e in events if e[0] == session.RESTORE_USER], ["saved"])
                self.assertEqual(self.answer(restored, "remember"), "Earlier: saved")
                path = Path(root) / "kilix-avatar/conversations/test.json"
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            finally:
                restored.close()

    def test_failed_reset_and_save_preserve_history_and_service(self):
        with tempfile.TemporaryDirectory() as root:
            helper = self.helper(("--conversation", "recovery"), dict(os.environ, XDG_STATE_HOME=root))
            self.answer(helper, "keep this")
            path = Path(root) / "kilix-avatar/conversations/recovery.json"
            backup = path.with_suffix(".backup")
            original = path.read_bytes()
            for operation, text in ((session.RESET, ""), (session.SUBMIT, "cannot save")):
                with self.subTest(operation=operation):
                    # Real atomic-replace failure, independent of effective UID.
                    path.rename(backup)
                    path.mkdir(mode=0o700)
                    try:
                        helper.send(operation, text)
                        error = helper.until(session.ERROR)[-1][2]
                        self.assertTrue(error)
                        self.assertIsNone(helper.process.poll(), "Storage error killed the helper")
                        self.assertEqual(backup.read_bytes(), original)
                    finally:
                        path.rmdir()
                        backup.rename(path)
            self.assertEqual(self.answer(helper, "remember"), "Earlier: keep this")
            helper.send(session.RESET)
            helper.until(session.READY)
            self.assertEqual(json.loads(path.read_text())["messages"], [])
            self.assertEqual(self.answer(helper, "remember"), "Earlier: nothing")

    def test_cancel_reconciles_committed_answer_before_done_is_read(self):
        with tempfile.TemporaryDirectory() as root:
            helper = self.helper(("--conversation", "race"), dict(os.environ, XDG_STATE_HOME=root))
            helper.send(session.SUBMIT, "kept")
            path = Path(root) / "kilix-avatar/conversations/race.json"
            deadline = time.monotonic() + 3
            while not path.exists() and time.monotonic() < deadline:
                time.sleep(0.005)
            self.assertTrue(path.exists(), "Answer never committed")
            # Do not consume queued DELTA/DONE before invalidating their epoch.
            helper.send(session.CANCEL)
            events = helper.until(session.CANCELLED)
            self.assertEqual(events[-1][2], "completed\nHello from Kilix.")
            self.assertEqual(len(json.loads(path.read_text())["messages"]), 2)
            self.assertEqual(self.answer(helper, "remember"), "Earlier: kept")

    def test_native_bridge(self):
        executable = os.environ.get("KVA_CHAT_TEST_BINARY")
        if not executable:
            self.skipTest("C bridge driver not supplied")
        result = subprocess.run([executable, "--backend", self.endpoint, "test:local"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"Hello from Kilix.", result.stdout)

    def test_native_truncated_reply_and_retry(self):
        executable = os.environ.get("KVA_CHAT_TEST_BINARY")
        if not executable:
            self.skipTest("C bridge driver not supplied")
        result = subprocess.run([executable, "--truncated-backend", self.endpoint, "test:local"],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertIn(b"Truncated reply and retry: PASS", result.stdout)

    def test_terminal_keyboard_paste_and_restore(self):
        self.terminal_text_input(piped=False)

    def test_terminal_resize_fits_grid_and_preserves_draft(self):
        executable = os.environ.get("KVA_CHAT_APP")
        if not executable:
            self.skipTest("Interactive binary not supplied")
        with tempfile.TemporaryDirectory() as root:
            commands = Path(root) / "commands.jsonl"
            master, slave = pty.openpty()
            original = termios.tcgetattr(slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 71, 639, 486))
            env = dict(os.environ, TERM="xterm-kitty", KITTYFB_TRANSPORT="inline",
                       KILIX_AVATAR_SESSION=str(SOURCE / "tests/chat_fixture.py"), KVA_FIXTURE_COMMANDS=str(commands))
            process = subprocess.Popen([executable, "--chat", "--silent", "--duration", "8"],
                                       stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env)
            pending = b""
            probed = False
            frame_count = 0
            stage = 0
            changed = time.monotonic()
            expected = (630, 432)
            try:
                deadline = changed + 10
                while process.poll() is None and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.02)[0]:
                        pending += os.read(master, 65536)
                        match = re.search(rb"\x1b_Gi=(\d+),a=q,", pending)
                        if match and not probed:
                            os.write(master, b"\x1b_Gi=" + match[1] + b";OK\x1b\\\x1b[?1;2c")
                            probed = True
                        if b"\x1b[?u" in pending:
                            os.write(master, b"\x1b[?31u\x1b[?1;2c")
                            pending = pending.replace(b"\x1b[?u", b"")
                        while b"\x1b\\" in pending:
                            packet, pending = pending.split(b"\x1b\\", 1)
                            match = re.search(rb"a=T,[^;]*s=(\d+),v=(\d+)", packet)
                            if match:
                                dimensions = tuple(map(int, match.groups()))
                                if stage == 0:
                                    self.assertEqual(dimensions, expected, "Frame overflows the usable terminal grid")
                                if dimensions == expected:
                                    frame_count += 1
                    if frame_count < 3 or time.monotonic() - changed < 0.18:
                        continue
                    if stage == 0:
                        os.write(master, b"\x1b[200~keep my draft\x1b[201~")
                        stage = 1
                    elif stage == 1:
                        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 12, 44, 396, 324))
                        os.kill(process.pid, signal.SIGWINCH)
                        expected, frame_count, stage = (396, 270), 0, 2
                    elif stage == 2:
                        # Hidden controls and draft edits must not act through
                        # the resize notice. A later Enter must retain the draft.
                        os.write(master, b"ignored\x1b[13u\x1b[<0;380;45M\x1b[<0;380;45m")
                        stage = 3
                    elif stage == 3:
                        self.assertEqual(commands.read_text(), "")
                        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 71, 639, 486))
                        os.kill(process.pid, signal.SIGWINCH)
                        expected, frame_count, stage = (630, 432), 0, 4
                    elif stage == 4:
                        os.write(master, b"\x1b[13u")
                        stage = 5
                    elif stage == 5 and commands.read_text():
                        rows = [json.loads(line) for line in commands.read_text().splitlines()]
                        self.assertEqual(rows, [[session.SUBMIT, 1, "keep my draft"]])
                        os.write(master, b"\x1b[113;5u")
                        stage = 6
                    changed = time.monotonic()
                self.assertEqual(stage, 6)
                _, error = process.communicate(timeout=2)
                self.assertEqual(process.returncode, 0, error.decode())
                self.assertEqual(termios.tcgetattr(slave), original)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
                os.close(master)
                os.close(slave)

    def test_model_file_reaches_session_helper(self):
        executable = os.environ.get("KVA_CHAT_APP")
        if not executable:
            self.skipTest("Interactive binary not supplied")
        with tempfile.TemporaryDirectory() as root:
            recorded = Path(root) / "argv.json"
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 80, 640, 480))
            env = dict(os.environ, TERM="xterm-kitty", KITTYFB_TRANSPORT="inline",
                       KILIX_AVATAR_SESSION=str(SOURCE / "tests/chat_fixture.py"),
                       KVA_FIXTURE_COMMANDS=str(Path(root) / "commands.jsonl"),
                       KVA_FIXTURE_ARGV=str(recorded))
            process = subprocess.Popen([executable, "--chat", "--silent", "--duration", "8",
                                        "--model", "qwen-0.8b-no-loop-02",
                                        "--model-file", "/models/installed.gguf"],
                                       stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env)
            pending = b""
            probed = quit_sent = False
            try:
                deadline = time.monotonic() + 10
                while process.poll() is None and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.02)[0]:
                        pending = (pending + os.read(master, 65536))[-2048:]
                        match = re.search(rb"\x1b_Gi=(\d+),a=q,", pending)
                        if match and not probed:
                            os.write(master, b"\x1b_Gi=" + match[1] + b";OK\x1b\\\x1b[?1;2c")
                            probed = True
                        if b"\x1b[?u" in pending:
                            os.write(master, b"\x1b[?31u\x1b[?1;2c")
                            pending = b""
                    if recorded.exists() and not quit_sent:
                        os.write(master, b"\x1b[113;5u")  # Ctrl+Q.
                        quit_sent = True
                if process.poll() is None:
                    process.kill()
                _, error = process.communicate(timeout=2)
                self.assertEqual(process.returncode, 0, error.decode())
                argv = json.loads(recorded.read_text(encoding="utf-8"))
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
                os.close(master)
                os.close(slave)
        start = argv.index("--model")
        self.assertEqual(argv[start:start + 4], ["--model", "qwen-0.8b-no-loop-02",
                                                 "--model-file", "/models/installed.gguf"])

    def test_piped_initial_text_uses_controlling_terminal(self):
        self.terminal_text_input(piped=True)

    def test_terminal_multiline_arrows_and_caret_click(self):
        self.terminal_text_input(piped=False, editing=True)

    def terminal_text_input(self, *, piped, editing=False):
        executable = os.environ.get("KVA_CHAT_APP")
        if not executable:
            self.skipTest("Interactive binary not supplied")
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 80, 640, 480))
        saved = termios.tcgetattr(slave)
        env = dict(os.environ, TERM="xterm-kitty", KITTYFB_TRANSPORT="inline")
        command = [executable, "--chat", "--silent", "--ollama", self.endpoint,
                   "--model", "test:local", "--duration", "8"]
        if piped:
            # Acquire a controlling terminal in an isolated launcher, while
            # retaining the separate one-shot stdin pipe supplied to the app.
            command = [sys.executable, "-B", "-c",
                       "import fcntl, os, sys, termios; os.setsid(); "
                       "fcntl.ioctl(1, termios.TIOCSCTTY, 0); os.execv(sys.argv[1], sys.argv[1:])",
                       *command, "--stdin"]
        process = subprocess.Popen(command, stdin=subprocess.PIPE if piped else slave,
                                   stdout=slave, stderr=subprocess.PIPE, env=env)
        if piped:
            process.stdin.write(b"terminal\ninput")
            process.stdin.close()
            process.stdin = None
        pending = b""
        probed = False
        pasted = False
        edited = False
        sent = False
        sent_at = 0.0
        quit_sent = False
        frames = 0
        start = time.monotonic()
        baseline = len(self.server.requests)
        try:
            while process.poll() is None and time.monotonic() - start < 10:
                if select.select([master], [], [], 0.02)[0]:
                    data = os.read(master, 65536)
                    frames += data.count(b"a=T")
                    pending = (pending + data)[-2048:]
                    match = re.search(rb"\x1b_Gi=(\d+),a=q,", pending)
                    if match and not probed:
                        os.write(master, b"\x1b_Gi=" + match[1] + b";OK\x1b\\\x1b[?1;2c")
                        probed = True
                    if b"\x1b[?u" in pending:
                        os.write(master, b"\x1b[?31u\x1b[?1;2c")
                        pending = b""
                if frames > 2 and not pasted and not piped:
                    content = b"first\nsecond\nthird" if editing else b"terminal\ninput"
                    os.write(master, b"\x1b[200~" + content + b"\x1b[201~")
                    pasted = time.monotonic()
                if pasted and time.monotonic() - pasted > 0.15 and not sent:
                    self.assertEqual(len(self.server.requests), baseline, "Paste auto-submitted")
                    if editing and not edited:
                        # Click the start of the second displayed line, move
                        # up, insert UTF-8, move down preserving its new column,
                        # then insert again. These are real terminal events.
                        os.write(master, b"\x1b[<0;41;382M\x1b[<0;41;382m\x1b[A")
                        os.write(master, "é".encode() + b"\x1b[B!")
                        edited = True
                        pasted = time.monotonic()
                        continue
                    os.write(master, b"\x1b[13u")
                    sent = True
                    sent_at = time.monotonic()
                if sent and len(self.server.requests) == baseline and time.monotonic() - sent_at > 0.2:
                    # Rendered frames can precede helper readiness on a busy
                    # host. Enter before READY is correctly ignored. Retry the
                    # submission probe; an accepted busy turn ignores repeats.
                    sent = False
                if len(self.server.requests) > baseline and not quit_sent:
                    os.write(master, b"\x1b[113;5u")  # Ctrl+Q.
                    quit_sent = True
            if process.poll() is None:
                process.kill()
            _, error = process.communicate(timeout=2)
            self.assertEqual(process.returncode, 0, error.decode())
            self.assertTrue(quit_sent, f"No submitted request; frames={frames}, probe={probed}")
            expected = "éfirst\ns!econd\nthird" if editing else "terminal\ninput"
            self.assertEqual(self.server.requests[-1]["messages"][-1]["content"], expected)
            self.assertEqual(termios.tcgetattr(slave), saved, "Terminal state was not restored")
        finally:
            if process.poll() is None:
                process.kill()
                process.communicate()
            os.close(master)
            os.close(slave)

    def test_terminal_mouse_controls(self):
        executable = os.environ.get("KVA_CHAT_APP")
        if not executable:
            self.skipTest("Interactive binary not supplied")
        with tempfile.TemporaryDirectory() as root:
            commands = Path(root) / "commands.jsonl"
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 80, 640, 480))
            saved = termios.tcgetattr(slave)
            env = dict(os.environ, TERM="xterm-kitty", KITTYFB_TRANSPORT="inline",
                       KILIX_AVATAR_SESSION=str(SOURCE / "tests/chat_fixture.py"),
                       KVA_FIXTURE_COMMANDS=str(commands))
            process = subprocess.Popen([executable, "--chat", "--duration", "8"],
                                       stdin=slave, stdout=slave, stderr=subprocess.PIPE, env=env)
            # Pixel-coordinate SGR left clicks (wire button 0, normalized 1).
            def click(x, y):
                os.write(master, f"\x1b[<0;{x + 1};{y + 1}M\x1b[<0;{x + 1};{y + 1}m".encode())

            pending = b""
            probed = False
            frames = 0
            step = 0
            sent_at = time.monotonic()
            deadline = sent_at + 10
            rows = []
            try:
                while process.poll() is None and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.02)[0]:
                        data = os.read(master, 65536)
                        frames += data.count(b"a=T")
                        pending = (pending + data)[-2048:]
                        match = re.search(rb"\x1b_Gi=(\d+),a=q,", pending)
                        if match and not probed:
                            os.write(master, b"\x1b_Gi=" + match[1] + b";OK\x1b\\\x1b[?1;2c")
                            probed = True
                        if b"\x1b[?u" in pending:
                            os.write(master, b"\x1b[?31u\x1b[?1;2c")
                            pending = b""
                    if commands.exists():
                        rows = [json.loads(line) for line in commands.read_text().splitlines() if line.endswith("]")]
                    kinds = [row[0] for row in rows]
                    if frames < 3 or time.monotonic() - sent_at < 0.12:
                        continue
                    if step == 1 and not rows:
                        # Graphics can start before the separately launched
                        # helper is ready. A click during discovery is ignored;
                        # retry the readiness probe, never later commands.
                        click(270, 50)
                        sent_at = time.monotonic()
                        continue
                    if step == 0:
                        click(270, 50)  # Model selector.
                    elif step == 1 and kinds == [session.SELECT]:
                        click(560, 100)  # Voice off.
                    elif step == 2 and kinds == [session.SELECT, session.VOICE]:
                        os.write(master, b"\x1b[200~mouse input\x1b[201~")
                    elif step == 3:
                        click(560, 395)  # Send.
                    elif step == 4 and kinds[-1:] == [session.SUBMIT]:
                        click(560, 395)  # Stop.
                    elif step == 5 and kinds[-1:] == [session.CANCEL]:
                        click(560, 45)  # Request New Chat.
                    elif step == 6:
                        self.assertEqual(kinds[-1], session.CANCEL, "Reset lacked confirmation")
                        click(560, 45)  # Confirm New Chat.
                    elif step == 7 and kinds[-1:] == [session.RESET]:
                        os.write(master, b"\x1b[113;5u")
                    else:
                        continue
                    step += 1
                    sent_at = time.monotonic()
                if process.poll() is None:
                    process.kill()
                _, error = process.communicate(timeout=2)
                self.assertEqual(process.returncode, 0, error.decode())
                self.assertEqual(step, 8, f"Mouse sequence incomplete: {rows}")
                self.assertEqual(rows[0][2], "second:local")
                self.assertEqual(rows[1][2], "0")
                self.assertEqual(rows[2][2], "mouse input")
                self.assertEqual(termios.tcgetattr(slave), saved)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.communicate()
                os.close(master)
                os.close(slave)


class ValidationTests(unittest.TestCase):
    def test_stop_then_retry_during_first_use_pull_recovers(self):
        server = PullServer(complete_on_attempt=2)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        parent.settimeout(4)
        backend = session.LocalOllama(f"http://127.0.0.1:{server.server_port}", cpu_default=True)
        controller = session.Session(child, backend, None, session.History(None),
                                     voice_options={"enabled": False}, lazy_default=True)
        worker = threading.Thread(target=controller.run, daemon=True)
        events = []
        try:
            with mock.patch.object(session, "sizer_executable", return_value="/sizer"), \
                 mock.patch.object(session, "fitted_default", return_value=session.DEFAULT_MODEL), \
                 mock.patch.object(session, "select_default_model", return_value=session.DEFAULT_MODEL):
                worker.start()
                self.assertTrue(server.started.wait(3), "First pull did not start")
                parent.send(session.packet(session.CANCEL, 1))
                while True:
                    event = session.unpack(parent.recv(session.MAX_PACKET + session.HEADER.size))
                    events.append(event)
                    if event[0] == session.CANCELLED and event[1] == 1:
                        break
                parent.send(session.packet(session.REFRESH, 2))
                self.assertTrue(server.second_started.wait(3), "Retry pull did not start")
                while True:
                    event = session.unpack(parent.recv(session.MAX_PACKET + session.HEADER.size))
                    events.append(event)
                    if event[0] == session.READY and event[1] == 2:
                        break
                parent.send(session.packet(session.SHUTDOWN, 3))
                worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(server.attempts, 2)
            self.assertTrue(server.disconnected.wait(1))
            self.assertFalse(any(kind == session.READY and turn < 2 for kind, turn, _ in events))
            self.assertEqual(events[-1][2], session.DEFAULT_MODEL)
        finally:
            parent.close()
            if worker.is_alive():
                worker.join(3)
            server.shutdown()
            server.server_close()
            server_thread.join()

    def test_closing_during_first_use_pull_cancels_transport_and_never_readies(self):
        server = PullServer()
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        backend = session.LocalOllama(f"http://127.0.0.1:{server.server_port}", cpu_default=True)
        controller = session.Session(child, backend, None, session.History(None),
                                     voice_options={"enabled": False}, lazy_default=True)
        worker = threading.Thread(target=controller.run, daemon=True)
        try:
            with mock.patch.object(session, "sizer_executable", return_value="/sizer"), \
                 mock.patch.object(session, "fitted_default", return_value=session.DEFAULT_MODEL):
                worker.start()
                self.assertTrue(server.started.wait(3), "First-use pull did not start")
                parent.send(session.packet(session.SHUTDOWN, 1))
                worker.join(3)
            self.assertFalse(worker.is_alive(), "Session did not stop promptly during download")
            self.assertTrue(server.disconnected.wait(1), "Pull transport stayed open")
            self.assertFalse(controller.available)
            self.assertIsNone(controller.model)
        finally:
            if worker.is_alive():
                parent.close()
                worker.join(3)
            else:
                parent.close()
            server.shutdown()
            server.server_close()
            server_thread.join()

    def test_wizard_choice_controls_default_without_implicit_pull(self):
        name = 'qwen3:8b'
        for choice, ready in (((True, name), True), ((True, None), False)):
            with self.subTest(choice=choice):
                backend = session.LocalOllama('http://127.0.0.1:11434')
                backend.model_records = {name: {'name': name,
                    'digest': avatar_models.EVALUATED[name]['digest'],
                    'size': avatar_models.EVALUATED[name]['model_bytes']}}
                left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                controller = session.Session(left, backend, None, session.History(None),
                    voice_options={'enabled': False}, lazy_default=True)
                try:
                    with mock.patch.object(backend, 'models', return_value=[name]), \
                         mock.patch.object(backend, 'pull_default') as pull, \
                         mock.patch.object(session, 'wizard_preference', return_value=choice), \
                         mock.patch.object(session, 'fitted_default', return_value=name):
                        controller.discover(0, session.Request())
                    pull.assert_not_called()
                    self.assertEqual(controller.available, ready)
                    if ready: self.assertEqual(controller.model, name)
                finally:
                    controller.speech.close()
                    left.close()
                    right.close()

    def test_default_discovery_pulls_only_after_fit_and_verifies(self):
        name = session.DEFAULT_MODEL
        backend = session.LocalOllama("http://127.0.0.1:11434")
        backend.model_records = {}
        pulled = []
        def discover(_request):
            if pulled:
                backend.model_records = {name: {"name": name,
                    "digest": avatar_models.EVALUATED[name]["digest"],
                    "size": avatar_models.EVALUATED[name]["model_bytes"]}}
                return [name]
            return ["qwen3.8:27b"]
        def pull(_request, progress):
            pulled.append(True)
            progress("Downloading: 50%")
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, None, session.History(None),
                                     voice_options={"enabled": False}, lazy_default=True)
        try:
            with mock.patch.object(backend, "models", side_effect=discover), \
                 mock.patch.object(backend, "pull_default", side_effect=pull), \
                 mock.patch.object(session, "sizer_executable", return_value="/sizer"), \
                 mock.patch.object(session, "fitted_default", return_value=name), \
                 mock.patch.object(session, "select_default_model", return_value=name):
                controller.discover(0, session.Request())
            self.assertEqual(controller.model, name)
            self.assertEqual(len(pulled), 1)
            self.assertTrue(controller.available)
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_tier_download_and_fit_failure_preserve_previous_selection(self):
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        backend = session.LocalOllama("http://127.0.0.1:11434")
        backend.model_records = {}
        controller = session.Session(left, backend, session.DEFAULT_MODEL, session.History(None),
                                     voice_options={"enabled": False})
        target = "qwen3:8b"
        try:
            with mock.patch.object(backend, "models", return_value=[]), \
                 mock.patch.object(backend, "pull_default") as pull, \
                 mock.patch.object(session, "fitted_default", return_value=target), \
                 mock.patch.object(session, "exact_installed", return_value=False), \
                 mock.patch.object(controller, "send") as send:
                controller.select_tier(0, session.Request(), target)
                self.assertEqual(controller.model, target)
                self.assertEqual(pull.call_args.args[-1], target)
                send.assert_any_call(session.READY, 0, target)
            with mock.patch.object(backend, "models", return_value=[]), \
                 mock.patch.object(session, "fitted_default", return_value=None), \
                 mock.patch.object(controller, "send") as send:
                controller.select_tier(0, session.Request(), "qwen3.8:27b")
                self.assertEqual(controller.model, target)
                self.assertEqual(send.call_args.args[0], session.ERROR)
        finally:
            controller.microphone.close()
            controller.speech.close()
            left.close()
            right.close()

    def test_sized_default_and_explicit_model_choice(self):
        names = ["qwen3.8:27b", "qwen3:4b-instruct-2507-q4_K_M"]
        backend = SimpleNamespace(models=lambda _request: names,
                                  model_records={name: {"name": name} for name in names})
        for explicit, expected in ((None, names[1]), (names[0], names[0])):
            left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            controller = session.Session(left, backend, explicit, session.History(None),
                                         voice_options={"enabled": False})
            try:
                with mock.patch.object(session, "select_default_model", return_value=names[1]) as choose:
                    controller.discover(0, session.Request())
                    self.assertEqual(controller.model, expected)
                    self.assertEqual(choose.call_count, 0 if explicit else 1)
            finally:
                controller.speech.close()
                left.close()
                right.close()

    def test_managed_default_uses_kilix_ollama_selector(self):
        name = session.DEFAULT_MODEL
        other = "qwen3.8:27b"
        backend = session.ManagedOllama.__new__(session.ManagedOllama)
        records = [{"name": f"other-{index}:latest"} for index in range(70)]
        records.append({"name": name, "digest": avatar_models.EVALUATED[name]["digest"],
                        "size": avatar_models.EVALUATED[name]["model_bytes"]})
        backend.client = lambda _request: SimpleNamespace(installed_models=lambda: tuple(records))
        backend.prepare_chat = lambda _request: None
        selector = mock.Mock(return_value=name)
        module = ModuleType("kilix_ollama.default_chat")
        module.select_default_chat_model = selector
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, None, session.History(None),
                                     voice_options={"enabled": False})
        try:
            with mock.patch.dict(sys.modules, {"kilix_ollama": ModuleType("kilix_ollama"),
                                               "kilix_ollama.default_chat": module}), \
                 mock.patch.object(session, "select_default_model") as avatar_selector:
                controller.discover(0, session.Request())
            self.assertTrue(controller.available)
            self.assertEqual(controller.model, name)
            self.assertIn(name, controller.models)
            self.assertEqual(len(controller.models), 64)
            selector.assert_called_once_with(tuple(records))
            avatar_selector.assert_not_called()
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_managed_default_failure_never_falls_back(self):
        backend = session.ManagedOllama.__new__(session.ManagedOllama)
        backend.models = lambda _request: ["qwen3.8:27b"]
        backend.default_model = mock.Mock(side_effect=RuntimeError("default is not installed"))
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, None, session.History(None),
                                     voice_options={"enabled": False})
        try:
            controller.discover(0, session.Request())
            event = None
            for _ in range(3):
                event = session.unpack(right.recv(session.MAX_PACKET + session.HEADER.size))
                if event[0] == session.ERROR:
                    break
            self.assertEqual(event[0], session.ERROR)
            self.assertIn("default is not installed", event[2])
            self.assertIsNone(controller.model)
            self.assertFalse(controller.available)
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_managed_selector_drift_rejects_automatic_model(self):
        backend = session.ManagedOllama.__new__(session.ManagedOllama)
        backend.installed_records = ({"name": "another:latest"},)
        module = ModuleType("kilix_ollama.default_chat")
        module.select_default_chat_model = mock.Mock(return_value="another:latest")
        with mock.patch.dict(sys.modules, {"kilix_ollama": ModuleType("kilix_ollama"),
                                           "kilix_ollama.default_chat": module}):
            with self.assertRaisesRegex(session.SessionError, "not Avatar's evaluated"):
                backend.default_model()
        module.select_default_chat_model.assert_called_once_with(backend.installed_records)

    def test_managed_explicit_model_bypasses_default_selector(self):
        name = "qwen3.8:27b"
        backend = session.ManagedOllama.__new__(session.ManagedOllama)
        records = [{"name": f"other-{index}:latest"} for index in range(70)]
        records.append({"name": name})
        backend.client = lambda _request: SimpleNamespace(installed_models=lambda: tuple(records))
        backend.default_model = mock.Mock(side_effect=AssertionError("default selector was called"))
        backend.prepare_chat = lambda _request: None
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, name, session.History(None),
                                     voice_options={"enabled": False})
        try:
            controller.discover(0, session.Request())
            self.assertTrue(controller.available)
            self.assertEqual(controller.model, name)
            self.assertIn(name, controller.models)
            self.assertEqual(len(controller.models), 64)
            backend.default_model.assert_not_called()
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_lazy_default_never_falls_back_after_second_sizer_check(self):
        name = session.DEFAULT_MODEL
        other = "qwen3.8:27b"
        backend = session.LocalOllama("http://127.0.0.1:11434", cpu_default=True)
        backend.model_records = {name: {"name": name, "digest": avatar_models.EVALUATED[name]["digest"],
                                        "size": avatar_models.EVALUATED[name]["model_bytes"]},
                                 other: {"name": other}}
        left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        controller = session.Session(left, backend, None, session.History(None),
                                     voice_options={"enabled": False}, lazy_default=True)
        try:
            with mock.patch.object(backend, "models", return_value=[other, name]), \
                 mock.patch.object(session, "sizer_executable", return_value="/sizer"), \
                 mock.patch.object(session, "fitted_default", return_value=name), \
                 mock.patch.object(session, "select_default_model", return_value=None):
                controller.discover(0, session.Request())
            for _ in range(3):
                error = session.unpack(right.recv(session.MAX_PACKET + session.HEADER.size))
                if error[0] == session.ERROR:
                    break
            self.assertEqual(error[0], session.ERROR)
            self.assertIn("no other installed model", error[2])
            self.assertIsNone(controller.model)
            self.assertFalse(controller.available)
        finally:
            controller.speech.close()
            left.close()
            right.close()

    def test_lazy_default_reports_specific_first_run_blockers(self):
        name = session.DEFAULT_MODEL
        other = "qwen3.8:27b"
        scenarios = (
            ("conflicting tag", {name: {"digest": "wrong", "size": 1}}, "/sizer",
             "different identity"),
            ("missing sizer", {}, None, "Install plebian-model-sizer"),
            ("no confirmed fit", {}, "/sizer", "did not confirm an 8192-context CPU fit"),
        )
        for label, records, sizer, expected in scenarios:
            with self.subTest(label=label):
                backend = session.LocalOllama("http://127.0.0.1:11434", cpu_default=True)
                backend.model_records = records
                left, right = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                right.settimeout(1)
                controller = session.Session(left, backend, None, session.History(None),
                                             voice_options={"enabled": False}, lazy_default=True)
                try:
                    with mock.patch.object(backend, "models", return_value=[other, *records]), \
                         mock.patch.object(session, "sizer_executable", return_value=sizer), \
                         mock.patch.object(session, "fitted_default", return_value=None) as fit:
                        controller.discover(0, session.Request())
                    for _ in range(3):
                        event = session.unpack(right.recv(session.MAX_PACKET + session.HEADER.size))
                        if event[0] == session.ERROR:
                            break
                    self.assertEqual(event[0], session.ERROR)
                    self.assertIn(expected, event[2])
                    self.assertIsNone(controller.model)
                    self.assertFalse(controller.available)
                    self.assertEqual(fit.call_count, 1 if sizer and not records else 0)
                finally:
                    controller.speech.close()
                    left.close()
                    right.close()

    def test_managed_finish_reason_bridge(self):
        # Exercise the callback-to-generator bridge without starting or admitting
        # a managed runtime. The real client returns this result field.
        for reason in ("stop", None, "", "length", "unexpected", [], 1):
            with self.subTest(reason=reason):
                backend = session.ManagedOllama.__new__(session.ManagedOllama)
                request = session.Request()

                def chat(model, messages, *, on_delta):
                    on_delta(SimpleNamespace(content="Partial "))
                    on_delta(SimpleNamespace(content="answer"))
                    return SimpleNamespace(done_reason=reason)

                with mock.patch.object(backend, "client", return_value=SimpleNamespace(chat=chat)):
                    stream = backend.stream("test:local", [], request)
                    self.assertEqual(next(stream), "Partial ")
                    self.assertEqual(next(stream), "answer")
                    if reason in (None, "", "stop"):
                        with self.assertRaises(StopIteration):
                            next(stream)
                        self.assertFalse(request.stopped.is_set())
                    else:
                        with self.assertRaises(session.SessionError):
                            next(stream)
                        # A reported backend failure is not user cancellation;
                        # the controller must still send ERROR for this turn.
                        self.assertFalse(request.stopped.is_set())

    def test_managed_stream_error_reaches_controller(self):
        backend = session.ManagedOllama.__new__(session.ManagedOllama)

        def chat(model, messages, *, on_delta):
            on_delta(SimpleNamespace(content="Partial answer"))
            raise session.SessionError("Managed stream failed")

        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        history = session.History(None)
        try:
            with mock.patch.object(backend, "client", return_value=SimpleNamespace(chat=chat)), \
                    mock.patch.object(session, "SpeechScheduler") as scheduler:
                controller = session.Session(child, backend, "test:local", history)
                controller.turn = 1
                with mock.patch.object(controller, "send") as send:
                    controller.generate(1, "question", controller.request)
                self.assertEqual([call.args[0] for call in send.call_args_list], [session.DELTA, session.ERROR])
                self.assertIn("Managed stream failed", send.call_args_list[-1].args[2])
                self.assertEqual(history.messages, [])
                scheduler.return_value.cancel.assert_called_once_with(1)
        finally:
            history.close()
            parent.close()
            child.close()

    def test_managed_bridge_close_cancels_full_queue(self):
        backend = session.ManagedOllama.__new__(session.ManagedOllama)
        request = session.Request()
        full = threading.Event()
        finished = threading.Event()

        def chat(model, messages, *, on_delta):
            try:
                for index in range(200):
                    if index == 40:
                        full.set()  # Must not reach here with a 32-item queue.
                    on_delta(SimpleNamespace(content="x"))
            finally:
                finished.set()
            return SimpleNamespace(done_reason="stop")

        with mock.patch.object(backend, "client", return_value=SimpleNamespace(chat=chat)):
            stream = backend.stream("test:local", [], request)
            try:
                self.assertEqual(next(stream), "x")
                self.assertFalse(full.wait(0.05))
                started = time.monotonic()
                stream.close()
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertTrue(request.stopped.is_set())
                self.assertTrue(finished.is_set())
            finally:
                stream.close()

    def test_token_limit_discards_pending_speech(self):
        class LimitedBackend:
            def stream(self, model, messages, request):
                yield "A phrase already streamed. "
                session.require_completed_reason("length")

        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        history = session.History(None)
        try:
            with mock.patch.object(session, "SpeechScheduler") as scheduler:
                controller = session.Session(child, LimitedBackend(), "test:local", history)
                controller.turn = 1
                with mock.patch.object(controller, "send") as send:
                    controller.generate(1, "question", controller.request)
                self.assertEqual([call.args[0] for call in send.call_args_list], [session.DELTA, session.ERROR])
                self.assertIn("token limit", send.call_args_list[-1].args[2])
                self.assertEqual(history.messages, [])
                scheduler.return_value.cancel.assert_called_once_with(1)
                scheduler.return_value.feed.assert_called_once_with(1, "A phrase already streamed. ")
        finally:
            history.close()
            parent.close()
            child.close()

    def test_protocol_boundaries(self):
        for text in ("", "é🐈", "x" * session.MAX_PACKET):
            self.assertEqual(session.unpack(session.packet(session.DELTA, 13, text)), (session.DELTA, 13, text))
        for raw in (b"", b"xxxx" * 4, session.packet(1, 1, "a")[:-1], session.packet(1, 1, "a") + b"b",
                    session.HEADER.pack(b"KVA1", 1, 1, 1) + b"\xff"):
            with self.assertRaises(session.SessionError):
                session.unpack(raw)
        with self.assertRaises(session.SessionError):
            session.packet(1, 1, "\x00")
        with self.assertRaises(session.SessionError):
            session.packet(1, 1, "x" * (session.MAX_PACKET + 1))

    def test_loopback_only(self):
        for endpoint in ("https://127.0.0.1:11434", "http://example.com", "http://127.0.0.1/path",
                         "http://u:p@localhost", "http://localhost?x=1", "http://192.168.1.1", "http://[::]"):
            with self.subTest(endpoint=endpoint), self.assertRaises(session.SessionError):
                session.LocalOllama(endpoint)
        self.assertEqual(session.LocalOllama("http://localhost").host, "127.0.0.1")
        self.assertEqual(session.LocalOllama("http://[::1]:11434").host, "::1")

    def test_pinned_first_use_pull_verifies_installed_identity(self):
        from io import BytesIO
        backend = session.LocalOllama("http://127.0.0.1:11434")
        response = BytesIO(b'{"status":"downloading","total":100,"completed":50}\n'
                           b'{"status":"success"}\n')
        response.status = 200
        connection = mock.Mock()
        connection.getresponse.return_value = response
        spec = avatar_models.EVALUATED
        name = session.DEFAULT_MODEL
        correct = {name: {"name": name, "digest": spec[name]["digest"],
                          "size": spec[name]["model_bytes"]}}
        def models(_request):
            backend.model_records = correct
            return [name]
        with mock.patch.object(backend, "connect", return_value=connection), \
             mock.patch.object(backend, "models", side_effect=models):
            messages = []
            backend.pull_default(session.Request(), messages.append)
            self.assertIn("50%", messages[0])
            self.assertEqual(json.loads(connection.request.call_args.args[2])["model"], name)
            correct[name]["digest"] = "0" * 64
            response.seek(0)
            with self.assertRaisesRegex(session.SessionError, "identity differs"):
                backend.pull_default(session.Request(), messages.append)

    def test_sanitizer_every_split(self):
        source = "Answer <think>private</think>ok\x1b]0;title\x07!\x1b[31mred\x1b[0m."
        for split in range(len(source) + 1):
            sanitizer = session.StreamText()
            result = sanitizer.feed(source[:split]) + sanitizer.feed(source[split:]) + sanitizer.feed("", final=True)
            self.assertEqual(result, "Answer ok!red.")

    def test_history_rejects_non_private_and_symlink(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"XDG_STATE_HOME": root}):
            history = session.History("safe")
            history.replace([{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}])
            path = history.path
            history.close()
            path.chmod(0o644)
            with self.assertRaises(session.SessionError):
                session.History("safe")
            path.chmod(0o600)
            history = session.History("safe")
            history.close()  # Failed loads released the writer lock.
            alias = path.parent / "alias.json"
            alias.symlink_to(path)
            with self.assertRaises(OSError):
                session.History("alias")


if __name__ == "__main__":
    unittest.main(verbosity=2)
