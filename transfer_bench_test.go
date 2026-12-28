package main

import (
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
			b.ReportAllocs()
			for b.Loop() {
				blocks, err := changedBlocks(report.String(), 65536)
				must(b, err)
				if len(blocks) != 65536 {
					b.Fatal(len(blocks))
				}
			}
		})
	}
}
