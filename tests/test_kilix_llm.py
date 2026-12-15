"""kilix-llm ownership and stream boundaries with a fake kilix-llm; no model, no inference."""
import contextlib
import http.server
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "session"))
import kilix_avatar_kilix_llm as kilix_llm
import kilix_avatar_session as session

MODEL = "qwen-0.8b-no-loop-02"
SIZE = kilix_llm.MODELS[MODEL]["size"]

# Like kilix-llm's checkout launcher under uv, the fake stays the parent of
# the server process it starts, so stopping must reach the whole group.
LAUNCHER = r'''
import json, os, subprocess, sys, time
with open(os.environ["FAKE_KILIX_LLM_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
mode = os.environ.get("FAKE_KILIX_LLM_MODE", "ok")
if sys.argv[1] == "path":
    if mode == "path-fail":
        sys.stderr.write("usage: kilix-llm path\nkilix-llm path: error: argument --model-id: "
                         "invalid choice: 'qwen-0.8b-no-loop-02'\n")
        sys.exit(2)
    if mode == "path-stall":
        with open(os.environ["FAKE_KILIX_LLM_PIDS"], "a") as handle:
            handle.write(f"{os.getpid()}\n")
        time.sleep(60)
    print(os.path.join(os.environ["FAKE_KILIX_LLM_STORE"], "qwen-0.8b-no-loop-02.gguf"))
    sys.exit(0)
if sys.argv[1] == "build":
    if mode == "build-fail":
        sys.stderr.write("kilix-llm: cannot build yet - missing: cmake\n")
        sys.exit(4)
    if mode == "build-stall":
        with open(os.environ["FAKE_KILIX_LLM_PIDS"], "a") as handle:
            handle.write(f"{os.getpid()}\n")
        time.sleep(60)
    sys.exit(0)
if sys.argv[1] != "serve":
    sys.exit(9)
if mode == "fail":
    sys.stderr.write("kilix-llm: llama-server is not built (/runtime/llama-server missing).\n"
                     "Build the vendored runtime:  kilix-llm build --backend cpu\n")
    sys.exit(4)
port = sys.argv[sys.argv.index("--port") + 1]
server = subprocess.Popen([sys.executable, "-I", os.environ["FAKE_KILIX_LLM_SERVER"], port, mode])
with open(os.environ["FAKE_KILIX_LLM_PIDS"], "a") as handle:
    handle.write(f"{os.getpid()} {server.pid}\n")
sys.exit(server.wait())
'''

SERVER = r'''
import http.server, json, os, signal, sys, time
port, mode = int(sys.argv[1]), sys.argv[2]
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "stall":
    while True:
        time.sleep(1)
polls = []

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        polls.append(self.path)
        ready = self.path == "/health" and len(polls) > 2
        body = b'{"status":"ok"}' if ready else b'{"error":{"code":503,"message":"Loading model"}}'
        self.send_response(200 if ready else 503)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(os.environ["FAKE_KILIX_LLM_REQUESTS"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"path": self.path, "payload": payload}) + "\n")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for delta, finish in (({"role": "assistant"}, None), ({"reasoning_content": "hidden"}, None),
                              ({"content": "Hello, "}, None), ({"content": "猫."}, None), ({}, "stop")):
            self.wfile.write(b"data: " + json.dumps({"choices": [
                {"delta": delta, "finish_reason": finish}]}).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")

http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
'''


def alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


def wait_for(condition, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def model_file(path, size=SIZE):
    with open(path, "wb") as handle:
        handle.truncate(size)  # Sparse: the right length without model data.
    return str(path)


class FakeKilixLlm:
    """A temporary kilix-llm executable that records every invocation."""

    def __init__(self, root):
        self.root = Path(root)
        self.executable = self.root / "bin/kilix-llm"
        self.executable.parent.mkdir()
        self.executable.write_text(f"#!{sys.executable} -I\n{LAUNCHER}", encoding="utf-8")
        self.executable.chmod(0o755)
        (self.root / "server.py").write_text(SERVER, encoding="utf-8")
        self.store = self.root / "store"
        self.store.mkdir()
        self.log = self.root / "invocations.jsonl"
        self.pids = self.root / "pids"
        self.requests = self.root / "requests.jsonl"
        self.env = {"KILIX_LLM": str(self.executable), "FAKE_KILIX_LLM_LOG": str(self.log),
                    "FAKE_KILIX_LLM_SERVER": str(self.root / "server.py"),
                    "FAKE_KILIX_LLM_STORE": str(self.store), "FAKE_KILIX_LLM_PIDS": str(self.pids),
                    "FAKE_KILIX_LLM_REQUESTS": str(self.requests)}

    def all_invocations(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def invocations(self):
        """Everything but the first-use `build --if-needed` that precedes each serve."""
        return [call for call in self.all_invocations() if call[0] != "build"]

    def builds(self):
        return [call for call in self.all_invocations() if call[0] == "build"]

    def processes(self):
        if not self.pids.exists():
            return []
        return [int(pid) for line in self.pids.read_text().splitlines() for pid in line.split()]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="avatar-kilix-llm-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = FakeKilixLlm(self.root)
        environment = mock.patch.dict(os.environ, self.fake.env)
        environment.start()
        self.addCleanup(environment.stop)
        for name in ("KILIX_LLM_HOME", "KILIX_LLM_PREFIX", "KILIX_AVATAR_LLM_GPU_LAYERS", "FAKE_KILIX_LLM_MODE"):
            os.environ.pop(name, None)

    def runtime(self, model_file=None):
        runtime = kilix_llm.KilixLlmRuntime(MODEL, model_file)
        self.addCleanup(runtime.close)
        return runtime

    def shared_qwen(self):
        model_id = kilix_llm.QWEN
        file = self.fake.store / "assets" / model_id / kilix_llm.QWEN_FILE
        file.parent.mkdir(parents=True)
        model_file(file, 2_740_937_888)
        command = self.fake.executable.with_name("kilix")
        command.write_text(f"#!{sys.executable} -I\n" + """
import json, os, sys
if sys.argv[1:] == ["models", "verify", "qwen3.5-4b-q4km"]:
    print(os.environ["FAKE_QWEN_RECORD"])
    sys.exit(int(os.getenv("FAKE_QWEN_EXIT", "0")))
if sys.argv[1] != "llama":
    sys.exit(81)
os.execv(os.environ["KILIX_LLM"], ["kilix-llm", *sys.argv[2:]])
""")
        command.chmod(0o755)
        env = {"PATH": str(command.parent) + os.pathsep + os.environ["PATH"],
               "FAKE_QWEN_RECORD": json.dumps(dict(verified=model_id, root=str(self.fake.store),
                                                   manifest_digest=kilix_llm.QWEN_MANIFEST,
                                                   declared_files_verified=2))}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        return file

    def test_qwen_4b_serves_the_verified_file_with_full_context(self):
        path = self.shared_qwen()
        backend = session.LocalKilixLlm(kilix_llm.QWEN)
        self.addCleanup(backend.close)
        self.assertEqual(backend.models(session.Request()), [kilix_llm.QWEN])
        response = backend.stream(kilix_llm.QWEN, [{"role": "user", "content": "Hello"}], session.Request())
        self.assertEqual("".join(response), "Hello, 猫.")
        argv, = self.fake.invocations()
        for key, wanted in (("--model", str(path)), ("--model-id", kilix_llm.QWEN),
                            ("--ctx", "32768"), ("--host", "127.0.0.1")):
            self.assertEqual(argv[argv.index(key) + 1], wanted)

    def test_qwen_4b_refuses_unverified_or_different_files_before_build(self):
        path = self.shared_qwen()
        runtime = kilix_llm.KilixLlmRuntime(kilix_llm.QWEN, str(path))
        self.addCleanup(runtime.close)
        with mock.patch.dict(os.environ, FAKE_QWEN_EXIT="2"):
            with self.assertRaisesRegex(RuntimeError, "kilix models install"):
                runtime.start(session.Request())
        with mock.patch.dict(os.environ, FAKE_QWEN_RECORD="{}"):
            with self.assertRaisesRegex(RuntimeError, "revision"):
                runtime.start(session.Request())
        other = kilix_llm.KilixLlmRuntime(kilix_llm.QWEN, str(self.root / "other.gguf"))
        self.addCleanup(other.close)
        with self.assertRaisesRegex(RuntimeError, "shared Qwen file"):
            other.start(session.Request())
        path.write_bytes(b"short")
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            runtime.start(session.Request())
        self.assertEqual(self.fake.all_invocations(), [])

    def test_serve_argv_is_cpu_without_thinking_and_child_is_resident(self):
        path = model_file(self.root / "installed.gguf")
        runtime = self.runtime(path)
        url = runtime.start(session.Request())
        self.assertEqual(runtime.start(session.Request()), url)
        self.assertEqual(self.fake.invocations(), [[
            "serve", "--model-id", MODEL, "--host", "127.0.0.1", "--port", str(runtime.port),
            "--model", path, "--gpu-layers", "0"]])
        self.assertEqual(url, f"http://127.0.0.1:{runtime.port}")
        self.assertTrue(all(alive(pid) for pid in self.fake.processes()))

    def test_relative_model_file_is_passed_as_an_absolute_path(self):
        model_file(self.root / "relative.gguf")
        with contextlib.chdir(self.root):
            runtime = kilix_llm.KilixLlmRuntime(MODEL, "relative.gguf")
        self.addCleanup(runtime.close)
        runtime.start(session.Request())
        argv = self.fake.invocations()[0]
        self.assertEqual(argv[argv.index("--model") + 1], str(self.root / "relative.gguf"))

    def test_gpu_layers_are_an_explicit_opt_in(self):
        path = model_file(self.root / "installed.gguf")
        with mock.patch.dict(os.environ, {"KILIX_AVATAR_LLM_GPU_LAYERS": "99"}):
            self.runtime(path).start(session.Request())
        argv = self.fake.invocations()[0]
        self.assertEqual(argv[argv.index("--gpu-layers") + 1], "99")
        self.assertNotIn("--think", argv)
        for value in ("-1", "all", "1000", ""):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"KILIX_AVATAR_LLM_GPU_LAYERS": value}):
                with self.assertRaisesRegex(RuntimeError, "KILIX_AVATAR_LLM_GPU_LAYERS"):
                    self.runtime(path).start(session.Request())
        self.assertEqual(len(self.fake.invocations()), 1)

    def test_store_fallback_asks_kilix_llm_path(self):
        stored = model_file(self.fake.store / f"{MODEL}.gguf")
        runtime = self.runtime()
        runtime.start(session.Request())
        calls = self.fake.invocations()
        self.assertEqual(calls[0], ["path", "--model-id", MODEL])
        self.assertEqual(calls[1][0], "serve")
        self.assertEqual(calls[1][calls[1].index("--model") + 1], stored)
        self.assertEqual(len(calls), 2)

    def test_missing_or_wrong_size_file_is_refused_without_download(self):
        cases = {"missing": (None, "is missing"),
                 "short": (SIZE - 1, f"{SIZE - 1} bytes, expected {SIZE}"),
                 "long": (SIZE + 1, f"{SIZE + 1} bytes, expected {SIZE}")}
        for name, (size, message) in cases.items():
            with self.subTest(name):
                path = self.root / f"{name}.gguf"
                if size is not None:
                    model_file(path, size)
                with self.assertRaises(RuntimeError) as caught:
                    self.runtime(str(path)).start(session.Request())
                text = str(caught.exception)
                self.assertIn(message, text)
                self.assertIn(f"kilix models install {MODEL}", text)
                self.assertNotIn("pull", text)
        (self.root / "directory.gguf").mkdir()
        with self.assertRaisesRegex(RuntimeError, "not a model file"):
            self.runtime(str(self.root / "directory.gguf")).start(session.Request())
        with self.assertRaisesRegex(RuntimeError, f"is missing.*kilix models install {MODEL}"):
            self.runtime().start(session.Request())
        self.assertEqual(self.fake.invocations(), [["path", "--model-id", MODEL]])

    def test_kilix_llm_errors_are_reported(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "path-fail"
        with self.assertRaisesRegex(RuntimeError, "status 2.*invalid choice"):
            self.runtime().start(session.Request())
        os.environ["FAKE_KILIX_LLM_MODE"] = "fail"
        with self.assertRaisesRegex(RuntimeError, r"status 4.*kilix-llm build --backend cpu"):
            self.runtime(model_file(self.root / "installed.gguf")).start(session.Request())

    def test_executable_resolution_order(self):
        def tool(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("#!/bin/sh\nexit 0\n")
            path.chmod(0o755)
            return str(path)
        explicit = tool(self.root / "explicit/kilix-llm")
        checkout = tool(self.root / "checkout/kilix-llm")
        on_path = tool(self.root / "path/kilix-llm")
        local = tool(self.root / "home/.local/bin/kilix-llm")
        environment = {"KILIX_LLM": explicit, "KILIX_LLM_HOME": str(self.root / "checkout"),
                       "PATH": str(self.root / "path"), "HOME": str(self.root / "home")}
        with mock.patch.dict(os.environ, environment, clear=True):
            self.assertEqual(kilix_llm.executable(), explicit)
            del os.environ["KILIX_LLM"]
            self.assertEqual(kilix_llm.executable(), checkout)
            del os.environ["KILIX_LLM_HOME"]
            self.assertEqual(kilix_llm.executable(), on_path)
            os.environ["PATH"] = str(self.root / "empty")
            self.assertEqual(kilix_llm.executable(), local)
            prefixed = tool(self.root / "prefix/bin/kilix-llm")
            os.environ["KILIX_LLM_PREFIX"] = str(self.root / "prefix")
            self.assertEqual(kilix_llm.executable(), prefixed)
            os.environ["KILIX_LLM_PREFIX"] = str(self.root / "no-prefix")
            self.assertEqual(kilix_llm.executable(), local)
            del os.environ["KILIX_LLM_PREFIX"]
            os.environ["HOME"] = str(self.root / "nowhere")
            with self.assertRaisesRegex(RuntimeError, "kilix-llm is not installed.*KILIX_LLM"):
                kilix_llm.executable()
            # An override that names nothing usable fails; it never falls through.
            os.environ.update(HOME=str(self.root / "home"), KILIX_LLM_HOME=str(self.root / "checkout"))
            for value in ("explicit/kilix-llm", str(self.root / "missing"), str(self.root / "explicit")):
                os.environ["KILIX_LLM"] = value
                with self.assertRaisesRegex(RuntimeError, "^KILIX_LLM must"):
                    kilix_llm.executable()
            del os.environ["KILIX_LLM"]
            for value in ("checkout", str(self.root / "path/../explicit/none")):
                os.environ["KILIX_LLM_HOME"] = value
                with self.assertRaisesRegex(RuntimeError, "^KILIX_LLM_HOME must"):
                    kilix_llm.executable()

    def start_in_background(self, runtime, request):
        outcome = {}

        def run():
            try:
                outcome["url"] = runtime.start(request)
            except BaseException as error:
                outcome["error"] = error
        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return worker, outcome

    def test_cancel_during_load_stops_the_owned_group(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "stall"
        runtime = self.runtime(model_file(self.root / "installed.gguf"))
        request = session.Request()
        worker, outcome = self.start_in_background(runtime, request)
        self.assertTrue(wait_for(lambda: len(self.fake.processes()) == 2))
        request.cancel()
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertIsInstance(outcome.get("error"), session.Cancelled)
        self.assertIsNone(runtime.process)
        self.assertTrue(wait_for(lambda: not any(alive(pid) for pid in self.fake.processes())))

    def test_cancel_while_asking_for_the_store_path(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "path-stall"
        runtime = self.runtime()
        request = session.Request()
        worker, outcome = self.start_in_background(runtime, request)
        self.assertTrue(wait_for(lambda: len(self.fake.processes()) == 1))
        request.cancel()
        worker.join(timeout=3)
        self.assertIsInstance(outcome.get("error"), session.Cancelled)
        self.assertTrue(wait_for(lambda: not alive(self.fake.processes()[0])))
        self.assertEqual([call[0] for call in self.fake.invocations()], ["path"])

    def test_close_during_load_stops_child_and_refuses_restart(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "stall"
        runtime = self.runtime(model_file(self.root / "installed.gguf"))
        worker, outcome = self.start_in_background(runtime, session.Request())
        self.assertTrue(wait_for(lambda: len(self.fake.processes()) == 2))
        runtime.close()
        worker.join(timeout=3)
        self.assertRegex(str(outcome.get("error")), "session has closed")
        self.assertFalse(any(alive(pid) for pid in self.fake.processes()))
        with self.assertRaisesRegex(RuntimeError, "session has closed"):
            runtime.start(session.Request())
        self.assertEqual(len(self.fake.invocations()), 1)

    def test_build_runs_before_serve_on_the_matching_backend(self):
        path = model_file(self.root / "installed.gguf")
        self.runtime(path).start(session.Request())
        self.assertEqual(self.fake.builds(), [["build", "--backend", "cpu", "--if-needed"]])
        self.assertEqual([call[0] for call in self.fake.all_invocations()], ["build", "serve"])
        with mock.patch.dict(os.environ, {"KILIX_AVATAR_LLM_GPU_LAYERS": "99"}):
            self.runtime(path).start(session.Request())
        self.assertEqual(self.fake.builds()[-1], ["build", "--backend", "vulkan", "--if-needed"])

    def test_missing_model_is_refused_before_any_build(self):
        with self.assertRaisesRegex(RuntimeError, "is missing"):
            self.runtime(str(self.root / "absent.gguf")).start(session.Request())
        self.assertEqual(self.fake.all_invocations(), [])

    def test_failed_build_is_reported_and_serve_never_starts(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "build-fail"
        with self.assertRaisesRegex(RuntimeError, r"could not build its cpu runtime .*status 4.*missing: cmake"):
            self.runtime(model_file(self.root / "installed.gguf")).start(session.Request())
        self.assertEqual(self.fake.invocations(), [])

    def test_slow_build_announces_once_and_cancel_stops_it(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "build-stall"
        runtime = self.runtime(model_file(self.root / "installed.gguf"))
        notices = []
        runtime.status = notices.append
        request = session.Request()
        with mock.patch.object(kilix_llm, "BUILD_NOTICE_AFTER", 0.2):
            worker, outcome = self.start_in_background(runtime, request)
            self.assertTrue(wait_for(lambda: len(notices) == 1 and len(self.fake.processes()) == 1))
            request.cancel()
            worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertIsInstance(outcome.get("error"), session.Cancelled)
        self.assertEqual(notices, ["Building kilix-llm's CPU runtime for first use (a few minutes, once)..."])
        self.assertTrue(wait_for(lambda: not alive(self.fake.processes()[0])))
        self.assertEqual(self.fake.invocations(), [])

    def test_close_stops_launcher_and_server_and_removes_log(self):
        runtime = self.runtime(model_file(self.root / "installed.gguf"))
        runtime.start(session.Request())
        directory = Path(runtime.directory.name)
        self.assertTrue((directory / "kilix-llm-serve.log").is_file())
        pids = self.fake.processes()
        runtime.close()
        runtime.close()
        self.assertFalse(any(alive(pid) for pid in pids))
        self.assertFalse(directory.exists())

    def test_stop_escalates_and_reaches_a_server_that_outlives_its_launcher(self):
        os.environ["FAKE_KILIX_LLM_MODE"] = "stubborn"
        runtime = self.runtime(model_file(self.root / "installed.gguf"))
        runtime.start(session.Request())
        launcher, server = self.fake.processes()
        with mock.patch.object(kilix_llm, "STOP_TIMEOUT", 0.3):
            runtime.close()
        self.assertFalse(alive(launcher))
        self.assertTrue(wait_for(lambda: not alive(server), 2))

    def test_unreaped_zombie_does_not_hold_shutdown(self):
        # An orphan adopted by a subreaper that never reaps it stays a zombie
        # in the group; killpg still finds it, but nothing is left to stop.
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   start_new_session=True)
        self.addCleanup(process.wait)
        self.assertTrue(kilix_llm.group_alive(process.pid))
        os.kill(process.pid, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not alive(process.pid)))
        os.killpg(process.pid, 0)
        self.assertFalse(kilix_llm.group_alive(process.pid))

    def test_exited_child_is_replaced_on_next_use(self):
        runtime = self.runtime(model_file(self.root / "installed.gguf"))
        runtime.start(session.Request())
        os.killpg(runtime.process.pid, signal.SIGKILL)
        self.assertTrue(wait_for(lambda: runtime.process.poll() is not None))
        runtime.start(session.Request())
        self.assertEqual([call[0] for call in self.fake.invocations()], ["serve", "serve"])
        launcher, server = self.fake.processes()[2:]
        self.assertTrue(alive(launcher) and alive(server))


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.server.payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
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
        if prompt == "late":
            event({"content": "more"})
        self.wfile.write(b"data: [DONE]\n\n")


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.waiting = threading.Event()
        self.server.disconnected = threading.Event()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.runtime = mock.Mock(model_id=MODEL)
        self.runtime.start.return_value = f"http://127.0.0.1:{self.server.server_port}"
        with mock.patch.object(session, "KilixLlmRuntime", return_value=self.runtime) as runtime:
            self.backend = session.LocalKilixLlm(MODEL, "/models/installed.gguf")
        runtime.assert_called_once_with(MODEL, "/models/installed.gguf")

    def tearDown(self):
        self.backend.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def stream(self, prompt, request=None):
        return self.backend.stream(MODEL, [{"role": "user", "content": prompt}], request or session.Request())

    def test_complete_content_uses_catalogue_sampler(self):
        self.assertEqual(self.backend.models(session.Request()), [MODEL])
        self.assertEqual("".join(self.stream("hello")), "Hello, 猫.")
        self.assertEqual(self.server.payload, {"model": MODEL, "stream": True, "max_tokens": 2048,
                                               "messages": [{"role": "user", "content": "hello"}]})
        with self.assertRaisesRegex(session.SessionError, "open a new session"):
            list(self.backend.stream("bonsai-8b", [], session.Request()))

    def test_incomplete_oversized_or_late_reply_is_not_accepted(self):
        for prompt in ("length", "truncated", "oversized", "late"):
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


class HelperTests(unittest.TestCase):
    """The real session helper with the fake kilix-llm, end to end."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="avatar-kilix-llm-helper-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = FakeKilixLlm(self.root)
        self.env = dict(os.environ, **self.fake.env, XDG_CONFIG_HOME=str(self.root / "config"),
                        XDG_STATE_HOME=str(self.root / "state"))
        for name in ("KILIX_LLM_HOME", "KILIX_LLM_PREFIX", "KILIX_AVATAR_LLM_GPU_LAYERS", "FAKE_KILIX_LLM_MODE"):
            self.env.pop(name, None)

    def helper(self, *extra):
        parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        parent.settimeout(10)
        process = subprocess.Popen([sys.executable, "-B", str(SOURCE / "session/kilix_avatar_session.py"),
                                    "--fd", str(child.fileno()), "--no-voice", *extra],
                                   pass_fds=(child.fileno(),), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=self.env)
        child.close()

        def cleanup():
            parent.close()
            if process.poll() is None:
                process.kill()
            with contextlib.suppress(ValueError):
                process.communicate(timeout=5)
        self.addCleanup(cleanup)
        return parent, process

    @staticmethod
    def until(channel, kind):
        seen = []
        while True:
            raw = channel.recv(session.MAX_PACKET + 17)
            if not raw:
                raise AssertionError(f"Helper disconnected after {seen}")
            seen.append(session.unpack(raw))
            if seen[-1][0] == kind:
                return seen
            if seen[-1][0] == session.ERROR:
                raise AssertionError(seen[-1])

    def test_model_file_chat_then_shutdown_stops_kilix_llm(self):
        path = model_file(self.root / "installed.gguf")
        channel, process = self.helper("--model", MODEL, "--model-file", path)
        self.assertEqual(self.until(channel, session.READY)[-1][2], MODEL)
        channel.send(session.packet(session.SUBMIT, 1, "hello"))
        events = self.until(channel, session.DONE)
        self.assertEqual("".join(text for kind, _, text in events if kind == session.DELTA), "Hello, 猫.")
        request = json.loads(self.fake.requests.read_text(encoding="utf-8"))
        self.assertEqual(request["path"], "/v1/chat/completions")
        self.assertEqual(request["payload"]["messages"][0]["role"], "system")
        self.assertNotIn("temperature", request["payload"])
        pids = self.fake.processes()
        channel.send(session.packet(session.SHUTDOWN, 2))
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertFalse(any(alive(pid) for pid in pids))
        self.assertEqual([call[0] for call in self.fake.invocations()], ["serve"])

    def test_missing_file_reports_installers_and_retry_finds_it(self):
        path = self.root / "later.gguf"
        channel, process = self.helper("--model", MODEL, "--model-file", str(path))
        error = self.until(channel, session.ERROR)[-1]
        self.assertIn(f"kilix models install {MODEL}", error[2])
        self.assertNotIn("pull", error[2])
        model_file(path)
        channel.send(session.packet(session.REFRESH, 1))
        self.assertEqual(self.until(channel, session.READY)[-1][2], MODEL)
        channel.send(session.packet(session.SHUTDOWN, 2))
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertEqual([call[0] for call in self.fake.invocations()], ["serve"])

    def test_model_file_requires_a_kilix_llm_model(self):
        for extra in (("--model-file", "/x.gguf"), ("--model", "qwen3:0.6b", "--model-file", "/x.gguf"),
                      ("--ollama", "http://127.0.0.1:11434", "--model", MODEL, "--model-file", "/x.gguf")):
            with self.subTest(extra=extra):
                _, process = self.helper(*extra)
                _, error = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 2)
                self.assertIn(b"--model-file requires a kilix-llm --model", error)
        self.assertEqual(self.fake.invocations(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
