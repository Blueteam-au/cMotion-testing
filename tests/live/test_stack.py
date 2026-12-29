import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

import stack_check
import stack_config
import stack_report
import stack_stage
from lab_ssh import admin_ssh


class StackTests(unittest.TestCase):
    def test_admin_sudo_is_opt_in_and_only_on_the_remote_side(self):
        prefix = ["ssh", "-T", "-F", "config path", "-oBatchMode=yes", "a"]
        self.assertEqual(admin_ssh(Path("config path"), "a"), prefix)
        self.assertEqual(admin_ssh(Path("config path"), "a", True), prefix + ["sudo", "-n", "--"])
        self.assertEqual(admin_ssh(None, "a"), [])
        with self.assertRaises(ValueError):
            admin_ssh(None, "a", True)
        with self.assertRaises(ValueError):
            admin_ssh("lab.conf", "-F", True)

    def test_refusal_before_fault_keeps_audit_but_fails_injection(self):
        owner = {"node": "a", "generation": "original"}
        status = {"owners": {"pocket": owner}}
        finished = {**status, "last": {"id": "job", "workload": "pocket", "phase": "rolled-back",
                                       "from": owner}}
        snapshot = {"route": "a", "state": {"seq": 0}}
        final = {"route": "a", "state": {"seq": 70}}

        def call(command, **options):
            action = command[-1]
            if action == "status":
                return json.dumps(next(states))
            if action == "--snapshot":
                return json.dumps(next(snapshots))
            self.assertEqual(action, "--audit")
            return json.dumps({"generation": "original"})

        def writer(command, *, stdout, **options):
            stdout.write(json.dumps({"before": snapshot["state"]}) + "\n")
            for seq in range(1, 71):
                stdout.write(json.dumps({"seq": seq, "route": "a", "gap": 10, "latency": 2}) + "\n")
            stdout.flush()
            client = MagicMock(returncode=0)
            client.poll.return_value = None
            client.__enter__.return_value = client
            return client

        def refuse(args, ssh, output):
            (output / "events.jsonl").write_text('{"error":"cutover refused"}\n')
            raise RuntimeError("no staged witness")

        states, snapshots = iter([status, finished]), iter([snapshot, final])
        with tempfile.TemporaryDirectory() as root, patch("builtins.print"), \
                patch("stack_check.time.sleep"), patch("stack_check.subprocess.check_output", call), \
                patch("stack_check.subprocess.Popen", writer), patch("stack_check.inject_fault", refuse), \
                patch("stack_check.validate_state"), patch("stack_check.verify") as verify:
            out = Path(root) / "attempt"
            args = SimpleNamespace(config="lab.conf", sudo=False, project="pocket", output=out, previous=None,
                                   interrupt_staged=True, rollback=True, collapse=False)
            with self.assertRaisesRegex(RuntimeError, "fault injection failed"):
                stack_check.drive(args)
            verify.assert_called_once_with(snapshot["state"], final["state"], {"generation": "original"},
                                           70, "original")
            for name in ("status.json", "events.jsonl", "audit.json", "summary.json", "client.jsonl.gz"):
                self.assertTrue((out / name).is_file(), name)

    def test_compact_profile_preserves_write_sizes_and_five_mounts(self):
        for project in ("pocket", "huge", "churn"):
            compact = stack_config.compose(project, compact=True)
            default = stack_config.compose(project)
            sizes = []
            for worker in stack_config.WORKERS:
                spec = compact["services"][worker]
                original = default["services"][worker]["environment"]
                env = spec["environment"]
                self.assertEqual(env, original | ({} if project == "pocket" else
                                                  {"RAM_MIB": "1024", "PAYLOAD_MIB": "256"}))
                self.assertEqual(spec["mem_limit"], "640m" if project == "pocket" else "2048m")
                sizes.extend(compact["x-cmotion"][worker]["sizeMiB"].values())
            self.assertEqual(sizes, [2048 if project == "pocket" else 8192] * 5)

    def test_constrained_link_fixture_preserves_churn_with_a_smaller_baseline(self):
        profile = stack_config.compose("churn", compact=True, constrained=True)
        for name in stack_config.WORKERS:
            service = profile["services"][name]
            env = service["environment"]
            self.assertEqual((env["RAM_MIB"], env["PAYLOAD_MIB"]), ("256", "64"))
            self.assertEqual((env["DIRTY_KIB"], env["RECORD_KIB"]), ("2048", "64"))
            self.assertEqual(service["mem_limit"], "1280m")
        for name in ("huge", "pocket", "atlas"):
            self.assertEqual(stack_config.compose(name, compact=True, constrained=True),
                             stack_config.compose(name, compact=True))

    def test_interrupted_pacing_requires_live_lease_then_confirmed_release(self):
        job = "b" * 32
        live = f"proc.pace: type=str value=<{job}_5000_150_4>"
        off = f"proc.pace: type=str value=<{job}_0_0_5>"
        self.assertEqual(stack_stage.pace_witness(job, live, 2500, released=False), 4)
        self.assertEqual(stack_stage.pace_witness(job, off, 6000, released=True), 5)
        for value, released in [(off, False), (live, True), (live.replace("_5000", "_2500"), False),
                                (off.replace(job, "c" * 32), True), ("off", True), (live[:-3] + "0>", False)]:
            with self.assertRaises(RuntimeError):
                stack_stage.pace_witness(job, value, 2500, released=released)

    def test_paced_guard_proof_is_bound_to_both_the_receipt_and_a_live_pass(self):
        proof = dict(id="move", phase="preparing", node="a", leasedRound=4, releasedRound=5)
        receipt = dict(id="move", phase="rolled-back", guardPhase="preparing",
                       pacing=dict(released=True, round=5), rounds=[{}] * 4 + [dict(paceDelayMs=50)])
        events = [dict(phase="preparing", id="move", sample=dict(round=4, paceDelayMs=50))]
        stack_check.verify_interruption("paced", proof, receipt, "a", events)
        for bad in ({"leasedRound": 3}, {"releasedRound": 3}, {"id": "wrong"}, {"node": "b"}):
            with self.assertRaises(RuntimeError):
                stack_check.verify_interruption("paced", proof | bad, receipt, "a", events)
        for change in ({"pacing": dict(released=False, round=5)}, {"downtime": {"outcome": "preferred"}},
                       {"guardPhase": "staged"}, {"phase": "committed"}):
            with self.assertRaises(RuntimeError):
                stack_check.verify_interruption("paced", proof, receipt | change, "a", events)
        with self.assertRaises(RuntimeError):
            stack_check.verify_interruption("paced", proof, receipt, "a", [dict(phase="preparing", id="move")])

    def test_guard_waits_for_matching_receipt_without_calling_recover(self):
        owner = {"node": "a", "generation": "old"}
        receipt = {"id": "move", "phase": "rolled-back", "guardPhase": "staged"}
        state = {"last": receipt, "owners": {"pocket": owner}}
        with patch("stack_stage.subprocess.check_output", side_effect=[
            json.dumps({"active": {"id": "move"}}), json.dumps(state)
        ]) as read:
            stack_stage.wait_for_guard("move", "pocket", owner)
            self.assertTrue(all(c.args == (["cmotion", "status"],) for c in read.call_args_list))
        for change in ({"guardPhase": "reverting"}, {"phase": "committed"}, {"id": "stale"}):
            with patch("stack_stage.subprocess.check_output", return_value=json.dumps({**state, "last": receipt | change})):
                with self.assertRaises(RuntimeError):
                    stack_stage.wait_for_guard("move", "pocket", owner)
        receipt.update(phase="committed", guardPhase="committing")
        with patch("stack_stage.subprocess.check_output", return_value=json.dumps(state)):
            stack_stage.wait_for_guard("move", "pocket", owner, "committing")
        for phase in stack_stage.BEFORE_COMMIT + stack_stage.AFTER_COMMIT:
            result = "committed" if phase in ("committing", "cleaning") else "rolled-back"
            receipt.update(phase=result, guardPhase=phase)
            with patch("stack_stage.subprocess.check_output", return_value=json.dumps(state)):
                stack_stage.wait_for_guard("move", "pocket", owner, phase)
            receipt["phase"] = "committed" if result == "rolled-back" else "rolled-back"
            with patch("stack_stage.subprocess.check_output", return_value=json.dumps(state)):
                with self.assertRaises(RuntimeError):
                    stack_stage.wait_for_guard("move", "pocket", owner, phase)

    def test_guarded_activation_proof_requires_live_writes_on_durable_owner(self):
        owner = {"node": "b", "generation": "job"}
        state = {"owners": {"pocket": owner}, "active": {
            "id": "job", "phase": "committing", "workload": "pocket", "to": owner}}
        with patch("stack_stage.Path.read_text", return_value='{"nodes":{"a":{"address":"127.0.0.1"}}}'), \
             patch("stack_stage.subprocess.check_output", return_value=json.dumps(state)), \
             patch("stack_stage.request", side_effect=[("b", {"seq": 10}), ("b", {"seq": 13}), ("a", {"seq": 14})]):
            self.assertEqual(stack_stage.observe_writes("pocket", "b", False),
                             {"id": "job", "node": "b", "first": 10, "last": 13})
            with self.assertRaises(RuntimeError):
                stack_stage.observe_writes("pocket", "b", False)

    def test_held_interval_and_progressive_leases(self):
        job = {"durationMs": {"holdToReady": 460, "activate": 26, "holdToActivate": 490, "transfer-final": 105},
               "policy": {"maxPauseMs": 999, "preferredPauseMs": 500, "profile": "balanced",
                          "paceDelayMs": 20, "paceMaxDelayMs": 150},
               "downtime": {"outcome": "preferred"},
               "rounds": [{}, {}, {"paceNext": True, "nextDelayMs": 20},
                          {"paceDelayMs": 20, "paceNext": True, "nextDelayMs": 40}, {"paceDelayMs": 40}],
               "pacing": {"round": 4, "released": True, "count": 2, "delayMs": 40}}
        metrics = stack_report.cutover_metrics(job)
        self.assertEqual(metrics["hold_to_activate_ms"], 490)
        self.assertEqual(metrics["final_transfer_ms"], 105)
        self.assertEqual(metrics["pace_delays_ms"], "20 40")
        job["policy"]["compressFinalMemory"] = True
        job["bytes"] = {"memory-final": 987, "memory-final-wire": 243}
        self.assertEqual(stack_report.cutover_metrics(job)["final_memory_wire_bytes"], 243)
        job["bytes"]["memory-final-wire"] = 988
        with self.assertRaises(ValueError):
            stack_report.cutover_metrics(job)
        job["bytes"]["memory-final-wire"] = 243
        job["rounds"][4]["paceDelayMs"] = 200
        with self.assertRaises(RuntimeError):
            stack_report.cutover_metrics(job)

    def test_cutover_metrics_check_per_member_timings_and_pacing(self):
        trace = {"dumpMs": 120, "dockerMs": 165, "unmountMs": 173, "inspections": 3}
        job = {"workload": "huge", "members": {"memory-final": {"alpha": {}, "api": {}}},
               "durationMs": {"prepareHugePages": 500}, "policy": {"hugePageMiB": {"huge.alpha": 64}},
               "hugePages": {"huge.alpha": {"regionMiB": 64, "beforeKiB": 0, "afterKiB": 65536}},
               "sourceStop": {"huge.alpha": trace, "huge.api": trace | {"exitMs": 90, "notified": True}},
               "finalForecast": {"memory": {"finalBytes": 1200}, "deltaMs": 16, "pauseMs": 750},
               "rounds": [{}, {}, {"paceNext": True}, {}], "pacing": {"round": 3, "released": True}}
        metrics = stack_report.cutover_metrics(job)
        self.assertEqual(metrics["exit_observed_ms"], 90)
        self.assertEqual(metrics["docker_wakeups"], 1)
        self.assertEqual(metrics["inspections"], 6)
        self.assertEqual(metrics["worker_before_kib"], 0)
        self.assertEqual(metrics["worker_prepared_kib"], 65536)
        self.assertEqual(metrics["forecast_memory_bytes"], 1200)
        for change in ({"hugePages": {}}, {"sourceStop": {}}, {"sourceStop": {"huge.api": trace}},
                       {"pacing": {"round": 3, "released": False}}):
            with self.assertRaises(RuntimeError):
                stack_report.cutover_metrics(job | change)
        trace["dockerMs"] = 10
        with self.assertRaises(RuntimeError):
            stack_report.cutover_metrics(job)
        self.assertIsNone(stack_report.cutover_metrics({"durationMs": {}, "policy": {}})["dump_ms"])

    def test_huge_page_preparation_requires_one_resident_opted_in_test_region(self):
        from stack_huge import payload_region
        mapping = ("400000000-800000000 rw-p 00000000 00:00 0 \n"
                   "Size: 16777216 kB\nRss: 16777216 kB\nVmFlags: rd wr ac hg \n")
        self.assertEqual(payload_region(mapping), (1 << 34, 1 << 34))
        compact = mapping.replace("800000000", "440000000").replace("16777216", "1048576")
        self.assertEqual(payload_region(compact, 1 << 30), (1 << 34, 1 << 30))
        with self.assertRaises(RuntimeError):
            payload_region(compact)
        with self.assertRaises(RuntimeError):
            payload_region(compact, 1 << 29)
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

    def test_ring_after_cold_start_keeps_ledger_sequence(self):
        def state(start, seq):
            return dict(seq=seq, ringStart=start, dirtyBytes=128,
                        ring=stack_check.expected_ring("alpha", start, seq, 128))

        old, new = state(296, 296), state(296, 443)
        stack_check.verify_ring("alpha", old, new)
        stack_check.verify_ring("alpha", new, state(296, 584))
        for bad in ({"ringStart": 0}, {"ring": state(0, 443)["ring"]}, {"ring": "bad"}):
            with self.assertRaises(RuntimeError):
                stack_check.verify_ring("alpha", old, new | bad)
        with self.assertRaises(RuntimeError):
            stack_check.verify_ring("alpha", old | {"ring": "bad"}, new)
        with self.assertRaises(RuntimeError):
            stack_check.verify_ring("alpha", state(297, 296), state(297, 443))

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

    def test_readiness_refusal_requires_enforced_overrun_before_drain(self):
        last = {"id": "job", "phase": "rolled-back", "durationMs": {"ready": 626},
                "rounds": [{"decision": "baseline"}, {"decision": "cutover"}],
                "policy": {"forecastLeadMs": 75, "targetDeltaMs": 100, "maxPauseMs": 4500},
                "finalForecast": {"deltaMs": 102, "pauseMs": 2440}}
        events = [{"phase": "preparing", "id": "job"}, {"error": "predicted growth during readiness"}]
        stack_check.verify_refusal(last, events)
        for change in ({"finalForecast": {"deltaMs": 100, "pauseMs": 4500}},
                       {"policy": last["policy"] | {"forecastLeadMs": 0}},
                       {"durationMs": {"ready": 626, "drain": 1}}):
            with self.assertRaises(RuntimeError):
                stack_check.verify_refusal(last | change, events)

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

    @patch("stack_check.subprocess.check_output")
    def test_dns_without_procfs_uses_container_netlink(self, command):
        with tempfile.TemporaryDirectory() as tmp:
            net = Path(tmp, "1234/net")
            net.mkdir(parents=True)
            (net / "udp").write_text(" 8215: 0B00007F:8072 00000000:0000 07\n")
            command.return_value = ("ipv4 2 udp 17 12 src=127.0.0.1 dst=127.0.0.11 sport=39018 dport=53 "
                                    "src=127.0.0.11 dst=127.0.0.1 sport=32882 dport=39018 mark=0 use=2\n")
            self.assertEqual(stack_check.verify_dns(net), 1)
            self.assertEqual(command.call_args.args[0][:4],
                             ["nsenter", f"--net={tmp}/1234/ns/net", "--", "conntrack"])
            command.return_value = command.return_value.replace("32882", "43860")
            with self.assertRaisesRegex(RuntimeError, "stale Docker DNS"):
                stack_check.verify_dns(net)
            command.side_effect = FileNotFoundError("conntrack")
            with self.assertRaises(FileNotFoundError):
                stack_check.verify_dns(net)


if __name__ == "__main__":
    unittest.main()
