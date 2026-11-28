.PHONY: build test test-contracts test-contracts-structured test-candidate test-database-parity test-hardware-certification test-installer-isolation test-edu-sandbox-contracts test-edu-sandbox edu-sandbox-prepare edu-sandbox-request-license edu-sandbox-activate edu-sandbox-status edu-sandbox-reset edu-sandbox-expire edu-sandbox-reconcile edu-sandbox-purge edu-sandbox-certify test-edu test-edu-privacy test-edu-backup test-edu-hardware test-edu-load test-edu-accessibility test-edu-readiness test-edu-browser-journey test-phone-layout ctec-poc-preflight test-telemetry-contracts-structured test-telemetry-v2-smoke-structured verify-edu-live verify-backup test-security test-e2e test-coverage scan security security-structured security-operational security-audit security-secrets security-sast security-docker release-control-local-gate trusted-validation-gate test-practical-evidence test-promotion-workflow test-mutation-workflows test-registry-contract practical-evidence verify-practical-evidence verify bump release logs shell tokens help

PYTHON ?= python3
SECURITY_PYTHON ?= python3.11
CANDIDATE_PYTHON ?= python3.11
HARDWARE_PYTHON ?= $(CANDIDATE_PYTHON)
PHONE_LAYOUT_OUTPUT ?= artifacts/phone-390
EDU_SANDBOX_ARTIFACT_ROOT ?= artifacts/edu-sandbox
EDU_SANDBOX_ID ?=
EDU_RUN_ID ?= $(shell date -u +%Y%m%dT%H%M%SZ)-$(shell git rev-parse --short HEAD)
EDU_RUN_DIR ?= artifacts/edu-readiness/$(EDU_RUN_ID)
BACKUP_NAME ?= latest
HARDWARE_EVIDENCE_DIR ?=
SOURCE_RUN_DIR ?=
EXPECTED_SHA ?=
EVIDENCE_DIR ?=
PROMOTION_REQUEST ?=
VALIDATION_RUN_OBSERVATION ?=
PROMOTION_CONTEXT ?=

tokens: ## Regenerate design tokens (CSS + Swift) from design/tokens.json
	node design/generate.mjs

build: ## Build and start the container
	docker compose up -d --build

test: ## Run main + RBAC pytest suites (RBAC runs separately)
	docker exec odin python3 -c "import sqlite3; c=sqlite3.connect('/data/odin.db'); c.execute('DELETE FROM login_attempts'); c.commit(); c.close()" 2>/dev/null || true
	pytest tests/test_features.py tests/test_license.py tests/test_order_math.py tests/test_security.py -v --tb=short
	docker exec odin python3 -c "import sqlite3; c=sqlite3.connect('/data/odin.db'); c.execute('DELETE FROM login_attempts'); c.commit(); c.close()" 2>/dev/null || true
	pytest tests/test_rbac.py -v --tb=short
	@echo "Updating TEST_COUNT..."
	@pytest tests/test_features.py tests/test_license.py tests/test_order_math.py tests/test_security.py tests/test_rbac.py tests/test_printer_models.py --co -q 2>/dev/null | tail -1 | grep -oE '[0-9]+' | head -1 > TEST_COUNT

test-contracts: ## Run contract tests (module boundaries, no container required)
	$(PYTHON) -m pytest tests/test_contracts/ -v --tb=short

test-contracts-structured: ## Run contract tests with strict structured evidence
	$(PYTHON) -m ops.release_control.structured_targets contracts

test-candidate: ## Build and test one exact disposable ODIN candidate image
	$(CANDIDATE_PYTHON) -m ops.release_gate.runner

test-database-parity: ## Build and test SQLite/PostgreSQL parity twice with HTML evidence
	$(CANDIDATE_PYTHON) -m ops.database_parity.runner

test-hardware-certification: ## Run four-protocol code-controlled replay with HTML evidence
	$(HARDWARE_PYTHON) -m ops.hardware_certification.runner

test-installer-isolation: ## Exercise installer and updater with isolated owned Docker resources
	$(PYTHON) -m ops.release_control.installer_smoke

test-edu-sandbox-contracts: ## Run deterministic EDU sandbox lifecycle and productization contracts
	PYTHONPATH=backend:. $(CANDIDATE_PYTHON) ops/demo/run_junit_gate.py -- $(CANDIDATE_PYTHON) -m pytest tests/edu_sandbox tests/test_license.py tests/test_contracts/test_license_pop.py tests/test_contracts/test_demo_seed_edu.py -q --tb=short -o xfail_strict=true --junitxml={junit}

test-edu-sandbox: test-edu-sandbox-contracts ## Build, prepare, inspect, and purge an unlicensed exact-image EDU sandbox
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox.certify $(if $(EDU_SANDBOX_ID),--sandbox-id "$(EDU_SANDBOX_ID)",) --artifact-root "$(EDU_SANDBOX_ARTIFACT_ROOT)"

edu-sandbox-prepare: ## Prepare exact-image sandbox (EDU_SANDBOX_ID required)
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox prepare "$(EDU_SANDBOX_ID)"

edu-sandbox-request-license: ## Read key+nonce JSON from stdin and create signed handoff
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox request-license "$(EDU_SANDBOX_ID)"

edu-sandbox-activate: ## Read signed license from stdin and activate (EDU_EXPIRES_AT required)
	@test -n "$(EDU_SANDBOX_ID)" -a -n "$(EDU_EXPIRES_AT)" || (echo "EDU_SANDBOX_ID and EDU_EXPIRES_AT are required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox activate "$(EDU_SANDBOX_ID)" --expires-at "$(EDU_EXPIRES_AT)"

edu-sandbox-status: ## Inspect persisted and independently observed sandbox status
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox status "$(EDU_SANDBOX_ID)"

edu-sandbox-reset: ## Destructively reset mutable sandbox data with exact confirmation
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox reset "$(EDU_SANDBOX_ID)" --confirm "$(EDU_SANDBOX_ID)"

edu-sandbox-expire: ## Expire a sandbox lease with exact confirmation
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox expire "$(EDU_SANDBOX_ID)" --confirm "$(EDU_SANDBOX_ID)"

edu-sandbox-reconcile: ## Stop application/simulator when lease or license is expired
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox reconcile "$(EDU_SANDBOX_ID)"

edu-sandbox-purge: ## Purge exact owned sandbox resources with tombstone evidence
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox purge "$(EDU_SANDBOX_ID)" --confirm "$(EDU_SANDBOX_ID)"

edu-sandbox-certify: ## Run license-gated destructive full lifecycle certification
	@test -n "$(EDU_SANDBOX_ID)" || (echo "EDU_SANDBOX_ID is required" && exit 1)
	$(CANDIDATE_PYTHON) -m ops.edu_sandbox certify "$(EDU_SANDBOX_ID)" --confirm "$(EDU_SANDBOX_ID)"

test-edu: ## Run deterministic EDU backend, frontend, and Chromium release gate
	ADMIN_USERNAME=ci ADMIN_PASSWORD=ci $(PYTHON) ops/demo/run_junit_gate.py -- $(PYTHON) -m pytest \
		tests/test_license.py \
		tests/test_contracts/test_spa_auth_boundary.py \
		tests/test_contracts/test_edu_quota_gating.py \
		tests/test_contracts/test_demo_seed_edu.py \
		tests/test_contracts/test_demo_publisher_health.py \
		tests/test_contracts/test_managed_license.py \
		tests/test_contracts/test_license_preflight.py \
		tests/test_contracts/test_junit_gate.py \
		tests/test_contracts/test_demo_edu_manifests.py \
		-v --tb=short -o xfail_strict=true --junitxml={junit}
	$(PYTHON) ops/demo/run_junit_gate.py -- npm --prefix frontend test -- --run \
		src/LicenseContext.test.jsx src/components/admin/LicenseTab.test.jsx \
		--reporter=default --reporter=junit --outputFile.junit={junit}
	cd frontend && npm run build
	./ops/demo/run_edu_browser_gate.sh

test-edu-privacy: ## Run EDU privacy/browser-storage checks
	ADMIN_USERNAME=ci ADMIN_PASSWORD=ci PYTHONPATH=backend $(PYTHON) -m pytest tests/test_contracts/test_edu_privacy.py -q --tb=short -o xfail_strict=true
	ADMIN_USERNAME=ci ADMIN_PASSWORD=ci PYTHONPATH=backend $(PYTHON) -m pytest tests/privacy/test_privacy_lifecycle.py -q --tb=short -o xfail_strict=true
	ADMIN_USERNAME=ci ADMIN_PASSWORD=ci PYTHONPATH=backend $(PYTHON) -m pytest tests/privacy/test_websocket_privacy.py -q --tb=short -o xfail_strict=true
	npm --prefix frontend test -- --run src/permissions.test.ts
	$(PYTHON) ops/edu_readiness/run_privacy_browser.py --run-dir $(EDU_RUN_DIR)

test-edu-backup: ## Run SQLite backup/restore safety checks
	# Every SQLite backup/restore test; the PostgreSQL one needs a server and runs in test-database-parity.
	PYTHONPATH=backend $(PYTHON) -m pytest tests/backup_restore --ignore=tests/backup_restore/test_postgres_backup_service.py -q --tb=short -o xfail_strict=true

test-edu-hardware: ## Run passive hardware protocol/transport checks
	PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 PYTHONPATH=backend:. $(HARDWARE_PYTHON) -m pytest tests/hardware/test_read_only_certification.py tests/hardware_certification -q --tb=short -o xfail_strict=true

test-edu-load: ## Run isolated API/WebSocket load thresholds
	PYTHONPATH=backend $(PYTHON) -m pytest tests/load -q --tb=short -o xfail_strict=true
	$(PYTHON) ops/edu_readiness/api_load.py --run-id $(EDU_RUN_ID) --output $(EDU_RUN_DIR)/api_load.json

test-edu-accessibility: ## Run compiled UI axe/keyboard/motion/target-size matrix
	$(PYTHON) ops/edu_readiness/run_accessibility.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR)

test-edu-browser-journey: ## Build current checkout and run actual Education browser journeys
	$(PYTHON) ops/edu_readiness/run_browser_journey.py --run-dir $(EDU_RUN_DIR)

test-phone-layout: ## Run 390 px phone-layout gate (Classic + Foundry) against disposable app
	@command -v node >/dev/null 2>&1 || { echo "ERROR: node is required for test-phone-layout" >&2; exit 1; }
	@command -v npm >/dev/null 2>&1 || { echo "ERROR: npm is required for test-phone-layout" >&2; exit 1; }
	@py="$${ODIN_FOUNDRY_PYTHON:-$(PYTHON)}"; \
	  "$$py" -c "import fastapi, sqlalchemy, cryptography, uvicorn" >/dev/null 2>&1 || { \
	    echo "ERROR: Python environment '$$py' is missing backend dependencies (fastapi, sqlalchemy, cryptography, uvicorn). Set ODIN_FOUNDRY_PYTHON=/path/to/venv/bin/python." >&2; \
	    exit 1; \
	  }; \
	  test -d frontend/node_modules/@playwright/test || { \
	    echo "ERROR: frontend/node_modules/@playwright/test is missing. Install frontend dependencies or link node_modules first." >&2; \
	    exit 1; \
	  }; \
	  node -e "const fs = require('node:fs'); const { chromium } = require('./frontend/node_modules/@playwright/test'); const exe = chromium.executablePath(); if (!exe || !fs.existsSync(exe)) { console.error('ERROR: Playwright Chromium browser not found at ' + (exe || '(none)') + '.'); process.exit(1); }" || exit 1; \
	  npm --prefix frontend run build && \
	  ODIN_FOUNDRY_PYTHON="$$py" node tests/foundry_browser/screenshots.mjs --widths=390 --output="$(PHONE_LAYOUT_OUTPUT)"

test-edu-readiness: ## Run all deterministic EDU readiness checks (currently fail-loud on blockers)
	@mkdir -p $(EDU_RUN_DIR)
	@status=0; \
	$(PYTHON) ops/edu_readiness/run_command_gate.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) --gate foundation --minimum-assertions 1 -- $(MAKE) test-edu PYTHON=$(PYTHON) || status=1; \
	$(PYTHON) ops/edu_readiness/run_command_gate.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) --gate privacy --minimum-assertions 17 -- $(MAKE) test-edu-privacy PYTHON=$(PYTHON) EDU_RUN_DIR=$(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/run_command_gate.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) --gate backup_restore --minimum-assertions 8 -- $(MAKE) test-edu-backup PYTHON=$(PYTHON) || status=1; \
	$(PYTHON) ops/edu_readiness/run_command_gate.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) --gate hardware_contracts --minimum-assertions 4 -- $(MAKE) test-edu-hardware PYTHON=$(PYTHON) || status=1; \
	$(PYTHON) ops/edu_readiness/run_command_gate.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) --gate browser_journey --minimum-assertions 3 -- $(MAKE) test-edu-browser-journey PYTHON=$(PYTHON) EDU_RUN_DIR=$(EDU_RUN_DIR) || status=1; \
	$(MAKE) test-edu-load PYTHON=$(PYTHON) EDU_RUN_ID=$(EDU_RUN_ID) EDU_RUN_DIR=$(EDU_RUN_DIR) || status=1; \
	$(MAKE) test-edu-accessibility PYTHON=$(PYTHON) EDU_RUN_ID=$(EDU_RUN_ID) EDU_RUN_DIR=$(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/run_command_gate.py --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) --gate security --minimum-assertions 10 -- $(MAKE) security PYTHON=$(PYTHON) || status=1; \
	$(PYTHON) ops/edu_readiness/aggregate.py --run-dir $(EDU_RUN_DIR) --policy ops/edu_readiness/readiness-policy.json --scope code-controlled >/dev/null 2>&1 || true; \
	$(PYTHON) ops/edu_readiness/generate_report.py --run-dir $(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/artifact_scan.py --run-id $(EDU_RUN_ID) $(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/aggregate.py --run-dir $(EDU_RUN_DIR) --policy ops/edu_readiness/readiness-policy.json --scope code-controlled || status=1; \
	$(PYTHON) ops/edu_readiness/generate_report.py --run-dir $(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/artifact_scan.py --run-id $(EDU_RUN_ID) $(EDU_RUN_DIR) || status=1; \
	exit $$status

ctec-poc-preflight: ## Emit read-only, sanitized CTEC POC readiness JSON and HTML
	PYTHONPATH=backend:. $(PYTHON) -m ops.ctec_poc.preflight --output-dir artifacts/ctec-poc-preflight $(if $(REQUIRE_CLASSROOM),--require-classroom,)

verify-edu-live: ## Read-only TLS, legal-source, and physical-hardware readiness rows
	@mkdir -p $(EDU_RUN_DIR)
	@status=0; \
	if { [ -n "$(HARDWARE_EVIDENCE_DIR)" ] && [ -z "$(HARDWARE_IDENTITY_FILE)" ]; } || { [ -z "$(HARDWARE_EVIDENCE_DIR)" ] && [ -n "$(HARDWARE_IDENTITY_FILE)" ]; }; then \
		echo "hardware evidence import requires both HARDWARE_EVIDENCE_DIR and HARDWARE_IDENTITY_FILE"; status=1; \
	else \
		PYTHONPATH=backend:. $(PYTHON) -m ops.edu_readiness.verify_live --run-id $(EDU_RUN_ID) --run-dir $(EDU_RUN_DIR) $(if $(HARDWARE_EVIDENCE_DIR),--hardware-evidence-dir "$(HARDWARE_EVIDENCE_DIR)" --hardware-identity-file "$(HARDWARE_IDENTITY_FILE)",) || status=1; \
	fi; \
	$(PYTHON) ops/edu_readiness/aggregate.py --run-dir $(EDU_RUN_DIR) --policy ops/edu_readiness/readiness-policy.json >/dev/null 2>&1 || true; \
	$(PYTHON) ops/edu_readiness/generate_report.py --run-dir $(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/artifact_scan.py --run-id $(EDU_RUN_ID) $(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/aggregate.py --run-dir $(EDU_RUN_DIR) --policy ops/edu_readiness/readiness-policy.json || status=1; \
	$(PYTHON) ops/edu_readiness/generate_report.py --run-dir $(EDU_RUN_DIR) || status=1; \
	$(PYTHON) ops/edu_readiness/artifact_scan.py --run-id $(EDU_RUN_ID) $(EDU_RUN_DIR) || status=1; \
	exit $$status

verify-backup: ## Non-destructively verify the latest SQLite or PostgreSQL backup
	@test -n "$(DATABASE_URL)" || (echo "Usage: make verify-backup DATABASE_URL=<url> [BACKUP_NAME=latest]" && exit 1)
	cd backend && $(PYTHON) -m modules.system.backup_verifier --database-url "$(DATABASE_URL)" --backup "$(BACKUP_NAME)"

test-security: ## Run Layer 3 security tests
	pytest tests/security/ -v --tb=short

test-coverage: ## RBAC route coverage gate — fails if new routes not in RBAC matrix
	pytest tests/test_route_coverage.py -v --tb=short

security: security-operational security-secrets security-audit security-sast security-docker ## Run operational and scanner security checks (hard fail)
	@echo "4 passed in security scanners"

security-structured: ## Run every security subgate with structured fail-closed evidence
	$(PYTHON) -m ops.release_control.structured_targets security

security-operational: ## Verify EDU HTTP, host, cache, backup-capacity, and failure behavior
	PYTHONPATH=backend $(PYTHON) -m pytest tests/privacy/test_operational_security.py tests/test_contracts/test_readiness_deploy_parity.py -q --tb=short -o xfail_strict=true

security-audit: ## Dependency audit (pip-audit + npm audit)
	$(SECURITY_PYTHON) -m pip_audit -r backend/requirements.txt --progress-spinner off --desc on
	$(SECURITY_PYTHON) -m ops.release_control.npm_audit_policy --output artifacts/release-control-standalone/npm-audit/raw.json --decision artifacts/release-control-standalone/npm-audit/decision.json

security-secrets: ## Secret scanning (gitleaks)
	gitleaks detect --source . --config .gitleaks.toml -v

security-sast: ## Static analysis (bandit + semgrep)
	$(SECURITY_PYTHON) -m bandit -r backend/ ops/edu_sandbox/ ops/hardware_certification/ -lll --exclude backend/vision_models_default/ -q
	semgrep --config auto --error --no-git-ignore --exclude='tests/*' --exclude='*.min.js' backend/ ops/edu_readiness/ ops/edu_sandbox/ ops/hardware_certification/

security-docker: ## Dockerfile lint (hadolint)
	hadolint Dockerfile

scan: security ## Alias for backward compatibility

test-telemetry-contracts-structured: ## Run Telemetry V2 contracts with strict JUnit evidence
	$(PYTHON) -m ops.release_control.structured_targets telemetry-contracts

test-telemetry-v2-smoke-structured: ## Run Telemetry V2 live-broker smoke with structured evidence
	$(PYTHON) -m ops.release_control.structured_targets telemetry-smoke

release-control-local-gate: ## Validate local workflow, results, installer isolation, and release controls
	$(PYTHON) -m ops.release_control.local_gate

release-precheck: ## Before pushing a candidate: CV01, CV03 and CV02 locally (PRECHECK_FULL=1 adds CV04, CV05)
	bash ops/release_control/precheck.sh

.PHONY: release-vm-precheck
release-vm-precheck: ## On odin-ci, run all ten components with the runner environment
	bash ops/release_control/vm_precheck.sh

trusted-validation-gate: ## Run ten trusted components in audited parallel groups
	$(PYTHON) -m ops.release_control.aggregate

test-practical-evidence: ## Run the exact 34-case practical evidence contract
	@mkdir -p artifacts/practical-evidence-tests
	$(PYTHON) -m pytest tests/test_release_control/test_practical_evidence.py -q --tb=short -o xfail_strict=true --junitxml=artifacts/practical-evidence-tests/junit.xml
	$(PYTHON) -c 'from collections import Counter; from xml.etree import ElementTree as E; p="artifacts/practical-evidence-tests/junit.xml"; c=list(E.parse(p).getroot().iter("testcase")); e=[*(f"test_PE{i:02d}" for i in range(1,15)),*(f"test_PA{i:02d}" for i in range(1,15)),*(f"test_PW{i:02d}" for i in range(1,7))]; a=[next((x for x in e if t.get("name","").startswith(x)),"") for t in c]; assert len(c)==34 and Counter(a)==Counter(e) and all(t.find("failure") is None and t.find("error") is None and t.find("skipped") is None for t in c), (len(c),a)'

test-promotion-workflow: ## Run the exact 33-case authenticated eligibility contract
	@mkdir -p artifacts/release-control-local
	$(PYTHON) -m pytest tests/test_release_control/test_promotion_workflow.py -q --tb=short -o xfail_strict=true --junitxml=artifacts/release-control-local/promotion-workflow-junit.xml
	$(PYTHON) -c 'from collections import Counter; from xml.etree import ElementTree as E; p="artifacts/release-control-local/promotion-workflow-junit.xml"; c=list(E.parse(p).getroot().iter("testcase")); e=[*(f"test_PI{i:02d}" for i in range(1,11)),*(f"test_PO{i:02d}" for i in range(1,11)),*(f"test_PD{i:02d}" for i in range(1,7)),*(f"test_PF{i:02d}" for i in range(1,3)),"test_PR01",*(f"test_PW{i:02d}" for i in range(1,5))]; a=[next((x for x in e if t.get("name","").startswith(x)),"") for t in c]; assert len(c)==33 and Counter(a)==Counter(e) and all(t.find("failure") is None and t.find("error") is None and t.find("skipped") is None for t in c), (len(c),a)'

test-mutation-workflows: ## Verify publication/promotion identity, receipt, and source policies
	$(PYTHON) -m pytest tests/test_release_control/test_mutation_workflows.py -q --tb=short -o xfail_strict=true

test-registry-contract: ## Exercise exact release CLI against a disposable local OCI registry
	$(PYTHON) -m pytest tests/test_release_control/test_registry_integration.py -q --tb=short -o xfail_strict=true

practical-evidence: ## Build sanitized evidence for one completed trusted-validation run
	@test -n "$(SOURCE_RUN_DIR)" -a -n "$(EXPECTED_SHA)" || (echo "SOURCE_RUN_DIR and EXPECTED_SHA are required" && exit 1)
	$(PYTHON) -m ops.release_control.practical_evidence build --source-run-dir "$(SOURCE_RUN_DIR)" --expected-sha "$(EXPECTED_SHA)" $(if $(RECORD_API_LOAD_HOST),--record-api-load-host,)

verify-practical-evidence: ## Verify evidence integrity or all promotion inputs together
	@test -n "$(EVIDENCE_DIR)" || (echo "EVIDENCE_DIR is required" && exit 1)
	@if [ -z "$(PROMOTION_REQUEST)$(VALIDATION_RUN_OBSERVATION)$(PROMOTION_CONTEXT)" ]; then \
		$(PYTHON) -m ops.release_control.practical_evidence verify --evidence-dir "$(EVIDENCE_DIR)"; \
	elif [ -n "$(PROMOTION_REQUEST)" ] && [ -n "$(VALIDATION_RUN_OBSERVATION)" ] && [ -n "$(PROMOTION_CONTEXT)" ]; then \
		$(PYTHON) -m ops.release_control.promotion_eligibility --evidence-dir "$(EVIDENCE_DIR)" --promotion-request "$(PROMOTION_REQUEST)" --validation-run-observation "$(VALIDATION_RUN_OBSERVATION)" --promotion-context "$(PROMOTION_CONTEXT)"; \
	else \
		echo "PROMOTION_REQUEST, VALIDATION_RUN_OBSERVATION, and PROMOTION_CONTEXT are all-or-none" >&2; exit 2; \
	fi

test-e2e: ## Run E2E Playwright tests
	pytest tests/test_e2e/ -v --tb=short

verify: ## Run Phase 0 health checks
	./ops/phase0_verify.sh local

bump: ## Bump version (requires VERSION=X.Y.Z)
	@test -n "$(VERSION)" || (echo "Usage: make bump VERSION=X.Y.Z" && exit 1)
	./ops/bump-version.sh $(VERSION)

release: ## Disabled locally; use the reviewed promotion workflow
	@echo "Local release is disabled. Use the reviewed promotion workflow." >&2
	@exit 2

logs: ## Tail container logs
	docker compose logs -f --tail=100

shell: ## Open a shell in the container
	docker exec -it odin bash

help: ## Show this help
	@grep -E '^[a-z][a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | sort | awk 'BEGIN {FS = ":.*## "}; {printf "  \033[36m%-15s\033[0m %s\n", $$1, $$2}'

.PHONY: test-bambu-connection-capacity
test-bambu-connection-capacity: ## Prove Bambu MQTT capacity behavior using real local Mosquitto (required)
	@command -v mosquitto >/dev/null
	$(PYTHON) -m pytest tests/test_contracts/test_bambu_connection_capacity.py -q
