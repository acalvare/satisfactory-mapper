# Satisfactory Mapper

Self-hosted save analyzer, spatial world map, 3D factory viewer, rail loop optimizer, and surgical `.sav` patcher for **Satisfactory 1.2.6 (Build 588266)**.

## Quickest Dev Test (Docker, Zero Config)

Run the full production-built UI and FastAPI backend locally in Docker with zero configuration. [`docker-compose.dev.yml`](docker-compose.dev.yml) binds strictly to loopback (`127.0.0.1:8000`), mounts local test saves read-only (`./data/test-saves:/saves:ro`), stores dev state in `./data/docker-dev`, and enables `ALLOW_UNAUTHENTICATED_LOCAL_DEV=true` so all UI actions work immediately without setting an API key:

```bash
mkdir -p data/docker-dev
docker compose -f docker-compose.dev.yml up -d --build
# Or foreground with automatic directory setup:
./scripts/docker-dev.sh
```

Open `http://localhost:8000` in your browser once the container is healthy (`docker ps`).

Stop and remove the dev container:

```bash
docker compose -f docker-compose.dev.yml down
```

Optional: inspect live Unraid server saves strictly **read-only** (never mounted writable):

```bash
HOST_SAVE_DIR=/mnt/unraid/satisfactory/.config/Epic/FactoryGame/Saved/SaveGames/server \
  docker compose -f docker-compose.dev.yml up -d
```

See [`.env.example`](.env.example) for optional overrides (`MAPPER_PORT`, `MAPPER_API_KEY`, `PLAN_PATH`, `SERVER_API_*`). Production [`docker-compose.yml`](docker-compose.yml) remains secure by default and requires `MAPPER_API_KEY` when bound to `0.0.0.0`.

## Features Overview

- **Read-only `.sav` Parser & Watcher**: Parses UE5.3 / Satisfactory 1.2.6 saves (headers, compressed chunks, actors, properties, and components) from a read-only save directory, tracks snapshots in SQLite (`DATA_DIR/mapper.db`), and broadcasts live updates over Server-Sent Events (`/api/events`).
- **Interactive 2D World Map**: Visualizes factories, rail tracks, block/path signals, stations, active trains, power circuits, resource nodes, and optional calibrated terrain map overlays, with a `hide_legacy` toggle.
- **Factories & 3D Explorer**: Clusters buildings into factories, supports manual factory override annotations, renders an interactive Three.js 3D layout (`/api/factories/{id}/layout3d`), and provides a 2D item flow view (`/api/factories/{id}/flow2d`).
- **Rail Graph & Train Optimizer**: Extracts the full rail network, analyzes trains and stations, diagnoses signal/track issues (`/api/rails/diagnostics`), and simulates loop throughput (`cyclic` and `car_simulated` modes via `/api/trains/{id}/optimize-loop`).
- **Surgical `.sav` Patcher**: Previews and exports verified save modifications (`set_timetable`, `clone_timetable`, `flip_platform_mode`, `rename_train`, `rename_station`, `set_self_driving`) with strict safety guards and audit logging.
- **Observability Suite**: Global item balance sheet and per-item locations, power grid telemetry per circuit, macro supply graph, snapshot history trends and diffs, world resource node utilization audit, and mutable operational alerts.
- **Phase 4 Plan Comparison**: Validates external factory and rail plans against `schemas/factory-plan.v1.schema.json` and compares planned targets against live save telemetry (`/api/plan/compare`).

## Native Linux Quickstart

Prerequisites: Python 3.12+ and Node.js 20+.

1. **Set up the backend virtual environment**:
   ```bash
   python3.12 -m venv backend/.venv
   backend/.venv/bin/pip install -e "backend[dev]"
   ```

2. **Install frontend dependencies**:
   ```bash
   cd frontend && npm ci && cd ..
   ```

3. **Run the development stack** (FastAPI on `127.0.0.1:8000`, Vite on `127.0.0.1:5173`):
   ```bash
   # Optional: point SAVE_DIR at a local folder of .sav copies (never live server mounts)
   export SAVE_DIR="$PWD/data/test-saves"
   export DATA_DIR="$PWD/data"
   ./scripts/dev.sh
   ```
   Open `http://127.0.0.1:5173` in your browser. When `BIND_HOST` is loopback (`127.0.0.1`, `localhost`, `::1`) and `MAPPER_API_KEY` is unset, local mutating requests do not require an API key.

4. **Regenerate TypeScript API types & run checks**:
   ```bash
   ./scripts/gen_types.sh
   cd frontend && npx tsc --noEmit && npm run build && cd ..
   PYTHONPATH="$PWD/backend" backend/.venv/bin/python -m pytest -v backend/tests/
   ```

## Docker / Unraid Deployment

The multi-stage [`Dockerfile`](Dockerfile) builds the React/Vite SPA and runs FastAPI under a non-root `mapper` (UID/GID 1000) user with a built-in `HEALTHCHECK` probing `/api/health`.

### Recommended Volume Mounts

Use [`docker-compose.yml`](docker-compose.yml) or map the same volumes in Unraid:

- **`/saves:ro`** (`HOST_SAVE_DIR:/saves:ro`): Hard OS-level read-only mount pointing to your Dedicated Server save folder. The container can never overwrite live saves on disk.
- **`/data:rw`** (`HOST_DATA_DIR:/data:rw`): Writable persistence directory for SQLite (`mapper.db`), parse caches, custom uploaded `Docs.json`/plans/terrain overlays, and verified `.sav` exports (`data/exports/`).

### Authentication & Dedicated Server API Configuration

| Environment Variable | Required | Description |
| --- | --- | --- |
| `SAVE_DIR` | Yes | Save directory inside container (`/saves`). |
| `DATA_DIR` | Yes | Writable app data directory (`/data`). |
| `BIND_HOST` / `BIND_PORT` | No | Defaults to `0.0.0.0` / `8000` in Docker (`127.0.0.1` in `dev.sh`). |
| `POLL_INTERVAL_SEC` | No | Save directory polling interval in seconds (default `15`). |
| `MAPPER_API_KEY` | **Yes on LAN / `0.0.0.0`** | Required for all mutating API endpoints whenever `BIND_HOST` is non-loopback (unless `ALLOW_UNAUTHENTICATED_LOCAL_DEV=true`) or whenever explicitly set. Clients send `Authorization: Bearer <key>` or `X-API-Key: <key>`. |
| `ALLOW_UNAUTHENTICATED_LOCAL_DEV` | No (default `false`) | Local loopback-only Docker dev escape hatch (`docker-compose.dev.yml`). Allows unauthenticated mutating requests when `BIND_HOST=0.0.0.0` inside a container published only to `127.0.0.1` and `MAPPER_API_KEY` is empty. If `MAPPER_API_KEY` is set, it is always enforced. Never enable when exposing ports on a LAN. |
| `SERVER_API_URL` | Optional | Dedicated Server HTTPS endpoint (e.g., `https://192.168.1.50:7777`). Must use `https://`. |
| `SERVER_API_TOKEN` | Optional | Vanilla Dedicated Server application token generated via `server.GenerateAPIToken` (never admin passwords). Redacted from logs and reprs. |
| `SERVER_API_TOKEN_FILE` | Optional | Path to a mounted secret file containing the Dedicated Server application token (preferred over plaintext env vars when using Docker/Unraid secrets). |
| `SERVER_TLS_FINGERPRINT` | Optional | Expected SHA-256 hex fingerprint of the Dedicated Server's self-signed TLS certificate. If omitted, the client performs Trust-On-First-Use (TOFU) SHA-256 pinning on first connection and rejects mismatches; global TLS verification bypass (`verify=False`) is never used. |
| `SERVER_UDP_PORT` | No | UDP Lightweight Query port (default `7777`). |
| `PLAN_PATH` | Optional | Path to a `factory-plan.v1.json` file loaded at startup. |

Start with Docker Compose:

```bash
export HOST_SAVE_DIR=/path/to/server/saves
export HOST_DATA_DIR=/path/to/mapper/data
export MAPPER_API_KEY="replace-with-strong-random-key"
docker compose up -d --build
```

### Unraid Setup (Docker GUI with GHCR Image)

Pushes to `main` automatically build and publish `ghcr.io/acalvare/satisfactory-mapper:latest` (plus `sha-<short>` tags) for `linux/amd64` via GitHub Actions (`.github/workflows/docker.yml`).

Standard Unraid Satisfactory Dedicated Server saves are owned by `nobody:users` (`99:100`) with `drwxrwx---` permissions. Run the container as UID/GID `99:100` via **Extra Parameters** so it can read `/saves:ro` cleanly without loosening save permissions and write to `/data:rw` as standard Unraid appdata:

1. **One-time appdata ownership setup** (matching Unraid's `nobody:users`, UID/GID `99:100`):
   ```bash
   mkdir -p /mnt/user/appdata/satisfactory-mapper
   chown -R 99:100 /mnt/user/appdata/satisfactory-mapper
   ```
2. **Optional calibrated terrain overlay**: Copy `terrain_map.png` into `/mnt/user/appdata/satisfactory-mapper/terrain_map.png` (or upload it later via the Settings UI) and ensure it is readable by UID/GID `99:100`.
3. **GHCR visibility note**: After the first GitHub Actions run completes, open the `satisfactory-mapper` package in GitHub Packages and change its visibility to **Public** once so Unraid can pull anonymously. If you prefer to keep the package private, run `docker login ghcr.io` once from the Unraid terminal using a GitHub Personal Access Token with `read:packages`.
4. **Unraid Docker tab -> Add Container** (toggle **Advanced View** at the top right to set **Extra Parameters**):

| Field | Type | Value |
| --- | --- | --- |
| **Name** | Setting | `satisfactory-mapper` |
| **Repository** | Setting | `ghcr.io/acalvare/satisfactory-mapper:latest` |
| **Extra Parameters** | Advanced | `--user 99:100 --security-opt no-new-privileges:true` |
| **Network Type** | Setting | `bridge` (or your custom Docker network) |
| **WebUI Port** | Port (TCP) | Container `8000` -> Host `8000` |
| **Saves Directory** | Path | Container `/saves` -> Host `/mnt/user/appdata/satisfactory/.config/Epic/FactoryGame/Saved/SaveGames/server` (Access Mode: **Read Only**) |
| **App Data Directory** | Path | Container `/data` -> Host `/mnt/user/appdata/satisfactory-mapper` (Access Mode: **Read/Write**) |
| **`MAPPER_API_KEY`** | Variable | Strong random API key (recommended on LAN) |
| **`ALLOW_UNAUTHENTICATED_LOCAL_DEV`** | Variable | Leave `false` (or set `true` only on a trusted private LAN if you intentionally run without `MAPPER_API_KEY`) |
| **`POLL_INTERVAL_SEC`** | Variable | `15` (optional) |
| **`PLAN_PATH`** | Variable | `/data/factory-plan.v1.json` (optional) |

## Antigravity Agent Integration (CLI, MCP Server & Skill)

Satisfactory Mapper ships with zero-dependency Python 3 stdlib tooling so Antigravity agents (including a Phase 4 planner in another workspace) can inspect live save telemetry, curate Mapper metadata, and submit validated surgical patch proposals for human approval without installing extra Python packages. Both the CLI and MCP server **never** write, export, upload, or load `.sav` files on disk or on the Dedicated Server: metadata annotations and patch proposals are persisted strictly in Satisfactory Mapper's own SQLite database and local plan file.

### Zero-Dependency CLI (`scripts/mapper_cli.py`)

Configure `MAPPER_URL` (default `http://localhost:8000`) and optional `MAPPER_API_KEY` (sent as `X-API-Key` for mutating metadata/proposal endpoints; read-only compute endpoints like `optimize-train` and `preview-patch` do not require an API key):

```bash
export MAPPER_URL="http://<unraid-ip>:8000"
export MAPPER_API_KEY="your-key-if-configured"

python3 scripts/mapper_cli.py triage --format md [--plan-only]
python3 scripts/mapper_cli.py factory "rubber"
python3 scripts/mapper_cli.py train "aluminum"
python3 scripts/mapper_cli.py optimize-train <train_id> --mode car_simulated
python3 scripts/mapper_cli.py balance --deficits-only [--plan-only]
python3 scripts/mapper_cli.py balance --item "Heavy Modular Frame"
python3 scripts/mapper_cli.py power
python3 scripts/mapper_cli.py plan-compare
python3 scripts/mapper_cli.py preview-patch ops.json
python3 scripts/mapper_cli.py propose-patch ops.json --title "Optimize Aluminum Loop" --rationale "Saves 1.2 min/loop"
python3 scripts/mapper_cli.py proposals --status pending
python3 scripts/mapper_cli.py dismiss-proposal 1 --reason "Superseded by revised loop"
```

Pass `--json` on any subcommand for raw JSON output.

### Stdio MCP Server (`integrations/antigravity/mcp_server.py`)

Implements MCP over newline-delimited JSON-RPC 2.0 on stdin/stdout using only Python 3 stdlib, exposing 17 safe tools:
- **10 read-only telemetry & preview tools**: `get_triage_summary`, `list_factories`, `inspect_factory`, `list_trains`, `inspect_train`, `optimize_train_loop`, `get_item_balance`, `get_power_grid`, `get_plan_comparison`, and `preview_patch`.
- **4 Mapper metadata & plan annotation tools** (Mapper SQLite / local plan JSON only): `set_factory_override`, `bulk_set_factory_overrides`, `set_station_override`, and `upload_plan`.
- **3 patch proposal approval-inbox tools** (Mapper SQLite only): `propose_patch`, `list_patch_proposals`, and `dismiss_patch_proposal`.

### Agent-to-Human Patch Approval Workflow

Agents can safely propose timetable, platform-mode, rename, or self-driving fixes without ever touching a `.sav` file:

1. **Simulate & verify**: Run `optimize_train_loop` (`POST /api/trains/{id}/optimize-loop`, read-only) and optionally `preview_patch` (`POST /api/patch/preview`, read-only) to confirm loop savings and inspect diffs.
2. **Propose to approval inbox**: Call `propose_patch` (`POST /api/patch/proposals`, API-key protected). Mapper validates all operations through `preview_patches` (rejecting structural errors like invalid station IDs, >100 stops, or forbidden liquid platform flips while preserving docked/drift warnings), stores the proposal as `pending` in SQLite, and broadcasts an SSE `proposal_created` event.
3. **Human review in Web UI**: Open the **Agent Proposals** tab inside the Patch Review modal to inspect the rationale, warnings, and live before/after diffs, then click **Approve & Stage**, **Open in Timetable Editor** (to tweak stops/filters first), or **Dismiss**.
4. **Manual export & offline test gate**: Staged proposals follow the standard verified `.sav` export, mandatory offline local Windows client load test, and `LoadSaveGame=false` server upload workflow below.

### Opt-In Skill & MCP Config Installer

Preview and install the Antigravity skill symlink (`~/.gemini/antigravity/skills/satisfactory-mapper`) and print the ready-to-paste `mcpServers` JSON snippet for `~/.gemini/antigravity/mcp_config.json`:

```bash
# Preview without modifying ~/.gemini/
./scripts/install_antigravity_skill.sh --dry-run

# Install symlink and print mcp_config.json snippet
./scripts/install_antigravity_skill.sh --mapper-url http://<unraid-ip>:8000
```

## Surgical `.sav` Export Safety Workflow

All save patching is strictly non-destructive and follows a multi-gate verification workflow:

1. **Preview & Safety Guards (`POST /api/patch/preview`)**:
   - Validates timetable stop limits (`MAX_STOPS = 100`), station references against `FGRailroadSubsystem`, and item filter descriptors.
   - Blocks edits affecting currently docked trains (`mDockingLocomotive`) or docked platforms (`mHasDockedActor` / `mIsLoadUnloading`) unless explicitly overridden.
   - Blocks `flip_platform_mode` on liquid freight platforms (`Build_TrainDockingStationLiquid_C`).
   - Flags `snapshot_drifted` if a newer save snapshot was ingested after the preview's base snapshot.

2. **Header Hash Policy (Option A: Unmodified `SaveDataHash` / `IsEditedSave` Notice)**:
   - Patched exports update `SaveName` to the requested output name and intentionally leave the header `SaveDataHash` unmodified (Option A).
   - Because the file contents differ from the original hash, Satisfactory may display an edited-save notice (`IsEditedSave`) in the load menu. This is expected and safe; the save loads normally in Satisfactory 1.2.6.

3. **Zero-Edit & Round-Trip Verification (`POST /api/patch/export`)**:
   - Every export creates a timestamped directory under `DATA_DIR/exports/` containing `original_backup.sav`, `patched_<timestamp>.sav`, and `diff_manifest.json`.
   - Before an export is accepted, the patcher performs mandatory automated verification: independent `SaveWorld.from_file` re-parsing of the written `.sav`, SHA-256 verification that every untouched object payload is byte-identical to the source, and semantic assertions on every patched property. Zero-edit round-trip fidelity is also covered in the automated test suite (`backend/tests/test_patcher_roundtrip.py`).
   - If any verification check fails, the candidate patched file is immediately deleted and the export is rejected.

4. **Mandatory Offline Local Windows Client Load Gate**:
   - Never upload a patched save directly to a live server without testing it locally first.
   - Copy `patched_<timestamp>.sav` to your local Windows Satisfactory save directory, launch the local game client offline, load the save, and confirm trains, timetables, and stations behave as expected.
   - Record the verification in the audit log via `POST /api/patch/exports/{export_id}/mark-tested` (`{"tested": true, "notes": "..."}`).

5. **Safe Dedicated Server Upload (`LoadSaveGame=false`)**:
   - `POST /api/server/upload` enforces three server-side gates:
     1. Explicit request flags `confirm_local_client_tested=true` and `confirm_server_write=true`.
     2. Audit database confirmation that the export passed round-trip verification (`verified=true`) and was marked `local_client_tested=true`.
     3. Live `EnumerateSessions` collision check rejecting any target save name that already exists on the server.
   - The multipart `UploadSaveGame` request **hardcodes `LoadSaveGame=false`**, so the Dedicated Server stores the new save file without restarting or switching the running session. Load the new save manually from the in-game Server Manager when ready.

## Phase 4 Plan Integration

Satisfactory Mapper validates structured factory and rail plans against [`schemas/factory-plan.v1.schema.json`](schemas/factory-plan.v1.schema.json) (JSON Schema Draft 2020-12):

- **Top-level fields**: `schema_version` (`"1.0"`), `plan_name`, `factories` (required), plus optional `game_build` (default `588266`), `phase`, `tolerance_pct` (default `5.0`), `global_targets`, `stations`, `train_routes`, `generated_at`, and `notes`.
- **Catalog Resolution**: Every item, recipe, and building field accepts either an official Satisfactory 1.2.6 `ClassName` (e.g., `Desc_IronPlate_C`) or an exact display name (e.g., `Iron Plate`), resolved strictly through the embedded 1.2.6 catalog (`catalog_1_2.json`). Ambiguous or unknown names fail validation loudly.
- **Filter Specs**: Train route stop filters support `[]` (none / `FGNoneDescriptor`), `"*"` (all items), or an explicit list of item names/ClassNames.
- **Loading & Comparing**:
  - Mount a plan file and set `PLAN_PATH=/data/my-plan.json`, or upload one at runtime via `POST /api/plan/upload`.
  - Query `GET /api/plan/compare` (or view the Plan Comparison panel in the UI) to compare actual factory production rates, global item net balances, stations, and train routes against the plan within `tolerance_pct`.
