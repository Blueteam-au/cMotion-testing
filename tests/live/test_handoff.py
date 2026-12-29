import unittest
from unittest.mock import patch

import handoff


class HandoffTest(unittest.TestCase):
    def setUp(self):
        self.job = "a" * 32
        self.msg = dict(version=1, id=self.job, event="pace", node="a", source="a",
                        target="b", round=3, leaseMs=5000, delayMs=20)

    def test_monotonic_lease_and_release(self):
        lease = handoff.lease(self.msg, "off", 1000)
        self.assertEqual(lease, f"{self.job}_6000_20_3")
        self.assertEqual(handoff.lease(self.msg, lease, 2000), lease)
        self.assertEqual(handoff.lease(self.msg, lease, 7000), lease)
        with self.assertRaises(ValueError):
            handoff.lease(dict(self.msg, delayMs=40), lease, 2000)
        renewed = handoff.lease(dict(self.msg, round=4, delayMs=40), lease, 2000)
        self.assertEqual(renewed, f"{self.job}_7000_40_4")
        for event in ("pace", "unpace"):
            with self.assertRaises(ValueError):
                handoff.lease(dict(self.msg, event=event), renewed, 3000)
        released = handoff.lease(dict(self.msg, event="unpace", round=5), renewed, 3000)
        self.assertEqual(released, f"{self.job}_0_0_5")
        self.assertEqual(handoff.lease(dict(self.msg, event="unpace", round=5), released, 4000), released)
        with self.assertRaises(ValueError):
            handoff.lease(dict(self.msg, round=5), released, 4000)

    def test_rejects_foreign_or_invalid_lease(self):
        lease = handoff.lease(self.msg, "off", 1000)
        for event in ("pace", "unpace"):
            with self.assertRaises(ValueError):
                handoff.lease(dict(self.msg, event=event, id="b" * 32), lease, 2000)
        for field, value in (("delayMs", 251), ("delayMs", True), ("leaseMs", 99), ("round", 16), ("round", 0)):
            with self.assertRaises(ValueError):
                handoff.lease(dict(self.msg, **{field: value}), "off", 1000)

    def test_recovery_can_release_a_new_intent_before_dispatch(self):
        prior = handoff.lease(self.msg, "off", 1000)
        old = handoff.lease(dict(self.msg, event="unpace"), prior, 1500)
        newer = dict(self.msg, event="unpace", id="b" * 32)
        # The new controller died just after persisting the next intent.
        # Ingress still has a tombstone from an unrelated earlier move.
        self.assertEqual(handoff.lease(newer, old, 2000), newer["id"] + "_0_0_3")
        self.assertEqual(handoff.lease(newer, prior, 8000), newer["id"] + "_0_0_3")

    def test_legacy_pace_is_one_expiring_lease(self):
        del self.msg["round"]
        lease = handoff.lease(self.msg, "off", 2000)
        self.assertEqual(lease, f"{self.job}_7000_20")
        self.assertEqual(lease, handoff.lease(self.msg, lease, 3000))
        self.assertEqual(handoff.lease(dict(self.msg, event="unpace"), lease, 3000), "off")

    @patch("handoff.health")
    def test_busy_backend_is_refused_without_adding_a_probe(self, probe):
        stats = "# pxname,svname,qcur,scur,status,ttime,\na,BACKEND,8,33,UP,58,\n"
        result = handoff.observe(self.msg | {"maxInFlight": 32}, stats)
        self.assertEqual(result["inFlight"], 41)
        self.assertFalse(result["healthy"])
        probe.assert_not_called()

    @patch("handoff.health", return_value=(True, 21))
    def test_reports_health_and_backend_pressure(self, probe):
        stats = "# pxname,svname,qcur,scur,status,ttime,\na,BACKEND,3,20,UP,150,\nb,BACKEND,0,0,DOWN,0,\n"
        self.assertEqual(handoff.observe(self.msg, stats), dict(inFlight=23, latencyMs=150, healthy=True))
        probe.return_value = False, 175
        self.assertEqual(handoff.observe(self.msg, stats), dict(inFlight=23, latencyMs=175, healthy=False))
        for invalid in ("", stats.replace("a,BACKEND", "b,BACKEND"), stats.replace("ttime", "other"),
                        stats.replace("3,20", "-3,20")):
            with self.assertRaises(ValueError):
                handoff.observe(self.msg, invalid)
