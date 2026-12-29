package migration

import (
	"bytes"
	"crypto/sha256"
	"io"
	"math/rand"
	"os"
	"path/filepath"
	"testing"
)

func TestOptInFinalMemoryCompression(t *testing.T) {
	dir := t.TempDir()
	data := bytes.Repeat([]byte("changed pages..."), 1<<16)
	random := make([]byte, len(data))
	_, err := rand.New(rand.NewSource(42)).Read(random)
	must(t, err)
	files := map[string][]byte{"inventory.img": {1, 2}, "pages-1.img": data, "pages-2.img": random}
	for name, body := range files {
		must(t, os.WriteFile(filepath.Join(dir, name), body, 0600))
	}
	var stream bytes.Buffer
	must(t, writeImages(dir, &stream, true))
	total := int64(2*len(data) + 2)
	if stream.Len() >= len(data)*3/2 {
		t.Fatal("no reduction", stream.Len())
	}
	frames := reader(stream.Bytes())
	for _, file := range []string{"inventory.img", "pages-1.img", "pages-2.img"} {
		var p packet
		must(t, line(frames, &p))
		if p.File != file || (p.DeflatedBytes != 0) != (file == "pages-1.img") {
			t.Fatal("expected raw fallback for small or incompressible images", p)
		}
		length := p.Length
		if p.DeflatedBytes > 0 {
			length = p.DeflatedBytes
		}
		_, err := io.CopyN(io.Discard, frames, length+sha256.Size)
		must(t, err)
	}
	var received bytes.Buffer
	s, err := relayStream(reader(stream.Bytes()), &received, total, true)
	must(t, err)
	if s.Bytes != total || s.saved < int64(len(data)/2) || s.Files != len(files) || !bytes.Equal(stream.Bytes(), received.Bytes()) {
		t.Fatal(s)
	}
	out := t.TempDir()
	must(t, readImages(out, reader(received.Bytes()), total, true))
	for name, body := range files {
		b, err := os.ReadFile(filepath.Join(out, name))
		must(t, err)
		if !bytes.Equal(b, body) {
			t.Fatal(name)
		}
	}
	if _, err := relay(reader(stream.Bytes()), io.Discard, total); err == nil {
		t.Fatal("accepted unsolicited compression")
	}
	if _, err := relayStream(reader(stream.Bytes()), io.Discard, total-1, true); err == nil {
		t.Fatal("charged only transmitted bytes against the limit")
	}
	if recvImages(t.TempDir(), reader(stream.Bytes()), total) == nil || readImages(t.TempDir(), reader(stream.Bytes()), total-1, true) == nil {
		t.Fatal("unnegotiated or oversized compressed payload")
	}
	var plain bytes.Buffer
	must(t, sendImages(dir, &plain))
	must(t, readImages(t.TempDir(), reader(plain.Bytes()), total, true))
}

func TestDeflateRejectsCorruptionExpansionAndTrailingData(t *testing.T) {
	dir := t.TempDir()
	data := bytes.Repeat([]byte("abcd"), 64<<10)
	must(t, os.WriteFile(filepath.Join(dir, "inventory.img"), data, 0600))
	var raw bytes.Buffer
	must(t, writeImages(dir, &raw, true))
	in := reader(raw.Bytes())
	var p packet
	must(t, line(in, &p))
	if p.DeflatedBytes <= 0 {
		t.Fatal(p)
	}
	payload := make([]byte, p.DeflatedBytes)
	_, err := io.ReadFull(in, payload)
	must(t, err)
	sum := sha256.Sum256(data)
	for _, fault := range []string{"digest", "trailing", "truncated", "extra", "short", "negative", "oversized", "end", "offset"} {
		t.Run(fault, func(t *testing.T) {
			q, body, hash := p, bytes.Clone(payload), sum
			switch fault {
			case "digest":
				hash[0]++
			case "trailing":
				q.DeflatedBytes++
				body = append(body, 1)
			case "truncated":
				q.DeflatedBytes--
				body = body[:len(body)-1]
			case "extra":
				q.Length--
				hash = sha256.Sum256(data[:len(data)-1])
			case "short":
				q.Length++
			case "negative":
				q.DeflatedBytes = -1
			case "oversized":
				q.Length = maxDeflateImage + 1
			case "end":
				q.End = true
			case "offset":
				q.Offset = 1
			}
			var wire bytes.Buffer
			must(t, writeLine(&wire, q))
			wire.Write(body)
			wire.Write(hash[:])
			must(t, writeLine(&wire, packet{End: true}))
			if readImages(t.TempDir(), reader(wire.Bytes()), 2*maxDeflateImage, true) == nil {
				t.Fatal("accepted invalid image")
			}
		})
	}
}

func TestFinalMemoryCompressionAccounting(t *testing.T) {
	j := Job{Policy: &Policy{CompressFinalMemory: true}, Bytes: map[string]int64{}}
	e := projectEndpoints{plan: &projectPlan{members: []member{{name: "a"}, {name: "b"}}}}
	s := e.aggregate("memory", []stats{{Bytes: 100, saved: 70}, {Bytes: 50}})
	j.recordTransfer("memory-final", "memory", &s, false)
	if j.Bytes["memory-final"] != 150 || j.Bytes["memory-final-wire"] != 80 {
		t.Fatal(j.Bytes)
	}
	if validGeneration(hello{CompressFinalMemory: true, ID: "job", Target: Owner{Generation: "job"}}) {
		t.Fatal("compression requires a live source")
	}
}

func TestCompressedFrameRequiresFinalTransfer(t *testing.T) {
	src := t.TempDir()
	must(t, os.WriteFile(filepath.Join(src, "inventory.img"), bytes.Repeat([]byte("xyz"), 64<<10), 0600))
	var wire bytes.Buffer
	must(t, writeImages(src, &wire, true))
	for _, enabled := range []bool{false, true} {
		for _, final := range []bool{false, true} {
			n := &node{h: hello{CompressFinalMemory: enabled}, slot: t.TempDir(), admitted: final}
			must(t, os.Mkdir(n.memoryDir(0, false), 0700))
			req := Request{Layer: "memory", Final: final, Round: 1}
			err := n.receiveImages(n.memoryDir(1, final), req, reader(wire.Bytes()))
			if (err == nil) != (enabled && final) {
				t.Fatal(enabled, final, err)
			}
		}
	}
}
