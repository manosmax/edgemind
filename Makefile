# Common commands. Use `make COMPOSE="podman compose" up` for Podman.
COMPOSE ?= docker compose
DC := $(COMPOSE) -f deploy/docker-compose.yml
# The brokers run as this user so they can read the keys in certs/ (see compose file).
export HOST_UID ?= $(shell id -u)
export HOST_GID ?= $(shell id -g)

.PHONY: help data certs up up-llm down clean logs ps test lint format

help:
	@echo "make data    download and prepare the dataset (once)"
	@echo "make certs   create the CA, certificates and secrets (once)"
	@echo "make up      start the laptop setup (Docker Compose)"
	@echo "make up-llm  same, plus one worker with a real model (llama.cpp container)"
	@echo "make down    stop it (make clean: also delete the cloud archive volume)"
	@echo "make logs    follow the logs of all services"
	@echo "make test    run the unit tests"
	@echo "make lint    run ruff"

data:
	./scripts/get_data.sh
	uv run python -m simulator.dataset

# --force-recreate: containers always pick up edited config files (bind mounts).
certs:
	./scripts/make_certs.sh

up:
	$(DC) up -d --build --force-recreate

up-llm:
	./scripts/get_model.sh 0.5b
	$(DC) --profile llm up -d --build --force-recreate

down:
	$(DC) --profile llm down

clean:
	$(DC) --profile llm down --volumes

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
