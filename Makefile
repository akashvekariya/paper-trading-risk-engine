.DEFAULT_GOAL := help
SHELL := /bin/bash

UV ?= uv
COMPOSE ?= docker compose
PY := $(UV) run --frozen

.PHONY: help install env lint fmt types test cov up down logs ps it load recon analysis figures calibrate notebook notebook-run insight clean

help: ## list targets
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  %-10s %s\n", $$1, $$2}'

install: ## create .venv (dev + analysis groups; the notebook group is for the Jupyter image)
	$(UV) sync --frozen

env: ## create .env from .env.example if missing
	@test -f .env || cp .env.example .env

lint: ## ruff lint + format check
	$(PY) ruff check .
	$(PY) ruff format --check .

fmt: ## auto-format
	$(PY) ruff check --fix .
	$(PY) ruff format .

types: ## mypy (strict on domain and risk)
	$(PY) mypy

test: ## unit, property and API tests with coverage
	$(PY) pytest --cov=desk --cov-report=term
	$(PY) coverage report --include='src/desk/domain/*,src/desk/risk/*' --fail-under=80

up: env ## build the image and start the desk (Grafana on http://127.0.0.1:13000)
	$(COMPOSE) up -d --build --wait
	@echo "Grafana:  http://127.0.0.1:$${GRAFANA_PORT:-13000}  (admin / see .env)"
	@echo "Gateway:  http://127.0.0.1:$${GATEWAY_PORT:-18000}/docs"

down: ## stop the desk and delete its volumes
	$(COMPOSE) --profile insight --profile load --profile notebook --profile tools down -v

logs: ## follow service logs
	$(COMPOSE) logs -f --tail=100

ps: ## service status
	$(COMPOSE) ps

it: ## integration test: compose up, seeded session, reconciliation (slow)
	$(PY) pytest -m integration -v -s tests/integration

load: ## k6 load test against the running gateway (pulls grafana/k6 on first use)
	$(COMPOSE) --profile load run --rm k6

recon: ## end-of-day reconciliation against the running stack
	$(COMPOSE) --profile tools run --rm tools python -m desk.recon

analysis: ## post-trade analysis report (IS, attribution, backtest vs paper) from the running stack
	$(PY) python -m desk.analysis

figures: ## export docs/figures from the running stack's session
	$(PY) python -m desk.analysis --figures docs/figures

notebook: ## JupyterLab on http://127.0.0.1:18889 (token JUPYTER_TOKEN in .env)
	$(COMPOSE) --profile notebook up -d --build jupyter

notebook-run: ## execute notebooks/post_trade.ipynb against the running stack (output in the container)
	$(COMPOSE) --profile notebook exec jupyter jupyter nbconvert --to notebook --execute \
		notebooks/post_trade.ipynb --output /tmp/post_trade.executed.ipynb

insight: ## Redis Insight on http://127.0.0.1:15540 (add database: host redis, port 6379)
	$(COMPOSE) --profile insight up -d redisinsight

calibrate: ## print suggested limits from the methodology inputs
	$(PY) python -m desk.risk.calibrate

clean: ## remove caches
	rm -rf .pytest_cache .mypy_cache .ruff_cache .hypothesis htmlcov .coverage coverage.xml
