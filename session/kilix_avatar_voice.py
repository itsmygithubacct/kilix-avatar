"""Bounded, owner-tagged speech scheduling; kilix-voice owns all audio."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

PIPER_MODEL = "piper-en-us-kristin-medium"


class VoiceError(Exception):
    pass


def voice_installation():
    here = Path(__file__).resolve()
    override = os.environ.get("KILIX_VOICED")
    if override and (not Path(override).is_absolute() or not Path(override).is_file()):
        raise VoiceError("KILIX_VOICED must name an existing absolute daemon executable")
    candidates = [Path(override)] if override else []
    candidates += [here.parents[2] / "bin/kilix-voiced",
                   here.parents[2] / "kilix-voice/kilix-voiced",
                   here.parents[3] / "kilix-voice/kilix-voiced"]
    source = os.environ.get("GPU_TERMINAL_SOURCE_HOME")
    if source:
        candidates.append(Path(source) / "kilix-apps/kilix-voice/kilix-voiced")
    found = shutil.which("kilix-voiced")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if not candidate.is_absolute() or not candidate.is_file():
            continue
        candidate = candidate.resolve()
        for root in (candidate.parent, candidate.parent.parent / "lib/kilix-voice"):
            if (root / "voicelib/paths.py").is_file():
                sys.path.insert(0, str(root))
                paths = importlib.import_module("voicelib.paths")
                return candidate, paths
        if override:
            break
    raise VoiceError("Install compatible kilix-voice, or set KILIX_VOICED to its installed executable")


def piper_fits(report: dict) -> bool:
    """Avatar policy: prefer installed Piper when the live voice sizing says it fits."""
    if (not isinstance(report, dict)
            or report.get("schema") != "plebian.models.voice-sizing/v1-development"
            or report.get("task") != "tts"
            or report.get("resource_source") != "live"
            or report.get("selected_model", "missing") is not None
            or report.get("qualification_eligible") is not False):
        return False
    candidates = report.get("candidates")
    if not isinstance(candidates, list):
        return False
    matches = [row for row in candidates if isinstance(row, dict) and row.get("id") == PIPER_MODEL]
    if len(matches) != 1:
        return False
    row = matches[0]
    return (row.get("task") == "tts" and row.get("backend") == "cpu"
            and row.get("profile_id") == "piper-en-us-kristin-medium-cpu-res02"
            and row.get("installed") is True and row.get("runtime_supported") is True
            and row.get("verdict") == "estimated-fit"
            and isinstance(row.get("inference"), dict)
            and row["inference"].get("verdict") == "estimated-fit")


def select_default_provider() -> str:
    """Choose this avatar's default without changing shared speech settings."""
    try:
        daemon, _ = voice_installation()
        from voicelib import settings
        if settings.tts_engine() == "off":
            return "auto"
        tool = daemon.with_name("kilix-tts")
        if not tool.is_file() or not os.access(tool, os.X_OK):
            found = shutil.which("kilix-tts")
            if found is None:
                return "auto"
            tool = Path(found)
        result = subprocess.run([str(tool), "--recommend", "--json"],
                                capture_output=True, timeout=17, check=False)
        if result.returncode or len(result.stdout) > 1024 * 1024:
            return "auto"
        return PIPER_MODEL if piper_fits(json.loads(result.stdout)) else "auto"
    except (OSError, ValueError, subprocess.TimeoutExpired, VoiceError, ImportError):
        return "auto"


class VoiceClient:
    def __init__(self):
        self.daemon, self.paths = voice_installation()
        self.path = self.paths.control_socket()
        self.lock = threading.Lock()
        self.active: socket.socket | None = None
        self.launch: subprocess.Popen | None = None

    def request(self, message: dict) -> dict:
        # Shared path derivation, private parent/socket and same-user peer.
        directory = os.lstat(self.paths.session_dir())
        info = os.lstat(self.path)
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid() or
                stat.S_IMODE(directory.st_mode) != 0o700 or not stat.S_ISSOCK(info.st_mode) or
                info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise VoiceError("Voice socket and session directory must be private and owned by you")
        correlation = secrets.token_hex(8)
        raw = json.dumps(dict(message, id=correlation), ensure_ascii=False).encode("utf-8")
        if len(raw) > 8192:
            raise VoiceError("Speech request exceeds its byte limit")
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as endpoint:
            endpoint.settimeout(0.4)
            with self.lock:
                self.active = endpoint
            try:
                endpoint.connect(self.path)
                _, uid, _ = struct.unpack("iII", endpoint.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if uid != os.getuid():
                    raise VoiceError("Voice service belongs to another user")
                if endpoint.send(raw) != len(raw):
                    raise VoiceError("Voice request was not delivered")
                response = endpoint.recv(65537)
                if not response or len(response) > 65536:
                    raise VoiceError("Voice service returned an invalid reply")
                reply = json.loads(response)
                if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
                    raise VoiceError("Voice service returned an invalid reply")
                if reply["ok"] and reply.get("id") != correlation:
                    raise VoiceError("Voice service returned the wrong acknowledgement")
                return reply
            finally:
                with self.lock:
                    if self.active is endpoint:
                        self.active = None

    def interrupt(self):
        with self.lock:
            if self.active is not None:
                try:
                    self.active.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def prepare(self, cancelled) -> dict:
        try:
            reply = self.request({"op": "status"})
        except (FileNotFoundError, ConnectionRefusedError):
            # Never replace a live but incompatible daemon. The daemon itself
            # arbitrates concurrent startups through its normal session lock.
            environment = dict(os.environ)
            piper = Path(self.paths.data_dir()) / "piper/current/bin/kilix-piper-tts"
            if "KILIX_PIPER_TTS" not in environment and piper.is_file():
                environment["KILIX_PIPER_TTS"] = str(piper)
            self.launch = subprocess.Popen([sys.executable, "-B", str(self.daemon)],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True, env=environment)
            deadline = time.monotonic() + 4
            while True:
                if cancelled():
                    raise VoiceError("Voice startup cancelled")
                try:
                    reply = self.request({"op": "status"})
                    break
                except (FileNotFoundError, ConnectionRefusedError):
                    if time.monotonic() >= deadline:
                        raise VoiceError("Voice daemon could not start; check its installation and settings")
                    time.sleep(0.05)
        status = reply.get("status", {})
        if self.launch is not None:
            self.launch.poll()  # Reap a concurrent-start loser without stopping the shared service.
        if not reply.get("ok") or "owned-speech/v1" not in status.get("capabilities", []):
            raise VoiceError("Voice daemon needs owned-speech/v1 support; text chat remains available")
        return status


class SpeechFilter:
    """Suppress fenced code across arbitrary deltas, retaining only two lookahead characters."""
    def __init__(self):
        self.pending = ""
        self.fence = ""

    def feed(self, text: str, final=False) -> str:
        self.pending += text
        output = []
        while self.pending:
            markers = (self.fence,) if self.fence else ("```", "~~~")
            positions = [(self.pending.find(marker), marker) for marker in markers
                         if self.pending.find(marker) >= 0]
            if positions:
                position, marker = min(positions)
                if not self.fence:
                    output.append(self.pending[:position])
                    output.append(" ")
                    self.fence = marker
                else:
                    self.fence = ""
                self.pending = self.pending[position + 3:]
                continue
            keep = 0
            if not final:
                for marker in markers:
                    for count in (1, 2):
                        if self.pending.endswith(marker[:count]):
                            keep = max(keep, count)
            length = len(self.pending) - keep
            if not self.fence:
                output.append(self.pending[:length])
            self.pending = self.pending[length:]
            break
        return "".join(output)


def phrase_end(text: str, final=False) -> int:
    """A complete sentence/newline, a bounded word boundary, or final remainder."""
    abbreviations = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc", "e.g", "i.e"}
    for match in re.finditer(r'[.!?]["\')\]]*\s+|\n', text):
        cut = match.end()
        if cut > 240:
            break
        if match[0].startswith("."):
            before = text[:match.start()].rsplit(None, 1)[-1] if text[:match.start()].strip() else ""
            if before.lower() in abbreviations or (len(before) == 1 and before.isalpha()):
                continue
            if text[:match.start()].strip().isdigit():
                continue
        return cut
    if len(text) >= 240:
        cut = max(text.rfind(" ", 0, 240), text.rfind("\n", 0, 240))
        return cut + 1 if cut >= 120 else 240
    return len(text) if final else 0


def readable_phrase(text: str) -> str:
    text = re.sub(r"\[([^]]+)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "link", text)
    text = re.sub(r"(?m)^\s*(?:#{1,6}\s+|[-*+]\s+|>\s*)", "", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return " ".join(text.split())


class SpeechScheduler:
    """One serial utterance plus a bounded answer buffer; generation never waits on audio."""
    def __init__(self, callback, *, enabled=True, provider="auto", voice=None,
                 rate=0, client_factory=VoiceClient):
        self.callback = callback
        self.enabled = enabled
        self.provider, self.voice, self.rate = provider, voice, rate
        self.client_factory = client_factory
        self.client = None
        self.owner = secrets.token_hex(16)
        self.condition = threading.Condition()
        self.epoch = 0
        self.serial = 0
        self.buffer = ""
        self.filter = SpeechFilter()
        self.finished = True
        self.closed = False
        self.failed = False
        self.failure_detail = ""
        self.active_turn = ""
        self.active_utterance = ""
        self.last_event = None
        self.worker = threading.Thread(target=self.run, name="avatar-speech", daemon=True)
        self.worker.start()

    def emit(self, epoch, state, detail=""):
        event = (epoch, state, detail[:400])
        if event == self.last_event:
            return
        self.last_event = event
        try:
            self.callback(*event)
        except (OSError, RuntimeError):
            pass

    def valid(self, token):
        with self.condition:
            return not self.closed and self.enabled and token == (self.epoch, self.serial)

    def begin(self, epoch):
        self.cancel(epoch, finished=False)

    def cancel(self, epoch, *, finished=True):
        with self.condition:
            self.epoch = epoch
            self.serial += 1
            self.buffer = ""
            self.filter = SpeechFilter()
            self.finished = finished
            self.condition.notify_all()
        if self.client is not None:
            self.client.interrupt()

    def set_enabled(self, enabled):
        with self.condition:
            self.enabled = enabled
            self.serial += 1
            self.buffer = ""
            self.failed = False
            self.condition.notify_all()
        if self.client is not None:
            self.client.interrupt()

    def feed(self, epoch, text, *, final=False):
        with self.condition:
            if epoch != self.epoch or self.closed:
                return
            filtered = self.filter.feed(text, final)
            if self.enabled and not self.failed:
                if len((self.buffer + filtered).encode("utf-8")) > 16384:
                    raise VoiceError("Speech backlog exceeds its 16 KiB limit")
                self.buffer += filtered
            if final:
                self.finished = True
            self.condition.notify_all()

    def stop_owned(self):
        if self.client is None or not self.active_utterance:
            return
        try:
            if not self.active_turn:
                status = self.client.request({"op": "owned-status", "owner": self.owner,
                                              "utterance": self.active_utterance})
                self.active_turn = status.get("turn", "")
            if self.active_turn:
                self.client.request({"op": "owned-stop", "owner": self.owner, "turn": self.active_turn})
        finally:
            self.active_turn = self.active_utterance = ""

    def speak(self, token, phrase):
        epoch, _ = token
        # A normal idle daemon may have exited while the model was loading or
        # the user was composing. Rediscover/start through its standard path.
        status = self.client.prepare(lambda: not self.valid(token))
        self.check_provider(status)
        if not self.valid(token):
            return
        self.active_utterance = secrets.token_hex(16)
        self.active_turn = ""
        request = {"op": "owned-speak", "owner": self.owner,
                   "utterance": self.active_utterance, "text": phrase}
        if self.provider != "auto":
            request["model"] = self.provider
        if self.voice:
            request["voice"] = self.voice
        if self.rate:
            request["rate"] = self.rate
        waiting_since = time.monotonic()
        try:
            while self.valid(token):
                reply = self.client.request(request)
                if reply.get("ok"):
                    self.active_turn = reply.get("turn", "")
                    if not self.active_turn:
                        raise VoiceError("Voice acceptance had no turn ID")
                    break
                if reply.get("code") != "busy":
                    raise VoiceError(reply.get("error", "Voice request failed"))
                if time.monotonic() - waiting_since > 30:
                    raise VoiceError("Audio stayed busy for 30 seconds; automatic speech stopped")
                self.emit(epoch, "waiting", "Waiting for other audio")
                with self.condition:
                    self.condition.wait(0.05)
            started = time.monotonic()
            while self.valid(token) and self.active_turn:
                reply = self.client.request({"op": "owned-status", "owner": self.owner,
                                             "utterance": self.active_utterance})
                if not reply.get("ok") or reply.get("turn") != self.active_turn:
                    raise VoiceError("Voice turn could not be reconciled; it will not be replayed")
                state = reply.get("state")
                if state == "completed":
                    self.active_turn = self.active_utterance = ""
                    return
                if state in ("cancelled", "superseded", "failed", "expired", "unknown"):
                    # The daemon reports a turn's reason in `detail`.
                    raise VoiceError(reply.get("detail") or reply.get("error")
                                     or f"Speech {state}; automatic speech stopped")
                if state not in ("preparing", "speaking"):
                    raise VoiceError("Voice service returned an unsupported lifecycle state")
                if time.monotonic() - started > 120:
                    raise VoiceError("Voice utterance exceeded its time limit")
                self.emit(epoch, "speaking" if reply.get("playing") else "preparing",
                          "Compatibility lip sync" if reply.get("playing") else "Preparing speech")
                with self.condition:
                    self.condition.wait(0.05)
        finally:
            self.stop_owned()

    def check_provider(self, status):
        if status.get("playback", {}).get("available") is False:
            raise VoiceError(status["playback"].get("detail", "No audio playback device is available"))
        if self.provider == "auto" and status.get("tts", {}).get("available") is False:
            raise VoiceError(status["tts"].get("detail", "Configured speech provider is unavailable"))

    def run(self):
        try:
            while True:
                with self.condition:
                    if self.closed:
                        return
                    token = (self.epoch, self.serial)
                    enabled, failed = self.enabled, self.failed
                if not enabled or failed:
                    self.emit(token[0], "muted" if not enabled else "unavailable",
                              "Voice off" if not enabled else self.failure_detail)
                    with self.condition:
                        self.condition.wait(0.1)
                    continue
                try:
                    if self.client is None:
                        client = self.client_factory()
                        status = client.prepare(lambda: not self.valid(token))
                        self.check_provider(status)
                        self.client = client
                    with self.condition:
                        if not self.valid(token):
                            continue
                        cut = phrase_end(self.buffer, self.finished)
                        phrase = readable_phrase(self.buffer[:cut]) if cut else ""
                        self.buffer = self.buffer[cut:]
                    if not phrase:
                        self.emit(token[0], "idle", "Voice on · compatibility lip sync")
                        with self.condition:
                            self.condition.wait(0.05)
                        continue
                    self.speak(token, phrase)
                except Exception as error:
                    try:
                        self.stop_owned()
                    except Exception:
                        pass  # Daemon lease bounds an unconfirmed stop.
                    with self.condition:
                        current = token == (self.epoch, self.serial)
                        if current:
                            self.failed = True
                            self.buffer = ""
                            self.failure_detail = str(error)[:400]
                    if current:
                        self.emit(token[0], "error", str(error)[:400])
        finally:
            try:
                self.stop_owned()
            except Exception:
                pass

    def close(self):
        with self.condition:
            self.closed = True
            self.serial += 1
            self.condition.notify_all()
        if self.client is not None:
            self.client.interrupt()
        self.worker.join(timeout=1.5)
