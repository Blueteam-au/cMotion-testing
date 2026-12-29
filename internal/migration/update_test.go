package migration

import "testing"

func revised() Config {
	next := sample()
	w := next.Workloads["shop"]
	w.Command = []string{"new-command"}
	next.Workloads["shop"] = w
	return next
}

func TestOfflineUpdate(t *testing.T) {
	c, m := fixture(t)
	old := c.state.Owners["shop"]
	if err := c.update("shop", revised()); err == nil || len(m.events) != 0 {
		t.Fatal("updated a running service")
	}
	stop, err := c.coldPlan("shop")
	must(t, err)
	stop.Cold, stop.Stop = false, true
	must(t, c.begin(stop, false))
	must(t, c.load())
	m.failAfter = "a.prepare-update"
	if c.update("shop", revised()) == nil {
		t.Fatal("lost acknowledgement was ignored")
	}
	must(t, c.load())
	if c.state.Owners["shop"] != old || !c.state.Stopped["shop"] || c.state.Active != nil {
		t.Fatal("moved ownership after an interrupted update")
	}
	m.failAfter = ""
	must(t, c.update("shop", revised()))
	must(t, c.load())
	current := c.state.Owners["shop"]
	if current.Generation != old.Generation || current.Node != old.Node || current.Fingerprint == old.Fingerprint ||
		c.state.Last.Phase != "updated" || c.state.Last.From != old || c.state.Last.To != current ||
		!c.state.Stopped["shop"] || !m.held || m.owner != "" {
		t.Fatal(c.state)
	}
	if _, err := c.coldPlan("shop"); err == nil {
		t.Fatal("could start the old definition")
	}
	c.cfg = revised()
	j, err := c.coldPlan("shop")
	must(t, err)
	must(t, c.begin(j, false))
	must(t, c.load())
	if c.state.Owners["shop"] != current || m.held || m.owner != "a" || c.state.Stopped["shop"] {
		t.Fatal(c.state)
	}
}

func TestUpdateRejectsTopologyAndDiskChanges(t *testing.T) {
	c, m := fixture(t)
	c.state.Stopped = map[string]bool{"shop": true}
	for _, mutate := range []func(*Config, *Workload){
		func(_ *Config, w *Workload) { w.Port++ },
		func(_ *Config, w *Workload) { w.Volume = nil },
		func(_ *Config, w *Workload) { w.Volume.SizeMiB++ },
		func(_ *Config, w *Workload) { w.Volume.Target = "/other" },
		func(cfg *Config, _ *Workload) { cfg.Nodes["b"] = Peer{"10.0.0.7", "new-peer"} },
		func(cfg *Config, _ *Workload) { cfg.Node = "b" },
		func(cfg *Config, _ *Workload) { cfg.Hook += "-new" },
		func(_ *Config, w *Workload) { w.Command = nil },
	} {
		next := revised()
		w := next.Workloads["shop"]
		mutate(&next, &w)
		next.Workloads["shop"] = w
		if c.update("shop", next) == nil || len(m.events) > 0 {
			t.Fatal("unsafe update accepted")
		}
	}
}

func TestCancelFailedMaintenanceStart(t *testing.T) {
	c, m := fixture(t)
	before := c.state.Owners["shop"]
	stop, err := c.coldPlan("shop")
	must(t, err)
	stop.Cold, stop.Stop = false, true
	must(t, c.begin(stop, false))
	must(t, c.load())
	boot, err := c.coldPlan("shop")
	must(t, err)
	m.fail = "a.restart"
	if err := c.begin(boot, false); err == nil {
		t.Fatal("expected failed start")
	}
	must(t, c.load())
	m.events = nil
	if c.cancelStart(uid()) == nil || len(m.events) != 0 {
		t.Fatal("accepted stale job")
	}
	m.fail = "a.check-restart"
	if c.cancelStart(boot.ID) == nil || c.state.Active.Phase != "starting" {
		t.Fatal("cancelled without proof of exit")
	}
	m.fail, m.failAfter = "", "a.cancel-start"
	if c.cancelStart(boot.ID) == nil {
		t.Fatal("lost reply ignored")
	}
	must(t, c.load())
	if c.state.Active.Phase != "cancelling-start" || c.recoverCold(boot.ID) == nil {
		t.Fatal("unexpected cancellation recovery")
	}
	m.failAfter = ""
	must(t, c.recover())
	must(t, c.load())
	if c.state.Active != nil || c.state.Last.Phase != "offline" || !c.state.Stopped["shop"] ||
		c.state.Owners["shop"] != before || !m.held || m.owner != "" {
		t.Fatal(m.events)
	}
	must(t, c.update("shop", revised()))
}

func TestCancelCannotUndoOwnership(t *testing.T) {
	c, m := fixture(t)
	m.failAfter = "b.activate"
	if startMove(t, c, false) == nil {
		t.Fatal("expected activation failure")
	}
	must(t, c.load())
	m.events = nil
	if c.cancelStart(c.state.Active.ID) == nil || len(m.events) != 0 || c.state.Owners["shop"].Node != "b" {
		t.Fatal("cancelled after possible activation")
	}
}
