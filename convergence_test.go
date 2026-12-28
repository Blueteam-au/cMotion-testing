package main

import (
	"bytes"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

type measured struct {
	*model
	memory, disk []stats
}

func (e *measured) copy(r Request) (stats, error) {
	s, err := e.model.copy(r)
	if r.Final || err != nil {
		return s, err
	}
	if r.Layer == "disk" {
		return e.disk[min(r.Round, len(e.disk)-1)], nil
	}
	return e.memory[min(r.Round, len(e.memory)-1)], nil
}
func duration(ms int64) stats {
	d := time.Duration(ms) * time.Millisecond
	return stats{Bytes: ms * 1024, Elapsed: d, Payload: d}
}
func TestAdaptiveCutover(t *testing.T) {
	for _, tc := range []struct {
		name         string
		memory, disk []stats
		policy       Policy
		decision     string
		rounds       int
	}{
		{"fast", []stats{duration(3000), duration(70)}, []stats{duration(800), duration(25)}, Policy{}, "cutover", 2},
		{"shrinking", []stats{duration(3000), duration(1100), duration(540), duration(140), duration(64)}, []stats{duration(800), duration(50)}, Policy{}, "cutover", 5},
		{"disk-dominates", []stats{duration(1000), duration(10)}, []stats{duration(1200), duration(600), duration(300), duration(75)}, Policy{}, "cutover", 4},
		{"no-progress", []stats{duration(3000), duration(900)}, []stats{duration(800), duration(30)}, Policy{}, "stalled", 5},
		{"growing", []stats{duration(1000), duration(400), duration(650), duration(800), duration(900)}, []stats{duration(60)}, Policy{}, "stalled", 5},
		{"slow-scans", []stats{duration(1000), duration(20)}, []stats{{Elapsed: 3 * time.Second}}, Policy{}, "stalled", 5},
		{"cap", []stats{duration(1000), duration(500), duration(300)}, []stats{duration(100)}, Policy{MaxRounds: 3}, "round-limit", 3},
		{"tighter", []stats{duration(200), duration(90), duration(35)}, []stats{duration(10)}, Policy{TargetDeltaMS: 50}, "cutover", 3},
	} {
		t.Run(tc.name, func(t *testing.T) {
			c, m := fixture(t)
			e := &measured{m, tc.memory, tc.disk}
			c.cfg.Migration = tc.policy
			if tc.policy.TargetDeltaMS == 0 {
				c.cfg.Migration.TargetDeltaMS = 150
			}
			c.connect = func(Job) (endpoints, error) { return e, nil }
			err := startMove(t, c, false)
			must(t, c.load())
			if tc.decision == "cutover" {
				must(t, err)
				if m.owner != "b" || m.route != "b" {
					t.Fatal(m.events)
				}
			} else {
				if err == nil || !strings.Contains(err.Error(), tc.decision) || c.state.Active.Phase != "preparing" {
					t.Fatal(err)
				}
				must(t, c.recover())
				if m.owner != "a" || m.route != "a" || m.held {
					t.Fatal(m.events)
				}
				for _, event := range m.events {
					if event == "a.hold" || event == "a.stop" || event == "b.restore" {
						t.Fatal("disrupted service on failed pre-copy", event)
					}
				}
			}
			must(t, c.load())
			r := c.state.Last.Rounds
			if len(r) != tc.rounds || r[len(r)-1].Decision != tc.decision {
				t.Fatal(r)
			}
			if strings.Count(strings.Join(m.events, " "), "disk.false") != tc.rounds {
				t.Fatal(m.events)
			}
		})
	}
}
func TestProbeTimeAndBuffering(t *testing.T) {
	p := Policy{}.defaults()
	base := p.sample(nil, duration(1000), stats{}, 0)
	s := p.sample([]Sample{base}, stats{Bytes: 600 * 1024, Elapsed: time.Millisecond}, stats{}, 0)
	if s.DeltaMS != 600 || s.Decision != "continue" {
		t.Fatal(s)
	}
	s = p.sample([]Sample{base}, duration(1), stats{}, 121*time.Second)
	if s.Decision != "timeout" {
		t.Fatal(s)
	}
	for _, bad := range []Policy{{MaxRounds: 1}, {MaxRounds: 17}, {MaxSeconds: -1}, {MaxPauseMS: 1700}, {TargetDeltaMS: -5}, {OverheadMS: -1}} {
		if bad.validate() == nil {
			t.Fatal("accepted", bad)
		}
	}
}
func TestAdaptiveImageTree(t *testing.T) {
	for _, rounds := range []int{2, 3, 7, maxLiveRounds} {
		n := &node{reserved: true, slot: t.TempDir(), h: hello{Source: Owner{Node: "a"}}, w: Workload{MemoryMiB: 64}}
		for i := 0; i <= rounds; i++ {
			r := Request{Layer: "memory", Round: i, Op: "receive", Final: i == rounds}
			n.admitted = r.Final
			var stream bytes.Buffer
			must(t, sendFile(&stream, packet{File: "inventory.img", Length: 1}, bytes.NewReader([]byte{byte(i)})))
			must(t, writeLine(&stream, packet{End: true}))
			must(t, n.stream(r, reader(stream.Bytes()), nil))
		}
		dir := filepath.Join(n.slot, "fin")
		for i := rounds; i >= 0; i-- {
			if got := content(t, filepath.Join(dir, "inventory.img")); len(got) != 1 || got[0] != byte(i) {
				t.Fatal(got, i)
			}
			dir = filepath.Join(dir, "parent")
		}
		if _, err := os.Stat(dir); !os.IsNotExist(err) || !n.memoryReady {
			t.Fatal("unexpected parent or incomplete chain")
		}
	}
}
func TestMultipleLiveVolumeDeltas(t *testing.T) {
	a, b := diskPair(t)
	for i := 0; i < 6; i++ {
		f, err := os.OpenFile(a.path, os.O_WRONLY, 0)
		must(t, err)
		_, err = f.WriteAt([]byte{byte(i)}, int64((i%4)*mib+1))
		must(t, err)
		must(t, f.Close())
		var wire bytes.Buffer
		must(t, a.send(i == 5, &wire))
		must(t, b.receive(i == 5, reader(wire.Bytes())))
		if !bytes.Equal(content(t, a.path), content(t, b.path)) {
			t.Fatalf("disk mismatch after pass %d", i)
		}
	}
}
