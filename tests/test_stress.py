#!/usr/bin/env python3
"""Opt-in Linux controller/resource stress with local fixtures, never real audio.

This checks the helper's resource stability, not renderer FPS or real-model speed.
Use an explicit output directory outside the product source tree.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import tempfile
import threading
import time

from test_session import FakeServer, Helper, session


def resources(pid):
    status = {}
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        key, _, value = line.partition(":")
        status[key] = value.strip()
    return {"rss_kib": int(status["VmRSS"].split()[0]),
            "threads": int(status["Threads"]),
            "fds": len(list(Path(f"/proc/{pid}/fd").iterdir()))}


def answer(helper, prompt):
    helper.send(session.SUBMIT, prompt)
    return "".join(event[2] for event in helper.until(session.DONE) if event[0] == session.DELTA)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turns", type=int, default=1000)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not 100 <= args.turns <= 100000 or args.turns % 10:
        parser.error("--turns must be a multiple of ten between 100 and 100000")
    args.output.mkdir(parents=True, exist_ok=False)
    server = FakeServer()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    record = {"scope": "synthetic controller stress; no renderer, real model or audio",
              "requested_turns": args.turns, "completed_turns": 0, "samples": [],
              "cancellation_seconds": [], "failures": [], "started": time.time()}
    helper = None
    started = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix="history-", dir=args.output) as root:
            helper = Helper(f"http://127.0.0.1:{server.server_port}",
                            ("--conversation", "stress"), dict(os.environ, XDG_STATE_HOME=root))
            helper.until(session.READY)
            previous = None
            for number in range(1, args.turns + 1):
                action = number % 10
                if action == 0:
                    helper.send(session.RESET)
                    helper.until(session.READY)
                    previous = None
                elif action == 2:
                    server.stalled.clear()
                    server.disconnected.clear()
                    helper.send(session.SUBMIT, "stall")
                    assert server.stalled.wait(2), "Backend did not receive the stalled request"
                    cancel_start = time.monotonic()
                    helper.send(session.CANCEL)
                    assert helper.until(session.CANCELLED)[-1][2] == "partial"
                    assert server.disconnected.wait(0.5), "Cancellation did not close transport"
                    elapsed = time.monotonic() - cancel_start
                    record["cancellation_seconds"].append(elapsed)
                    assert elapsed < 0.5, "Local cancellation exceeded 500 ms"
                elif action == 3:
                    helper.send(session.SUBMIT, "broken")
                    helper.until(session.ERROR)
                elif action == 4:
                    expected = "Earlier: " + (previous or "nothing")
                    assert answer(helper, "remember") == expected, "Failed turn polluted context"
                    previous = "remember"
                elif action == 5:
                    helper.send(session.REFRESH)
                    helper.until(session.READY)
                elif action == 6:
                    helper.send(session.SELECT, "second:local")
                    helper.until(session.READY)
                elif action == 7:
                    assert answer(helper, "large") == "x" * 15360
                    previous = "large"
                else:
                    assert answer(helper, "unicode") == "Café — 猫. Red"
                    previous = "unicode"
                # Keep the harness itself bounded; samples concern the child.
                helper.events.clear()
                server.requests.clear()
                record["completed_turns"] = number
                if number % 20 == 0:
                    time.sleep(0.02)  # Let completed worker teardown settle.
                    record["samples"].append(dict(turn=number, **resources(helper.process.pid)))
                if number % 100 == 0:
                    (args.output / "results.json").write_text(json.dumps(record, indent=2))
                    print(f"{number}/{args.turns}: {record['samples'][-1]}", flush=True)
            samples = record["samples"]
            warm = samples[2:]
            assert warm, "No post-warmup resource samples"
            assert max(row["fds"] for row in warm) - min(row["fds"] for row in warm) <= 2, "File descriptors grew"
            assert max(row["threads"] for row in warm) <= 4, "Workers accumulated"
            assert max(row["rss_kib"] for row in warm) - min(row["rss_kib"] for row in warm) <= 8192, "RSS did not plateau within 8 MiB"
            record["resource_limits_pass"] = True
            cancellations = sorted(record["cancellation_seconds"])
            record["cancellation_median_seconds"] = statistics.median(cancellations)
            record["cancellation_p95_seconds"] = cancellations[min(len(cancellations) - 1, int(len(cancellations) * 0.95))]
            history = json.loads((Path(root) / "kilix-avatar/conversations/stress.json").read_text())
            assert history == {"schema": 1, "messages": []}, "Final confirmed reset was not saved"
    except Exception as error:
        record["failures"].append(f"{type(error).__name__}: {error}")
    finally:
        if helper is not None:
            try:
                helper.close()
            except Exception as error:
                record["failures"].append(f"shutdown: {error}")
            record["helper_returncode"] = helper.process.returncode
            record["helper_stderr"] = helper.stderr.decode("utf-8", errors="replace")[-8192:]
            if helper.process.returncode != 0:
                record["failures"].append("Helper did not exit cleanly")
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        record["seconds"] = time.monotonic() - started
        record["passed"] = record["completed_turns"] == args.turns and not record["failures"]
        (args.output / "results.json").write_text(json.dumps(record, indent=2))
    print(json.dumps({key: value for key, value in record.items() if key not in ("samples", "cancellation_seconds")}))
    return 0 if record["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
