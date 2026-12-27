COMPOSE_FILE := infrastructure/compose/docker-compose.yml

.PHONY: up down lint typecheck test

up:
	@if [ -f "$(COMPOSE_FILE)" ]; then \
		docker compose -f "$(COMPOSE_FILE)" up -d; \
	else \
		echo "Compose file not found at $(COMPOSE_FILE). Add it before running 'make up'."; \
	fi

down:
	@if [ -f "$(COMPOSE_FILE)" ]; then \
		docker compose -f "$(COMPOSE_FILE)" down; \
	else \
		echo "Compose file not found at $(COMPOSE_FILE). Nothing to stop."; \
	fi

lint:
	@if [ -n "$$(find apps packages backend examples tests -name '*.py' -print -quit 2>/dev/null)" ]; then \
		uv run ruff check . && uv run ruff format --check .; \
	else \
		echo "No Python source files found yet; skipping ruff."; \
	fi
	pnpm run lint

typecheck:
	@if [ -n "$$(find apps packages backend examples tests -name '*.py' -print -quit 2>/dev/null)" ]; then \
		uv run mypy apps packages backend tests; \
	else \
		echo "No Python source files found yet; skipping mypy."; \
	fi
	pnpm run typecheck

test:
	@if [ -n "$$(find tests -name '*.py' -print -quit 2>/dev/null)" ]; then \
		uv run pytest; \
	else \
		echo "No Python tests found yet; skipping pytest."; \
	fi
	pnpm run test
