#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
mkdir -p "${REPO_ROOT}/data/docker-dev"

cd "${REPO_ROOT}"
exec docker compose -f docker-compose.dev.yml up --build "$@"
