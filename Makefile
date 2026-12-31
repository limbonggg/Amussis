.PHONY: \
	ci \
	check-tools \
	check-build-tools \
	setup \
	ci-fast \
	lint \
	typecheck \
	arch \
	arch-timing \
	ci-contracts \
	integration-roslyn \
	tests \
	tests-full \
	tests-py313 \
	scan-blobs \
	sync-docs \
	package-smoke \
	install-hooks \
	install-ci-tools \
	install-full-tools

# Cross-platform helpers. `package-smoke` runs on Linux in CI and stays
# Linux-only there; these keep it runnable from Git-bash on Windows, which is
# the only `make` available on that platform.
ifeq ($(OS),Windows_NT)
VENV_BIN := Scripts
else
VENV_BIN := bin
endif
RM_RF := rm -rf

# Gate targets (`check-tools`, `lint`, `typecheck`, `arch`) must run inside the
# project venv: prepend `.venv/bin` (`.venv/Scripts` on Windows) so bare
# `python` resolves to the venv interpreter and `LINT_IMPORTS` (a `:=` shell
# expansion below this line) derives a real console-script path. Harmless when
# `.venv` does not exist yet.
export PATH := $(CURDIR)/.venv/$(VENV_BIN):$(PATH)

PIP := python -m pip
LINT_IMPORTS := $(shell python -c "import pathlib,sys; print(pathlib.Path(sys.executable).with_name('lint-imports'))")
IMPORTLINTER_CONFIG ?= .github/importlinter.ini
PYTEST_XML ?=
PYTEST_XML_FLAG := $(if $(PYTEST_XML),--junitxml=$(PYTEST_XML),)
# Optional parallel/extra pytest arguments (e.g. `make tests PYTEST_WORKERS=auto`
# when pytest-xdist is installed, or `PYTEST_ARGS="-k foo"`). Passed via
# PYTEST_ADDOPTS so the `tests` target command line stays contract-identical to
# the Windows CI lane (`test_windows_pytest_invocation_matches_makefile_tests`).
PYTEST_WORKERS ?=
PYTEST_ARGS ?=
ifneq ($(strip $(PYTEST_WORKERS)$(PYTEST_ARGS)),)
export PYTEST_ADDOPTS := $(strip $(PYTEST_ADDOPTS) $(if $(PYTEST_WORKERS),-n $(PYTEST_WORKERS),) $(PYTEST_ARGS))
endif

sync-docs:
	mkdir -p amussis/data/global
	find amussis/data/global -maxdepth 1 -type f -name '*.md' -delete
	cp docs/SKILL.md docs/scoring.md amussis/data/global/

# Hooks live in the *common* gitdir. In a linked worktree `.git` is a file, so
# a hardcoded `.git/hooks` is "Not a directory"; `git rev-parse --git-path
# hooks` resolves the right directory in both layouts and honours
# core.hooksPath.
GIT_HOOKS_DIR := $(shell git rev-parse --git-path hooks 2>/dev/null || echo .git/hooks)

install-hooks:
	mkdir -p "$(GIT_HOOKS_DIR)"
	cp .githooks/pre-commit "$(GIT_HOOKS_DIR)/pre-commit"
	chmod +x "$(GIT_HOOKS_DIR)/pre-commit"
	@echo "Git hooks installed."

install-ci-tools: install-hooks
	$(PIP) install -r requirements/ci.txt
	$(PIP) install -e . -c requirements/ci.txt

install-full-tools: install-hooks
	$(PIP) install -r requirements/ci.txt
	$(PIP) install -e ".[full]" -c requirements/full.txt

# A check must not mutate the environment.  Gate targets depend on this;
# `make setup` is the one target allowed to install.
check-tools:
	@python -c "import importlib.util as u, sys; missing=[m for m in ('pytest','ruff','mypy','build','twine','importlinter') if u.find_spec(m) is None]; sys.exit('CI tools missing: ' + ', '.join(missing) + '. Run make setup once.') if missing else None"

check-build-tools:
	@python -c "import importlib.metadata as m, importlib.util as u, re, sys; from pathlib import Path; req=Path('requirements/ci.txt').read_text(encoding='utf-8'); pins=dict(re.findall(r'^([A-Za-z0-9_.-]+)==([^;\s]+)', req, re.M)); names=('build','twine','setuptools','wheel'); missing=[p for p in names if u.find_spec(p) is None]; sys.exit('Build tools missing: ' + ', '.join(missing) + '. Run make setup once.') if missing else None; unpinned=[p for p in names if not pins.get(p)]; sys.exit('Build tools unpinned in requirements/ci.txt: ' + ', '.join(unpinned)) if unpinned else None; bad=[f'{p}=={m.version(p)} (requirements/ci.txt pins {pins[p]})' for p in names if m.version(p) != pins[p]]; sys.exit('Build tools do not match requirements/ci.txt: ' + ', '.join(bad)) if bad else None"

setup: install-ci-tools

lint: check-tools
	ruff check .

typecheck: check-tools
	python -m mypy

arch: check-tools
	@if [ ! -f "$(IMPORTLINTER_CONFIG)" ]; then \
		echo "Missing $(IMPORTLINTER_CONFIG). Add import contracts before running arch gate."; \
		exit 1; \
	fi
	$(LINT_IMPORTS) --config $(IMPORTLINTER_CONFIG)

# Wall-clock budgets.  Deliberately not part of `arch`/`ci`: a
# slower runner is not a defect in this repository, so this must not be able to
# block a merge.  integration.yml runs it on a schedule.
arch-timing: check-tools
	pytest -q tools/arch/test_arch_timing.py

ci-contracts: check-tools
	pytest -q amussis/tests/ci/test_ci_contracts.py
	pytest -q amussis/tests/commands/test_lifecycle_transitions.py -k "assessment_then_score_when_no_review_followup"

integration-roslyn: check-tools
	pytest -q amussis/tests/lang/csharp/test_csharp_deps.py -k "roslyn"

tests: check-tools
	pytest -q $(PYTEST_XML_FLAG)

tests-full: check-tools
	pytest -q $(PYTEST_XML_FLAG)

# Same invocation as tests-full — the separate target exists so the
# tests-py313 workflow job binds to it explicitly (contract-pinned).
tests-py313: check-tools
	pytest -q $(PYTEST_XML_FLAG)

# Binaries, archives and encoded payloads. Standard library only: the CI job
# that runs this installs nothing first, so a third-party scanner could not.
scan-blobs:
	python .github/scripts/scan_blobs.py --all

package-smoke: check-build-tools
	$(RM_RF) dist .pkg-smoke
	python -m build --no-isolation
	twine check dist/*
	python -m venv .pkg-smoke
	. .pkg-smoke/$(VENV_BIN)/activate && \
		WHEEL=$$(python -c "import glob,os; print(max(glob.glob('dist/amussis-*.whl'), key=os.path.getmtime))") && \
		python -m pip install "$$WHEEL[full]" -c requirements/full.txt && \
		python -c "from importlib.resources import files; from pathlib import Path; docs=Path('docs'); names=['SKILL.md','scoring.md']; bundled=files('amussis.data.global'); missing=[name for name in names if not bundled.joinpath(name).is_file()]; assert not missing, f'missing bundled docs: {missing}'; mismatched=[name for name in names if bundled.joinpath(name).read_text(encoding='utf-8') != (docs / name).read_text(encoding='utf-8')]; assert not mismatched, f'mismatched bundled docs: {mismatched}'; extra=sorted(p.name for p in bundled.iterdir() if p.name.endswith('.md') and p.name not in names); assert not extra, f'extra bundled docs: {extra}'" && \
		python -c "import importlib.metadata as m,sys; extras=set(m.metadata('amussis').get_all('Provides-Extra') or []); required={'full','treesitter','python-security','scorecard'}; missing=required-extras; print('missing extras metadata:', sorted(missing)) if missing else None; sys.exit(1 if missing else 0)" && \
		python -c "import re,sys,zipfile; z=zipfile.ZipFile(sys.argv[1]); n=z.namelist(); z.close(); assert 'amussis/py.typed' not in n, 'py.typed must not ship in wheel'; leaked=sorted(p for p in n if p == 'amussis/tests' or p.startswith('amussis/tests/') or re.match(r'amussis/languages/[^/]+/tests/', p)); assert not leaked, f'test packages leaked: {leaked[:5]}'" "$$WHEEL" && \
		amussis --help > /dev/null
	$(RM_RF) .pkg-smoke

ci-fast: lint typecheck arch ci-contracts tests

ci: ci-fast tests-full package-smoke
