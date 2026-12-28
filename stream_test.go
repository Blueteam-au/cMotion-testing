package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"io"
	"os"
	"path/filepath"
	"testing"
)

func must(t *testing.T, err error) {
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
	for _, kind := range []string{"truncate", "corrupt", "outside", "alterBase", "noBase", "partialBase"} {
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
		must(t, sendFile(&wire, packet{File: "inventory.img", Length: 1}, bytes.NewReader([]byte{1})))
		must(t, sendFile(&wire, packet{File: name}, bytes.NewReader(nil)))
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
