#!/usr/bin/env python3
"""Saved Avatar volume, actual helper round trips and active speech updates."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'session'))
from kilix_avatar_preferences import VolumePreference
from kilix_avatar_voice import SpeechScheduler
from test_voice import FakeVoice
from test_session import FakeServer, Helper, session


def wait_for(predicate):
    deadline = time.monotonic()+3
    while not predicate() and time.monotonic()<deadline:
        time.sleep(.005)
    if not predicate():
        raise AssertionError('Volume update did not arrive')


class VolumeVoice(FakeVoice):
    def prepare(self, cancelled):
        return {'capabilities': ['owned-speech/v1', 'owned-speech-volume/v1']}

    def request(self, message):
        if message['op'] == 'owned-volume':
            self.requests.append(dict(message))
            return {'ok': True, 'applied': True}
        return super().request(message)


class VolumeTests(unittest.TestCase):
    def test_private_atomic_preference_and_invalid_file(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'XDG_CONFIG_HOME': root}):
            preference = VolumePreference()
            self.assertEqual(preference.load(), 100)
            self.assertFalse(preference.root.exists())
            for level in (0, 20, 73, 100):
                preference.save(level)
                self.assertEqual(VolumePreference().load(), level)
            self.assertEqual(preference.path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(preference.root.stat().st_mode & 0o777, 0o700)
            self.assertEqual(list(preference.root.iterdir()), [preference.path])
            for record in ({'schema': 1, 'volume': 101}, {'schema': 1, 'volume': True}, []):
                preference.path.write_text(json.dumps(record))
                with self.assertRaises(ValueError):
                    preference.load()
            preference.path.unlink()
            target = Path(root)/'announcement-volume'
            target.write_text('20')
            preference.path.symlink_to(target)
            with self.assertRaises(OSError):
                preference.load()
            preference.save(75)
            self.assertEqual(target.read_text(), '20')
            self.assertEqual(preference.load(), 75)

    def test_actual_helper_load_preview_save_and_reopen(self):
        server = FakeServer()
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as root:
                env = dict(os.environ, XDG_CONFIG_HOME=root)
                endpoint = f'http://127.0.0.1:{server.server_port}'
                helper = Helper(endpoint, env=env)
                try:
                    self.assertEqual(helper.until(session.VOLUME_STATE, 0)[-1][2], '100\n')
                    helper.until(session.READY, 0)
                    helper.send(session.VOLUME, '0\nsave')
                    self.assertEqual(helper.until(session.VOLUME_STATE, 0)[-1][2], '0\n')
                    helper.send(session.VOLUME, '73\npreview')
                    # A later round trip proves the preview was processed.
                    helper.send(session.SUBMIT, 'hello')
                    helper.until(session.DONE)
                    path = Path(root)/'kilix-avatar/volume.json'
                    self.assertEqual(json.loads(path.read_text())['volume'], 0)
                    helper.send(session.VOLUME, '73\nsave')
                    self.assertEqual(helper.until(session.VOLUME_STATE, 0)[-1][2], '73\n')
                finally:
                    helper.close()
                reopened = Helper(endpoint, env=env)
                try:
                    self.assertEqual(reopened.until(session.VOLUME_STATE, 0)[-1][2], '73\n')
                finally:
                    reopened.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_active_and_future_phrases_receive_only_avatar_gain(self):
        client = VolumeVoice()
        client.release = False
        events = []
        scheduler = SpeechScheduler(lambda *event: events.append(event), volume=75,
                                    client_factory=lambda: client)
        try:
            scheduler.begin(1)
            scheduler.feed(1, 'First phrase.', final=True)
            wait_for(lambda: any(event[1] == 'speaking' for event in events))
            first = next(r for r in client.requests if r['op'] == 'owned-speak')
            self.assertEqual(first['volume'], 75)
            scheduler.set_volume(0)
            wait_for(lambda: any(r['op'] == 'owned-volume' for r in client.requests))
            changed = next(r for r in client.requests if r['op'] == 'owned-volume')
            self.assertEqual(changed['volume'], 0)
            self.assertEqual(changed['owner'], scheduler.owner)
            self.assertEqual(changed['turn'], client.active['turn'])
            client.release = True
            wait_for(lambda: any(event[0] == 1 and event[1] == 'idle' for event in events))
            scheduler.set_volume(100)
            scheduler.begin(2)
            scheduler.feed(2, 'Next phrase.', final=True)
            wait_for(lambda: len(client.turns) == 2)
            requests = [r for r in client.requests if r['op'] == 'owned-speak']
            self.assertEqual(requests[-1]['volume'], 100)
            self.assertNotIn('model', requests[-1])
            self.assertNotIn('voice', requests[-1])
        finally:
            scheduler.close()

    def test_old_service_never_ignores_saved_quiet_volume(self):
        client = FakeVoice()
        events = []
        scheduler = SpeechScheduler(lambda *event: events.append(event), volume=0,
                                    client_factory=lambda: client)
        try:
            scheduler.begin(1)
            scheduler.feed(1, 'Do not play at full volume.', final=True)
            wait_for(lambda: any(event[1] == 'error' for event in events))
            self.assertFalse(client.turns)
            self.assertIn('Update kilix-voice', next(e[2] for e in events if e[1] == 'error'))
        finally:
            scheduler.close()


if __name__ == '__main__':
    unittest.main(verbosity=2)
