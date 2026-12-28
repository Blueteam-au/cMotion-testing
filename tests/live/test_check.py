import hashlib
import unittest

from check import audit, verify
from report import foreground


def trace(ledger=None, start=0, boot="first"):
    if ledger is None:
        ledger = hashlib.sha256()
    state = hashlib.sha256(boot.encode()).digest()
    ring = bytearray(8 * 2**20)
    rows = []

    def snap(seq):
        return [boot, str(seq), state.hex(), str(seq * 4096), "ram",
                hashlib.sha256(ring).hexdigest(), "payload", ledger.hexdigest()]

    initial = snap(start)
    for i, backend in enumerate(("a", "b")):
        seq = start + i + 1
        path = f"/op/{i}"
        state = hashlib.sha256(state + path.encode()).digest()
        ledger.update(state * 128)
        offset = (seq % 128) * 65536
        ring[offset:offset + 65536] = state * 2048
        body = [backend, boot, seq, state.hex(), seq * 4096]
        rows.append([path, i * .5, i * .5 + .05, *body])
        rows.append(["/ping", i * .5 + .06, i * .5 + .10, *body])
    move = {"phase": "committed", "from": {"node": "a"}, "to": {"node": "b"},
            "policy": {"targetDeltaMs": 50, "maxPauseMs": 1000},
            "rounds": [{"decision": "cutover", "deltaMs": 15, "estimatedPauseMs": 700}]}
    return {"rows": rows, "workload": "demo", "route": ["a", "b"], "moves": [move],
            "initial": initial, "final": snap(seq)}


class TestVerifier(unittest.TestCase):
    def test_baseline_window(self):
        d = trace()
        d["moves"][0].update(durationMs={"transfer-disk-0": 1000}, bytes={"disk-0": 65536})
        result, = foreground(d, [0, 1])
        self.assertEqual(result["writes"], 2)
        self.assertEqual(result["write_p99_ms"], 50)
        with self.assertRaises(ValueError):
            list(foreground(d, [0, 2]))

    def test_client_gap_includes_precopy(self):
        d = trace()
        d["rows"].insert(0, ["/ping", .001, .002, "a", "first", 0, d["initial"][2], 0])
        for row in d["rows"][1:]:
            row[1] += 6
            row[2] += 6
        result = verify(d)
        self.assertAlmostEqual(result["pingsCutovers"][0], .5)
        self.assertGreater(result["worstMs"], 6000)
        self.assertFalse(result["under5s"])

    def test_bad_runs_are_not_published(self):
        for field, value in [(0, "/op/0"), (1, -1), (2, float("nan")), (3, "a"),
                             (4, "restarted"), (5, 3), (6, "invalid"), (7, 0)]:
            with self.subTest(field=field):
                d = trace()
                d["rows"][2][field] = value
                with self.assertRaises(ValueError):
                    verify(d)
        for field in range(8):
            with self.subTest(snapshot=field):
                d = trace()
                d["final"][field] = "invalid"
                with self.assertRaises(ValueError):
                    verify(d)

    def test_policy_and_refusal(self):
        d = trace()
        self.assertAlmostEqual(verify(d)["worstMs"], 500)
        d["moves"][0]["rounds"][-1]["deltaMs"] = 51
        with self.assertRaises(ValueError):
            verify(d)
        d.update(route=["a"], moves=[], refusal={
            "phase": "rolled-back", "rounds": [{"decision": "stalled"}], "durationMs": {}
        })
        for row in d["rows"]:
            row[3] = "a"
        self.assertTrue(verify(d)["under5s"])
        d["refusal"]["durationMs"]["drain"] = 0
        with self.assertRaises(ValueError):
            verify(d)

    def test_frozen_policy_requires_resume(self):
        d = trace()
        move = d["moves"][0]
        move["policy"]["stageStopped"] = True
        move["durationMs"] = {}
        with self.assertRaises(ValueError):
            verify(d)
        move["durationMs"]["resume"] = 16
        self.assertTrue(verify(d)["under5s"])

    def test_audit_spans_cold_restart_and_failed_run(self):
        ledger = hashlib.sha256()
        a = trace(ledger)
        b = trace(ledger, 2, "second")
        b["failure"] = "move failed"
        with self.assertRaises(ValueError):
            verify(b)
        result = audit([a, b])
        self.assertEqual(result["failedRuns"], 1)
        self.assertEqual(result["records"], 4)
        self.assertEqual(result["ledger"], ledger.hexdigest())
        with self.assertRaises(ValueError):
            audit([b])
        b["final"][7] = "bad ledger"
        with self.assertRaises(ValueError):
            audit([a, b])


if __name__ == "__main__":
    unittest.main()
