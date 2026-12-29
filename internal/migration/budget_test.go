package migration

import (
	"errors"
	"slices"
	"testing"
	"testing/synctest"
	"time"
)

func TestCutoverProfiles(t *testing.T) {
	for _, tc := range []struct {
		name         string
		delta, limit int64
	}{
		{"", 50, 999}, {"ultra-low-latency", 35, 500}, {"balanced", 50, 999},
		{"availability", 100, 999}, {"maintenance", 200, 999},
	} {
		p := Policy{Profile: tc.name}.defaults()
		must(t, p.validate())
		if p.TargetDeltaMS != tc.delta || p.MaxPauseMS != tc.limit || p.PreferredPauseMS != 500 ||
			p.OverheadMS != 400 || p.DrainMS != 50 || p.Profile == "" {
			t.Errorf("profile %q resolved to %+v", tc.name, p)
		}
	}
	for _, bad := range []Policy{{Profile: "other"}, {MaxPauseMS: 1000}, {MaxPauseMS: 4500},
		{PreferredPauseMS: -3}, {PreferredPauseMS: 1000}, {DrainMS: -1}, {MaxPauseMS: 450},
		{Profile: "ultra-low-latency", MaxPauseMS: 999}} {
		if bad.validate() == nil {
			t.Fatalf("invalid policy accepted %+v", bad)
		}
	}
	p := Policy{Profile: "availability", TargetDeltaMS: 60, MaxPauseMS: 690}.defaults()
	if p.TargetDeltaMS != 60 || p.MaxPauseMS != 690 {
		t.Fatal(p)
	}
	must(t, p.validate())
}

func TestTotalBudgetIncludesDrainOnce(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p := Policy{TargetDeltaMS: 100, OverheadMS: 800, DrainMS: 74}.defaults()
		s := p.sample([]Sample{{}}, duration(100), stats{}, time.Second)
		if s.EstimatedPauseMS != 999 || s.Decision != "cutover" {
			t.Fatal(s)
		}
		j := Job{Policy: &p, Rounds: []Sample{s}, Downtime: &Downtime{Started: time.Now()}}
		tr := &tracker{}
		if !j.fitsCutover(tr, time.Time{}) || !j.fitsCutover(tr, time.Now().Add(-74*time.Millisecond)) ||
			j.fitsCutover(tr, time.Now().Add(-75*time.Millisecond)) {
			t.Fatal("1000ms must be refused and 999ms admitted")
		}
		if j.Downtime.BeforeStopMS != 75 || j.Downtime.ProjectedMS != 1000 {
			t.Fatalf("did not retain the budget rejection: %+v", j.Downtime)
		}
		p.DrainMS++
		if s = p.sample([]Sample{{}}, duration(100), stats{}, time.Second); s.Decision == "cutover" {
			t.Fatal(s)
		}
	})
}

func TestBudgetKeepsScanCostAlongsideSlowStreamFloor(t *testing.T) {
	p := Policy{Profile: "maintenance", TargetDeltaMS: 250}.defaults()
	mem := duration(10)
	mem.floorMS = 200 // SSH buffered the burst on a slow service.
	disk := stats{Elapsed: 260 * time.Millisecond, Payload: 10 * time.Millisecond}
	s := p.sample([]Sample{{}}, mem, disk, 0)
	if s.PayloadMS != 20 || s.TransferMS != 270 || s.DeltaMS != 200 ||
		s.EstimatedPauseMS != p.pause(450) || s.Decision != "continue" {
		t.Fatalf("lost a 250 ms scan when allowing for a 200 ms payload: %+v", s)
	}
	at := time.Unix(1, 0)
	var tr tracker
	tr.memory.observe("shop", at, duration(200))
	tr.memory.observe("shop", at.Add(time.Second), duration(100))
	f := tr.forecast(p, s, at.Add(2500*time.Millisecond))
	if f.DeltaMS != 250 || f.PauseMS != p.pause(500) {
		t.Fatalf("growth estimate hid scan cost: %+v", f)
	}
}

func TestRapidPacedConvergenceBuysMarginBeforeCutover(t *testing.T) {
	p := Policy{Profile: "maintenance", TargetDeltaMS: 300, OverheadMS: 475,
		PaceDelayMS: 50, PaceMaxDelayMS: 250}.defaults()
	h := []Sample{{}, {Round: 1, DeltaMS: 386, PaceNext: true}}
	s := Sample{Round: 2, PayloadMS: 266, DeltaMS: 266, TransferMS: 298, EstimatedPauseMS: p.pause(298)}
	if p.decision(h, s, 0) != "continue" {
		t.Fatal("admitted a rapidly shrinking 898ms estimate too early")
	}
	for _, tc := range []struct {
		previous int64
		leased   bool
		rounds   int
	}{{290, true, 16}, {386, false, 16}, {386, true, 3}} {
		h[1].DeltaMS, h[1].PaceNext, p.MaxRounds = tc.previous, tc.leased, tc.rounds
		if p.decision(h, s, 0) != "cutover" {
			t.Fatal("pointless extra round", tc)
		}
	}
}

func TestPreferAnotherShrinkingPassWhen500msIsInReach(t *testing.T) {
	p := Policy{Profile: "availability"}.defaults()
	h := []Sample{{}, {Round: 1, DeltaMS: 160, TransferMS: 160, PayloadMS: 160, EstimatedPauseMS: p.pause(160)}}
	s := p.sample(h, duration(80), stats{}, 0)
	if s.Decision != "continue" {
		t.Fatal(s)
	}
	h = append(h, s)
	if got := p.sample(h, duration(35), stats{}, 0); got.Decision != "cutover" {
		t.Fatal(got)
	}
	if got := p.sample(h, duration(79), stats{}, 0); got.Decision != "cutover" {
		t.Fatal("pointless extra passes", got)
	}
	p.MaxRounds = 3
	if got := p.sample(h[:2], duration(80), stats{}, 0); got.Decision != "cutover" {
		t.Fatal("last eligible round", got)
	}
}

type costedMove struct{ *model }

func (e *costedMove) call(node string, r Request) (Reply, error) {
	switch r.Op {
	case "stop":
		time.Sleep(150 * time.Millisecond)
	case "restore":
		time.Sleep(200 * time.Millisecond)
	case "probe":
		time.Sleep(5 * time.Millisecond)
	}
	return e.model.call(node, r)
}
func (e *costedMove) copy(r Request) (stats, error) {
	if r.Final {
		time.Sleep(50 * time.Millisecond)
	}
	return e.model.copy(r)
}

type journalCost struct{}

func (journalCost) Write(b []byte) (int, error) {
	time.Sleep(2 * time.Millisecond)
	return len(b), nil
}

func TestTotalDowntimeIncludesCommitAndActivation(t *testing.T) {
	for _, tc := range []struct {
		delay   int
		outcome string
	}{{12, "preferred"}, {511, "within-limit"}, {512, "over-limit"}} {
		synctest.Test(t, func(t *testing.T) {
			c, m := fixture(t)
			c.log = journalCost{}
			c.connect = func(Job) (endpoints, error) { return &costedMove{m}, nil }
			c.hook = func(j Job, event, node string) error {
				switch event {
				case "hold":
					time.Sleep(20 * time.Millisecond)
				case "activate":
					time.Sleep(time.Duration(tc.delay) * time.Millisecond)
				}
				return m.hook(j, event, node)
			}
			must(t, startMove(t, c, false))
			must(t, c.load())
			j := c.state.Last
			// 20 drain, 10 probes, 350 stop+restore, 100 transfer, four 2ms journals.
			if j.Timings["holdToActivate"] != 488+int64(tc.delay) || j.Timings["transfer-final"] != 100 ||
				j.Downtime == nil || j.Downtime.Outcome != tc.outcome || j.Downtime.Recovered || j.Phase != "committed" || m.owner != "b" {
				t.Fatal(j.Downtime, j.Timings, m.events)
			}
			p := j.Policy
			_, pause := p.estimates(j.Rounds[len(j.Rounds)-1], j.FinalForecast)
			if j.Downtime.BeforeStopMS != 27 || j.Downtime.ProjectedMS != pause-p.DrainMS+27 {
				t.Fatalf("missing post-journal forecast: %+v", j.Downtime)
			}
		})
	}
}

func TestBudgetAfterLostActivationAndLegacyJournal(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		c, m := fixture(t)
		m.failAfter = "b.activate"
		if startMove(t, c, false) == nil {
			t.Fatal("expected lost ack")
		}
		must(t, c.load())
		time.Sleep(2 * time.Second)
		m.failAfter = ""
		must(t, c.recover())
		j := c.state.Last
		if j.Downtime == nil || !j.Downtime.Recovered || j.Timings["holdToActivate"] != 2000 ||
			j.Downtime.Outcome != "over-limit" || m.owner != "b" || slices.Contains(m.events, "a.resume") {
			t.Fatal(j, m.events)
		}
	})
	c, m := fixture(t)
	m.fail = "a.predump"
	if startMove(t, c, false) == nil {
		t.Fatal("expected refusal")
	}
	c.state.Active.Policy = &Policy{MaxPauseMS: 4500, TargetDeltaMS: 100, OverheadMS: 2200, MaxRounds: 12, MaxSeconds: 1200}
	must(t, c.checkpoint("preparing"))
	must(t, c.load())
	must(t, c.recover())
	if m.held || m.owner != "a" {
		t.Fatal(m.events)
	}
	c.cfg.Migration = Policy{MaxPauseMS: 4500}
	c.connect = func(Job) (endpoints, error) {
		t.Fatal("connected with unsafe policy")
		return nil, errors.New("unexpected connection")
	}
	if startMove(t, c, false) == nil {
		t.Fatal("legacy limit used for a new move")
	}
}

func TestProfileFlagCannotLoosenExplicitLimits(t *testing.T) {
	p, err := (Policy{TargetDeltaMS: 40, MaxPauseMS: 750}).forMove("maintenance", 0, 0)
	must(t, err)
	if p.Profile != "maintenance" || p.MaxPauseMS != 750 || p.TargetDeltaMS != 40 {
		t.Fatal(p)
	}
	p, err = p.forMove("ultra-low-latency", 0, 0)
	must(t, err)
	if p.MaxPauseMS != 500 || p.TargetDeltaMS != 35 {
		t.Fatal(p)
	}
	for _, cfg := range []struct {
		profile      string
		delta, pause int64
	}{{"invalid", 0, 0}, {"", 36, 0}, {"", 0, 501}, {"", -1, 0}, {"", 0, -1}} {
		if _, err := p.forMove(cfg.profile, cfg.delta, cfg.pause); err == nil {
			t.Fatal(cfg)
		}
	}
}

func TestColdRecoveryNeverCalibratesALiveMove(t *testing.T) {
	c, m := fixture(t)
	m.failAfter = "b.activate"
	if startMove(t, c, false) == nil {
		t.Fatal("expected ambiguous activation")
	}
	must(t, c.load())
	m.owner, m.failAfter = "", ""
	must(t, c.recoverCold(c.state.Active.ID))
	must(t, c.load())
	j := c.state.Last
	if !j.ColdRecovery || !j.Downtime.Recovered || j.Phase != "committed" {
		t.Fatal(j.Downtime, m.events)
	}
}

func TestReserveObservedFixedTimeOnlyForMatchingOwner(t *testing.T) {
	c, m := fixture(t)
	must(t, startMove(t, c, false))
	last := c.state.Last
	last.Timings["holdToActivate"] = 782
	last.Timings["transfer-final"] = 180
	last.Timings["drain"] = 65
	last.Timings["sourceProbe"] = 5
	back, err := c.plan("shop", "a", false)
	must(t, err)
	p := Policy{}.defaults()
	learned := p.withHistory(back, last)
	if learned.OverheadMS != 532 || learned.DrainMS != 70 || learned.pause(180) != 827 {
		t.Fatal(learned)
	}
	for _, change := range []func(*Job){
		func(j *Job) { j.Name = "different" },
		func(j *Job) { j.To.Generation = uid() },
		func(j *Job) { j.From.Node = "c" },
		func(j *Job) { j.Phase = "rolled-back" },
		func(j *Job) { j.Downtime = &Downtime{Recovered: true} },
		func(j *Job) { j.Policy = &Policy{StageStopped: true} },
	} {
		sample := *last
		change(&sample)
		if got := p.withHistory(back, &sample); got.OverheadMS != p.OverheadMS || got.DrainMS != p.DrainMS {
			t.Error(got)
		}
	}
	must(t, c.begin(back, false))
	if m.owner != "a" || c.state.Last.Policy.OverheadMS != 532 {
		t.Fatal(c.state.Last.Policy)
	}
}
