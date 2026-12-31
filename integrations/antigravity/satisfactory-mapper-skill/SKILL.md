---
name: satisfactory-mapper
description: Query live Satisfactory 1.2.6 save telemetry via Satisfactory Mapper MCP tools or zero-dependency CLI for factory triage, bottleneck root-cause diagnosis, train loop optimization, power grid checks, item balance audits, and Phase 4 factory/rail planning. Trigger whenever asked about live Satisfactory factory status, starving or back-pressured lines, train issues, power headroom, item deficits, or Phase 4 expansion planning.
---

# Satisfactory Mapper Live Telemetry & Planning Skill

Use this skill whenever the user asks about their live Satisfactory 1.2.6 factory state, bottlenecks, train throughput, power grid headroom, item deficits, or Phase 4 factory/rail planning (including inside `/home/alexc/src/satisfactory-plan/` or any Antigravity workspace).

## 1. Access Methods (Strictly Read-Only / Preview-Only)

Prefer the configured `satisfactory-mapper` MCP server tools when available. If MCP tools are not connected in the current session, fall back to the zero-dependency Python 3 CLI (uses only Python stdlib):

- Environment variables:
  - `MAPPER_URL` (default `http://localhost:8000`, or the Unraid LAN URL such as `http://<unraid-ip>:8000`)
  - `MAPPER_API_KEY` (optional, sent as `X-API-Key` header if configured on the server)

| Goal | MCP Tool | CLI Fallback |
| --- | --- | --- |
| Prioritized triage brief | `get_triage_summary` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py triage --format md` |
| List factories | `list_factories` | (use `factory` or `triage`) |
| Inspect one factory | `inspect_factory` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py factory "<id-or-name>"` |
| List trains | `list_trains` | (use `train` or `triage`) |
| Inspect one train | `inspect_train` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py train "<id-or-name>"` |
| Simulate train loop optimization | `optimize_train_loop` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py optimize-train <train_id> --mode car_simulated` |
| Global item balance & locations | `get_item_balance` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py balance --deficits-only` |
| Power grid & fuel buffers | `get_power_grid` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py power` |
| Phase 4 plan vs live save | `get_plan_comparison` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py plan-compare` |
| Dry-run surgical patch preview | `preview_patch` | `python3 /home/alexc/src/satsifactory-mapper/scripts/mapper_cli.py preview-patch ops.json` |

## 2. Diagnostic Workflow

1. **Always start with triage**: Call `get_triage_summary` (`format: "markdown"`) or run `mapper_cli.py triage --format md`. This collapses duplicate downstream starving alerts under their upstream root causes and ranks fixes by blast-radius score (0 to 100).
2. **Drill into top root causes**:
   - Use `inspect_factory` to check linked extractors (`shared_factory_count`, purity, clock speed), attached rail terminal bays (`physical_direction`, `direction_mismatch`, fill percentages), machine statuses, and net flows.
   - Use `inspect_train` to check vehicle slots, bay alignment mismatches, unreachable stops, and car throughput capacities vs demand. Run `optimize_train_loop` (`mode: "car_simulated"`) to verify whether reordering stops saves loop time without cargo overflow or contamination.
   - Use `get_item_balance` with `deficits_only: true` or a specific `item_query` (a single-item match automatically returns producer, consumer, storage, platform, and freight car locations).
   - Use `get_power_grid` to verify headroom, battery drain, and generator fuel buffer minutes before recommending overclocking or new factories.
   - Use `get_plan_comparison` to see which Phase 4 targets, factories, stations, or train routes are short or unmatched.

## 3. Interpreting Triage Buckets, Blast-Radius Scores & `inferred` Flags

- **`action_required` (top_fixes)**: Ranked 0 to 100 by severity, downstream factories unlocked (`downstream_count`), power-grid risk, Phase 4 plan priority, and quick-fix availability. Focus remediation here first.
- **`expected_backpressure`**: Factories with full output buffers where no non-legacy downstream consumer is starving and no multi-output byproduct is jamming production. Do NOT treat healthy back-pressure as a defect. By contrast, multi-output byproduct jams (such as Heavy Oil Residue, Polymer Resin, or Water blocking a primary output) remain in `action_required`.
- **`advisory`**: Rail signal hygiene and informational notices. Address opportunistically, not ahead of root-cause starvation or power risk.
- **`inferred` flags**: Always check and disclose `inferred`, `inferred_flags`, `rate_inferred`, `deficit_inferred`, `stalled_inferred`, and `power_source: "formula_inferred"`. Clearly distinguish save-verified facts from inferred heuristics so the player knows what to double-check in-game.

## 4. Presenting Remediation Choices

Whenever diagnosing bottlenecks or planning Phase 4 fixes, present **2 to 3 prioritized, concrete options** with explicit trade-offs:
- Root cause being solved and downstream factories/items unlocked (`downstream_count`).
- Throughput gained, power impact (MW), and rail/logistics complexity.
- Execution path: quick surgical save patch (previewable via `preview_patch`, exported manually by the user) vs in-game factory/train/belt build.

## 5. Phase 4 Plan Schema Compliance

When authoring or updating factory and rail plan JSON files, strictly adhere to `/home/alexc/src/satsifactory-mapper/schemas/factory-plan.v1.schema.json`:
- JSON Schema Draft 2020-12 with `additionalProperties: false` on schema objects.
- Required top-level fields: `schema_version: "1.0"`, `plan_name`, `factories`. Optional: `game_build` (default `588266`), `phase`, `tolerance_pct`, `global_targets`, `stations`, `train_routes`, `generated_at`, `notes`.
- All item, recipe, and building names must use exact Satisfactory 1.2.6 `ClassName` values (e.g., `Desc_IronPlate_C`) or exact display names from `catalog_1_2.json`.
- Train stop filters must be `[]` (None), `"*"` (All), or an explicit list of valid item names/ClassNames.

## 6. Hard Safety Rules

- **Strictly read-only / preview-only**: Never auto-export, auto-upload, or auto-load saves on the Dedicated Server.
- **Never touch live saves on disk**: Never modify `/mnt/unraid/satisfactory/` or local Windows save folders.
- You may call `preview_patch` to validate proposed timetable/platform/train patch operations and show exact diffs and warnings to the user. Any actual save export, mandatory offline local Windows client load test, and `LoadSaveGame=false` server upload must be executed manually by the user through the Satisfactory Mapper Web UI.
