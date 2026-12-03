# GORR — Changelog & Release Tracker

All notable changes to the GORR skill. Format: [Keep a Changelog](https://keepachangelog.com),
versioning: [SemVer](https://semver.org).

- **MAJOR** — breaks existing trackers (item keys, required columns) or the dashboard contract
- **MINOR** — new views, tabs, customizations or collection logic; old trackers still load
- **PATCH** — wording, layout/CSS fixes, bug fixes, description tuning

Two versions are tracked independently:
- **Skill version** — `VERSION`, `SKILL.md` frontmatter `metadata.version`, `listing.yaml` `version`
- **Tracker schema** — `SCHEMA_VERSION` in `scripts/tracker.py` (only bumps when CSV/JSON fields change)

Use `python scripts/bump_version.py <major|minor|patch> "summary"` to bump all three files and open a new entry.

## Release history

| Version | Date | Tracker schema | Status | Summary |
|---------|------|----------------|--------|---------|
| 1.6.3 | 2026-12-03 | gorr-tracker/1.4 | Released | Claude Code congruence: environment-neutral paths/tools, accurate collector key docs, rebuilt gorr.skill |
| 1.6.2 | 2026-11-30 | gorr-tracker/1.4 | Draft | Live-verified fixes: owner filters by tag ID, discover command for 300k+ candidate discovery, migrate for v1.6.0 cycles |
| 1.6.1 | 2026-11-30 | gorr-tracker/1.4 | Draft | 300k+ double check: tag_names owner filters, derived grouped owners, Identity recount at scale, module counts via product |
| 1.6.0 | 2026-11-30 | gorr-tracker/1.4 | Draft | Scale-mode hardening from the 200k+/500k stress test: compact output, grouped owners, embed, churn probe, safer recounts |
| 1.5.0 | 2026-11-30 | gorr-tracker/1.3 | Draft | 30-day cycle view (timeline, action Gantt, phase windows/status) + all questions up front |
| 1.4.0 | 2026-11-30 | gorr-tracker/1.3 | Draft | Clickable Module → Global filter for findings views + Global selection |
| 1.3.0 | 2026-11-27 | gorr-tracker/1.3 | Draft | Scale mode: 200k+ asset / MSSP tenants via MCP counts + sampling, scope tracking |
| 1.2.1 | 2026-11-23 | gorr-tracker/1.2 | Released | Description and Exchange listing aligned with current scope |
| 1.2.0 | 2026-09-28 | gorr-tracker/1.2 | Released | Owner of each asset from its Tenable tag (owner tag category) |
| 1.1.0 | 2026-09-25 | gorr-tracker/1.1 | Released (baseline) | Carry-over + recovery plan, real plugin IDs, GORE → GORR rename |
| 1.0.0 | 2026-06-22 | gorr-tracker/1.0 | Released | Initial release |

---

## [Unreleased]

### Added
### Changed
### Fixed

---

## [1.6.3] — 2026-12-03

### Added
- SKILL.md "Where GORR runs" section: `$SKILL_DIR` / `$GORR_IN` / `$GORR_OUT` placeholders and a tool map for
  Claude Desktop / claude.ai vs Claude Code, so the same flow works in both.
- README "Where files go" table for Desktop vs Code.
### Changed
- SKILL.md, `references/scale-mode.md`: no hardcoded `/mnt/user-data/uploads` / `/mnt/user-data/outputs` paths;
  Desktop-only tools (`SendUserFile`, `present_files`, `device_*`) marked as such, with the Claude Code equivalent.
- In Claude Code the Exposure View collector can run through the Bash tool when keys are available without a prompt.
- `tracker.py` / `gorr_phases.py`: `--out-dir` defaults to `$GORR_OUT`, else `/mnt/user-data/outputs` when it
  exists, else the current folder.
- `gorr.skill` rebuilt from the repository files (README and listing.yaml were out of date in the archive).
### Fixed
- README described the collector as reading keys only from environment variables and mentioned `.env`; it reads
  env vars, then `tenable_keys.txt`, then a hidden prompt, and has no `.env` support.


## [1.6.2] — 2026-11-30

### Added
- Scale: `gorr_scale.py discover` (pages → names → summary): VM from the workbench aggregate, the rest by
  name-jump (≤ 30k findings) or stride sampling with an exact `rest_uncovered` figure and an optional 2nd round.
- Scale: `owners --stage map` maps owner values to tag UUIDs; rank and split filter by `tag_ids`.
- Scale: `gorr_scale.py migrate` merges v1.6.0 "Other owners" + "No owner tag" pairs into one exact row;
  `counts` refuses unmigrated v1.6.0 trackers.
- Sanity checks: owner counts all 0 (filter not matching) stop `owners --stage apply`; owner counts above the
  plugin total are listed (`owner_counts_above_total`, `owner_overlap_plugins`).

### Changed
- Step A pages use `limit=20` (name-jump) or `limit=3` (stride) to keep discovery text small.

### Fixed
- v1.6.1 wrote owner filters as `tag_names = ["Category:Value"]`, which matches nothing (verified live): every
  owner count would have been 0. Bare names can also merge tags from two categories (Windows: 7,338 vs 5,526).


## [1.6.1] — 2026-11-30

### Added
- Scale: `owners --stage rank --tags-json` ranks owner values from `tenable_one_search_tags` severity counts
  (1–2 calls instead of one per value); `tag_name_format` for owner tags without a `Category:` prefix.
- Scale: Identity IoE rows are re-counted on tracking runs (`count_item` queries by IoE name + TENABLE:IE).
- scale-mode.md: live-verified MCP facts (tag filter, multi-value OR, 250-value filters, offset 500,000) and a
  discovery budget check for 300k+ tenants.

### Changed
- Owner filters go inside `filters` as `tag_names`, never the `tag` parameter.
- Owner values outside the top N and untagged hosts form one derived row, "Other owners or untagged"
  (plugin total − top-N counts): no query carries a long list of tag values. Excluded from owner coverage %.
- Module map at scale uses the `product` filter (findings cannot be filtered by `exposure_classes`).

### Fixed
- Owner counts failed with "Tag not found" on Tenable One tags without a category (`tag` parameter).
- v1.6.0 counted the grouped owners with a ~185-value tag list repeated in every per-plugin call (~0.5 MB typed
  into the conversation on a 300k tenant).
- Identity rows on Scale tracking runs were never re-counted and stayed "Not re-scanned / Unverified".


## [1.6.0] — 2026-11-30

### Added
- Scale: `gorr_scale.py owners` (rank → split → apply) counts owner splits only for the planned plugins, top 15
  owner values plus one grouped "Other owners" scope (`scope:__other__`); bundles counted once per owner.
  500k assets / 200 owners: ~1,430 baseline calls instead of ~12,000, 1,097 tracker rows instead of 5,525.
- Scale: `gorr_scale.py embed` — compact columnar JSON for the dashboard (0.73 MB at 1,480 rows, 1.2 MB at
  5,525) with a JS decoder (tracker-schema.md §12).
- Scale: `gorr_scale.py probe` — re-reads sampled assets of unchanged actions to flag possible churn (fixed hosts
  replaced by new ones).
- Scale: optional `queries --stage owner` (action × owner) between plugin and scope.
- Tracker: `Estimated` state for pro-rated scope counts, `regressed_by` column and "Regressed +N" flag,
  `counts.estimated` / `counts.regressed`, `cycle.tenant`, `cycle.other_owner_values`, `--quiet`.
- Stress-test harness results documented in scale-mode.md (210k / 500k assets, 40 / 200 owners).

### Changed
- Tracker prints a compact summary (~3 KB; `--quiet` < 1 KB) instead of the whole cycle (~600 KB on Scale runs).
- `gorr_phases.py rephase` prints counts per move and writes the item list to `<out>_moves.json`.
- `gorr_tracker.json` written compact; tracking stdout warnings grouped (not one line per scope).
- Recount budget scales with the work: 25 per moved plugin, 100–500 (was a flat 250); exact counts are kept and
  only the remainder is pro-rated.
- Plan: greedy re-rank only for the first `max_actions` picks (1,000 candidates: 67 s → 2 s, same plan);
  above 400 candidate actions the best 400 are kept; Backlog shown as "up to X pts".
- Sampled assets ordered Crown Jewels first, then by AES drop, before the 2,000 cut.
- Owner CSV file names transliterate accents (São Paulo → Sao_Paulo) and add a hash on collisions.
- Portfolio labels rows by tenant (file path added when two would look the same).

### Fixed
- A plugin planned in two actions produced duplicate tracker keys and one row was silently dropped; it is now
  tracked once in its earliest action with both credits, and tracker.py refuses clashing keys.
- `rephase` on a paced Scale plan piled every open action into one phase and left the next empty; it now paces
  the remaining drop and never leaves an open phase empty while a later one has actions to spare.
- Plan could leave a phase with no actions when Phase 1 overshot; one action now moves forward, else the card
  says "Target already met by earlier phases".
- `counts` silently accepted typo'd or foreign result keys and unanswered queries; it now refuses them unless
  `--allow-partial`.
- Untagged scope warning said "1 asset"; it now gives the rows and the size of the largest one.


## [1.5.0] — 2026-11-30

### Added
- Section C "Remediation phases — 30-day cycle" restored as a mandatory heading and expanded: C1 cycle line
  (D0 → D30, phases, target vs. reached, today's day and open phase), C2 pacing note, C3 30-day timeline ribbon
  (day axis with weekend shading, phase segments with target/score/actions, due-day milestones, action Gantt lane
  with Extended-effort tails and pinned-action cap, today marker, progress overlay on tracking runs, tooltips,
  click-through to the phase detail, module-filter aware counts), C4 phase cards with window line and status chip
  (Open now / Upcoming / Closed · X% fixed / Missed), C5 phase detail. Cards and timeline stay in sync.
### Changed
- **All questions up front.** Every run asks everything it needs before any data collection, in two
  AskUserQuestion rounds: Round 1 = first run or follow-up (Q0), Exposure View file (Q1), language (Q3);
  Round 2 = phases (Q2), owner tag category (Q4), Crown Jewel tag (Q5), target score/card (Q6). Step 0
  pre-checks (uploads, tracker, tag categories) feed recommended answers; answers are saved in
  `cycle.run_settings` so follow-ups can recommend them. No questions mid-run. (From the 27 Nov proposal.)
- Module filter also recomputes the timeline counts and dims other modules' action bars


## [1.4.0] — 2026-11-30

### Added
- Module → Global drill-down: every module row in the panel under the gauge is clickable and filters all
  finding views (phase Tabs 1–4, All phases + Backlog, Backlog strip, phase-card counts, A2 tiles, CSV exports)
  to that module; a "Global — all modules" row/option returns to every finding. Synced Module dropdown in the
  phase filter bar, active chip, URL hash `#module=`, Unclassified bucket, empty-module message. Data comes from
  an embedded `ASSET_CLASSES` map; tracker schema unchanged. (Ported from the gorr-copy-qa-v QA build.)


## [1.3.0] — 2026-11-27

Built from 1.2.1. The earlier large-environment variant (bulk export collector with API keys and scripts on
the customer's computer) is **not** part of this line.

### Added
- **Run size gate** in SKILL.md: three `limit=1` counts pick Standard or Scale before any collection
- **Scale mode** (`references/scale-mode.md`), MCP only: candidate discovery by VM aggregate or name-jump
  paging, exact counts per plugin / owner tag / action (`limit=1` totals, multi-value OR filters), ~25 sampled
  assets per action for the AES evidence, write-as-you-go working files with a resumable `state.json`
- `scripts/gorr_scale.py` (workspace only, stdlib): `plan` (sample-extrapolated lazy greedy with shared asset
  state, 95% intervals, compromise / exploited pins, `max_actions` cap, achievable pacing when targets are out
  of reach, bundle rows for large rollups), `queries` + `counts` (action → plugin → owner drill-down recount
  with a call budget and pro-rated estimates), `split` (one CSV per owner), `portfolio` (MSSP rollup)
- Tracker schema 1.3: **scope items** (`asset_id = scope:<owner>`, `asset_type = SCOPE`) with
  `instances_baseline` / `instances_open`, verified from `scope_counts`; `partially_fixed` count;
  `pct_instances_fixed` per phase; carry-over puts only the still-open share at risk; `cycle.run_size`
### Changed
- Owner rollup counts the assets a scope stands for, not the scope row
- Phase wrapper ships as `scripts/gorr_phases.py` (was inlined in Appendix B; code unchanged) — SKILL.md −190 lines
- Baseline plan and sampled assets travel in `cycle.scale_summary`, so tracking runs can show them
### Fixed
- `tracker.py` rounded running sums after every item (`phase_planned_delta`, carry-over and owner
  `pts_at_risk`, owner `est_score_delta`), losing thousands of tiny per-item deltas on large tenants
  (Phase 4 showed 0.35 instead of 0.68). Sums are now rounded once at the end; Standard-path output unchanged
### Tested
- Synthetic 210k-asset tenant, 140 candidate actions, 5 phases: plan → baseline tracker through the phase
  wrapper → drill-down recount against a ground truth (exact with 413 calls; 0.18% instance error with a
  250-call budget) → tracking run → owner split → portfolio. Standard-path trackers are unchanged.


## [1.2.1] — 2026-11-23

### Changed
- SKILL.md description rewritten for the current scope: official Exposure Score from the Exposure View JSON
  (uploaded or pulled), module → Global model incl. Identity Exposure IoEs, 2–6 phases, EN/PT, read-only;
  stays under the 1,024-character limit
- `listing.yaml` description aligned with the same scope (N phases instead of fixed four, Exposure View,
  Identity Exposure, read-only); `identity-exposure` and `exposure-view` tags added


## [1.2.0] — 2026-09-28

### Added
- Owner of each asset taken from its Tenable tag in a configurable owner tag category (`owner_tag_category`,
  auto-detected by name when not set) and re-read every run — `references/tracker-schema.md` §10
- Tracker schema 1.2: `owner_source`, `owner_tag` columns; `COMPARISON.owner_coverage` and `COMPARISON.owners`
- Owner coverage strip + Owners mini-table in Section A2; Owner (tag) column in all tabs; per-owner bulk assign;
  owner coverage in Section G and the executive summary
- MCP collection notes for tag categories and per-asset tags
### Changed
- `owner` is no longer free text on tagged assets: the Tenable tag wins, typed owners move to `notes`;
  the column is read-only in the Tickets tab when it comes from a tag
- `suggested_owner_team` is a hint for untagged assets only; carry-over `by_owner` uses "No owner tag"


## [1.1.0] — 2026-09-25 — baseline for version tracking

> Reconstructed from the installed skill; this is the first version under formal tracking.
> Details of intermediate edits before today were not recorded.

### Added
- Carry-over check for past-due phases: classification, impact on each phase target, recovery plan,
  escalation L1–L3, Carry-over tab (Tab 4) — `references/carryover.md`
- Tracker schema 1.1 with `carryover_*` / `recovery_*` fields (1.0 files still load)
- Real Tenable plugin ID resolution and verification — `references/plugin-id-resolution.md`
- Remediation actions grouping plugins (`action_id`, `action_name`), bulk-assign per action
- Type-aware By-asset view for identity objects (IDENTITY / ACCOUNT / GROUP / RESOURCE)
- Active-compromise override (pinned to Phase 1 + red banner)
- Section G — Method & data limits

### Changed
- Renamed GORE → GORR; legacy `gore_tracker.*` files still accepted
- By vulnerability tab: one row per Tenable plugin in the phase; By asset tab lists every plugin per asset

## [1.0.0] — 2026-06-22

### Added
- Initial release: 4 cumulative phases (10/20/30/40%) in a 30-day cycle, Quick Win Score,
  CSV/JSON ticket tracker, tracking runs, executive dashboard
