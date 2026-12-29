package migration

import (
	"io"
	"net/http"
	"strings"
	"testing"
)

const containersURL = "http://docker/v1.52/containers/"

type roundTrip func(*http.Request) (*http.Response, error)

func (f roundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestDockerEngineResponses(t *testing.T) {
	const name = "c4m-app-demo"
	id := strings.Repeat("a", 64)
	code := 200
	body := `{"Id":"` + id + `","Name":"/c4m-app-demo","State":{"Status":"running","Running":true,"Pid":401}}`
	counter := 0
	client := &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		counter++
		if r.Method == "GET" && r.URL.String() != containersURL+name+"/json" || r.Method == "POST" && r.URL.String() != containersURL+id+"/start" {
			t.Fatal(r.Method, r.URL)
		}
		return &http.Response{StatusCode: code, Body: io.NopCloser(strings.NewReader(body))}, nil
	})}
	app, err := inspectContainer(client, name)
	must(t, err)
	if !app.live() || app.ID != id {
		t.Fatal(app)
	}
	body = strings.Replace(body, name, "other", 1)
	if _, err = inspectContainer(client, name); err == nil {
		t.Fatal("accepted unrelated name")
	}
	code = 404
	if app, err = inspectContainer(client, name); app != nil || err != nil {
		t.Fatal(app, err)
	}
	for _, code = range []int{400, 403, 409, 500} {
		if _, err = inspectContainer(client, name); err == nil {
			t.Fatal("engine error treated as absent")
		}
		if err = startContainer(client, id); err == nil {
			t.Fatal("engine start error ignored")
		}
	}
	code = 204
	must(t, startContainer(client, id))
	calls := counter
	if startContainer(client, "") == nil || calls != counter {
		t.Fatal("empty id sent to daemon")
	}
}

func TestDockerCompatibility(t *testing.T) {
	ref := "registry.example/team/app@sha256:" + strings.Repeat("a", 64)
	n := &node{w: Workload{Image: ref, Volume: &Volume{Target: "/data"}}}
	info := `{"ExperimentalBuild":true,"Runtimes":{"c4-restore":{}},"CgroupVersion":"2","CgroupDriver":"systemd","Driver":"overlay2","DefaultRuntime":"runc"}`
	app := "images/" + ref + "/json"
	helper := "images/" + helperImage + "/json"
	responses := map[string]string{
		"version": `{"Version":"29","Components":[{"Name":"Engine","Version":"29"},{"Name":"runc","Version":"1"}]}`,
		"info":    info,
		app:       `{"Id":"app-id","Config":{"Volumes":{"/data":{}}}}`,
		helper:    `{"Id":"helper-id","Config":{}}`,
	}
	calls := map[string]int{}
	client := &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		if r.Method != "GET" || r.Host != "docker" || !strings.HasPrefix(r.URL.Path, "/v1.52/") {
			t.Fatal(r.Method, r.URL)
		}
		path := strings.TrimPrefix(r.URL.Path, "/v1.52/")
		calls[path]++
		body, ok := responses[path]
		code := 200
		if !ok {
			code = 404
		}
		return &http.Response{StatusCode: code, Body: io.NopCloser(strings.NewReader(body))}, nil
	})}
	got, err := n.dockerCompatibility(client)
	must(t, err)
	if strings.Join(got, "|") != "29 Engine=29 runc=1|2 systemd overlay2|app-id\nhelper-id" {
		t.Fatal(got)
	}
	for path := range responses {
		if calls[path] != 1 {
			t.Fatal(path, calls)
		}
	}
	for _, tc := range []struct{ path, body string }{
		{"info", strings.Replace(info, "true", "false", 1)},
		{"info", strings.Replace(info, "c4-restore", "c4-restore-1", 1)},
		{"info", strings.Replace(info, "systemd", "cgroupfs", 1)},
		{"info", strings.Replace(info, "runc", "other", 1)},
		{"info", strings.Replace(info, `"2"`, `"1"`, 1)},
		{"version", `{}`}, {app, `{"Id":"app-id"}`},
		{app, strings.Replace(responses[app], "/data", "/other", 1)},
		{helper, `{}`}, {app, "{"}, {helper, ""},
	} {
		saved := responses[tc.path]
		responses[tc.path] = tc.body
		if tc.body == "" {
			delete(responses, tc.path)
		}
		if _, err := n.dockerCompatibility(client); err == nil {
			t.Errorf("accepted %s %s", tc.path, tc.body)
		}
		responses[tc.path] = saved
	}
}

func TestEngineRemoval(t *testing.T) {
	id := strings.Repeat("b", 64)
	code := http.StatusNoContent
	var requests []string
	client := &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		requests = append(requests, r.Method+" "+r.URL.String())
		return &http.Response{StatusCode: code, Body: http.NoBody}, nil
	})}
	if removeContainer(client, "short", true) == nil || len(requests) != 0 {
		t.Fatal("accepted short id")
	}
	must(t, removeContainer(client, id, false))
	must(t, removeContainer(client, id, true))
	want := "DELETE " + containersURL + id
	if len(requests) != 2 || requests[0] != want || requests[1] != want+"?force=1" {
		t.Fatal(requests)
	}
	for _, code = range []int{200, 304, 404, 409, 500} {
		if removeContainer(client, id, false) == nil {
			t.Fatal("accepted", code)
		}
	}
}
