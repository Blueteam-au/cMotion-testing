package migration

import (
	"context"
	"errors"
	"io"
	"net/http"
	"strings"
	"testing"
	"testing/synctest"
	"time"
)

func TestDockerExitNotification(t *testing.T) {
	id := strings.Repeat("a", 64)
	for _, test := range []struct {
		code int
		body string
		wake bool
	}{
		{200, `{"StatusCode":137}`, true},
		{200, `{"StatusCode":0,"Error":null}`, true},
		{200, `{"StatusCode":0,"Error":{"Message":"failed"}}`, false},
		{200, `{}`, false},
		{404, `{"StatusCode":0}`, false},
		{200, "invalid", false},
	} {
		client := &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
			if r.Method != http.MethodPost || r.URL.String() != containersURL+id+"/wait?condition=not-running" {
				t.Errorf("unexpected wait %s %s", r.Method, r.URL)
			}
			return &http.Response{StatusCode: test.code, Body: io.NopCloser(strings.NewReader(test.body))}, nil
		})}
		if _, ok := <-dockerExit(t.Context(), client, id); ok != test.wake {
			t.Fatal(test)
		}
	}
}

func TestExitConfirmation(t *testing.T) {
	for _, scenario := range []string{"notified", "stale", "missed", "already-exited", "replaced", "absent", "busy", "timeout"} {
		t.Run(scenario, func(t *testing.T) {
			synctest.Test(t, func(t *testing.T) {
				var trace StopTrace
				start := time.Now()
				app := &instance{ID: "source"}
				wake := make(chan struct{}, 1)
				switch scenario {
				case "stale":
					wake <- struct{}{}
				case "notified":
					go func() {
						time.Sleep(3 * time.Millisecond)
						wake <- struct{}{}
					}()
				}
				inspect := func(ctx context.Context) (*instance, error) {
					if scenario == "timeout" {
						<-ctx.Done()
						return nil, ctx.Err()
					}
					if scenario == "absent" {
						return nil, nil
					}
					if scenario == "replaced" {
						app.ID = "replaced"
					}
					if scenario == "already-exited" || time.Since(start) >= 3*time.Millisecond {
						app.State.Status = "exited"
					}
					return app, nil
				}
				unmounted := false
				err := trace.confirm(start, "source", wake, inspect, func() error {
					if app.ID != "source" || !app.stopped() {
						t.Fatal("unmounted without an authoritative exit")
					}
					if scenario == "busy" {
						return errors.New("busy")
					}
					unmounted = true
					time.Sleep(time.Millisecond)
					return nil
				})
				if scenario == "replaced" || scenario == "absent" || scenario == "busy" || scenario == "timeout" {
					if err == nil || unmounted {
						t.Fatal("accepted unsafe checkpoint", trace)
					}
					return
				}
				must(t, err)
				if !unmounted || trace.UnmountMS != trace.DockerMS+1 || scenario == "notified" && (!trace.Notified || trace.DockerMS != 3) ||
					scenario == "missed" && trace.DockerMS != 25 || scenario == "stale" && trace.Inspections < 3 {
					t.Fatal(trace)
				}
			})
		})
	}
}
