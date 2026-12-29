package migration

import (
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"testing/synctest"
)

func sample() Config {
	return Config{Node: "a", Controller: "a", Hook: "/hook", Nodes: map[string]Peer{"a": {"10.0.0.1", ""}, "b": {"10.0.0.2", "c4-b"}}, Workloads: map[string]Workload{"shop": {Image: helperImage, Port: 8080, HealthPath: "/health", MatchBody: true, MemoryMiB: 128, Volume: &Volume{"/data", 64}}}}
}

type model struct {
	mu        sync.Mutex
	events    []string
	fail      string
	failAfter string
	owner     string
	held      bool
	route     string
	failFence bool
	badHealth bool
	mismatch  bool
}

func (s *model) event(op string, fn func()) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.events = append(s.events, op)
	if op == s.fail {
		return fmt.Errorf("%s failed", op)
	}
	fn()
	if op == s.failAfter {
		return errors.New("lost reply")
	}
	return nil
}
func (s *model) call(node string, r Request) (Reply, error) {
	if s.failFence && r.Op == "discard" {
		return Reply{}, errors.New("unreachable")
	}
	err := s.event(node+"."+r.Op, func() {
		switch r.Op {
		case "stop", "shutdown":
			s.owner = ""
		case "restore", "bootstrap", "restart", "restart-owner":
			if r.Op == "restart-owner" && s.owner == node {
				return
			}
			if s.owner != "" {
				panic("two owners")
			}
			s.owner = node
		case "discard":
			if s.owner == node {
				s.owner = ""
			}
		case "resume":
			if s.owner != "" && s.owner != node {
				panic("split brain")
			}
			s.owner = node
		case "retire":
			if s.owner == node {
				panic("retired a live owner")
			}
		}
	})
	reply := Reply{Compatibility: "ok", Digest: "before"}
	if s.badHealth && node == "b" {
		reply.Digest = "after"
	}
	if s.mismatch && node == "b" {
		reply.Compatibility = "different"
	}
	return reply, err
}
func (s *model) copy(r Request) (stats, error) {
	return stats{Bytes: 42}, s.event(fmt.Sprintf("%s.%t", r.Layer, r.Final), func() {})
}
func (s *model) close() {}
func (s *model) hook(_ Job, event, node string) error {
	return s.event(node+"."+event, func() {
		s.held = event == "hold"
		if !s.held {
			if s.owner != node {
				panic("activated an inactive backend")
			}
			s.route = node
		}
	})
}
func fixture(t *testing.T) (*controller, *model) {
	t.Helper()
	m := &model{owner: "a", route: "a"}
	c := &controller{cfg: sample(), dir: t.TempDir(), hook: m.hook, connect: func(Job) (endpoints, error) { return m, nil }}
	must(t, c.load())
	c.state.Owners["shop"] = Owner{"a", uid(), c.cfg.fingerprint("shop")}
	must(t, save(filepath.Join(c.dir, "state.json"), c.state))
	return c, m
}
func startMove(t *testing.T, c *controller, dry bool) error {
	j, err := c.plan("shop", "b", false)
	must(t, err)
	return c.begin(j, dry)
}
func TestCutover(t *testing.T) {
	c, m := fixture(t)
	must(t, startMove(t, c, false))
	expected := "b.check a.check a.reserve b.prepare disk.false a.predump memory.false disk.false a.predump memory.false a.ready b.ready a.hold a.probe a.stop disk.true memory.true a.fenced b.restore b.probe b.activate a.retire b.release"
	// Both independent host checks can complete in either order.
	if len(m.events) >= 2 && m.events[0] == "a.check" && m.events[1] == "b.check" {
		m.events[0], m.events[1] = m.events[1], m.events[0]
	}
	for i, op := range m.events {
		if op == "b.ready" && i+1 < len(m.events) && m.events[i+1] == "a.ready" {
			m.events[i], m.events[i+1] = m.events[i+1], m.events[i]
		}
	}
	if got := strings.Join(m.events, " "); got != expected {
		t.Fatal(got)
	}
	must(t, c.load())
	if c.state.Active != nil || c.state.Owners["shop"].Node != "b" || m.owner != "b" || m.route != "b" || m.held {
		t.Fatal(c.state)
	}
}
func TestRollbackFailureMatrix(t *testing.T) {
	for _, op := range strings.Fields("a.reserve b.prepare disk.false a.predump memory.false a.ready b.ready a.hold a.probe a.stop disk.true memory.true a.fenced b.restore b.probe") {
		for _, after := range []bool{false, true} {
			t.Run(fmt.Sprintf("%s/after=%t", op, after), func(t *testing.T) {
				c, m := fixture(t)
				if after {
					m.failAfter = op
				} else {
					m.fail = op
				}
				if err := startMove(t, c, false); err == nil {
					t.Fatal("failed operation returned success")
				}
				m.fail = ""
				m.failAfter = ""
				must(t, c.load())
				must(t, c.recover())
				must(t, c.load())
				must(t, c.recover())
				if m.owner != "a" || m.route != "a" || m.held || c.state.Last.Phase != "rolled-back" || c.state.Owners["shop"].Node != "a" {
					t.Fatal(m.events)
				}
			})
		}
	}
}
func TestCannotRollbackWhenFenceUnconfirmed(t *testing.T) {
	c, m := fixture(t)
	m.badHealth = true
	m.failFence = true
	if startMove(t, c, false) == nil {
		t.Fatal("accepted changed identity")
	}
	must(t, c.load())
	if c.recover() == nil || !m.held || m.owner != "b" {
		t.Fatal("recovery should block")
	}
	if _, err := c.plan("shop", "b", false); err == nil {
		t.Fatal("concurrent move allowed")
	}
	m.failFence = false
	must(t, c.load())
	must(t, c.recover())
	if m.owner != "a" || m.held {
		t.Fatal(m.events)
	}
}
func TestNeverUndoCommit(t *testing.T) {
	for _, op := range []string{"b.activate", "a.retire", "b.release"} {
		t.Run(op, func(t *testing.T) {
			c, m := fixture(t)
			m.failAfter = op
			if startMove(t, c, false) == nil {
				t.Fatal("failed operation returned success")
			}
			must(t, c.load())
			if c.state.Owners["shop"].Node != "b" {
				t.Fatal("commit not durable before activation")
			}
			m.failAfter = ""
			m.badHealth = true
			must(t, c.recover())
			if m.route != "b" || m.owner != "b" || m.held || strings.Contains(strings.Join(m.events, " "), "a.resume") {
				t.Fatal(m.events)
			}
		})
	}
}
func TestDryRunAndIncompatibleHost(t *testing.T) {
	c, m := fixture(t)
	must(t, startMove(t, c, true))
	m.mismatch = true
	if startMove(t, c, false) == nil {
		t.Fatal("mismatch accepted")
	}
	if len(m.events) != 4 || c.state.Active != nil {
		t.Fatal(m.events)
	}
}
func TestBootstrap(t *testing.T) {
	c, m := fixture(t)
	m.owner = ""
	delete(c.state.Owners, "shop")
	j, err := c.plan("shop", "b", true)
	must(t, err)
	must(t, c.begin(j, false))
	must(t, c.load())
	if _, err = c.plan("shop", "a", true); err == nil {
		t.Fatal("duplicate bootstrap")
	}
}
func TestInvalidConfiguration(t *testing.T) {
	for _, mutate := range []func(*Workload){
		func(w *Workload) { w.Image = "redis:latest" },
		func(w *Workload) { w.Volume.Target = "/data/../etc" },
		func(w *Workload) { w.HealthPath = "tcp" },
		func(w *Workload) { w.Volume.SizeMiB = -1 },
		func(w *Workload) { w.Port = 0 },
	} {
		c := sample()
		must(t, c.validate())
		w := c.Workloads["shop"]
		mutate(&w)
		c.Workloads["shop"] = w
		if c.validate() == nil {
			t.Fatal("invalid config accepted")
		}
	}
}

func TestColdStartUsesRecordedGeneration(t *testing.T) {
	c, m := fixture(t)
	m.owner = ""
	before := c.state.Owners["shop"]
	j, err := c.coldPlan("shop")
	must(t, err)
	if !j.Cold || j.To != before || j.ID == before.Generation {
		t.Fatal("cold start changed disk identity")
	}
	m.failAfter = "a.activate"
	if c.begin(j, false) == nil {
		t.Fatal("lost activation reply ignored")
	}
	must(t, c.load())
	if _, err = c.coldPlan("shop"); err == nil {
		t.Fatal("another job active")
	}
	m.failAfter = ""
	must(t, c.recover())
	must(t, c.load())
	if c.state.Owners["shop"] != before || strings.Contains(strings.Join(m.events, " "), "bootstrap") {
		t.Fatal(m.events)
	}
	if _, err = c.coldPlan("unmanaged"); err == nil {
		t.Fatal("accepted unknown owner")
	}
}

func TestColdRecoveryRespectsDecision(t *testing.T) {
	for _, committed := range []bool{false, true} {
		for _, failure := range []string{"hold", "restart-owner", "probe", "activate"} {
			t.Run(fmt.Sprintf("committed=%t/drop-%s", committed, failure), func(t *testing.T) {
				c, m := fixture(t)
				owner := "a"
				m.fail = "disk.true"
				if committed {
					owner = "b"
					m.fail = ""
					m.failAfter = "b.activate"
				}
				if startMove(t, c, false) == nil {
					t.Fatal("expected interrupted move")
				}
				must(t, c.load())
				m.owner, m.fail, m.failAfter = "", "", ""
				m.events = nil
				if c.recoverCold(uid()) == nil || len(m.events) > 0 {
					t.Fatal("stale approval changed the cluster")
				}
				id := c.state.Active.ID
				m.failAfter = owner + "." + failure
				if c.recoverCold(id) == nil {
					t.Fatal("expected loss of acknowledgement")
				}
				must(t, c.load())
				m.failAfter = ""
				must(t, c.recover())
				must(t, c.load())
				must(t, c.recover())
				if c.state.Active != nil || !c.state.Last.ColdRecovery || m.held || m.owner != owner || m.route != owner || c.state.Owners["shop"].Node != owner {
					t.Fatal(m.events)
				}
				fence := "b.discard"
				if committed {
					fence = "a.fenced-or-retired"
				}
				events := strings.Join(m.events, " ")
				if !strings.Contains(events, fence+" "+owner+".restart-owner") || strings.Contains(events, "resume") {
					t.Fatal(m.events)
				}
			})
		}
	}
}

func TestOwnerLostDuringCleanup(t *testing.T) {
	for _, lost := range []string{"a.retire", "b.release"} {
		t.Run(lost, func(t *testing.T) {
			c, m := fixture(t)
			m.failAfter = lost
			if startMove(t, c, false) == nil {
				t.Fatal("expected interrupted cleanup")
			}
			must(t, c.load())
			j := c.state.Active
			if j.Phase != "cleaning" || c.state.Owners["shop"] != j.To {
				t.Fatal("missing committed decision")
			}
			m.failAfter, m.fail, m.owner, m.events = "", "b.probe", "", nil
			if c.recover() == nil || strings.Join(m.events, " ") != "b.probe" {
				t.Fatal("cleaned up an unavailable owner", m.events)
			}
			must(t, c.load())
			m.fail = "a.fenced-or-retired"
			if c.recoverCold(j.ID) == nil || m.owner != "" || !m.held {
				t.Fatal("started before checking retired source", m.events)
			}
			must(t, c.load())
			m.fail = ""
			must(t, c.recover())
			must(t, c.load())
			if c.state.Active != nil || !c.state.Last.ColdRecovery || c.state.Owners["shop"] != j.To ||
				m.held || m.owner != "b" || m.route != "b" || strings.Contains(strings.Join(m.events, " "), "resume") {
				t.Fatal(m.events)
			}
		})
	}
}

func TestColdRecoveryRefusesUnconfirmedStopOrFence(t *testing.T) {
	c, m := fixture(t)
	m.fail = "disk.true"
	if startMove(t, c, false) == nil {
		t.Fatal("expected failure")
	}
	must(t, c.load())
	m.fail = "a.check-restart"
	if c.recoverCold(c.state.Active.ID) == nil {
		t.Fatal("restarted a live owner")
	}
	must(t, c.load())
	if c.state.Active.ColdRecovery {
		t.Fatal("unexpected cold recovery")
	}
	m.fail = ""
	m.failFence = true
	if c.recoverCold(c.state.Active.ID) == nil || m.owner != "" {
		t.Fatal("restarted without fencing target")
	}
}

func TestRollbackActivationIsNeverReplayedFromCheckpoint(t *testing.T) {
	c, m := fixture(t)
	m.fail = "b.restore"
	if startMove(t, c, false) == nil {
		t.Fatal("expected failure")
	}
	must(t, c.load())
	m.fail, m.failAfter = "", "a.activate"
	if c.recover() == nil {
		t.Fatal("ignored dropped ack")
	}
	must(t, c.load())
	m.events = nil
	m.failAfter, m.fail = "", "a.probe"
	if c.recover() == nil || strings.Join(m.events, " ") != "a.probe" {
		t.Fatal(m.events)
	}
	m.fail = ""
	must(t, c.recover())
	if strings.Contains(strings.Join(m.events, " "), "resume") {
		t.Fatal(m.events)
	}
}

func TestJournalRejectsAmbiguousOwner(t *testing.T) {
	for _, mutate := range []func(*State){
		func(s *State) { s.Active.ID = "../state" },
		func(s *State) { s.Active.Timings = nil },
		func(s *State) { s.Active.Bytes = nil },
		func(s *State) { s.Active.Phase = "committing" },
		func(s *State) { s.Active.From = Owner{} },
		func(s *State) { s.Active.Phase = "unknown" },
		func(s *State) { s.Active.To.Node = s.Active.From.Node },
		func(s *State) { s.Active.Cold = true },
		func(s *State) { s.Active.To.Fingerprint = "" },
	} {
		c, m := fixture(t)
		m.fail = "b.restore"
		if startMove(t, c, false) == nil {
			t.Fatal("expected failure")
		}
		must(t, c.load())
		mutate(&c.state)
		must(t, save(filepath.Join(c.dir, "state.json"), c.state))
		if c.load() == nil {
			t.Fatal("accepted corrupt state")
		}
	}
}

func TestMaintenanceStopAndStart(t *testing.T) {
	for _, fail := range []string{"", "a.hold", "a.shutdown", "a.release"} {
		t.Run(fail, func(t *testing.T) {
			c, m := fixture(t)
			before := c.state.Owners["shop"]
			stop, err := c.coldPlan("shop")
			must(t, err)
			stop.Cold, stop.Stop, stop.StopSignal = false, true, "SIGINT"
			m.failAfter = fail
			err = c.begin(stop, false)
			if (err == nil) != (fail == "") {
				t.Fatal(err)
			}
			must(t, c.load())
			m.failAfter = ""
			must(t, c.recover())
			must(t, c.load())
			if m.owner != "" || !m.held || !c.state.Stopped["shop"] || c.state.Owners["shop"] != before {
				t.Fatal(m.events)
			}
			if _, err := c.plan("shop", "b", false); err == nil {
				t.Fatal("cannot move a stopped owner")
			}
			j, err := c.coldPlan("shop")
			must(t, err)
			must(t, c.begin(j, false))
			must(t, c.load())
			if m.owner != "a" || m.held || c.state.Stopped["shop"] || c.state.Owners["shop"] != before {
				t.Fatal(m.events)
			}
		})
	}
	if validStopSignal("SIGKILL") || validStopSignal("-x") {
		t.Fatal("unsafe signal")
	}
}

type preflightBarrier struct {
	*model
	started chan string
	release chan struct{}
}

func (p *preflightBarrier) call(node string, r Request) (Reply, error) {
	if r.Op != "check" {
		return p.model.call(node, r)
	}
	p.started <- node
	if node == "b" {
		return Reply{}, errors.New("target unavailable")
	}
	<-p.release
	return Reply{Compatibility: "ok"}, nil
}

func TestPreflightWaitsForBothHostsOnError(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p := &preflightBarrier{model: &model{}, started: make(chan string, 2), release: make(chan struct{})}
		c := &controller{cfg: sample(), connect: func(Job) (endpoints, error) { return p, nil }}
		done := make(chan error, 1)
		go func() { done <- c.begin(Job{From: Owner{Node: "a"}, To: Owner{Node: "b"}}, false) }()
		synctest.Wait()
		if len(p.started) != 2 || len(done) != 0 {
			t.Error("checks must overlap and wait for both replies")
		}
		close(p.release)
		if err := <-done; err == nil || c.state.Active != nil || len(p.events) != 0 {
			t.Fatal("failed preflight advanced transaction", err, p.events)
		}
	})
}
