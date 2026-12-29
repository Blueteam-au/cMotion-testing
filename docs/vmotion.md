# What cMotion can borrow from vMotion

The implementation now includes [stop telemetry and forecasts](design.md#predicting-the-final-delta), [optional preparation, pacing and controller recovery](operations.md#migration-tuning), and a [combined qualification procedure](../tests/live/compose.md#combined-migration-policy). The pause breakdown below describes the earlier baseline. The [two-hour EC2 validation](ec2-validation.md) measures the new controls and documents where they refused to proceed.

## Where the pause goes

For the five optimized `atlas2` moves in the [lab CSV](results/2026-12-28-compose.csv), the median hold to ready was **1,577 ms**. Independent phase medians were 913 ms for source stop, 204 ms for final disk, 53 ms for final memory and 224 ms for restore. Disk readback accounted for 2 ms within final disk. These medians need not sum to the median pause. Hold to ready excludes activation. Use the client gap for the user-visible outcome.

Even eliminating final memory transfer altogether would save little in a typical run. [The first optimized trace](compose-validation.md) shows why stop deserves attention. CRIU dumps finished around 260 ms, worker exit was observed around 810–833 ms after image directory creation, and the last mount disappeared around 882 ms. Those observations do not distinguish runtime teardown from detection latency.

## What transfers

[VMware's walkthrough](https://blogs.vmware.com/cloud-foundation/2019/07/09/the-vmotion-process-under-the-hood/) describes preparing the receiver, copying memory while tracking writes, repeating dirty pages, then pausing execution for the residual state and switching hosts. The example uses a sub-500 ms final memory copy criterion. When dirtying outpaces transmission, Stun During Page Send briefly slows guest execution to let copying catch up.

cMotion already does iterative copying and [budgets](../internal/migration/convergence.go) for disk, memory, slow services and overhead. Keep the separate drain check. A VM memory-copy threshold cannot predict Docker exit, filesystem synchronization, application readiness or ingress activation.

The [subsecond EC2 trials](subsecond-validation.md) apply this idea to the complete handoff. cMotion prefers 500 ms from the hold request through activation acknowledgement and rejects projected totals above 999 ms. The client measures request latency and gaps between completions across every live pass and the handoff. These clocks can disagree when a request was already waiting at ingress.

[vSphere 7 reduced tracing disruption and compacted the final memory bitmap](https://nielshagoort.com/2020/03/18/vmotion-enhancements-in-vsphere-7/). The transferable idea is reducing work proportional to total memory during the pause. cMotion uses CRIU and Linux page tracking. It cannot directly schedule a guest vCPU or substitute a VMware bitmap for CRIU images. cMotion already [mounts verified disks while receiving final memory](../internal/migration/node.go) and can restore on demand from complete local images.

## Design choices and tests

1. **Measure and shorten stop.** Record per-member monotonic offsets for dump completion, confirmed process exit, Docker state confirmation and unmount. Compare event arrival against existing checks. If detection lags, subscribe before stop and use events to wake the verifier. Retain bounded polling for lost events and require authoritative exit, unmount and [source fencing](../internal/migration/controller.go) before proceeding. Test delayed exit, stale events and busy mounts.
2. **Repeat huge-page preparation on eligible workloads.** In the [66 GiB trial](compose-validation.md#transparent-huge-pages), B to A with ordinary backing took 868 ms to stop versus 307 ms after promotion. Client gaps were 1,537 and 972 ms. Preparation took 7.69 seconds while serving writes. Restore lost huge-page backing. Alternate prepared and untreated moves in both directions, checking actual backing before every move, memory pressure and request tails during preparation. Keep this application opt-in. One matched direction is weak evidence.
3. **Predict the remaining writes.** Log per-member memory and disk bytes divided by their respective tracking intervals. Replay a shadow estimate using recent rates and the expected time until writes cease, including drain. Compare against actual final bytes and hold time. In one churn run 67 MB became 110 MB. Avoid counting drain twice or treating unique dirty bytes as exact write throughput. Keep existing admission limits until prediction errors improve on held-out runs.
4. **Use bounded backpressure only for sustained churn.** If successive deltas fail to shrink and measured dirtying approaches effective copy capacity, an opted-in ingress can pace new writes for [one round or progressively](design.md#predicting-the-final-delta). Measure queue delay and throughput across the entire move. Expire pacing even on controller loss. Release sleeping requests before the hold and check the current route before dispatch. Abort under the existing limits if pacing fails. Staging exhaustion and allocator-induced false dirtying need separate fixes.

## Reliability gate

The [large rollback trials](compose-validation.md#controller-interruption-at-66-gib) reached 4.58 seconds with immediate recovery, leaving only 420 ms against the lab's five-second client target. Test delayed recovery separately from successful cutover. Inject controller loss before and after resume, around durable commit and after activation with a lost reply. Check that recovery follows the journal, that only one generation accepts writes, and that every acknowledged write survives. When fencing cannot be proven, keep traffic held or fail closed. Report client errors and refusals alongside successful timings.

For a new host pair, aim for ten paired trials per direction at a fixed write load. Report paired differences, worst client gap, request p99, total elapsed time including preparation, and audit results. Keep readback enabled throughout. Include refused moves and interrupted tests in the record, outside the successful timing comparisons.
