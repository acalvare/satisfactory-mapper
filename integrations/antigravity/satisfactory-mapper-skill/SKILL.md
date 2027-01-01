---
name: satisfactory-mapper
description: Query live Satisfactory 1.2.6 save telemetry and curate Mapper metadata via Satisfactory Mapper MCP tools or zero-dependency CLI for factory triage, plan-scoped filtering, bottleneck root-cause diagnosis, train loop optimization, power grid checks, item balance audits, and Phase 4 factory/rail planning. Trigger whenever asked about live Satisfactory factory status, starving or back-pressured lines, train issues, power headroom, item deficits, plan-only scope filtering, or Phase 4 expansion planning.
---

# Satisfactory Mapper Live Telemetry & Planning Skill

Use this skill whenever the user asks about their live Satisfactory 1.2.6 factory state, bottlenecks, train throughput, power grid headroom, item deficits, or Phase 4 factory/rail planning (including inside `/home/alexc/src/satisfactory-plan/` or any Antigravity workspace).

## 1. Access Methods

Prefer the configured `satisfactory-mapper` MCP server tools (18 tools total) when available. If MCP tools are not connected in the current session, fall back to the zero-dependency Python 3 CLI (uses only Python stdlib):

- Environment variables:
  - `MAPPER_URL` (default `http://localhost:8000`, or the Unraid LAN URL such as `http://<unraid-ip>:8000`)
  - `MAPPER_API_KEY` (optional, sent as `X-API-Key` header if configured on the server)

### Read-Only Telemetry & Preview Tools (11 tools; never touch `.sav` files or game server)

| Goal | MCP Tool | CLI Fallback |
| --- | --- | --- |
| Prioritized triage brief | `get_triage_summary` (`plan_only?`) | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py triage --format md [--plan-only]` |
| List factories | `list_factories` (`plan_only?`) | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py factory [--plan-only]` |
| Inspect one factory | `inspect_factory` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py factory "<id-or-name>" [--plan-only]` |
| List trains | `list_trains` (`plan_only?`) | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py train [--plan-only]` |
| Inspect one train | `inspect_train` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py train "<id-or-name>" [--plan-only]` |
| Simulate train loop optimization | `optimize_train_loop` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py optimize-train <train_id> --mode car_simulated` |
| Global item balance & locations | `get_item_balance` (`plan_only?`) | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py balance --deficits-only [--plan-only]` |
| Power grid & fuel buffers | `get_power_grid` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py power` |
| Authoritative plan JSON Schema & example | `get_plan_schema` (`include_example?`) | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py plan-schema [--schema-only] [--json]` |
| Phase 4 plan vs live save | `get_plan_comparison` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py plan-compare` |
| Dry-run surgical patch preview | `preview_patch` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py preview-patch ops.json` |

### Mapper Metadata & Plan Annotation Tools (4 tools; Mapper SQLite & local plan JSON ONLY)

These 4 tools modify ONLY Satisfactory Mapper's own SQLite metadata (`factory_overrides`, `station_overrides`) and local `factory-plan.v1.json`. They NEVER modify `.sav` files or contact the Dedicated Server.

| Goal | MCP Tool | CLI Fallback |
| --- | --- | --- |
| Rename, flag legacy, link/unlink plan, or note a factory | `set_factory_override` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py set-factory "<id-or-name>" [--name ...] [--legacy true\|false] [--plan-id <id> \| --clear-plan] [--notes ...]` |
| Batch-update multiple factory overrides | `bulk_set_factory_overrides` | (loop `set-factory` calls in CLI) |
| Attach or detach a station to/from a factory | `set_station_override` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py set-station "<id-or-name>" [--factory "<id-or-name>" \| --detach]` |
| Upload/validate `factory-plan.v1.json` | `upload_plan` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py upload-plan path/to/factory-plan.v1.json` |

### Patch Proposal Inbox Tools (3 tools; Mapper SQLite ONLY, human approval required)

These 3 tools submit, inspect, and dismiss validated surgical patch proposals stored ONLY in Satisfactory Mapper's SQLite `patch_proposals` table. They NEVER write, export, or upload `.sav` files. A human reviews each proposal in the Web UI Approval Inbox (`Approve & Stage`, `Open in Timetable Editor`, or `Dismiss`) before manually exporting and running the offline Windows client load test.

| Goal | MCP Tool | CLI Fallback |
| --- | --- | --- |
| Submit validated patch proposal for human review | `propose_patch` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py propose-patch ops.json --title "..." [--rationale "..."] [--created-by agent] [--snapshot-id N]` |
| List patch proposals and live diffs | `list_patch_proposals` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py proposals [--status pending\|staged\|dismissed\|all]` |
| Dismiss a patch proposal with optional note | `dismiss_patch_proposal` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py dismiss-proposal <id> [--reason "..."]` |

## 2. "In Plan" Scope Filtering (`plan_only=true` / `--plan-only`)

A factory has `in_plan = true` when it is NOT marked `is_legacy` AND either:
- It has an explicit `linked_plan_id` set via `set_factory_override` / `bulk_set_factory_overrides`, OR
- `plan_compare` auto-matched it to a planned factory in the active `factory-plan.v1.json`.

Pass `plan_only: true` in MCP tools (`get_triage_summary`, `list_factories`, `list_trains`, `get_item_balance`) or `--plan-only` in CLI (`triage`, `balance`, `factory`, `train`) to scope analysis exclusively to in-plan factories, stations attached to them, trains visiting at least one of those stations, and power circuits serving them. Use `clear_linked_plan: true` (CLI `--clear-plan`) to cleanly unlink a factory from a plan without touching its custom name, legacy flag, or notes.

## 3. Diagnostic Workflow

1. **Always start with triage**: Call `get_triage_summary` (`format: "markdown"`, optionally `plan_only: true`) or run `mapper_cli.py triage --format md [--plan-only]`. This collapses duplicate downstream starving alerts under their upstream root causes and ranks fixes by blast-radius score (0 to 100).
2. **Curate plan scope & labels when helpful**: Use `upload_plan` to load an updated `factory-plan.v1.json`, `set_factory_override` / `bulk_set_factory_overrides` to link factories to plan IDs or mark abandoned starter sites `is_legacy: true`, and `set_station_override` to fix misattached stations.
3. **Drill into top root causes**:
   - Use `inspect_factory` to check linked extractors (`shared_factory_count`, purity, clock speed), attached rail terminal bays (`physical_direction`, `direction_mismatch`, fill percentages), machine statuses, `in_plan` status, and net flows.
   - Use `inspect_train` to check vehicle slots, bay alignment mismatches, unreachable stops, and car throughput capacities vs demand. Run `optimize_train_loop` (`mode: "car_simulated"`) to verify whether reordering stops saves loop time without cargo overflow or contamination.
   - Use `get_item_balance` with `deficits_only: true`, optional `plan_only: true`, or a specific `item_query` (a single-item match automatically returns producer, consumer, storage, platform, and freight car locations).
   - Use `get_power_grid` to verify headroom, battery drain, and generator fuel buffer minutes before recommending overclocking or new factories.
   - Use `get_plan_comparison` to see which Phase 4 targets, factories, stations, or train routes are short or unmatched.

## 4. Interpreting Triage Buckets, Blast-Radius Scores & `inferred` Flags

- **`action_required` (top_fixes)**: Ranked 0 to 100 by severity, downstream factories unlocked (`downstream_count`), power-grid risk, Phase 4 plan priority, and quick-fix availability. Focus remediation here first.
- **`expected_backpressure`**: Factories with full output buffers where no non-legacy downstream consumer is starving and no multi-output byproduct is jamming production. Do NOT treat healthy back-pressure as a defect. By contrast, multi-output byproduct jams (such as Heavy Oil Residue, Polymer Resin, or Water blocking a primary output) remain in `action_required`.
- **`advisory`**: Rail signal hygiene and informational notices. Address opportunistically, not ahead of root-cause starvation or power risk.
- **`inferred` flags**: Always check and disclose `inferred`, `inferred_flags`, `rate_inferred`, `deficit_inferred`, `stalled_inferred`, and `power_source: "formula_inferred"`. Clearly distinguish save-verified facts from inferred heuristics so the player knows what to double-check in-game.

## 5. Presenting Remediation Choices

Whenever diagnosing bottlenecks or planning Phase 4 fixes, present **2 to 3 prioritized, concrete options** with explicit trade-offs:
- Root cause being solved and downstream factories/items unlocked (`downstream_count`).
- Throughput gained, power impact (MW), and rail/logistics complexity.
- Execution path: quick surgical save patch (simulated with `optimize_train_loop`, dry-run verified via `preview_patch`, and queued in the human-approval inbox via `propose_patch` for review in the Web UI) vs in-game factory/train/belt build.

### Agent Patch Proposal Workflow (`optimize_train_loop` -> `propose_patch` -> Human Approval)

When recommending a surgical timetable, platform-mode, rename, or self-driving fix:
1. Run `inspect_train` and `optimize_train_loop` (`mode: "car_simulated"`) to confirm distance/time savings with zero cargo overflow or contamination hazards.
2. Optionally call `preview_patch` to inspect exact before/after diffs and docked/drift warnings (read-only; works without an API key).
3. Call `propose_patch(title, rationale, operations)` (which auto-resolves `source_snapshot_id` from `/api/health` if omitted) to validate and queue the proposal in Satisfactory Mapper's SQLite approval inbox.
4. Report the proposal ID, verified diff summary, and any docked or snapshot-drift warnings to the user. The user reviews the proposal in the Web UI (`Agent Proposals` tab inside the Patch Review modal) to either **Approve & Stage**, **Open in Timetable Editor** to tweak stops/filters first, or **Dismiss**, and then manually exports, runs the mandatory offline local Windows client load test, and uploads with `LoadSaveGame=false`.

## 6. Phase 4 Plan Schema Compliance & Publishing Workflow

Before generating or updating `factory-plan.v1.json`, always fetch the live authoritative schema, conventions, and validated example first, then publish back to Satisfactory Mapper:
1. **Fetch schema & conventions**: Call MCP `get_plan_schema` (`include_example: true`, or CLI `mapper_cli.py plan-schema [--schema-only] [--json]`, or HTTP `GET /api/plan/schema`).
2. **Author strictly to schema**:
   - JSON Schema Draft 2020-12 with `additionalProperties: false` on schema objects.
   - Required top-level fields: `schema_version: "1.0"`, `plan_name`, `factories`. Optional: `game_build` (default `588266`), `phase`, `tolerance_pct`, `global_targets`, `stations`, `train_routes`, `generated_at`, `notes`.
   - All item, recipe, and building names must use exact Satisfactory 1.2.6 `ClassName` values (e.g., `Desc_IronPlate_C`) or exact display names from `catalog_1_2.json`.
   - Train stop filters must be `[]` (None), `"*"` (All), or an explicit list of valid item names/ClassNames.
   - Use `stations[].bays[]` (1-indexed) and `is_merged` for merged stations, `fleet_count`/`consist`/`expected_loop_min`/`locked` on `train_routes[]`, and Unreal X/Y meters (`cm / 100`) in `match_hints.approx_coords_m`.
3. **Validate & publish**: Call MCP `upload_plan` (passing `plan_json_path` or inline `plan_json`, or CLI `mapper_cli.py upload-plan path/to/factory-plan.v1.json`) to validate against the schema and 1.2.6 catalog and load it into Satisfactory Mapper, then call `get_plan_comparison` to verify live save matching.

## 7. Hard Safety Rules

- **Mapper metadata & proposal inbox vs `.sav` files**: `set_factory_override`, `bulk_set_factory_overrides`, `set_station_override`, `upload_plan`, `propose_patch`, and `dismiss_patch_proposal` write ONLY to Satisfactory Mapper's own SQLite database and local plan JSON file.
- **Strictly read-only / preview-only for `.sav` files and Dedicated Server**: Never auto-export, auto-upload, or auto-load `.sav` files on the Dedicated Server.
- **Never touch live saves on disk**: Never modify `/mnt/unraid/satisfactory/` or local Windows save folders.
- You may call `preview_patch` (read-only) and `propose_patch` (SQLite approval inbox only) to validate proposed timetable/platform/train patch operations and queue them for human review. Any actual `.sav` export, mandatory offline local Windows client load test, and `LoadSaveGame=false` server upload must be executed manually by the user through the Satisfactory Mapper Web UI.
