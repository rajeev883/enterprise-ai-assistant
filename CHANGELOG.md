# Changelog

## Unreleased

### Added

- Repository layout, and Docker Compose with Postgres and Redis. The gateway and
  Ollama sit behind profiles so the stack fits an 8 GB machine.
- Gateway requirements 1 to 3: `POST /v1/chat/completions`, `GET /v1/models` and
  `GET /health`; OpenAI, Anthropic and Ollama adapters with streaming; and model
  aliases in `gateway/config/models.yaml`. Gemini works through the OpenAI adapter.
- CI that runs ruff, mypy and the tests.
