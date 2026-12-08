import json
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import patch

import demo
import manage


class PurchaseContractTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {"DEMO_DB": self.directory.name + "/test.sqlite"})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(self.directory.cleanup)

    def proposal(self, scenario="happy", run="test", extra=None):
        demo.begin({"run": run, "engine": "dts", "scenario": scenario})
        offer = demo.canonical(scenario, "A")
        if extra:
            offer.update(extra)
        return demo.cost({"run": run, "offers": [offer]})

    def test_exact_budget_boundary_is_automatic(self):
        proposal = self.proposal(extra={"unit_cents": 1070})
        self.assertEqual(proposal["total_cents"], 216000)
        self.assertFalse(proposal["approval_required"])

    def test_one_cent_above_budget_requires_approval(self):
        proposal = self.proposal(extra={"unit_cents": 1070, "shipping_cents": 2001})
        self.assertTrue(proposal["approval_required"])

    def test_duplicate_commit_has_one_effect(self):
        proposal = self.proposal()
        request = {"run": "test", "hash": proposal["hash"]}
        self.assertEqual(demo.commit(request), demo.commit(request))
        self.assertEqual(len(demo.status({"run": "test"})["reservations"]), 1)

    def test_approval_is_bound_to_exact_proposal(self):
        proposal = self.proposal("approval")
        with self.assertRaisesRegex(demo.DemoError, "Matching human approval"):
            demo.commit({"run": "test", "hash": proposal["hash"]})
        with self.assertRaisesRegex(demo.DemoError, "different proposal"):
            demo.approve({"run": "test", "hash": "wrong", "approved": True})
        demo.approve({"run": "test", "hash": proposal["hash"], "approved": True})
        self.assertEqual(demo.commit({"run": "test", "hash": proposal["hash"]})["status"], "reserved")

    def test_changed_stock_after_approval_never_reserves(self):
        proposal = self.proposal("stale")
        demo.approve({"run": "test", "hash": proposal["hash"], "approved": True})
        with self.assertRaisesRegex(demo.DemoError, "Supplier changed"):
            demo.commit({"run": "test", "hash": proposal["hash"]})
        self.assertEqual(demo.status({"run": "test"})["reservations"], [])

    def test_expired_quote_and_rejected_approval_never_reserve(self):
        proposal = self.proposal("approval")
        demo.approve({"run": "test", "hash": proposal["hash"], "approved": False})
        with self.assertRaisesRegex(demo.DemoError, "Matching human"):
            demo.commit({"run": "test", "hash": proposal["hash"]})
        with patch("demo.time.time", return_value=demo.time.time() + 1801):
            with self.assertRaisesRegex(demo.DemoError, "expired"):
                demo.commit({"run": "test", "hash": proposal["hash"]})

    def test_transient_failure_is_isolated_to_supplier_and_run(self):
        demo.begin({"run": "retry", "engine": "automation", "scenario": "retry"})
        with self.assertRaises(demo.TransientSupplierError):
            demo.quote({"run": "retry", "supplier": "B"})
        self.assertEqual(demo.quote({"run": "retry", "supplier": "B"})["supplier_code"], "B")
        self.assertEqual(demo.quote({"run": "retry", "supplier": "A"})["vendor"], "A")

    def test_engines_do_not_share_mutable_run(self):
        self.proposal()
        with self.assertRaisesRegex(demo.DemoError, "different input"):
            demo.begin({"run": "test", "engine": "automation", "scenario": "happy"})


class OperatorEvidenceTests(unittest.TestCase):
    def test_publish_502_requires_exact_artifact_readback_without_retry(self):
        workflow = {"definition": {}, "kind": "Stateful"}
        parameters = {"toolsUrl": {"type": "String", "value": "https://example.invalid"},
                      "demoKey": {"type": "String", "value": "test-key"}}
        for matches in (True, False):
            with self.subTest(matches=matches), tempfile.TemporaryDirectory() as directory:
                error = RuntimeError("publish HTTP 502")
                error.__cause__ = HTTPError("https://example.invalid", 502, "Bad Gateway", {}, None)
                actual = {"workflow.json": workflow, "parameters.json": parameters if matches else {}}
                responses = [None, None, error, {"properties": {"files": actual}}, None,
                             {"properties": {"files": {"workflow.json": workflow}, "health": "Healthy"}},
                             {"value": "https://example.invalid/trigger"}]
                with patch("manage.load", return_value={"url": "https://example.invalid", "key": "test-key"}), \
                     patch("manage.urlopen"), patch("manage.Path") as source, \
                     patch("manage.LOCAL", Path(directory)), \
                     patch("manage.automation_request", side_effect=responses) as request, \
                     patch("builtins.print"):
                    source.return_value.read_text.return_value = json.dumps(workflow)
                    if matches:
                        manage.deploy_automation()
                        self.assertEqual((Path(directory) / "automation-trigger.txt").read_text(),
                                         "https://example.invalid/trigger")
                    else:
                        with self.assertRaisesRegex(RuntimeError, "publish HTTP 502"):
                            manage.deploy_automation()
                        self.assertFalse((Path(directory) / "automation-trigger.txt").exists())
                    self.assertEqual(sum(call.args[0] == "deployWorkflowArtifacts"
                                         for call in request.call_args_list), 1)

    def test_capture_keeps_native_failure_but_excludes_signed_payload_links(self):
        state = {"run": {"engine": "automation"}, "events": [], "reservations": []}
        native = {"properties": {"status": "Failed", "actions": {
            "Begin": {"status": "Failed", "code": "BadRequest",
                      "inputsLink": {"uri": "https://example.invalid/?sig=private"},
                      "outputsLink": {"uri": "https://example.invalid/?sig=private"}}}}}
        with tempfile.TemporaryDirectory() as directory:
            with patch("manage.call", return_value=state), \
                 patch("manage.load", return_value={"automation_runs": {"test": "native-id"}}), \
                 patch("manage.automation_request", return_value=native), \
                 patch("manage.Path", side_effect=lambda name: Path(directory) / name), \
                 patch("builtins.print"):
                manage.capture("test")
            text = (Path(directory) / "evidence" / "test.json").read_text()
            evidence = json.loads(text)
            self.assertEqual(evidence["automation"]["status"], "Failed")
            self.assertEqual(evidence["automation"]["actions"]["Begin"]["code"], "BadRequest")
            self.assertNotIn("sig=private", text)

    def test_failed_trigger_preserves_native_identity_without_retrying(self):
        error = HTTPError("https://example.invalid", 502, "Bad Gateway",
                          {"x-ms-workflow-run-id": "failed-native-id"}, BytesIO(b"failure"))
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "session.json"
            with patch.dict(os.environ, {"AUTOMATION_TRIGGER_URL": "https://example.invalid"}), \
                 patch("manage.urlopen", side_effect=error) as request, \
                 patch("manage.load", return_value={}), \
                 patch("manage.SESSION", destination), patch("builtins.print"):
                with self.assertRaisesRegex(RuntimeError, "HTTP 502"):
                    manage.run("happy", "automation")
            request.assert_called_once()
            runs = json.loads(destination.read_text())["automation_runs"]
            self.assertEqual(list(runs.values()), ["failed-native-id"])


if __name__ == "__main__":
    unittest.main()
