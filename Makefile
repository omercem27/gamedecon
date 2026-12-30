# GameDecon build and checks. `python3 -m gamedecon` also builds the tools on first use.
#
#   make          build the Swift tools into bin/
#   make demo     generate the demo recording and the exact script of what is in it
#   make test     unit tests and the Swift self-test
#   make check    everything: demo, tests, and the way from the demo recording to its workbook
#   make bench    speed of reading text, on a full-width demo
#   make clean    remove bin/ and demo/

# Each tool is swift/<tool>/main.swift plus the shared helpers in swift/common/.
# No -suppress-warnings: every tool must compile without warnings.
SWIFTC ?= swiftc -O
COMMON = $(wildcard swift/common/*.swift)

all: bin/scan bin/grab bin/clip

bin/%: swift/%/main.swift $(COMMON)
	@mkdir -p bin
	$(SWIFTC) $(COMMON) $< -o $@

bin/make_demo_video: examples/make_demo_video.swift
	@mkdir -p bin
	$(SWIFTC) $< -o $@

demo: bin/make_demo_video
	bin/make_demo_video demo

test: all bin/selftest
	bin/selftest
	python3 -m unittest discover -s tests -v

check: demo test
	python3 tools/check_answers.py

bench: all bin/ocr_files bin/make_demo_video
	bin/make_demo_video demo/bench --scale 2.1667
	python3 tools/bench.py demo/bench/demo_part1.mp4 demo/bench/demo_part2.mp4

clean:
	rm -rf bin demo

.PHONY: all demo test check bench clean
