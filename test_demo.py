import os
import tempfile
import unittest
from unittest.mock import patch

import demo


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


if __name__ == "__main__":
    unittest.main()
