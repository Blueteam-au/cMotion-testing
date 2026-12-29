package migration

import (
	"os"
	"path/filepath"
	"testing"
)

func TestMountIdentityShortcut(t *testing.T) {
	if _, err := os.Stat("/proc/self/fdinfo"); err != nil {
		t.Skip("fdinfo not available")
	}
	dir := t.TempDir()
	child := filepath.Join(dir, "candidate")
	must(t, os.Mkdir(child, 0700))
	if !sharesParentMount(child) {
		t.Fatal("unmounted directory was not recognized")
	}
	if sharesParentMount("/proc") || sharesParentMount("/") || sharesParentMount(filepath.Join(dir, "missing")) {
		t.Fatal("accepted a mountpoint, root, or missing directory")
	}
	for _, data := range []string{"", "mnt_id: 0\n", "mnt_id: -1\n", "mnt_id: 1 2", "mnt_id: 1\nmnt_id: 2", "xxmnt_id: 4\n"} {
		if parseMountID([]byte(data)) != 0 {
			t.Fatalf("trusted %q", data)
		}
	}
	if parseMountID([]byte("pos:\t0\nflags:\t0100000\nmnt_id:\t135\nino:\t41\n")) != 135 {
		t.Fatal("fdinfo parse")
	}
}
