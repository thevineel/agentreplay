.PHONY: up down logs lint lint-python lint-ts typecheck typecheck-python typecheck-ts test test-python test-ts

up:
	docker compose up -d

down:
	docker compose down

logs:
	docker compose logs -f

lint: lint-python lint-ts

lint-python:
	uv run ruff check .
	uv run ruff format --check .

lint-ts:
	pnpm run lint

typecheck: typecheck-python typecheck-ts

typecheck-python:
	@py_targets=""; \
	for dir in packages/contracts/python/src packages/python-sdk/src packages/replay-engine/src apps/api/src apps/worker/src backend tests; do \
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
	@if [ -n "$$(find tests packages apps -path '*/tests/*.py' -o -path 'tests/*.py' 2>/dev/null | head -n 1)" ]; then \
		uv run pytest; \
	else \
		echo "No pytest files found yet; skipping pytest."; \
	fi

test-ts:
	pnpm run test
