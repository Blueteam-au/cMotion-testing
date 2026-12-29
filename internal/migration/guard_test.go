package migration

import (
	"context"
	"errors"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"syscall"
	"testing"
	"testing/synctest"
	"time"
)

func TestGuardFollowsDurableDecision(t *testing.T) {
	for _, op := range strings.Fields("a.reserve a.hold a.stop memory.true b.restore b.resume-target b.probe b.activate a.retire b.release") {
		for _, after := range []bool{false, true} {
			t.Run(fmt.Sprintf("%s/after=%t", op, after), func(t *testing.T) {
				c, m := fixture(t)
				c.cfg.Migration = Policy{StageStopped: true, AutoRecover: true}
				id := ""
				c.armGuard = func(job string) error {
					if c.state.Active != nil || slices.Contains(m.events, "a.reserve") {
						t.Fatal("guard armed too late")
					}
					id = job
					return nil
				}
				if after {
					m.failAfter = op
				} else {
					m.fail = op
				}
				if startMove(t, c, false) == nil || !safeID.MatchString(id) {
					t.Fatal("no interrupted job")
				}
				m.failAfter, m.fail = "", ""
				m.events = nil
				must(t, c.guardedRecovery(t.Context(), uid()))
				if len(m.events) != 0 || c.state.Active == nil {
					t.Fatal("stale guard touched newer transaction")
				}
				phase := c.state.Active.Phase
				want := "a"
				if op == "b.activate" || op == "a.retire" || op == "b.release" {
					want = "b"
				}
				must(t, c.guardedRecovery(t.Context(), id))
				n := len(m.events)
				must(t, c.guardedRecovery(t.Context(), id))
				if c.state.Active != nil || c.state.Last.GuardPhase != phase || m.owner != want || m.route != want || m.held ||
					len(m.events) != n || want == "b" && slices.Contains(m.events, "a.resume") {
					t.Fatal(phase, m.events, c.state.Last)
				}
			})
		}
	}
}

func TestGuardRefusesUnverifiedFence(t *testing.T) {
	c, m := fixture(t)
	c.cfg.Migration = Policy{StageStopped: true, AutoRecover: true}
	c.armGuard = func(string) error { return nil }
	m.failAfter = "b.resume-target"
	if startMove(t, c, false) == nil {
		t.Fatal("unexpected success")
	}
	id := c.state.Active.ID
	m.failAfter = ""
	m.failFence = true
	if c.guardedRecovery(t.Context(), id) == nil || m.owner != "b" || !m.held || slices.Contains(m.events, "a.resume") {
		t.Fatal("resumed before fencing")
	}
	m.failFence = false
	c.cfg.Hook = "/another"
	if c.guardedRecovery(t.Context(), id) == nil || m.owner != "b" || !m.held {
		t.Fatal("switched hook")
	}
	c.cfg.Hook = "/hook"
	m.failAfter = "a.activate"
	if c.guardedRecovery(t.Context(), id) == nil || m.route != "a" {
		t.Fatal("missed uncertain rollback")
	}
	m.failAfter = ""
	m.events = nil
	must(t, c.guardedRecovery(t.Context(), id))
	if slices.Contains(m.events, "a.resume") || c.state.Last.GuardPhase != "reverting" {
		t.Fatal(m.events)
	}
}

func TestGuardArmFailure(t *testing.T) {
	c, m := fixture(t)
	c.cfg.Migration.AutoRecover = true
	count := 0
	c.armGuard = func(string) error { count++; return errors.New("unavailable") }
	must(t, startMove(t, c, true))
	if count != 0 {
		t.Fatal("guard started on check")
	}
	if startMove(t, c, false) == nil || count != 1 || c.state.Active != nil || slices.Contains(m.events, "a.reserve") {
		t.Fatal(m.events)
	}
}

func TestWaitOnlyForBusyHandshakes(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		count := 0
		failure := errors.New("wrong identity")
		open := func(Job) (endpoints, error) {
			count++
			if count > 2 {
				return nil, failure
			}
			return nil, fmt.Errorf("service a: %w", errWorkerBusy)
		}
		ctx, cancel := context.WithTimeout(t.Context(), time.Second)
		defer cancel()
		at := time.Now()
		_, err := waitForWorkers(ctx, open)(Job{})
		if !errors.Is(err, failure) || count != 3 || time.Since(at) != 75*time.Millisecond {
			t.Fatal(count, err)
		}
		_, err = waitForWorkers(ctx, func(Job) (endpoints, error) { return nil, errWorkerBusy })(Job{})
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatal(err)
		}
	})
}

func TestControllerLockSurvivesRunningHook(t *testing.T) {
	dir := t.TempDir()
	first, err := lock(dir)
	must(t, err)
	defer first.Close()
	cfg := sample()
	cfg.Hook = filepath.Join(dir, "hook")
	// Run an independent shell to hold the controller's inherited descriptor.
	must(t, os.WriteFile(cfg.Hook, []byte("#!/bin/sh\nread -r msg || exit 0\n"), 0700))
	job := Job{ID: uid(), Name: "shop", GuardHook: cfg.Hook}
	cmd := hookCommand(t.Context(), cfg.Hook, job, first)
	in, err := cmd.StdinPipe()
	must(t, err)
	defer in.Close()
	must(t, cmd.Start())
	must(t, first.Close())
	if other, err := lock(dir); err == nil || !errors.Is(err, syscall.EWOULDBLOCK) {
		if other != nil {
			other.Close()
		}
		t.Fatal("controller lock released before hook returned", err)
	}
	must(t, in.Close())
	must(t, cmd.Wait())
	next, err := lock(dir)
	must(t, err)
	must(t, next.Close())
}

func TestGuardStartupAcknowledgement(t *testing.T) {
	t.Setenv("NOTIFY_SOCKET", "")
	if guardReady() == nil {
		t.Fatal("missing notifier accepted")
	}
	path := filepath.Join(t.TempDir(), "notify")
	server, err := net.ListenUnixgram("unixgram", &net.UnixAddr{Name: path, Net: "unixgram"})
	must(t, err)
	defer server.Close()
	t.Setenv("NOTIFY_SOCKET", path)
	must(t, guardReady())
	must(t, server.SetReadDeadline(time.Now().Add(time.Second)))
	buf := make([]byte, 128)
	size, _, err := server.ReadFromUnix(buf)
	must(t, err)
	if string(buf[:size]) != "READY=1" {
		t.Fatal(string(buf[:size]))
	}
}

func TestGuardServiceArguments(t *testing.T) {
	dir := t.TempDir()
	output := filepath.Join(dir, "args")
	t.Setenv("GUARD_ARGS", output)
	t.Setenv("PATH", dir)
	t.Setenv("C4_MIGRATE_TRACKING", "era")
	t.Setenv("C4_MIGRATE_LOCAL_PAGING", "1")
	must(t, os.WriteFile(filepath.Join(dir, "systemd-run"), []byte("#!/bin/sh\nprintf '%s\\n' \"$@\" > \"$GUARD_ARGS\"\n"), 0700))
	id := uid()
	cfg := filepath.Join(dir, "lab config.json")
	must(t, startGuard(cfg, id))
	args := strings.Split(string(content(t, output)), "\n")
	for _, want := range []string{"--service-type=notify", "--unit=c4-migrate-guard-" + id, "--setenv=C4_MIGRATE_TRACKING=era", "--setenv=C4_MIGRATE_LOCAL_PAGING=1", "guard", cfg, id} {
		if !slices.Contains(args, want) {
			t.Fatal("missing", want, args)
		}
	}
}
