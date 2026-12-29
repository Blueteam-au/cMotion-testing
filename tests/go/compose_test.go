package migration

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"strings"
	"testing"
)

const projectModel = `{
"name":"shop",
"services":{
 "api":{"image":"@image","mem_limit":"134217728","read_only":true,
        "networks":{"default":null},"ports":[{"mode":"ingress","protocol":"tcp","target":80,"published":"8080"}],
        "depends_on":{"writer":{"condition":"service_started","required":true}}},
 "writer":{"image":"@image","mem_limit":"268435456","read_only":true,"environment":{"X":"1"},
           "networks":{"default":null},"expose":["9000"],
           "volumes":[{"type":"volume","source":"store","target":"/data","volume":{}},
                      {"type":"bind","source":"/srv/c4-migrate/shop/log","target":"/log","bind":{"create_host_path":true}}]}
},
"volumes":{"store":{"name":"shop_store"}},
"networks":{"default":{"name":"shop_default","ipam":{}}},
"x-c4-migrate":{"api":{"healthPath":"/state","matchBody":true},
                "writer":{"healthPath":"/check","matchBody":true,"sizeMiB":{"/data":1024,"/log":128}}}
}`

func testProject(model string) (Config, error) {
	cfg := sample()
	cfg.Migration.StageStopped = true
	var p composeProject
	if err := strict([]byte(strings.ReplaceAll(model, "@image", helperImage)), &p); err != nil {
		return cfg, err
	}
	cfg.Workloads["shop"] = Workload{Compose: &p}
	return cfg, cfg.validate()
}

func TestComposeSettingsRename(t *testing.T) {
	legacy, err := testProject(projectModel)
	must(t, err)
	current, err := testProject(strings.Replace(projectModel, "x-c4-migrate", "x-cmotion", 1))
	must(t, err)
	if legacy.fingerprint("shop") != current.fingerprint("shop") {
		t.Fatal("renaming the extension changed the managed project's identity")
	}
	if _, err := testProject(strings.Replace(projectModel, `"x-c4-migrate":`, `"x-cmotion":{},"x-c4-migrate":`, 1)); err == nil {
		t.Fatal("accepted conflicting Compose extensions")
	}
}

func TestComposeAdmission(t *testing.T) {
	cfg, err := testProject(projectModel)
	must(t, err)
	w := cfg.Workloads["shop"]
	if w.ingressPort() != 8080 || !w.hasDisks() || w.project.diskBytes != 1152*mib ||
		len(w.project.levels) != 2 || !slices.Equal(w.project.levels[0], []int{1}) || w.project.members[1].mounts[0].source != "shop_store" {
		t.Fatal(w.project)
	}
	if err := cfg.validate(); err != nil {
		t.Fatal(err)
	}
	changed, err := testProject(strings.Replace(projectModel, `"X":"1"`, `"X":"2"`, 1))
	must(t, err)
	if changed.fingerprint("shop") == cfg.fingerprint("shop") {
		t.Fatal("lost service configuration in fingerprint")
	}
	cfg.Migration.StageStopped = false
	if cfg.validate() == nil {
		t.Fatal("accepted unstaged cutover")
	}
	for i, tc := range [][2]string{
		{`"name":"shop"`, `"name":"other"`}, {`"read_only":true`, `"read_only":false`},
		{`"image":"@image"`, `"image":"latest"`}, {`"image":"@image"`, `"privileged":true,"image":"@image"`},
		{`"networks":{"default":null}`, `"networks":{"extra":null}`}, {`"mem_limit":"134217728"`, `"mem_limit":"100"`},
		{`"published":"8080"`, `"published":""`}, {`"store":{"name":"shop_store"}`, `"store":{"name":"other_store"}`},
		{`"condition":"service_started"`, `"condition":"service_healthy"`}, {`"required":true`, `"required":false`},
		{`"writer":{"condition"`, `"api":{"condition"`}, {`"create_host_path":true`, `"propagation":"shared"`},
		{`"/srv/c4-migrate/shop/log"`, `"/tmp/db"`}, {`"/srv/c4-migrate/shop/log"`, `"/srv/c4-migrate/shop/../other"`},
		{`"target":"/log"`, `"target":"/data/sub"`}, {`"/log":128`, `"/log":63`}, {`"X":"1"`, `"X":null`},
		{`"type":"bind","source":"/srv/c4-migrate/shop/log","target":"/log","bind":{"create_host_path":true}`,
			`"type":"volume","source":"store","target":"/log"`},
	} {
		bad := strings.Replace(projectModel, tc[0], tc[1], 1)
		if bad == projectModel {
			t.Fatalf("bad test mutation %d", i)
		}
		if _, err := testProject(bad); err == nil {
			t.Fatalf("accepted %s", tc[1])
		}
	}
}

func TestMemberReservations(t *testing.T) {
	cfg, err := testProject(projectModel)
	must(t, err)
	base := t.TempDir()
	h := hello{Version: workerProtocol, ID: uid(), Name: "shop", StageStopped: true}
	h.Target = Owner{"b", h.ID, cfg.fingerprint("shop")}
	h.Source = Owner{"a", uid(), h.Target.Fingerprint}
	for _, service := range []string{"", "other", "writer"} {
		h.Service = service
		if _, err := newNode(cfg, base, h); err == nil {
			t.Fatalf("accepted %q without leader", service)
		}
	}
	h.Service = "api"
	a, err := newNode(cfg, base, h)
	must(t, err)
	h.Service = "writer"
	b, err := newNode(cfg, base, h)
	must(t, err)
	if _, err := newNode(cfg, base, h); err == nil {
		t.Fatal("duplicate worker")
	}
	ds := b.disks()
	if len(ds) != 2 || ds[0].dmName() == ds[1].dmName() || ds[1].mountDir() != "/srv/c4-migrate/shop/log" ||
		a.runtime() == b.runtime() || a.slot == b.slot || a.unit() == b.unit() || a.journal == b.journal {
		t.Fatal("members share resources")
	}
	stage, ram, disk := b.requirements()
	if stage != 640*mib || ram != stage || disk != 1152*mib {
		t.Fatal(stage, ram, disk)
	}
	b.source = false
	if _, ram, _ = b.requirements(); ram != 1024*mib {
		t.Fatal(ram)
	}
	b.source = true
	b.reserved = true
	if b.allowStream(Request{Op: "send", Layer: "disk", Mount: 1}) == nil {
		t.Fatal("skipped first disk")
	}
	must(t, b.allowStream(Request{Op: "send", Layer: "disk"}))
	b.diskIndex = 1
	if b.allowStream(Request{Op: "send", Layer: "memory"}) == nil {
		t.Fatal("memory before all mounts")
	}
	must(t, b.allowStream(Request{Op: "send", Layer: "disk", Mount: 1}))
	must(t, save(b.journal, h))
	must(t, b.lock.Close())
	must(t, a.lock.Close())
	h.Service = "api"
	h.ID = uid()
	h.Target.Generation = h.ID
	if _, err := newNode(cfg, base, h); err == nil {
		t.Fatal("ignored unfinished non-leader reservation")
	}
}

func TestRefuseBindOverlays(t *testing.T) {
	dir, err := filepath.EvalSymlinks(t.TempDir())
	must(t, err)
	path := filepath.Join(dir, "mount")
	must(t, checkDirectory(path, true))
	must(t, os.Mkdir(path, 0700))
	must(t, os.WriteFile(filepath.Join(path, "keep"), []byte("private"), 0600))
	if checkDirectory(path, true) == nil {
		t.Fatal("accepted non-empty bind root")
	}
	link := filepath.Join(dir, "other")
	must(t, os.Symlink(path, link))
	if checkDirectory(filepath.Join(link, "nested"), true) == nil {
		t.Fatal("accepted ancestor symlink")
	}
}

func projectFixture(t *testing.T) (*controller, map[string]*model) {
	t.Helper()
	cfg, err := testProject(projectModel)
	must(t, err)
	members := map[string]*model{"api": {owner: "a", route: "a"}, "writer": {owner: "a", route: "a"}}
	c := &controller{cfg: cfg, dir: t.TempDir(), connect: func(j Job) (endpoints, error) {
		return connectProject(cfg.Workloads[j.Name].project, func(m member) (endpoints, error) { return members[m.name], nil })
	}, hook: func(j Job, event, node string) error {
		for _, m := range members {
			if err := m.hook(j, event, node); err != nil {
				return err
			}
		}
		return nil
	}}
	must(t, c.load())
	c.state.Owners["shop"] = Owner{"a", uid(), cfg.fingerprint("shop")}
	must(t, save(filepath.Join(c.dir, "state.json"), c.state))
	return c, members
}

func TestProjectCommit(t *testing.T) {
	c, m := projectFixture(t)
	must(t, startMove(t, c, false))
	j := c.state.Last
	if j.Bytes["memory-final"] != 84 || j.Bytes["disk-final"] != 84 || len(j.Members["disk-final"]) != 1 ||
		j.Members["disk-final"]["writer"].Bytes != 84 || j.Members["memory-final"]["api"].Bytes != 42 {
		t.Fatal(j)
	}
	for _, s := range m {
		if s.route != "b" || s.owner != "b" || !slices.Contains(s.events, "b.resume-target") {
			t.Fatal(s)
		}
	}
}

func TestProjectRollbackBarrier(t *testing.T) {
	for _, op := range strings.Fields("a.reserve b.prepare disk.false a.predump memory.false b.ready a.stop disk.true memory.true a.fenced b.restore b.resume-target b.probe") {
		t.Run(op, func(t *testing.T) {
			c, m := projectFixture(t)
			m["writer"].failAfter = op
			if startMove(t, c, false) == nil {
				t.Fatal("partial project succeeded")
			}
			m["writer"].failAfter = ""
			m["writer"].failFence = true
			must(t, c.load())
			if c.recover() == nil {
				t.Fatal("recovered without fencing every service")
			}
			for _, s := range m {
				if slices.Contains(s.events, "a.resume") {
					t.Fatal("resumed an individual source")
				}
			}
			m["writer"].failFence = false
			must(t, c.load())
			must(t, c.recover())
			for _, s := range m {
				if s.held || s.owner != "a" || s.route != "a" {
					t.Fatal(s)
				}
			}
		})
	}
}

func TestProjectRollbackReleasesStagingAfterActivation(t *testing.T) {
	c, members := projectFixture(t)
	writer := members["writer"]
	writer.failAfter = "b.resume-target"
	if startMove(t, c, false) == nil {
		t.Fatal("lost resume acknowledgement was ignored")
	}
	must(t, c.load())
	writer.events = nil
	writer.failAfter = "b.release"
	if c.recover() == nil || writer.held || writer.owner != "a" ||
		!strings.Contains(strings.Join(writer.events, " "), "b.discard a.resume a.probe a.activate b.release") {
		t.Fatal(writer.events)
	}
	must(t, c.load())
	if c.state.Active == nil || c.state.Active.Phase != "reverting" {
		t.Fatal("missing rollback activation decision")
	}
	writer.failAfter = ""
	writer.events = nil
	must(t, c.recover())
	if strings.Join(writer.events, " ") != "a.probe a.activate b.release a.release" {
		t.Fatal("replayed a stale checkpoint after activation", writer.events)
	}
}

func TestRollbackChecksSourcePageHandler(t *testing.T) {
	n := &node{slot: t.TempDir(), reserved: true, source: true, h: hello{ID: uid()}, member: &member{}}
	must(t, os.Mkdir(n.work(""), 0700))
	must(t, save(n.work("paging"), n.h.ID))
	if ok, err := n.hasPages(); !ok || err != nil || n.checkPages() == nil {
		t.Fatal("source accepted an unacknowledged page handler", err)
	}
	must(t, save(n.work("paging"), uid()))
	if _, err := n.hasPages(); err == nil {
		t.Fatal("source accepted another transaction's page handler")
	}
}

func TestProjectIdentityAndCommitBoundary(t *testing.T) {
	for _, after := range []bool{false, true} {
		t.Run(fmt.Sprint(after), func(t *testing.T) {
			c, m := projectFixture(t)
			if after {
				m["writer"].failAfter = "b.activate"
			} else {
				m["writer"].badHealth = true
			}
			if err := startMove(t, c, false); err == nil {
				t.Fatal("expected failure")
			}
			m["writer"].failAfter = ""
			must(t, c.load())
			must(t, c.recover())
			want := "a"
			if after {
				want = "b"
			}
			for _, s := range m {
				if s.owner != want || s.route != want || s.held {
					t.Fatal(s)
				}
			}
		})
	}
}

func TestProjectDialFailure(t *testing.T) {
	cfg, err := testProject(projectModel)
	must(t, err)
	_, err = connectProject(cfg.Workloads["shop"].project, func(m member) (endpoints, error) {
		if m.name == "writer" {
			return nil, errors.New("disconnected")
		}
		return &model{}, nil
	})
	if err == nil {
		t.Fatal("missing session")
	}
}

func TestComposeResumeNeverReplaysOldDockerDNSMappings(t *testing.T) {
	n := node{member: &member{name: "api"}, source: true, slot: t.TempDir()}
	src := n.memoryDir(2, true)
	must(t, os.Mkdir(src, 0700))
	must(t, os.Mkdir(n.work(""), 0700))
	for _, name := range []string{"inventory.img", "netns-ct-7.img", "netns-exp-7.img", "netns-7.img", "pages-1.img"} {
		must(t, os.WriteFile(filepath.Join(src, name), []byte("snapshot"), 0600))
	}
	var wire bytes.Buffer
	must(t, n.stream(Request{Layer: "memory", Round: 2, Final: true}, nil, &wire))
	dst := t.TempDir()
	must(t, recvImages(dst, reader(wire.Bytes()), mib))
	for _, dir := range []string{src, dst} {
		for _, name := range []string{"netns-ct-7.img", "netns-exp-7.img"} {
			if _, err := os.Stat(filepath.Join(dir, name)); !os.IsNotExist(err) {
				t.Fatalf("stale DNS state in %s/%s", dir, name)
			}
		}
		for _, name := range []string{"inventory.img", "netns-7.img", "pages-1.img"} {
			if data := content(t, filepath.Join(dir, name)); string(data) != "snapshot" {
				t.Fatal(name)
			}
		}
	}
}

func TestComposeVolumeNamesAndEnvironment(t *testing.T) {
	input := strings.ReplaceAll(projectModel, "store", "db_data")
	cfg, err := testProject(input)
	must(t, err)
	m := cfg.Workloads["shop"].project.members[1]
	if m.mounts[0].source != "shop_db_data" || !slices.Equal(m.env, []string{"X=1"}) {
		t.Fatal(m)
	}
}

func TestDoNotAdmitPartiallyStreamedDiskRound(t *testing.T) {
	n := node{reserved: true, round: 3, diskRound: 3, diskIndex: 1, w: Workload{Volume: &Volume{Target: "/data", SizeMiB: 64}}}
	n.disk.sums = make([][32]byte, 1)
	if _, err := n.handle(Request{Op: "ready", Round: 3}); err == nil || !strings.Contains(err.Error(), "incomplete pre-copy") {
		t.Fatalf("admitted incomplete pre-copy: %v", err)
	}
}

func TestComposeRejectRenamedOrMalformedNamedVolume(t *testing.T) {
	n := node{owner: Owner{Generation: uid(), Fingerprint: sample().fingerprint("shop")}, data: "/private/volumes/shop.writer",
		h: hello{Name: "shop", Service: "writer"}, mountSpec: &projectMount{kind: "volume", source: "shop_store"}}
	v := &dockerVolume{Name: "shop_store", Driver: "local", Mountpoint: "/var/lib/docker/volumes/shop_store/_data",
		Options: map[string]string{"type": "none", "o": "bind", "device": "/private/volumes/shop.writer/mount"},
		Labels: map[string]string{label + "generation": n.owner.Generation, label + "fingerprint": n.owner.Fingerprint, composeLabel + "project": "shop",
			composeLabel + "volume": "store", label + "service": "writer"}}
	must(t, n.checkNamed(v))
	for k, old := range v.Labels {
		v.Labels[k] = "other"
		if n.checkNamed(v) == nil {
			t.Errorf("accepted wrong %s", k)
		}
		v.Labels[k] = old
	}
	v.Options["device"] = "/other-device"
	if n.checkNamed(v) == nil {
		t.Fatal("accepted another volume")
	}
}

func TestProjectFinalPassRequiresPreparedDeviceInEraMode(t *testing.T) {
	src, dst := diskPair(t)
	src.tracked, dst.tracked = true, true
	dst.selective = true
	var wire bytes.Buffer
	must(t, src.send(false, &wire))
	must(t, dst.receive(false, reader(wire.Bytes())))
	before := content(t, dst.path)
	must(t, os.WriteFile(src.path, bytes.Repeat([]byte{42}, int(src.size)), 0600))
	wire.Reset()
	must(t, src.send(true, &wire))
	n := &node{project: &projectPlan{}, w: Workload{Volume: &Volume{Target: "/data", SizeMiB: 4}}, disk: *dst}
	err := n.stream(Request{Op: "receive", Layer: "disk", Round: 2, Final: true}, reader(wire.Bytes()), nil)
	if err == nil || !bytes.Equal(before, content(t, dst.path)) {
		t.Fatal("wrote final project blocks directly to unverified backing file")
	}
}
