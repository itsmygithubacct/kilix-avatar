#!/usr/bin/env python3
"""Opt-in voice integration: real eSpeak/Piper PCM, isolated simulated sink.

Set KVA_VOICE_DAEMON to the daemon under test. Nothing opens an audio device.
Set KVA_VOICE_TEST_ROOT to a short artifact directory for AF_UNIX path limits.
For the Piper default check, also set KVA_PIPER_DATA_HOME to an already
installed model's data root and KVA_PIPER_BINARY to its provider executable.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
from pathlib import Path
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from test_session import FakeServer, Helper, session


@unittest.skipUnless(os.environ.get("KVA_VOICE_DAEMON") and shutil.which("espeak-ng"),
                     "Set KVA_VOICE_DAEMON and install espeak-ng for isolated integration")
class VoiceIntegration(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="v-", dir=os.environ.get("KVA_VOICE_TEST_ROOT"))
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.control = self.root / "s/voice/control.sock"
        settings = self.root / "settings.conf"
        settings.write_text("KILIX_VOICE_TTS_ENGINE=espeak\nKILIX_VOICE_STT_ENGINE=off\n")
        self.sink = self.root / "sink.py"
        self.sink.write_text("import os, pathlib, sys, time\n"
            f"root = pathlib.Path({str(self.root)!r})\n"
            "(root / ('clip-' + str(os.getpid()) + '.pcm')).write_bytes(sys.stdin.buffer.read())\n"
            "time.sleep(float((root / 'delay').read_text()))\n")
        (self.root / "delay").write_text("0.15")
        config = self.root / "config.json"
        config.write_text(json.dumps({"audio": {"play_cmd": [sys.executable, str(self.sink)]},
                                      "stt": {"engine": "null"}}))
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("KILIX_", "GPU_TERMINAL_"))}
        self.env.update(KILIX_VOICED=str(Path(os.environ["KVA_VOICE_DAEMON"]).resolve()),
                        KILIX_SESSION_HOME=str(self.root / "s"), KILIX_DATA_HOME=str(self.root / "d"),
                        GPU_TERMINAL_HOME=str(self.root / "g"), GPU_TERMINAL_SETTINGS_FILE=str(settings),
                        KILIX_VOICE_CONFIG=str(config),
                        PYTHONDONTWRITEBYTECODE="1")
        if os.environ.get("KVA_PIPER_DATA_HOME") and os.environ.get("KVA_PIPER_BINARY"):
            # Reuse only the already-installed model data; the voice daemon,
            # provider socket and simulated playback remain private to this test.
            self.env["KILIX_DATA_HOME"] = os.environ["KVA_PIPER_DATA_HOME"]
            self.env["KILIX_PIPER_TTS"] = os.environ["KVA_PIPER_BINARY"]
        self.log = (self.root / "daemon.log").open("w+b")
        self.addCleanup(self.log.close)
        self.daemon = subprocess.Popen([sys.executable, "-B", self.env["KILIX_VOICED"],
                                        "--config", str(config), "--idle-seconds", "30"],
                                       stdin=subprocess.DEVNULL, stdout=self.log, stderr=self.log, env=self.env)
        self.addCleanup(self.stop_daemon)
        if os.environ.get("KVA_PIPER_DATA_HOME") and os.environ.get("KVA_PIPER_BINARY"):
            self.addCleanup(self.stop_private_piper)
        self.wait_for(lambda: self.control.is_socket())
        self.server = FakeServer()
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop_server)
        self.endpoint = f"http://127.0.0.1:{self.server.server_port}"

    def stop_daemon(self):
        with contextlib.suppress(OSError, ValueError, KeyError):
            pid = self.request({"op": "status"})["status"]["pid"]
            if pid != self.daemon.pid:
                # Only a successor in this exact private fixture session.
                environment = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
                expected = ("KILIX_SESSION_HOME=" + str(self.root / "s")).encode()
                if expected in environment:
                    os.kill(pid, signal.SIGTERM)
        if self.daemon.poll() is None:
            self.daemon.terminate()
        try:
            self.daemon.wait(timeout=4)
        except subprocess.TimeoutExpired:
            self.daemon.kill()
            self.daemon.wait()

    def stop_private_piper(self):
        expected = ("KILIX_SESSION_HOME=" + self.env["KILIX_SESSION_HOME"]).encode()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                command = (entry / "cmdline").read_bytes().split(b"\0")
                environment = (entry / "environ").read_bytes().split(b"\0")
            except (OSError, PermissionError):
                continue
            if (expected in environment and b"kilix_piper_tts" in command
                    and b"serve" in command):
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.kill(int(entry.name), signal.SIGTERM)

    def stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def wait_for(self, predicate, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.01)
        self.fail("Integration condition timed out")

    def request(self, message):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(1)
            client.connect(str(self.control))
            client.send(json.dumps(message).encode())
            return json.loads(client.recv(65536))

    def helper(self):
        helper = Helper(self.endpoint, ("--provider", "espeak"), self.env, voice=True)
        self.addCleanup(helper.close)
        helper.until(session.READY)
        return helper

    def until_voice(self, helper, state):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            events = helper.until(session.VOICE_STATE)
            status = events[-1][2].split("\n", 1)[0]
            if status in ("error", "unavailable"):
                self.fail(events[-1][2])
            if status == state:
                return
        self.fail(f"Voice did not reach {state}")

    def test_real_cpu_synthesis_from_streamed_model_answer(self):
        helper = self.helper()
        helper.send(session.SUBMIT, "hello")
        helper.until(session.DONE)
        self.until_voice(helper, "speaking")
        self.until_voice(helper, "idle")
        clips = list(self.root.glob("clip-*.pcm"))
        self.assertEqual(len(clips), 1)
        pcm = clips[0].read_bytes()
        self.assertGreater(len(pcm), 1000)
        self.assertTrue(any(pcm))
        self.assertFalse(self.request({"op": "status"})["status"]["speaking"])

    def test_real_piper_default_synthesizes_non_silent_audio(self):
        if not (os.environ.get("KVA_PIPER_DATA_HOME") and os.environ.get("KVA_PIPER_BINARY")):
            self.skipTest("Set KVA_PIPER_DATA_HOME and KVA_PIPER_BINARY for opt-in Piper check")
        selection = subprocess.run([sys.executable, "-B", str(session.__file__), "--tts-default"],
                                   env=self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(selection.returncode, 0, selection.stderr)
        self.assertEqual(selection.stdout.strip(), "piper-en-us-kristin-medium")
        helper = Helper(self.endpoint, ("--provider", selection.stdout.strip()), self.env, voice=True)
        self.addCleanup(helper.close)
        helper.parent.settimeout(30)
        helper.until(session.READY)
        started = time.monotonic()
        helper.send(session.SUBMIT, "hello")
        helper.until(session.DONE)
        self.until_voice(helper, "speaking")
        first_audio = time.monotonic() - started
        self.until_voice(helper, "idle")
        clips = list(self.root.glob("clip-*.pcm"))
        self.assertEqual(len(clips), 1)
        pcm = clips[0].read_bytes()
        self.assertGreater(len(pcm), 1000)
        self.assertEqual(len(pcm) % 2, 0)
        samples = [value for (value,) in struct.iter_unpack("<h", pcm)]
        duration = len(samples) / 22050
        peak = max(abs(value) for value in samples) / 32768
        rms = math.sqrt(sum((value / 32768) ** 2 for value in samples) / len(samples))
        clipped = sum(abs(value) >= 32760 for value in samples) / len(samples)
        self.assertGreater(duration, 0.2)
        self.assertGreater(rms, 0.002)
        self.assertLess(rms, 0.8)
        self.assertLess(clipped, 0.01)
        print(f"Piper PCM: {duration:.2f}s, peak {peak:.3f}, RMS {rms:.3f}, clipped {clipped:.4%}, first voice state {first_audio:.2f}s")
        self.assertLess(first_audio, 30)

    def test_piper_stop_ends_owned_playback_and_sink_process(self):
        if not (os.environ.get("KVA_PIPER_DATA_HOME") and os.environ.get("KVA_PIPER_BINARY")):
            self.skipTest("Set KVA_PIPER_DATA_HOME and KVA_PIPER_BINARY for opt-in Piper check")
        (self.root / "delay").write_text("20")
        helper = Helper(self.endpoint, ("--provider", "piper-en-us-kristin-medium"),
                        self.env, voice=True)
        self.addCleanup(helper.close)
        helper.parent.settimeout(30)
        helper.until(session.READY)
        helper.send(session.SUBMIT, "hello")
        helper.until(session.DONE)
        self.until_voice(helper, "speaking")
        self.wait_for(lambda: bool(list(self.root.glob("clip-*.pcm"))), timeout=3)
        clip = next(self.root.glob("clip-*.pcm"))
        sink_pid = int(clip.stem.removeprefix("clip-"))
        started = time.monotonic()
        helper.send(session.CANCEL)
        helper.until(session.CANCELLED)
        self.wait_for(lambda: not self.request({"op": "status"})["status"]["speaking"], timeout=0.5)
        self.wait_for(lambda: not Path(f"/proc/{sink_pid}").exists(), timeout=1)
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 1)
        print(f"Piper Stop: owned playback and private sink ended in {elapsed:.3f}s")

    def test_cancel_after_generation_stops_only_owned_audio(self):
        (self.root / "delay").write_text("3")
        helper = self.helper()
        helper.send(session.SUBMIT, "hello")
        helper.until(session.DONE)
        self.until_voice(helper, "speaking")
        started = time.monotonic()
        helper.send(session.CANCEL)
        helper.until(session.CANCELLED)
        self.wait_for(lambda: not self.request({"op": "status"})["status"]["speaking"], timeout=0.5)
        self.assertLess(time.monotonic() - started, 0.5)
        # A new ordinary client remains authoritative over its own playback.
        other = self.request({"op": "speak", "text": "another client's audio", "model": "espeak"})
        self.assertTrue(other["ok"], other)
        helper.send(session.CANCEL)
        helper.until(session.CANCELLED)
        self.assertTrue(self.request({"op": "status"})["status"]["speaking"])

    def test_native_chat_bridge_observes_spoken_turns(self):
        executable = os.environ.get("KVA_CHAT_TEST_BINARY")
        if not executable:
            self.skipTest("Supply KVA_CHAT_TEST_BINARY for native speech integration")
        result = subprocess.run([executable, "--spoken-backend", self.endpoint, "test:local"],
                                 env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stdout.count(b"Voice lifecycle observed"), 2)
        self.assertEqual(len(list(self.root.glob("clip-*.pcm"))), 2)

    def test_idle_daemon_restart_before_next_reply(self):
        helper = self.helper()
        # Ensure the first discovery actually completed before losing service.
        if not any(event[0] == session.VOICE_STATE and event[2].startswith("idle\n") for event in helper.events):
            self.until_voice(helper, "idle")
        self.daemon.terminate()
        self.daemon.wait(timeout=4)
        self.assertFalse(self.control.exists())
        helper.send(session.SUBMIT, "hello")
        helper.until(session.DONE)
        self.until_voice(helper, "speaking")
        self.until_voice(helper, "idle")
        self.assertNotEqual(self.request({"op": "status"})["status"]["pid"], self.daemon.pid)

    def test_two_avatars_wait_then_stale_cancel_preserves_successor(self):
        (self.root / "delay").write_text("3")
        first, second = self.helper(), self.helper()
        first.send(session.SUBMIT, "first avatar")
        first.until(session.DONE)
        self.until_voice(first, "speaking")
        second.send(session.SUBMIT, "second avatar")
        second.until(session.DONE)
        self.until_voice(second, "waiting")
        first.send(session.CANCEL)
        first.until(session.CANCELLED)
        self.until_voice(second, "speaking")
        first.send(session.CANCEL)  # Old client must not issue a global stop.
        first.until(session.CANCELLED)
        self.assertTrue(self.request({"op": "status"})["status"]["speaking"])
        second.send(session.CANCEL)
        second.until(session.CANCELLED)
        self.wait_for(lambda: not self.request({"op": "status"})["status"]["speaking"], timeout=0.5)

    def test_two_avatars_and_legacy_client_keep_turn_ownership(self):
        (self.root / "delay").write_text("2")
        first, second = self.helper(), self.helper()
        first.send(session.SUBMIT, "first avatar")
        first.until(session.DONE)
        self.until_voice(first, "speaking")
        second.send(session.SUBMIT, "second avatar")
        second.until(session.DONE)
        self.until_voice(second, "waiting")

        # The old client intentionally replaces first's audio. Neither an
        # old Avatar Stop nor a waiting Avatar may claim that legacy turn.
        legacy = self.request({"op": "speak", "text": "legacy client audio", "model": "espeak"})
        self.assertTrue(legacy["ok"], legacy)
        first.send(session.CANCEL)
        first.until(session.CANCELLED)
        self.assertTrue(self.request({"op": "status"})["status"]["speaking"])
        self.assertFalse(any(event[0] == session.VOICE_STATE and event[2].startswith("speaking\n")
                             for event in second.events))

        # Once ordinary audio ends, the waiting Avatar gets its own turn.
        self.until_voice(second, "speaking")
        second.send(session.CANCEL)
        second.until(session.CANCELLED)
        self.wait_for(lambda: not self.request({"op": "status"})["status"]["speaking"], timeout=0.5)

    def test_helper_death_expires_owned_playback_lease(self):
        (self.root / "delay").write_text("20")
        helper = self.helper()
        helper.send(session.SUBMIT, "orphan cleanup")
        helper.until(session.DONE)
        self.until_voice(helper, "speaking")
        started = time.monotonic()
        helper.process.kill()
        helper.process.wait(timeout=2)
        self.wait_for(lambda: not self.request({"op": "status"})["status"]["speaking"], timeout=7)
        self.assertLess(time.monotonic() - started, 7)


if __name__ == "__main__":
    unittest.main(verbosity=2)
