import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from direct_once import accept_once
from transport import MODES, check_link, confirm_cutover, performance
from wan_proxy import render


def config(node="a", *extra):
    return json.loads(subprocess.check_output([
        sys.executable, "-B", str(Path(__file__).with_name("config.py")),
        node, "10.242.99.1", "10.242.99.2", "512", "1024", "--wan-pipeline",
        "--compress-final-memory", "--target-delta-ms", "415", *extra,
    ], stderr=subprocess.PIPE))


class WANLab(unittest.TestCase):
    def test_ordinary_restore_only(self):
        with self.assertRaises(subprocess.CalledProcessError):
            config("a", "--stage-stopped")
        policy = config()["migration"]
        self.assertTrue(policy["wanPipeline"])
        self.assertEqual(policy["maxPauseMs"], 999)

    def test_warmup_cannot_reach_app(self):
        name, source = render(config(), "demo")
        self.assertEqual(name, "c4-lab")
        self.assertIn("http-request lua.gate", source)
        self.assertIn("server destination 10.242.99.2:18080 proto h2", source)
        self.assertIn("bind 127.0.0.1:18080", source)
        self.assertIn("http-request deny unless { path /_warm }", source)
        _, target = render(config("b"), "demo")
        self.assertIn("http-request deny unless { src 10.242.99.1 }", target)
        self.assertIn("http-request return status 204 if { path /_warm }", target)
        self.assertIn("server app 10.242.99.2:8080", target)
        for cfg in (source, target):
            self.assertIn("retries 0", cfg)

    def test_isolated_sqlite_is_separate(self):
        cfg = config("a", "--sqlite", "--sqlmap")
        self.assertEqual(cfg["workloads"]["sqlite"]["port"], 8081)
        self.assertEqual(cfg["workloads"]["sqlmap"]["command"][-2:], ["8083", "isolated"])
        self.assertIn("bind 10.242.99.1:18083", render(cfg, "sqlmap")[1])

    def test_queue_comparison(self):
        cfg = config("a", "--sqlring", "--sqlqueue", "--long-baseline")
        self.assertEqual(cfg["migration"]["maxSeconds"], 550)
        self.assertEqual(cfg["migration"]["maxPauseMs"], 999)
        self.assertEqual(cfg["workloads"]["sqlring"]["command"][:-2],
                         cfg["workloads"]["sqlqueue"]["command"][:-2])
        self.assertNotIn("wan_gate", render(cfg, "sqlring")[1])
        queue = render(cfg, "sqlqueue")[1]
        self.assertIn("lua-load wan_gate.lua", queue)
        self.assertIn("http-request lua.wan_gate", queue)
        self.assertIn("nbthread 1", queue)

    def test_bulk_queue(self):
        cfg = config("a", "--bulk", "--bulkqueue")
        self.assertEqual(cfg["workloads"]["bulkqueue"]["command"][-3:], ["2048", "8086", "1024"])
        self.assertIn("http-request lua.wan_gate", render(cfg, "bulkqueue")[1])
        self.assertNotIn("wan_gate", render(cfg, "bulk")[1])

    def test_reject_public_peer(self):
        cfg = config()
        cfg["nodes"]["b"]["address"] = "8.8.8.8"
        with self.assertRaises(ValueError):
            render(cfg, "demo")

    def test_transport_pairs(self):
        cfg = config("a", "--transport-pairs")
        specs = cfg["workloads"]
        self.assertEqual(list(specs), list(MODES))
        self.assertEqual([s["port"] for s in specs.values()], list(range(8080, 8098)))
        for first, second in zip(list(specs)[::2], list(specs)[1::2]):
            self.assertNotEqual(MODES[first], MODES[second])
            left, right = specs[first], specs[second]
            self.assertEqual(left["volume"], right["volume"])
            self.assertEqual(left["memoryMiB"], right["memoryMiB"])
            for spec in (left, right):
                self.assertEqual(spec["command"][5], str(spec["port"]))
            self.assertEqual(left["command"][:5], right["command"][:5])
            self.assertEqual(left["command"][6:], right["command"][6:])
            for name in (first, second):
                self.assertIn("http-request lua.wan_gate", render(cfg, name)[1])
        self.assertEqual(specs["bulk"]["command"][-3:], ["2048", "8088", "1024"])
        self.assertEqual(specs["db1"]["command"][-1], "split")
        self.assertEqual(specs["demo"]["command"][-1], "256")
        self.assertEqual(specs["entropy1"]["command"][-1], "entropy")
        self.assertEqual(specs["pages1"]["command"][-1], "huge")
        self.assertEqual(specs["entropy3"]["command"][-1], "entropy-huge")
        self.assertEqual(cfg["migration"]["hugePageMiB"], {
            "pages1": 2048, "pages2": 2048,
            "entropy3": 512, "entropy4": 512, "entropy5": 512, "entropy6": 512,
        })
        with self.assertRaises(subprocess.CalledProcessError):
            config("a", "--transport-pairs", "--bulk")

    def test_receiver_rejects_invalid_setup_before_listening(self):
        a = config("a", "--transport-pairs")
        b = config("b", "--transport-pairs")
        with patch("direct_once.socket.socket") as sock:
            for cfg, ticket in [(a, bytes(32)), (b, bytes(31)), (b, bytes(33))]:
                with self.assertRaises(ValueError):
                    accept_once(cfg, ticket)
            for addr in ("8.8.8.8", "0.0.0.0", "127.0.0.1", b["nodes"]["b"]["address"]):
                b["nodes"]["a"]["address"] = addr
                with self.assertRaises(ValueError):
                    accept_once(b, bytes(32))
            sock.assert_not_called()

    def test_route_must_stay_on_wireguard_in_both_directions(self):
        a, b = (config(n, "--transport-pairs") for n in "ab")
        routes = {n: dict(dev="wg0", prefsrc=a["nodes"][n]["address"]) for n in "ab"}

        def call(node, command):
            return json.dumps([routes[node]])

        check_link(a, b, call)
        for field, value in (("dev", "eth0"), ("prefsrc", "10.242.99.9")):
            with patch.dict(routes["b"], {field: value}), self.assertRaises(ValueError):
                check_link(a, b, call)
        b["nodes"]["a"]["address"] = "10.242.99.3"
        with self.assertRaises(ValueError):
            check_link(a, b, call)

    def test_freeze_trials_keep_pairs_and_add_matching_copies(self):
        with self.assertRaises(subprocess.CalledProcessError):
            config("a", "--freeze-trials")
        old = config("a", "--transport-pairs")
        new = config("a", "--transport-pairs", "--freeze-trials")
        specs = new["workloads"]
        self.assertEqual(old["workloads"], {k: specs[k] for k in MODES})
        self.assertEqual([s["port"] for s in specs.values()], list(range(8080, 8107)))
        huge = new["migration"]["hugePageMiB"]
        for extra, original in (("ledger5", "demo"), ("ledger6", "demo"), ("db5", "db1"),
                                ("db6", "db1"), ("bulk3", "bulk"), ("pages3", "pages1"),
                                ("entropy7", "entropy1"), ("entropy8", "entropy3"),
                                ("entropy9", "entropy3")):
            a, b = specs[extra], specs[original]
            self.assertEqual(a["command"][:5] + a["command"][6:], b["command"][:5] + b["command"][6:])
            self.assertEqual(a["command"][5], str(a["port"]))
            self.assertEqual(a["volume"], b["volume"])
            self.assertEqual(huge.get(extra), huge.get(original))
            self.assertIn("http-request lua.wan_gate", render(new, extra)[1])

    def test_cutover_needs_ordered_receipts_for_the_same_source(self):
        pin = dict(PID=23, StoppedMs=10, GroupMs=11, FilesystemMs=21)
        stop = dict(lab=pin, dumpMs=10, dockerMs=0, unmountMs=0)
        job = dict(id="m", workload="demo", sourceStop=dict(demo=stop))
        log = ('lab pinned m pid=23 dump=10\n"phase":"restoring"\nlab frozen after destination health check m\n'
               '"phase":"committing"\n"phase":"cleaning"\nlab retired m pid=23 after activation')
        confirm_cutover(job, log, "freeze")
        for mode in ("exit", "overlap"):
            with self.assertRaises(ValueError):
                confirm_cutover(job, log, mode)
        for tampered in (log.replace("retired m pid=23", "retired m pid=42"),
                         log.replace("cleaning", "preparing"), log.replace("frozen", "missing")):
            with self.assertRaises(ValueError):
                confirm_cutover(job, tampered, "freeze")
        with patch.dict(pin, Parallel=True, FilesystemMs=9):
            confirm_cutover(job, log, "overlap")
            with self.assertRaises(ValueError):
                confirm_cutover(job, log, "freeze")
        stop.clear()
        stop.update(dumpMs=10, dockerMs=14, unmountMs=19)
        confirm_cutover(job, "", "exit")
        with self.assertRaises(ValueError):
            confirm_cutover(job, log, "freeze")

    def test_transport_performance_charges_setup_once(self):
        job = dict(started="2026-12-29T05:00:00.123456789Z", ended="2026-12-29T05:00:11.123456789Z",
                   rounds=[dict(decision="baseline", memoryBytes=600000000, diskBytes=200000000,
                                transferMs=8000), dict(decision="cutover", transferMs=301)])
        self.assertEqual(performance(job, 1.25), dict(baseline_MBps=100, job_s=11, job_with_setup_s=12.25))
        self.assertEqual(performance(job, 0)["job_with_setup_s"], 11)
