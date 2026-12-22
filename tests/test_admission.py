"""Deterministic proof of the dispatcher-to-worker slot handoff."""

import unittest

from nci_sip_mcp.admission import MAX_CONCURRENT_CALLS, Admission, AdmissionRefusedError


class SlotOwnershipTest(unittest.TestCase):
    def test_worker_arriving_after_dispatch_release_neither_runs_nor_returns_another_slot(self):
        admission = Admission()
        abandoned = admission.admit(tool=False)
        abandoned.release(worker=False)
        held = [admission.admit(tool=False) for _ in range(MAX_CONCURRENT_CALLS)]

        def while_another_worker_owns_a_slot():
            abandoned.run(lambda: self.fail("An abandoned worker ran producer work"))
            with self.assertRaises(AdmissionRefusedError):
                admission.admit(tool=False)
            return "finished"

        self.assertEqual(held[0].run(while_another_worker_owns_a_slot), "finished")
        replacement = admission.admit(tool=False)
        with self.assertRaises(AdmissionRefusedError):
            admission.admit(tool=False)
        for slot in (*held[1:], replacement):
            slot.release(worker=False)
