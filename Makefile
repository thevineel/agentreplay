.PHONY: up up-infra down logs migrate seed lint lint-python lint-ts typecheck typecheck-python typecheck-ts test test-python test-ts

up:
	docker compose up -d --build

up-infra:
	docker compose up -d postgres redis minio minio-init

down:
	docker compose down

logs:
	docker compose logs -f

migrate:
	uv run alembic upgrade head

seed:
	uv run python -m backend.database.seed

lint: lint-python lint-ts

lint-python:
	uv run ruff check .
	uv run ruff format --check .

lint-ts:
	pnpm run lint

typecheck: typecheck-python typecheck-ts

typecheck-python:
	@py_targets=""; \
	for dir in packages/contracts/python/src packages/python-sdk/src packages/replay-engine/src apps/api/agentreplay_api apps/worker backend tests; do \
		if [ -d "$$dir" ] && [ -n "$$(find "$$dir" -name '*.py' -print -quit 2>/dev/null)" ]; then \
			py_targets="$$py_targets $$dir"; \
		fi; \
	done; \
	if [ -n "$$py_targets" ]; then \
		uv run mypy $$py_targets; \
	else \
		echo "No Python targets found; skipping mypy."; \
	fi

typecheck-ts:
	pnpm run typecheck

test: test-python test-ts

test-python:
	uv run agentreplay-validate-contracts
	uv run pytest packages/python-sdk/tests/ --cov=agentreplay --cov-report=term-missing --cov-fail-under=90
	uv run pytest packages/replay-engine/tests/ -v --cov=agentreplay_replay --cov-report=term-missing --cov-fail-under=95
	uv run pytest backend/tests apps/api/tests apps/worker/tests tests/integration --cov=backend --cov-report=term-missing --cov-fail-under=85

test-ts:
	pnpm run test
