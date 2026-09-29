#!/usr/bin/env python3
"""Speech scheduling tests: no audio devices and no live voice daemon."""
from __future__ import annotations

from pathlib import Path
from copy import deepcopy
import sys
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "session"))
from kilix_avatar_voice import (PIPER_MODEL, SpeechFilter, SpeechScheduler,
                                phrase_end, piper_fits, readable_phrase)


class PiperDefaultTests(unittest.TestCase):
    def test_only_installed_live_fitting_piper_is_a_default(self):
        report = {"schema": "plebian.models.voice-sizing/v1-development",
                  "task": "tts", "resource_source": "live", "selected_model": None,
                  "qualification_eligible": False,
                  "candidates": [{"id": PIPER_MODEL, "task": "tts", "backend": "cpu",
                                  "profile_id": "piper-en-us-kristin-medium-cpu-res02",
                                  "installed": True, "runtime_supported": True,
                                  "verdict": "estimated-fit",
                                  "inference": {"verdict": "estimated-fit"}}]}
        self.assertTrue(piper_fits(report))
        for mutation in (
                lambda r: r.update(resource_source="fixture"),
                lambda r: r.update(selected_model=PIPER_MODEL),
                lambda r: r["candidates"][0].update(installed=False),
                lambda r: r["candidates"][0].update(runtime_supported=False),
                lambda r: r["candidates"][0].update(verdict="unknown"),
                lambda r: r["candidates"][0]["inference"].update(verdict="unknown"),
                lambda r: r["candidates"][0].update(profile_id="different")):
            changed = deepcopy(report)
            mutation(changed)
            self.assertFalse(piper_fits(changed))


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
                if self.fail_playback:
                    record.update(state="failed", detail="Synthetic sink failure", playing=False)
                elif self.invalid_state:
                    record.update(state="unsupported", playing=True)
                elif self.release and record["polls"] >= 2:
                    record.update(state="completed", playing=False)
                return dict(record, ok=True)
            if op == "owned-stop":
                matches = self.active and self.active["owner"] == message["owner"] and self.active["turn"] == message["turn"]
                if matches:
                    self.active.update(state="cancelled", playing=False)
                return {"ok": True, "stopped": bool(matches)}
            raise AssertionError(f"Unexpected voice command: {op}")


class SpeechTests(unittest.TestCase):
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
        # The daemon's own reason reaches the user, not a generic message.
        self.assertIn("Synthetic sink failure",
                      next(event[2] for event in events if event[1] == "error"))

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
