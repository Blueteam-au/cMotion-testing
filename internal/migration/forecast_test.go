package migration

import (
	"errors"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
	"time"
)

func TestSeparateTrackingWindows(t *testing.T) {
	var tr tracker
	p := Policy{}.defaults()
	at := time.Unix(1, 0)
	tr.disk.observe("shop", at, duration(1200))
	tr.memory.observe("shop", at.Add(time.Second), duration(1500))
	if tr.forecast(p, Sample{}, at) != nil {
		t.Fatal("predicted from a baseline")
	}
	tr.disk.observe("shop", at.Add(1500*time.Millisecond), duration(150))
	tr.memory.observe("shop", at.Add(2*time.Second), duration(100))
	s := Sample{DeltaMS: 250, PayloadMS: 250, TransferMS: 260, EstimatedPauseMS: p.pause(260)}
	f := tr.forecast(p, s, at.Add(3500*time.Millisecond))
	if f.Disk.IntervalMS != 1500 || f.Disk.HorizonMS != 2000 || f.Memory.IntervalMS != 1000 ||
		f.Memory.HorizonMS != 1500 || f.Memory.FinalBytes != 150*1024 || f.Disk.FinalBytes != 200*1024 ||
		f.DeltaMS != 350 || f.PauseMS != p.pause(360) || f.Memory.Services["shop"].DirtyBPS != 100*1024 {
		t.Fatal(f, *f.Disk)
	}
	if d, pause := p.estimates(s, f); d != s.DeltaMS || pause != s.EstimatedPauseMS {
		t.Fatal("shadow prediction changed admission")
	}
	p.ForecastLeadMS = 50
	if d, pause := p.estimates(s, f); d != f.DeltaMS || pause != f.PauseMS {
		t.Fatal("ignored growth")
	}
	smaller := tr.forecast(p, s, at.Add(2*time.Second))
	if smaller.DeltaMS != 250 || smaller.PauseMS != s.EstimatedPauseMS {
		t.Fatal("prediction relaxed measured limits", smaller)
	}
}

func TestSlowServiceForecastAndSparseBaseline(t *testing.T) {
	at := time.Unix(0, 0)
	var tr tracker
	tr.memory.observe("shop", at, stats{members: map[string]memberStats{
		"fast": {Bytes: 1000000, ElapsedMS: 1000}, "slow": {Bytes: 1000, ElapsedMS: 1000},
	}})
	tr.memory.observe("shop", at.Add(time.Second), stats{members: map[string]memberStats{
		"fast": {Bytes: 10000}, "slow": {Bytes: 800},
	}})
	tr.disk.observe("shop", at, stats{})
	tr.disk.observe("shop", at.Add(time.Second), duration(10))
	f := tr.forecast(Policy{}, Sample{}, at.Add(3*time.Second))
	if f.Memory.GrowthMS != 800 || f.Memory.LoadPct != 80 || f.Disk.GrowthMS != 10 || f.DeltaMS != 810 {
		t.Fatal(f, *f.Disk)
	}
}

type timedMove struct {
	*measured
	breakRound int
	readyDelay time.Duration
}

func (e *timedMove) call(node string, r Request) (Reply, error) {
	if r.Op == "ready" && node == "b" {
		time.Sleep(e.readyDelay)
	}
	return e.model.call(node, r)
}

func (e *timedMove) copy(r Request) (stats, error) {
	if !r.Final && r.Layer == "memory" && r.Round == e.breakRound {
		return stats{}, errors.New("broken transfer")
	}
	s, err := e.measured.copy(r)
	time.Sleep(s.Elapsed)
	return s, err
}

type slowJournalLog struct{}

func (slowJournalLog) Write(b []byte) (int, error) {
	if strings.Contains(string(b), `"phase":"stopping"`) {
		time.Sleep(time.Second)
	}
	return len(b), nil
}

func TestForecastRecheckedAroundDrain(t *testing.T) {
	for _, stage := range []string{"observe", "round", "ready", "drain", "journal"} {
		t.Run(stage, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				c, m := fixture(t)
				e := &timedMove{measured: &measured{m, []stats{duration(100), duration(40)}, []stats{{}}}, breakRound: -1}
				c.connect = func(Job) (endpoints, error) { return e, nil }
				c.cfg.Migration = Policy{MaxRounds: 2, ForecastLeadMS: 1}
				switch stage {
				case "observe":
					c.cfg.Migration.ForecastLeadMS = 0
					e.readyDelay = time.Second
				case "round":
					c.cfg.Migration.ForecastLeadMS = 1000
				case "ready":
					e.readyDelay = time.Second
				case "journal":
					c.log = slowJournalLog{}
				case "drain":
					c.hook = func(j Job, event, node string) error {
						if event == "hold" {
							time.Sleep(time.Second)
						}
						return m.hook(j, event, node)
					}
				}
				err := startMove(t, c, false)
				if stage == "observe" {
					must(t, err)
					if c.state.Last.FinalForecast.DeltaMS <= c.cfg.Migration.defaults().TargetDeltaMS || m.owner != "b" {
						t.Fatal("shadow policy lost", m.events)
					}
					return
				}
				if err == nil || m.held != (stage == "drain" || stage == "journal") || slices.Contains(m.events, "a.stop") {
					t.Fatal(err, m.events)
				}
				must(t, c.load())
				must(t, c.recover())
				if m.held || m.owner != "a" {
					t.Fatal(m.events)
				}
			})
		})
	}
}

func TestForecastLeavesTimeForFinalFeedback(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, e, _ := adaptiveFixture(t, 100, 45, 5)
		c.cfg.Migration = Policy{ForecastLeadMS: 80, MaxInFlight: 8}
		c.observe = func(j Job) (Feedback, error) {
			time.Sleep(45 * time.Millisecond)
			return goodFeedback(j)
		}
		// The second pass would fit without the final feedback exchange.
		// Spend one more pass before committing the workers to readiness.
		must(t, startMove(t, c, false))
		j := c.state.Last
		if len(j.Rounds) != 3 || j.Rounds[1].Decision != "continue" ||
			j.Rounds[1].Forecast.Memory.HorizonMS != 170 || j.Rounds[1].Forecast.DeltaMS <= 50 ||
			j.FinalForecast.DeltaMS > 50 || j.BeforeHold == nil || e.owner != "b" {
			t.Fatal(j.Rounds, j.FinalForecast, e.events)
		}
	})
}

func TestFinalRoundSamplesPressureOnceAfterReady(t *testing.T) {
	for _, late := range []string{"healthy", "overload", "timeout"} {
		t.Run(late, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				c, e, _ := adaptiveFixture(t, 100, 45)
				c.cfg.Migration = Policy{MaxRounds: 2, MaxSeconds: 1, ForecastLeadMS: 35, MaxInFlight: 8}
				e.readyDelay = 20 * time.Millisecond
				var calls, afterReady int
				c.observe = func(j Job) (Feedback, error) {
					calls++
					time.Sleep(45 * time.Millisecond)
					if _, ok := j.Timings["ready"]; ok {
						afterReady++
						if late == "overload" {
							return Feedback{Healthy: true, InFlight: 9}, nil
						}
						if late == "timeout" {
							time.Sleep(time.Second)
						}
						return Feedback{Healthy: true, InFlight: 3}, nil
					}
					return goodFeedback(j)
				}
				err := startMove(t, c, false)
				// One preflight, one after preparation, one per live pass.
				if calls != 4 || afterReady != 1 {
					t.Fatalf("observations %d, after ready %d, err %v", calls, afterReady, err)
				}
				if late == "healthy" {
					must(t, err)
					j := c.state.Last
					s := j.Rounds[1]
					if s.ReadyHooksMS != 45 || s.Forecast.Memory.HorizonMS != 125 ||
						s.Feedback.InFlight != 3 || j.BeforeHold.InFlight != 3 || e.owner != "b" {
						t.Fatal(s, j.BeforeHold, e.events)
					}
					return
				}
				if err == nil || e.held || slices.Contains(e.events, "a.stop") {
					t.Fatal("late failure did not block cutover", err, e.events)
				}
				must(t, c.load())
				j := c.state.Active
				if j.BeforeHold == nil || late == "overload" && (j.BeforeHold.InFlight != 9 || j.Rounds[1].Decision != "pressure") ||
					late == "timeout" && j.Rounds[1].Decision != "timeout" {
					t.Fatal(j.Rounds, j.BeforeHold)
				}
				must(t, c.recover())
			})
		})
	}
}

func TestReadyFailureKeepsFinalPassAndReleasesLease(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, e, actions := adaptiveFixture(t, 100, 100, 100, 100, 100, 20)
		e.fail = "b.ready"
		if err := startMove(t, c, false); err == nil || !strings.Contains(err.Error(), "b.ready failed") {
			t.Fatal(err, e.events)
		}
		must(t, c.load())
		j := c.state.Active
		if len(j.Rounds) != 6 || j.Rounds[5].Decision != "readiness-failed" || j.Rounds[5].PaceDelayMS == 0 ||
			j.BeforeHold != nil || e.held || len(*actions) == 0 || (*actions)[len(*actions)-1] != 0 {
			t.Fatal(j.Rounds, j.BeforeHold, *actions, e.events)
		}
		must(t, c.recover())
		if !c.state.Last.paceReleased() || e.owner != "a" {
			t.Fatal(c.state.Last.Pacing, e.events)
		}
	})
}

func TestPacingObservesTheFollowingDelta(t *testing.T) {
	for _, tc := range []struct {
		name     string
		limit    int
		after    int64
		decision string
	}{
		{"converges", 6, 5, "cutover"},
		{"still-hot", 8, 100, "stalled"},
		{"round-limit", 6, 100, "round-limit"},
		{"no-observation-slot", 5, 5, "round-limit"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				c, m := fixture(t)
				c.cfg.Migration = Policy{MaxRounds: tc.limit, PaceDelayMS: 15}
				// The first dirty interval spans the longer baseline. The next
				// two saturated intervals trigger pacing for round 4. Its dump
				// still contains the writes from round 3.
				memory := []stats{duration(180), duration(100), duration(100), duration(100), duration(100), duration(tc.after)}
				e := &timedMove{measured: &measured{m, memory, []stats{{}}}, breakRound: -1}
				c.connect = func(Job) (endpoints, error) { return e, nil }
				var actions []string
				c.hook = func(j Job, event, node string) error {
					if event == "pace" || event == "unpace" {
						actions = append(actions, event)
						return nil
					}
					return m.hook(j, event, node)
				}
				err := startMove(t, c, false)
				if err != nil {
					must(t, c.load())
					must(t, c.recover())
				}
				j := c.state.Last
				if j == nil {
					t.Fatal("missing receipt", err)
				}
				if (err == nil) != (tc.decision == "cutover") || len(j.Rounds) != min(tc.limit, 6) ||
					j.Rounds[len(j.Rounds)-1].Decision != tc.decision {
					t.Fatal(err, j.Rounds)
				}
				if tc.limit == 5 {
					if len(actions) != 0 || j.Pacing != nil || j.Rounds[3].PaceNext {
						t.Fatal("paced without a following sample", actions, j.Pacing)
					}
				} else if strings.Join(actions, " ") != "pace unpace" || j.Pacing == nil ||
					j.Pacing.Round != 4 || !j.Pacing.Released || j.Rounds[4].Decision != "continue" {
					t.Fatal(actions, j.Pacing, j.Rounds)
				}
			})
		})
	}
}

func TestPacingOneLeasedRound(t *testing.T) {
	for _, fault := range []string{"none", "pace", "transfer", "unpace", "stall", "off", "shrinking"} {
		t.Run(fault, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				c, m := fixture(t)
				mem := []stats{duration(100), duration(100), duration(100), duration(5)}
				if fault == "stall" {
					mem = mem[:3]
				}
				if fault == "shrinking" {
					mem[2] = duration(81)
				}
				e := &timedMove{measured: &measured{m, mem, []stats{{}}}, breakRound: -1}
				if fault == "transfer" {
					e.breakRound = 3
				}
				c.connect = func(Job) (endpoints, error) { return e, nil }
				if fault != "off" {
					c.cfg.Migration.PaceDelayMS = 15
				}
				var actions []string
				c.hook = func(j Job, event, node string) error {
					actions = append(actions, event)
					if event == "pace" || event == "unpace" {
						if node != "a" || j.Policy.PaceLeaseMS != 5000 || m.held {
							t.Fatal(j, m)
						}
						if event == fault {
							return errors.New("lost ack")
						}
						return nil
					}
					return m.hook(j, event, node)
				}
				err := startMove(t, c, false)
				if fault == "off" || fault == "shrinking" {
					must(t, err)
					if strings.Join(actions, " ") != "hold activate" {
						t.Fatal(actions)
					}
					return
				}
				if fault == "none" {
					must(t, err)
					if strings.Join(actions, " ") != "pace unpace hold activate" || !c.state.Last.Pacing.Released ||
						c.state.Last.Pacing.ElapsedMS != 5 || c.state.Last.Pacing.Round != 3 {
						t.Fatal(actions, c.state.Last.Pacing)
					}
					return
				}
				if err == nil || slices.Contains(actions, "hold") || !slices.Contains(actions, "unpace") ||
					strings.Count(" "+strings.Join(actions, " ")+" ", " pace ") != 1 {
					t.Fatal(err, actions)
				}
				fault = ""
				must(t, c.load())
				must(t, c.recover())
				if m.held || m.owner != "a" || !c.state.Last.Pacing.Released {
					t.Fatal(actions, c.state.Last)
				}
			})
		})
	}
}

func TestForecastBoundedByMemberStreams(t *testing.T) {
	cfg, err := testProject(projectModel)
	must(t, err)
	tr := newTracker("shop", cfg.Workloads["shop"])
	at := time.Unix(1, 0)
	layer := stats{members: map[string]memberStats{"writer": {Bytes: 64 * mib, ElapsedMS: 10, PayloadMS: 10}}}
	for _, w := range []*trackingWindow{&tr.memory, &tr.disk} {
		w.observe("shop", at, layer)
		w.observe("shop", at.Add(time.Millisecond), layer)
	}
	f := tr.forecast(Policy{}, Sample{}, at.Add(time.Minute))
	if f.Memory.FinalBytes != (256+128)*mib || f.Disk.FinalBytes != (1024+128)*mib {
		t.Fatal(f, *f.Disk)
	}
}

func TestNewPolicyLimits(t *testing.T) {
	for _, p := range []Policy{{ForecastLeadMS: -1}, {ForecastLeadMS: 60001}, {PaceDelayMS: 251}, {PaceDelayMS: -1},
		{PaceLeaseMS: 500}, {PaceDelayMS: 200, PaceLeaseMS: 100}, {PaceDelayMS: 10, PaceLeaseMS: 30001}} {
		if p.validate() == nil {
			t.Fatal("accepted invalid policy", p)
		}
	}
	must(t, (Policy{ForecastLeadMS: 50, PaceDelayMS: 25}).validate())
}

type combinedMove struct {
	*timedMove
	preparing chan struct{}
	ready     chan struct{}
}

func (e *combinedMove) call(node string, r Request) (Reply, error) {
	switch r.Op {
	case "prepare-pages":
		if node != "a" || r.HugePageMiB["shop"] != 64 {
			return Reply{}, errors.New("unexpected promotion request")
		}
		<-e.preparing
		return Reply{HugePages: map[string]HugePageTrace{"shop": {RegionMiB: 64, AfterKiB: 65536}}}, nil
	case "prepare":
		close(e.preparing)
	case "ready":
		if node == "a" {
			<-e.ready
		} else {
			close(e.ready)
		}
	}
	rep, err := e.timedMove.call(node, r)
	if r.Op == "stop" {
		rep.Stops = map[string]StopTrace{"shop": {DumpMS: 5, DockerMS: 6, UnmountMS: 7, Inspections: 1}}
	}
	return rep, err
}

func TestCombinedControlsSurviveLostActivation(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, m := fixture(t)
		c.cfg.Migration = Policy{StageStopped: true, AutoRecover: true, HugePageMiB: map[string]int{"shop": 64},
			PaceDelayMS: 15, ForecastLeadMS: 1}
		must(t, c.cfg.validate())
		var id string
		c.armGuard = func(job string) error { id = job; return nil }
		e := &combinedMove{timedMove: &timedMove{measured: &measured{m,
			[]stats{duration(100), duration(100), duration(100), duration(5)}, []stats{{}}}, breakRound: -1},
			preparing: make(chan struct{}), ready: make(chan struct{})}
		c.connect = func(Job) (endpoints, error) { return e, nil }
		var hooks []string
		c.hook = func(j Job, event, node string) error {
			hooks = append(hooks, event)
			if event == "pace" || event == "unpace" {
				return nil
			}
			return m.hook(j, event, node)
		}
		m.failAfter = "b.activate"
		if startMove(t, c, false) == nil || m.route != "b" {
			t.Fatal("activation fault not reached", m.events)
		}
		m.failAfter = ""
		must(t, c.guardedRecovery(t.Context(), id))
		must(t, c.load())
		j := c.state.Last
		if j.GuardPhase != "committing" || j.Phase != "committed" || j.HugePages["shop"].AfterKiB != 65536 ||
			j.Stops["shop"].UnmountMS != 7 || j.FinalForecast == nil || j.Pacing == nil || !j.Pacing.Released ||
			j.Policy.DiskVerification != "readback" || strings.Join(hooks, " ") != "pace unpace hold activate activate" ||
			slices.Contains(m.events, "a.resume") || !slices.Contains(m.events, "a.fenced-or-retired") {
			t.Fatal(j, hooks, m.events)
		}
	})
}
