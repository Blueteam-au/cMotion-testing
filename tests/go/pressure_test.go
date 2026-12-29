package migration

import (
	"slices"
	"testing"
	"testing/synctest"
	"time"
)

// A deterministic approximation of the constrained EC2 churn case. The
// writer dirties 8 MiB every 50 ms of service time plus the current delay.
// Model a 2 GiB ring and ~100 MiB/s of usable payload on an 850 Mbit link.
// This exercises the closed loop, including the one-sample delay. It is
// not a substitute for measuring actual client interruptions.
type churnModel struct {
	*model
	last    time.Time
	dirty   int64
	delay   int64
	expires time.Time
	window  int64
}

func (e *churnModel) writeUntilNow() {
	now := time.Now()
	if !e.last.IsZero() {
		charged := max(0, min(now.Sub(e.last), e.expires.Sub(e.last)))
		full := now.Sub(e.last) - charged
		e.dirty = min(2048*mib, e.dirty+charged.Milliseconds()*8*mib/(50+e.delay)+full.Milliseconds()*8*mib/50)
	}
	e.last = now
}
func (e *churnModel) hook(j Job, event, node string) error {
	e.writeUntilNow()
	switch event {
	case "pace":
		e.delay = j.Pacing.DelayMS
		e.expires = time.Now().Add(time.Duration(j.Policy.PaceLeaseMS) * time.Millisecond)
	case "unpace":
		e.delay = 0
		e.expires = time.Time{}
	case "hold":
		e.window = e.dirty
		time.Sleep(time.Millisecond * 45)
		return e.model.hook(j, event, node)
	default:
		time.Sleep(time.Millisecond * 20)
		return e.model.hook(j, event, node)
	}
	return nil
}
func (e *churnModel) call(node string, r Request) (Reply, error) {
	switch r.Op {
	case "predump":
		e.writeUntilNow()
		e.window = e.dirty
		e.dirty = 0
		time.Sleep(70 * time.Millisecond)
	case "ready":
		time.Sleep(20 * time.Millisecond)
	case "stop", "restore":
		time.Sleep(160 * time.Millisecond)
	}
	return e.model.call(node, r)
}
func (e *churnModel) copy(r Request) (stats, error) {
	if r.Layer == "disk" {
		time.Sleep(55 * time.Millisecond)
		return stats{Elapsed: 55 * time.Millisecond}, nil
	}
	size := e.window + 2*mib
	if r.Round == 0 {
		size = 3134 * mib
	}
	elapsed := time.Duration(size) * time.Second / (100 * mib)
	time.Sleep(elapsed)
	return stats{Bytes: size, Elapsed: elapsed, Payload: elapsed}, nil
}

func TestModelConvergenceUnderWritePressure(t *testing.T) {
	for _, adaptive := range []bool{false, true} {
		synctest.Test(t, func(t *testing.T) {
			c, m := fixture(t)
			e := &churnModel{model: m}
			c.hook = e.hook
			c.connect = func(Job) (endpoints, error) { return e, nil }
			p := Policy{Profile: "maintenance", MaxSeconds: 400, MaxRounds: 16, ForecastLeadMS: 60}
			if adaptive {
				p.PaceDelayMS = 50
				p.PaceMaxDelayMS = 250
				p.PaceLeaseMS = 30000
				c.observe = goodFeedback
			}
			c.cfg.Migration = p
			err := startMove(t, c, false)
			j := c.state.Last
			if err != nil {
				j = c.state.Active
			}
			var deltas, delays []int64
			for _, s := range j.Rounds {
				deltas = append(deltas, s.DeltaMS)
				delays = append(delays, s.PaceDelayMS)
			}
			t.Logf("adaptive=%t deltas(ms)=%v delays(ms)=%v", adaptive, deltas, delays)
			if adaptive {
				if err != nil || m.owner != "b" || j.Timings["holdToActivate"] >= 1000 || j.Pacing.Count < 3 ||
					!j.Pacing.Released || j.FinalForecast.PauseMS >= 1000 {
					t.Fatal(err, j.FinalForecast, j.Timings)
				}
			} else if err == nil || m.owner != "a" || slices.Contains(m.events, "a.hold") {
				t.Fatal(err, m.events)
			}
		})
	}
}

func TestTransientOverloadDuringLongTransfer(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, e, _ := adaptiveFixture(t, 5500, 20)
		at := time.Now()
		c.observe = func(j Job) (Feedback, error) {
			f, _ := goodFeedback(j)
			if since := time.Since(at); since >= time.Second && since < 3*time.Second {
				f.InFlight = 80
			}
			return f, nil
		}
		err := startMove(t, c, false)
		if err == nil || slices.Contains(e.events, "a.hold") || c.state.Active.Phase != "preparing" {
			t.Fatal(err, e.events)
		}
		must(t, c.load())
		j := c.state.Active
		if j.Rounds[0].Decision != "pressure" || j.Rounds[0].Feedback.InFlight != 80 {
			t.Fatal(j.Rounds)
		}
		must(t, c.recover())
	})
}
