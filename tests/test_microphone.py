"""Private dictation wiring with a local fake daemon; never opens audio."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'session'))
from kilix_avatar_microphone import Microphone, transcript


class MicrophoneTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='kvm-')
        self.addCleanup(self.temp.cleanup)
        self.calls=[];self.events=[];self.receiver=None;self.owner=None
        test=self
        class Client:
            paths=SimpleNamespace(session_dir=lambda: test.temp.name)
            def prepare(self,cancel):return {'capabilities':['owned-dictation/v1']}
            def request(self,request):
                test.calls.append(request)
                op=request['op']
                if op=='owned-dictate':
                    test.owner=request['owner'];test.receiver=request['sock']
                    test.deliver({'listening':True})
                if op=='owned-stop-dictation' and test.receiver:
                    test.deliver({'final':'hello world'})
                return {'ok':True,'active':True}
        self.mic=Microphone(lambda *e:self.events.append(e),client_factory=Client)
        self.addCleanup(self.mic.close)

    def deliver(self,value):
        with socket.socket(socket.AF_UNIX,socket.SOCK_DGRAM) as endpoint:
            try:endpoint.sendto(json.dumps(value).encode(),self.receiver)
            except FileNotFoundError:pass

    def wait(self,predicate):
        deadline=time.monotonic()+2
        while time.monotonic()<deadline:
            if predicate():return
            time.sleep(.01)
        self.fail(str(self.events))

    def press(self):
        self.mic.command(1,'press')
        time.sleep(.08)
        self.assertFalse(self.calls)
        self.mic.command(2,'down')
        self.wait(lambda:any(e[1]=='recording' for e in self.events))

    def test_press_release_delivers_final_for_submit_and_no_capture_when_idle(self):
        self.press();self.mic.command(2,'up')
        self.wait(lambda:any(e[1]=='transcript' for e in self.events))
        self.assertIn((2,'transcript','hello world'),self.events)
        self.assertEqual(sum(r['op']=='owned-dictate' for r in self.calls),1)
        stops=[r for r in self.calls if r['op']=='owned-stop-dictation']
        self.assertTrue(stops)
        self.assertTrue(all(r['owner']==self.owner for r in stops))

    def test_blur_discards_delayed_final(self):
        self.press();self.mic.command(3,'blur')
        self.wait(lambda:any(r['op']=='owned-stop-dictation' for r in self.calls))
        self.assertFalse(any(e[1]=='transcript' for e in self.events))

    def test_on_is_focus_and_reply_gated(self):
        self.mic.set_busy(True);self.mic.command(1,'on');time.sleep(.12)
        self.assertFalse(self.calls)
        self.mic.set_busy(False)
        self.wait(lambda:any(e[1]=='recording' for e in self.events))
        self.assertEqual(next(r for r in self.calls if r['op']=='owned-dictate')['silence_ms'],3000)
        self.mic.set_busy(True)
        self.wait(lambda:any(r['op']=='owned-stop-dictation' for r in self.calls))
        self.assertFalse(any(e[1]=='transcript' for e in self.events))
        self.mic.command(2,'off')

    def test_close_stops_only_this_owner(self):
        self.press();self.mic.close()
        self.assertFalse(self.mic.worker.is_alive())
        self.assertTrue(any(r['op']=='owned-stop-dictation' and r['owner']==self.owner for r in self.calls))

    def test_renderer_heartbeat_expiry_stops_recording(self):
        self.press()
        with self.mic.lock:self.mic.last_heartbeat=time.monotonic()-3
        self.wait(lambda:any(r['op']=='owned-stop-dictation' for r in self.calls))
        self.assertFalse(any(e[1]=='transcript' for e in self.events))

    def test_text_is_sanitized(self):
        self.assertEqual(transcript('hi\nthere\x00\x1b'),'hi there')


if __name__=='__main__':unittest.main()
