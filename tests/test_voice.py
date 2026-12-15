#!/usr/bin/env python3
"""Speech scheduling tests: no audio devices and no live voice daemon."""
from __future__ import annotations

from pathlib import Path
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "session"))
from kilix_avatar_voice import (SpeechFilter, SpeechScheduler, phrase_end,
                                readable_phrase, select_default_provider, voice_installation)


class SystemVoiceTests(unittest.TestCase):
    def test_short_checkout_path_still_finds_the_managed_runtime(self):
        with patch("kilix_avatar_voice.__file__", "/src/session/kilix_avatar_voice.py"):
            self.test_managed_runtime_is_found_without_local_bin_on_path()


    def test_managed_runtime_is_found_without_local_bin_on_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            runtime = root / "kilix/data/voice/runtime"
            for name in ("first", "second"):
                generation = runtime / "generations" / name
                (generation / "bin").mkdir(parents=True)
                (generation / "bin/kilix-voiced").write_text("# daemon fixture\n")
                package = generation / "lib/kilix-voice/voicelib"
                package.mkdir(parents=True)
                (package / "paths.py").write_text("# shared paths fixture\n")
            current = runtime / "current"
            current.symlink_to("generations/first", target_is_directory=True)
            before = list(sys.path)
            try:
                with patch.dict(os.environ, {"GPU_TERMINAL_HOME": str(root), "PATH": "/usr/bin:/bin"}, clear=True), \
                        patch("kilix_avatar_voice.shutil.which", return_value=None), \
                        patch("kilix_avatar_voice.importlib.import_module", return_value=object()):
                    daemon, _paths = voice_installation()
                self.assertEqual(daemon, current / "bin/kilix-voiced")
                current.unlink()
                current.symlink_to("generations/second", target_is_directory=True)
                self.assertEqual(daemon.resolve(), runtime / "generations/second/bin/kilix-voiced")
            finally:
                sys.path[:] = before

    def test_default_delegates_without_probing_or_changing_system_voice(self):
        with patch("kilix_avatar_voice.subprocess.run", side_effect=AssertionError("No probe")):
            self.assertEqual(select_default_provider(), "auto")


class FakeVoice:
    def __init__(self):
        self.lock = threading.Lock()
        self.requests = []
        self.turns = {}
        self.active = None
        self.busy = False
        self.lost_ack = False
        self.fail_playback = False
        self.invalid_state = False
        self.release = True
        self.preparing = False

    def prepare(self, cancelled):
        return {"capabilities": ["owned-speech/v1"]}

    def interrupt(self):
        pass

    def request(self, message):
        with self.lock:
            self.requests.append(dict(message))
            op = message["op"]
            if op == "owned-speak":
                if self.busy:
                    return {"ok": False, "code": "busy"}
                key = message["utterance"]
                record = {"turn": f"speak-{'0' * 16}-{len(self.turns) + 1}",
                          "state": "speaking", "playing": True, "polls": 0,
                          "owner": message["owner"], "text": message["text"]}
                self.turns[key] = record
                self.active = record
                if self.lost_ack:
                    self.lost_ack = False
                    raise TimeoutError("Acceptance reply was lost")
                return {"ok": True, "turn": record["turn"]}
            if op == "owned-status":
                record = self.turns.get(message["utterance"])
                if record is None or record["owner"] != message["owner"]:
                    return {"ok": True, "state": "unknown", "turn": ""}
                record["polls"] += 1
                if self.preparing:
                    record.update(state="preparing", playing=False)
                elif self.fail_playback:
                    record.update(state="failed", error="Synthetic sink failure", playing=False)
                elif self.invalid_state:
                    record.update(state="unsupported", playing=True)
                elif self.release and record["polls"] >= 2:
                    record.update(state="completed", playing=False)
                else:
                    record.update(state="speaking", playing=True)
                return dict(record, ok=True)
            if op == "owned-stop":
                matches = self.active and self.active["owner"] == message["owner"] and self.active["turn"] == message["turn"]
                if matches:
                    self.active.update(state="cancelled", playing=False)
                return {"ok": True, "stopped": bool(matches)}
            raise AssertionError(f"Unexpected voice command: {op}")


class SpeechTests(unittest.TestCase):
    def test_animation_clock_excludes_preparation_gaps(self):
        client = FakeVoice()
        client.release = False
        animation, events = [], []
        now = [1_000_000_000]
        with patch("kilix_avatar_voice.time.monotonic_ns", side_effect=lambda: now[0]):
            scheduler = SpeechScheduler(lambda *e: events.append(e),
                animation_callback=lambda *e: animation.append(e), client_factory=lambda: client)
            try:
                scheduler.begin(3)
                scheduler.feed(3, "A phrase.", final=True)
                self.wait_for(lambda: len(animation) == 1)
                self.assertEqual(animation[0][3], 1_000_000_000)
                now[0] = 1_400_000_000
                client.preparing = True
                self.wait_for(lambda: any(e[1] == "preparing" for e in events))
                now[0] = 2_000_000_000
                client.preparing = False
                self.wait_for(lambda: len(animation) == 2)
                self.assertEqual(animation[1][3], 1_600_000_000)
                self.assertEqual(animation[0][1], animation[1][1])
            finally:
                scheduler.close()

    def test_identical_consecutive_phrases_have_distinct_playback_origins(self):
        client = FakeVoice()
        animation, events = [], []
        scheduler = SpeechScheduler(lambda *e: events.append(e),
            animation_callback=lambda *e: animation.append(e), client_factory=lambda: client)
        self.addCleanup(scheduler.close)
        scheduler.begin(4)
        scheduler.feed(4, "Same. Same.", final=True)
        self.wait_for(lambda: len(animation) == 2)
        self.assertEqual([e[1] for e in animation], ["Same.", "Same."])
        self.assertLess(animation[0][3], animation[1][3])
        playing = [i for i, e in enumerate(events) if e[1] == "speaking"]
        self.assertFalse(any(e[1] == "idle" for e in events[playing[0]:playing[-1]]))

    def test_animation_uses_accepted_phrase_only_at_playback_and_system_voice(self):
        client = FakeVoice()
        client.release = False
        client.preparing = True
        animation = []
        events = []
        scheduler = SpeechScheduler(lambda *e: events.append(e),
            animation_callback=lambda *e: animation.append(e), client_factory=lambda: client)
        self.addCleanup(scheduler.close)
        scheduler.begin(7)
        scheduler.feed(7, "Mama. ```secret```", final=True)
        self.wait_for(lambda: any(e[1] == "preparing" for e in events))
        self.assertEqual(animation, [])
        request = next(r for r in client.requests if r["op"] == "owned-speak")
        self.assertNotIn("model", request)  # Service selects kilix-female-02 or any saved voice.
        self.assertNotIn("voice", request)
        client.preparing = False
        self.wait_for(lambda: len(animation) == 1)
        self.assertEqual(animation[0][0][0], 7)
        self.assertEqual(animation[0][1], "Mama.")
        self.assertGreater(animation[0][3], 0)
        self.wait_for(lambda: len([r for r in client.requests if r["op"] == "owned-status"]) >= 5)
        self.assertEqual(len(animation), 1)  # Polls must not restart the timeline.
        scheduler.cancel(8)
        self.wait_for(lambda: client.active["state"] == "cancelled")
        self.assertEqual(len(animation), 1)

    def scheduler(self, client=None, enabled=True):
        client = client or FakeVoice()
        events = []
        scheduler = SpeechScheduler(lambda *event: events.append(event), enabled=enabled,
                                     client_factory=lambda: client)
        self.addCleanup(scheduler.close)
        return scheduler, client, events

    def wait_for(self, predicate):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.005)
        self.fail("Speech condition did not become true")

    def test_sentence_boundaries_and_formatting(self):
        self.assertEqual(phrase_end("Mr. Smith uses 3.14. Next"), len("Mr. Smith uses 3.14. "))
        self.assertEqual(phrase_end("1. Start here. Next"), len("1. Start here. "))
        self.assertEqual(phrase_end("unfinished"), 0)
        self.assertEqual(phrase_end("unfinished", True), 10)
        self.assertLessEqual(phrase_end("long " * 100), 240)
        self.assertEqual(phrase_end("猫" * 300), 240)
        self.assertEqual(readable_phrase("## **Read** [this](https://example.invalid)."), "Read this.")

    def test_code_fences_at_every_split(self):
        source = "Read this. ```python\nsecret()\n``` Next. ~~~\nother code\n~~~ Done."
        for split in range(len(source) + 1):
            speech = SpeechFilter()
            result = speech.feed(source[:split]) + speech.feed(source[split:]) + speech.feed("", True)
            self.assertEqual(" ".join(result.split()), "Read this. Next. Done.")

    def test_streamed_sentences_order_no_duplication_or_code(self):
        scheduler, client, events = self.scheduler()
        scheduler.begin(1)
        for part in ("Hello", ". Second sentence", ". ```", "python\ncode", "()\n```", " Final words"):
            scheduler.feed(1, part)
        scheduler.feed(1, "", final=True)
        self.wait_for(lambda: len(client.turns) == 3 and list(client.turns.values())[-1]["state"] == "completed")
        self.assertEqual([r["text"] for r in client.turns.values()], ["Hello.", "Second sentence.", "Final words"])
        self.assertTrue(any(event[1] == "speaking" for event in events))

    def test_long_backlog_does_not_block_generation(self):
        client = FakeVoice()
        client.busy = True
        scheduler, _, events = self.scheduler(client)
        scheduler.begin(1)
        started = time.monotonic()
        for index in range(20):
            scheduler.feed(1, f"Sentence {index}. ")
        scheduler.feed(1, "", final=True)
        self.assertLess(time.monotonic() - started, 0.2)
        self.wait_for(lambda: any(event[1] == "waiting" for event in events))
        client.busy = False
        self.wait_for(lambda: len(client.turns) == 20 and list(client.turns.values())[-1]["state"] == "completed")
        self.assertEqual([r["text"] for r in client.turns.values()], [f"Sentence {i}." for i in range(20)])

    def test_cancel_owned_turn_and_discard_queued_stale_phrases(self):
        client = FakeVoice()
        client.release = False
        scheduler, _, _ = self.scheduler(client)
        scheduler.begin(1)
        scheduler.feed(1, "First. Must not play. ", final=True)
        self.wait_for(lambda: len(client.turns) == 1)
        scheduler.cancel(2)
        scheduler.feed(1, "Stale. ", final=True)
        self.wait_for(lambda: any(r["op"] == "owned-stop" for r in client.requests))
        self.assertEqual(len(client.turns), 1)
        self.assertEqual(next(iter(client.turns.values()))["state"], "cancelled")
        self.assertFalse(any(r["op"] == "stop-speech" for r in client.requests))

    def test_lost_ack_is_reconciled_and_cancelled_not_replayed(self):
        client = FakeVoice()
        client.release = False
        client.lost_ack = True
        scheduler, _, events = self.scheduler(client)
        scheduler.begin(1)
        scheduler.feed(1, "Only once. ", final=True)
        self.wait_for(lambda: any(r["op"] == "owned-stop" for r in client.requests))
        self.assertEqual(len(client.turns), 1)
        self.assertTrue(any(event[1] == "error" for event in events))

    def test_mute_cancels_and_unmute_does_not_replay_old_text(self):
        client = FakeVoice()
        client.release = False
        scheduler, _, _ = self.scheduler(client)
        scheduler.begin(1)
        scheduler.feed(1, "First. Queued. ")
        self.wait_for(lambda: len(client.turns) == 1)
        scheduler.set_enabled(False)
        self.wait_for(lambda: any(r["op"] == "owned-stop" for r in client.requests))
        scheduler.feed(1, "Muted. ")
        scheduler.set_enabled(True)
        scheduler.feed(1, "New text. ", final=True)
        self.wait_for(lambda: len(client.turns) == 2)
        self.assertEqual([r["text"] for r in client.turns.values()], ["First.", "New text."])

    def test_no_client_or_device_is_opened_in_muted_mode(self):
        creations = []
        scheduler = SpeechScheduler(lambda *args: None, enabled=False,
                                     client_factory=lambda: creations.append(True))
        scheduler.begin(1)
        scheduler.feed(1, "Do not speak. ", final=True)
        scheduler.close()
        self.assertEqual(creations, [])

    def test_failed_playback_discards_remaining_automatic_speech(self):
        client = FakeVoice()
        client.fail_playback = True
        scheduler, _, events = self.scheduler(client)
        scheduler.begin(1)
        scheduler.feed(1, "First. Not second. ", final=True)
        self.wait_for(lambda: any(event[1] == "error" for event in events))
        self.assertEqual(len(client.turns), 1)
        self.assertTrue(scheduler.failed)

    def test_unknown_lifecycle_fails_promptly_and_cancels_own_turn(self):
        client = FakeVoice()
        client.invalid_state = True
        scheduler, _, events = self.scheduler(client)
        scheduler.begin(1)
        scheduler.feed(1, "First. Must not follow. ", final=True)
        self.wait_for(lambda: any(event[1] == "error" for event in events))
        self.assertEqual(len(client.turns), 1)
        self.assertEqual(client.active["state"], "cancelled")


if __name__ == "__main__":
    unittest.main(verbosity=2)
