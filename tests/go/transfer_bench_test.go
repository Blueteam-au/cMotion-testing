package migration

import (
	"bufio"
	"bytes"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func BenchmarkSendImages(b *testing.B) {
	for _, tc := range []struct {
		name        string
		files, size int
	}{
		{"metadata", 128, 16 << 10}, {"pages", 1, 64 * mib},
	} {
		b.Run(tc.name, func(b *testing.B) {
			dir := b.TempDir()
			data := bytes.Repeat([]byte{42}, tc.size)
			for i := range tc.files {
				must(b, os.WriteFile(filepath.Join(dir, fmt.Sprintf("image-%d.img", i)), data, 0600))
			}
			b.SetBytes(int64(tc.size * tc.files))
			b.ReportAllocs()
			for b.Loop() {
				must(b, sendImages(dir, io.Discard))
			}
		})
	}
}

func BenchmarkRelay(b *testing.B) {
	for _, size := range []int{eraBlockBytes, mib, 32 * mib} {
		b.Run(fmt.Sprint(size), func(b *testing.B) {
			var wire bytes.Buffer
			data := bytes.Repeat([]byte{42}, size)
			for off := 0; off < 32*mib; off += size {
				must(b, sendFile(&wire, packet{Offset: int64(off), Length: int64(size)}, bytes.NewReader(data), nil))
			}
			must(b, writeLine(&wire, packet{End: true}))
			in := reader(nil)
			var src bytes.Reader
			b.SetBytes(32 * mib)
			b.ReportAllocs()
			for b.Loop() {
				src.Reset(wire.Bytes())
				in.Reset(&src)
				s, err := relay(in, io.Discard, 32*mib)
				must(b, err)
				if s.Bytes != 32*mib {
					b.Fatal(s)
				}
			}
		})
	}
}

func BenchmarkChangedBlocks(b *testing.B) {
	for _, count := range []int{8, 8192} {
		b.Run(fmt.Sprint(count), func(b *testing.B) {
			var report strings.Builder
			report.WriteString("<blocks>\n")
			for i := range count {
				fmt.Fprintf(&report, "  <block block=\"%d\"/>\n  <range begin=\"%d\" end=\"%d\"/>\n", 8*i, 8*i+3, 8*i+6)
			}
			report.WriteString("</blocks>")
			for _, mode := range []string{"first", "reuse"} {
				b.Run(mode, func(b *testing.B) {
					var dirty blockMap
					if mode == "reuse" {
						dirty = make(blockMap, 65536)
					}
					b.ReportAllocs()
					for b.Loop() {
						if mode == "first" {
							dirty = make(blockMap, 65536)
						}
						blocks, err := changedBlocks(report.String(), dirty)
						must(b, err)
						if len(blocks) != 65536 || blocks[8*count-1] != 0 || blocks[8*count-3] != 1 {
							b.Fatal("incorrect block report")
						}
					}
				})
			}
		})
	}
}

// Include both checksums and kernel pipe backpressure between workers.
func BenchmarkImagePipe(b *testing.B) {
	for _, size := range []int{2 * mib, 64 * mib} {
		b.Run(fmt.Sprintf("%dMiB", size/mib), func(b *testing.B) {
			src, dst := b.TempDir(), b.TempDir()
			must(b, os.WriteFile(filepath.Join(src, "inventory.img"), bytes.Repeat([]byte{42}, size), 0600))
			r, w, err := os.Pipe()
			must(b, err)
			defer r.Close()
			defer w.Close()
			in := bufio.NewReaderSize(r, maxMessage)
			done := make(chan error, 1)
			b.SetBytes(int64(size))
			b.ReportAllocs()
			for b.Loop() {
				go func() { done <- sendImages(src, w) }()
				must(b, recvImages(dst, in, int64(size)))
				must(b, <-done)
				must(b, os.Remove(filepath.Join(dst, "inventory.img")))
			}
		})
	}
}

func BenchmarkWorkerPipes(b *testing.B) {
	for _, size := range []int{eraBlockBytes, mib, 32 * mib} {
		b.Run(fmt.Sprint(size), func(b *testing.B) {
			const total = 32 * mib
			var wire bytes.Buffer
			data := bytes.Repeat([]byte{42}, size)
			for off := 0; off < total; off += size {
				must(b, sendFile(&wire, packet{Offset: int64(off), Length: int64(size)}, bytes.NewReader(data), nil))
			}
			must(b, writeLine(&wire, packet{End: true}))
			src, producer, err := os.Pipe()
			must(b, err)
			defer src.Close()
			defer producer.Close()
			consumer, dst, err := os.Pipe()
			must(b, err)
			defer consumer.Close()
			defer dst.Close()
			in := bufio.NewReaderSize(src, maxMessage)
			done := make(chan error, 2)
			b.SetBytes(total)
			b.ReportAllocs()
			for b.Loop() {
				go func() { _, err := producer.Write(wire.Bytes()); done <- err }()
				go func() { _, err := io.CopyN(io.Discard, consumer, int64(wire.Len())); done <- err }()
				_, err := relay(in, dst, total)
				must(b, err)
				must(b, <-done)
				must(b, <-done)
			}
		})
	}
}

// Measure only the incremental receiver. The same valid frames are replayed
// after the baseline so every supplied block still requires a synced reread.
func BenchmarkDiskDelta(b *testing.B) {
	for _, blocks := range []int{1, 64, 1024} {
		b.Run(fmt.Sprintf("%d-blocks", blocks), func(b *testing.B) {
			src, dst := sparseDisk(b, 64*mib), sparseDisk(b, 64*mib)
			src.tracked, dst.tracked = true, true
			src.selective, dst.selective = true, true
			var wire bytes.Buffer
			must(b, src.send(false, &wire))
			must(b, dst.receive(false, reader(wire.Bytes())))
			f, err := os.OpenFile(src.path, os.O_WRONLY, 0)
			must(b, err)
			src.dirty = make(blockMap, len(src.sums))
			data := bytes.Repeat([]byte{42}, eraBlockBytes)
			for i := range blocks {
				src.dirty[i] = 1
				_, err = f.Write(data)
				must(b, err)
			}
			must(b, f.Close())
			wire.Reset()
			must(b, src.send(true, &wire))
			b.SetBytes(int64(blocks) * eraBlockBytes)
			b.ReportAllocs()
			var reread int64
			for b.Loop() {
				must(b, dst.receive(true, reader(wire.Bytes())))
				reread += dst.readbackTime.Nanoseconds()
				if dst.readbackBytes != int64(blocks)*eraBlockBytes {
					b.Fatal(dst.readbackBytes)
				}
			}
			b.ReportMetric(float64(reread)/float64(b.N)/1e6, "readback-ms/op")
		})
	}
}
