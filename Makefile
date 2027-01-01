.PHONY: setup test lint types
.PHONY: prepare-96 prepare-98 prepare-99 prepare-all
.PHONY: decompile-96 decompile-98 decompile-99 decompile-all
.PHONY: decompile-sections-96 decompile-sections-98 decompile-sections-99 decompile-sections-all

# One-time setup of a virtualenv with the dev tools (pytest, ruff, mypy). Homebrew's Python refuses `pip install`
# outside a venv, so the targets below use .venv automatically when it exists.
setup:
	python3 -m venv .venv
	.venv/bin/python -m pip install --upgrade pip
	.venv/bin/python -m pip install -e ".[dev]"

PYTHON := $(if $(wildcard .venv/bin/python),.venv/bin/python,python)

# The test suite (about a minute).
test:
	$(PYTHON) -m pytest -q

# Every module must compile and pass the pyflakes rules configured in pyproject.toml (ruff, or pyflakes alone as the
# fallback); without either tool the target fails and points at `make setup`, so a green run always means checked.
lint:
	$(PYTHON) -m compileall -q hermes_decompiler hermes_disassembler scripts tests
	@if $(PYTHON) -m ruff --version >/dev/null 2>&1; then $(PYTHON) -m ruff check hermes_decompiler hermes_disassembler scripts tests; \
	elif $(PYTHON) -m pyflakes --version >/dev/null 2>&1; then $(PYTHON) -m pyflakes hermes_decompiler hermes_disassembler scripts; \
	else echo "ruff/pyflakes not installed: run make setup (compile check passed)"; exit 1; fi

# Type check: no issues since docs/FINDINGS.md F-381 (2026-12-05); any new one fails the run.
types:
	$(PYTHON) -m mypy

# hermes-disassembler | hermes-dec
DISASSEMBLER ?= hermes-disassembler

# --------------------------------------------------
# Prepare bytecode
# --------------------------------------------------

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

prepare-96: VERSION=96
prepare-96: FUNCTION_RANGES=15042..15216
prepare-96: prepare

prepare-98: VERSION=98
prepare-98: FUNCTION_RANGES=9446..9542 12469..12489 13737..13746
prepare-98: prepare

prepare-99: VERSION=99
prepare-99: FUNCTION_RANGES=10366..10462
prepare-99: prepare

prepare-all:
	$(MAKE) prepare-96
	$(MAKE) prepare-98
	$(MAKE) prepare-99

# --------------------------------------------------
# Decompile bytecode
# --------------------------------------------------

decompile:
	## Decompile sections
	PYTHONPATH=. python scripts/decompile_sections.py \
		-i apps/demo/fixtures/$(VERSION)/sections \
		-o apps/demo/fixtures/$(VERSION)/results

decompile-96:
	$(MAKE) VERSION=96 decompile

decompile-98:
	$(MAKE) VERSION=98 decompile

decompile-99:
	$(MAKE) VERSION=99 decompile

decompile-all:
	$(MAKE) decompile-96
	$(MAKE) decompile-98
	$(MAKE) decompile-99

# --------------------------------------------------
# Decompile sections
# --------------------------------------------------

# Every log line of the run is printed as it comes (WARNING and above); at the end the number of `WARNING  |` lines is
# printed, then the elapsed time. The exit status is the decompiler's, not `tee`'s or `grep`'s.
define DECOMPILE_SECTIONS
	@echo ""
	@echo "========================================"
	@echo " Hermes $(1) - Decompile Sections"
	@echo "========================================"
	@log=$$(mktemp); status=$$(mktemp); start=$$(date +%s); \
	{ PYTHONPATH=. python scripts/decompile_sections.py \
		-i ./apps/testy/$(1)/output/sections/ \
		-o ./apps/testy/$(1)/output/results/ \
		--log-level WARNING; echo $$? > $$status; } 2>&1 | tee $$log; \
	count=$$(grep -c 'WARNING  |' $$log || true); \
	elapsed=$$(( $$(date +%s) - start )); \
	echo ""; echo "WARNING count: $$count"; \
	printf "Elapsed: %dm %02ds\n" $$((elapsed / 60)) $$((elapsed % 60)); \
	code=$$(cat $$status); rm -f $$log $$status; exit $$code
endef

decompile-sections-96:
	$(call DECOMPILE_SECTIONS,96)

decompile-sections-98:
	$(call DECOMPILE_SECTIONS,98)

decompile-sections-99:
	$(call DECOMPILE_SECTIONS,99)

decompile-sections-all:
	$(MAKE) decompile-sections-96
	$(MAKE) decompile-sections-98
	$(MAKE) decompile-sections-99
