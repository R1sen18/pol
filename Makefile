.PHONY: db check

db:
	./scripts/dev_db.sh

check:
	uv run ruff check .
	uv run ruff format --check .
	uv run pytest
