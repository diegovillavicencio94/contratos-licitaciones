#!/bin/bash
cd "$(dirname "$0")"
venv/bin/uvicorn api.server:app --reload --port 8000
