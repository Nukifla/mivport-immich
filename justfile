default:
    @just --list

# Open the review page on http://localhost:8765, e.g. `just dev --port 8770`
dev *args:
    uv run mivport-immich review {{args}}

test:
    uv run pytest -q
