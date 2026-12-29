package migration

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestHookFilePermissions(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "hook")
	if checkHook(path) == nil || checkHook(dir) == nil {
		t.Fatal("expected a regular file")
	}
	must(t, os.WriteFile(path, []byte("#!/bin/sh\n"), 0700))
	for _, mode := range []os.FileMode{0600, 0775, 0702} {
		must(t, os.Chmod(path, mode))
		if checkHook(path) == nil {
			t.Fatalf("accepted %o", mode)
		}
	}
	must(t, os.Chmod(path, 0555))
	must(t, checkHook(path))
}
func TestHookRejectsStaleOrAmbiguousAcknowledgements(t *testing.T) {
	cfg := sample()
	job := Job{ID: uid(), Name: "shop", From: Owner{Node: "a"}, To: Owner{Node: "b"}}
	cfg.Hook = filepath.Join(t.TempDir(), "hook")
	good := ack{version, job.ID, "activate", "b", true}
	for _, tc := range []struct {
		name     string
		response ack
		extra    string
		ok       bool
	}{
		{"success", good, "", true},
		{"stale", ack{version, uid(), "activate", "b", true}, "", false},
		{"wrong-node", ack{version, job.ID, "activate", "a", true}, "", false},
		{"wrong-event", ack{version, job.ID, "hold", "b", true}, "", false},
		{"aborted", ack{version, job.ID, "activate", "b", false}, "", false},
		{"trailing", good, " {}", false},
		{"long", good, strings.Repeat(" ", 4096), false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			reply, err := json.Marshal(tc.response)
			must(t, err)
			script := "#!/bin/sh\nread -r payload\nprintf '%s\\n' '" + string(reply) + tc.extra + "'\n"
			must(t, os.WriteFile(cfg.Hook, []byte(script), 0700))
			if err = runHook(context.Background(), cfg, job, "activate", "b"); (err == nil) != tc.ok {
				t.Fatalf("result %v", err)
			}
		})
	}
}
func TestWorkerRefusesDriftAndConcurrentOperations(t *testing.T) {
	cfg := sample()
	base := t.TempDir()
	h := hello{Version: workerProtocol, ID: uid(), Name: "shop"}
	h.Target = Owner{"b", h.ID, cfg.fingerprint("shop")}
	h.Source = Owner{"a", uid(), h.Target.Fingerprint}
	n, err := newNode(cfg, base, h)
	must(t, err)
	if other, err := newNode(cfg, base, h); err == nil {
		other.lock.Close()
		t.Fatal("second controller admitted")
	}
	must(t, save(n.journal, h))
	must(t, n.lock.Close())
	n, err = newNode(cfg, base, h)
	must(t, err)
	if !n.reserved || !n.source {
		t.Fatal("lost worker reservation")
	}
	if err := n.allowStream(Request{Op: "receive", Layer: "memory"}); err == nil {
		t.Fatal("wrong direction")
	}
	if err := n.allowStream(Request{Op: "send", Layer: "memory", Round: 1}); err == nil {
		t.Fatal("out of order")
	}
	if err := n.allowStream(Request{Op: "send", Layer: "disk", Final: true}); err == nil {
		t.Fatal("missing baseline")
	}
	must(t, n.lock.Close())
	h.ID = uid()
	h.Target.Generation = h.ID
	if other, err := newNode(cfg, base, h); err == nil {
		other.lock.Close()
		t.Fatal("other job admitted")
	}
	h.Target.Fingerprint = strings.Repeat("a", 64)
	var wire, out bytes.Buffer
	must(t, writeLine(&wire, h))
	must(t, serve(cfg, t.TempDir(), &wire, &out))
	var rep Reply
	must(t, line(reader(out.Bytes()), &rep))
	if rep.Error == "" || rep.Identity != "" {
		t.Fatal(rep)
	}
}
func TestStagingMount(t *testing.T) {
	good := "tmpfs rw,nodev,nosuid,noexec,size=3145728k,mode=700,noswap"
	if !privateStaging(good) {
		t.Fatal("rejected valid mount")
	}
	for _, bad := range []string{"tmpfs", "nodev", "nosuid", "noexec", "mode=700", "noswap"} {
		if privateStaging(strings.Replace(good, bad, bad+"-other", 1)) {
			t.Fatal("accepted missing", bad)
		}
	}
}
func TestMissingJournalWithHistory(t *testing.T) {
	c, m := fixture(t)
	must(t, startMove(t, c, false))
	must(t, os.Remove(filepath.Join(c.dir, "state.json")))
	if c.load() == nil {
		t.Fatal("lost ownership history", m.events)
	}
}
func TestReadControlFraming(t *testing.T) {
	for _, bad := range []string{"{\"op\":\"check\"} {}\n", "{\"op\":\"check\"}", "{\"op\":\"bad\",\"unknown\":true}\n", strings.Repeat(" ", maxMessage) + "{}\n"} {
		var r Request
		if line(reader([]byte(bad)), &r) == nil {
			t.Fatal("invalid request accepted")
		}
	}
}

func TestFeedbackAcknowledgementsAndPacingSequence(t *testing.T) {
	cfg := sample()
	p := progressivePolicy().defaults()
	j := Job{ID: uid(), Name: "shop", From: Owner{Node: "a"}, To: Owner{Node: "b"}, Policy: &p, Pacing: &Pacing{Round: 5, DelayMS: 100}}
	dir := t.TempDir()
	cfg.Hook = filepath.Join(dir, "hook")
	request := filepath.Join(dir, "input")
	reply := func(event, fields string) {
		body := `{"version":1,"id":"` + j.ID + `","event":"` + event + `","node":"a","ok":true` + fields + `}`
		must(t, os.WriteFile(cfg.Hook, []byte("#!/bin/sh\ncat >'"+request+"'\nprintf '%s\\n' '"+body+"'\n"), 0700))
	}
	for _, fields := range []string{"", `,"healthy":true`, `,"inFlight":2,"latencyMs":30`, `,"healthy":true,"latencyMs":5,"inFlight":-1`, `,"healthy":true,"latencyMs":5,"inFlight":0,"extra":"bad"`} {
		reply("observe", fields)
		if _, err := observeHook(t.Context(), cfg, j, nil); err == nil {
			t.Fatalf("accepted %s", fields)
		}
	}
	reply("observe", `,"healthy":true,"latencyMs":15,"inFlight":2`)
	f, err := observeHook(t.Context(), cfg, j, nil)
	must(t, err)
	if f != (Feedback{Healthy: true, LatencyMS: 15, InFlight: 2}) {
		t.Fatal(f)
	}
	var msg handoff
	must(t, read(request, &msg))
	if msg.HealthPath != "/health" || msg.Port != 8080 || msg.Event != "observe" {
		t.Fatal(msg)
	}
	for _, s := range []string{"", `,"round":4,"delayMs":100`, `,"round":5,"delayMs":25`} {
		reply("pace", s)
		if runHook(t.Context(), cfg, j, "pace", "a") == nil {
			t.Fatalf("accepted %s", s)
		}
	}
	reply("pace", `,"round":5,"delayMs":100`)
	must(t, runHook(t.Context(), cfg, j, "pace", "a"))
	msg = handoff{}
	must(t, read(request, &msg))
	if msg.DelayMS != 100 || msg.Round != 5 || msg.LeaseMS != 30000 {
		t.Fatal(msg)
	}
	reply("unpace", `,"round":5`)
	must(t, runHook(t.Context(), cfg, j, "unpace", "a"))
	reply("unpace", `,"round":4`)
	if runHook(t.Context(), cfg, j, "unpace", "a") == nil {
		t.Fatal("accepted stale release")
	}
}
