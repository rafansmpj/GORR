# GORR Scale mode — large tenants (tens of thousands to 200k+ assets), MCP only

Read this when the sizing gate in SKILL.md picks **Scale**. Everything else in SKILL.md still applies
(questions, S0 official score, S0b module levers, S0c Identity, phases, owners from tags, carry-over,
dashboard design). This file only changes **how data is collected, planned and tracked** so the run fits
the MCP and the conversation.

No API keys, no scripts on the customer's computer: all collection goes through the Tenable MCP, and the
arithmetic runs in Claude's own workspace with `scripts/gorr_scale.py` (stdlib only, no network).

Contents: 1. Why the Standard path breaks · 2. Rules for the whole run · 3. Step A — discover candidates ·
4. Step B — exact counts · 5. Step C — sample the evidence · 6. Step D — plan · 7. Tracker and tracking runs ·
8. Dashboard at scale · 9. MSSP / several tenants · 10. What to disclose

---

## 1. Why the Standard path breaks

The Standard path pages every prioritized finding (plugin × asset) into the conversation, resolves every
asset, and writes one tracker row per pair. At 200k assets that is hundreds of thousands of rows: MCP calls
time out or truncate, the context fills before the plan is built, and the tracker/HTML become too heavy to
open. Scale mode keeps the same scoring model but changes the unit of work:

| Standard | Scale |
|---|---|
| List every finding instance | Count instances per plugin and per owner tag (`limit=1`, read `total`) |
| Resolve every affected asset | Sample ~25 affected assets per action; extrapolate with a 95% interval |
| Tracker row = plugin × asset | Tracker row = plugin × owner tag (**scope item**); big rollups = one bundle row per owner |
| Verify a fix per asset | Re-count open findings per scope; drill down only where something moved |

Two facts from the live MCP make this exact rather than approximate where it matters:
- `tenable_one_search_findings` returns `total` even with `limit=1`, and filters on `finding_detection_id`,
  `state` and asset tags. Counts per plugin × owner are exact.
- **Owner tags: filter by tag ID.** Verified live (Nov 2026) on one VM tag, *Operating System: Windows Server
  2016* (141 critical findings), and one shared name, *Windows*:

  | Filter in `filters` | Result |
  |---|---|
  | `tag_ids = [uuid]` | exact (141; 5,526 for Windows = same as `tag="Operating System:Windows"`) |
  | `tag_names = ["Windows Server 2016"]` (value only) | 141 — but `["Windows"]` gave **7,338**: it also matched a Tenable One tag named "Windows" |
  | `tag_names = ["Operating System:Windows Server 2016"]` | **0, silently** |
  | `tag="Linux"` parameter (tag without a category) | error "Tag not found" |

  So: map every owner value to its UUID first (`owners --stage map`, from `tagging_list_tag_categories_and_values`
  for the owner category; Tenable One-native tags show their ID in `tenable_one_search_tags`). Without a UUID the
  scripts fall back to `tag_names` with the bare value and the sanity checks in §4 catch collisions and zero
  matches. Never write `Category:Value` into `tag_names`. Several values match **any** of them (3,307 + 476 =
  3,783).
- A filter with several values matches **any** of them (verified: 51 + 10 = 61). One call counts a whole
  action (all its plugin IDs) at once.
- `asset_id` is **not** filterable on findings, which is why per-asset verification is not attempted here.
  Neither is `exposure_classes`: split findings by module with the `product` filter (TENABLE:VM, :CLOUD,
  :WAS, :OT, :IE, :ASM).
- Long value lists work (a 250-value filter returned the exact count) and deep offsets work (offset 500,000 on
  a 1.13M-finding tenant), so sampling slices at ⅓ and ⅔ of a big result set are safe. But every value is
  typed into the call: never repeat a long list across many calls (see §4).

---

## 2. Rules for the whole run

1. **Counts before rows.** Use `limit=1` and read `total` whenever a number is what you need. Ask for rows
   only for discovery pages and samples, at most 50 per call.
2. **Write as you go, don't repeat.** After every batch of MCP results, append the compact facts to
   `gorr_work/*.jsonl` with one Bash heredoc (`candidates_raw.jsonl`, `counts.jsonl`, `samples.jsonl`) and
   move on. Do not restate rows in the reply; the files are the memory of the run.
3. **Checkpoint.** Keep `gorr_work/state.json` = `{"step": "...", "done": [...], "next": "..."}` updated after
   each step. If the run is interrupted or the conversation continues later, read it and resume from `next`
   instead of starting over. Say in the reply when you resumed.
4. **Parallel batches.** Count calls are independent: send 15–25 in one message.
5. **Timeouts.** A call that times out is retried once with a narrower filter (one VPR band, one
   `exposure_classes` value, one owner tag). Never fall back to listing rows to "see what's there".
6. **Keep script output small.** Every `gorr_scale.py` command prints a short summary; run the tracker and
   the phase wrapper with `--quiet`, and read anything else from the output files with a short script. Never
   `cat` a tracker, a comparison or a jsonl file into the conversation.
7. **Avoid the heavy tools.** No `workbenches_export_*` and no unfiltered High-severity workbench lists (they
   time out on large tenants). `workbenches_list_vulnerabilities(severity="critical")` is fine as a
   discovery shortcut (§3).

---

**Collected files already supplied.** When the user brings data already collected through the MCP (a
`candidates.json` in the §6 format, or the jsonl files of §2), treat Steps A–C as done: validate the file
(counts present, samples per action, owner category named), say what is missing, and go straight to Step D.

## 3. Step A — discover candidate plugins (distinct names, not instances)

Goal: the distinct plugins worth planning, with counts, without paging every finding into the conversation
(a 50-row page is ~10 KB of text; paging ~1,500 names would overflow the conversation long before the call
count matters). Split the VPR ≥ 9 band in three — counts first (`limit=1`), all in one batch:
`vpr_min=9` total; + `product = TENABLE:VM`; + `product != [TENABLE:VM, TENABLE:IE]` (the "rest").
Reference tenant (Nov 2026): 9,281 = 6,084 VM (all Critical severity) + 3,197 rest; Identity has no VPR.

1. **VM — workbench aggregate.** `workbenches_list_vulnerabilities(severity="critical")` returns the top 200
   plugins, most frequent first, already grouped with counts: one call covers what the Quick Win ranking needs.
   Count VM VPR ≥ 9 with `finding_severity = HIGH`; only if that is not 0, also call `severity="high"`
   (retry once with `age` if it times out). Save the rows as JSON `[{plugin_id, name, count}]`. If the
   aggregate returns nothing, treat VM as part of the rest.
2. **Identity — S0c** (IoE names by exclusion, counts per IoE).
3. **The rest** — `gorr_scale.py discover --stage pages --total <rest total>`:
   - **≤ 30,000 findings → name-jump** (exact, every name): `sort="finding_name:asc"`, **`limit=20`**, take the
     distinct names, count each (`finding_name = X`, `limit=1`, in parallel), next offset = offset + Σ counts.
     Rows of one name are contiguous (verified at offset 4,640). Each page costs 1 + (names on page) calls.
   - **> 30,000 → stride sampling**: the command writes ~200 page queries at evenly spaced offsets (3 rows each,
     sorted by name; deep offsets work — verified at 500,000). Every plugin with more findings than the stride
     is guaranteed to be hit. Record `{page, names}` per page, then `discover --stage names --results pages.jsonl
     --workbench wb.json` → one count per new name, then `discover --stage summary --results counts.jsonl
     --workbench wb.json --total <rest total>`. It prints `rest_uncovered` = findings in plugins smaller than the
     stride (exact). **Above 25%, run a second round** (`--pages 400`, run only the new midpoint offsets,
     `--known counts.jsonl`). Simulated on 150k findings / 2,000 names: round 1 = 322 calls, top-20 all found;
     round 2 = +286 calls, top-60 all found, 28% left uncovered — all in plugins under 373 findings each.
     Name-jump would have cost ~4,000 calls.
4. Put `rest_uncovered` (count and %) and the method used in Section G.

For every candidate record `{plugin_id, plugin_name, vpr_band, severity, instances, cves?}` in
`candidates_raw.jsonl`. Resolve `plugin_id` (= `finding_detection_id`) the way
`references/plugin-id-resolution.md` says; with name-jump paging the page rows already show the ID when the
MCP exposes it, otherwise one `finding_name = X` row gives it.

**Cap the candidate set.** Rank by `instances × band weight` (critical 1.0, high 0.5) and keep the top
~200 plugins, plus any Crown Jewel / exploited-in-the-wild plugin outside the cut. Group them into
remediation actions (SKILL.md §2b) before Step C: sampling is per action.

---

## 4. Step B — exact counts

All `limit=1`, all in parallel batches, all appended to `counts.jsonl`:

- **Population.** S1 band counts (already count-based) and S0b `N_G` / `N_c`.
- **Per plugin:** open instances (`finding_detection_id = id`, `state ∈ {ACTIVE, RESURFACED}`).
- **Owner splits — only for the planned plugins, after a first plan.** Counting every candidate plugin × every
  owner value does not fit (200 plugins × 200 owners = 40,000 calls). Instead:
  1. Run `plan` once with plugin totals and samples but no `owners` (it plans the same actions: owners do not
     change the score). `plan_summary.json` lists `owner_split_units`: one unit per planned plugin, and one per
     **bundle** action (counted once per owner with all its IDs OR-ed — bundle rows are in findings anyway).
  2. **Map owner values to tag IDs:** save the `tagging_list_tag_categories_and_values` output and run
     `owners --stage map --vm-tags vm_tags.txt` (writes `owner_tag_ids` for the owner category).
  3. **Rank the owner values** from `tenable_one_search_tags` (1–2 calls: each tag's id and critical/high
     counts), saved as `[{id, name, critical, high, assets}]`: `owners --stage rank --tags-json tags.json`. With
     a map, only that category's tag IDs are ranked (a same-named tag elsewhere is ignored).
  4. `owners --stage split` → one call per unit × **top 15** owner value (`--top`), filtered by tag ID.
  5. `owners --stage apply` writes `owners` into `candidates.json` and `other_owner_values`, then rerun `plan`.
     It refuses to write when the owner counts are 0 on most units (filter not matching), and lists units whose
     owner counts exceed the plugin total (hosts with two owner values, or a name collision) — say so in Section G.
     Everything outside the top 15 — the other owner values **and** hosts with no owner tag — is one derived
     row per plugin, "Other owners or untagged" (`scope:__other__` = plugin total − top-15 counts). It is never
     counted with a list of tag values, so no call carries a long list. Report tenant-wide untagged assets from
     the tag counts (assets in the owner tags vs `N_G`) in Section G.
  Budget: units × 15 (+1–3 map/rank calls). Tested at 320k assets / 120 owners: 1,395 calls, every query under
  500 bytes, 1,124 tracker rows, every re-counted scope exact. At 500k / 200 owners: ~1,230 calls.
- **Per action:** one call with all its plugin IDs (OR) gives the findings the action clears.
- **Crown Jewels:** per action + `tag="<Crown Jewel tag>"` → `crown_jewel_instances`.
- **Affected assets** per action: the largest single-plugin count is the floor; for actions whose plugins
  sit on different hosts (rare), use the sum capped by the class population and say it is an estimate.

---

## 5. Step C — sample the evidence (per action)

The score effect depends on each affected asset's AES and weakness mix, which only asset records show.
Sample instead of resolving everything:

1. For the action's largest plugin, fetch three small slices of its findings — `limit=9` at offsets 0,
   ⌊total/3⌋ and ⌊2·total/3⌋ (sorted by `finding_name` then default order) — and take their asset IDs.
   Actions with ≤ 25 affected assets: take all of them.
2. Resolve every sampled asset ID with `tenable_one_search_assets(filters=asset_id in [...])`, up to 50 IDs
   per call, shared across actions (the same host often appears in several samples — that overlap is what
   lets the planner avoid double credit). Keep `aes`, `acr`, `critical/high/medium/low_weakness_count`,
   and for the sampled-assets view `name`, `asset_class`, `owner` (tag value), `crown_jewel`, plus IP / OS when
   the record has them.
3. `removes` per sampled asset = the weaknesses the action clears there: its plugins' band, one weakness
   per plugin, at most `round(action instances ÷ affected assets)` and never more than the asset has in that
   band. Superseded rollups share CVEs, so this is deliberately conservative.
4. Append one line per action to `samples.jsonl`.

At ~25 assets per action and 60 actions this is ~1,500 asset records, resolved in ~30–40 calls, and it
never grows with tenant size.

---

## 6. Step D — plan with `scripts/gorr_scale.py plan`

Assemble `gorr_work/candidates.json` from the jsonl files:

```json
{
  "organization": "ACME", "tenant": "acme-prod", "owner_tag_category": "Owner", "backlog_min_vpr": 9.0,
  "score": {"ces": 412, "n_population": 210000, "k": 0.92, "phase_count": 4,
            "phase_targets_pct": [10, 20, 30, 40], "run_date": "2026-11-27",
            "max_actions": 60, "bundle_over": 3},
  "actions": [{
    "action_id": "GORR-A01", "action_name": "Windows cumulative update — servers", "fix_type": "OS Patch",
    "effort": 1, "assets_affected": 8400, "crown_jewel_instances": 12, "chokepoint": false,
    "exploited": false, "compromise": false, "suggested_owner_team": "Infra / Windows",
    "plugins": [{"plugin_id": "150374", "plugin_name": "KB5003694 …", "vpr_band": 9, "severity": "Critical",
                 "instances": 8100, "cves": ["CVE-2021-31956"],
                 "owners": {"Infra SP": 5100, "Finance": 2200, "__untagged__": 800}}],
    "sample": [{"asset_id": "…", "name": "srv-sp-db01", "asset_class": "DEVICE", "owner": "Infra SP",
                "aes": 912, "acr": 9, "crit": 14, "high": 31, "med": 40, "low": 2,
                "removes": {"crit": 1}, "aes_floor": 0}]
  }]
}
```

`ces`, `n_population` and `k` come from S0/S1 (official score when available; otherwise computed, k = 1).
On multi-module tenants use the Global model (S0b): `n_population = N_G` and `k = k_G`. Then:

```bash
python3 $SKILL_DIR/scripts/gorr_scale.py plan --candidates gorr_work/candidates.json --out-dir gorr_work
```

What `plan` guarantees (stress-tested at 210k and 500k assets, 250 and 1,000 candidate actions, ~2 s):
- **Speed.** Only the first `max_actions` picks are re-ranked after every pick; the rest is scored once as
  Backlog ("up to X pts", overlaps not deducted). Above 400 candidate actions it keeps the best 400 (pins
  always kept) and says so in `warnings` — disclose it in Section G.
- **One row per plugin.** A plugin planned in two actions is tracked once, in its earliest-phase action, with the
  other action's credit added to that row (total planned drop unchanged). An action left with no rows shows
  `tracked_under` in `plan_summary.json`: render it as "tracked under GORR-A010".
- **No empty phase** while a later phase has two or more actions: the first unpinned one moves forward. A phase
  that is still empty carries `note = "Target already met by earlier phases"` — print that on its card.
- **Sampled assets** are ordered Crown Jewels first, then by projected AES drop, before the 2,000 cut
  (`sampled_assets_total` keeps the real count), and each carries the actions it is evidence for (used by `probe`).

It runs S2/S3 on the samples (shared asset state, lazy greedy re-ranked after every pick, compromise and
exploited-in-the-wild pins first), extrapolates each action as `k × mean ΔAES × assets_affected ÷ N` with a
95% interval, caps the cycle at `max_actions` (default 60 — what teams can really run in 30 days; the rest
goes to Backlog) and writes:
- `gorr_work/current.json` — scope items for `tracker.py` (format in tracker-schema.md §11).
- `gorr_work/plan_summary.json` — phases (actions, drop, interval, cumulative %), backlog, feasibility,
  owner coverage by instances, warnings.

**Pacing when the targets are out of reach.** On large tenants one module usually carries Global, and the
collected slice often cannot reach −40%. The planner then sets `pacing = "achievable"`: the phases split the
achievable drop evenly (instead of putting every action in Phase 1 with a 7-day due date), while each card
still shows the original target and "not reachable with this slice". Before accepting that, walk the
feasibility ladder: VPR 7.0–8.9 candidates → the module with the largest `max_c` (S0b; often Identity, S0c)
→ only then declare the gap. Say which step you stopped at.

---

## 7. Tracker and tracking runs

**Baseline.** Run the tracker exactly as SKILL.md §4 says (through `scripts/gorr_phases.py`), with
`--current gorr_work/current.json`. Each item is `plugin_id × scope:<owner>`; `instances_baseline` is the
open count. The owner comes from the scope's tag through the normal owner logic (`scope:__untagged__` = no
owner tag). Actions with more than `bundle_over` plugins become one **bundle** row per owner whose
`plugin_id` is the `;`-joined list of real IDs (counted in findings, not assets). The `locator` is the
Tenable One filter that reproduces the exact asset list, so teams pull their list in Tenable instead of
from a 100k-row spreadsheet.

**Tracking run — recount with a drill-down** (a typical run needs 200–600 count calls, not one per row):

```bash
S=$SKILL_DIR/scripts/gorr_scale.py; TR=$GORR_IN/gorr_tracker.json   # $GORR_IN: see SKILL.md "Where GORR runs"
python3 $S queries --tracker $TR --stage action --out gorr_work/q_action.jsonl
#   run every query: tenable_one_search_findings(limit=1, filters=<filters>[, tag=<tag>])
#   append {"action_id": …, "total": N} lines to gorr_work/recount.jsonl
python3 $S queries --tracker $TR --stage plugin --results gorr_work/recount.jsonl --out gorr_work/q_plugin.jsonl
#   same, appending {"plugin_id": …, "total": N}
python3 $S queries --tracker $TR --stage scope --results gorr_work/recount.jsonl --out gorr_work/q_scope.jsonl
#   same, appending {"item_key": …, "total": N}; pass each query's "filters" as-is (owner = tag_names filter)
python3 $S counts --tracker $TR --results gorr_work/recount.jsonl \
        --queries gorr_work/q_action.jsonl,gorr_work/q_plugin.jsonl,gorr_work/q_scope.jsonl \
        --exposure-score <score> --out gorr_work/current.json
```

- **Budget.** The scope stage defaults to 25 counts per moved plugin, between 100 and 500 (`--budget` to
  override). Tested at 210k assets / 40 owners: ~590 calls in all, 9.7% of scopes estimated (32% with the old
  flat 250). With a top-15 owner cut (§4): ~530 calls, 0% estimated.
- **Optional owner stage** (`--stage owner`, between plugin and scope): one call per owner for a whole
  multi-plugin action; owners that did not move (or are clean) skip their per-plugin counts. It pays off when
  teams fix everything at once; with fixes spread across owners it costs more than it saves. If you use it,
  give the scope stage what is left of the budget.
- **Cycles started on v1.6.0.** Their trackers have an "Other owners" row and a "No owner tag" row per plugin;
  `counts` refuses them. Run `gorr_scale.py migrate --tracker gorr_tracker.json --out gorr_tracker_migrated.json`
  once and use the migrated file for `queries`, `counts` and `--previous`: each pair becomes one exact derived
  row (ticket IDs, assignees and notes of both are kept). Tested: 77 pairs merged, 1,020 rows, all exact.
- **Identity rows.** IoE rows (tracked against the AD domain, §S0c) are re-counted in the action stage with
  one `count_item` query each (`finding_name` = the IoE, `product = TENABLE:IE`); the tracker then shows them
  Fixed / Open with `instances_open`, like scope rows. Without this they stayed "Not re-scanned" forever.
- **Validation.** `counts` refuses results whose keys are not in this tracker (typos, another tenant), lines
  without a total, a key answered twice with different totals, and — with `--queries` — any query left
  unanswered. `--allow-partial` accepts them: unknown keys are dropped, missing ones become estimates or
  "Not re-scanned", and the reply must say so.
- **Estimated and Regressed.** A scope whose count was pro-rated is in state **Estimated** (never "Fixed", never
  plain "Open"); exact counts are only pro-rated for the remainder after the counted owners. A scope above its
  baseline gets `regressed_by` and a "Regressed +N" flag. `counts` prints `pct_estimated`: put it in Section G,
  and above 30% say so in the executive summary and offer a re-count of the estimated Phase 1–2 rows.
- **Churn probe.** Equal numbers of fixed and newly affected hosts leave an action's total unchanged, which the
  counts cannot see. After `counts`, run
  `python3 $S probe --tracker $TR --results gorr_work/recount.jsonl --out gorr_work/probe_calls.json`, run the
  listed `tenable_one_search_assets` calls (≤ 50 IDs each; ~5 calls), write one jsonl line per asset
  `{asset_id, crit, high}` (critical/high weakness counts), then rerun `probe … --assets assets_now.jsonl
  --out gorr_work/churn.json`. Actions where at least half of ≥ 5 re-read sampled hosts lost the weaknesses
  the action clears are listed as **possible churn**: show them on the action and in Section G (tested: 4 of 4
  churned actions found, no false positives).

An action at 0 open = every scope fixed; unchanged total = every scope unchanged; only actions that moved
go to the plugin stage, and only plugins that moved go to the per-owner (scope) stage. Owner counts beyond
the budget are pro-rated from what is left of the plugin total and listed in `scope_counts_estimated`; an
estimate never reads as "Fixed". Then run the tracker (wrapper) with `--previous … --quiet` as usual. Scope
states: 0 open → **Fixed (verified)**; pro-rated → **Estimated**; fewer than baseline → **Open** + counted in
`partially_fixed`, with `instances_open` showing progress; above baseline → `regressed_by`; carry-over puts
only the still-open share at risk.

If the user supplies recount results, generate the queries anyway and pass them to `counts --queries`: it
refuses missing or extra keys before anything is written. The baseline sample and plan travel in the tracker as
`cycle.scale_summary`, so the sampled-assets view and the planned figures are available on tracking runs.

**Locked plan too small.** Phases stay locked mid-cycle. If `cycle.scale_summary.feasible_pct` (or the
planned total) is below the targets, say plainly that the cycle cannot reach them even if every item is
done, report progress against the paced plan, and make the recalibration the first point of the next cycle
(next VPR band, the module that carries Global) — don't re-phase to hide the gap.

New exposure since the baseline: count VPR ≥ `backlog_min_vpr` totals per discovered plugin (Step A, VPR 9
band only) and add new plugins as Backlog scope rows in `current.json` `findings` before running the tracker.

**Owner files.** `python3 $S split --tracker gorr_tracker.json --out-dir OUT/owners` writes
`gorr_tickets_<owner>.csv` per owner plus an index; deliver them with the main tracker when there are more
than ~5 owners.

---

## 8. Dashboard at scale

Same sections and design as SKILL.md; the data behind them changes:
- Phase cards, gauge, chart, owners, carry-over: from `plan_summary.json` and the tracker (scope items are
  usually a few hundred to ~1,500 rows — embed them).
- Show every projected drop with its interval ("−4.1 pts, 95%: 3.2–5.0") and the sample size.
- **By-asset view = sample.** List the sampled assets plus Crown Jewels, titled "Sampled assets (n of N)".
  Never embed per-asset rows for the whole population.
- **By-plugin view:** one row per plugin or bundle with instances baseline / open and % fixed; the locator
  filter is the "open in Tenable" hint.
- Progress on scope rows is measured in assets (`pct_instances_fixed`), not in rows.
- **Owner coverage:** show `plan_summary.owner_coverage_instances` (share of affected assets with an owner
  tag). The tracker's `owner_coverage` counts scope rows, where the untagged bucket is one "asset" — use it
  only for the list of owners, never as the coverage %.
- **Typed score, no Exposure View file:** benchmark, module panel and daily trend show "n/a — needs the
  Exposure View file", and the feasibility ladder stops before the module step; offer Appendix A for next run.
- Keep the HTML under ~3 MB: no raw MCP payloads, no per-asset lists, numbers rounded to 3 decimals. Build the
  embedded data with `gorr_scale.py embed --tracker gorr_tracker.json --comparison gorr_comparison.json --out
  gorr_embed.json` (decoder: tracker-schema.md §12). Measured: 0.73 MB for 1,480 rows; 1.2 MB for 5,525 rows
  (Phases 1–2, carry-over and Crown Jewel rows kept above `--max-rows 4000`, every rollup still complete).
  When rows were left out, say "N rows in the CSV only" under the By-plugin view.
- **Grouped owners:** the "Other owners or untagged" row is one owner in every view; list its values in a
  tooltip from `cycle.other_owner_values`, and keep it out of the owner-coverage %.

---

## 9. MSSP / several tenants

The MCP is bound to one tenant, so run GORR once per tenant and put the tenant label in `tenant`,
`organization` and the output file names (`gorr_<tenant>_tracker.json`). For a portfolio view:

```bash
python3 $SKILL_DIR/scripts/gorr_scale.py portfolio gorr_acme_tracker.json gorr_beta_tracker.json --out portfolio_summary.json
```

It labels each row by `cycle.tenant` (saved from `current.json` `run.tenant` on the baseline; organization as a
fallback, and the file path added when two rows would look the same) and lists the cycle, baseline vs latest
score, % change, verified fixes and carry-over, sorted by progress — the table an MSSP brings to a QBR. Never mix findings of different tenants in one plan.

---

## 10. What to disclose (Section G and the executive summary)

- "Scale mode: N assets, M finding instances; planned from exact counts and a sample of S assets
  (~n per action)."
- The pacing mode, the feasibility ladder step reached, and `max_actions` with how much the Backlog would add.
- Owner coverage by instances (`owner_coverage_instances`), the top-N owner cut and how many values are grouped
  as "Other owners or untagged", tenant-wide untagged assets from the tag counts, and how many owner counts
  were pro-rated.
- Candidate discovery: workbench aggregate and/or name-jump, and the calls it took.
- Plan warnings that change the picture: candidate actions dropped above 400, plugins shared between actions.
- Tracking runs: recount calls used, `pct_estimated`, scopes not re-counted, regressed scopes, and the churn-probe
  result (or "not run").
