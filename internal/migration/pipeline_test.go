package migration

import (
	"errors"
	"slices"
	"testing"
	"testing/synctest"
	"time"
)

type timedMember struct {
	*model
	name     string
	diskDone int
	fail     bool
}

func (e *timedMember) copy(r Request) (stats, error) {
	if !r.Final {
		return e.model.copy(r)
	}
	var elapsed time.Duration
	switch r.Layer {
	case "disk":
		if e.name != "writer" || r.Mount != e.diskDone {
			return stats{}, errors.New("mount order changed")
		}
		elapsed = 55 * time.Millisecond
		time.Sleep(elapsed)
		e.diskDone++
		if e.fail {
			return stats{}, errors.New("bad disk")
		}
		return stats{Bytes: 5, ReadbackBytes: 5, ReadbackMS: 3, Elapsed: elapsed}, nil
	case "memory":
		if e.name == "writer" {
			if e.diskDone != 2 {
				return stats{}, errors.New("memory raced unverified disk")
			}
			elapsed = 10 * time.Millisecond
		} else {
			elapsed = 95 * time.Millisecond
		}
		time.Sleep(elapsed)
	}
	return stats{Bytes: 42, Elapsed: elapsed}, nil
}

func TestProjectFinalPipeline(t *testing.T) {
	for _, fail := range []bool{false, true} {
		synctest.Test(t, func(t *testing.T) {
			c, m := projectFixture(t)
			c.connect = func(j Job) (endpoints, error) {
				return connectProject(c.cfg.Workloads[j.Name].project, func(s member) (endpoints, error) {
					return &timedMember{model: m[s.name], name: s.name, fail: fail}, nil
				})
			}
			err := startMove(t, c, false)
			if fail {
				if err == nil {
					t.Fatal("failed member allowed global restore")
				}
				for _, s := range m {
					if slices.Contains(s.events, "b.restore") || slices.Contains(s.events, "b.resume-target") {
						t.Fatal(s.events)
					}
				}
				must(t, c.load())
				must(t, c.recover())
				return
			}
			must(t, err)
			j := c.state.Last
			// Two mounts followed by 10 ms of memory run concurrently with
			// the 95 ms diskless service. The prior barrier took 205 ms.
			if j.Timings["transfer-final"] != 120 || j.Timings["transfer-disk-final"] != 110 || j.Timings["transfer-memory-final"] != 95 ||
				j.Timings["readback-disk-final"] != 6 || j.Bytes["readback-disk-final"] != 10 || j.Bytes["memory-final"] != 84 {
				t.Fatal(j.Timings, j.Bytes)
			}
		})
	}
}

func TestSingleEraFinalRejectsMissingPreparedDevice(t *testing.T) {
	n := &node{w: Workload{Volume: &Volume{Target: "/data", SizeMiB: 4}}, disk: diskCopy{selective: true}}
	err := n.stream(Request{Op: "receive", Layer: "disk", Round: 2, Final: true}, nil, nil)
	if err == nil || err.Error() != "missing prepared device" {
		t.Fatal(err)
	}
}

func TestFinalDirtySnapshotsParallelOnlyAfterStop(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		v := &Volume{Target: "/data", SizeMiB: 4}
		n := &node{w: Workload{Volume: v}, more: []*node{{w: Workload{Volume: v}}}}
		var calls [2]int
		track := func(d *node) error {
			time.Sleep(50 * time.Millisecond)
			if d == n {
				calls[0]++
			} else {
				calls[1]++
			}
			return nil
		}
		at := time.Now()
		must(t, n.trackDisks(Request{Layer: "disk", Mount: 0}, track))
		if calls != [2]int{1, 0} {
			t.Fatal("live tracker changed another mount")
		}
		must(t, n.trackDisks(Request{Layer: "disk", Final: true}, track))
		must(t, n.trackDisks(Request{Layer: "disk", Final: true, Mount: 1}, track))
		if time.Since(at) != 100*time.Millisecond || calls != [2]int{2, 1} {
			t.Fatal(calls, time.Since(at))
		}
	})
}
