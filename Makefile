# Common commands. Use `make COMPOSE="podman compose" up` for Podman.
COMPOSE ?= docker compose
DC := $(COMPOSE) -f deploy/docker-compose.yml

.PHONY: help data up down logs ps test lint format

help:
	@echo "make data    download and prepare the dataset (once)"
	@echo "make up      start the laptop setup (Docker Compose)"
	@echo "make down    stop it"
	@echo "make logs    follow the logs of all services"
	@echo "make test    run the unit tests"
	@echo "make lint    run ruff"

data:
	./scripts/get_data.sh
	uv run python -m simulator.dataset

up:
	$(DC) up -d --build

down:
	$(DC) down

logs:
	$(DC) logs -f

ps:
	$(DC) ps

test:
	uv run pytest -q

lint:
	uv run ruff check .

format:
	uv run ruff format .
