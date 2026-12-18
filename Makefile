.PHONY: help install install-deps format check check-public-tree lint lint-python lint-tui test test-python test-retained test-tui rincodebench-smoke rincodebench rincodebench-reproduce rincodebench-scorecard-estimate rincodebench-scorecard-ship rincodebench-scorecard-score rincodebench-runtime-scheduler rincodebench-runtime-tools rincodebench-runtime-live-plan rincodebench-runtime-live-run rincodebench-runtime-live-verify rincodebench-call-efficiency-plan rincodebench-call-efficiency-preflight rincodebench-call-efficiency-run rincodebench-call-efficiency-verify rincodebench-tracing-plan rincodebench-tracing-run rincodebench-tracing-verify verify-channels verify-evolver verify-turn-evidence build build-tui release-dist check-commits check-pr-title check-large-files ci clean

PYTHON ?= python3
PYTHON_LINT_TARGETS ?= scripts/check_commit_file.py scripts/check_commit_messages.py scripts/check_pr_title.py scripts/check_large_files.py scripts/commit_lint.py tests/test_commit_lint.py tests/test_large_file_check.py
COMMIT_RANGE ?= origin/main..HEAD
RINCODE_CALL_EFFICIENCY_OUTPUT ?= .rincode/evidence/call-efficiency-cost-current
RINCODE_TRACING_OUTPUT ?= .rincode/evidence/tracing-overhead-current

help:
	@echo "Targets:"
	@echo "  review-demo    Open an offline repair in an isolated desktop profile"
	@echo "  review-replay  Replay the catalog fix and inspect it in the desktop (runs local code)"
	@echo "  review-feishu  Compare a rejected model diff with a verified fix (runs local code)"
	@echo "  review-check   Run the local CLI, history, stress and desktop review gates"
	@echo "  review-stress  Exercise multiprocess admission and decisions with a stub"
	@echo "  review-vm      Run the opt-in BoxLite tests with RINCODE_TEST_VM_IMAGE"
	@echo "  gateway-check  Exercise admission, cancellation and busy feedback"
	@echo "  gateway-burst  Compare the same synthetic burst with and without admission limits"
	@echo "  install        Install Python deps, Node deps, and git hooks"
	@echo "  install-deps   Install Python deps only (CI uses this)"
	@echo "  format         Format Python sources"
	@echo "  check          Run the complete local deterministic acceptance gate"
	@echo "  check-public-tree Fail if internal material crosses the publication boundary"
	@echo "  lint           Run Python and TUI lint gates"
	@echo "  lint-python    Ruff-check the current lint target set"
	@echo "  lint-tui       TypeScript lint + RPC drift check"
	@echo "  test           Run focused Python checks and TUI tests"
	@echo "  test-retained  Run the deterministic Python suite without opt-in tests"
	@echo "  rincodebench-smoke Run the credential-free RinCodeBench gate"
	@echo "  rincodebench-runtime-scheduler Run deterministic scheduler A/B experiments"
	@echo "  rincodebench-runtime-tools Run the Tool scheduler A/B microbenchmark"
	@echo "  rincodebench-runtime-live-plan Freeze the real-Agent scheduler plan and spend ceiling"
	@echo "  rincodebench-runtime-live-run Run the approved real-Agent scheduler experiment"
	@echo "  rincodebench-runtime-live-verify Rebuild live scheduler metrics from raw Turn records"
	@echo "  rincodebench-call-efficiency-plan Freeze the current integrated cost campaign plan"
	@echo "  rincodebench-call-efficiency-preflight Verify live DeepSeek prompt-cache behavior"
	@echo "  rincodebench-call-efficiency-run Run or resume the approved 72-Trial cost campaign"
	@echo "  rincodebench-call-efficiency-verify Rebuild cost evidence without Provider calls"
	@echo "  rincodebench-tracing-plan Print the 1,000-pair Runtime tracing plan"
	@echo "  rincodebench-tracing-run Run or resume the deterministic tracing on/off campaign"
	@echo "  rincodebench-tracing-verify Rebuild tracing metrics and verify raw trace receipts"
	@echo "  rincodebench      Run the frozen RinCodeBench calibration and formal campaign"
	@echo "  rincodebench-reproduce Run or reuse every Scorecard track and render one report"
	@echo "  rincodebench-scorecard-estimate Print the current Scorecard worst-case budget"
	@echo "  rincodebench-scorecard-ship Run the current Context and Tool/MCP Scorecard campaign"
	@echo "  rincodebench-scorecard-score Compute the multidimensional diagnostic score"
	@echo "  verify-channels Run the deterministic V-C0 contract and V-S0 security Channel gates"
	@echo "  verify-evolver Run the deterministic V-E0 Evolver gate"
	@echo "  verify-turn-evidence Run the deterministic V-TE0 turn-correlation gate"
	@echo "  release-dist   Build and verify a publishable wheel and source archive"
	@echo "  check-commits  Validate Conventional Commit subjects"
	@echo "  check-pr-title Validate the PR title in PR_TITLE"
	@echo "  check-large-files Validate PR files avoid blocked assets and size bloat"
	@echo "  ci             Run the local CI gate"
	@echo "  clean          Remove generated caches and build output"

install-deps:
	uv sync --frozen --extra dev --dev

.PHONY: review-demo review-replay review-feishu review-check review-core review-stress review-vm
.PHONY: gateway-check gateway-burst
GATEWAY_TESTS = tests/test_spine_admission.py tests/test_gateway_pressure.py
GATEWAY_PYTHON = rincode/spine/admission.py rincode/spine/scheduler.py rincode/spine/__init__.py \
	rincode/config/schema.py rincode/cli/_gateway_spine.py rincode/cli/gateway_commands.py \
	scripts/stress_gateway.py $(GATEWAY_TESTS)
GATEWAY_BURST ?= 10000
REVIEW_TESTS = tests/test_maintenance_generation.py tests/test_maintenance_acceptance.py \
	tests/test_review_workflow.py tests/test_review_gate.py tests/test_review_cases.py tests/test_review_vm.py \
	tests/test_sandbox_unit.py tests/test_public_release_tree.py tests/test_token_wise_pricing.py
REVIEW_PYTHON = rincode/maintenance benchmarks/repair_gate rincode/cli/desktop_changes.py rincode/cli/maintenance_commands.py \
	rincode/call_efficiency/model_catalog_cache.py rincode/sandbox/_runtime.py rincode/sandbox/boxlite_executor.py \
	rincode/channels/adapters/feishu/channel.py tests/test_channels_feishu.py \
	scripts/prepare_review_cases.py scripts/stress_review.py scripts/check_public_tree.py tests/fixtures/review $(REVIEW_TESTS)
REVIEW_WORKERS ?= 8
REVIEW_ROUNDS ?= 20
REVIEW_VERIFY_RUNS ?= 1

# These gates run against a prepared dev environment, without syncing or contacting a model.
review-demo:
	npm --prefix ui-desktop run demo:changes

review-replay:
	npm --prefix ui-desktop run demo:changes -- --catalog --trust-local

review-feishu:
	npm --prefix ui-desktop run demo:changes -- --feishu --trust-local

review-core:
	uv run --no-sync ruff check $(REVIEW_PYTHON)
	uv run --no-sync ruff format --check $(REVIEW_PYTHON)
	uv run --no-sync pytest -q --strict-markers $(REVIEW_TESTS)

review-stress:
	uv run --no-sync python scripts/stress_review.py --workers $(REVIEW_WORKERS) --rounds $(REVIEW_ROUNDS) --verification-runs $(REVIEW_VERIFY_RUNS)

review-vm:
	uv run --no-sync pytest -q --strict-markers -m real_vm tests/test_review_vm.py

gateway-check:
	uv run --no-sync ruff check $(GATEWAY_PYTHON)
	uv run --no-sync ruff format --check $(GATEWAY_PYTHON)
	uv run --no-sync pytest -q --strict-markers $(GATEWAY_TESTS) tests/test_spine_scheduler*.py \
		tests/test_cli_gateway*.py tests/test_cli_cron_handler.py tests/test_runtime_host_contracts.py

gateway-burst:
	uv run --no-sync python scripts/stress_gateway.py --requests $(GATEWAY_BURST) --unlimited
	uv run --no-sync python scripts/stress_gateway.py --requests $(GATEWAY_BURST)

review-check: review-core
	uv run --no-sync pytest -q --strict-markers -m external_runtime tests/test_review_cases.py tests/test_review_gate.py
	uv run --no-sync pytest -q --strict-markers -W error::RuntimeWarning tests/test_channels_feishu.py
	$(MAKE) review-stress
	npm --prefix ui-desktop run type-check
	npm --prefix ui-desktop test
	npm --prefix ui-desktop run test:changes
	node ui-desktop/scripts/verify-changes.cjs --catalog
	node ui-desktop/scripts/verify-changes.cjs --feishu

install: install-deps
	uv run pre-commit install
	uv run pre-commit install --hook-type commit-msg
	npm ci
	npm ci --prefix ui-tui

format:
	uv run --extra dev ruff format rincode scripts tests

check: check-public-tree lint build test-retained test-tui

check-public-tree:
	uv run python scripts/check_public_tree.py

lint: lint-python lint-tui

lint-python:
	uv run --extra dev ruff check $(PYTHON_LINT_TARGETS)
	uv run --extra dev ruff format --check $(PYTHON_LINT_TARGETS)

lint-tui:
	npm run lint --prefix ui-tui
	npm run lint:rpc --prefix ui-tui
	npm run lint:rpc-surface --prefix ui-tui
	npm run type-check --prefix ui-tui

test: test-python test-tui

test-python:
	uv run --extra dev pytest tests/test_commit_lint.py tests/test_large_file_check.py tests/test_cli_smoke.py tests/test_litellm_setup.py -q

test-retained: build-tui
	uv run --frozen --all-extras --exact pytest tests -q --strict-markers -m 'not (real_llm or llm_judge or real_vm or real_channel or external_runtime or e2e)'

rincodebench-smoke:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench --mode smoke

rincodebench:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench --mode ship

rincodebench-reproduce:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.reproduce

.PHONY: rincodebench-engineering-preflight rincodebench-engineering-verify
rincodebench-engineering-preflight:
	@test -n "$$RINCODE_ENGINEERING_OUTPUT" || (echo "RINCODE_ENGINEERING_OUTPUT must name a new evidence directory" >&2; exit 2)
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.engineering_campaign \
		--mode offline --source-root . --output-root "$$RINCODE_ENGINEERING_OUTPUT"

rincodebench-engineering-verify:
	@test -n "$$RINCODE_ENGINEERING_OUTPUT" || (echo "RINCODE_ENGINEERING_OUTPUT must name an existing evidence directory" >&2; exit 2)
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.engineering_campaign \
		--mode verify --output-root "$$RINCODE_ENGINEERING_OUTPUT"

rincodebench-scorecard-estimate:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.scorecard_campaign estimate

rincodebench-scorecard-ship:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.scorecard_campaign ship \
		$(if $(RINCODE_SCORECARD_RUNTIME_EVIDENCE),--runtime-evidence "$(RINCODE_SCORECARD_RUNTIME_EVIDENCE)",)

rincodebench-scorecard-score:
	@test -n "$$RINCODE_SCORECARD_FORMAL_SUMMARY" || (echo "RINCODE_SCORECARD_FORMAL_SUMMARY is required" >&2; exit 2)
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.scorecard \
		--formal-summary "$$RINCODE_SCORECARD_FORMAL_SUMMARY" \
		$(if $(RINCODE_SCORECARD_RUNTIME_EVIDENCE),--runtime-evidence "$(RINCODE_SCORECARD_RUNTIME_EVIDENCE)",) \
		$(if $(RINCODE_SCORECARD_TOKENWISE_REPORT),--tokenwise-report "$(RINCODE_SCORECARD_TOKENWISE_REPORT)",) \
		$(if $(RINCODE_SCORECARD_PREREGISTERED),--scoring-spec-preregistered,)

rincodebench-runtime-scheduler:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.packs.runtime.scheduler_experiments

rincodebench-runtime-tools:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.packs.runtime.tool_execution_experiments

rincodebench-runtime-live-plan:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.packs.runtime.live_scheduler_experiment plan

rincodebench-runtime-live-run:
	@test -n "$$RINCODE_LIVE_PERF_APPROVAL_DIGEST" || (echo "RINCODE_LIVE_PERF_APPROVAL_DIGEST is required" >&2; exit 2)
	@test -n "$$RINCODE_LIVE_PERF_APPROVED_CNY" || (echo "RINCODE_LIVE_PERF_APPROVED_CNY is required" >&2; exit 2)
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.packs.runtime.live_scheduler_experiment run \
			--approval-digest "$$RINCODE_LIVE_PERF_APPROVAL_DIGEST" \
			--approved-cny "$$RINCODE_LIVE_PERF_APPROVED_CNY"

rincodebench-runtime-live-verify:
	@test -n "$$RINCODE_LIVE_PERF_EVIDENCE" || (echo "RINCODE_LIVE_PERF_EVIDENCE is required" >&2; exit 2)
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.packs.runtime.live_scheduler_experiment verify \
			--evidence "$$RINCODE_LIVE_PERF_EVIDENCE"

rincodebench-call-efficiency-plan rincodebench-call-efficiency-preflight rincodebench-call-efficiency-run rincodebench-call-efficiency-verify:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.tokenwise_cost_campaign \
		--mode $(if $(filter rincodebench-call-efficiency-run,$@),formal,$(patsubst rincodebench-call-efficiency-%,%,$@)) \
		--output-root "$(RINCODE_CALL_EFFICIENCY_OUTPUT)" \
		$(if $(filter rincodebench-call-efficiency-preflight rincodebench-call-efficiency-run,$@),--execute-paid-campaign,)

rincodebench-tracing-plan rincodebench-tracing-run rincodebench-tracing-verify:
	uv run --frozen --all-extras --exact python -m benchmarks.rincodebench.packs.tracing.overhead_experiment \
		$(patsubst rincodebench-tracing-%,%,$@) \
		--output-root "$(RINCODE_TRACING_OUTPUT)" \
		$(if $(RINCODE_TRACING_COMMIT),--rincode-commit "$(RINCODE_TRACING_COMMIT)",)

test-tui:
	npm test --prefix ui-tui

verify-channels:
	uv run --frozen --all-extras --exact python scripts/verify_channels.py \
		--output-root .rincode/evidence/channels

verify-turn-evidence:
	uv run --frozen --all-extras --exact python scripts/verify_turn_evidence.py \
		--output-root .rincode/evidence/turns

verify-evolver:
	uv run --frozen --all-extras --exact pytest \
		tests/test_cli_evolve_commands.py \
		tests/test_evolver_*.py \
		tests/test_appworld_precheck.py \
		tests/test_appworld_sandbox.py \
		tests/integration/test_evolver_lifecycle_e2e.py \
		-q --strict-markers

build: build-tui

build-tui:
	npm run build --prefix ui-tui

release-dist:
	@test -n "$$RINCODE_RELEASE_OUTPUT" || (echo "RINCODE_RELEASE_OUTPUT is required and must name an empty directory outside the checkout" >&2; exit 2)
	uv run --frozen --all-extras --exact python scripts/verify_distribution.py \
		--output-root "$$RINCODE_RELEASE_OUTPUT" \
		--entrypoint rincode \
		--extras base,channel-feishu,channel-qq,channel-wecom,channels,sandbox

check-commits:
	npx commitlint --from origin/main --to HEAD --config commitlint.config.cjs
	PYTHONPATH=. uv run --extra dev python scripts/check_commit_messages.py $(COMMIT_RANGE)

check-pr-title:
	PYTHONPATH=. uv run --extra dev python scripts/check_pr_title.py

check-large-files:
	PYTHONPATH=. uv run --extra dev python scripts/check_large_files.py $(COMMIT_RANGE)

ci: lint test build

clean:
	rm -rf .pytest_cache .ruff_cache .uv-cache .mypy_cache htmlcov dist build
	rm -rf ui-tui/dist ui-tui/coverage ui-tui/.vitest-cache ui-tui/packages/hermes-ink/dist
	find . -type d -name __pycache__ -prune -exec rm -rf {} +
