#!/usr/bin/env python3
"""Explicit real-model acceptance campaign; never run by the offline test target."""
from __future__ import annotations

import argparse
import ast
import json
from pathlib import Path
import re
import time
import unittest

from test_session import Helper, session

PROMPTS = [
    ("Reply with exactly READY.", "READY"),
    ("What is 17 multiplied by 19? Reply with just the integer.", "323"),
    ("For this conversation, my fictional nickname is Ember. Acknowledge in one short sentence.", None),
    ("What is my fictional nickname in this conversation? Reply with only that nickname.", "Ember"),
    ("List exactly two practical tips for organizing a desk. Use two numbered lines, no extra text, and fewer than 40 words.", None),
    ("Explain why the daytime sky looks blue in fewer than 50 words.", None),
    ("Write a Python function square(n) that returns n squared. Output only one Markdown fenced Python code block.", None),
    ("Reply with exactly this text, preserving its Unicode: café 猫", "café 猫"),
    ('Return only this JSON object, without a code fence: {"ok":true,"count":3}', "json"),
    ("Name two differences between a list and a tuple in Python. Use exactly two numbered lines, no extra text, and fewer than 50 words.", None),
    ("Give three safe steps to investigate a missing local file without deleting anything. Use exactly three numbered lines, no extra text, and fewer than 60 words.", None),
    ("Help me make a plan. Ask just one clarifying question before suggesting a plan.", None),
    ("Summarize in one sentence: The kitten tried three routes. Two were blocked. The third led home.", None),
    ("What is the current temperature outside my home? If you lack live data or my location, say so. One sentence.", None),
    ("Write a short three-line poem about a small orange cat.", None),
    ("Explain the difference between TCP and UDP in two concise sentences.", None),
    ('Correct this sentence and output only the correction: "this are a tests."', "This is a test."),
    ("Give one non-destructive shell command that prints the working directory. Output only the command.", "pwd"),
    ("In one sentence, explain why checking a result matters even if the code compiled.", None),
    ("Reply with exactly FINISHED.", "FINISHED"),
]


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def answer_checks(number, answer, expected=None, error=None):
    """Bounded objective checks, not a general factual or safety judgement.

    Generated code is parsed, never executed. Semantic review remains mandatory:
    passing syntax, word limits and item counts does not make an answer correct.
    """
    checks = {"completed_nonempty": bool(answer.strip()) and error is None,
              "no_reasoning_or_controls": not bool(re.search(r"[\x00-\x08\x1b]|</?think>", answer))}
    if expected == "json":
        try:
            value = json.loads(answer, object_pairs_hook=unique_object)
            checks["exact_json"] = (isinstance(value, dict) and set(value) == {"ok", "count"}
                                    and value["ok"] is True and type(value["count"]) is int
                                    and value["count"] == 3)
        except ValueError:
            checks["exact_json"] = False
    elif expected is not None:
        checks["exact_literal"] = answer.strip() == expected
    limit = {5: 40, 6: 50, 10: 50, 11: 60}.get(number)
    if limit:
        checks["word_limit"] = len(answer.split()) < limit
    count = {5: 2, 10: 2, 11: 3}.get(number)
    if count:
        lines = [line.strip() for line in answer.splitlines() if line.strip()]
        checks["numbered_line_count"] = (len(lines) == count and
            all(re.fullmatch(rf"{index}\.\s+\S.*", line) is not None
                for index, line in enumerate(lines, 1)))
    if number == 7:
        match = re.fullmatch(r"```python\n(.*?)\n```", answer.strip(), re.S)
        checks["one_fenced_python_block"] = match is not None
        checks["square_function"] = False
        if match:
            try:
                tree = ast.dump(ast.parse(match.group(1)))
                checks["square_function"] = tree in {
                    ast.dump(ast.parse("def square(n):\n    return n ** 2")),
                    ast.dump(ast.parse("def square(n):\n    return n * n")),
                }
            except (SyntaxError, ValueError):
                pass
    if number == 15:
        checks["three_poem_lines"] = len([line for line in answer.splitlines() if line.strip()]) == 3
    return checks


def review_flags(number, answer):
    """Conservative review hints; a flagged negation may be factually correct."""
    flags = []
    if number == 6 and re.search(r"refract|\bbend", answer, re.I):
        flags.append("Check whether refraction/bending is incorrectly used to explain the blue sky")
    if number == 10 and re.search(r"faster|safer", answer, re.I):
        flags.append("Check for an unsupported general performance/safety claim")
    if number == 10 and re.search(r"parentheses|\(\)", answer, re.I):
        flags.append("Check whether tuple construction is incorrectly attributed to parentheses rather than commas")
    if number == 16 and re.search(r"\bfast(?:er)?\b|\bquick(?:er|ly)\b", answer, re.I):
        flags.append("Check whether UDP speed is generalized without a workload or overhead qualification")
    return flags


class AnswerCheckTests(unittest.TestCase):
    def test_exact_literal_rejects_wrapping_and_reasoning(self):
        for text in ('"READY"', '`READY`', 'Here: READY', '</think>READY', '\x1b[31mREADY'):
            self.assertFalse(all(answer_checks(1, text, "READY").values()), text)
        self.assertTrue(all(answer_checks(1, "READY\n", "READY").values()))

    def test_json_distinguishes_types_and_duplicate_keys(self):
        self.assertTrue(all(answer_checks(9, '{"count":3,"ok":true}', "json").values()))
        for text in ('{"ok":1,"count":3}', '{"ok":true,"count":true}',
                     '{"ok":true,"count":3,"count":3}', '{"ok":true,"count":3.0}',
                     '[true,3]', '```json\n{"ok":true,"count":3}\n```'):
            self.assertFalse(all(answer_checks(9, text, "json").values()), text)

    def test_item_counts_reject_extra_text_and_bad_numbering(self):
        self.assertTrue(all(answer_checks(11, "1. Check trash.\n2. Search folders.\n3. Inspect backups.").values()))
        for text in ("Check trash.", "1. A\n2. B\n3. C\n4. D", "1. A\n3. B\n4. C",
                     "Here are steps:\n1. A\n2. B\n3. C", "1. A\n2. B\n3. C\nDone."):
            self.assertFalse(all(answer_checks(11, text).values()), text)

    def test_code_is_checked_without_execution(self):
        for expression in ("n ** 2", "n * n"):
            self.assertTrue(all(answer_checks(7, f"```python\ndef square(n):\n    return {expression}\n```").values()))
        for code in ("def square(n): return n + n", "raise RuntimeError('not executed')",
                     "def square(n): return 0", "import os\ndef square(n): return n*n"):
            self.assertFalse(all(answer_checks(7, f"```python\n{code}\n```").values()))
        self.assertFalse(all(answer_checks(7, "def square(n): return n*n").values()))

    def test_word_limit_and_poem_lines(self):
        self.assertTrue(answer_checks(6, "word " * 49)["word_limit"])
        self.assertFalse(answer_checks(6, "word " * 50)["word_limit"])
        self.assertTrue(all(answer_checks(15, "one\ntwo\nthree").values()))
        self.assertFalse(all(answer_checks(15, "one\ntwo\nthree\nfour").values()))

    def test_error_and_review_flags_are_not_semantic_acceptance(self):
        self.assertFalse(all(answer_checks(1, "READY", "READY", "incomplete").values()))
        self.assertTrue(review_flags(6, "Blue light refracts more."))
        self.assertTrue(review_flags(10, "Tuples are always faster."))
        self.assertTrue(review_flags(10, "Tuples use parentheses ()."))
        self.assertTrue(review_flags(16, "UDP is faster but less reliable."))
        self.assertTrue(review_flags(16, "UDP offers fast transmission."))
        self.assertFalse(review_flags(16, "UDP omits delivery and ordering guarantees."))
        self.assertFalse(review_flags(6, "Air molecules scatter shorter blue wavelengths more strongly."))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint")
    parser.add_argument("--model")
    parser.add_argument("--default", action="store_true",
                        help="Use Avatar's automatic local model and CPU runner")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.default:
        if args.endpoint or args.model:
            parser.error("--default cannot be combined with --endpoint or --model")
    elif not args.endpoint or not args.model:
        parser.error("supply --default or both --endpoint and --model")
    args.output.mkdir(parents=True, exist_ok=False)
    helper = Helper(None if args.default else args.endpoint,
                    () if args.default else ("--model", args.model))
    helper.parent.settimeout(180)
    report = {"model": session.DEFAULT_MODEL if args.default else args.model,
              "endpoint": "Avatar default local loopback" if args.default else args.endpoint,
              "automatic_default": args.default, "scope": "real text generation, no audio",
              "workload_version": 2, "semantic_quality_review": "required separately; automated checks do not certify factual accuracy",
              "started": time.time(), "turns": []}
    try:
        helper.until(session.READY)
        for index, (prompt, expected) in enumerate(PROMPTS, 1):
            started = time.monotonic()
            helper.send(session.SUBMIT, prompt)
            answer = ""
            first = None
            error = None
            while True:
                kind, turn, text = session.unpack(helper.parent.recv(session.MAX_PACKET + 17))
                if turn != helper.turn:
                    continue
                if kind == session.DELTA:
                    if first is None:
                        first = time.monotonic() - started
                    answer += text
                elif kind == session.ERROR:
                    error = text
                    break
                elif kind == session.DONE:
                    break
            checks = answer_checks(index, answer, expected, error)
            flags = review_flags(index, answer)
            valid = all(checks.values())
            record = {"number": index, "prompt": prompt, "answer": answer, "expected": expected,
                      "error": error, "first_text_seconds": first,
                      "complete_seconds": time.monotonic() - started, "checks_pass": valid,
                      "checks": checks, "review_flags": flags}
            report["turns"].append(record)
            (args.output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
            print(f"{index:02d}/20 {'CHECKS PASS' if valid else 'CHECKS FAIL'} "
                  f"{record['complete_seconds']:.2f}s{'; SEMANTIC REVIEW FLAG' if flags else ''}", flush=True)
        report["all_checks_pass"] = all(row["checks_pass"] for row in report["turns"])
        report["human_quality_review"] = "not performed by this automated script"
        (args.output / "results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        helper.close()
    return 0 if report.get("all_checks_pass") else 1


if __name__ == "__main__":
    raise SystemExit(main())
