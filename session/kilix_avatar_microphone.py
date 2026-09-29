"""Avatar-owned microphone turns; final transcripts are submitted by the native chat UI."""
from __future__ import annotations
import json
import os
from pathlib import Path
import secrets
import socket
import threading
import time
import unicodedata

from kilix_avatar_voice import VoiceClient, VoiceError


def transcript(value):
    if not isinstance(value, str):
        raise VoiceError('Invalid transcription response')
    return ' '.join(''.join(c if not unicodedata.category(c).startswith('C') else ' '
                            for c in value).split())


class Microphone:
    def __init__(self, callback, *, client_factory=VoiceClient):
        self.callback = callback
        self.client_factory = client_factory
        self.lock = threading.RLock()
        self.mode = 'off'
        self.focused = True
        self.held = self.busy = self.closed = self.blocked = False
        self.epoch = self.serial = 0
        self.last_heartbeat = time.monotonic()
        self.last_event = None
        self.worker = None

    def emit(self, epoch, state, detail):
        with self.lock:
            if self.closed or epoch != self.epoch:
                return
            event = (epoch, state, detail)
            if state != 'transcript' and event == self.last_event:
                return
            self.last_event = event
        try:
            self.callback(*event)
        except (OSError, RuntimeError):
            self.close(join=False)

    def command(self, epoch, action):
        with self.lock:
            if epoch < self.epoch:
                return
            self.last_heartbeat = time.monotonic()
            if action == 'heartbeat':
                return
            self.epoch = epoch
            if self.worker is None:
                self.worker = threading.Thread(target=self.run, name='avatar-microphone', daemon=True)
                self.worker.start()
            if action in ('off', 'press', 'on'):
                self.mode = action
                self.held = self.blocked = False
                self.serial += 1
            elif action in ('focus', 'blur'):
                self.focused = action == 'focus'
                self.held = False
                self.serial += 1
            elif action == 'down' and self.mode == 'press' and self.focused and not self.busy:
                if not self.held:
                    self.held = True
                    self.blocked = False
                    self.serial += 1
            elif action == 'up':
                self.held = False  # Flush this take; its epoch still accepts final text.
            elif action == 'cancel':
                self.held = False
                self.mode = 'off'
                self.serial += 1

    def set_busy(self, busy):
        with self.lock:
            if busy and not self.busy:
                self.serial += 1
                self.held = False
            self.busy = busy

    def wanted(self):
        return (not self.closed and self.focused and not self.busy and not self.blocked
                and time.monotonic()-self.last_heartbeat < 2.5
                and (self.mode == 'on' or self.mode == 'press' and self.held))

    def valid(self, token):
        return (not self.closed and self.serial == token and self.focused and
                not self.busy and self.mode != 'off' and
                time.monotonic()-self.last_heartbeat < 2.5)

    def run(self):
        while not self.closed:
            with self.lock:
                wanted = self.wanted()
                epoch, token, mode = self.epoch, self.serial, self.mode
                focused, busy, blocked = self.focused, self.busy, self.blocked
            if not wanted:
                if not blocked and epoch != 0:
                    state = 'off' if mode == 'off' else 'paused' if busy or not focused else 'idle'
                    detail = ('Microphone off' if mode == 'off' else
                              'Microphone paused while replying or away from this pane' if busy or not focused else
                              'Hold Space to talk; release to send. Shift+Space types a space.' if mode == 'press' else
                              'Microphone waiting for this pane')
                    if not (state == "idle" and self.last_event and self.last_event[:2] == (epoch, "idle")):
                        self.emit(epoch, state, detail)
                time.sleep(.04)
                continue
            try:
                self.capture(epoch, token, mode)
            except Exception as error:
                with self.lock:
                    if self.serial == token:
                        self.blocked = True
                self.emit(epoch, 'error', str(error)[:400])
            with self.lock:
                if self.serial == token and mode == 'press':
                    self.held = False
            time.sleep(.08)

    def capture(self, epoch, token, mode):
        client = self.client_factory()
        self.emit(epoch, 'preparing', 'Opening microphone…')
        status = client.prepare(lambda: not self.valid(token))
        if 'owned-dictation/v1' not in status.get('capabilities', []):
            raise VoiceError('Microphone needs the matching Avatar voice companion (owned-dictation/v1).')
        owner = secrets.token_hex(16)
        path = Path(client.paths.session_dir()) / ('mic-' + secrets.token_hex(6) + '.sock')
        receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        started = False
        stopped = False
        deadline = time.monotonic()+40
        next_renew = 0
        try:
            receiver.bind(str(path))
            os.chmod(path, 0o600)
            receiver.settimeout(.04)
            if not self.wanted() or not self.valid(token):
                return
            # A lost acknowledgement may still have started capture. Cleanup
            # addresses this fresh owner token, never somebody else's turn.
            started = True
            reply = client.request({'op':'owned-dictate', 'owner':owner,
                                    'sock':str(path), 'hold':mode == 'press', 'silence_ms':3000})
            if not reply.get('ok'):
                raise VoiceError(reply.get('error', 'Could not open microphone'))
            while time.monotonic() < deadline:
                with self.lock:
                    valid, wanted = self.valid(token), self.wanted()
                if not wanted and not stopped:
                    client.request({'op':'owned-stop-dictation', 'owner':owner})
                    stopped = True
                    deadline = min(deadline, time.monotonic()+5)
                    if valid:
                        self.emit(epoch, 'finishing', 'Transcribing…')
                if not valid:
                    return
                if time.monotonic() >= next_renew and not stopped:
                    reply = client.request({'op':'owned-dictation-status', 'owner':owner})
                    if not reply.get('ok'):
                        raise VoiceError(reply.get('error', 'Microphone connection lost'))
                    next_renew = time.monotonic()+.5
                try:
                    raw = receiver.recv(65537)
                except socket.timeout:
                    continue
                if len(raw) > 65536:
                    raise VoiceError('Transcription response is too large')
                message = json.loads(raw)
                if 'error' in message:
                    raise VoiceError(message['error'])
                if 'listening' in message and not stopped:
                    self.emit(epoch, 'recording', 'Listening — release Space to finish' if mode == 'press' else 'Listening — sends after 3 seconds of silence')
                if 'partial' in message and not stopped:
                    self.emit(epoch, 'recording', 'Listening: ' + transcript(message['partial'])[:350])
                if 'final' in message:
                    text = transcript(message['final'])
                    if len(text.encode('utf-8')) > 4096:
                        raise VoiceError('Transcription exceeds 4096 bytes. Please use a shorter take.')
                    if self.valid(token) and text:
                        self.emit(epoch, 'transcript', text)
                    self.emit(epoch, 'idle', 'Sending your message…' if text else 'No speech recognized. Try again.')
                    return
            raise VoiceError('Microphone timed out. Release Space and try again.')
        finally:
            if started:
                try:
                    client.request({'op':'owned-stop-dictation', 'owner':owner})
                except (OSError, ValueError, VoiceError):
                    pass  # The daemon also expires abandoned recording leases.
            receiver.close()
            path.unlink(missing_ok=True)

    def close(self, *, join=True):
        with self.lock:
            self.closed = True
            self.serial += 1
        if join and self.worker is not None and threading.current_thread() is not self.worker:
            self.worker.join(timeout=2)
