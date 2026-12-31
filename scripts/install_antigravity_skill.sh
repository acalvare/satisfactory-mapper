#!/usr/bin/env bash
# Opt-in installer for the Satisfactory Mapper Antigravity skill and MCP config snippet.
# Symlinks integrations/antigravity/satisfactory-mapper-skill into:
#   ~/.gemini/antigravity/skills/satisfactory-mapper
# and prints the ready-to-paste mcpServers JSON snippet for:
#   ~/.gemini/antigravity/mcp_config.json

set -euo pipefail

DRY_RUN=false
MAPPER_URL="http://localhost:8000"

usage() {
  cat <<'EOF'
Usage: install_antigravity_skill.sh [--dry-run] [--mapper-url URL] [-h|--help]

Options:
  --dry-run          Show what would be linked without modifying ~/.gemini/
  --mapper-url URL   MAPPER_URL value for the printed mcp_config.json snippet
                     (default: http://localhost:8000)
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --mapper-url)
      if [[ $# -lt 2 ]]; then
        echo "Error: --mapper-url requires a value." >&2
        exit 1
      fi
      MAPPER_URL="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Error: unknown argument '$1'" >&2
      usage >&2
      exit 1
      ;;
  esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SKILL_SRC="${REPO_ROOT}/integrations/antigravity/satisfactory-mapper-skill"
MCP_SCRIPT="${REPO_ROOT}/integrations/antigravity/mcp_server.py"
SKILLS_DIR="${HOME}/.gemini/antigravity/skills"
SKILL_DEST="${SKILLS_DIR}/satisfactory-mapper"

if [[ ! -f "${SKILL_SRC}/SKILL.md" ]]; then
  echo "Error: skill source not found at ${SKILL_SRC}/SKILL.md" >&2
  exit 1
fi

if [[ ! -f "${MCP_SCRIPT}" ]]; then
  echo "Error: MCP server script not found at ${MCP_SCRIPT}" >&2
  exit 1
fi

if [[ -e "${SKILL_DEST}" && ! -L "${SKILL_DEST}" ]]; then
  echo "Error: ${SKILL_DEST} already exists and is not a symlink." >&2
  echo "Move or remove it manually before running this installer." >&2
  exit 1
fi

if [[ "${DRY_RUN}" == "true" ]]; then
  echo "[dry-run] Would create directory: ${SKILLS_DIR}"
  echo "[dry-run] Would symlink: ${SKILL_DEST} -> ${SKILL_SRC}"
else
  mkdir -p "${SKILLS_DIR}"
  ln -sfn "${SKILL_SRC}" "${SKILL_DEST}"
  echo "Installed skill symlink: ${SKILL_DEST} -> ${SKILL_SRC}"
fi

cat <<EOF

Add the following entry to ~/.gemini/antigravity/mcp_config.json
(merge under "mcpServers" if the file already exists):

{
  "mcpServers": {
    "satisfactory-mapper": {
      "command": "python3",
      "args": [
        "${MCP_SCRIPT}"
      ],
      "env": {
        "MAPPER_URL": "${MAPPER_URL}",
        "MAPPER_API_KEY": ""
      }
    }
  }
}

Notes:
- Set MAPPER_URL to your Unraid LAN URL if running on Unraid (e.g. http://<unraid-ip>:8000).
- Set MAPPER_API_KEY if your Satisfactory Mapper container requires an API key for preview/optimize calls.
- Both the CLI and MCP server are strictly read-only / preview-only.
EOF
