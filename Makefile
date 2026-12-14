VENV ?= .venv
PY := $(VENV)/bin/python
# Node: ~/Workspace/tools/node/bin if present, else node/npm from PATH (override with NODE_BIN=...)
NODE_BIN ?= $(wildcard $(HOME)/Workspace/tools/node/bin)
# API port for `make web-dev` (the Vite proxy target); must match `aicdo serve --port`
AICDO_PORT ?= 8790
AICDO_API_URL ?= http://127.0.0.1:$(AICDO_PORT)
# UI the layout check drives (vite dev server by default; or `aicdo serve` with a built UI)
AICDO_UI_URL ?= http://127.0.0.1:5173/
WEB_ENV = $(if $(wildcard $(NODE_BIN)),PATH=$(NODE_BIN):$$PATH )npm_config_cache=$(CURDIR)/web/.npm-cache

.PHONY: venv install test lint typecheck fmt web-install web-build web-dev web-test web-overflow-check

venv:
	python3 -m venv $(VENV)

install: venv
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -e . pytest pytest-asyncio respx ruff mypy types-pyyaml

test:
	$(PY) -m pytest -q -m "not requires_klayout and not requires_magic and not requires_xschem and not requires_netgen and not requires_aicl_copilot_studio and not requires_analace_kernel and not requires_glayout and not requires_align and not requires_magical and not requires_bag and not requires_virtuoso and not requires_ngspice and not requires_xyce and not requires_vacask"
	@if [ -d web/node_modules ]; then $(MAKE) --no-print-directory web-test; fi

lint:
	$(PY) -m ruff check src tests

typecheck:
	$(PY) -m mypy

fmt:
	$(PY) -m ruff format src tests
	$(PY) -m ruff check --fix src tests

web-install:
	cd web && $(WEB_ENV) npm install

web-build:
	cd web && $(WEB_ENV) npm run build

web-dev:
	cd web && AICDO_API_URL=$(AICDO_API_URL) $(WEB_ENV) npm run dev

web-test:
	cd web && $(WEB_ENV) npx tsc -b --noEmit && $(WEB_ENV) npx vitest run

# Layout invariants of the stage workspace in headless Chrome (no horizontal page scroll, panes keep their share,
# overflow scrolls inside its box) against a served UI with at least one design; not part of `make test`.
web-overflow-check:
	cd web && AICDO_UI_URL=$(AICDO_UI_URL) $(WEB_ENV) node scripts/check-overflow.mjs $(OVERFLOW_ARGS)
