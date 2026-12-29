import argparse
import hashlib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from budget import add_policy, migration
from check import audit, verify
from report import foreground
from transport import check_move, check_rollback


def trace(ledger=None, start=0, boot="first", operations=(0, 1), entropy=False):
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
        path = f"/op/{operations[i]}"
        state = hashlib.sha256(state + path.encode()).digest()
        ledger.update(hashlib.shake_256(state).digest(4096) if entropy else state * 128)
        offset = (seq % 128) * 65536
        ring[offset:offset + 65536] = hashlib.shake_256(state).digest(65536) if entropy else state * 2048
        body = [backend, boot, seq, state.hex(), seq * 4096]
        rows.append([path, i * .5, i * .5 + .05, *body])
        rows.append(["/ping", i * .5 + .06, i * .5 + .10, *body])
    move = {"phase": "committed", "from": {"node": "a"}, "to": {"node": "b"},
            "policy": {"targetDeltaMs": 50, "maxPauseMs": 1000},
            "rounds": [{"decision": "cutover", "deltaMs": 15, "estimatedPauseMs": 700}]}
    return {"rows": rows, "workload": "entropy1" if entropy else "demo", "route": ["a", "b"], "moves": [move],
            "initial": initial, "final": snap(seq)}


class TestVerifier(unittest.TestCase):
    def test_injected_failure_requires_same_writer_and_complete_ledger(self):
        data = dict(trace(), failure="controller exited 1", client="a", moves=[], route=["a"])
        for row in data["rows"]:
            row[3] = "a"
        before = dict(last=dict(id="boot"), owners={"demo": dict(node="a", generation="boot")})
        stop = dict(lab=dict(PID=30, StoppedMs=20, GroupMs=21, FilesystemMs=38),
                    dumpMs=20, dockerMs=0, unmountMs=0)
        job = {"id": "move", "workload": "demo", "phase": "rolled-back", "sourceStop": {"demo": stop},
               "from": before["owners"]["demo"], "to": {"node": "b"},
               "policy": {"profile": "balanced", "maxPauseMs": 999, "preferredPauseMs": 500},
               "durationMs": {"holdToActivate": 920}, "downtime": {"outcome": "within-limit"}}
        after = dict(before, last=job)
        log = ('lab pinned move pid=30 dump=20\n"phase":"restoring"\n'
               'lab frozen after destination health check move\nlab resumed move pid=30\n'
               '"phase":"reverting"\nlab injected rollback after target probe; rolled back to a')
        source = "container 30 original"

        def validate(result=after, resumed=source, events=log):
            return check_rollback(data, before, result, "demo", events, "freeze", source, resumed)

        self.assertEqual(validate()["worstTotalMs"], 920)
        with self.assertRaises(ValueError):
            verify(data)
        with self.assertRaises(ValueError):
            validate(resumed="container 31 replacement")
        with self.assertRaises(ValueError):
            validate(result=dict(after, active=job))
        with self.assertRaises(ValueError):
            validate(events=log + '\n"phase":"committing"')
        with self.assertRaisesRegex(ValueError, "recovery connection"):
            validate(events=log + "\nlab rollback on existing workers move\n")
        with self.assertRaisesRegex(ValueError, "changed source"):
            check_rollback(data, before, after, "demo", log, "freeze", source, source, history=[data])
        reuse = log + "\nlab rollback on existing workers move\n"
        result = check_rollback(data, before, after, "demo", reuse, "freeze", source, source, reuse=True)
        self.assertTrue(result["reusedWorkers"])
        data["final"][-1] = "incorrect ledger"
        with self.assertRaisesRegex(ValueError, "ledger"):
            validate()

    def test_paired_move_matches_final_receipt(self):
        d = dict(trace(), client="a")
        move, = d["moves"]
        status = {"last": move, "owners": {"demo": move["to"]}}
        self.assertTrue(check_move(d, status, "demo")["fullLedgerVerified"])
        for change in ({"active": move}, {"last": {}}, {"owners": {"demo": move["from"]}}):
            with self.assertRaisesRegex(ValueError, "controller state"):
                check_move(d, status | change, "demo")
        with self.assertRaisesRegex(ValueError, "client"):
            check_move(d | {"client": "b"}, status, "demo")

    def test_high_entropy_writes_replay_both_regions(self):
        d = trace(entropy=True)
        self.assertTrue(verify(d)["fullLedgerVerified"])
        d["workload"] = "entropy2"
        self.assertEqual(audit([d])["records"], 2)
        for index, expected in ((5, "RAM ring"), (7, "ledger content")):
            wrong = list(d["final"])
            wrong[index] = trace()["final"][index]
            with self.assertRaisesRegex(ValueError, expected):
                verify({**d, "final": wrong})

    def test_large_test_service_seeds_disk_before_reserving_ram(self):
        # Exercise the actual container entry point with a small payload and
        # no listener. The memory cgroup also accounts for dirty file pages.
        script = Path(__file__).with_name("service.py")
        code = compile(script.read_text(), str(script), "exec")
        with tempfile.TemporaryDirectory() as directory:
            data = Path(directory)

            def allocate(size):
                if size == 2 * 2**20:
                    self.assertTrue((data / "payload").is_file())
                    self.assertEqual((data / "payload").stat().st_size, 2**20)
                return bytes(size)

            with (patch("http.server.HTTPServer"), patch("sys.argv", ["service.py", "2", "8082", "1"]),
                  patch("pathlib.Path", return_value=data), patch("os.urandom", side_effect=allocate)):
                service = {}
                exec(code, service)
                with service["ledger"]:
                    self.assertEqual(len(service["memory"]), 2 * 2**20)
                    self.assertEqual(service["sequence"], 0)

    def test_render_pressure_budget(self):
        parser = argparse.ArgumentParser()
        add_policy(parser, "balanced")
        self.assertEqual(migration(parser.parse_args([])),
                         dict(profile="balanced", maxPauseMs=999, preferredPauseMs=500))
        args = parser.parse_args("--profile maintenance --pace-delay-ms 50 --pace-max-delay-ms 250 "
                                 "--pace-lease-ms 30000 --forecast-lead-ms 75 --auto-recover "
                                 "--target-delta-ms 300 --overhead-ms 475 --drain-ms 65 --compress-final-memory".split())
        self.assertEqual(migration(args), dict(profile="maintenance", maxPauseMs=999, preferredPauseMs=500,
                         paceDelayMs=50, paceMaxDelayMs=250, paceLeaseMs=30000, forecastLeadMs=75,
                         autoRecover=True, targetDeltaMs=300, overheadMs=475, drainMs=65, compressFinalMemory=True))
        strict = migration(parser.parse_args(["--profile", "ultra-low-latency"]))
        self.assertEqual(strict["maxPauseMs"], 500)

    def test_integrity_audit_accounts_for_rejected_writes(self):
        d = trace(operations=(0, 2))
        d["rows"].insert(2, ["/op/1", .2, .4, "error", "HTTP 503"])
        with self.assertRaisesRegex(ValueError, "failures"):
            verify(d)
        with self.assertRaisesRegex(ValueError, "failures"):
            audit([d])
        result = audit([d], acknowledged_only=True)
        self.assertEqual(result["records"], 2)
        self.assertEqual(result["requestErrors"], 1)
        self.assertEqual(result["failedRuns"], 1)
        self.assertEqual(result["ledger"], d["final"][7])
        d["rows"][2][0] = "/op/2"
        with self.assertRaisesRegex(ValueError, "missing or duplicate"):
            audit([d], acknowledged_only=True)

    def test_integrity_audit_rejects_unacknowledged_ledger_entry(self):
        d = trace()
        d["rows"][0][3:] = ["error", "response lost"]
        with self.assertRaisesRegex(ValueError, "state or file position"):
            audit([d], acknowledged_only=True)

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

    def test_total_budget_uses_both_clocks(self):
        d = trace()
        job = d["moves"][0]
        job["policy"].update(profile="balanced", maxPauseMs=999, preferredPauseMs=500)
        job["durationMs"] = {"holdToReady": 475, "holdToActivate": 500, "activate": 24}
        job["downtime"] = {"outcome": "preferred"}
        self.assertTrue(verify(d)["preferred500ms"])
        job["durationMs"]["holdToActivate"] = 999
        job["downtime"]["outcome"] = "within-limit"
        self.assertTrue(verify(d)["under1s"])
        self.assertFalse(verify(d)["preferred500ms"])
        job["durationMs"]["holdToActivate"] = 1000
        job["downtime"]["outcome"] = "over-limit"
        self.assertFalse(verify(d)["under1s"])
        job["downtime"]["outcome"] = "preferred"
        with self.assertRaises(ValueError):
            verify(d)
        del job["durationMs"]["holdToActivate"]
        with self.assertRaises(ValueError):
            verify(d)
        d = trace()
        for row in d["rows"][2:]:
            row[1] += .5
            row[2] += .5
        self.assertFalse(verify(d)["under1s"])

    def test_final_admission_uses_elapsed_drain_and_enforced_delta(self):
        d = trace()
        job = d["moves"][0]
        job["policy"].update(profile="balanced", maxPauseMs=999, preferredPauseMs=500,
                             drainMs=80, forecastLeadMs=75)
        job["durationMs"] = {"holdToReady": 650, "holdToActivate": 720, "activate": 40,
                             "drain": 42, "sourceProbe": 6}
        job["finalForecast"] = dict(deltaMs=50, pauseMs=1020)
        job["downtime"] = dict(outcome="within-limit", beforeStopMs=59, projectedMs=999)
        self.assertTrue(verify(d)["under1s"])
        for key, value in [("beforeStopMs", 61), ("projectedMs", 1000), ("projectedMs", 978)]:
            original = job["downtime"][key]
            job["downtime"][key] = value
            with self.assertRaises(ValueError):
                verify(d)
            job["downtime"][key] = original
        job["finalForecast"]["deltaMs"] = 55
        with self.assertRaises(ValueError):
            verify(d)
        job["policy"]["forecastLeadMs"] = 0
        job["downtime"]["projectedMs"] = 679
        self.assertTrue(verify(d)["under1s"])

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

    def test_pressure_refusal_before_the_baseline(self):
        d = trace()
        d.update(route=["a"], moves=[], refusal={
            "phase": "rolled-back", "durationMs": {}, "policy": {"maxInFlight": 20, "maxLatencyMs": 180},
            "initialFeedback": {"healthy": True, "latencyMs": 50, "inFlight": 25}})
        for row in d["rows"]:
            row[3] = "a"
        self.assertTrue(verify(d)["under1s"])
        d["refusal"]["preflightFeedback"] = d["refusal"].pop("initialFeedback")
        self.assertTrue(verify(d)["under1s"])
        d["refusal"]["initialFeedback"] = dict(d["refusal"]["preflightFeedback"])
        d["refusal"]["initialFeedback"]["inFlight"] = 3
        with self.assertRaises(ValueError):
            verify(d)

    def test_readiness_refusal_needs_an_enforced_limit_and_open_ingress(self):
        d = trace()
        d.update(route=["a"], moves=[], refusal={
            "phase": "rolled-back", "durationMs": {"ready": 39},
            "rounds": [{"decision": "baseline"}, {"decision": "cutover"}],
            "policy": {"forecastLeadMs": 75, "targetDeltaMs": 300, "maxPauseMs": 999},
            "finalForecast": {"deltaMs": 304, "pauseMs": 970}})
        for row in d["rows"]:
            row[3] = "a"
        self.assertTrue(verify(d)["under1s"])
        receipt = d["refusal"]
        receipt["finalForecast"] = {"deltaMs": 300, "pauseMs": 1000}
        self.assertTrue(verify(d)["under1s"])
        for change in ({"finalForecast": {"deltaMs": 300, "pauseMs": 999}},
                       {"policy": receipt["policy"] | {"forecastLeadMs": 0}},
                       {"durationMs": {}}, {"durationMs": {"ready": 39, "drain": 0}},
                       {"downtime": {"outcome": "preferred"}}, {"rounds": [{"decision": "readiness-failed"}]}):
            with self.assertRaises(ValueError):
                verify(d | {"refusal": receipt | change})

    def test_live_verification_checks_compression_receipt(self):
        d = trace()
        job = d["moves"][0]
        job["policy"].update(profile="balanced", maxPauseMs=999, preferredPauseMs=500, compressFinalMemory=True)
        job["durationMs"] = {"holdToReady": 475, "holdToActivate": 500, "activate": 24}
        job["downtime"] = {"outcome": "preferred"}
        job["bytes"] = {"memory-final": 1024, "memory-final-wire": 512}
        self.assertTrue(verify(d)["preferred500ms"])
        for size in (0, 1025, True, None):
            job["bytes"]["memory-final-wire"] = size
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
