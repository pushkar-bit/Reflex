PYTHON ?= $(shell if [ -x .venv/bin/python ]; then echo .venv/bin/python; else echo python3; fi)
PYTHONPATH := src

.PHONY: help setup test test-unittest test-dashboard lint typecheck check status observe demo benchmark build-overlay build-dashboard dev

help:
	@echo "Project Reflex development commands:"
	@echo "  make setup            Create .venv and install package + dev extras"
	@echo "  make test             Run pytest if installed, otherwise unittest"
	@echo "  make test-unittest    Run stdlib unittest suite"
	@echo "  make lint             Run ruff linter (if installed)"
	@echo "  make typecheck        Run mypy strict checks (if installed)"
	@echo "  make check            Run test + lint + typecheck"
	@echo "  make status           Run Reflex CLI status summary"
	@echo "  make observe          Run observation-only concurrent runtime (2s fake)"
	@echo "  make demo             Run scripted safe fixture demo (correction, pointing, takeover, recipe)"
	@echo "  make benchmark        Run sequential vs concurrent benchmark suite + SVG chart"
	@echo "  make build-overlay    Compile native macOS Swift ghost cursor helper"
	@echo "  make build-dashboard  Typecheck and build React + TypeScript dashboard"
	@echo "  make dev              Build dashboard & start safe dry-run local stack"

setup:
	python3 -m venv .venv
	.venv/bin/pip install --upgrade pip
	.venv/bin/pip install -e ".[config,dev]"

test:
	@if $(PYTHON) -m pytest --version >/dev/null 2>&1; then \
		PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m pytest -v; \
	else \
		PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -v; \
	fi

test-unittest:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m unittest discover -s tests -v

test-dashboard:
	cd dashboard && npm test

lint:
	@if $(PYTHON) -m ruff --version >/dev/null 2>&1; then \
		$(PYTHON) -m ruff check src tests; \
	else \
		echo "ruff not installed; skipping lint"; \
	fi

typecheck:
	@if $(PYTHON) -m mypy --version >/dev/null 2>&1; then \
		$(PYTHON) -m mypy; \
	else \
		echo "mypy not installed; skipping typecheck"; \
	fi

check: test lint typecheck

status:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m reflex.cli status

observe:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m reflex.cli observe --backend fake --fps 30 --duration 2.0

demo:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m reflex.cli demo

benchmark:
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m reflex.benchmarks.report

build-overlay:
	mkdir -p build
	swiftc -O -framework AppKit -framework Foundation src/reflex/overlay/native/ghost_cursor_helper.swift -o build/ghost_cursor_helper

build-dashboard:
	cd dashboard && npm run build

dev: build-dashboard
	PYTHONPATH=$(PYTHONPATH) $(PYTHON) -m reflex.cli serve
