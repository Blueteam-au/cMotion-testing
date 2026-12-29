//go:build linux && (amd64 || arm64)

package migration

import (
	"context"
	"errors"
	"os"
	"os/exec"
	"syscall"
	"testing"
	"time"
	"unsafe"
)

func TestPidfdNotification(t *testing.T) {
	ctx, cancel := context.WithTimeout(t.Context(), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "sh", "-c", "read -r value || exit 0")
	in, err := cmd.StdinPipe()
	must(t, err)
	must(t, cmd.Start())
	fd, err := openProcess(cmd.Process.Pid)
	if err != nil {
		in.Close()
		cmd.Wait()
		if errors.Is(err, syscall.ENOSYS) || errors.Is(err, syscall.EPERM) {
			t.Skip(err)
		}
		t.Fatal(err)
	}
	defer fd.Close()
	done := make(chan bool, 1)
	go func() { done <- exited(ctx, fd) }()
	must(t, in.Close())
	must(t, cmd.Wait())
	if !<-done {
		t.Fatal("missing child exit event")
	}
}

// Restrict advice to a fresh, aligned 2 MiB slice of the test's own RAM.
// Some CI seccomp profiles or kernels do not permit process_madvise.
func TestSelfCollapse(t *testing.T) {
	fd, err := openProcess(os.Getpid())
	if err != nil {
		t.Skip(err)
	}
	defer fd.Close()
	buf, err := syscall.Mmap(-1, 0, 4*mib, syscall.PROT_READ|syscall.PROT_WRITE, syscall.MAP_PRIVATE|syscall.MAP_ANON)
	must(t, err)
	defer syscall.Munmap(buf)
	for i := range buf {
		buf[i] = byte(i + 1)
	}
	start := uint64(uintptr(unsafe.Pointer(&buf[0])))
	aligned := (start + 2*mib - 1) &^ (2*mib - 1)
	err = collapse(fd, aligned, 2*mib)
	if err != nil {
		if errors.Is(err, syscall.EPERM) || errors.Is(err, syscall.EACCES) || errors.Is(err, syscall.ENOSYS) ||
			errors.Is(err, syscall.EINVAL) || errors.Is(err, syscall.EAGAIN) || errors.Is(err, syscall.ENOMEM) {
			t.Skip(err)
		}
		t.Fatal(err)
	}
	for i, b := range buf {
		if b != byte(i+1) {
			t.Fatal("memory changed", i)
		}
	}
}
