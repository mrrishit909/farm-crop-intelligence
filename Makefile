export DATABASE_URL ?= postgresql://app:app-dev-only@127.0.0.1:55212/app
PY = ./venv/bin/python
BASE = http://127.0.0.1:8212

bootstrap:      ## local virtualenv + database container
	python3 -m venv venv && ./venv/bin/pip install -q -r requirements-dev.txt
	docker compose up -d db
seed:           ## migrate and load the synthetic world (no-op if already seeded)
	$(PY) -m fc.seed --if-empty
dev:            ## API with reload on :8212, jobs run by a local worker
	($(PY) -m core.jobs fc.api &) && $(PY) -m uvicorn fc.api:app --reload --port 8212
test:
	$(PY) -m pytest --cov=fc --cov=core --cov-report=term-missing
demo:           ## the full stack in Docker, then the demo scenario against it
	docker compose up --build -d --wait && $(PY) -m core.scenario $(BASE)
load-test:      ## run `make demo` first
	$(PY) -m core.loadtest $(BASE) farm-viewer-demo 32 10 "GET /v1/fields" "GET /v1/fields/d2c9459a-3271-5074-b109-f5228edaf282/health" "GET /v1/recommendations" 
reset:          ## drop all data (volume included)
	docker compose down -v
.PHONY: bootstrap seed dev test demo load-test reset
