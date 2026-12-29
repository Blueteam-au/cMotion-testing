package migration

import (
	"errors"
	"slices"
	"strings"
	"testing"
	"testing/synctest"
)

func progressivePolicy() Policy {
	return Policy{PaceDelayMS: 25, PaceMaxDelayMS: 200, PaceLeaseMS: 30000, MaxRounds: 12}
}
func goodFeedback(Job) (Feedback, error) {
	return Feedback{Healthy: true, LatencyMS: 40, InFlight: 2}, nil
}

func TestAdaptiveControlBounds(t *testing.T) {
	for _, bad := range []Policy{{PaceMaxDelayMS: 5}, {PaceDelayMS: 100, PaceMaxDelayMS: 75},
		{PaceDelayMS: 1, PaceMaxDelayMS: 251}, {PaceDelayMS: 5, PaceMaxDelayMS: 220, PaceLeaseMS: 120},
		{MaxLatencyMS: 1000}, {MaxInFlight: -1}, {MaxInFlight: 65536}, {MaxLatencyMS: 100, PaceDelayMS: 20, PaceMaxDelayMS: 100}} {
		if bad.validate() == nil {
			t.Errorf("invalid policy accepted %+v", bad)
		}
	}
	p := progressivePolicy().defaults()
	must(t, p.validate())
	if p.MaxLatencyMS != 350 || p.MaxInFlight != 32 {
		t.Fatal(p)
	}
	if (Policy{PaceDelayMS: 15}).defaults().feedbackEnabled() {
		t.Fatal("legacy hooks cannot observe")
	}
}

func adaptiveFixture(t *testing.T, durations ...int64) (*controller, *timedMove, *[]int64) {
	t.Helper()
	c, m := fixture(t)
	var mem []stats
	for _, d := range durations {
		mem = append(mem, duration(d))
	}
	e := &timedMove{measured: &measured{m, mem, []stats{{}}}, breakRound: -1}
	c.connect = func(Job) (endpoints, error) { return e, nil }
	c.cfg.Migration = progressivePolicy()
	c.observe = goodFeedback
	var actions []int64
	c.hook = func(j Job, event, node string) error {
		switch event {
		case "pace":
			actions = append(actions, j.Pacing.DelayMS)
		case "unpace":
			actions = append(actions, 0)
		default:
			return m.hook(j, event, node)
		}
		return nil
	}
	return c, e, &actions
}

func TestProgressiveLeasesRampHoldEaseAndRelease(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, e, actions := adaptiveFixture(t, 400, 400, 400, 400, 400, 400, 180, 80, 25)
		must(t, startMove(t, c, false))
		must(t, c.load())
		j := c.state.Last
		if !slices.Equal(*actions, []int64{25, 50, 100, 200, 200, 100, 0}) || !j.Pacing.Released || j.Pacing.Round != 8 || j.Pacing.Count != 6 {
			t.Fatal(*actions, j.Pacing)
		}
		for i, s := range j.Rounds {
			if s.Feedback == nil || s.Feedback.InFlight != 2 || i >= 3 && (s.PaceDelayMS != (*actions)[i-3] || s.PaceElapsedMS == 0) {
				t.Fatal(i, s)
			}
		}
		if j.BeforeHold == nil || e.owner != "b" {
			t.Fatal(j, e.events)
		}
	})
}

func TestFeedbackBlocksBeforeHoldAndReleases(t *testing.T) {
	for _, fault := range []string{"start", "latency", "backlog", "unhealthy", "observe", "ready", "lost-pace", "lost-unpace", "transfer", "timeout", "plateau"} {
		t.Run(fault, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				c, e, actions := adaptiveFixture(t, 100, 100, 100, 100, 100, 20)
				if fault == "transfer" {
					e.breakRound = 4
				}
				if fault == "timeout" {
					c.cfg.Migration.MaxSeconds = 1
					e.memory[4] = duration(850)
				}
				if fault == "plateau" {
					e.memory = e.memory[:5]
					c.cfg.Migration.MaxRounds = 16
				}
				c.observe = func(j Job) (Feedback, error) {
					f, err := goodFeedback(j)
					if fault == "start" {
						f.InFlight = 100
					}
					if len(*actions) >= 2 {
						switch fault {
						case "backlog":
							f.InFlight = 33
						case "latency":
							f.LatencyMS = 351
						case "unhealthy":
							f.Healthy = false
						case "observe":
							return Feedback{}, errors.New("missing stats")
						case "ready":
							if _, ok := j.Timings["ready"]; ok {
								f.InFlight = 150
							}
						}
					}
					return f, err
				}
				hook := c.hook
				c.hook = func(j Job, event, node string) error {
					err := hook(j, event, node)
					if "lost-"+event == fault && len(*actions) >= 2 {
						return errors.New("ambiguous")
					}
					return err
				}
				err := startMove(t, c, false)
				if err == nil || e.held || slices.Contains(e.events, "a.hold") || slices.Contains(e.events, "a.stop") {
					t.Fatal(err, e.events, *actions)
				}
				if fault == "start" {
					if len(*actions) != 0 || slices.Contains(e.events, "a.predump") {
						t.Fatal(*actions, e.events)
					}
				} else if len(*actions) < 2 || (*actions)[len(*actions)-1] != 0 {
					t.Fatal("no release", *actions, err)
				}
				if fault == "plateau" && !strings.Contains(err.Error(), "stalled") {
					t.Fatal(err, *actions)
				}
				c.hook = hook
				must(t, c.load())
				must(t, c.recover())
				if e.owner != "a" || e.held || c.state.Last.Pacing != nil && !c.state.Last.Pacing.Released {
					t.Fatal(e.events, c.state.Last)
				}
			})
		})
	}
}

func TestAdaptivePacingRespectsApplicationHeadroom(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, _, steps := adaptiveFixture(t, 300, 300, 300, 300, 300, 30)
		c.observe = func(Job) (Feedback, error) { return Feedback{Healthy: true, InFlight: 28, LatencyMS: 335}, nil }
		err := startMove(t, c, false)
		for _, d := range *steps {
			if d > 15 {
				t.Fatalf("added %dms with only 15ms latency headroom", d)
			}
		}
		if err != nil && c.state.Active.Phase != "preparing" {
			t.Fatal(err)
		}
	})
}

func TestProgressiveDefaultsAllowObservationAndRespectTighterCaps(t *testing.T) {
	p := Policy{PaceDelayMS: 50, PaceMaxDelayMS: 250}
	if p.defaults().MaxRounds != 16 || p.defaults().MaxSeconds != 300 {
		t.Fatal(p.defaults())
	}
	p.MaxRounds, p.MaxSeconds = 6, 95
	if p.defaults().MaxRounds != 6 || p.defaults().MaxSeconds != 95 {
		t.Fatal("changed explicit live limits")
	}
	if (Policy{}).defaults().MaxSeconds != 120 || (Policy{}).defaults().MaxRounds != 8 {
		t.Fatal("unpaced limits changed")
	}
}

func TestPacingRespondsToSustainedDirtyRateDuringLongShrink(t *testing.T) {
	p := Policy{Profile: "maintenance", PaceDelayMS: 50, PaceMaxDelayMS: 250}.defaults()
	j := Job{Policy: &p, Pacing: &Pacing{DelayMS: 100}, Rounds: []Sample{{DeltaMS: 22307}}}
	s := Sample{DeltaMS: 17434, TransferMS: 17679, Decision: "continue", PaceDelayMS: 100, Forecast: &Forecast{Memory: layerForecast{LoadPct: 75}}}
	if d := j.nextDelay(s); d != 200 {
		t.Fatalf("kept %d ms with 75%% saturation and 17 seconds of changes", d)
	}
	s.Forecast.Memory.LoadPct = 22
	if d := j.nextDelay(s); d != 100 {
		t.Fatalf("unexpected increase on cool service %d", d)
	}
	s.Forecast.Disk = &layerForecast{LoadPct: 62}
	if d := j.nextDelay(s); d != 200 {
		t.Fatalf("ignored disk pressure %d", d)
	}
	j.Rounds[0].DeltaMS = 460
	s.DeltaMS, s.TransferMS = 310, 390
	if d := j.nextDelay(s); d < 100 {
		t.Fatal("reduced delay before there was room in the total budget", d)
	}
}

func TestAlreadyOverloadedSourceRefusesBeforeDial(t *testing.T) {
	for _, dry := range []bool{false, true} {
		c, m := fixture(t)
		c.cfg.Migration = Policy{MaxInFlight: 10}
		c.observe = func(j Job) (Feedback, error) {
			if j.From.Node != "a" || j.Policy.MaxInFlight != 10 {
				t.Fatal("wrong owner or thresholds")
			}
			return Feedback{Healthy: true, InFlight: 11}, nil
		}
		c.connect = func(Job) (endpoints, error) { t.Fatal("dialed workers despite overload"); return nil, nil }
		if err := startMove(t, c, dry); err == nil || !strings.Contains(err.Error(), "pressure") {
			t.Fatal(err)
		}
		must(t, c.load())
		j := c.state.Last
		if c.state.Active != nil || len(m.events) > 0 || dry && j != nil {
			t.Fatal(c.state, m.events)
		}
		if !dry && (j == nil || j.Phase != "rolled-back" || j.PreflightFeedback.InFlight != 11 ||
			j.InitialFeedback != nil || j.Downtime != nil || len(j.Rounds) != 0) {
			t.Fatal(j)
		}
	}
}

func TestPressureRecheckedAfterPreparation(t *testing.T) {
	c, m := fixture(t)
	c.cfg.Migration = Policy{MaxInFlight: 10}
	c.observe = func(j Job) (Feedback, error) {
		if slices.Contains(m.events, "b.prepare") {
			return Feedback{Healthy: true, InFlight: 11}, nil
		}
		return goodFeedback(j)
	}
	if err := startMove(t, c, false); err == nil || !slices.Contains(m.events, "b.prepare") || slices.Contains(m.events, "a.predump") {
		t.Fatal(m.events, err)
	}
	must(t, c.load())
	must(t, c.recover())
	if c.state.Last.PreflightFeedback.InFlight != 2 || c.state.Last.InitialFeedback.InFlight != 11 ||
		c.state.Last.Downtime != nil || m.owner != "a" {
		t.Fatal(c.state.Last)
	}
}
