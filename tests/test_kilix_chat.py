"""kilix-chat ownership for text diffusion models, with a fake kilix-chat; no model, no inference."""
import contextlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE / "session"))
import kilix_avatar_kilix_chat as kilix_chat
import kilix_avatar_session as session

MODEL = "d3llm-llada"
FILE = kilix_chat.MODELS[MODEL]["file"]
SIZE = kilix_chat.MODELS[MODEL]["size"]

# The fake is kilix-chat itself: it records its argv and answers Ollama's
# /api/version, /api/tags and /api/chat on the port it was given.
FAKE = r'''
import http.server, json, os, signal, sys, time
with open(os.environ["FAKE_KILIX_CHAT_LOG"], "a", encoding="utf-8") as handle:
    handle.write(json.dumps(sys.argv[1:]) + "\n")
with open(os.environ["FAKE_KILIX_CHAT_PIDS"], "a") as handle:
    handle.write(f"{os.getpid()}\n")
mode = os.environ.get("FAKE_KILIX_CHAT_MODE", "ok")
if mode == "fail":
    sys.stderr.write("kilix-chat: llama-diffusion-cli not found\n")
    sys.exit(4)
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
if mode == "stall":
    while True:
        time.sleep(1)
argv = sys.argv[1:]
port = int(argv[argv.index("--port") + 1])
alias = argv[argv.index("--alias") + 1]

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/version":
            self.reply({"version": "0.40.0"})
        elif self.path == "/api/tags":
            self.reply({"models": [{"name": alias, "model": alias, "size": 1}]})
        else:
            self.send_error(404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open(os.environ["FAKE_KILIX_CHAT_REQUESTS"], "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"path": self.path, "payload": payload}) + "\n")
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.end_headers()
        if mode == "gpu-full":
            lines = [{"error": "There is not enough free GPU memory for " + alias + "."}]
        else:
            lines = [{"model": alias, "message": {"role": "assistant", "content": ""}, "done": False},
                     {"model": alias, "message": {"role": "assistant", "content": "Hello from d3LLM."},
                      "done": False},
                     {"model": alias, "message": {"role": "assistant", "content": ""}, "done": True,
                      "done_reason": "stop"}]
        for line in lines:
            self.wfile.write(json.dumps(line).encode() + b"\n")

http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
'''


def alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


def model_file(path, size=SIZE):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        handle.truncate(size)  # Sparse: the right length without model data.
    return str(path)


class FakeKilixChat:
    def __init__(self, root):
        self.root = Path(root)
        self.executable = self.root / "bin/kilix-chat"
        self.executable.parent.mkdir()
        self.executable.write_text(f"#!{sys.executable} -I\n{FAKE}", encoding="utf-8")
        self.executable.chmod(0o755)
        self.log = self.root / "invocations.jsonl"
        self.pids = self.root / "pids"
        self.requests = self.root / "requests.jsonl"
        self.folder = self.root / "diffusion"
        self.env = {"KILIX_CHAT": str(self.executable), "FAKE_KILIX_CHAT_LOG": str(self.log),
                    "FAKE_KILIX_CHAT_PIDS": str(self.pids), "FAKE_KILIX_CHAT_REQUESTS": str(self.requests),
                    "PUZZLLM_DIFFUSION_MODELS": str(self.folder)}

    def invocations(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def processes(self):
        if not self.pids.exists():
            return []
        return [int(pid) for pid in self.pids.read_text().split()]


SCRUB = ("KILIX_AVATAR_CHAT_MAX_TOKENS", "KILIX_AVATAR_CHAT_DEVICE", "FAKE_KILIX_CHAT_MODE", "XDG_DATA_HOME")


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="avatar-kilix-chat-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = FakeKilixChat(self.root)
        environment = mock.patch.dict(os.environ, self.fake.env)
        environment.start()
        self.addCleanup(environment.stop)
        for name in SCRUB:
            os.environ.pop(name, None)

    def runtime(self, model_file=None):
        runtime = kilix_chat.KilixChatRuntime(MODEL, model_file)
        self.addCleanup(runtime.close)
        return runtime

    def test_serve_argv_uses_the_shared_diffusion_folder_and_stays_resident(self):
        path = model_file(self.fake.folder / FILE)
        runtime = self.runtime()
        port = runtime.start(session.Request())
        self.assertEqual(runtime.start(session.Request()), port)
        self.assertEqual(self.fake.invocations(), [[
            "--model", path, "--max-tokens", "256", "serve", "--host", "127.0.0.1",
            "--port", str(port), "--alias", MODEL]])
        self.assertTrue(all(alive(pid) for pid in self.fake.processes()))

    def test_xdg_data_home_locates_the_folder_without_the_override(self):
        os.environ.pop("PUZZLLM_DIFFUSION_MODELS")
        path = model_file(self.root / "data/puzzllm/diffusion" / FILE)
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(self.root / "data")}):
            self.runtime().start(session.Request())
        argv = self.fake.invocations()[0]
        self.assertEqual(argv[argv.index("--model") + 1], path)

    def test_model_file_overrides_the_folder_as_an_absolute_path(self):
        model_file(self.root / "elsewhere.gguf")
        with contextlib.chdir(self.root):
            runtime = kilix_chat.KilixChatRuntime(MODEL, "elsewhere.gguf")
        self.addCleanup(runtime.close)
        runtime.start(session.Request())
        argv = self.fake.invocations()[0]
        self.assertEqual(argv[argv.index("--model") + 1], str(self.root / "elsewhere.gguf"))

    def test_reply_length_and_device_are_bounded_opt_ins(self):
        model_file(self.fake.folder / FILE)
        with mock.patch.dict(os.environ, {"KILIX_AVATAR_CHAT_MAX_TOKENS": "64",
                                          "KILIX_AVATAR_CHAT_DEVICE": "Vulkan1"}):
            self.runtime().start(session.Request())
        argv = self.fake.invocations()[0]
        self.assertEqual(argv[argv.index("--max-tokens") + 1], "64")
        self.assertEqual(argv[argv.index("--device") + 1], "Vulkan1")
        self.assertLess(argv.index("--device"), argv.index("serve"))
        for name, value in (("KILIX_AVATAR_CHAT_MAX_TOKENS", "7"), ("KILIX_AVATAR_CHAT_MAX_TOKENS", "4097"),
                            ("KILIX_AVATAR_CHAT_MAX_TOKENS", "lots"), ("KILIX_AVATAR_CHAT_DEVICE", "--evil"),
                            ("KILIX_AVATAR_CHAT_DEVICE", "Vulkan 1")):
            with self.subTest(name=name, value=value), mock.patch.dict(os.environ, {name: value}):
                with self.assertRaisesRegex(RuntimeError, name):
                    self.runtime().start(session.Request())
        self.assertEqual(len(self.fake.invocations()), 1)

    def test_missing_wrong_size_or_symlinked_file_is_refused_before_kilix_chat_runs(self):
        target = self.fake.folder / FILE
        with self.assertRaisesRegex(RuntimeError, "is missing.*Downloads page"):
            self.runtime().start(session.Request())
        model_file(target, SIZE - 1)
        with self.assertRaisesRegex(RuntimeError, f"{SIZE - 1} bytes, expected {SIZE}"):
            self.runtime().start(session.Request())
        target.unlink()
        real = model_file(self.root / "real.gguf")
        target.symlink_to(real)
        with self.assertRaisesRegex(RuntimeError, "is not a model file"):
            self.runtime().start(session.Request())
        self.assertEqual(self.fake.invocations(), [])

    def test_a_failed_start_reports_kilix_chat_output(self):
        model_file(self.fake.folder / FILE)
        with mock.patch.dict(os.environ, {"FAKE_KILIX_CHAT_MODE": "fail"}):
            with self.assertRaisesRegex(RuntimeError, r"status 4\): kilix-chat: llama-diffusion-cli not found"):
                self.runtime().start(session.Request())

    def test_executable_must_be_absolute_and_runnable(self):
        model_file(self.fake.folder / FILE)
        # The relative name exists in the working directory, so only the
        # absolute-path rule can refuse it.
        for value in ("kilix-chat", "./kilix-chat", str(self.root / "missing")):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"KILIX_CHAT": value}), \
                    contextlib.chdir(self.fake.executable.parent):
                with self.assertRaisesRegex(RuntimeError, "KILIX_CHAT must name"):
                    self.runtime().start(session.Request())
        self.assertEqual(self.fake.invocations(), [])

    def test_cancel_while_waiting_stops_the_owned_group(self):
        model_file(self.fake.folder / FILE)
        request = session.Request()
        with mock.patch.dict(os.environ, {"FAKE_KILIX_CHAT_MODE": "stall"}):
            runtime = self.runtime()
            timer = __import__("threading").Timer(0.5, request.cancel)
            timer.start()
            self.addCleanup(timer.cancel)
            with self.assertRaises(session.Cancelled):
                runtime.start(request)
        self.assertTrue(self.fake.processes())
        deadline = time.monotonic() + 5
        while any(alive(pid) for pid in self.fake.processes()) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(any(alive(pid) for pid in self.fake.processes()))

    def test_close_stops_even_a_server_that_ignores_sigterm(self):
        model_file(self.fake.folder / FILE)
        with mock.patch.dict(os.environ, {"FAKE_KILIX_CHAT_MODE": "stubborn"}):
            runtime = self.runtime()
            runtime.start(session.Request())
        pids = self.fake.processes()
        self.assertTrue(pids and all(alive(pid) for pid in pids))
        runtime.close()
        self.assertFalse(any(alive(pid) for pid in pids))
        with self.assertRaisesRegex(RuntimeError, "closed"):
            runtime.start(session.Request())


class BackendTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="avatar-kilix-chat-backend-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = FakeKilixChat(self.root)
        environment = mock.patch.dict(os.environ, self.fake.env)
        environment.start()
        self.addCleanup(environment.stop)
        for name in SCRUB:
            os.environ.pop(name, None)
        model_file(self.fake.folder / FILE)

    def backend(self):
        backend = session.LocalKilixChat(MODEL)
        self.addCleanup(backend.close)
        return backend

    def test_lists_and_streams_through_the_owned_server_never_the_system_ollama(self):
        backend = self.backend()
        self.assertEqual(backend.ollama.port, 0)
        self.assertEqual(backend.models(session.Request()), [MODEL])
        self.assertEqual(backend.ollama.port, backend.runtime.port)
        self.assertNotEqual(backend.ollama.port, 11434)
        text = "".join(backend.stream(MODEL, [{"role": "user", "content": "hi"}], session.Request()))
        self.assertEqual(text, "Hello from d3LLM.")
        request = json.loads(self.fake.requests.read_text(encoding="utf-8"))
        self.assertEqual(request["path"], "/api/chat")
        self.assertEqual(request["payload"]["model"], MODEL)
        self.assertNotIn("num_gpu", request["payload"]["options"])

    def test_a_server_that_exited_is_restarted_for_the_next_reply(self):
        backend = self.backend()
        backend.models(session.Request())
        first = backend.runtime.port
        backend.runtime.stop()
        text = "".join(backend.stream(MODEL, [{"role": "user", "content": "hi"}], session.Request()))
        self.assertEqual(text, "Hello from d3LLM.")
        self.assertEqual(len(self.fake.invocations()), 2)
        self.assertEqual(backend.ollama.port, backend.runtime.port)
        self.assertTrue(first)

    def test_a_kilix_chat_error_reaches_the_user(self):
        os.environ["FAKE_KILIX_CHAT_MODE"] = "gpu-full"
        backend = self.backend()
        backend.models(session.Request())
        with self.assertRaisesRegex(session.SessionError,
                                    "could not finish the response: There is not enough free GPU memory"):
            "".join(backend.stream(MODEL, [{"role": "user", "content": "hi"}], session.Request()))

    def test_a_foreign_ollama_error_is_still_not_shown(self):
        self.assertFalse(session.LocalOllama("http://127.0.0.1:11434").error_detail)

    def test_another_model_name_is_refused(self):
        backend = self.backend()
        with self.assertRaisesRegex(session.SessionError, "This session uses d3llm-llada"):
            "".join(backend.stream("qwen3:0.6b", [], session.Request()))
        self.assertEqual(self.fake.invocations(), [])


class HelperTests(unittest.TestCase):
    """The real session helper with the fake kilix-chat, end to end."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="avatar-kilix-chat-helper-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fake = FakeKilixChat(self.root)
        self.env = dict(os.environ, **self.fake.env, XDG_CONFIG_HOME=str(self.root / "config"),
                        XDG_STATE_HOME=str(self.root / "state"))
        for name in SCRUB:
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

    def test_d3llm_chat_then_shutdown_stops_kilix_chat(self):
        model_file(self.fake.folder / FILE)
        channel, process = self.helper("--model", MODEL)
        self.assertEqual(self.until(channel, session.READY)[-1][2], MODEL)
        channel.send(session.packet(session.SUBMIT, 1, "hello"))
        events = self.until(channel, session.DONE)
        self.assertEqual("".join(text for kind, _, text in events if kind == session.DELTA), "Hello from d3LLM.")
        pids = self.fake.processes()
        channel.send(session.packet(session.SHUTDOWN, 2))
        self.assertEqual(process.wait(timeout=10), 0)
        self.assertFalse(any(alive(pid) for pid in pids))
        self.assertEqual(len(self.fake.invocations()), 1)

    def test_missing_model_names_the_download_and_retry_finds_it(self):
        channel, process = self.helper("--model", MODEL)
        error = self.until(channel, session.ERROR)[-1]
        self.assertIn("Downloads page", error[2])
        model_file(self.fake.folder / FILE)
        channel.send(session.packet(session.REFRESH, 1))
        self.assertEqual(self.until(channel, session.READY)[-1][2], MODEL)
        channel.send(session.packet(session.SHUTDOWN, 2))
        self.assertEqual(process.wait(timeout=10), 0)

    def test_explicit_ollama_keeps_the_name_on_that_server(self):
        _, process = self.helper("--ollama", "http://127.0.0.1:9", "--model", MODEL, "--model-file", "/x.gguf")
        _, error = process.communicate(timeout=10)
        self.assertEqual(process.returncode, 2)
        self.assertIn(b"--model-file requires a kilix-llm or kilix-chat --model", error)
        self.assertEqual(self.fake.invocations(), [])

    def test_model_file_is_accepted_for_d3llm(self):
        path = model_file(self.root / "mine.gguf")
        channel, process = self.helper("--model", MODEL, "--model-file", path)
        self.assertEqual(self.until(channel, session.READY)[-1][2], MODEL)
        argv = self.fake.invocations()[0]
        self.assertEqual(argv[argv.index("--model") + 1], path)
        channel.send(session.packet(session.SHUTDOWN, 2))
        self.assertEqual(process.wait(timeout=10), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
