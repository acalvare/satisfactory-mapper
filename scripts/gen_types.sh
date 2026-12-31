#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BACKEND_PY="${ROOT_DIR}/backend/.venv/bin/python"
TMP_OPENAPI="${ROOT_DIR}/frontend/.openapi.tmp.json"
OUT_TS="${ROOT_DIR}/frontend/src/types/api.ts"

trap 'rm -f "${TMP_OPENAPI}"' EXIT

PYTHONPATH="${ROOT_DIR}/backend" "${BACKEND_PY}" -c "
import json
from app.main import app
spec = app.openapi()
with open('${TMP_OPENAPI}', 'w', encoding='utf-8') as f:
    json.dump(spec, f, indent=2)
"

mkdir -p "$(dirname "${OUT_TS}")"
(
  cd "${ROOT_DIR}/frontend"
  npx --no-install openapi-typescript "${TMP_OPENAPI}" -o "${OUT_TS}"
)

echo "Generated ${OUT_TS} from FastAPI OpenAPI schema."
