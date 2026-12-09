PYTHON ?= python3
VENV := backend/.venv

.PHONY: install test lint replay api demo ui image

install: $(VENV) frontend/node_modules

$(VENV): backend/requirements.txt backend/requirements-dev.txt
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install --quiet -r backend/requirements-dev.txt
	touch $(VENV)

frontend/node_modules: frontend/package-lock.json
	cd frontend && npm ci
	touch frontend/node_modules

test: install
	cd backend && .venv/bin/pytest -q
	cd frontend && npx ng test --watch=false

lint: install
	cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check .
	cd frontend && npx prettier --check "src/**/*.{ts,html,css}"

# Replay the week of trace data under both policies and print waits and cost.
replay: $(VENV)
	cd backend && .venv/bin/python -m broker.replay ../data/01a_trace.csv --compare

# The API on http://localhost:8000 with an empty broker. State is kept in backend/broker.db.
api: $(VENV)
	cd backend && .venv/bin/uvicorn --factory broker.api:create_app --port 8000

# The API loaded with the trace up to the middle of Wednesday's burst, so the page has
# something to show: 120 jobs queued, all ten nodes busy.
demo: $(VENV)
	rm -f backend/demo.db backend/demo.db-wal backend/demo.db-shm
	cd backend && .venv/bin/python -m broker.replay ../data/01a_trace.csv \
		--until 2025-03-05T06:20:00Z --db demo.db > /dev/null
	cd backend && BROKER_DB=demo.db .venv/bin/uvicorn --factory broker.api:create_app --port 8000

# The page on http://localhost:4200. It expects the API on port 8000.
ui: frontend/node_modules
	cd frontend && npx ng serve

# One container that serves the page and the API on http://localhost:8000.
image:
	docker build -t gpu-job-broker .
	docker run --rm -p 8000:8000 gpu-job-broker
