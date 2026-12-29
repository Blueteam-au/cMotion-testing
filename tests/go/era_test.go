package migration

import (
	"bytes"
	"os"
	"reflect"
	"testing"
)

func TestChangedExtents(t *testing.T) {
	for _, tc := range []struct {
		source   string
		expected blockMap
	}{
		{"<blocks/>", blockMap{0, 0, 0, 0}},
		{`<blocks><range begin="0" end="2"/><block block="3"/></blocks>`, blockMap{1, 1, 0, 1}},
		{`<blocks><range begin="1" end="2"/></blocks>`, blockMap{0, 1, 0, 0}},
		{`<blocks><range begin="0" end="4"/></blocks>`, blockMap{1, 1, 1, 1}},
	} {
		result, err := changedBlocks(tc.source, make(blockMap, 4))
		must(t, err)
		if !reflect.DeepEqual(result, tc.expected) {
			t.Fatal(result)
		}
	}
	for _, bad := range []string{
		"", "<blocks>", "<blocks/><blocks/>", "<blocks><new/></blocks>",
		`<blocks><range begin="4" end="1"/></blocks>`,
		`<blocks><range begin="0" end="5"/></blocks>`,
		`<blocks><range begin="0" begin="1"/></blocks>`,
		`<blocks><block block="-1"/></blocks>`,
		`<blocks><block block="4"/></blocks>`,
		`<blocks><block n="0"/></blocks>`,
		`<blocks><block block="a"/></blocks>`,
		`<blocks><block block="0"><block block="1"/></block></blocks>`,
	} {
		if _, err := changedBlocks(bad, make(blockMap, 4)); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}
func TestTrackedBlocks(t *testing.T) {
	for _, mode := range []string{"ok", "missed", "missing", "tamper"} {
		t.Run(mode, func(t *testing.T) {
			a, b := diskPair(t)
			a.selective, b.selective = mode != "missed", mode != "missed"
			var buf bytes.Buffer
			must(t, a.send(false, &buf))
			must(t, b.receive(false, reader(buf.Bytes())))
			a.dirty = blockMap{0, 0, 1, 1}
			f, err := os.OpenFile(a.path, os.O_WRONLY, 0)
			must(t, err)
			_, err = f.WriteAt(make([]byte, mib), 2*mib)
			must(t, err)
			_, err = f.WriteAt([]byte("new"), 4*mib-3)
			must(t, err)
			must(t, f.Close())
			switch mode {
			case "missing":
				a.dirty = nil
			case "missed":
				a.dirty[2] = 0
			case "tamper":
				must(t, os.Rename(b.path, b.path+".old"))
				must(t, os.WriteFile(b.path, make([]byte, b.size), 0600))
			}
			buf.Reset()
			err = a.send(true, &buf)
			if mode == "missed" || mode == "missing" {
				if err == nil {
					t.Fatal("tracker fault not detected")
				}
				return
			}
			must(t, err)
			if buf.Len() < 2*mib || buf.Len() > 2*mib+1024 {
				t.Fatal(buf.Len())
			}
			err = b.receive(true, reader(buf.Bytes()))
			if mode == "tamper" {
				if err == nil {
					t.Fatal("replaced volume accepted")
				}
				return
			}
			must(t, err)
			if !bytes.Equal(content(t, a.path), content(t, b.path)) {
				t.Fatal("tracked disk differs")
			}
		})
	}
}

func TestPagingState(t *testing.T) {
	state := "LoadState=loaded\nResult=success\nActiveState=active\nSubState="
	for _, tc := range []struct{ input, want string }{
		{state + "running", "running"}, {state + "exited", "complete"},
		{"LoadState=not-found\n", "absent"},
	} {
		got, err := pagingResult(tc.input)
		must(t, err)
		if got != tc.want {
			t.Fatal(got)
		}
	}
	for _, bad := range []string{"", state + "dead", state + "exited\nResult=failed", "ActiveState=active"} {
		if _, err := pagingResult(bad); err == nil {
			t.Fatal("unknown paging result")
		}
	}
}

func TestVerifyCatchesMissFromEarlierLiveRound(t *testing.T) {
	a, b := diskPair(t)
	a.tracked = true
	b.tracked = true
	for round := 0; round < 3; round++ {
		var out bytes.Buffer
		if round == 1 {
			f, err := os.OpenFile(a.path, os.O_WRONLY, 0)
			must(t, err)
			_, err = f.WriteAt([]byte("update"), eraBlockBytes+7)
			must(t, err)
			must(t, f.Close())
		}
		if round > 0 {
			a.dirty = make(blockMap, len(a.sums))
		}
		err := a.send(round == 2, &out)
		if round == 2 {
			if err == nil {
				t.Fatal("final audit failed to compare against baseline")
			}
			return
		}
		must(t, err)
		if round == 1 && (out.Len() < eraBlockBytes || out.Len() > eraBlockBytes+1024) {
			t.Fatal(out.Len())
		}
		must(t, b.receive(false, reader(out.Bytes())))
	}
}

func FuzzChangedBlocks(f *testing.F) {
	for _, s := range []string{
		`<blocks/>`, `<blocks><block block="0"/></blocks>`,
		`<blocks><range begin="0" end="16"/></blocks>`,
		`<blocks><block block="0"/><range end="7" begin="3"/></blocks>`,
		`<blocks><range begin="4" end="7"/><block block="99"/></blocks>`,
		"<blocks>\n  <block block=\"5\"/>\n  <range begin=\"8\" end=\"14\"/>\n</blocks>",
	} {
		f.Add(s)
	}
	f.Fuzz(func(t *testing.T, s string) {
		got, err := changedBlocks(s, bytes.Repeat([]byte{1}, 16))
		want, refErr := changedBlocksXML(s, make(blockMap, 16))
		if (err == nil) != (refErr == nil) || !bytes.Equal(got, want) {
			t.Fatalf("mismatch for %q: %v, %v", s, err, refErr)
		}
	})
}

func TestChangedBlocksReplacesPriorReport(t *testing.T) {
	dirty := make(blockMap, 4)
	for _, tc := range []struct {
		xml  string
		want blockMap
	}{
		{`<blocks><range begin="0" end="4"/></blocks>`, blockMap{1, 1, 1, 1}},
		{`<blocks><block block="1"/></blocks>`, blockMap{0, 1, 0, 0}},
		{`<blocks><block block="2"/><range end="1" begin="0"/></blocks>`, blockMap{1, 0, 1, 0}},
		{`<blocks/>`, blockMap{0, 0, 0, 0}},
	} {
		got, err := changedBlocks(tc.xml, dirty)
		must(t, err)
		if !bytes.Equal(got, tc.want) {
			t.Fatalf("%s: %v", tc.xml, got)
		}
	}
	got, err := changedBlocks(`<blocks><block block="1"/><unknown/></blocks>`, dirty)
	if err == nil || got != nil {
		t.Fatal("returned partial report")
	}
}

func TestRollingEpochWaitsForSyncAndCompletedScan(t *testing.T) {
	n := &node{epoch: 10}
	failed := func() error { return os.ErrInvalid }
	if n.stageEpoch(12, false, failed) == nil || n.epoch != 10 || n.nextEpoch != 0 {
		t.Fatal("advanced an unsynced epoch")
	}
	must(t, n.stageEpoch(12, true, failed))
	if n.nextEpoch != 0 {
		t.Fatal("advanced after unmount")
	}
	synced := 0
	must(t, n.stageEpoch(12, false, func() error { synced++; return nil }))
	if synced != 1 || n.epoch != 10 || n.nextEpoch != 12 {
		t.Fatal("lost overlap before a successful send")
	}
	n.finishEpoch(os.ErrInvalid)
	if n.epoch != 10 || n.nextEpoch != 0 {
		t.Fatal("committed failed pass")
	}
	must(t, n.stageEpoch(12, false, func() error { synced++; return nil }))
	n.finishEpoch(nil)
	if n.epoch != 12 || n.nextEpoch != 0 || synced != 2 {
		t.Fatal("did not advance after success")
	}
	if n.stageEpoch(11, false, func() error { return nil }) == nil {
		t.Fatal("accepted counter rollback")
	}
}

func TestVerifyRollingSnapshotAfterRepeatedWrites(t *testing.T) {
	for _, missed := range []bool{false, true} {
		src, dst := diskPair(t)
		src.tracked, dst.tracked = true, true
		for i := 0; i < 5; i++ {
			final := i == 4
			if i > 0 {
				src.dirty = make(blockMap, len(src.sums))
			}
			if i == 1 || i == 2 {
				f, err := os.OpenFile(src.path, os.O_WRONLY, 0)
				must(t, err)
				_, err = f.WriteAt([]byte{byte(i)}, eraBlockBytes+20)
				must(t, err)
				must(t, f.Close())
				if !missed || i == 1 {
					src.dirty[1] = 1
				}
			}
			var out bytes.Buffer
			err := src.send(final, &out)
			if final && missed {
				if err == nil {
					t.Fatal("missed repeated write was hidden by an earlier snapshot")
				}
				continue
			}
			must(t, err)
			must(t, dst.receive(final, reader(out.Bytes())))
			if !bytes.Equal(content(t, src.path), content(t, dst.path)) {
				t.Fatal("lost update", i)
			}
		}
	}
}
