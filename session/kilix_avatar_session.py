#!/usr/bin/env python3
"""Local conversation controller for the native Kilix Avatar UI.

The private socket uses one big-endian KVA1/type/turn/length header per packet.
Payloads are bounded UTF-8; the render process never parses model JSON.
Owned microphone dictation stays local; no shell invocation or cloud inference fallback. The default
local Ollama adapter may acquire one exact model on first chat use.
"""

from __future__ import annotations

import argparse
import fcntl
import http.client
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import tempfile
import threading
import time
import unicodedata
from urllib.parse import urlsplit
from kilix_avatar_voice import SpeechScheduler, select_default_provider
from kilix_avatar_microphone import Microphone
from kilix_avatar_codex import CodexExec, model_catalog
from kilix_avatar_models import DEFAULT_MODEL, EVALUATED, TIER_LABELS, exact_installed, fitted_default, select_default_model, sizer_executable, wizard_preference
from kilix_avatar_bonsai import BonsaiRuntime
from kilix_avatar_kilix_llm import MODELS as KILIX_LLM_MODELS, KilixLlmRuntime
from kilix_avatar_kilix_chat import MODELS as KILIX_CHAT_MODELS, KilixChatRuntime
from kilix_avatar_preferences import VolumePreference

HEADER = struct.Struct("!4sIII")
MAX_PACKET = 32768
MAX_INPUT = 4096
MAX_ANSWER = 16384
MAX_HISTORY = 64
SUBMIT, CANCEL, RESET, SELECT, SHUTDOWN, REFRESH = range(1, 7)
VOICE = 7
MIC = 8
MIC_STATE, TRANSCRIPT = 111, 112
READY, MODELS, DELTA, DONE, ERROR, CANCELLED, STATUS, RESTORE_USER, RESTORE_ANSWER = range(101, 110)
CODEX_SETUP = 10
CODEX_CONFIG, CODEX_MODELS, CODEX_SELECTION = 9, 113, 114
VOICE_STATE = 110
SPEECH_ANIMATION = 115
VOLUME, VOLUME_STATE = 11, 116
SYSTEM = ("You are Kilix, a friendly, thoughtful fire-kitten companion. "
          "Answer the user's actual question directly and accurately. Be concise by "
          "default, but provide useful detail when needed. Never pretend to have "
          "performed actions or accessed information you cannot access. "
          "You have no tools. Do not include internal reasoning in your answer.")


class SessionError(Exception):
    pass


class Cancelled(Exception):
    pass


def require_completed_reason(reason: object) -> None:
    """A terminal stream packet need not contain a completed answer."""
    if reason == "length":
        raise SessionError("The model reached its token limit. This reply is incomplete; ask for a shorter answer.")
    # Older compatible servers omit this optional field or leave it empty.
    # Never interpret an explicit unknown/non-answer outcome as a saved turn.
    if reason not in (None, "", "stop"):
        raise SessionError("The model ended with an unsupported completion reason. This reply is incomplete.")


def clean_text(value: str) -> str:
    return "".join(c for c in value if c in "\n\t" or
                   (unicodedata.category(c) not in {"Cc", "Cf", "Cs"}))


class StreamText:
    """Discard terminal controls and explicit reasoning tags across deltas."""

    def __init__(self) -> None:
        self.escape = ""
        self.pending = ""
        self.reasoning = False

    def feed(self, text: str, final: bool = False) -> str:
        plain = []
        for c in text:
            if self.escape == "esc":
                self.escape = "csi" if c == "[" else "string" if c in "]P_^X" else ""
            elif self.escape == "csi":
                if "@" <= c <= "~":
                    self.escape = ""
            elif self.escape == "string":
                if c == "\x07":
                    self.escape = ""
                elif c == "\x1b":
                    self.escape = "string-esc"
            elif self.escape == "string-esc":
                self.escape = "" if c == "\\" else "string"
            elif c == "\x1b":
                self.escape = "esc"
            elif c == "\x9b":
                self.escape = "csi"
            elif c in "\x90\x9d\x9e\x9f":
                self.escape = "string"
            else:
                plain.append(c)
        self.pending += clean_text("".join(plain))
        output = []
        while self.pending:
            tag = "</think>" if self.reasoning else "<think>"
            if self.pending.startswith(tag):
                self.pending = self.pending[len(tag):]
                self.reasoning = not self.reasoning
            elif not final and tag.startswith(self.pending):
                break
            else:
                if not self.reasoning:
                    output.append(self.pending[0])
                self.pending = self.pending[1:]
        return "".join(output)


def packet(kind: int, turn: int, text: str = "") -> bytes:
    payload = text.encode("utf-8")
    if len(payload) > MAX_PACKET or "\x00" in text:
        raise SessionError("Message exceeds the session limit")
    return HEADER.pack(b"KVA1", kind, turn, len(payload)) + payload


def unpack(raw: bytes) -> tuple[int, int, str]:
    if len(raw) < HEADER.size:
        raise SessionError("Incomplete session header")
    magic, kind, turn, size = HEADER.unpack(raw[:HEADER.size])
    if magic != b"KVA1" or size > MAX_PACKET or len(raw) != HEADER.size + size:
        raise SessionError("Invalid session frame")
    try:
        text = raw[HEADER.size:].decode("utf-8", errors="strict")
    except UnicodeError as error:
        raise SessionError("Invalid session text") from error
    if "\x00" in text:
        raise SessionError("NUL in session text")
    return kind, turn, text


def model_name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,191}", value):
        raise SessionError("Invalid local model name")
    if "cloud" in value.casefold().split(":")[-1].split("-"):
        raise SessionError("Cloud models are not available in local chat")
    return value


class Request:
    def __init__(self) -> None:
        self.stopped = threading.Event()
        self.lock = threading.Lock()
        self.connection: http.client.HTTPConnection | None = None
        self.transport: socket.socket | None = None

    def bind(self, connection: http.client.HTTPConnection) -> None:
        with self.lock:
            if self.stopped.is_set():
                connection.close()
                raise Cancelled()
            self.connection = connection
            if connection.sock is not None:
                self.transport = connection.sock

    def check(self) -> None:
        if self.stopped.is_set():
            raise Cancelled()

    def cancel(self) -> None:
        self.stopped.set()
        with self.lock:
            connection = self.connection
            if self.transport is not None:
                try:
                    self.transport.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            if connection:
                connection.close()


class LocalOllama:
    """An explicit loopback endpoint; never uses proxies or follows redirects."""

    def __init__(self, endpoint: str, *, cpu_default: bool = False) -> None:
        try:
            parsed = urlsplit(endpoint)
            host = parsed.hostname
            loopback = host == "localhost" or ipaddress.ip_address(host or "").is_loopback
            port = parsed.port or 11434
        except ValueError as error:
            raise SessionError("Use a loopback Ollama URL, such as http://127.0.0.1:11434") from error
        if (parsed.scheme != "http" or not loopback or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
            raise SessionError("Ollama URL must be local HTTP without credentials or a path")
        self.host = "127.0.0.1" if host == "localhost" else host
        self.port = port
        self.cpu_default = cpu_default
        # Owned servers explain their failures; a foreign server's text is not shown.
        self.error_detail = False

    def connect(self, request: Request) -> http.client.HTTPConnection:
        class Connection(http.client.HTTPConnection):
            def connect(self):
                self.sock = socket.socket(socket.AF_INET6 if ":" in self.host else socket.AF_INET,
                                          socket.SOCK_STREAM)
                request.bind(self)
                try:
                    self.sock.settimeout(5)
                    self.sock.connect((self.host, self.port))
                    self.sock.settimeout(120)
                    request.check()
                except BaseException:
                    self.close()
                    raise

        connection = Connection(self.host, self.port, timeout=120)
        connection.connect()
        return connection

    def models(self, request: Request) -> list[str]:
        connection = self.connect(request)
        try:
            connection.request("GET", "/api/tags")
            response = connection.getresponse()
            if response.status != 200:
                raise SessionError(f"Ollama model discovery returned HTTP {response.status}")
            body = response.read(1024 * 1024 + 1)
            if len(body) > 1024 * 1024:
                raise SessionError("Ollama model list is too large")
            records = json.loads(body).get("models")
            if not isinstance(records, list):
                raise SessionError("Ollama returned an invalid model list")
            names = []
            model_records = {}
            for entry in records:
                if not isinstance(entry, dict) or entry.get("remote_host") or entry.get("remote_model"):
                    continue
                try:
                    name = model_name(entry.get("name"))
                except SessionError:
                    continue
                if name in model_records:
                    if name == DEFAULT_MODEL:
                        raise SessionError("Ollama returned duplicate entries for the default chat model")
                    continue
                model_records[name] = entry
                if len(names) < 64:
                    names.append(name)
                elif name == DEFAULT_MODEL:
                    names.pop()
                    names.append(name)
            self.model_records = model_records
            return sorted(names)
        finally:
            connection.close()

    def pull_default(self, request: Request, progress, model: str = DEFAULT_MODEL) -> None:
        """Acquire only the pinned evaluated tag, then verify installed identity."""
        connection = self.connect(request)
        connection.timeout = 120
        body = json.dumps({"model": model, "stream": True}, separators=(",", ":")).encode()
        try:
            connection.request("POST", "/api/pull", body, {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise SessionError(f"Default model download returned HTTP {response.status}")
            started = time.monotonic()
            completed = False
            last_percent = -1
            while True:
                request.check()
                if time.monotonic() - started > 1800:
                    raise SessionError("Default model download exceeded 30 minutes; retry later.")
                line = response.readline(65537)
                if not line:
                    break
                if len(line) > 65536:
                    raise SessionError("Default model download status is too large")
                event = json.loads(line)
                if not isinstance(event, dict) or event.get("error"):
                    raise SessionError("Default model download failed; retry later.")
                total, done = event.get("total"), event.get("completed")
                if type(total) is int and type(done) is int and total > 0:
                    percent = min(100, max(0, done * 100 // total))
                    if percent // 5 > last_percent // 5:
                        progress(f"Downloading {model}: {percent}%")
                        last_percent = percent
                if event.get("status") == "success":
                    completed = True
                    break
            request.check()
            if not completed:
                raise SessionError("Default model download ended before completion; retry later.")
        finally:
            connection.close()
        self.models(request)
        if not exact_installed(self.model_records, model):
            raise SessionError("Downloaded model identity differs from the evaluated Q4_K_M checkpoint; it will not be used.")

    def stream(self, model: str, messages: list[dict], request: Request):
        connection = self.connect(request)
        options = {"num_ctx": 8192, "num_predict": 2048}
        if self.cpu_default and model in EVALUATED:
            # The fit report is CPU-only. The host's auto Vulkan runner has
            # failed with out-of-device-memory on ordinary chat history.
            options["num_gpu"] = 0
        body = json.dumps({"model": model_name(model), "messages": messages,
                           "stream": True, "think": False, "keep_alive": "5m",
                           "options": options},
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            connection.request("POST", "/api/chat", body,
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise SessionError(f"Ollama returned HTTP {response.status}; check the selected model")
            completed = False
            total = 0
            while True:
                request.check()
                line = response.readline(65537)
                if not line:
                    break
                total += len(line)
                if len(line) > 65536 or total > 4 * 1024 * 1024:
                    raise SessionError("Model stream exceeds its limit")
                event = json.loads(line)
                if not isinstance(event, dict) or event.get("error"):
                    detail = event.get("error") if isinstance(event, dict) and self.error_detail else None
                    if isinstance(detail, str) and clean_text(detail).strip():
                        raise SessionError("The model could not finish the response: "
                                           + clean_text(detail).strip()[:300])
                    raise SessionError("The model could not finish the response")
                message = event.get("message", {})
                if not isinstance(message, dict):
                    raise SessionError("Invalid model response")
                content = message.get("content", "")
                if not isinstance(content, str):
                    raise SessionError("Invalid model text")
                if content:
                    yield content
                if event.get("done") is True:
                    require_completed_reason(event.get("done_reason"))
                    completed = True
                    break
            request.check()
            if not completed:
                raise SessionError("Connection ended before the answer was complete")
        finally:
            connection.close()


def owned_stream(label: str, base_url: str, payload: dict, request: Request):
    """Bounded OpenAI-compatible SSE from an owned loopback llama-server child."""
    body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
    connection = LocalOllama(base_url).connect(request)
    try:
        connection.request("POST", "/v1/chat/completions", body,
                           {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise SessionError(f"{label} returned HTTP {response.status}")
        completed = False
        total = 0
        while True:
            request.check()
            line = response.readline(65537)
            if not line:
                break
            total += len(line)
            if len(line) > 65536 or total > 4 * 1024 * 1024:
                raise SessionError(f"{label} stream exceeds its limit")
            if not line.startswith(b"data:"):
                continue
            data = line[5:].strip()
            if data == b"[DONE]":
                break
            event = json.loads(data)
            if not isinstance(event, dict) or event.get("error"):
                raise SessionError(f"{label} could not finish the response")
            choices = event.get("choices", [])
            if not isinstance(choices, list) or len(choices) > 1:
                raise SessionError(f"Invalid {label} response")
            for choice in choices:
                if not isinstance(choice, dict) or not isinstance(choice.get("delta", {}), dict):
                    raise SessionError(f"Invalid {label} text")
                content = choice.get("delta", {}).get("content")
                if content is not None and not isinstance(content, str):
                    raise SessionError(f"Invalid {label} text")
                if content:
                    if completed:
                        raise SessionError(f"{label} sent text after completing the response")
                    yield content
                if choice.get("finish_reason") is not None:
                    require_completed_reason(choice["finish_reason"])
                    completed = True
        request.check()
        if not completed:
            raise SessionError(f"{label} stopped before completing the response")
    finally:
        connection.close()


class LocalBonsai:
    """An owned bonsai-cpu server, with Avatar's cancellable bounded transport."""

    def __init__(self):
        self.runtime = BonsaiRuntime()

    def models(self, request: Request) -> list[str]:
        self.runtime.start(request)
        return ["bonsai-8b"]

    def close(self):
        self.runtime.close()

    def stream(self, model: str, messages: list[dict], request: Request):
        if model != "bonsai-8b":
            raise SessionError("This session uses Bonsai 8B; open a new session to change backend")
        yield from owned_stream("Bonsai", self.runtime.start(request), {
            "model": model, "messages": messages, "stream": True,
            "temperature": 0.6, "top_p": 0.95, "top_k": 20, "max_tokens": 2048}, request)


class LocalKilixLlm:
    """An owned kilix-llm server, sharing Bonsai's bounded transport."""

    def __init__(self, model: str, model_file: str | None = None):
        self.runtime = KilixLlmRuntime(model, model_file)

    def models(self, request: Request) -> list[str]:
        self.runtime.start(request)
        return [self.runtime.model_id]

    def close(self):
        self.runtime.close()

    def stream(self, model: str, messages: list[dict], request: Request):
        if model != self.runtime.model_id:
            raise SessionError(f"This session uses {self.runtime.model_id}; open a new session to change backend")
        # No sampler fields: kilix-llm serve applies its catalogue sampler, and
        # serves with reasoning off because Avatar never passes --think.
        yield from owned_stream("kilix-llm", self.runtime.start(request), {
            "model": model, "messages": messages, "stream": True, "max_tokens": 2048}, request)


class LocalKilixChat:
    """An owned kilix-chat server for a text diffusion model, spoken to as Ollama."""

    def __init__(self, model: str, model_file: str | None = None):
        self.runtime = KilixChatRuntime(model, model_file)
        self.ollama = LocalOllama("http://127.0.0.1:11434")
        self.ollama.port = 0  # Set from the owned server; never the system Ollama.
        self.ollama.error_detail = True
        self.model_records: dict = {}

    def served(self, request: Request) -> None:
        self.ollama.port = self.runtime.start(request)

    def models(self, request: Request) -> list[str]:
        self.served(request)
        names = self.ollama.models(request)
        self.model_records = self.ollama.model_records
        if self.runtime.model_id not in names:
            raise SessionError(f"kilix-chat did not list {self.runtime.model_id}")
        return [self.runtime.model_id]

    def close(self):
        self.runtime.close()

    def stream(self, model: str, messages: list[dict], request: Request):
        if model != self.runtime.model_id:
            raise SessionError(f"This session uses {self.runtime.model_id}; open a new session to change backend")
        self.served(request)
        yield from self.ollama.stream(model, messages, request)


class ManagedOllama:
    def __init__(self) -> None:
        try:
            from kilix_ollama.client import OllamaClient
            from kilix_ollama.paths import RuntimePaths
        except ImportError as error:
            raise SessionError("Managed Kilix Ollama is unavailable. Use --ollama http://127.0.0.1:11434 for an existing local server.") from error
        self.client_type, self.paths = OllamaClient, RuntimePaths.from_environment()

    def client(self, request: Request):
        parent = self.client_type

        class Connection(http.client.HTTPConnection):
            def __init__(self, path, timeout):
                super().__init__("localhost", timeout=timeout)
                self.path = str(path)

            def connect(self):
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                request.bind(self)
                try:
                    # Register before any blocking I/O, including connect and
                    # response headers. Stream reads can then be interrupted.
                    self.sock.settimeout(0.25)
                    self.sock.connect(self.path)
                    self.sock.settimeout(self.timeout)
                    request.check()
                except BaseException:
                    self.close()
                    raise

        class Client(parent):
            def _begin(self, method, path, payload=b""):
                # Only the transport hook changes. The parent still performs
                # socket validation, version/route admission, installed-model
                # checks, and strict bounded response/stream decoding.
                request.check()
                self._validate_socket()
                connection = Connection(self.paths.mediation_socket, self.timeout)
                request.bind(connection)
                try:
                    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
                    connection.putheader("Host", "localhost")
                    connection.putheader("Accept", "application/json")
                    connection.putheader("Connection", "close")
                    if payload:
                        connection.putheader("Content-Type", "application/json")
                    connection.putheader("Content-Length", str(len(payload)))
                    connection.endheaders(payload)
                    response = connection.getresponse()
                    if not 200 <= response.status <= 299:
                        response.read(64 * 1024)
                        raise SessionError(f"Managed model request returned HTTP {response.status}")
                    return connection, response
                except BaseException:
                    connection.close()
                    raise

        return Client(self.paths, timeout=120)

    def models(self, request: Request) -> list[str]:
        records = self.client(request).installed_models()
        self.installed_records = records
        self.model_records = {}
        names = []
        for row in records:
            name = model_name(row.get("name", row.get("model")))
            if name not in self.model_records:
                self.model_records[name] = row
                if len(names) < 64:
                    names.append(name)
                elif name == DEFAULT_MODEL:
                    names.pop()
                    names.append(name)
        return names

    def default_model(self) -> str:
        try:
            from kilix_ollama.default_chat import select_default_chat_model
        except ImportError as error:
            raise SessionError("Managed Kilix Ollama lacks default chat selection. Update kilix_ollama or choose --model explicitly.") from error
        selected = select_default_chat_model(self.installed_records)
        if selected != DEFAULT_MODEL:
            raise SessionError(f"Kilix Ollama selected {selected!r}, not Avatar's evaluated {DEFAULT_MODEL}. Update the matching components or choose --model explicitly.")
        return selected

    def prepare_chat(self, request: Request) -> None:
        # Discovery success does not imply permission to generate. Reuse the
        # same admission check as chat(), without sending an inference request.
        try:
            self.client(request)._authorize("/api/chat")
        except Exception as error:
            request.check()
            raise SessionError("Managed runtime is unavailable or read-only for chat. "
                               "Configure an admitted runtime, then retry; no policy override is applied.") from error

    def stream(self, model: str, messages: list[dict], request: Request):
        # Preserve the managed client's admission policy. A bounded worker bridge
        # is needed because its public streaming surface uses callbacks.
        import queue
        output: queue.Queue = queue.Queue(32)

        def publish(item):
            if isinstance(item, str) and len(item.encode("utf-8")) > MAX_ANSWER:
                raise SessionError("Managed response chunk exceeds the 16 KiB answer limit")
            while True:
                request.check()
                try:
                    output.put(item, timeout=0.1)
                    return
                except queue.Full:
                    continue

        def run():
            try:
                result = self.client(request).chat(model, messages,
                                                   on_delta=lambda d: publish(d.content) if d.content else None)
                require_completed_reason(result.done_reason)
                publish(None)
            except Exception as error:
                try:
                    publish(error)
                except Cancelled:
                    pass

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        complete = False
        try:
            while True:
                request.check()
                try:
                    item = output.get(timeout=0.1)
                except queue.Empty:
                    continue
                if item is None:
                    complete = True
                    break
                if isinstance(item, Exception):
                    # The worker has reported a terminal failure. Do not set
                    # the user-cancellation flag while propagating it: generate
                    # must publish ERROR and cancel pending speech for this turn.
                    complete = True
                    raise item
                yield item
        finally:
            if not complete:
                request.cancel()
            worker.join(timeout=1)


class History:
    """Opt-in private transcript, atomic updates, one writer per named chat."""

    def __init__(self, name: str | None) -> None:
        self.path: Path | None = None
        self.lock_fd: int | None = None
        self.messages: list[dict[str, str]] = []
        if name is None:
            return
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name):
            raise SessionError("Conversation name must use letters, numbers, hyphens or underscores")
        root = Path(os.environ.get("XDG_STATE_HOME", str(Path.home() / ".local/state"))) / "kilix-avatar/conversations"
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise SessionError("Conversation directory must be private and owned by you")
        self.path = root / f"{name}.json"
        self.lock_fd = os.open(root / f"{name}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(self.lock_fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise SessionError("Conversation lock must be a private regular file")
            fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            self.close()
            raise SessionError("That conversation is open in another avatar") from error
        except Exception:
            self.close()
            raise
        try:
            self.load()
        except Exception:
            self.close()
            raise

    def load(self) -> None:
        assert self.path is not None
        if self.path.exists():
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "r", encoding="utf-8") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 1024 * 1024:
                    raise SessionError("Conversation file is not a bounded private file")
                record = json.load(handle)
            if not isinstance(record, dict) or record.get("schema") != 1:
                raise SessionError("Unsupported conversation format")
            messages = record.get("messages")
            if not isinstance(messages, list) or len(messages) > MAX_HISTORY or len(messages) % 2:
                raise SessionError("Invalid conversation history")
            for index, msg in enumerate(messages):
                role = "user" if index % 2 == 0 else "assistant"
                if (not isinstance(msg, dict) or set(msg) != {"role", "content"}
                        or msg["role"] != role or not isinstance(msg["content"], str)
                        or len(msg["content"].encode("utf-8")) > MAX_ANSWER):
                    raise SessionError("Invalid conversation message")
                self.messages.append({"role": role, "content": clean_text(msg["content"])})

    def replace(self, messages: list[dict[str, str]]) -> None:
        if self.path:
            fd, name = tempfile.mkstemp(prefix=".chat-", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({"schema": 1, "messages": messages}, handle, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(name, self.path)
            finally:
                if os.path.exists(name):
                    os.unlink(name)
        self.messages = messages

    def close(self) -> None:
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


class Session:
    def __init__(self, channel: socket.socket, backend, model: str | None, history: History,
                 *, voice_options=None, lazy_default: bool = False) -> None:
        self.channel = channel
        self.backend = backend
        self.codex = CodexExec()
        self.lazy_default = lazy_default
        self.model = model
        self.models: list[str] = []
        self.history = history
        self.guard = threading.RLock()
        self.send_lock = threading.Lock()
        self.request = Request()
        self.turn = 0
        self.completed_turn: int | None = None
        self.completed_answer = ""
        self.worker: threading.Thread | None = None
        self.closed = False
        self.restored = False
        self.available = False
        self.channel.settimeout(0.1)
        self.voice_busy = False
        self.volume_preference = VolumePreference()
        self.volume_error = ""
        try:
            self.volume = self.volume_preference.load()
        except (OSError, ValueError) as error:
            self.volume = 0
            self.volume_error = f"Could not load Avatar volume: {error}"
        self.microphone = Microphone(self.microphone_event)
        self.speech = SpeechScheduler(self.voice_event, animation_callback=self.animation_event,
                                      **dict(voice_options or {"enabled": False}, volume=self.volume))

    def set_volume(self, text):
        parts = text.split('\n')
        if len(parts) != 2 or not re.fullmatch(r"[0-9]{1,3}", parts[0]) or parts[1] not in ('preview', 'save'):
            raise SessionError("Invalid Avatar volume command")
        volume = int(parts[0])
        if not 0 <= volume <= 100:
            raise SessionError("Avatar volume must be from 0 to 100")
        self.speech.set_volume(volume)
        self.volume = volume
        if parts[1] == 'save':
            self.volume_error = ""
            try:
                self.volume_preference.save(volume)
            except (OSError, ValueError) as error:
                self.volume_error = f"Volume changed but could not be saved: {error}"
            self.send(VOLUME_STATE, 0, f"{volume}\n{clean_text(self.volume_error)}")

    def animation_event(self, token, phrase, rate, started_ns):
        with self.guard:
            if token[0] == self.turn and not self.closed and self.speech.valid(token):
                self.send(SPEECH_ANIMATION, self.turn,
                          f"{rate}\n{started_ns}\n{clean_text(phrase)}")

    def microphone_event(self, epoch, state, detail):
        if not self.closed:
            self.send(TRANSCRIPT if state == "transcript" else MIC_STATE, epoch,
                      detail if state == "transcript" else state + "\n" + detail)

    def sync_microphone(self):
        self.microphone.set_busy(bool(self.worker and self.worker.is_alive()) or self.voice_busy)

    def voice_event(self, turn, state, detail):
        with self.guard:
            if turn == self.turn and not self.closed:
                self.voice_busy = state in ("waiting", "preparing", "speaking")
                self.sync_microphone()
                self.send(VOICE_STATE, turn, state + "\n" + clean_text(detail))

    def send(self, kind: int, turn: int, text: str = "") -> None:
        raw = packet(kind, turn, text)
        with self.send_lock:
            try:
                if self.channel.send(raw) != len(raw):
                    raise SessionError("Session channel lost a packet")
            except (OSError, SessionError):
                # A dropped delta/terminal event makes the view inconsistent.
                # Close explicitly so neither side waits forever for completion.
                self.closed = True
                self.request.cancel()
                try:
                    self.channel.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                raise

    def select_tier(self, turn: int, request: Request, model: str) -> None:
        try:
            self.backend.models(request)
            if fitted_default(self.backend.model_records, allow_uninstalled=True, model=model) is None:
                raise SessionError("Selected tier has a conflicting model identity or does not fit available memory at 8192 context. Choose a smaller tier.")
            if not exact_installed(self.backend.model_records, model):
                self.send(STATUS, turn, f"Downloading {TIER_LABELS[model]} for first use...")
                self.backend.pull_default(request, lambda message: self.send(STATUS, turn, message), model)
            request.check()
            with self.guard:
                request.check()
                if self.turn != turn:
                    return
                self.model = model
                self.send(READY, turn, model)
        except Cancelled:
            pass
        except Exception as error:
            with self.guard:
                if self.turn == turn and not request.stopped.is_set():
                    self.send(ERROR, turn, self.error_text(error))

    def codex_settings(self, turn):
        catalog=model_catalog()
        self.codex.configure(self.codex.model,self.codex.effort)
        self.send(CODEX_MODELS,turn,"\n".join(name+"\t"+",".join(levels) for name,levels in catalog.items()))
        self.send(CODEX_SELECTION,turn,self.codex.model+"\n"+self.codex.effort+"\n"+str(int(self.codex.preferences.get("default")=={"model":self.codex.model,"effort":self.codex.effort})))

    def select_codex(self, turn, request):
        try:
            with self.guard:
                self.model="codex"
                self.send(READY,turn,"codex")
            self.codex.setup()
            request.check()
            with self.guard:
                if turn != self.turn: return
                self.model="codex"
                self.available=True
                if "codex" not in self.models: self.models.append("codex")
                self.send(MODELS,turn,"\n".join(self.models))
                self.send(READY,turn,"codex")
                self.codex_settings(turn)
        except Exception as error:
            with self.guard:
                if turn == self.turn and not request.stopped.is_set(): self.send(ERROR,turn,self.error_text(error))

    def discover(self, turn: int, request: Request) -> None:
        try:
            if self.model == "codex":
                self.models=list(EVALUATED)+["codex"]
                self.select_codex(turn,request)
                return
            if self.lazy_default:
                self.models=list(EVALUATED)+["codex"]
                self.send(MODELS,turn,"\n".join(self.models))
            if isinstance(self.backend, LocalKilixLlm):
                self.backend.runtime.status = lambda message: self.send(STATUS, turn, message)
            models = self.backend.models(request)
            request.check()
            if self.lazy_default and self.model is None and isinstance(self.backend, LocalOllama):
                answered, selected = wizard_preference()
                if answered:
                    if selected is None:
                        raise SessionError("System-local LLM setup was declined. Run kilix wizard --all to enable it, or choose a model explicitly.")
                    if not exact_installed(self.backend.model_records, selected):
                        raise SessionError("The wizard-selected system-local LLM is missing or has changed. Run kilix wizard --all to repair it.")
                    if fitted_default(self.backend.model_records, model=selected) is None:
                        raise SessionError("The system-local LLM no longer has a confirmed memory fit. Run kilix wizard --all to choose a smaller model.")
                    self.model = selected
            if self.lazy_default and self.model is None and isinstance(self.backend, LocalOllama):
                records = self.backend.model_records
                if DEFAULT_MODEL in records and not exact_installed(records):
                    raise SessionError(f"Installed {DEFAULT_MODEL} has a different identity. Avatar will not overwrite or use it automatically; choose --model explicitly or resolve the conflicting Ollama tag.")
                if sizer_executable() is None:
                    raise SessionError("Kilix model sizer is unavailable. Install plebian-model-sizer with avatar-chat support, or set PLEBIAN_MODEL_SIZER to its absolute executable path, then Retry.")
                preferred = fitted_default(records, allow_uninstalled=True)
                if preferred is None:
                    raise SessionError("Kilix model sizer did not confirm an 8192-context CPU fit for the evaluated default, or returned an incompatible report. Check the live sizer report and hardware, then Retry.")
                if not exact_installed(records):
                    self.send(STATUS, turn, f"Downloading {DEFAULT_MODEL} for first use (about 523 MB)...")
                    self.backend.pull_default(request, lambda message: self.send(STATUS, turn, message))
                    models = self.backend.models(request)
                if DEFAULT_MODEL not in models or not exact_installed(self.backend.model_records):
                    raise SessionError("The evaluated default chat model is unavailable after download.")
            if not models:
                raise SessionError("No installed local chat models. Install a model in your backend, then reopen chat.")
            preferred = None
            if self.model is None:
                preferred = (self.backend.default_model() if isinstance(self.backend, ManagedOllama)
                             else select_default_model(getattr(self.backend, "model_records", {})))
            if self.lazy_default and self.model is None and preferred is None:
                raise SessionError("The evaluated default chat model lost its live fit or exact installed identity. Retry model discovery; no other installed model will be selected automatically.")
            if isinstance(self.backend, ManagedOllama) and self.model is None and preferred not in models:
                raise SessionError("Kilix Ollama's default chat model is not in the managed model inventory. Retry discovery or choose --model explicitly.")
            if (self.model is not None and isinstance(self.backend, (LocalOllama, ManagedOllama))
                    and self.model not in models and self.model in self.backend.model_records):
                # Keep an explicitly requested installed model visible even if
                # Ollama lists it after the bounded picker inventory.
                models = sorted([*models[:63], self.model]) if len(models) == 64 else sorted([*models, self.model])
            request.check()
            with self.guard:
                request.check()
                if self.turn != turn:
                    return
                self.models = ((list(EVALUATED)+["codex"]) if self.lazy_default and isinstance(self.backend, LocalOllama) else models)
                if self.model and self.model not in self.models and self.model in models:
                    self.models.append(self.model)
                self.send(MODELS, turn, "\n".join(self.models))
                if self.model is None:
                    self.model = preferred if preferred in self.models else self.models[0]
                if not self.restored:
                    for msg in self.history.messages:
                        self.send(RESTORE_USER if msg["role"] == "user" else RESTORE_ANSWER, turn, msg["content"])
                    self.restored = True
            if isinstance(self.backend, ManagedOllama):
                self.backend.prepare_chat(request)
            with self.guard:
                request.check()
                if self.turn != turn:
                    return
                self.available = True
                if self.model not in self.models:
                    raise SessionError("Selected model is not installed. Click the model selector or press Ctrl+M.")
                self.send(READY, turn, self.model)
        except Exception as error:
            with self.guard:
                if self.turn == turn and not request.stopped.is_set():
                    self.send(ERROR, turn, self.error_text(error))

    @staticmethod
    def error_text(error: Exception) -> str:
        if isinstance(error, (ConnectionRefusedError, TimeoutError, socket.timeout)):
            return "Local model server is unavailable or timed out. Check that it is running, then retry."
        if isinstance(error, (json.JSONDecodeError, UnicodeError)):
            return "The model server returned an invalid response."
        return clean_text(str(error))[:500] or "The request could not finish. Please retry."

    def generate(self, turn: int, prompt: str, request: Request) -> None:
        sanitizer = StreamText()
        answer = ""
        try:
            with self.guard:
                messages = list(self.history.messages)
                selected = self.model
            # Whole pairs are pruned, preserving role order and a bounded context.
            while messages and sum(len(m["content"]) for m in messages) > 18000:
                messages = messages[2:]
            messages = [{"role": "system", "content": SYSTEM}, *messages,
                        {"role": "user", "content": prompt}]
            if selected is None:
                raise SessionError("Choose an installed model first")
            started = time.monotonic()
            backend=self.codex if selected == "codex" else self.backend
            for chunk in backend.stream(selected, messages, request):
                request.check()
                if time.monotonic() - started > (600 if selected == "codex" else 180):
                    raise SessionError("The response exceeded its time limit; try a shorter question")
                safe = sanitizer.feed(chunk)
                if len((answer + safe).encode("utf-8")) > MAX_ANSWER:
                    raise SessionError("Response reached the 16 KiB limit. Ask for a shorter answer.")
                if safe:
                    with self.guard:
                        request.check()
                        if self.turn != turn:
                            raise Cancelled()
                        self.send(DELTA, turn, safe)
                    answer += safe
                    self.speech.feed(turn, safe)
            tail = sanitizer.feed("", final=True)
            if tail:
                if len((answer + tail).encode("utf-8")) > MAX_ANSWER:
                    raise SessionError("Response reached the 16 KiB limit. Ask for a shorter answer.")
                answer += tail
                with self.guard:
                    request.check()
                    if self.turn != turn:
                        raise Cancelled()
                    self.send(DELTA, turn, tail)
                self.speech.feed(turn, tail)
            if not answer.strip():
                raise SessionError("The model returned no answer. Please retry.")
            with self.guard:
                request.check()
                if self.turn != turn:
                    raise Cancelled()
                history = [*self.history.messages, {"role": "user", "content": prompt},
                           {"role": "assistant", "content": answer}][-MAX_HISTORY:]
                self.history.replace(history)
                self.completed_turn = turn
                self.completed_answer = answer
                self.send(DONE, turn)
                self.speech.feed(turn, "", final=True)
        except Exception as error:
            with self.guard:
                if self.turn == turn and not request.stopped.is_set() and not self.closed:
                    self.speech.cancel(turn)
                    self.send(ERROR, turn, self.error_text(error))

    def run(self) -> None:
        self.send(VOLUME_STATE, 0, f"{self.volume}\n{clean_text(self.volume_error)}")
        self.worker = threading.Thread(target=self.discover, args=(0, self.request), daemon=True)
        self.worker.start()
        try:
            while not self.closed:
                self.sync_microphone()
                try:
                    raw = self.channel.recv(MAX_PACKET + HEADER.size + 1)
                except socket.timeout:
                    continue
                except ConnectionResetError:
                    # A renderer may close with unread status packets queued.
                    # Linux reports ECONNRESET instead of EOF in that case;
                    # both mean the sole client is gone and require teardown.
                    break
                if not raw:
                    break
                kind, turn, text = unpack(raw)
                if kind == SHUTDOWN:
                    break
                if kind == VOLUME:
                    self.set_volume(text)
                    continue
                if kind == MIC:
                    if text not in {"off", "press", "on", "down", "up", "focus", "blur", "heartbeat", "cancel"}:
                        raise SessionError("Unknown microphone command")
                    self.microphone.command(turn, text)
                    continue
                if kind == VOICE:
                    with self.guard:
                        if turn == self.turn and text in ("0", "1"):
                            self.speech.set_enabled(text == "1")
                    continue
                if kind not in {SUBMIT, CANCEL, RESET, SELECT, REFRESH, CODEX_CONFIG, CODEX_SETUP}:
                    raise SessionError("Unknown session command")
                self.command(kind, turn, text)
        finally:
            self.closed = True
            self.request.cancel()
            self.microphone.close()
            self.speech.close()
            if self.worker:
                self.worker.join(timeout=2)
            if isinstance(self.backend, (LocalBonsai, LocalKilixLlm, LocalKilixChat)):
                self.backend.close()
            self.history.close()
            self.channel.close()

    def command(self, kind: int, turn: int, text: str) -> None:
        with self.guard:
            if turn <= self.turn:
                return
            self.microphone.set_busy(True)
            previous = self.turn
            self.request.cancel()
            self.turn = turn
            self.speech.cancel(turn)
            try:
                if kind == CANCEL:
                    # DONE may still be queued when the UI invalidates the old
                    # epoch. Reconcile the authoritative committed answer at
                    # the new epoch before the UI admits another submission.
                    outcome = ("completed\n" + self.completed_answer
                               if self.completed_turn == previous else "partial")
                    self.send(CANCELLED, turn, outcome)
                elif kind == REFRESH:
                    self.available = False
                    self.request = Request()
                    self.worker = threading.Thread(target=self.discover, args=(turn, self.request), daemon=True)
                    self.worker.start()
                elif kind == RESET:
                    self.codex.reset()
                    self.history.replace([])
                    self.completed_turn = None
                    self.completed_answer = ""
                    self.send(READY, turn, self.model if self.available and self.model in self.models else "")
                elif kind == CODEX_SETUP:
                    self.codex.open_setup()
                    self.send(READY,turn,self.model or "")
                elif kind == CODEX_CONFIG:
                    if self.model != "codex": raise SessionError("Select Codex first")
                    if text == "default\n": self.codex.save_default()
                    else:
                        name,effort=text.split("\n",1)
                        self.codex.configure(name,effort)
                    self.codex_settings(turn)
                    self.send(READY,turn,"codex")
                elif kind == SELECT:
                    if text == "codex":
                        self.request=Request()
                        self.worker=threading.Thread(target=self.select_codex,args=(turn,self.request),daemon=True)
                        self.worker.start()
                    elif not self.available:
                        self.send(ERROR, turn, "Reconnect to an available chat runtime before choosing a model")
                    elif text not in self.models:
                        self.send(ERROR, turn, "Choose an installed model")
                    elif isinstance(self.backend, LocalOllama) and text in EVALUATED:
                        self.request = Request()
                        self.worker = threading.Thread(target=self.select_tier, args=(turn, self.request, text), daemon=True)
                        self.worker.start()
                    else:
                        self.model = text
                        self.send(READY, turn, text)
                elif not text.strip() or len(text.encode("utf-8")) > MAX_INPUT:
                    self.send(ERROR, turn, "Enter a message up to 4096 UTF-8 bytes")
                else:
                    self.request = Request()
                    self.completed_turn = None
                    self.completed_answer = ""
                    self.speech.begin(turn)
                    self.send(STATUS, turn, "Thinking")
                    self.worker = threading.Thread(target=self.generate,
                                                   args=(turn, clean_text(text), self.request),
                                                   daemon=True)
                    self.worker.start()
            except Exception as error:
                if self.closed:
                    raise
                prefix = "Could not clear conversation. History was kept. " if kind == RESET else ""
                self.send(ERROR, turn, prefix + self.error_text(error))


def main() -> int:
    if sys.argv[1:] == ["--tts-default"]:
        print(select_default_provider())
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fd", type=int, required=True)
    parser.add_argument("--ollama")
    parser.add_argument("--managed-ollama", action="store_true")
    parser.add_argument("--model")
    parser.add_argument("--model-file")
    parser.add_argument("--conversation")
    parser.add_argument("--no-voice", action="store_true")
    parser.add_argument("--provider", default="auto")
    parser.add_argument("--voice")
    parser.add_argument("--rate", type=int, default=0)
    args = parser.parse_args()
    if args.managed_ollama and args.ollama:
        parser.error("choose either --managed-ollama or --ollama")
    if args.model_file is not None and (args.ollama or args.managed_ollama or
                                        args.model not in {**KILIX_LLM_MODELS, **KILIX_CHAT_MODELS}):
        parser.error("--model-file requires a kilix-llm or kilix-chat --model, without --ollama or --managed-ollama")
    os.umask(0o077)
    channel = socket.socket(fileno=args.fd)
    try:
        backend = (LocalBonsai() if args.model == "bonsai-8b" and not args.ollama and not args.managed_ollama else
                   LocalKilixLlm(args.model, args.model_file)
                   if args.model in KILIX_LLM_MODELS and not args.ollama and not args.managed_ollama else
                   LocalKilixChat(args.model, args.model_file)
                   if args.model in KILIX_CHAT_MODELS and not args.ollama and not args.managed_ollama else
                   ManagedOllama() if args.managed_ollama else
                   LocalOllama(args.ollama or "http://127.0.0.1:11434",
                               cpu_default=not args.ollama and args.model in (None,"codex")))
        history = History(args.conversation)
        Session(channel, backend, args.model, history, voice_options={
            "enabled": not args.no_voice, "provider": args.provider,
            "voice": args.voice, "rate": args.rate},
            lazy_default=not args.managed_ollama and not args.ollama and not args.model).run()
    except (OSError, SessionError, ValueError) as error:
        try:
            channel.send(packet(ERROR, 0, Session.error_text(error)))
        except OSError:
            pass
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
