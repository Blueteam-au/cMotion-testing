import json
from pathlib import Path
import tempfile
import unittest

import stack_check
import stack_config
import stack_report
import stack_stage


class StackTests(unittest.TestCase):
    def test_huge_page_preparation_requires_one_resident_opted_in_test_region(self):
        from stack_huge import payload_region
        mapping = ("400000000-800000000 rw-p 00000000 00:00 0 \n"
                   "Size: 16777216 kB\nRss: 16777216 kB\nVmFlags: rd wr ac hg \n")
        self.assertEqual(payload_region(mapping), (1 << 34, 1 << 34))
        for bad in ("", mapping * 2, mapping.replace(" hg ", " "), mapping.replace("rw-p", "rw-s"),
                    mapping.replace("Rss: 16777216", "Rss: 8192"), mapping.replace("0 \n", "0 /file\n")):
            with self.assertRaises(RuntimeError):
                payload_region(bad)

    def test_report_checks_live_round_order_and_sizes(self):
        baseline = dict(round=0, memoryBytes=512, diskBytes=2048, decision="baseline")
        last = dict(round=1, memoryBytes=8, diskBytes=64, decision="cutover")
        sizes = {"memory-0": 512, "disk-0": 2048, "memory-1": 8, "disk-1": 64}
        stack_report.check_rounds([baseline, last], sizes)
        for change in ({"round": 2}, {"decision": "continue"}, {"memoryBytes": 1}, {"diskBytes": 0}):
            with self.assertRaises(RuntimeError):
                stack_report.check_rounds([baseline, {**last, **change}], sizes)
        with self.assertRaises(RuntimeError):
            stack_report.check_rounds([baseline], sizes)

    def test_hugepage_hint_is_isolated_to_the_matching_large_fixture(self):
        regular = stack_config.compose("churn")
        huge = stack_config.compose("huge")
        for name in stack_config.WORKERS:
            env = regular["services"][name]["environment"]
            self.assertNotIn("HUGE_RAM", env)
            self.assertEqual(huge["services"][name]["environment"], {**env, "HUGE_RAM": "1"})
        self.assertNotIn("HUGE_RAM", huge["services"]["api"]["environment"])
        self.assertNotEqual(regular["services"]["api"]["ports"], huge["services"]["api"]["ports"])

    def test_continuous_series_rejects_missing_operation_or_different_owner(self):
        middle = {"route": "a", "state": {"seq": 13, "memory": "digest"}}
        generation = {"node": "a", "generation": "test"}
        stack_report.link(middle, generation, middle, generation)
        with self.assertRaises(RuntimeError):
            stack_report.link(middle, generation, middle, {**generation, "generation": "other"})
        with self.assertRaises(RuntimeError):
            stack_report.link(middle, generation, {"route": "a", "state": {"seq": 14}}, generation)

    def test_lost_acknowledgement_requires_durable_commit(self):
        target = {"node": "a", "generation": "test"}
        pending = {"owners": {"pocket": target}, "active": {
            "workload": "pocket", "id": "test", "phase": "committing", "to": target}}
        stack_stage.check_decision(pending, "a")
        with self.assertRaises(RuntimeError):
            stack_stage.check_decision(pending, "b")
        pending["active"]["phase"] = "staged"
        with self.assertRaises(RuntimeError):
            stack_stage.check_decision(pending, "a")

    def test_lost_rollback_acknowledgement_requires_original_owner(self):
        source = {"node": "a", "generation": "old"}
        target = {"node": "b", "generation": "new"}
        pending = {"owners": {"churn2": source}, "active": {
            "id": "new", "workload": "churn2", "phase": "reverting", "from": source, "to": target}}
        stack_stage.check_decision(pending, "a", "churn2", rollback=True)
        for change in ({"phase": "committing"}, {"from": target}, {"workload": "pocket"}):
            with self.assertRaises(RuntimeError):
                stack_stage.check_decision({**pending, "active": {**pending["active"], **change}},
                                           "a", "churn2", rollback=True)
        pending["owners"]["churn2"] = target
        with self.assertRaises(RuntimeError):
            stack_stage.check_decision(pending, "a", "churn2", rollback=True)

    def test_churn_configuration_and_ring_reconstruction(self):
        import hashlib
        model = stack_config.compose("churn")
        for name in stack_config.WORKERS:
            env = model["services"][name]["environment"]
            self.assertEqual(int(env["RAM_MIB"]), 16384)
            self.assertEqual(int(env["DIRTY_KIB"]), 2048)
            self.assertEqual(int(env["RECORD_KIB"]), 64)
        for start, end in ((0, 1), (0, 256), (0, 511), (39, 257)):
            actual = bytearray(256 * 128)
            for i in range(start + 1, end + 1):
                k = i % 256 * 128
                actual[k:k + 128] = stack_check.record("bravo", "ram", i) * 4
            self.assertEqual(stack_check.expected_ring("bravo", start, end, 128),
                             hashlib.sha256(actual).hexdigest())

    def test_continue_requires_same_owner_process_sequence_and_offsets(self):
        prior = {"route": "a", "state": {"boot": "api", "seq": 7, "services": {
            k: {"boot": k, "seq": 7, "offsets": {"/data": 28672}} for k in stack_config.WORKERS}}}
        current = json.loads(json.dumps(prior))
        owner = {"node": "a", "generation": "old"}
        stack_check.check_continuation(owner, owner, prior, current)
        with self.assertRaises(RuntimeError):
            stack_check.check_continuation(owner, {**owner, "generation": "new"}, prior, current)
        for change in ({"boot": "restarted"}, {"seq": 8}, {"offsets": {"/data": 32768}}):
            changed = json.loads(json.dumps(current))
            changed["state"]["services"]["delta"].update(change)
            with self.assertRaises(RuntimeError):
                stack_check.check_continuation(owner, owner, prior, changed)

    def test_report_rechecks_acknowledgement_continuity_and_timing(self):
        rows = [
            dict(seq=41, route="a", start=0, end=1000000, latency=1, gap=1),
            dict(seq=42, route="b", start=2000000, end=4000000, latency=2, gap=3),
        ]
        self.assertEqual(stack_report.replay(rows, 40, "a", "b")["writes"], 2)
        for change in ({"seq": 43}, {"route": "a"}, {"gap": 2}, {"latency": 0}):
            with self.assertRaises(RuntimeError):
                stack_report.replay([rows[0], {**rows[1], **change}], 40, "a", "b")

    def test_refusal_requires_new_receipt_and_no_traffic_hold(self):
        last = {"id": "new", "phase": "rolled-back",
                "rounds": [{"decision": "baseline"}, {"decision": "stalled"}]}
        events = [{"phase": "preparing", "id": "new"}]
        stack_check.verify_refusal(last, events)
        stack_check.verify_refusal(last, events + [{"error": "pre-copy did not converge (stalled)"}])
        for event in ({"phase": "holding", "id": "new"}, {"phase": "preparing", "id": "old"}):
            with self.assertRaises(RuntimeError):
                stack_check.verify_refusal(last, events + [event])
        last["rounds"][-1]["decision"] = "cutover"
        with self.assertRaises(RuntimeError):
            stack_check.verify_refusal(last, events)
        failed = events + [{"error": "service alpha: a predump: insufficient staging capacity"}]
        last["rounds"].pop()
        last["durationMs"] = {"transfer-memory-0": 46000}
        stack_check.verify_refusal(last, failed, capacity=True)
        with self.assertRaises(RuntimeError):
            stack_check.verify_refusal(last, events + [{"error": "insufficient staging capacity"}], capacity=True)
        last["rounds"].append({"decision": "continue"})
        with self.assertRaises(RuntimeError):
            stack_check.verify_refusal(last, failed, capacity=True)
        last["rounds"].pop()
        last["durationMs"]["transfer-memory-1"] = 45000
        with self.assertRaises(RuntimeError):
            stack_check.verify_refusal(last, failed, capacity=True)

    def test_repeat_large_bootstrap_uses_distinct_storage_and_ingress(self):
        first = stack_config.compose("atlas")
        repeat = stack_config.compose("atlas2")
        self.assertEqual(repeat["services"]["bravo"]["volumes"], ["/srv/c4-migrate/atlas2/store:/store"])
        self.assertNotEqual(repeat["services"]["api"]["ports"], first["services"]["api"]["ports"])
        self.assertEqual(repeat["services"]["bravo"]["environment"], first["services"]["bravo"]["environment"])

    def test_measure_handoff_separately_from_precopy_spike(self):
        rows = [
            {"latency": 35, "gap": 45, "route": "a"},
            {"latency": 610, "gap": 620, "route": "a"},
            {"latency": 305, "gap": 315, "route": "b"},
        ]
        result = stack_check.summarize(rows)
        self.assertEqual(result["switchGapMs"], 315)
        self.assertEqual(result["maxGapMs"], 620)
        self.assertEqual(result["p99Ms"], 610)

    def test_detect_one_partial_write(self):
        before = {"boot": "api", "seq": 180, "services": {
            k: {"boot": k, "seq": 180, "offsets": {"/data": 737280}} for k in stack_config.WORKERS}}
        candidate = json.loads(json.dumps(before))
        stack_check.validate_state(candidate, 180, before)
        candidate["services"]["bravo"]["offsets"]["/data"] += 4096
        with self.assertRaises(RuntimeError):
            stack_check.validate_state(candidate, 180, before)

    def test_acceptance_projects_use_both_mount_kinds(self):
        for name in ("pocket", "atlas"):
            model = stack_config.compose(name)
            self.assertEqual(len(model["services"]), 5)
            self.assertEqual(model["services"]["charlie"]["volumes"],
                             ["events:/data", f"/srv/c4-migrate/{name}/archive:/archive"])
            self.assertNotIn("volumes", model["services"]["api"])
            self.assertEqual(sum(len(s.get("volumes", [])) for s in model["services"].values()), 5)

    def test_old_namespace_dns_port_is_not_valid(self):
        with tempfile.TemporaryDirectory() as tmp:
            net = Path(tmp)
            (net / "udp").write_text(" 8215: 0B00007F:8072 00000000:0000 07\n")
            query = ("ipv4 2 udp 17 14 src=127.0.0.1 dst=127.0.0.11 sport=39018 dport=53 "
                     "src=127.0.0.11 dst=127.0.0.1 sport=32882 dport=39018 mark=0 zone=0 use=2\n")
            (net / "nf_conntrack").write_text(query)
            self.assertEqual(stack_check.verify_dns(net), 1)
            (net / "nf_conntrack").write_text(query + query.replace("32882", "43860"))
            with self.assertRaises(RuntimeError):
                stack_check.verify_dns(net)


if __name__ == "__main__":
    unittest.main()
