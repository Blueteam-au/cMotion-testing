package migration

import (
	"io"
	"net/http"
	"strings"
	"testing"
)

func TestStagedReceiverRequiresFenceBeforeContinue(t *testing.T) {
	for _, fail := range []string{"", "b.restore", "b.resume-target", "b.probe"} {
		t.Run("lost-"+fail, func(t *testing.T) {
			c, m := fixture(t)
			c.cfg.Migration.StageStopped = true
			m.failAfter = fail
			err := startMove(t, c, false)
			if (err == nil) != (fail == "") {
				t.Fatal(err)
			}
			must(t, c.load())
			if fail == "" {
				if !c.state.Last.Policy.StageStopped || !strings.Contains(strings.Join(m.events, " "),
					"a.fenced b.restore a.fenced b.resume-target b.probe b.activate") {
					t.Fatal(m.events)
				}
				return
			}
			if fail != "b.restore" && c.state.Active.Phase != "staged" {
				t.Fatal(c.state.Active)
			}
			m.failAfter = ""
			m.events = nil
			must(t, c.recover())
			if !strings.HasPrefix(strings.Join(m.events, " "), "b.discard a.resume") || m.owner != "a" || m.route != "a" {
				t.Fatal(m.events)
			}
		})
	}
}

func TestStoppedIsNotDockerRunningOrTracingStop(t *testing.T) {
	if !signalStopped("Name:\tworker\nState:\tT (stopped)\nPid:\t10\n") {
		t.Fatal("stopped state not detected")
	}
	for _, status := range []string{"", "State:", "Name:\tT\nState:\tS", "State: t (tracing stop)", "State: R", "State: Tfoo"} {
		if signalStopped(status) {
			t.Fatal(status)
		}
	}
	for _, n := range []*node{{}, {source: true}, {reserved: true, h: hello{StageStopped: true}}} {
		if n.resumeTarget() == nil {
			t.Fatal("unstaged receiver resumed")
		}
	}
}

func TestSignalOnlyTheInspectedContainer(t *testing.T) {
	id := strings.Repeat("1", 64)
	client := &http.Client{Transport: roundTrip(func(r *http.Request) (*http.Response, error) {
		if r.Method != http.MethodPost || r.URL.String() != containersURL+id+"/kill?signal=SIGCONT" {
			t.Fatal(r.Method, r.URL)
		}
		return &http.Response{StatusCode: http.StatusNoContent, Body: io.NopCloser(strings.NewReader(""))}, nil
	})}
	must(t, containerAction(client, id, "kill?signal=SIGCONT"))
}
