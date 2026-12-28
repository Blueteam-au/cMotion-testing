package main

import (
	"io"
	"net/http"
	"strings"
	"testing"
)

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
