import unittest

from registry_check import CHUNK, upload_path, verify


def receipt(source, target):
    return {
        "workload": "registry", "phase": "committed", "from": source, "to": target,
        "rounds": [{"decision": "cutover", "deltaMs": 10, "estimatedPauseMs": 460}],
        "policy": {"profile": "balanced", "preferredPauseMs": 500, "maxPauseMs": 999, "targetDeltaMs": 50},
        "durationMs": {"holdToActivate": 481}, "downtime": {"outcome": "preferred"},
    }


def trace():
    a, b, c = ({"node": node, "generation": index} for index, node in enumerate("aba"))
    rows = [["POST", 0, 1000, "a"]]
    for i, node in enumerate("aaaabbbbaaaa", 1):
        rows.append(["PATCH", i * 1000000, i * 1000000 + 1000, node])
    rows += [["PUT", 13000000, 13001000, "a"], ["GET", 14000000, 14001000, "a"]]
    return {"rows": rows, "bytes": 12 * CHUNK, "digest": "sha256:" + "a" * 64,
            "moves": [receipt(a, b), receipt(b, c)]}


class RegistryTests(unittest.TestCase):
    def test_location_stays_on_the_lab_proxy(self):
        path = "/v2/cmotion/blobs/uploads/example?step=2"
        self.assertEqual(upload_path("http://example.invalid" + path), path)
        self.assertEqual(upload_path(path), path)
        with self.assertRaises(ValueError):
            upload_path("/other")

    def test_one_upload_across_two_committed_moves(self):
        self.assertEqual(verify(trace()), dict(bytes=12 * CHUNK, chunks=12, maxGapMs=1, maxRequestMs=.001,
                                               cutoverMs=[1, 1], maxHoldMs=481, rolledBack=False))

    def test_refusal_preserves_upload_without_a_switch_or_hold(self):
        data = trace()
        data["rollback"] = data.pop("moves")[0] | {"phase": "rolled-back", "downtime": {}}
        data["moves"] = []
        for row in data["rows"]:
            row[3] = "a"
        report = verify(data)
        self.assertTrue(report["rolledBack"])
        self.assertIsNone(report["maxHoldMs"])
        self.assertEqual(report["cutoverMs"], [])
        data["rows"][5][3] = "b"
        with self.assertRaises(ValueError):
            verify(data)

    def test_rollback_on_the_return_leg_preserves_first_switch(self):
        data = trace()
        data["rollback"] = data["moves"].pop() | {"phase": "rolled-back"}
        for row in data["rows"][5:]:
            row[3] = "b"
        report = verify(data)
        self.assertTrue(report["rolledBack"])
        self.assertEqual(report["cutoverMs"], [1])
        self.assertEqual(report["maxHoldMs"], 481)
        data["rollback"]["to"]["node"] = "b"
        with self.assertRaises(ValueError):
            verify(data)

    def test_invalid_receipts_and_samples_fail(self):
        size, rollback, generation, route, clock, method, digest = (trace() for _ in range(7))
        size["bytes"] += CHUNK
        rollback["moves"][0]["phase"] = "rolled-back"
        generation["moves"][1]["from"] = {"node": "b", "generation": 42}
        route["rows"][6][3] = "a"
        clock["rows"][2][1] = 0
        method["rows"][-1][0] = "PATCH"
        del digest["digest"]
        for data in (size, rollback, generation, route, clock, method, digest):
            with self.subTest(trace=data), self.assertRaises(ValueError):
                verify(data)
