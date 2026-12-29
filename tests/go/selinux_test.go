package migration

import (
	"os"
	"path/filepath"
	"testing"
)

func TestPrivateSELinuxLabels(t *testing.T) {
	const process = "system_u:system_r:container_t:s0:c14,c271"
	const mount = "system_u:object_r:container_file_t:s0:c14,c271"
	for _, pair := range [][2]string{{"", ""}, {process, mount}} {
		must(t, checkSELinuxLabels(pair[0], pair[1]))
	}
	for _, pair := range [][2]string{
		{"", mount}, {process, ""}, {process, "system_u:object_r:container_file_t:s0"},
		{process, "system_u:object_r:container_file_t:s0:c14,c15"},
		{"system_u:system_r:unconfined_t:s0:c14,c271", mount},
		{process, mount + `",exec`}, {process + "\nleave-stopped", mount},
	} {
		if checkSELinuxLabels(pair[0], pair[1]) == nil {
			t.Errorf("unexpectedly accepted labels: %q", pair)
		}
	}
}

func TestRestoreLabelsFollowTheLocalDockerTask(t *testing.T) {
	n := node{slot: t.TempDir(), h: hello{StageStopped: true}}
	must(t, os.Mkdir(filepath.Join(n.slot, "work"), 0700))
	app := &instance{ProcessLabel: "system_u:system_r:container_t:s0:c14,c271",
		MountLabel: "system_u:object_r:container_file_t:s0:c14,c271"}
	readConfig := func() string {
		b, err := os.ReadFile(n.work("runc.conf"))
		must(t, err)
		return string(b)
	}
	must(t, n.writeRuntimeConfig(nil))
	if readConfig() != "leave-stopped\n" {
		t.Fatal("lost stopped restore barrier")
	}
	must(t, n.writeRuntimeConfig(app))
	labels := "lsm-profile selinux:" + app.ProcessLabel + "\nlsm-mount-context " + app.MountLabel + "\n"
	if readConfig() != "leave-stopped\n"+labels {
		t.Fatal("wrong destination restore configuration", readConfig())
	}
	n.source = true
	must(t, n.writeRuntimeConfig(app))
	if readConfig() != labels {
		t.Fatal("rollback inherited the target's stopped state", readConfig())
	}
	must(t, n.writeRuntimeConfig(nil))
	if readConfig() != "" {
		t.Fatal("new pre-dump inherited a prior container's label")
	}
	must(t, n.writeRuntimeConfig(&instance{}))
	if readConfig() != "" {
		t.Fatal("unlabeled task inherited a restore override")
	}
	app.MountLabel += "\nleave-stopped"
	if n.writeRuntimeConfig(app) == nil || readConfig() != "" {
		t.Fatal("unsafe labels reached the CRIU config")
	}
}

func TestRuntimeAnnotation(t *testing.T) {
	n := node{}
	plain, labeled := &instance{}, &instance{ProcessLabel: "system_u:system_r:container_t:s0:c14,c271"}
	if n.needsRuntimeConfig(true, plain) || n.needsRuntimeConfig(false, labeled) || !n.needsRuntimeConfig(true, labeled) {
		t.Fatal("incorrect single-container annotation")
	}
	n.h.StageStopped = true
	if !n.needsRuntimeConfig(true, plain) {
		t.Fatal("missing stopped target annotation")
	}
	n.source = true
	if n.needsRuntimeConfig(true, plain) || !n.needsRuntimeConfig(true, labeled) {
		t.Fatal("incorrect rollback annotation")
	}
	n.member = &member{}
	if !n.needsRuntimeConfig(false, plain) || !n.needsRuntimeConfig(true, plain) {
		t.Fatal("missing project annotation")
	}
}
