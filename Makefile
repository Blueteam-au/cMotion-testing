.PHONY: check test test-go test-python check-patches build bench guest
export CMOTION_SRC
runner = python3 -B tools/cmotion.py

check: test check-patches
	test -z "$$(gofmt -l tests/go)"
	git diff --check

test: test-go test-python

test-go:
	$(runner) test -race -vet=all

test-python:
	python3 -B -m unittest discover -s tests/live -p 'test_*.py'

check-patches:
	$(runner) check-patches

build:
	$(runner) build

bench:
	$(runner) test -run '^$$' -bench . -benchmem $(BENCHFLAGS)

guest:
	@test -n "$(OUT)" || { echo 'Usage: make guest OUT=/path/to/new-directory' >&2; exit 1; }
	$(runner) guest "$(OUT)"
