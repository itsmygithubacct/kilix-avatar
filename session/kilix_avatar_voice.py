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


class VoiceError(Exception):
    pass


def voice_installation():
    here = Path(__file__).resolve()
    override = os.environ.get("KILIX_VOICED")
    if override and (not Path(override).is_absolute() or not Path(override).is_file()):
        raise VoiceError("KILIX_VOICED must name an existing absolute daemon executable")
    candidates = [Path(override)] if override else []
    home = Path(os.environ.get("GPU_TERMINAL_HOME", Path.home() / ".local/gpu_terminal"))
    storage = Path(os.environ.get("KILIX_STORAGE_HOME", home / "kilix"))
    data = Path(os.environ.get("KILIX_DATA_HOME", storage / "data"))
    candidates.append(data / "voice/runtime/current/bin/kilix-voiced")
    # A short checkout path can have fewer ancestors than the installed tree.
    if len(here.parents) > 2:
        candidates.append(here.parents[2] / "bin/kilix-voiced")
    candidates.extend(parent / "kilix-voice/kilix-voiced" for parent in here.parents[2:4])
    source = os.environ.get("GPU_TERMINAL_SOURCE_HOME")
    if source:
        candidates.append(Path(source) / "kilix-apps/kilix-voice/kilix-voiced")
    found = shutil.which("kilix-voiced")
    if found:
        candidates.append(Path(found))
    for candidate in candidates:
        if not candidate.is_absolute() or not candidate.is_file():
            continue
        executable = candidate.resolve()
        for root in (executable.parent, executable.parent.parent / "lib/kilix-voice"):
            if (root / "voicelib/paths.py").is_file():
                sys.path.insert(0, str(root))
                paths = importlib.import_module("voicelib.paths")
                # Keep the managed entrypoint so an idle daemon restarts from
                # the current generation after a shared voice update.
                return candidate, paths
        if override:
            break
    raise VoiceError("Install compatible kilix-voice, or set KILIX_VOICED to its installed executable")


def select_default_provider() -> str:
    """Follow the shared service's configured system voice, including off."""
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
                 rate=0, volume=100, client_factory=VoiceClient, animation_callback=None):
        self.callback = callback
        self.animation_callback = animation_callback
        self.enabled = enabled
        self.provider, self.voice, self.rate = provider, voice, rate
        self.volume = volume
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

    def set_volume(self, volume):
        if type(volume) is not int or not 0 <= volume <= 100:
            raise VoiceError("Avatar volume must be an integer from 0 to 100")
        with self.condition:
            self.volume = volume
            self.condition.notify_all()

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
        volume_supported = "owned-speech-volume/v1" in status.get("capabilities", [])
        with self.condition:
            sent_volume = self.volume
        if volume_supported:
            request["volume"] = sent_volume
        elif sent_volume != 100:
            raise VoiceError("Update kilix-voice for Avatar volume control, then retry voice")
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
            playing_since = None
            played_ns = 0
            while self.valid(token) and self.active_turn:
                with self.condition:
                    volume = self.volume
                if volume != sent_volume:
                    if not volume_supported:
                        raise VoiceError("Update kilix-voice for Avatar volume control, then retry voice")
                    changed = self.client.request({"op": "owned-volume", "owner": self.owner,
                                                   "turn": self.active_turn, "volume": volume})
                    if not changed.get("ok"):
                        raise VoiceError(changed.get("error", "Avatar volume update failed"))
                    sent_volume = volume
                reply = self.client.request({"op": "owned-status", "owner": self.owner,
                                             "utterance": self.active_utterance})
                if not reply.get("ok") or reply.get("turn") != self.active_turn:
                    raise VoiceError("Voice turn could not be reconciled; it will not be replayed")
                state = reply.get("state")
                if state == "completed":
                    self.active_turn = self.active_utterance = ""
                    # Close the mouth without briefly admitting microphone
                    # capture between queued phrases. run() emits idle once
                    # it has actually drained the speech queue.
                    self.emit(epoch, "preparing", "Preparing speech")
                    return
                if state in ("cancelled", "superseded", "failed", "expired", "unknown"):
                    raise VoiceError(reply.get("error") or f"Speech {state}; automatic speech stopped")
                if state not in ("preparing", "speaking"):
                    raise VoiceError("Voice service returned an unsupported lifecycle state")
                if time.monotonic() - started > 120:
                    raise VoiceError("Voice utterance exceeded its time limit")
                playing = bool(reply.get("playing"))
                now_ns = time.monotonic_ns()
                self.emit(epoch, "speaking" if playing else "preparing",
                          "Speaking · estimated mouth timing" if playing else "Preparing speech")
                if playing and playing_since is None:
                    playing_since = now_ns
                    if self.animation_callback is not None and self.valid(token):
                        self.animation_callback(token, phrase, self.rate, now_ns - played_ns)
                elif not playing and playing_since is not None:
                    played_ns += now_ns - playing_since
                    playing_since = None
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
                        self.emit(token[0], "idle", "Voice on")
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
