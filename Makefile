# Common commands. Use `make COMPOSE="podman compose" up` for Podman.
COMPOSE ?= docker compose
DC := $(COMPOSE) -f deploy/docker-compose.yml

.PHONY: help data up down clean logs ps test lint format

help:
	@echo "make data    download and prepare the dataset (once)"
	@echo "make up      start the laptop setup (Docker Compose)"
	@echo "make down    stop it (make clean: also delete the cloud archive volume)"
	@echo "make logs    follow the logs of all services"
	@echo "make test    run the unit tests"
	@echo "make lint    run ruff"

data:
	./scripts/get_data.sh
	uv run python -m simulator.dataset

# --force-recreate: containers always pick up edited config files (bind mounts).
up:
	$(DC) up -d --build --force-recreate

down:
	$(DC) down

clean:
	$(DC) down --volumes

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
