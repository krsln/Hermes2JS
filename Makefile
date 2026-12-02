.PHONY: prepare-96 prepare-98 decompile-96 decompile-98 test lint types

# The test suite (about a minute).
test:
	python -m pytest -q

# No linter is a runtime dependency: every module must at least compile, and ruff (pip install -e .[dev]) checks the
# pyflakes rules configured in pyproject.toml; pyflakes alone is the fallback.
lint:
	python -m compileall -q hermes_decompiler hermes_disassembler scripts tests
	@if python -m ruff --version >/dev/null 2>&1; then python -m ruff check hermes_decompiler hermes_disassembler scripts tests; \
	elif python -m pyflakes --version >/dev/null 2>&1; then python -m pyflakes hermes_decompiler hermes_disassembler scripts; \
	else echo "ruff/pyflakes not installed: compile check only"; fi

# Type check: exits non-zero until the errors of docs/FINDINGS.md F-381 are fixed (379 on 2026-12-02).
types:
	python -m mypy

# hermes-disassembler | hermes-dec
DISASSEMBLER ?= hermes-disassembler

prepare-96: VERSION=96
prepare-96: FUNCTION_RANGES=15042..15216
prepare-96: prepare

prepare-98: VERSION=98
prepare-98: FUNCTION_RANGES=9446..9542 12469..12489 13737..13746
prepare-98: prepare

prepare-99: VERSION=99
#prepare-99: FUNCTION_RANGES=9446..9542 12469..12489 13737..13746 ## todo
prepare-99: prepare

decompile-96: VERSION=96
decompile-96: decompile

decompile-98: VERSION=98
decompile-98: decompile

decompile-99: VERSION=99
decompile-99: decompile

prepare:
	## Step 1 — Disassemble
#	python scripts/run-hermes-disassembler.py \
#		apps/testy/$(VERSION)/index.android.bundle \
#		apps/testy/$(VERSION)/output/disassembler-output.hasm
ifeq ($(DISASSEMBLER),hermes-dec)
	python vendor/hermes-dec/src/hermes_dec/disassembly/hbc_disassembler.py \
		apps/testy/$(VERSION)/index.android.bundle \
		apps/testy/$(VERSION)/output/disassembler-output.hasm
else ifeq ($(DISASSEMBLER),hermes-disassembler)
	python scripts/run-hermes-disassembler.py \
		apps/testy/$(VERSION)/index.android.bundle \
		apps/testy/$(VERSION)/output/disassembler-output.hasm
else
	$(error Unknown DISASSEMBLER: $(DISASSEMBLER). Use 'hermes-disassembler' or 'hermes-dec')
endif

	## Step 2 — Split
	rm -rf apps/testy/$(VERSION)/output/sections
	python scripts/split_output_file.py \
		-i apps/testy/$(VERSION)/output/disassembler-output.hasm \
		-o apps/testy/$(VERSION)/output/sections

	## Step 3 — Copy sections to fixtures
	rm -f apps/demo/fixtures/$(VERSION)/sections/*
	$(foreach range,$(FUNCTION_RANGES),\
		cp apps/testy/$(VERSION)/output/sections/function_{$(range)}_*.hasm \
		   apps/demo/fixtures/$(VERSION)/sections/;)

decompile:
	## Decompile sections
	PYTHONPATH=. python scripts/decompile_sections.py \
		-i apps/demo/fixtures/$(VERSION)/sections \
		-o apps/demo/fixtures/$(VERSION)/results

