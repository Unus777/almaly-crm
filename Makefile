PYTHON ?= .venv/bin/python
.PHONY: up down migrate status api test
up:
	"$(PYTHON)" scripts/local.py start
	"$(PYTHON)" scripts/local.py migrate
down:
	"$(PYTHON)" scripts/local.py stop
migrate:
	"$(PYTHON)" scripts/local.py migrate
status:
	"$(PYTHON)" scripts/local.py status
api: up
	"$(PYTHON)" -m uvicorn api.rest:app --host 127.0.0.1 --port $${CRM_DEV_PORT:-8784}
test:
	"$(PYTHON)" -m unittest discover -s tests -v
