package main

import (
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"testing"
)

func sample() Config {
	return Config{Node: "a", Controller: "a", Hook: "/hook", Nodes: map[string]Peer{"a": {"10.0.0.1", ""}, "b": {"10.0.0.2", "c4-b"}}, Workloads: map[string]Workload{"shop": {Image: helperImage, Port: 8080, HealthPath: "/health", MatchBody: true, MemoryMiB: 128, Volume: &Volume{"/data", 64}}}}
}

type model struct {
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
		case "stop":
			s.owner = ""
		case "restore", "bootstrap":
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
func (s *model) copy(r Request) (int64, error) {
	return 42, s.event(fmt.Sprintf("%s.%t", r.Layer, r.Final), func() {})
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
	expected := "b.check a.check a.reserve b.prepare disk.false a.predump memory.false a.predump memory.false a.hold a.probe a.stop disk.true memory.true a.fenced b.restore b.probe b.activate a.retire b.release"
	if got := strings.Join(m.events, " "); got != expected {
		t.Fatal(got)
	}
	must(t, c.load())
	if c.state.Active != nil || c.state.Owners["shop"].Node != "b" || m.owner != "b" || m.route != "b" || m.held {
		t.Fatal(c.state)
	}
}
func TestRollbackFailureMatrix(t *testing.T) {
	for _, op := range strings.Fields("a.reserve b.prepare disk.false a.predump memory.false a.hold a.probe a.stop disk.true memory.true a.fenced b.restore b.probe") {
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
