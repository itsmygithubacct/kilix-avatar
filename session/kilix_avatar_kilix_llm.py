"""Own a local kilix-llm server for one Avatar session; weights are never fetched."""
from __future__ import annotations

import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import stat
import subprocess
import tempfile
import threading
import time

# Catalogue entries Avatar serves through `kilix-llm serve`. kilix-llm checks
# the size again; Avatar checks first so a missing file names its installers.
QWEN = "qwen3.5-4b-q4km"
QWEN_FILE = "Qwen3.5-4B-Q4_K_M.gguf"
QWEN_MANIFEST = "555b4751e90246426c9b1d98fc5a86966c29cd566da1d770f72d003203366587"
MODELS = {
    QWEN: {"title": "Qwen3.5-4B Q4_K_M", "size": 2_740_937_888, "context": 32768},
    "qwen-0.8b-no-loop-02": {"title": "Qwen3.5 0.8B no-loop 02", "size": 833592416},
}
LOAD_TIMEOUT = 300.0
# Provisioning compiles nothing: the first start builds kilix-llm's runtime,
# which takes minutes on a small CPU. Later starts find it current at once.
BUILD_TIMEOUT = 3600.0
BUILD_NOTICE_AFTER = 1.0
PATH_TIMEOUT = 30.0
STOP_TIMEOUT = 5.0


def executable() -> str:
    """KILIX_LLM, KILIX_LLM_HOME's launcher, PATH, $KILIX_LLM_PREFIX/bin, then ~/.local/bin."""
    override = os.environ.get("KILIX_LLM")
    if override:
        path = Path(override)
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise RuntimeError("KILIX_LLM must name the absolute path of an executable kilix-llm")
    home = os.environ.get("KILIX_LLM_HOME")
    if home:
        path = Path(home) / "kilix-llm"
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise RuntimeError("KILIX_LLM_HOME must name an absolute kilix-llm checkout with its kilix-llm launcher")
    found = shutil.which("kilix-llm")
    if found:
        return os.path.abspath(found)
    # kilix-95 finds kilix-llm the same way: PATH, its install prefix, ~/.local/bin.
    prefix = os.environ.get("KILIX_LLM_PREFIX")
    for local in ([Path(prefix).expanduser() / "bin/kilix-llm"] if prefix else []) + [
            Path.home() / ".local/bin/kilix-llm"]:
        if local.is_absolute() and local.is_file() and os.access(local, os.X_OK):
            return str(local)
    raise RuntimeError("kilix-llm is not installed: it is not on PATH or in ~/.local/bin. "
                       "Install kilix-llm, or set KILIX_LLM to its absolute executable path.")


def gpu_layers() -> int:
    """CPU by default, matching Avatar's CPU-only memory sizing."""
    value = os.environ.get("KILIX_AVATAR_LLM_GPU_LAYERS", "0")
    if not re.fullmatch(r"[0-9]{1,3}", value):
        raise RuntimeError("KILIX_AVATAR_LLM_GPU_LAYERS must be a whole number from 0 to 999; 0 keeps kilix-llm on CPU")
    return int(value)


def check_file(model_id: str, path: str) -> str:
    record = MODELS[model_id]
    repair = ("Install it with the model wizard "
              f"(kilix models install {model_id}). Avatar never downloads models.")
    try:
        info = os.stat(path)
    except FileNotFoundError:
        raise RuntimeError(f"{record['title']} is not installed: {path} is missing. {repair}") from None
    except OSError as error:
        raise RuntimeError(f"Cannot read {path}: {error.strerror}. {repair}") from None
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"{path} is not a model file. {repair}")
    if info.st_size != record["size"]:
        raise RuntimeError(f"{path} is {info.st_size} bytes, expected {record['size']}; it is "
                           f"incomplete or a different model. {repair}")
    return path


def free_port() -> int:
    # The kernel chooses; a fixed port could belong to another server.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def healthy(port: int) -> bool:
    # http.client never consults proxy settings, unlike urllib.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        response.read(4096)
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def tail(handle) -> str:
    """The last few bounded log lines, for an error the user can act on."""
    try:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - 2048))
        text = handle.read(2048).decode("utf-8", "replace")
    except OSError:
        return ""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return " ".join(lines[-3:])[-400:]


def group_alive(group: int) -> bool:
    """Whether a member other than a zombie remains in the process group.

    An orphaned member is adopted by init or a subreaper, which may never reap
    it; its zombie still counts for killpg but holds no memory or port.
    """
    try:
        os.killpg(group, 0)
        entries = os.scandir("/proc")
    except OSError:
        return False
    with entries:
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                with open(f"/proc/{entry.name}/stat", "rb") as handle:
                    fields = handle.read().rsplit(b")", 1)[1].split()
                if int(fields[2]) == group and fields[0] not in (b"Z", b"X"):
                    return True
            except (OSError, IndexError, ValueError):
                continue
    return False


def stop_group(process: subprocess.Popen) -> None:
    """Stop an owned child and anything left in its process group.

    kilix-llm's checkout launcher runs through uv, which stays the parent of
    the llama-server that kilix-llm execs and can exit before it.
    """
    deadline = time.monotonic() + STOP_TIMEOUT
    sent = None
    while process.poll() is None or group_alive(process.pid):
        wanted = signal.SIGTERM if time.monotonic() < deadline else signal.SIGKILL
        if sent != wanted:
            try:
                os.killpg(process.pid, wanted)
            except OSError:
                pass
            sent = wanted
        if time.monotonic() > deadline + STOP_TIMEOUT:
            break  # Unkillable; do not hang the session's shutdown.
        time.sleep(0.05)


class KilixLlmRuntime:
    """One resident `kilix-llm serve` child per Avatar, on a free loopback port.

    No download, fixed-port takeover, or global setting change. Thinking stays
    off (no --think); CPU unless KILIX_AVATAR_LLM_GPU_LAYERS opts in. Startup
    checks for cancellation while resolving and loading.
    """

    def __init__(self, model_id: str, model_file: str | None = None):
        if model_id not in MODELS:
            raise RuntimeError(f"{model_id} is not a kilix-llm model")
        self.model_id = model_id
        self.model_file = None if model_file is None else os.path.abspath(model_file)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.process: subprocess.Popen | None = None
        self.port = 0
        self.directory = None
        # Optional callable for a one-line status while a first-use build runs.
        self.status = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self, request) -> str:
        while not self.lock.acquire(timeout=0.1):
            request.check()
        try:
            def check():
                request.check()
                if self.closed.is_set():
                    raise RuntimeError("kilix-llm session has closed")
            check()
            if self.process is not None and self.process.poll() is None:
                return self.base_url
            self.stop()
            layers = gpu_layers()
            if self.model_id == QWEN:
                program = ["kilix", "llama"]
                # Even an explicit --model-file cannot skip receipt verification.
                path = self.store_path(program, check)
                if self.model_file is not None and path != self.model_file:
                    raise RuntimeError("Choose the shared Qwen file verified by Kilix.")
            else:
                program = [executable()]
                path = self.model_file or self.store_path(program, check)
            path = check_file(self.model_id, path)
            check()
            if self.directory is None:
                self.directory = tempfile.TemporaryDirectory(prefix="kilix-avatar-kilix-llm-")
            log = Path(self.directory.name) / "kilix-llm-serve.log"
            self.build_runtime(program, layers, check, log)
            check()
            self.port = free_port()
            argv = [*program, "serve", "--model-id", self.model_id, "--host", "127.0.0.1",
                    "--port", str(self.port), "--model", path, "--gpu-layers", str(layers)]
            if self.model_id == QWEN:
                argv.extend(["--ctx", str(MODELS[QWEN]["context"])])
            # Its own process group: a terminal Ctrl-C does not reach it, and
            # stop signals the launcher and llama-server together.
            with open(log, "ab") as output:
                self.process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output,
                                                stderr=subprocess.STDOUT, start_new_session=True)
            try:
                self.await_health(check, log)
            except BaseException:
                self.stop()
                raise
            return self.base_url
        finally:
            self.lock.release()

    def build_runtime(self, program: list[str], layers: int, check, log: Path) -> None:
        """Build the runtime serve needs, so LOAD_TIMEOUT only covers loading.

        `kilix-llm build --if-needed` is a no-op when the runtime is built for
        kilix-llm's pin. Otherwise it compiles once, in its own process group so
        cancelling or closing the session stops the compiler too.
        """
        backend = "cpu" if layers == 0 else "vulkan"
        title = MODELS[self.model_id]["title"]
        with open(log, "ab") as output:
            process = subprocess.Popen([*program, "build", "--backend", backend, "--if-needed"],
                                       stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=True)
        started = time.monotonic()
        announced = False
        try:
            while True:
                check()
                try:
                    status = process.wait(timeout=0.1)
                    break
                except subprocess.TimeoutExpired:
                    elapsed = time.monotonic() - started
                    if not announced and elapsed > BUILD_NOTICE_AFTER and self.status is not None:
                        announced = True
                        self.status(f"Building kilix-llm's {backend.upper()} runtime for first use "
                                    "(a few minutes, once)...")
                    if elapsed > BUILD_TIMEOUT:
                        raise RuntimeError(f"kilix-llm did not build its {backend} runtime within "
                                           f"{BUILD_TIMEOUT / 60:.0f} minutes") from None
        finally:
            stop_group(process)
        if status != 0:
            with open(log, "rb") as handle:
                detail = tail(handle)
            raise RuntimeError(f"kilix-llm could not build its {backend} runtime for {title} "
                               f"(status {status})" + (f": {detail}" if detail else ""))

    def store_path(self, program: list[str], check) -> str:
        """Locate local weights without fetching anything."""
        title = MODELS[self.model_id]["title"]
        shared = self.model_id == QWEN
        argv = ["kilix", "models", "verify", QWEN] if shared else [*program, "path", "--model-id", self.model_id]
        timeout = 300.0 if shared else PATH_TIMEOUT
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(argv,
                                       stdin=subprocess.DEVNULL, stdout=output, stderr=errors,
                                       start_new_session=True)
            deadline = time.monotonic() + timeout
            try:
                while True:
                    check()
                    try:
                        status = process.wait(timeout=0.1)
                        break
                    except subprocess.TimeoutExpired:
                        if time.monotonic() > deadline:
                            raise RuntimeError(f"kilix-llm did not report the {title} path "
                                               f"within {timeout:.0f} seconds") from None
            finally:
                stop_group(process)
            if status != 0:
                if shared:
                    raise RuntimeError(f"Cannot verify {title}. Run kilix models install {QWEN} in a terminal.")
                detail = tail(errors)
                raise RuntimeError(f"kilix-llm could not report the {title} path (status {status})"
                                   + (f": {detail}" if detail else ""))
            output.seek(0)
            raw = output.read(4097)
        if shared:
            try:
                record = json.loads(raw)
                path = Path(record["root"]) / "assets" / QWEN / QWEN_FILE
                if (record["verified"] == QWEN and record["manifest_digest"] == QWEN_MANIFEST
                        and record["declared_files_verified"] == 2
                        and path.is_absolute() and not path.is_symlink()):
                    return str(path)
            except (KeyError, TypeError, ValueError):
                pass
            raise RuntimeError("Kilix did not verify the expected Qwen3.5-4B revision.")
        try:
            lines = raw.decode("utf-8").splitlines()
        except UnicodeError:
            lines = []
        if len(raw) > 4096 or len(lines) != 1 or not os.path.isabs(lines[0]):
            raise RuntimeError("kilix-llm returned an invalid model path")
        return lines[0]

    def await_health(self, check, log: Path) -> None:
        title = MODELS[self.model_id]["title"]
        deadline = time.monotonic() + LOAD_TIMEOUT
        while True:
            check()
            status = self.process.poll()
            if status is not None:
                with open(log, "rb") as handle:
                    detail = tail(handle)
                raise RuntimeError(f"kilix-llm could not start {title} (status {status})"
                                   + (f": {detail}" if detail else ""))
            # Ready only while our own child still runs, so a server that
            # took the port after our child failed is never adopted.
            if healthy(self.port) and self.process.poll() is None:
                check()
                return
            if time.monotonic() > deadline:
                raise RuntimeError(f"kilix-llm did not make {title} ready within {LOAD_TIMEOUT:.0f} seconds")
            time.sleep(0.1)

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is not None:
            stop_group(process)

    def close(self) -> None:
        self.closed.set()
        # The startup owner sees closed through its checks; wait for it to
        # stop its own child rather than racing the Popen assignment.
        with self.lock:
            self.stop()
            if self.directory is not None:
                self.directory.cleanup()
                self.directory = None
