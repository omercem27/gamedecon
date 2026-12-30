# GameDecon build and checks. `python3 -m gamedecon run` also builds the tools on first use.
#
#   make          build the Swift tools into bin/
#   make demo     generate the demo recording and analyse it into demo/out
#   make test     unit tests (no video needed)
#   make check    everything: demo, classic regression, speed-up proofs, end-to-end tests of both ways
#   make bench    speed of each way of reading text, on a full-width demo
#   make clean    remove bin/ and demo/

# Each tool is swift/<tool>/main.swift plus the shared helpers in swift/common/.
# No -suppress-warnings: every tool must compile without warnings.
SWIFTC ?= swiftc -O
COMMON = $(wildcard swift/common/*.swift)
TOOLS = bin/scan bin/grab bin/clip bin/audio bin/extract bin/ocr bin/zoom
DEMO_VIDEOS = demo/demo_part1.mp4 demo/demo_part2.mp4
DEMO_RULES = examples/rules.example.json

all: $(TOOLS) bin/make_demo_video

bin/%: swift/%/main.swift $(COMMON)
	@mkdir -p bin
	$(SWIFTC) $(COMMON) $< -o $@

bin/make_demo_video: examples/make_demo_video.swift
	@mkdir -p bin
	$(SWIFTC) $< -o $@

bin/selftest: swift/selftest/main.swift $(COMMON)
	@mkdir -p bin
	$(SWIFTC) $(COMMON) $< -o $@

demo: all
	bin/make_demo_video demo --parts 2
	python3 -m gamedecon run $(DEMO_VIDEOS) --rules $(DEMO_RULES) --out demo/out

test: bin/selftest
	bin/selftest
	python3 -m unittest discover -s tests -v

check: demo test
	python3 tools/check_answers.py
	bin/make_demo_video demo --script classic
	python3 -m gamedecon run demo/demo_classic.mp4 --rules tests/fixtures/classic/rules.json --out demo/out_classic
	python3 tools/check_demo.py
	python3 -m gamedecon verify $(DEMO_VIDEOS) --rules $(DEMO_RULES) --out demo/verify_quick --quick
	python3 -m gamedecon verify $(DEMO_VIDEOS) --rules $(DEMO_RULES) --out demo/verify_fps1 --fps 1 --expect-different

bench: all
	bin/make_demo_video demo/bench --parts 1 --scale 2.1667
	python3 tools/bench.py demo/bench/demo.mp4 --rules $(DEMO_RULES)

clean:
	rm -rf bin demo

.PHONY: all demo test check bench clean
