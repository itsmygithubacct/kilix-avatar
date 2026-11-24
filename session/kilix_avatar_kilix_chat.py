"""Own a local `kilix-chat serve` for one Avatar session; weights are never fetched.

Text diffusion models such as d3LLM cannot run in Ollama or llama-server.
kilix-chat runs them through llama-diffusion-cli and answers Ollama's
/api/tags and /api/chat, so Avatar talks to its own private copy on a free
loopback port with the same bounded Ollama transport it uses for Ollama.
"""
from __future__ import annotations

import http.client
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import threading
import time

from kilix_avatar_kilix_llm import free_port, stop_group, tail

# Diffusion GGUFs Avatar serves through kilix-chat. The file name and size
# are the pinned download that puzzllm's Downloads page and the Kilix model
# catalog install into the shared diffusion folder.
MODELS = {
    "d3llm-llada": {"title": "d3LLM-LLaDA 8B", "file": "d3LLM_LLaDA.Q4_K_M.gguf",
                    "size": 4925226656},
}
# kilix-chat serve answers at once; weights load for each reply.
LOAD_TIMEOUT = 60.0
# A diffusion reply costs about one forward pass per step for the whole
# reply, so Avatar keeps replies short unless asked otherwise.
DEFAULT_MAX_TOKENS = 256


def executable() -> str:
    """KILIX_CHAT, then PATH, then ~/.local/bin."""
    override = os.environ.get("KILIX_CHAT")
    if override:
        path = Path(override)
        if path.is_absolute() and path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise RuntimeError("KILIX_CHAT must name the absolute path of an executable kilix-chat")
    found = shutil.which("kilix-chat")
    if found:
        return os.path.abspath(found)
    local = Path.home() / ".local/bin/kilix-chat"
    if local.is_file() and os.access(local, os.X_OK):
        return str(local)
    raise RuntimeError("kilix-chat is not installed: it is not on PATH or in ~/.local/bin. "
                       "Install kilix-chat, or set KILIX_CHAT to its absolute executable path.")


def max_tokens() -> int:
    value = os.environ.get("KILIX_AVATAR_CHAT_MAX_TOKENS", str(DEFAULT_MAX_TOKENS))
    if not re.fullmatch(r"[0-9]{1,4}", value) or not 8 <= int(value) <= 4096:
        raise RuntimeError("KILIX_AVATAR_CHAT_MAX_TOKENS must be a whole number from 8 to 4096")
    return int(value)


def device() -> str | None:
    value = os.environ.get("KILIX_AVATAR_CHAT_DEVICE", "")
    if not value:
        return None
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,31}", value):
        raise RuntimeError("KILIX_AVATAR_CHAT_DEVICE must be a llama.cpp device name such as Vulkan1")
    return value


def models_folder() -> Path:
    """The shared diffusion folder, as puzzllm, kilix-chat and the Bench use it."""
    folder = os.environ.get("PUZZLLM_DIFFUSION_MODELS")
    if folder:
        return Path(folder).expanduser()
    data = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local/share")
    return Path(data) / "puzzllm/diffusion"


def check_file(model_id: str, path: str) -> str:
    record = MODELS[model_id]
    repair = (f"Download it from puzzllm's Downloads page ({record['title']}). "
              "Avatar never downloads models.")
    try:
        info = os.lstat(path)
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


def answering(port: int) -> bool:
    # http.client never consults proxy settings, unlike urllib.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=0.5)
    try:
        connection.request("GET", "/api/version")
        response = connection.getresponse()
        response.read(4096)
        return response.status == 200
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


class KilixChatRuntime:
    """One `kilix-chat serve` child per Avatar, on a free loopback port.

    No download, fixed-port takeover, or global setting change. Startup checks
    for cancellation while resolving and starting.
    """

    def __init__(self, model_id: str, model_file: str | None = None):
        if model_id not in MODELS:
            raise RuntimeError(f"{model_id} is not a kilix-chat model")
        self.model_id = model_id
        self.model_file = None if model_file is None else os.path.abspath(model_file)
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.process: subprocess.Popen | None = None
        self.port = 0
        self.directory = None

    def start(self, request) -> int:
        """Return the port of a running server, starting one if needed."""
        while not self.lock.acquire(timeout=0.1):
            request.check()
        try:
            def check():
                request.check()
                if self.closed.is_set():
                    raise RuntimeError("kilix-chat session has closed")
            check()
            if self.process is not None and self.process.poll() is None:
                return self.port
            self.stop()
            program = executable()
            tokens = max_tokens()
            chosen = device()
            path = check_file(self.model_id, self.model_file or
                              str(models_folder() / MODELS[self.model_id]["file"]))
            check()
            if self.directory is None:
                self.directory = tempfile.TemporaryDirectory(prefix="kilix-avatar-kilix-chat-")
            log = Path(self.directory.name) / "kilix-chat-serve.log"
            self.port = free_port()
            argv = [program, "--model", path, "--max-tokens", str(tokens)]
            if chosen:
                argv += ["--device", chosen]
            argv += ["serve", "--host", "127.0.0.1", "--port", str(self.port), "--alias", self.model_id]
            # Its own process group: a terminal Ctrl-C does not reach it, and
            # stop signals kilix-chat and a running llama-diffusion-cli together.
            with open(log, "ab") as output:
                self.process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=output,
                                                stderr=subprocess.STDOUT, start_new_session=True)
            try:
                self.await_ready(check, log)
            except BaseException:
                self.stop()
                raise
            return self.port
        finally:
            self.lock.release()

    def await_ready(self, check, log: Path) -> None:
        title = MODELS[self.model_id]["title"]
        deadline = time.monotonic() + LOAD_TIMEOUT
        while True:
            check()
            status = self.process.poll()
            if status is not None:
                with open(log, "rb") as handle:
                    detail = tail(handle)
                raise RuntimeError(f"kilix-chat could not serve {title} (status {status})"
                                   + (f": {detail}" if detail else ""))
            # Ready only while our own child still runs, so a server that
            # took the port after our child failed is never adopted.
            if answering(self.port) and self.process.poll() is None:
                check()
                return
            if time.monotonic() > deadline:
                raise RuntimeError(f"kilix-chat did not serve {title} within {LOAD_TIMEOUT:.0f} seconds")
            time.sleep(0.1)

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is not None:
            stop_group(process)

    def close(self) -> None:
        self.closed.set()
        with self.lock:
            self.stop()
            if self.directory is not None:
                self.directory.cleanup()
                self.directory = None
