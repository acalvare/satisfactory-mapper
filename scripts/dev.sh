#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_DIR="${REPO_ROOT}/backend"
FRONTEND_DIR="${REPO_ROOT}/frontend"
VENV_PYTHON="${BACKEND_DIR}/.venv/bin/python"

if [[ ! -x "${VENV_PYTHON}" ]]; then
  echo "Error: backend virtualenv not found at ${VENV_PYTHON}" >&2
  exit 1
fi

export BIND_HOST="${BIND_HOST:-127.0.0.1}"
export BIND_PORT="${BIND_PORT:-8000}"
export DATA_DIR="${DATA_DIR:-${REPO_ROOT}/data}"
export SAVE_DIR="${SAVE_DIR:-${REPO_ROOT}/data/test-saves}"
export POLL_INTERVAL_SEC="${POLL_INTERVAL_SEC:-15}"
export PYTHONPATH="${BACKEND_DIR}${PYTHONPATH:+:${PYTHONPATH}}"

PIDS=()

cleanup() {
  for pid in "${PIDS[@]:-}"; do
    if kill -0 "${pid}" 2>/dev/null; then
      kill "${pid}" 2>/dev/null || true
    fi
  done
  wait 2>/dev/null || true
}

trap cleanup EXIT INT TERM

echo "Starting Satisfactory Mapper backend on http://${BIND_HOST}:${BIND_PORT} ..."
(
  cd "${BACKEND_DIR}"
  exec "${VENV_PYTHON}" -m uvicorn app.main:app --reload --host "${BIND_HOST}" --port "${BIND_PORT}"
) &
PIDS+=("$!")

echo "Starting Satisfactory Mapper frontend (Vite) on http://127.0.0.1:5173 ..."
(
  cd "${FRONTEND_DIR}"
  exec npm run dev -- --host 127.0.0.1 --port 5173
) &
PIDS+=("$!")

wait -n "${PIDS[@]}"
