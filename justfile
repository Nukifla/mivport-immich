default:
    @just --list

# Run it on http://localhost:8765, e.g. `just dev --port 8770`
dev *args:
    uv run mivport-immich --no-browser {{args}}

test:
    uv run pytest -q
