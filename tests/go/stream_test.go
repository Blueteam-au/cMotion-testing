package migration

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"testing"
)

func must(t testing.TB, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func content(t *testing.T, path string) []byte {
	t.Helper()
	b, err := os.ReadFile(path)
	must(t, err)
	return b
}
func reader(b []byte) *bufio.Reader { return bufio.NewReaderSize(bytes.NewReader(b), maxMessage) }
func diskPair(t *testing.T) (*diskCopy, *diskCopy) {
	t.Helper()
	temp := t.TempDir()
	a, b := &diskCopy{path: filepath.Join(temp, "a"), size: 4 * mib}, &diskCopy{path: filepath.Join(temp, "b"), size: 4 * mib}
	must(t, os.WriteFile(a.path, bytes.Repeat([]byte{7}, int(a.size)), 0600))
	must(t, os.WriteFile(b.path, make([]byte, b.size), 0600))
	return a, b
}
func TestVolumePasses(t *testing.T) {
	a, b := diskPair(t)
	for _, final := range []bool{false, true} {
		if final {
			f, err := os.OpenFile(a.path, os.O_WRONLY, 0)
			must(t, err)
			_, err = f.WriteAt(make([]byte, mib), mib)
			must(t, err)
			_, err = f.WriteAt([]byte("end"), 4*mib-3)
			must(t, err)
			must(t, f.Close())
		}
		var stream, received bytes.Buffer
		must(t, a.send(final, &stream))
		stats, err := relay(reader(stream.Bytes()), &received, a.size)
		must(t, err)
		if !final && stats.Bytes != 4*mib || final && stats.Bytes != 2*mib {
			t.Fatalf("wrong transfer size %+v", stats)
		}
		must(t, b.receive(final, reader(received.Bytes())))
		if sha256.Sum256(content(t, a.path)) != sha256.Sum256(content(t, b.path)) {
			t.Fatal("volume differs")
		}
	}
}
func TestInvalidTransfers(t *testing.T) {
	for _, kind := range []string{"truncate", "corrupt", "outside", "alterBase", "staleManifest", "noBase", "partialBase"} {
		t.Run(kind, func(t *testing.T) {
			a, b := diskPair(t)
			var buf bytes.Buffer
			must(t, a.send(false, &buf))
			final := false
			switch kind {
			case "truncate":
				buf.Truncate(buf.Len() - 1000)
			case "corrupt":
				buf.Bytes()[mib] ^= 1
			case "outside":
				buf.Reset()
				must(t, writeLine(&buf, packet{Offset: b.size, Length: mib}))
			case "alterBase":
				must(t, b.receive(false, reader(buf.Bytes())))
				f, err := os.OpenFile(b.path, os.O_WRONLY, 0)
				must(t, err)
				_, err = f.Write([]byte("damaged"))
				must(t, err)
				must(t, f.Close())
				final = true
				buf.Reset()
				must(t, a.send(true, &buf))
			case "staleManifest":
				must(t, b.receive(false, reader(buf.Bytes())))
				final = true
				buf.Reset()
				must(t, sendFile(&buf, packet{Length: mib}, bytes.NewReader(make([]byte, mib)), nil))
				must(t, writeLine(&buf, packet{End: true, Root: a.root()}))
			case "noBase":
				final = true
			case "partialBase":
				buf.Reset()
				must(t, writeLine(&buf, packet{End: true, Root: a.root()}))
			}
			if b.receive(final, reader(buf.Bytes())) == nil {
				t.Fatal("invalid disk accepted")
			}
		})
	}
}
func TestMemoryStream(t *testing.T) {
	a, b := t.TempDir(), t.TempDir()
	for _, n := range []string{"inventory.img", "pages-1.img", "descriptors.json", "dump.log"} {
		must(t, os.WriteFile(filepath.Join(a, n), []byte(n), 0600))
	}
	must(t, os.Symlink("../pre0", filepath.Join(a, "parent")))
	var wire bytes.Buffer
	must(t, sendImages(a, &wire))
	must(t, recvImages(b, reader(wire.Bytes()), 1024))
	if string(content(t, filepath.Join(b, "inventory.img"))) != "inventory.img" {
		t.Fatal("missing image")
	}
	names, err := os.ReadDir(b)
	must(t, err)
	if len(names) != 3 {
		t.Fatal(names)
	}
	if recvImages(b, reader(wire.Bytes()), 1024) == nil {
		t.Fatal("overwrote existing image")
	}
	if recvImages(t.TempDir(), reader(wire.Bytes()), 1) == nil {
		t.Fatal("ignored memory budget")
	}
	for _, name := range []string{"parent", ".", "../file", "/absolute", "dir/next", ""} {
		wire.Reset()
		must(t, sendFile(&wire, packet{File: "inventory.img", Length: 1}, bytes.NewReader([]byte{1}), nil))
		must(t, sendFile(&wire, packet{File: name}, bytes.NewReader(nil), nil))
		must(t, writeLine(&wire, packet{End: true}))
		if recvImages(t.TempDir(), reader(wire.Bytes()), 1024) == nil {
			t.Errorf("accepted %q", name)
		}
	}
}
func TestLimit(t *testing.T) {
	var wire bytes.Buffer
	must(t, writeLine(&wire, packet{Length: 1024}))
	if _, err := relay(reader(wire.Bytes()), io.Discard, 100); err == nil {
		t.Fatal("relay did not limit transfer")
	}
}

func TestRelayPreservesMixedBoundaries(t *testing.T) {
	var wire, got bytes.Buffer
	var total int64
	for i, size := range []int64{0, 1, eraBlockBytes - 1, eraBlockBytes, eraBlockBytes + 1, mib} {
		p := packet{File: fmt.Sprintf("file%d", i), Length: size}
		must(t, sendFile(&wire, p, bytes.NewReader(bytes.Repeat([]byte{byte(i)}, int(size))), nil))
		total += size
	}
	must(t, writeLine(&wire, packet{End: true}))
	s, err := relay(reader(wire.Bytes()), &got, total)
	must(t, err)
	if s.Bytes != total || s.Files != 6 || !bytes.Equal(got.Bytes(), wire.Bytes()) {
		t.Fatal("relay changed frame content or length")
	}
	for _, cut := range []int{10, 100, eraBlockBytes, eraBlockBytes * 4, wire.Len() - 1} {
		if _, err := relay(reader(wire.Bytes()[:cut]), io.Discard, total); err == nil {
			t.Fatalf("accepted truncation at %d", cut)
		}
	}
}

func TestCorruptDiskBlockNeverReachesDevice(t *testing.T) {
	for _, skip := range []bool{false, true} {
		a, b := diskPair(t)
		a.tracked, b.tracked, b.skipReadback = true, true, skip
		var wire bytes.Buffer
		must(t, a.send(false, &wire))
		wire.Bytes()[eraBlockBytes/2] ^= 1
		if err := b.receive(false, reader(wire.Bytes())); err == nil {
			t.Fatal("accepted corrupt block")
		}
		if !bytes.Equal(content(t, b.path), make([]byte, b.size)) {
			t.Fatal("corrupt block written before checksum verification")
		}
	}
}

func BenchmarkDiskStream(b *testing.B) {
	src := diskCopy{path: filepath.Join(b.TempDir(), "source"), size: 32 * mib, tracked: true}
	if err := os.WriteFile(src.path, bytes.Repeat([]byte{42}, int(src.size)), 0600); err != nil {
		b.Fatal(err)
	}
	var wire bytes.Buffer
	if err := src.send(false, &wire); err != nil {
		b.Fatal(err)
	}
	// Replay the identical verified baseline for both policies. This isolates
	// receiver work on a warm filesystem from the network and sender.
	for _, mode := range []string{"readback", "stream"} {
		b.Run(mode, func(b *testing.B) {
			dst := filepath.Join(b.TempDir(), "target")
			if err := os.WriteFile(dst, make([]byte, src.size), 0600); err != nil {
				b.Fatal(err)
			}
			b.ReportAllocs()
			b.SetBytes(src.size)
			var reread int64
			for b.Loop() {
				receiver := diskCopy{path: dst, size: src.size, tracked: true, skipReadback: mode == "stream"}
				if err := receiver.receive(false, reader(wire.Bytes())); err != nil {
					b.Fatal(err)
				}
				reread += receiver.readbackTime.Nanoseconds()
			}
			b.ReportMetric(float64(reread)/float64(b.N)/1e6, "readback-ms/op")
		})
	}
}

func TestSparseBaselineAndClearedBlock(t *testing.T) {
	a, b := diskPair(t)
	must(t, os.WriteFile(a.path, make([]byte, a.size), 0600))
	f, err := os.OpenFile(a.path, os.O_RDWR, 0)
	must(t, err)
	defer f.Close()
	for i, data := range [][]byte{{1}, {0}} {
		_, err := f.WriteAt(data, 2*mib+17)
		must(t, err)
		var stream, wire bytes.Buffer
		must(t, a.send(i == 1, &stream))
		stat, err := relay(reader(stream.Bytes()), &wire, a.size)
		must(t, err)
		if stat.Bytes != mib {
			t.Fatalf("sent %d bytes instead of one changed block", stat.Bytes)
		}
		must(t, b.receive(i == 1, reader(wire.Bytes())))
		if !bytes.Equal(content(t, a.path), content(t, b.path)) {
			t.Fatal("disk mismatch")
		}
	}
}

func TestSparseBaselineCoversBoundaryAndMissingBlocks(t *testing.T) {
	file, err := os.CreateTemp(t.TempDir(), "sparse")
	must(t, err)
	defer file.Close()
	must(t, file.Truncate(8*mib))
	for _, off := range []int64{eraBlockBytes - 1, eraBlockBytes, 8*mib - 1} {
		_, err = file.WriteAt([]byte{42}, off)
		must(t, err)
	}
	must(t, file.Sync())
	d := diskCopy{size: 8 * mib, path: file.Name(), tracked: true}
	f, err := d.begin(false, os.O_RDONLY)
	must(t, err)
	defer f.Close()
	// Simulate a missing nonzero block in the middle of a large hole.
	d.sums[32] = sha256.Sum256([]byte("expected"))
	selected := d.sparseBlocks(f)
	for _, i := range []int{0, 1, 32, len(d.sums) - 1} {
		if selected != nil && selected[i] == 0 {
			t.Fatalf("skipped block %d", i)
		}
	}
}

func TestDiskReadbackPolicy(t *testing.T) {
	if (Policy{}).defaults().DiskVerification != "readback" || (Policy{DiskVerification: "off"}).validate() == nil {
		t.Fatal("unexpected default or accepted unknown mode")
	}
	for _, mode := range []string{"readback", "stream"} {
		t.Run(mode, func(t *testing.T) {
			a, b := diskPair(t)
			b.skipReadback = mode == "stream"
			for _, final := range []bool{false, true} {
				var wire bytes.Buffer
				must(t, a.send(final, &wire))
				must(t, b.receive(final, reader(wire.Bytes())))
				if b.skipReadback && (b.readbackTime != 0 || b.readbackBytes != 0) || !b.skipReadback && b.readbackBytes != b.size {
					t.Fatalf("unexpected reread bytes: %d", b.readbackBytes)
				}
				if !bytes.Equal(content(t, a.path), content(t, b.path)) {
					t.Fatal("bad staged disk")
				}
			}
			a, b = diskPair(t)
			b.skipReadback = mode == "stream"
			var wire bytes.Buffer
			must(t, a.send(false, &wire))
			raw := wire.Bytes()
			raw[len(raw)/2] ^= 1
			if err := b.receive(false, reader(raw)); err == nil {
				t.Fatal("accepted corrupt transfer")
			}
		})
	}
}

func TestStreamStillDetectsOutOfBandChanges(t *testing.T) {
	a, b := diskPair(t)
	b.skipReadback = true
	var wire bytes.Buffer
	must(t, a.send(false, &wire))
	must(t, b.receive(false, reader(wire.Bytes())))
	replacement := b.path + ".replacement"
	must(t, os.WriteFile(replacement, content(t, b.path), 0600))
	must(t, os.Rename(replacement, b.path))
	wire.Reset()
	must(t, a.send(true, &wire))
	if b.receive(true, reader(wire.Bytes())) == nil {
		t.Fatal("accepted replaced staging file")
	}
}

func TestTrackedScanSelectionAndBoundaries(t *testing.T) {
	d := diskCopy{path: filepath.Join(t.TempDir(), "disk"), size: 11 * mib, tracked: true}
	raw := make([]byte, d.size)
	for i := range raw {
		raw[i] = byte((i/eraBlockBytes + 1) % 251)
	}
	must(t, os.WriteFile(d.path, raw, 0600))
	f, err := d.begin(false, os.O_RDONLY)
	must(t, err)
	defer f.Close()
	selection := make(blockMap, len(d.sums))
	for i := range selection {
		if i != 6 && i != 7 && i != 99 {
			selection[i] = 1
		}
	}
	last, count := -1, 0
	must(t, d.scanBlocks(f, selection, func(i int, block []byte, sum [32]byte) error {
		if i <= last || selection[i] == 0 || !bytes.Equal(block, raw[i*eraBlockBytes:(i+1)*eraBlockBytes]) || sum != sha256.Sum256(block) {
			t.Fatalf("incorrect selected block %d after %d", i, last)
		}
		last, count = i, count+1
		return nil
	}))
	if count != len(selection)-3 {
		t.Fatal(count)
	}
	got := d.scanBlocks(f, nil, func(i int, _ []byte, _ [32]byte) error {
		if i == 65 {
			return io.ErrClosedPipe
		}
		return nil
	})
	if got != io.ErrClosedPipe {
		t.Fatal(got)
	}
	must(t, os.Truncate(d.path, d.size-1))
	if d.scanBlocks(f, nil, func(int, []byte, [32]byte) error { return nil }) == nil {
		t.Fatal("accepted short read")
	}
}

func BenchmarkTrackedScan(b *testing.B) {
	d := diskCopy{path: filepath.Join(b.TempDir(), "disk"), size: 128 * mib, tracked: true}
	if err := os.WriteFile(d.path, bytes.Repeat([]byte{42}, int(d.size)), 0600); err != nil {
		b.Fatal(err)
	}
	f, err := d.begin(false, os.O_RDONLY)
	if err != nil {
		b.Fatal(err)
	}
	defer f.Close()
	b.SetBytes(d.size)
	b.ReportAllocs()
	for b.Loop() {
		if err := d.scanBlocks(f, nil, func(i int, _ []byte, sum [32]byte) error { d.sums[i] = sum; return nil }); err != nil {
			b.Fatal(err)
		}
	}
}

func TestLargeManifestTracksEveryGroup(t *testing.T) {
	d := diskCopy{sums: make([][32]byte, 1025)}
	for i := range d.sums {
		d.sums[i] = sha256.Sum256([]byte{byte(i), byte(i >> 8)})
	}
	var groups []byte
	for i := 0; i < 1025; i += 256 {
		var data []byte
		for _, sum := range d.sums[i:min(i+256, 1025)] {
			data = append(data, sum[:]...)
		}
		sum := sha256.Sum256(data)
		groups = append(groups, sum[:]...)
	}
	if d.root() != fmt.Sprintf("%x", sha256.Sum256(groups)) {
		t.Fatal("manifest did not cover complete and partial groups in wire order")
	}
	for _, i := range []int{0, 255, 256, 512, 1024} {
		prior := d.root()
		d.recordBlock(i, sha256.Sum256([]byte("new block")))
		fresh := diskCopy{sums: d.sums}
		if prior == d.root() || fresh.root() != d.root() {
			t.Fatal("stale manifest at block", i)
		}
	}
}

func BenchmarkManifest64GiB(b *testing.B) {
	d := diskCopy{sums: make([][32]byte, 65536*mib/eraBlockBytes)}
	d.root()
	i := 0
	for b.Loop() {
		d.recordBlock(i, sha256.Sum256([]byte{byte(i)}))
		d.root()
		i = (i + 1) % len(d.sums)
	}
}

func sparseDisk(t testing.TB, size int64) *diskCopy {
	t.Helper()
	f, err := os.CreateTemp(t.TempDir(), "disk")
	must(t, err)
	must(t, f.Truncate(size))
	must(t, f.Close())
	return &diskCopy{path: f.Name(), size: size}
}

func TestFullReadbackSkipsEmptyDisk(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("Linux sparse scans only")
	}
	src, dst := sparseDisk(t, 8*mib), sparseDisk(t, 8*mib)
	f, err := os.Open(dst.path)
	must(t, err)
	defer f.Close()
	const seekData = 3
	if _, err := syscall.Seek(int(f.Fd()), 0, seekData); err != syscall.ENXIO {
		t.Skip("filesystem does not report the empty file as a hole")
	}
	for _, final := range []bool{false, true} {
		var wire bytes.Buffer
		must(t, src.send(final, &wire))
		must(t, dst.receive(final, reader(wire.Bytes())))
		if dst.readbackBytes != 0 {
			t.Fatalf("final=%t: read %d bytes of holes", final, dst.readbackBytes)
		}
	}
}

func TestSparseIncrementalReadback(t *testing.T) {
	for _, mode := range []string{"clear", "missing", "unreported"} {
		t.Run(mode, func(t *testing.T) {
			src, dst := sparseDisk(t, 8*mib), sparseDisk(t, 8*mib)
			write := func(d *diskCopy, offset int64) {
				f, err := os.OpenFile(d.path, os.O_WRONLY, 0)
				must(t, err)
				_, err = f.WriteAt([]byte{42}, offset)
				must(t, err)
				must(t, f.Close())
			}
			write(src, mib-1)
			var wire bytes.Buffer
			must(t, src.send(false, &wire))
			must(t, dst.receive(false, reader(wire.Bytes())))
			wire.Reset()
			switch mode {
			case "clear":
				// Turn the first block into a hole and populate a former hole.
				must(t, os.Truncate(src.path, 0))
				must(t, os.Truncate(src.path, src.size))
				write(src, src.size-1)
			case "missing":
				must(t, os.Truncate(dst.path, 0))
				must(t, os.Truncate(dst.path, dst.size))
			case "unreported":
				write(dst, 3*mib)
			}
			must(t, src.send(true, &wire))
			err := dst.receive(true, reader(wire.Bytes()))
			if mode != "clear" {
				if err == nil {
					t.Fatal("accepted corrupted staging disk")
				}
				return
			}
			must(t, err)
			if dst.readbackBytes < 3*mib || !bytes.Equal(content(t, src.path), content(t, dst.path)) {
				t.Fatal("failed to copy and verify both changed blocks")
			}
		})
	}
}

func TestSparseVerifyAuditsClearedBaseline(t *testing.T) {
	d := sparseDisk(t, 8*mib)
	d.tracked = true
	must(t, os.WriteFile(d.path, []byte{1}, 0600))
	must(t, os.Truncate(d.path, d.size))
	must(t, d.send(false, io.Discard))
	must(t, os.Truncate(d.path, 0))
	must(t, os.Truncate(d.path, d.size))
	must(t, d.send(false, io.Discard))
	d.dirty = make(blockMap, len(d.sums))
	if err := d.send(true, io.Discard); err == nil {
		t.Fatal("missed a cleared baseline block absent from the dirty set")
	}
}

func seedDisk(b *testing.B, d *diskCopy, allocated int64) {
	b.Helper()
	f, err := os.OpenFile(d.path, os.O_WRONLY, 0)
	must(b, err)
	data := bytes.Repeat([]byte{42}, mib)
	for off := int64(0); off < allocated; off += mib {
		_, err := f.Write(data)
		must(b, err)
	}
	must(b, f.Sync())
	must(b, f.Close())
}

// Exercise both windows with all blocks selected, including the smallest
// supported disk. Time the sender scan without network or receiver costs.
func BenchmarkDenseDiskScan(b *testing.B) {
	for _, mb := range []int64{64, 512} {
		for _, tracked := range []bool{false, true} {
			b.Run(fmt.Sprintf("%dMiB/tracked=%t", mb, tracked), func(b *testing.B) {
				d := sparseDisk(b, mb*mib)
				d.tracked, d.selective = tracked, tracked
				seedDisk(b, d, d.size)
				must(b, d.send(false, io.Discard))
				if tracked {
					d.dirty = bytes.Repeat([]byte{1}, len(d.sums))
				}
				b.SetBytes(d.size)
				b.ReportAllocs()
				for b.Loop() {
					must(b, d.send(true, io.Discard))
				}
			})
		}
	}
}

// BenchmarkFullDiskFinal measures an unchanged final pass including receiver
// readback. The two workers run sequentially here to measure their combined work.
func BenchmarkFullDiskFinal(b *testing.B) {
	for _, tc := range []struct {
		name            string
		size, allocated int64
	}{
		{"sparse", 1024 * mib, 32 * mib},
		{"dense", 128 * mib, 128 * mib},
	} {
		b.Run(tc.name, func(b *testing.B) {
			src, dst := sparseDisk(b, tc.size), sparseDisk(b, tc.size)
			seedDisk(b, src, tc.allocated)
			var wire bytes.Buffer
			pass := func(final bool) {
				wire.Reset()
				must(b, src.send(final, &wire))
				must(b, dst.receive(final, reader(wire.Bytes())))
			}
			pass(false)
			b.ReportAllocs()
			for b.Loop() {
				pass(true)
			}
			b.ReportMetric(float64(dst.readbackBytes)/mib, "MiB-readback/op")
		})
	}
}

// A tracked cutover often revisits only a few 64 KiB blocks.
func BenchmarkTrackedFinal(b *testing.B) {
	for _, changed := range []int{0, 1, 8, 128} {
		b.Run(fmt.Sprintf("%d-blocks", changed), func(b *testing.B) {
			d := sparseDisk(b, 4096*mib)
			d.tracked, d.selective = true, true
			f, err := d.begin(false, os.O_RDONLY)
			must(b, err)
			must(b, f.Close())
			d.root()
			d.dirty = make(blockMap, len(d.sums))
			for i := range changed {
				d.dirty[i*len(d.sums)/changed] = 1
			}
			b.ReportAllocs()
			for b.Loop() {
				must(b, d.send(true, io.Discard))
			}
		})
	}
}

func TestTrackedWindowEdges(t *testing.T) {
	d := sparseDisk(t, 16*mib)
	d.tracked = true
	f, err := d.begin(false, os.O_RDWR)
	must(t, err)
	defer f.Close()
	for i := range d.sums {
		_, err := f.WriteAt([]byte{byte(i)}, int64(i)*eraBlockBytes)
		must(t, err)
	}
	for _, count := range []int{0, 1, 63, 64, 65, 127, 128, 129} {
		selected := make(blockMap, len(d.sums))
		for i := range count {
			selected[len(selected)-1-i] = 1
		}
		seen := 0
		must(t, d.scanBlocks(f, selected, func(i int, block []byte, sum [32]byte) error {
			if i != len(selected)-count+seen || block[0] != byte(i) || sha256.Sum256(block) != sum {
				t.Fatalf("bad block %d after %d of %d", i, seen, count)
			}
			seen++
			return nil
		}))
		if seen != count {
			t.Fatalf("visited %d of %d blocks", seen, count)
		}
	}
}

// BenchmarkIdleTrackedPass includes both workers, the relay, and receiver sync.
// Seed an already verified empty image outside the timed loop.
func BenchmarkIdleTrackedPass(b *testing.B) {
	for _, mb := range []int64{64, 65536} {
		b.Run(fmt.Sprintf("%dMiB", mb), func(b *testing.B) {
			size := mb * mib
			src, dst := sparseDisk(b, size), sparseDisk(b, size)
			for _, d := range []*diskCopy{src, dst} {
				d.tracked, d.selective = true, true
				f, err := d.begin(false, os.O_RDONLY)
				must(b, err)
				d.verified, err = f.Stat()
				must(b, err)
				must(b, f.Close())
				d.root()
			}
			src.dirty = make(blockMap, len(src.sums))
			var sent, received bytes.Buffer
			in, out := reader(nil), reader(nil)
			b.ReportAllocs()
			for b.Loop() {
				sent.Reset()
				received.Reset()
				must(b, src.send(true, &sent))
				in.Reset(&sent)
				_, err := relay(in, &received, size)
				must(b, err)
				out.Reset(&received)
				must(b, dst.receive(true, out))
			}
		})
	}
}

func FuzzDiskHeader(f *testing.F) {
	for _, offset := range []string{"1", "65536", "00", "0", "+1", "-1", "1e3", "1_2", "9223372036854775807", "9223372036854775808"} {
		for _, length := range []string{"65536", "1048576"} {
			f.Add([]byte(`{"offset":` + offset + `,"length":` + length + "}\n"))
		}
	}
	f.Add([]byte("{\"offset\":65536,\"length\":65536,\"other\":true}\n"))
	f.Fuzz(func(t *testing.T, raw []byte) {
		p, ok := diskHeader(raw)
		if !ok {
			return
		}
		var decoded packet
		must(t, strict(raw, &decoded))
		var canonical bytes.Buffer
		must(t, writeLine(&canonical, p))
		if decoded != p || !bytes.Equal(raw, canonical.Bytes()) {
			t.Fatalf("header changed: %q -> %+v", raw, p)
		}
	})
}

func TestImageStreamBoundaries(t *testing.T) {
	for _, size := range []int{0, 1, 32767, 32768, 32769, 2*mib + 1} {
		data := bytes.Repeat([]byte{42}, size)
		var wire bytes.Buffer
		must(t, sendFile(&wire, packet{Length: int64(size)}, bytes.NewReader(data), make([]byte, 8192)))
		in := reader(wire.Bytes())
		var p packet
		must(t, line(in, &p))
		var got bytes.Buffer
		must(t, receiveFile(in, &got, p.Length, make([]byte, 4096)))
		if !bytes.Equal(data, got.Bytes()) || p.Length != int64(size) {
			t.Fatal("bad payload", size)
		}
		if size > 0 && sendFile(io.Discard, p, bytes.NewReader(data[:size-1]), nil) == nil {
			t.Fatal("truncated source", size)
		}
		bad := append(data, make([]byte, 32)...)
		if receiveFile(bytes.NewReader(bad), io.Discard, p.Length, nil) == nil {
			t.Fatal("bad checksum", size)
		}
	}
}

func TestParallelReadbackRanges(t *testing.T) {
	d := sparseDisk(t, 9*mib)
	d.tracked = true
	f, err := d.begin(false, os.O_RDWR)
	must(t, err)
	defer f.Close()
	// An uneven number of noncontiguous blocks crosses all four partitions.
	var touched []uint32
	for i := range 67 {
		touched = append(touched, uint32(2*i))
	}
	buf := make([]byte, eraBlockBytes)
	observed := make([][32]byte, len(d.sums))
	must(t, d.rereadBlocks(f, buf, touched, observed))
	for i, got := range observed {
		if i%2 == 0 && i/2 < len(touched) {
			if got != d.zero {
				t.Fatal("missed block", i)
			}
		} else if got != [32]byte{} {
			t.Fatal("changed observation of untouched block", i)
		}
	}
	for _, j := range []int{0, 16, 33, 50, 66} {
		offset := int64(touched[j])*eraBlockBytes + 7
		_, err := f.WriteAt([]byte{1}, offset)
		must(t, err)
		if d.rereadBlocks(f, buf, touched, nil) == nil {
			t.Fatal("missed corruption", j)
		}
		_, err = f.WriteAt([]byte{0}, offset)
		must(t, err)
	}
	must(t, f.Truncate(int64(touched[len(touched)-1])*eraBlockBytes))
	if d.rereadBlocks(f, buf, touched, observed) == nil {
		t.Fatal("accepted truncated readback")
	}
}

func TestMappedDeltasAfterVerifiedBaseline(t *testing.T) {
	src, dst := diskPair(t)
	src.tracked, dst.tracked = true, true
	src.selective, dst.selective = true, true
	var wire bytes.Buffer
	must(t, src.send(false, &wire))
	must(t, dst.receive(false, reader(wire.Bytes())))
	src.dirty = make(blockMap, len(src.sums))
	src.dirty[0] = 1
	device, err := os.OpenFile(dst.path, os.O_RDWR, 0)
	must(t, err)
	defer device.Close()
	for i, final := range []bool{false, false, true} {
		f, err := os.OpenFile(src.path, os.O_WRONLY, 0)
		must(t, err)
		_, err = f.WriteAt([]byte{byte(i)}, 1024)
		must(t, err)
		must(t, f.Close())
		wire.Reset()
		must(t, src.send(final, &wire))
		must(t, dst.receiveOn(final, reader(wire.Bytes()), device))
		if dst.readbackBytes != eraBlockBytes || !bytes.Equal(content(t, src.path), content(t, dst.path)) {
			t.Fatal("mapped delta not synced and verified", i)
		}
	}
	replacement := dst.path + ".new"
	must(t, os.WriteFile(replacement, content(t, dst.path), 0600))
	must(t, os.Rename(replacement, dst.path))
	if err := dst.receiveOn(false, reader(wire.Bytes()), device); err == nil || !strings.Contains(err.Error(), "changed outside") {
		t.Fatal("replaced backing file", err)
	}
}

func TestMappedLivePassCannotFallBackToRaw(t *testing.T) {
	_, dst := diskPair(t)
	dst.selective = true
	n := &node{w: Workload{Volume: &Volume{Target: "/data", SizeMiB: 4}}, disk: *dst}
	err := n.stream(Request{Op: "receive", Layer: "disk", Round: 1}, reader(nil), nil)
	if err == nil || err.Error() != "missing prepared device" {
		t.Fatal(err)
	}
}
