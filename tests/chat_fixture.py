#!/usr/bin/env python3
"""Deterministic private-session peer for native PTY input tests; no services."""
import argparse
import json
import os
import socket
import struct
import sys

HEADER = struct.Struct("!4sIII")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fd", type=int, required=True)
    args, _ = parser.parse_known_args()
    channel = socket.socket(fileno=args.fd)
    if os.environ.get("KVA_FIXTURE_ARGV"):
        record = os.environ["KVA_FIXTURE_ARGV"]
        with open(record + ".tmp", "w", encoding="utf-8") as handle:
            json.dump(sys.argv[1:], handle)
        os.replace(record + ".tmp", record)
    model = "test:local"

    def send(kind, turn, text=""):
        payload = text.encode()
        channel.sendall(HEADER.pack(b"KVA1", kind, turn, len(payload)) + payload)

    send(102, 0, "test:local\nsecond:local")
    send(101, 0, model)
    send(110, 0, "idle\nVoice ready")
    with open(os.environ["KVA_FIXTURE_COMMANDS"], "a", encoding="utf-8") as log:
        while raw := channel.recv(32785):
            magic, kind, turn, length = HEADER.unpack(raw[:16])
            assert magic == b"KVA1" and len(raw) == length + 16
            text = raw[16:].decode()
            log.write(json.dumps([kind, turn, text]) + "\n")
            log.flush()
            if kind == 5:
                break
            if kind == 1:
                send(103, turn, "A partial response")
            elif kind == 2:
                send(106, turn, "partial")
            elif kind in (3, 4, 6):
                if kind == 4:
                    model = text
                send(101, turn, model)
            elif kind == 7:
                send(110, turn, "muted\nVoice off" if text == "0" else "idle\nVoice ready")
    channel.close()


if __name__ == "__main__":
    main()
