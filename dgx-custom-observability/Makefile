.DEFAULT_GOAL := help

# Image configuration
IMAGE_NAME ?= dgx-metrics-collector
IMAGE_TAG  ?= latest
IMAGE      := $(IMAGE_NAME):$(IMAGE_TAG)

# Paths
DOCKERFILE := metrics_collector/Dockerfile
CONTEXT    := metrics_collector

PYTHON     ?= $(shell if [ -x .venv/bin/python3 ]; then echo .venv/bin/python3; else echo python3; fi)

export IMAGE_NAME
export IMAGE_TAG
export IMAGE

.PHONY: help build build-nc run test coverage check-dashboards check-endpoints up down restart logs status clean

help: ## Show this help message
	@echo "Usage: make [target]"
	@echo ""
	@echo "Targets for building and running the Docker image:"
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

build: ## Build the metrics collector Docker image
	@echo "==> Building Docker image: $(IMAGE)"
	docker build -t $(IMAGE) -f $(DOCKERFILE) $(CONTEXT)

build-nc: ## Build the Docker image without cache
	@echo "==> Building Docker image without cache: $(IMAGE)"
	docker build --no-cache -t $(IMAGE) -f $(DOCKERFILE) $(CONTEXT)

run: ## Run standalone metrics collector with GPU/CDI auto-fallback
	./run_docker.sh run

test: ## Run local Python unit tests
	@echo "==> Running unit tests"
	$(PYTHON) -m unittest discover -s metrics_collector/tests -t .

coverage: ## Run unit tests with branch coverage
	$(PYTHON) -m coverage run -m unittest discover -s metrics_collector/tests -t .
	$(PYTHON) -m coverage report -m

check-dashboards: ## Validate Grafana dashboards JSON schema and metric conventions
	@echo "==> Validating Grafana dashboards"
	$(PYTHON) scripts/check_dashboards.py

check-endpoints: ## Query and inspect exporter /healthz and /metrics endpoints
	@echo "==> Querying Prometheus exporter endpoints"
	$(PYTHON) scripts/check_endpoints.py $(ARGS)

up: ## Start the full observability stack (with automatic GPU/CDI check & fallback)
	./run_docker.sh compose-up

down: ## Stop and remove the docker compose stack
	@echo "==> Stopping full stack"
	docker compose -f docker-compose.yaml -f docker-compose.gpu.yaml down 2>/dev/null || docker compose -f docker-compose.yaml down

restart: ## Restart the entire stack
	$(MAKE) down
	$(MAKE) up

logs: ## Follow live logs from the metrics collector HTTP server container
	docker compose logs -f metrics-collector

status: ## Show status of running containers
	docker compose ps

clean: ## Remove built image and untagged dangling images
	@echo "==> Cleaning images"
	-docker rmi $(IMAGE)
	-docker image prune -f
