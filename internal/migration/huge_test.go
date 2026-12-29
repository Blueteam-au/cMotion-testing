package migration

import (
	"errors"
	"maps"
	"slices"
	"strings"
	"syscall"
	"testing"
	"testing/synctest"
	"time"
)

func TestRegionSelection(t *testing.T) {
	const mapping = "400000000-800000000 rw-p 00000000 00:00 0 \nSize: 16777216 kB\nRss: 16777216 kB\nAnonymous: 16777216 kB\nAnonHugePages: 1024 kB\nVmFlags: rd wr ac hg \n"
	region, err := selectRegion(strings.NewReader("1000-2000 r-xp 00000000 00:01 256 /file\n"+mapping), 16384)
	must(t, err)
	if region.base != 1<<34 || region.hugeKiB != 1024 {
		t.Fatal(region)
	}
	for _, change := range [][2]string{
		{"rw-p", "rw-s"}, {"00:00 0 ", "00:00 0 /file"}, {" hg ", " "}, {" hg ", " hg nh "}, {" hg ", " hg lo "},
		{"Rss: 16777216", "Rss: 1"}, {"Anonymous: 16777216", "Anonymous: 8192"}, {"AnonHugePages: 1024", "AnonHugePages: -1"},
		{"400000000-800000000", "400001000-800001000"}, {"400000000", "400200000"}, {"kB", "MB"},
		{mapping, mapping + mapping}, {mapping, ""},
	} {
		if _, err := selectRegion(strings.NewReader(strings.ReplaceAll(mapping, change[0], change[1])), 16384); err == nil {
			t.Fatal("accepted region", change)
		}
	}
}

func TestBoundedCollapse(t *testing.T) {
	var lengths []uint64
	start := uint64(2 * mib)
	must(t, collapseWindows(start, 70*mib, func(address, size uint64) error {
		if address != start+uint64(len(lengths))*32*mib {
			t.Fatal(address)
		}
		lengths = append(lengths, size)
		return nil
	}))
	if !slices.Equal(lengths, []uint64{32 * mib, 32 * mib, 6 * mib}) {
		t.Fatal(lengths)
	}
	failure := errors.New("no memory")
	calls := 0
	if err := collapseWindows(start, 70*mib, func(uint64, uint64) error {
		calls++
		return failure
	}); !errors.Is(err, failure) || calls != 1 {
		t.Fatal(err, calls)
	}
}

func TestPromotionRechecksAndBoundsRetries(t *testing.T) {
	for _, test := range []struct {
		name    string
		failure error
		calls   int
		backing int64
	}{
		{"recovers", syscall.ENOMEM, 3, 64 * 1024},
		{"exhausted", syscall.ENOMEM, 3, 30 * 1024},
		{"temporary", syscall.EAGAIN, 3, 64 * 1024},
		{"permission", syscall.EPERM, 1, 30 * 1024},
		{"charge", syscall.EBUSY, 1, 30 * 1024},
		{"remapped", syscall.ENOMEM, 1, 0},
		{"capacity", syscall.ENOMEM, 1, 30 * 1024},
		{"deadline", syscall.ENOMEM, 1, 30 * 1024},
	} {
		t.Run(test.name, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				start := time.Now()
				before := hugeRegion{base: 2 * mib}
				observed := before
				trace := HugePageTrace{RegionMiB: 64}
				var calls int
				check := func() error {
					if calls > 0 && test.name == "capacity" {
						return errors.New("lost headroom")
					}
					return nil
				}
				err := trace.promote(start, before, func() (hugeRegion, error) { return observed, nil }, check,
					func(addr, length uint64) error {
						calls++
						if length != 32*mib || calls < 3 && addr != before.base {
							t.Fatal("retried a different window")
						}
						observed.hugeKiB = 30 * 1024
						switch test.name {
						case "remapped":
							observed.base += 2 * mib
						case "deadline":
							time.Sleep(time.Minute)
						case "recovers", "temporary":
							if calls > 1 {
								observed.hugeKiB = int64(addr-before.base+length) / 1024
								return nil
							}
						}
						return test.failure
					})
				if (err == nil) != (test.backing == 64*1024) || calls != test.calls || trace.AfterKiB != test.backing {
					t.Fatal(err, calls, trace)
				}
				if test.name == "exhausted" && (!errors.Is(err, syscall.ENOMEM) || trace.Retries != 2) {
					t.Fatal("lost original allocation error or retry count", err, trace)
				}
			})
		})
	}
}

func TestHugePagePolicy(t *testing.T) {
	cfg, err := testProject(projectModel)
	must(t, err)
	before := cfg.fingerprint("shop")
	for key, size := range map[string]int{"shop": 64, "shop.api": 129, "shop.unknown": 32, "shop.writer": 0, "shop.writer.extra": 2, "other": 2} {
		cfg.Migration.HugePageMiB = map[string]int{key: size}
		if cfg.validate() == nil {
			t.Fatal(key, size)
		}
	}
	cfg.Migration.HugePageMiB = map[string]int{"shop.writer": 128}
	must(t, cfg.validate())
	if before != cfg.fingerprint("shop") {
		t.Fatal("policy changed workload identity")
	}
	if len(cfg.Migration.forWorkload("other").HugePageMiB) != 0 || !maps.Equal(cfg.Migration.forWorkload("shop").HugePageMiB, cfg.Migration.HugePageMiB) {
		t.Fatal("incorrect scope")
	}
	n := &node{source: true, reserved: true, hugeMiB: 128}
	if _, err := n.hugePages(64, true); err == nil {
		t.Fatal("ignored worker policy")
	}
	n.round = 1
	if _, err := n.hugePages(128, true); err == nil {
		t.Fatal("prepared pages after start of pre-copy")
	}
}

func TestHugePageFailureLeavesIngressOpen(t *testing.T) {
	c, m := fixture(t)
	c.cfg.Migration.HugePageMiB = map[string]int{"shop": 64}
	m.fail = "a.prepare-pages"
	if err := startMove(t, c, false); err == nil {
		t.Fatal("ignored preparation failure")
	}
	must(t, c.load())
	must(t, c.recover())
	if m.held || m.owner != "a" || slices.Contains(m.events, "a.hold") || slices.Contains(m.events, "a.predump") {
		t.Fatal(m.events)
	}
}
