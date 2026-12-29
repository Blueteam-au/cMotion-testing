"""Shared timing and pacing checks for the disposable lab."""
PROFILES = ("ultra-low-latency", "balanced", "availability", "maintenance")


def add_policy(parser, default):
    parser.add_argument("--profile", choices=PROFILES, default=default)
    parser.add_argument("--target-delta-ms", type=int, default=0, help="override the profile's residual transfer target")
    parser.add_argument("--overhead-ms", type=int, default=0, help="fixed cost reserve for stop, restore and activation")
    parser.add_argument("--drain-ms", type=int, default=0, help="reserve for holding traffic and probing the source")
    parser.add_argument("--forecast-lead-ms", type=int, default=0, help="enforce growth estimates with this extra lead")
    parser.add_argument("--auto-recover", action="store_true", help="arm a local recovery guard for live moves")
    parser.add_argument("--compress-final-memory", action="store_true", help="try DEFLATE on bounded final memory images")
    parser.add_argument("--pace-delay-ms", type=int, default=0, help="initial leased delay per write")
    parser.add_argument("--pace-max-delay-ms", type=int, default=0, help="enable progressive leases and application feedback")
    parser.add_argument("--pace-lease-ms", type=int, default=0, help="per-round expiry at ingress")
    parser.add_argument("--max-in-flight", type=int, default=0, help="check source concurrency before pausing")
    parser.add_argument("--max-latency-ms", type=int, default=0, help="check source latency before pausing")


def migration(args):
    policy = {"profile": args.profile, "maxPauseMs": 500 if args.profile == "ultra-low-latency" else 999,
              "preferredPauseMs": 500}
    for key, value in (("targetDeltaMs", args.target_delta_ms), ("overheadMs", args.overhead_ms),
                       ("drainMs", args.drain_ms), ("forecastLeadMs", args.forecast_lead_ms),
                       ("autoRecover", args.auto_recover), ("compressFinalMemory", args.compress_final_memory),
                       ("paceDelayMs", args.pace_delay_ms), ("paceMaxDelayMs", args.pace_max_delay_ms),
                       ("paceLeaseMs", args.pace_lease_ms), ("maxInFlight", args.max_in_flight),
                       ("maxLatencyMs", args.max_latency_ms)):
        if value:
            policy[key] = value
    return policy


def check_admission(job):
    """Replay the last decision, including the elapsed drain when recorded."""
    policy = job["policy"]
    last = job["rounds"][-1]
    if (last["decision"] != "cutover" or last["deltaMs"] > policy["targetDeltaMs"]
            or last["estimatedPauseMs"] > policy["maxPauseMs"]):
        raise ValueError("cutover outside configured budget")
    forecast = job.get("finalForecast")
    pause = last["estimatedPauseMs"]
    if policy.get("forecastLeadMs"):
        if not forecast or not last["deltaMs"] <= forecast["deltaMs"] <= policy["targetDeltaMs"]:
            raise ValueError("invalid final transfer forecast")
        pause = max(pause, forecast["pauseMs"])
    downtime = job.get("downtime", {})
    if "projectedMs" in downtime or "beforeStopMs" in downtime:
        before = downtime.get("beforeStopMs", 0)
        total = downtime.get("projectedMs")
        timings = job["durationMs"]
        if not (type(before) is int and type(total) is int
                and timings["drain"] + timings["sourceProbe"] <= before <= timings["holdToReady"]
                and 0 < total <= policy["maxPauseMs"]
                and total == pause - policy["drainMs"] + before):
            raise ValueError("invalid adjusted cutover estimate")


def hold_to_activate(job):
    policy = job.get("policy", {})
    if "profile" not in policy:
        return None  # Archived receipts end at holdToReady.
    if job.get("phase") == "committed":
        check_admission(job)
    timings = job.get("durationMs", {})
    total = timings.get("holdToActivate")
    preferred, limit = policy.get("preferredPauseMs"), policy.get("maxPauseMs")
    if not (type(total) is int and total >= 0 and type(preferred) is int and type(limit) is int
            and 0 < preferred <= limit < 1000
            and total >= timings.get("holdToReady", 0) + timings.get("activate", 0)):
        raise ValueError("missing or invalid full interruption measurement")
    expected = "preferred" if total <= preferred else "within-limit" if total <= limit else "over-limit"
    if job.get("downtime", {}).get("outcome") != expected:
        raise ValueError("interruption outcome disagrees with measured time")
    return total


def timing_fields(job):
    timings = job.get("durationMs", {})
    sizes = job.get("bytes", {})
    restored = sizes.get("memory-final")
    wire = sizes.get("memory-final-wire", restored)
    if job.get("policy", {}).get("compressFinalMemory"):
        if ("memory-final-wire" not in sizes or type(wire) is not int
                or type(restored) is not int or not 0 < wire <= restored):
            raise ValueError("missing or invalid final memory wire size")
    elif "memory-final-wire" in sizes and wire != restored:
        raise ValueError("unsolicited final memory compression")
    return {
        "profile": job.get("policy", {}).get("profile"),
        "before_stop_ms": job.get("downtime", {}).get("beforeStopMs"),
        "projected_ms": job.get("downtime", {}).get("projectedMs"),
        "hold_to_activate_ms": hold_to_activate(job),
        "interruption": job.get("downtime", {}).get("outcome"),
        "final_transfer_ms": timings.get("transfer-final"),
        "final_memory_wire_bytes": wire,
        "pace_delays_ms": " ".join(str(s["paceDelayMs"]) for s in job.get("rounds", []) if s.get("paceDelayMs")),
    }


def readiness_refusal(job):
    """Only an enforced forecast can block a ready pair before the hold."""
    rounds = job.get("rounds")
    policy = job.get("policy", {})
    timings = job["durationMs"]
    forecast = job.get("finalForecast")
    return bool(rounds and rounds[-1]["decision"] == "cutover" and forecast
                and policy.get("forecastLeadMs", 0) > 0 and "ready" in timings
                and "drain" not in timings and "stop" not in timings and not job.get("downtime")
                and (forecast["deltaMs"] > policy["targetDeltaMs"] or forecast["pauseMs"] > policy["maxPauseMs"]))


def pressure_refusal(job):
    """Require a measured violation, even when the baseline never began."""
    policy = job.get("policy", {})
    if not policy.get("maxLatencyMs") or not policy.get("maxInFlight"):
        return False
    rounds = job.get("rounds", [])
    sample = rounds[-1] if rounds else {}
    if job.get("beforeHold"):
        feedback = job["beforeHold"]
    elif not rounds:
        feedback = job.get("initialFeedback") or job.get("preflightFeedback")
    elif sample["decision"] == "pressure":
        feedback = sample.get("feedback")
    else:
        return False
    return bool(feedback and (feedback["healthy"] is False or feedback["inFlight"] > policy["maxInFlight"]
                              or feedback["latencyMs"] > policy["maxLatencyMs"]))
