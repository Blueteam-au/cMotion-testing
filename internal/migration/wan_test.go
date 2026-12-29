package migration

import (
	"bufio"
	"bytes"
	"encoding/json"
	"errors"
	"io"
	"testing"
	"testing/synctest"
	"time"
)

// Script one empty stream per send. Responses become readable one RTT
// after their request, even when multiple requests are in flight.
type wanWire struct {
	delay   time.Duration
	replies []struct {
		at   time.Time
		data []byte
	}
	failure int
	count   int
}

func (w *wanWire) Close() error { return nil }
func (w *wanWire) Write(p []byte) (int, error) {
	var frame struct {
		Op  string
		End bool
	}
	if err := json.Unmarshal(p, &frame); err != nil {
		return 0, err
	}
	w.count++
	data := []byte("{}\n")
	switch {
	case w.count == w.failure:
		data = []byte("{\"error\":\"rejected\"}\n")
	case frame.Op == "send":
		data = []byte("{}\n{\"end\":true}\n{}\n")
	case frame.End:
		data = []byte("{\"readbackBytes\":123,\"readbackMs\":4}\n")
	case frame.Op == "probe":
		data = []byte("{\"digest\":\"ok\"}\n")
	}
	w.replies = append(w.replies, struct {
		at   time.Time
		data []byte
	}{time.Now().Add(w.delay), data})
	return len(p), nil
}
func (w *wanWire) Read(p []byte) (int, error) {
	if len(w.replies) == 0 {
		return 0, io.EOF
	}
	first := w.replies[0]
	time.Sleep(time.Until(first.at))
	w.replies = w.replies[1:]
	return bytes.NewReader(first.data).Read(p)
}
func (w *wanWire) client() *client { return &client{in: bufio.NewReader(w), out: w} }

func TestWANRoundTrips(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		for _, pipeline := range []bool{false, true} {
			for failure := 0; failure <= 6; failure++ {
				src, dst := &wanWire{}, &wanWire{delay: 250 * time.Millisecond, failure: failure}
				e := &cluster{source: "a", target: "b", spec: sample().Workloads["shop"], clients: map[string]*client{"a": src.client(), "b": dst.client()}}
				j := &Job{Bytes: map[string]int64{}, Timings: map[string]int64{}}
				if pipeline {
					e.pipeline = &wanBatch{job: j}
				}
				start := time.Now()
				err := j.finalTransfers(e, 2, true)
				var probe Reply
				if err == nil {
					if pipeline {
						probe, err = e.restoreAndProbe()
					} else {
						_, err = e.call("b", Request{Op: "restore"})
						if err == nil {
							probe, err = e.call("b", Request{Op: "probe"})
						}
					}
				}
				if failure != 0 {
					if err == nil {
						t.Fatalf("accepted failure at frame %d", failure)
					}
					continue
				}
				must(t, err)
				want := 1500 * time.Millisecond
				if pipeline {
					want = 250 * time.Millisecond
				}
				if time.Since(start) != want || probe.Digest != "ok" || j.Bytes["readback-disk-final"] != 123 || len(dst.replies) != 0 {
					t.Fatal(pipeline, time.Since(start), probe, j.Bytes)
				}
				t.Logf("pipeline=%t, 250 ms RTT, empty final streams through probe: %s", pipeline, want)
			}
		}
	})
}

func TestWANRejectsStagingAndRemoteSource(t *testing.T) {
	if (Policy{StageStopped: true, WANPipeline: true}).validate() == nil {
		t.Fatal("accepted staged restore")
	}
	c, m := fixture(t)
	c.cfg.Migration.WANPipeline = true
	c.cfg.Node = "b"
	if startMove(t, c, false) == nil || len(m.events) != 0 {
		t.Fatal(m.events)
	}
}

func TestWANLiveVerification(t *testing.T) {
	for failure := 0; failure <= 4; failure++ {
		src, dst := &wanWire{}, &wanWire{failure: failure}
		j := &Job{Bytes: map[string]int64{}, Timings: map[string]int64{}}
		e := &cluster{source: "a", target: "b", spec: sample().Workloads["shop"], clients: map[string]*client{"a": src.client(), "b": dst.client()}, pipeline: &wanBatch{job: j}}
		_, err := j.transfer(e, "disk", 1, false)
		must(t, err)
		_, err = j.transfer(e, "memory", 1, false)
		if failure != 0 {
			if err == nil {
				t.Fatalf("accepted live failure at frame %d", failure)
			}
			continue
		}
		must(t, err)
		if len(e.pipeline.pending) != 0 || len(dst.replies) != 0 || j.Bytes["readback-disk-1"] != 123 || j.Timings["readback-disk-1"] != 4 {
			t.Fatal(j)
		}
	}
}

func TestWANCompressionNegotiation(t *testing.T) {
	h := hello{CompressLiveMemory: true, CompressFinalMemory: true}
	if h.compressImages(Request{}) || !h.compressImages(Request{Round: 1}) || !h.compressImages(Request{Round: 2, Final: true}) {
		t.Fatal("wrong compression boundary")
	}
	j := Job{Bytes: map[string]int64{}, Policy: &Policy{CompressFinalMemory: true, WANPipeline: true}}
	j.recordTransfer("memory-1", "memory", &stats{Bytes: 4096, saved: 3072}, true)
	if j.Bytes["memory-1-wire"] != 1024 {
		t.Fatal(j.Bytes)
	}
}

func TestWANReopenBeforeCleanup(t *testing.T) {
	for _, failure := range []string{"", "a.activate", "b.discard", "a.release"} {
		t.Run("failure="+failure, func(t *testing.T) {
			c, m := fixture(t)
			j, err := c.plan("shop", "b", false)
			must(t, err)
			p := Policy{WANPipeline: true}.defaults()
			j.Policy = &p
			j.Downtime = &Downtime{Started: time.Now()}
			c.state.Active = &j
			m.held = true
			m.failAfter = failure
			must(t, c.checkpoint("stopping"))
			reason := errors.New("journal exceeded budget")
			if !errors.Is(c.rejectFreeze(m, "stopping", reason), reason) {
				t.Fatal("lost admission error")
			}
			if m.held || m.events[0] != "a.activate" {
				t.Fatal(m.events)
			}
			must(t, c.load())
			if failure != "" {
				if c.state.Active == nil || c.state.Active.Phase != "unholding" {
					t.Fatal(c.state)
				}
				m.failAfter = ""
				must(t, c.recover())
			}
			if c.state.Active != nil || c.state.Last.Phase != "rolled-back" || c.state.Owners["shop"] != j.From {
				t.Fatal(c.state)
			}
			for _, op := range m.events {
				if op == "a.stop" || op == "a.resume" || op == "b.restore" || op == "b.activate" {
					t.Fatal(m.events)
				}
			}
		})
	}
}
