"""Own a local Bonsai runtime using the shared bonsai-cpu model/server modules."""
from __future__ import annotations

import importlib
import os
from pathlib import Path
import sys
import tempfile
import threading


def installation():
    try:
        return (importlib.import_module("bonsai_cpu.models"),
                importlib.import_module("bonsai_cpu.server"))
    except ModuleNotFoundError as error:
        if error.name not in {"bonsai_cpu", "bonsai_cpu.models", "bonsai_cpu.server"}:
            raise
    here = Path(__file__).resolve()
    home = Path(os.environ.get("GPU_TERMINAL_HOME", Path.home() / ".local/gpu_terminal"))
    override = os.environ.get("KILIX_BONSAI_CPU_HOME")
    candidates = [Path(override)] if override else [
        here.parents[2] / "kilix-bonsai/bonsai-cpu",
        home / "kilix/sources/kilix-bonsai/bonsai-cpu",
        home / "sources/kilix-apps/kilix-bonsai/bonsai-cpu",
    ]
    source = os.environ.get("GPU_TERMINAL_SOURCE_HOME")
    if source and not override:
        candidates.insert(0, Path(source) / "kilix-apps/kilix-bonsai/bonsai-cpu")
    for root in candidates:
        package = root / "src/bonsai_cpu"
        if root.is_absolute() and (package / "models.py").is_file() and (package / "server.py").is_file():
            sys.path.insert(0, str(root / "src"))
            return (importlib.import_module("bonsai_cpu.models"),
                    importlib.import_module("bonsai_cpu.server"))
    raise RuntimeError("Install kilix-bonsai, or set KILIX_BONSAI_CPU_HOME to its absolute bonsai-cpu directory")


class BonsaiRuntime:
    """One resident child per Avatar; its model weights stay in the shared store.

    No download, fixed-port takeover, or global model-setting change. Startup
    uses the library's progress hook to honor cancellation while loading.
    """

    def __init__(self):
        self.model_id = "bonsai-8b"
        self.lock = threading.Lock()
        self.closed = threading.Event()
        self.server = None
        self.directory = None

    def start(self, request):
        while not self.lock.acquire(timeout=0.1):
            request.check()
        try:
            def check(*_):
                request.check()
                if self.closed.is_set():
                    raise RuntimeError("Bonsai session has closed")
            check()
            if self.server is not None and self.server.process is not None and self.server.process.poll() is None:
                return self.server.base_url
            models, server_module = installation()
            path = models.resolve_runnable(self.model_id)
            models.binary("llama-server")
            if self.directory is None:
                self.directory = tempfile.TemporaryDirectory(prefix="kilix-avatar-bonsai-")
            server = server_module.ChatServer(model_id=self.model_id, model_path=path,
                context=8192, threads=max(1, models.physical_cores() - 1),
                log_path=str(Path(self.directory.name) / "llama-server.log"))
            self.server = server
            try:
                server.start(on_progress=check)
                check()
            except BaseException:
                server.stop()
                self.server = None
                raise
            return server.base_url
        finally:
            self.lock.release()

    def close(self):
        self.closed.set()
        # The startup owner sees closed through its health progress hook. Do
        # not race ChatServer.stop with its Popen assignment during startup.
        with self.lock:
            if self.server is not None:
                self.server.stop()
                self.server = None
            if self.directory is not None:
                self.directory.cleanup()
                self.directory = None
