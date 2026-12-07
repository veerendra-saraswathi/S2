# S2 developer entry points. `make help` lists them.

COMPOSE := docker compose -f deploy/docker-compose/docker-compose.yml
S2CTL   := $(COMPOSE) exec -T ontology-engine python -m s2_ontology.cli
PACKS   := /app/ontologies/core-fleet/pack.yaml /app/ontologies/energy-grid/pack.yaml

# Used by `make test-stack`: the running Compose stack doubles as the test backend.
STACK_TEST_ENV := S2_TEST_ADMIN_URL=postgresql+psycopg://postgres:postgres_dev@localhost:5432/postgres \
                  S2_TEST_OPA_URL=http://localhost:8181

.DEFAULT_GOAL := help
.PHONY: help up mqtt-secrets down nuke ps logs seed sim sim-stop token psql sync lint fmt test test-stack policy-test policy-reload ui codegen

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*## "} {printf "  %-14s %s\n", $$1, $$2}'

# ---------------------------------------------------------------- local stack

up: mqtt-secrets ## Build and start the stack, then wait for the API to be ready
	$(COMPOSE) up -d --build
	@echo "waiting for the ontology engine (first start pulls images and can take a few minutes)..."
	@for i in $$(seq 1 450); do \
		if curl -fsS http://localhost:8000/readyz >/dev/null 2>&1; then \
			echo "ready: http://localhost:8000/docs   Workshop: http://localhost:5173"; exit 0; \
		fi; \
		sleep 2; \
	done; \
	echo "the API is not ready after 15 minutes. Run 'make ps' and 'make logs'."; exit 1

mqtt-secrets: ## Make the broker's dev certificate and passwords if missing (make up runs this)
	deploy/docker-compose/mosquitto/setup.sh

down: ## Stop the stack (data is kept)
	$(COMPOSE) --profile sim --profile pipelines --profile agents down

nuke: ## Stop the stack and delete all local data
	$(COMPOSE) --profile sim --profile pipelines --profile agents down -v

ps: ## Show service status
	$(COMPOSE) --profile sim ps

logs: ## Follow the logs of the S2 services
	$(COMPOSE) --profile sim logs -f --tail=100 migrate ontology-engine mqtt-bridge timeseries-sink action-executor

seed: ## Apply the ontology packs and create demo objects
	$(S2CTL) apply-pack $(PACKS)
	$(S2CTL) seed-demo

sim: ## Start the telemetry simulator
	$(COMPOSE) --profile sim up -d --build telemetry-sim

sim-stop: ## Stop the telemetry simulator
	$(COMPOSE) --profile sim stop telemetry-sim

token: ## Print an access token for a dev user: make token AS=operator
	@$(S2CTL) token --user $(or $(filter-out as,$(AS)),operator)

executor-role: ## One-time, for a stack created before Phase 2 (run after make up): give s2_executor its dev password
	$(COMPOSE) exec postgres psql -U postgres -d s2 -c "DO \$$\$$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 's2_executor') THEN CREATE ROLE s2_executor; END IF; END \$$\$$" -c "ALTER ROLE s2_executor LOGIN BYPASSRLS PASSWORD '$${S2_EXECUTOR_DB_PASSWORD:-s2_executor_dev}'"
	$(COMPOSE) restart action-executor

dev-markings: ## One-time, for a stack created before these markings: marking:internal for dev users, marking:pii for admin and auditor
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; K=/opt/keycloak/bin/kcadm.sh; \
		$$K config credentials --server http://localhost:8080 --realm master \
			--user "$$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null; \
		$$K get roles/marking:internal -r s2 >/dev/null 2>&1 || \
			$$K create roles -r s2 -s name=marking:internal -s "description=Cleared to read data marked internal"; \
		$$K get roles/marking:pii -r s2 >/dev/null 2>&1 || \
			$$K create roles -r s2 -s name=marking:pii -s "description=Cleared to read personal data, marked pii"; \
		for user in admin operator supervisor auditor; do $$K add-roles -r s2 --uusername $$user --rolename marking:internal; done; \
		for user in admin auditor; do $$K add-roles -r s2 --uusername $$user --rolename marking:pii; done; \
		echo "done. Tokens issued before now lack the role: get a new one with make token."'

lakehouse: ## Run the lakehouse CLI in the stack: make lakehouse ARGS="sync CommercialDrone --dry-run"
	@$(COMPOSE) --profile pipelines build --quiet pipelines
	@$(COMPOSE) --profile pipelines run --rm --no-deps --quiet-pull pipelines python -m s2_pipelines $(ARGS)

lakehouse-demo: ## Write the demo asset register to Iceberg and sync it into the ontology
	$(MAKE) --no-print-directory lakehouse ARGS="demo-load"
	$(MAKE) --no-print-directory lakehouse ARGS="sync CommercialDrone"

pipelines-ui: ## Start Dagster (lineage graph, runs, schedule) at http://localhost:3000
	$(COMPOSE) --profile pipelines up -d --build pipelines
	@echo "Dagster: http://localhost:3000"

dev-pipeline-client: ## One-time, for a stack created before the pipeline service account: add it to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; K=/opt/keycloak/bin/kcadm.sh; \
		$$K config credentials --server http://localhost:8080 --realm master \
			--user "$$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null; \
		if [ -z "$$($$K get clients -r s2 -q clientId=s2-pipeline --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s2-pipeline"; \
		else cat >/dev/null; echo "client s2-pipeline already exists"; fi; \
		$$K add-roles -r s2 --uusername service-account-s2-pipeline \
			--rolename ontology-admin --rolename marking:internal --rolename viewer; \
		echo "done: pipeline syncs now act as service-account-s2-pipeline"' \
		< deploy/docker-compose/keycloak-clients/s2-pipeline.json

dev-agent-client: ## One-time, for a stack created before the agent: add its service account to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; K=/opt/keycloak/bin/kcadm.sh; \
		$$K config credentials --server http://localhost:8080 --realm master \
			--user "$$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null; \
		if [ -z "$$($$K get clients -r s2 -q clientId=s2-agent --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s2-agent"; \
		else cat >/dev/null; echo "client s2-agent already exists"; fi; \
		$$K add-roles -r s2 --uusername service-account-s2-agent \
			--rolename operator --rolename viewer --rolename marking:internal; \
		echo "done: the agent proposes as service-account-s2-agent, on behalf of supervisor"' \
		< deploy/docker-compose/keycloak-clients/s2-agent.json

KCADM_LOGIN = K=/opt/keycloak/bin/kcadm.sh; $$K config credentials --server http://localhost:8080 --realm master --user "$$KC_BOOTSTRAP_ADMIN_USERNAME" --password "$$KC_BOOTSTRAP_ADMIN_PASSWORD" >/dev/null

dev-s1aip-client: ## One-time, for a stack created before S.1aip proposals: add the s1aip token-exchange client and let user tokens reach it
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); \
		if [ -z "$$($$K get clients -r s2 -q clientId=s1aip --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s1aip"; \
		else cat >/dev/null; echo "client s1aip already exists"; fi' \
		< deploy/docker-compose/keycloak-clients/s1aip.json
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); mapper=$$(cat); \
		for c in s2-cli s2-workshop; do \
			id=$$($$K get clients -r s2 -q clientId=$$c --fields id --format csv --noquotes); \
			if $$K get clients/$$id/protocol-mappers/models -r s2 --fields name --format csv --noquotes | grep -qx audience-s1aip; then \
				echo "$$c: audience-s1aip already there"; \
			else \
				echo "$$mapper" | $$K create clients/$$id/protocol-mappers/models -r s2 -f - >/dev/null; \
				echo "$$c: added audience-s1aip"; \
			fi; \
		done; \
		echo "done: S.1aip can exchange a person token for an agent token on behalf of that person"' \
		< deploy/docker-compose/keycloak-clients/audience-s1aip-mapper.json

dev-s1apo-client: ## One-time, for a stack created before S.1apo: add the delivery hub's service account to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); \
		if [ -z "$$($$K get clients -r s2 -q clientId=s1apo-hub --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s1apo-hub"; \
		else cat >/dev/null; echo "client s1apo-hub already exists"; fi; \
		$$K get roles/delivery-hub -r s2 >/dev/null 2>&1 || $$K create roles -r s2 -s name=delivery-hub \
			-s "description=The S.1apo delivery hub; held by its service account only" >/dev/null; \
		$$K add-roles -r s2 --uusername service-account-s1apo-hub \
			--rolename operator --rolename viewer --rolename delivery-hub; \
		echo "done: the S.1apo hub reads and reports as service-account-s1apo-hub"' \
		< deploy/docker-compose/keycloak-clients/s1apo-hub.json

dev-closer-client: ## One-time, for a stack created before S1.a's flight closer: add its service account to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); \
		if [ -z "$$($$K get clients -r s2 -q clientId=s1a-closer --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s1a-closer"; \
		else cat >/dev/null; echo "client s1a-closer already exists"; fi; \
		$$K get roles/flight-closer -r s2 >/dev/null 2>&1 || $$K create roles -r s2 -s name=flight-closer \
			-s "description=The S1.a flight closer; held by its service account only" >/dev/null; \
		$$K add-roles -r s2 --uusername service-account-s1a-closer \
			--rolename viewer --rolename marking:internal --rolename flight-closer; \
		echo "done: S1.a closes flights as service-account-s1a-closer"' \
		< deploy/docker-compose/keycloak-clients/s1a-closer.json

dev-monitor-client: ## One-time, for a stack created before S1.a's flight monitor: add its service account to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); \
		if [ -z "$$($$K get clients -r s2 -q clientId=s1a-monitor --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s1a-monitor"; \
		else cat >/dev/null; echo "client s1a-monitor already exists"; fi; \
		$$K get roles/flight-monitor -r s2 >/dev/null 2>&1 || $$K create roles -r s2 -s name=flight-monitor \
			-s "description=The S1.a flight monitor; held by its service account only" >/dev/null; \
		$$K add-roles -r s2 --uusername service-account-s1a-monitor \
			--rolename viewer --rolename marking:internal --rolename flight-monitor; \
		echo "done: S1.a records flight alerts as service-account-s1a-monitor"' \
		< deploy/docker-compose/keycloak-clients/s1a-monitor.json

dev-s1asd-client: ## One-time, for a stack created before S.1asd: add its document drafter's service account to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); \
		if [ -z "$$($$K get clients -r s2 -q clientId=s1asd --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s1asd"; \
		else cat >/dev/null; echo "client s1asd already exists"; fi; \
		$$K get roles/document-drafter -r s2 >/dev/null 2>&1 || $$K create roles -r s2 -s name=document-drafter \
			-s "description=S.1asd: may file generated engineering documents and their requirements as drafts; held by its service account only" >/dev/null; \
		$$K add-roles -r s2 --uusername service-account-s1asd \
			--rolename viewer --rolename marking:internal --rolename document-drafter; \
		echo "done: S.1asd files drafts as service-account-s1asd"' \
		< deploy/docker-compose/keycloak-clients/s1asd.json

dev-s1hils-client: ## One-time, for a stack created before S.1hils: add its HILS recorder's service account to Keycloak
	$(COMPOSE) exec -T keycloak bash -c '\
		set -e; $(KCADM_LOGIN); \
		if [ -z "$$($$K get clients -r s2 -q clientId=s1hils --fields id --format csv --noquotes)" ]; then \
			$$K create clients -r s2 -f - >/dev/null; echo "created client s1hils"; \
		else cat >/dev/null; echo "client s1hils already exists"; fi; \
		$$K get roles/hils-recorder -r s2 >/dev/null 2>&1 || $$K create roles -r s2 -s name=hils-recorder \
			-s "description=S.1hils: may file HILS test runs, the anomalies its model found and its wear forecasts; held by its service account only" >/dev/null; \
		$$K add-roles -r s2 --uusername service-account-s1hils \
			--rolename viewer --rolename marking:internal --rolename hils-recorder; \
		echo "done: S.1hils files HILS results as service-account-s1hils"' \
		< deploy/docker-compose/keycloak-clients/s1hils.json

agent-once: ## Run the agent once: read the triage queues, investigate, propose (needs Ollama on this Mac)
	@$(COMPOSE) --profile agents build --quiet agent
	@$(COMPOSE) --profile agents run --rm --no-deps agent python -m s2_agents once $(ARGS)

agent-up: ## Start the agent on its schedule (every 5 minutes)
	$(COMPOSE) --profile agents up -d --build agent

outbox: ## Show the write-back outbox: what was delivered, what is waiting, what is dead
	$(COMPOSE) exec postgres psql -U postgres -d s2 -c "SELECT id, connector, operation, status, attempts, delivered_at, left(last_error, 60) AS last_error FROM ontology.writeback_outbox ORDER BY created_at DESC LIMIT 20"

psql: ## Open psql on the ontology database
	$(COMPOSE) exec postgres psql -U postgres -d s2

# ---------------------------------------------------------------- development

sync: ## Install the Python workspace into .venv
	uv sync

CODEGEN_PACKS := --pack ontologies/core-fleet/pack.yaml --pack ontologies/energy-grid/pack.yaml

codegen: ## Regenerate the typed ontology client the Workshop carries (tests fail while it is stale)
	uv run s2-codegen typescript $(CODEGEN_PACKS) -o apps/workshop-ui/src/lib/ontology.gen.ts

lint: ## Lint and check formatting
	uv run ruff check .
	uv run ruff format --check .

fmt: ## Format and apply safe lint fixes
	uv run ruff check --fix .
	uv run ruff format .

test: ## Run the tests (database and policy tests skip unless configured, see tests/conftest.py)
	uv run pytest

test-stack: ## Run every test against the running Compose stack (after `make up`)
	$(STACK_TEST_ENV) uv run pytest

policy-reload: ## After editing policies/: rebuild the policy bundle (new revision) and restart OPA on it
	$(COMPOSE) run --rm --no-deps policy-bundle
	$(COMPOSE) restart opa

policy-test: ## Run the Rego unit tests (needs the opa binary)
	opa test policies -v

ui: ## Workshop UI dev server on http://localhost:5173, with hot reload (needs Node 22 and pnpm; stop the workshop-ui container first)
	pnpm --filter workshop-ui dev

ui-test: ## Run the Workshop UI tests
	pnpm --filter workshop-ui test
