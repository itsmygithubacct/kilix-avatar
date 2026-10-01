#!/usr/bin/env python3
"""Model default selection is exact, read-only and fails closed in Avatar chat."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import os
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "session"))
import kilix_avatar_models as models


class ModelDefaultTests(unittest.TestCase):
    def setUp(self):
        self.name, self.spec = next(iter(models.EVALUATED.items()))
        self.records = {self.name: {"name": self.name, "digest": self.spec["digest"],
                                    "size": self.spec["model_bytes"]}}

    def response(self, request):
        rows = [{**entry, "verdict": "estimated-fit"} for entry in request["models"]]
        return {"schema": models.RESPONSE_SCHEMA,
                "request_sha256": hashlib.sha256(json.dumps(request, sort_keys=True,
                    separators=(",", ":")).encode()).hexdigest(),
                "resource_source": "live", "context": 8192,
                "selected_model": None, "qualification_eligible": False,
                "shortlist": [self.name], "provisional_candidate": self.name,
                "candidates": rows}

    def test_wizard_preference_resumes_and_respects_decline(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.dict(os.environ, {'KILIX95_STATE_HOME': directory}):
            path = Path(directory) / 'model-wizard.json'
            self.assertEqual(models.wizard_preference(), (False, None))
            def save(answer, phase='complete', names=None):
                path.write_text(json.dumps({'schema': 'kilix.model-wizard/v1', 'answers': {
                    'system-local-llm': {'answer': answer, 'phase': phase, 'models': names or []}}}))
            save('no')
            self.assertEqual(models.wizard_preference(), (True, None))
            save('yes', names=[self.name])
            self.assertEqual(models.wizard_preference(), (True, self.name))
            save('yes', 'planned', [self.name])
            with self.assertRaisesRegex(ValueError, 'licences are pending'):
                models.wizard_preference()
            save('yes', names=['unknown-model'])
            with self.assertRaisesRegex(ValueError, 'unsupported'):
                models.wizard_preference()

    def test_tier_order_and_identity_boundaries(self):
        self.assertEqual(models.DEFAULT_MODEL, "qwen3:0.6b")
        self.assertEqual(list(models.TIER_LABELS.values()),
                         ["Low / Fast", "Medium / Mid", "High / Slow", "Max / Slowest"])
        for name, spec in models.EVALUATED.items():
            records = {name: {"digest": spec["digest"], "size": spec["model_bytes"]}}
            self.assertTrue(models.exact_installed(records, name))
            records[name]["digest"] = "bad"
            self.assertIsNone(models.fitted_default(records, model=name, allow_uninstalled=True))

    def test_exact_installed_identity_and_live_sizer_fit(self):
        def call(_argv, *, input, **_kwargs):
            request = json.loads(input)
            return mock.Mock(returncode=0, stdout=json.dumps(self.response(request)).encode())
        with mock.patch.object(models, "sizer_executable", return_value="/sizer"), \
             mock.patch.object(models.subprocess, "run", side_effect=call) as run:
            self.assertEqual(models.select_default_model(self.records), self.name)
        self.assertEqual(run.call_args.args[0][1:3], ["recommend", "avatar-chat"])

    def test_mismatched_model_or_unavailable_report_keeps_prior_default(self):
        for changed in ({"digest": "0" * 64}, {"size": self.spec["model_bytes"] + 1}):
            records = {self.name: dict(self.records[self.name], **changed)}
            with mock.patch.object(models.subprocess, "run") as run:
                self.assertIsNone(models.select_default_model(records))
                run.assert_not_called()
        with mock.patch.object(models, "sizer_executable", return_value=None):
            self.assertIsNone(models.select_default_model(self.records))

    def test_report_cannot_promote_unknown_or_unsized_model(self):
        def call(_argv, *, input, **_kwargs):
            request = json.loads(input)
            report = self.response(request)
            report["candidates"][0]["verdict"] = "does-not-fit"
            return mock.Mock(returncode=0, stdout=json.dumps(report).encode())
        with mock.patch.object(models, "sizer_executable", return_value="/sizer"), \
             mock.patch.object(models.subprocess, "run", side_effect=call):
            self.assertIsNone(models.select_default_model(self.records))

    def test_uninstalled_candidate_needs_live_fit_but_not_installed_shortlist(self):
        def call(_argv, *, input, **_kwargs):
            request = json.loads(input)
            report = self.response(request)
            report["shortlist"] = []
            report["provisional_candidate"] = None
            return mock.Mock(returncode=0, stdout=json.dumps(report).encode())
        with mock.patch.object(models, "sizer_executable", return_value="/sizer"), \
             mock.patch.object(models.subprocess, "run", side_effect=call):
            self.assertEqual(models.fitted_default({}, allow_uninstalled=True), self.name)
            self.assertIsNone(models.fitted_default({self.name: {"digest": "bad"}}, allow_uninstalled=True))


if __name__ == "__main__":
    unittest.main()
