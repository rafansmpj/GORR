#!/usr/bin/env python3
"""GORR Scale mode engine — plans and tracks large tenants (tens of thousands to 200k+ assets)
from MCP *counts* and small *samples*, never from full finding lists.

Runs in Claude's workspace only (stdlib, no network, no API keys). Read references/scale-mode.md first.

Commands
  plan      candidates.json -> gorr_work/current.json (scope items for tracker.py) + plan_summary.json
  owners    baseline owner splits for the planned plugins only: --stage rank -> split -> apply (top N + grouped rest)
  queries   tracker.json -> limit=1 MCP count queries, drilling down only where something moved:
            --stage action (1 call per action, all its plugin IDs OR-ed) -> plugin -> owner (action x owner) -> scope
  counts    tracker.json + results -> scope_counts for a tracking current.json (untagged = plugin total - tagged;
            anything not counted within the budget is pro-rated and listed in scope_counts_estimated)
  probe     unchanged actions -> re-read their sampled assets -> flag possible churn (fixed hosts replaced by new ones)
  embed     tracker + comparison -> compact columnar JSON to inline in the dashboard (fits ~3 MB)
  split     tracker.json    -> one CSV per owner (gorr_tickets_<owner>.csv) for large teams
  portfolio tracker1.json tracker2.json ... -> portfolio_summary.json (MSSP / multi-tenant rollup)

Scoring (same as SKILL.md S2/S3):
  D = 1.0*crit + 0.5*high + 0.1*med + 0.02*low
  AES_after = AES_now * ln(1 + D_after) / ln(1 + D_now)      (0 when D_after = 0; never below aes_floor)
  dCES_action = k * (mean dAES over the action's sample) * assets_affected / N_population
The sample is the evidence; assets_affected comes from an exact MCP count. A 95% interval is reported.
"""
import argparse
import csv
import json
import math
import os
import re
import sys
from datetime import date, timedelta

WEIGHTS = {"crit": 1.0, "high": 0.5, "med": 0.1, "low": 0.02}
UNTAGGED = "__untagged__"
OTHER = "__other__"            # owner values outside the top N + assets with no owner tag: derived, never counted
MAX_CANDIDATE_ACTIONS = 400    # above this, pre-rank once and keep the best (keeps planning well under a minute)
SCOPE_PREFIX = "scope:"
CYCLE_DAYS = 30
CJ_BONUS, CHOKE_BONUS = 1.30, 1.20


# ----------------------------------------------------------------------------- helpers
def load(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def dump(obj, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=1, ensure_ascii=False)


def density(c):
    return sum(WEIGHTS[b] * max(0.0, float(c.get(b, 0) or 0)) for b in WEIGHTS)


def aes_after(aes, before, after, floor=0.0):
    d0, d1 = density(before), density(after)
    if d0 <= 0:
        return aes
    val = 0.0 if d1 <= 0 else aes * math.log1p(d1) / math.log1p(d0)
    return max(val, min(floor or 0.0, aes))


def phase_due(start, i, n):
    """Same windows as gorr_phases.py (Appendix B): 4 phases keep 7/14/21/30, otherwise an even split."""
    if n == 4:
        return start + timedelta(days={1: 7, 2: 14, 3: 21, 4: 30}[i])
    return start + timedelta(days=CYCLE_DAYS if i == n else max(1, math.floor(CYCLE_DAYS * i / n)))


def slug(text):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(text)).strip("_")[:60] or "owner"


def scope_id(owner):
    return SCOPE_PREFIX + (owner if owner else UNTAGGED)


# ----------------------------------------------------------------------------- plan
def plan(args):
    cand = load(args.candidates)
    sc = cand["score"]
    ces = float(sc["ces"])
    n_pop = float(sc["n_population"])
    k = float(sc.get("k", 1.0))
    run_date = date.fromisoformat(sc.get("run_date") or date.today().isoformat())
    targets = sc.get("phase_targets_pct")
    n_ph = int(sc.get("phase_count") or (len(targets) if targets else 4))
    if not targets:
        targets = [10 * i for i in range(1, n_ph + 1)]
    if len(targets) != n_ph or not 2 <= n_ph <= 6:
        sys.exit("phase_count must be 2-6 and match phase_targets_pct")
    owner_cat = cand.get("owner_tag_category", "Owner")
    other_values = cand.get("other_owner_values") or []
    max_actions = int(sc.get("max_actions") or 60)   # what teams can really run in 30 days; the rest is Backlog
    bundle_over = int(sc.get("bundle_over") or 3)    # actions with more plugins than this are tracked as one bundle
    warnings = []

    # global state of every sampled asset (shared across actions so overlaps are not double-credited)
    state = {}
    actions = []
    for a in cand["actions"]:
        sample = a.get("sample", [])
        for s in sample:
            sid = s["asset_id"]
            if sid not in state:
                state[sid] = {"aes": float(s.get("aes", 0) or 0), "floor": float(s.get("aes_floor", 0) or 0),
                              "orig": {b: float(s.get(b, 0) or 0) for b in WEIGHTS},
                              "now": {b: float(s.get(b, 0) or 0) for b in WEIGHTS}}
        inst_total = sum(int(p.get("instances", 0) or 0) for p in a["plugins"])
        affected = int(a.get("assets_affected") or max([int(p.get("instances", 0) or 0) for p in a["plugins"]] or [0]))
        if affected > inst_total > 0:
            warnings.append(f"{a['action_id']}: assets_affected {affected} exceeds the action's {inst_total} findings; "
                            f"capped at {inst_total} — check the counts")
            affected = inst_total
        if len(sample) < 10 and affected > len(sample):
            warnings.append(f"{a['action_id']}: only {len(sample)} sampled assets for {affected} affected; "
                            "estimate is weak — sample at least 25")
        actions.append({**a, "_inst": inst_total, "_affected": affected})

    def cur_aes(sid):
        st = state[sid]
        return aes_after(st["aes"], st["orig"], st["now"], st["floor"])

    def evaluate(a):
        deltas = []
        for s in a.get("sample", []):
            st = state[s["asset_id"]]
            rem = s.get("removes", {})
            before = dict(st["now"])
            after = {b: max(0.0, before[b] - float(rem.get(b, 0) or 0)) for b in WEIGHTS}
            a0 = aes_after(st["aes"], st["orig"], before, st["floor"])
            a1 = aes_after(st["aes"], st["orig"], after, st["floor"])
            deltas.append(max(0.0, a0 - a1))
        if not deltas:
            return 0.0, 0.0, 0.0
        n = len(deltas)
        mean = sum(deltas) / n
        sd = math.sqrt(sum((d - mean) ** 2 for d in deltas) / (n - 1)) if n > 1 else mean
        N = max(a["_affected"], n)
        fpc = math.sqrt((N - n) / (N - 1)) if N > 1 else 0.0
        half = 1.96 * sd / math.sqrt(n) * fpc
        scale = k * N / n_pop
        return mean * scale, max(0.0, mean - half) * scale, (mean + half) * scale

    def apply(a):
        for s in a.get("sample", []):
            st = state[s["asset_id"]]
            for b in WEIGHTS:
                st["now"][b] = max(0.0, st["now"][b] - float((s.get("removes") or {}).get(b, 0) or 0))

    def qw(a, d):
        eff = max(1.0, float(a.get("effort", 1) or 1))
        bonus = (CJ_BONUS if a.get("crown_jewel_instances") else 1.0) * (CHOKE_BONUS if a.get("chokepoint") else 1.0)
        return d / eff * bonus

    if len(actions) > MAX_CANDIDATE_ACTIONS:
        pins = [x for x in actions if x.get("compromise") or x.get("exploited")]
        rest = sorted((x for x in actions if x not in pins), key=lambda x: -qw(x, evaluate(x)[0]))
        keep = max(0, MAX_CANDIDATE_ACTIONS - len(pins))
        warnings.append(f"{len(actions)} candidate actions: kept the top {keep + len(pins)} by score drop per effort "
                        f"before ranking ({len(rest) - keep} dropped to keep planning fast; disclose in Section G)")
        actions = pins + rest[:keep]
    # pinned first: active compromise, then exploited-in-the-wild single fixes (phase 1 regardless of score)
    remaining = list(actions)
    ordered = []
    for flag in ("compromise", "exploited"):
        for a in [x for x in remaining if x.get(flag)]:
            d, lo, hi = evaluate(a)
            apply(a)
            ordered.append((a, d, lo, hi, flag))
            remaining.remove(a)
    # lazy greedy: re-evaluate after every pick so overlapping fixes are not double-counted
    # Only the first max_actions picks need the re-rank after every pick; the rest is Backlog and is scored once
    # against the post-plan state. Same plan, linear instead of quadratic in the candidate count.
    while remaining and len(ordered) < max_actions:
        best = max(remaining, key=lambda x: qw(x, evaluate(x)[0]))
        d, lo, hi = evaluate(best)
        apply(best)
        ordered.append((best, d, lo, hi, ""))
        remaining.remove(best)
    rest = sorted(((x,) + evaluate(x) for x in remaining), key=lambda t: -qw(t[0], t[1]))
    ordered += [(x, d, lo, hi, "") for x, d, lo, hi in rest]

    # phase assignment. When the final target is out of reach (common on big tenants where one module carries
    # Global), the phases pace the achievable drop evenly instead of piling every action into Phase 1 with a
    # 7-day due date. The original targets stay on the cards; scale-mode.md §5 says how to present this.
    pinned_n = sum(1 for o in ordered if o[4])
    if len(ordered) > max(max_actions, pinned_n):
        cut = max(max_actions, pinned_n)
        overflow = ordered[cut:]
        ordered = ordered[:cut]
        warnings.append(f"{len(overflow)} lower-ranked actions moved to Backlog (max_actions = {max_actions}); "
                        f"they would add up to {round(sum(o[1] for o in overflow), 2)} pts (overlaps not deducted)")
    else:
        overflow = []
    total_possible = sum(d for _, d, _, _, _ in ordered if d > 0)
    goals = [ces * t / 100.0 for t in targets]
    pacing = "targets"
    if total_possible < goals[-1]:
        pacing = "achievable"
        goals = [total_possible * (i + 1) / n_ph for i in range(n_ph)]
    cum, ph = 0.0, 0
    phases = [{"phase": i + 1, "target_pct": targets[i], "target_drop": round(ces * targets[i] / 100.0, 2),
               "paced_drop": round(goals[i], 2),
               "due": phase_due(run_date, i + 1, n_ph).isoformat(), "actions": [], "drop": 0.0}
              for i in range(n_ph)]
    backlog = []
    for a, d, lo, hi, pin in ordered:
        if pin:
            target_phase = 0
        else:
            while ph < n_ph and cum >= goals[ph] - 1e-9:
                ph += 1
            target_phase = ph
        rec = {"action_id": a["action_id"], "action_name": a.get("action_name", ""), "fix_type": a.get("fix_type", ""),
               "effort": a.get("effort", 1), "assets_affected": a["_affected"], "instances": a["_inst"],
               "sample_n": len(a.get("sample", [])), "delta": round(d, 3), "delta_lo": round(lo, 3),
               "delta_hi": round(hi, 3), "pin": pin, "crown_jewel_instances": a.get("crown_jewel_instances", 0)}
        if target_phase >= n_ph or d <= 0 and not pin:
            backlog.append(rec)
            continue
        cum += d
        phases[target_phase]["actions"].append(rec)
        a["_phase"] = target_phase + 1
        a["_delta"] = d
    # no empty phase while a later phase has actions to spare (happens when Phase 1 overshoots the next target):
    # pull the first action of the nearest later phase forward. Pinned actions never move.
    by_id = {a["action_id"]: a for a in actions}
    for i, p in enumerate(phases):
        if p["actions"] or i == 0:
            continue
        for later in phases[i + 1:]:
            movable = [x for x in later["actions"] if not x["pin"]]
            if len(later["actions"]) >= 2 and movable:
                x = movable[0]
                later["actions"].remove(x)
                p["actions"].append(x)
                by_id[x["action_id"]]["_phase"] = p["phase"]
                break
    for p in phases:
        if not p["actions"]:
            p["note"] = "Target already met by earlier phases"

    # A plugin planned in two actions would give two tracker rows with the same plugin x owner key, and the
    # tracker keeps one. Fixing a plugin once fixes it everywhere in Tenable, so keep it in the action of the
    # earliest phase (then the higher-ranked one) and move the other action's credit for it onto that row.
    rank = {a["action_id"]: n for n, (a, *_r) in enumerate(ordered)}
    owner_of_pid, shared = {}, []
    for a in sorted((x for x in actions if "_phase" in x), key=lambda x: (x["_phase"], rank.get(x["action_id"], 9e9))):
        a["_rows_plugins"] = []
        a["_extra_credit"] = {}
        inst_action = max(1, a["_inst"])
        for p in a["plugins"]:
            pid = str(p["plugin_id"])
            if pid in owner_of_pid:
                keeper = owner_of_pid[pid]
                for o, n in (p.get("owners") or {UNTAGGED: p.get("instances", 0)}).items():
                    keeper["_extra_credit"][(pid, o)] = keeper["_extra_credit"].get((pid, o), 0.0) + \
                        a["_delta"] * int(n or 0) / inst_action
                shared.append((pid, keeper["action_id"], a["action_id"]))
                continue
            owner_of_pid[pid] = a
            a["_rows_plugins"].append(p)
    for p in phases:
        for x in p["actions"]:
            a = by_id[x["action_id"]]
            if not a.get("_rows_plugins"):
                x["tracked_under"] = sorted({owner_of_pid[str(pl["plugin_id"])]["action_id"] for pl in a["plugins"]})
    if shared:
        warnings.append(f"{len(shared)} plugin(s) were planned in two actions; each is tracked once, in its earliest "
                        "action, with the other action's credit added: " +
                        "; ".join(f"{pid} kept in {k}, removed from {d}" for pid, k, d in shared[:5]))

    run = 0.0
    for p in phases:
        p["drop"] = round(sum(x["delta"] for x in p["actions"]), 3)
        run += p["drop"]
        p["cumulative_drop"] = round(run, 3)
        p["cumulative_pct"] = round(100 * run / ces, 2) if ces else 0
        p["reached"] = run >= p["target_drop"] - 1e-9
        p["actions_count"] = len(p["actions"])
    for a, d, lo, hi, pin in overflow:
        backlog.append({"action_id": a["action_id"], "action_name": a.get("action_name", ""), "delta": round(d, 3),
                        "assets_affected": a["_affected"], "reason": "over max_actions"})
    feas = round(100 * cum / ces, 2) if ces else 0
    if not phases[-1]["reached"]:
        warnings.append(f"Plan reaches -{feas}% of the {targets[-1]}% goal with the collected candidates. "
                        "Collect the next VPR band or the module that carries Global (see scale-mode.md §6).")

    # tracker rows: one per action x plugin x owner scope; big rollups (> bundle_over plugins, e.g. superseded
    # KBs cleared by one cumulative update) become one bundle row per owner whose plugin_id lists every real ID
    findings, asset_tags = [], {}
    for a in actions:
        if "_phase" not in a:
            continue
        inst_action = max(1, a["_inst"])
        plugs = a.get("_rows_plugins", a["plugins"])
        if not plugs:
            continue                           # every plugin of this action is tracked under an earlier action
        if len(plugs) > bundle_over:
            own = {}
            for p in plugs:
                for o, n in (p.get("owners") or {UNTAGGED: p.get("instances", 0)}).items():
                    own[o] = own.get(o, 0) + int(n or 0)
            if a.get("owners") and len(plugs) == len(a["plugins"]):
                own = dict(a["owners"])        # counted once per owner for the whole bundle (owners --stage split)
            groups = [{"plugin_id": ";".join(sorted(str(p["plugin_id"]) for p in plugs)),
                       "plugin_name": f"{a.get('action_name', '')} — {len(plugs)} plugins",
                       "plugin_source": plugs[0].get("plugin_source", "Nessus"),
                       "cves": sorted({c for p in plugs for c in (p.get("cves") or [])})[:20],
                       "vpr_band": max((p.get("vpr_band") or 0) for p in plugs),
                       "severity": plugs[0].get("severity", ""), "owners": own, "_bundle": len(plugs)}]
        else:
            groups = plugs
        for p in groups:
            owners = p.get("owners") or {UNTAGGED: p.get("instances", 0)}
            unit = "findings" if p.get("_bundle") else "assets"
            for owner, n in owners.items():
                n = int(n or 0)
                if n <= 0:
                    continue
                owner_val = "" if owner in (UNTAGGED, "", None) else owner
                sid = scope_id(owner_val)
                if owner_val == OTHER:
                    asset_tags[sid] = []
                    tag_txt = (f" AND Tag {owner_cat} not in the top owners ({len(other_values)} other values) "
                               f"or no {owner_cat} tag")
                    label = f"Other owners or no {owner_cat} tag"
                else:
                    asset_tags[sid] = [f"{owner_cat}:{owner_val}"] if owner_val else []
                    tag_txt = f" AND Tag = {owner_cat}:{owner_val}" if owner_val else f" AND no {owner_cat} tag"
                    label = owner_val or "No " + owner_cat + " tag"
                credit = a["_delta"] * n / inst_action
                for pid in str(p["plugin_id"]).split(";"):
                    credit += a.get("_extra_credit", {}).get((pid, owner), 0.0)
                ids = str(p["plugin_id"]).replace(";", ", ")
                findings.append({
                    "phase": a["_phase"], "plugin_id": str(p["plugin_id"]), "plugin_name": p.get("plugin_name", ""),
                    "plugin_source": p.get("plugin_source", "Nessus"), "action_id": a["action_id"],
                    "action_name": a.get("action_name", ""), "cves": p.get("cves", []),
                    "vpr": p.get("vpr_band", ""), "severity": p.get("severity", ""), "fix_type": a.get("fix_type", ""),
                    "asset_id": sid, "asset_name": f"{label} — {n} {unit}",
                    "asset_type": "SCOPE", "instances_baseline": n,
                    "locator": f"Tenable One Findings: Detection ID in ({ids}){tag_txt} AND State = Active",
                    "crown_jewel": bool(a.get("crown_jewel_instances")),
                    "suggested_owner_team": a.get("suggested_owner_team", ""),
                    "est_score_delta": round(credit, 6),
                })
    inst_all = sum(f["instances_baseline"] for f in findings)
    inst_unt = sum(f["instances_baseline"] for f in findings if f["asset_id"] == scope_id(""))
    owner_cov = {"instances_total": inst_all, "instances_untagged": inst_unt,
                 "pct_tagged": round(100 * (1 - inst_unt / inst_all), 1) if inst_all else 0.0}
    out_dir = args.out_dir
    current = {
        "run": {"organization": cand.get("organization", ""), "exposure_score": ces, "phase_count": n_ph,
                "phase_targets_pct": targets, "run_size": "scale", "tenant": cand.get("tenant", "")},
        "backlog_min_vpr": cand.get("backlog_min_vpr", 9.0),
        "owner_tag_category": owner_cat, "asset_tags": asset_tags, "findings": findings,
    }
    if other_values:
        current["other_owner_values"] = other_values
    if cand.get("owner_tag_ids"):
        current["owner_tag_ids"] = cand["owner_tag_ids"]
    summary = {"run_date": run_date.isoformat(), "ces": ces, "n_population": n_pop, "k": k,
               "pacing": pacing, "phase_count": n_ph, "phases": phases, "backlog_top": backlog[:50], "backlog_count": len(backlog),
               "feasible_pct": feas, "tracker_rows": len(findings), "owner_coverage_instances": owner_cov, "sampled_assets": len(state),
               "warnings": warnings,
               "owner_split_needed": sorted({str(p["plugin_id"]) for a in actions if "_phase" in a
                                             for p in a.get("_rows_plugins", []) if not p.get("owners")}),
               # what owners --stage split counts: a bundle once per owner (all its IDs OR-ed), other plugins one by one
               "owner_split_units": [u for a in actions if "_phase" in a and a.get("_rows_plugins") for u in (
                   [{"unit": "action", "id": a["action_id"], "plugin_ids": [str(p["plugin_id"]) for p in a["_rows_plugins"]]}]
                   if len(a["_rows_plugins"]) > bundle_over and len(a["_rows_plugins"]) == len(a["plugins"])
                   and not a.get("owners") else
                   [{"unit": "plugin", "id": str(p["plugin_id"]), "plugin_ids": [str(p["plugin_id"])]}
                    for p in a["_rows_plugins"] if not p.get("owners")])]}
    seen, sampled = {}, []
    planned_ids = {a["action_id"] for a in actions if "_phase" in a}
    for a in cand["actions"]:
        for smp in a.get("sample", []):
            sid = smp["asset_id"]
            if sid not in seen:
                row = {k: smp.get(k) for k in ("asset_id", "name", "asset_class", "owner", "crown_jewel",
                                                "aes", "acr", "crit", "high") if smp.get(k) is not None}
                row["after"] = round(cur_aes(sid), 1)
                row["actions"] = {}
                seen[sid] = row
                sampled.append(row)
            if a["action_id"] in planned_ids and smp.get("removes"):
                seen[sid]["actions"][a["action_id"]] = smp["removes"]
    # Crown Jewels first, then the assets the plan moves most: what the By-asset view must never lose to the cut
    sampled.sort(key=lambda r: (not r.get("crown_jewel"), -((r.get("aes") or 0) - r["after"])))
    current["scale_summary"] = {"pacing": pacing, "feasible_pct": feas, "max_actions": max_actions,
                                "owner_coverage_instances": owner_cov, "sampled_assets": sampled[:2000],
                                "sampled_assets_total": len(sampled),
                                "phases": [{k2: p[k2] for k2 in ("phase", "target_pct", "drop", "cumulative_pct",
                                            "actions_count")} for p in phases]}
    dump(current, os.path.join(out_dir, "current.json"))
    dump(summary, os.path.join(out_dir, "plan_summary.json"))
    print(json.dumps({"pacing": pacing, "phases": [{k2: p[k2] for k2 in
                      ("phase", "due", "target_pct", "actions_count", "drop", "cumulative_pct", "reached")}
                                 for p in phases], "feasible_pct": feas, "tracker_rows": len(findings),
                      "backlog": len(backlog), "warnings": warnings}, indent=1))


# ----------------------------------------------------------------------------- tracking: recount
def _owner_category(tr, override=None):
    """The owner tag category of a tracker: explicit flag > tracker field > the items' owner_tag prefix."""
    if override:
        return override
    if tr.get("owner_tag_category"):
        return tr["owner_tag_category"]
    for it in tr.get("items", []):
        tag = str(it.get("owner_tag") or "")
        if ":" in tag:
            return tag.split(":", 1)[0]
    return "Owner"


def _scope_items(tr):
    return [it for it in tr.get("items", []) if str(it.get("asset_id", "")).startswith(SCOPE_PREFIX)]


def _open_filter(pids):
    ids = [x for p in pids for x in str(p).split(";") if x]      # bundle rows carry "id1;id2;…"
    return [{"property": "finding_detection_id", "operator": "=", "value": ids},
            {"property": "state", "operator": "=", "value": ["ACTIVE", "RESURFACED"]}]


def _owner_query(q, cat, owner, fmt=None, tag_ids=None):
    """Owner filter, inside `filters`. Verified live (Nov 2026):
       tag_ids = [uuid]           exact, always (same count as tag="Category:Value")
       tag_names = ["Value"]      matches the value in ANY category (VM "Operating System:Windows" + a Tenable One
                                  tag also named "Windows" -> 7,338 instead of 5,526)
       tag_names = ["Cat:Value"]  matches NOTHING (0, no error)
    So: tag_ids when the owner value's UUID is known, else tag_names with the bare value (collisions are caught by
    the sanity checks in owners --stage apply and counts)."""
    uid = (tag_ids or {}).get(owner)
    f = ({"property": "tag_ids", "operator": "=", "value": [uid]} if uid else
         {"property": "tag_names", "operator": "=", "value": [owner]})
    q["filters"] = q["filters"] + [f]
    return q


def _parse_vm_tags(text, category):
    """{value: uuid} for one category from tagging_list_tag_categories_and_values text (or a JSON {value: uuid})."""
    if text.lstrip().startswith("{"):
        return json.loads(text)
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"\s*- Category: (.+?) \(UUID: [0-9a-f-]+\)", line)
        if m:
            cur = m.group(1).strip()
            continue
        m = re.match(r"\s+- (.+) \(UUID: ([0-9a-f-]{36})\)\s*$", line)
        if m and cur is not None and cur.casefold() == category.casefold():
            out[m.group(1).strip()] = m.group(2)
    return out


def _read_jsonl(path):
    out = []
    for pth in (path or "").split(","):
        if pth and os.path.exists(pth):
            with open(pth, encoding="utf-8") as fh:
                out += [json.loads(x) for x in fh if x.strip()]
    return out


def _tree(tr):
    """action_id -> plugin_id -> {item_key: previous open count}; plus per-plugin weight (est_score_delta)."""
    tree, weight = {}, {}
    for it in _scope_items(tr):
        o = it.get("instances_open")
        o = it.get("instances_baseline") if o in (None, "") else o
        a = it.get("action_id") or ("plugin-" + str(it["plugin_id"]))
        pid = str(it["plugin_id"])
        tree.setdefault(a, {}).setdefault(pid, {})[it["item_key"]] = int(float(o or 0))
        weight[pid] = weight.get(pid, 0.0) + float(it.get("est_score_delta") or 0)
    return tree, weight


def _count_items(tr):
    """Non-scope rows verified by one count each: Identity IoE rows (plugin_id = IoE name, AD domain object)."""
    return [it for it in tr.get("items", []) if not str(it.get("asset_id", "")).startswith(SCOPE_PREFIX)
            and "IE" in str(it.get("plugin_source", "")) and str(it.get("phase", "")).lower() != "backlog"]


def _ioe_filter(name):
    return [{"property": "finding_name", "operator": "=", "value": [str(name)]},
            {"property": "product", "operator": "=", "value": ["TENABLE:IE"]},
            {"property": "state", "operator": "=", "value": ["ACTIVE", "RESURFACED"]}]


def _owner_of(key):
    return key.split(SCOPE_PREFIX, 1)[1]


KINDS = ("action_id", "plugin_id", "action_owner", "item_key", "count_item")


def _results(path):
    r = {"action": {}, "plugin": {}, "action_owner": {}, "scope": {}, "count": {}, "_raw": []}
    for x in _read_jsonl(path):
        kind = next((k for k in KINDS if k in x), None)
        r["_raw"].append((kind, x))
        if kind is None or "total" not in x:
            continue
        slot = {"action_id": "action", "plugin_id": "plugin", "action_owner": "action_owner", "item_key": "scope",
                "count_item": "count"}[kind]
        r[slot][str(x[kind])] = int(x["total"])
    return r


def _plugin_total(a, pid, plugins, res):
    if pid in res["plugin"]:
        return res["plugin"][pid]
    if len(plugins) == 1 and a in res["action"]:
        return res["action"][a]
    return None


def _moved_actions(tree, res):
    for a, plugins in tree.items():
        prev_a = sum(sum(sc.values()) for sc in plugins.values())
        ta = res["action"].get(a)
        if ta is not None and ta != 0 and ta != prev_a:
            yield a, plugins


def queries(args):
    """Drill down only where something moved: action -> plugin -> action x owner -> plugin x owner."""
    tr = load(args.tracker)
    cat = _owner_category(tr, args.owner_category)
    fmt = None
    tag_ids = (tr.get("cycle") or {}).get("owner_tag_ids") or {}
    tree, weight = _tree(tr)
    res = _results(args.results)
    lines = []
    moved = list(_moved_actions(tree, res)) if args.stage != "action" else []
    for a, plugins in (tree.items() if args.stage == "action" else moved):
        if args.stage == "action":
            lines.append({"action_id": a, "limit": 1, "filters": _open_filter(plugins.keys())})
            continue
        if args.stage == "plugin":
            if len(plugins) > 1:
                lines += [{"plugin_id": pid, "limit": 1, "filters": _open_filter([pid])} for pid in plugins]
            continue
        owners = sorted({_owner_of(k) for sc in plugins.values() for k in sc} - {UNTAGGED, OTHER})
        if args.stage == "owner":
            # one call per owner for the whole action (all its plugin IDs OR-ed); only multi-plugin actions need it,
            # a single-plugin action's owner count is already its scope count
            if len(plugins) > 1:
                w = sum(weight.get(pid, 0) for pid in plugins)
                lines += [_owner_query({"action_owner": f"{a}|{o}", "limit": 1, "filters": _open_filter(plugins.keys()),
                                        "_w": w}, cat, o, fmt, tag_ids) for o in owners]
            continue
        # scope stage
        for pid, scopes in plugins.items():
            tp = _plugin_total(a, pid, plugins, res)
            if tp is None or tp == 0 or tp == sum(scopes.values()) or len(scopes) == 1:
                continue
            for key in scopes:
                o = _owner_of(key)
                if o in (UNTAGGED, OTHER):
                    continue                   # derived: plugin total minus the counted owners
                if len(plugins) > 1:
                    ao = res["action_owner"].get(f"{a}|{o}")
                    prev_o = sum(v for sc in plugins.values() for k, v in sc.items() if _owner_of(k) == o)
                    if ao is not None and (ao == 0 or ao == prev_o):
                        continue               # this owner did not move (or is clean) across the whole action
                lines.append(_owner_query({"item_key": key, "limit": 1, "filters": _open_filter([pid]),
                                           "_w": weight.get(pid, 0)}, cat, o, fmt, tag_ids))
    if args.stage == "action":
        # Identity (IoE) rows are tracked against the AD domain, not per owner: re-count each IoE by name
        for it in _count_items(tr):
            lines.append({"count_item": it["item_key"], "limit": 1, "filters": _ioe_filter(it["plugin_id"])})
    budget = args.budget
    if budget is None and args.stage in ("owner", "scope"):
        # grows with the work: 25 counts per moved plugin, between 100 and 500 (tested: ~10% of scopes estimated
        # at 40 owners for ~600 calls in all; with more than ~15 owner values, group the tail - owners --top)
        n_moved_plugins = sum(len(pl) for _, pl in moved)
        budget = min(500, max(100, 25 * n_moved_plugins))
    if args.stage in ("owner", "scope") and budget and len(lines) > budget:
        lines.sort(key=lambda q: -q["_w"])     # spend the budget on what carries the most score
        dropped = len(lines) - budget
        lines = lines[:budget]
        print(f"budget {budget}: {dropped} owner-level counts skipped; counts will estimate them proportionally")
    with open(args.out, "w", encoding="utf-8") as fh:
        for q in lines:
            q.pop("_w", None)
            fh.write(json.dumps(q, ensure_ascii=False) + "\n")
    print(json.dumps({"stage": args.stage, "queries": len(lines), "budget": budget, "out": args.out,
                      "how": "run each with tenable_one_search_findings(limit=1, filters=…, tag=… or tag_names=… when "
                             "present) in parallel batches; append {<key>: …, \"total\": N} lines (key = action_id | "
                             "plugin_id | action_owner | item_key, copied from the query) to the results file"}, indent=1))


def _validate(tr, tree, res, query_paths, allow_partial):
    """Refuse results that cannot belong to this tracker, and (with --queries) results that are missing."""
    keys_ok = {"action_id": set(tree), "plugin_id": {pid for pl in tree.values() for pid in pl},
               "item_key": {k for pl in tree.values() for sc in pl.values() for k in sc}}
    keys_ok["action_owner"] = {f"{a}|{_owner_of(k)}" for a, pl in tree.items() for sc in pl.values() for k in sc}
    keys_ok["count_item"] = {it["item_key"] for it in _count_items(tr)}
    unknown, malformed, seen, conflict = [], 0, {}, []
    for kind, x in res["_raw"]:
        if kind is None or "total" not in x:
            malformed += 1
            continue
        v = str(x[kind])
        if v not in keys_ok[kind]:
            unknown.append(f"{kind}={v}")
        if (kind, v) in seen and seen[(kind, v)] != int(x["total"]):
            conflict.append(f"{kind}={v}")
        seen[(kind, v)] = int(x["total"])
    missing = []
    for q in _read_jsonl(query_paths or ""):
        kind = next(k for k in KINDS if k in q)
        if (kind, str(q[kind])) not in seen:
            missing.append(f"{kind}={q[kind]}")
    problems = []
    if unknown:
        problems.append(f"{len(unknown)} result key(s) not in this tracker (typo or another tenant?): {unknown[:5]}")
    if malformed:
        problems.append(f"{malformed} result line(s) without a key or a total")
    if conflict:
        problems.append(f"{len(conflict)} key(s) answered twice with different totals: {conflict[:5]}")
    if missing:
        problems.append(f"{len(missing)} query(ies) not answered: {missing[:5]}")
    if problems and not allow_partial:
        sys.exit("ERROR: recount results rejected - " + " | ".join(problems) +
                 ". Fix the results file, or pass --allow-partial to estimate what is missing (unknown keys are dropped).")
    return problems


def counts(args):
    tr = load(args.tracker)
    cur = load(args.current) if args.current and os.path.exists(args.current) else {"findings": []}
    if _legacy_pairs(tr) and not args.allow_partial:
        sys.exit(f"ERROR: this tracker has {len(_legacy_pairs(tr))} v1.6.0 'Other owners' + 'No owner tag' row pairs, "
                 "which can only be split by estimate. Run gorr_scale.py migrate --tracker <file> --out <file> once, "
                 "then use the migrated tracker for queries, counts and --previous.")
    tree, _ = _tree(tr)
    res = _results(args.results)
    problems = _validate(tr, tree, res, args.queries, args.allow_partial)
    out, estimated, missing = {}, [], []
    how = {"fixed_everywhere": 0, "unchanged": 0, "counted": 0, "derived": 0, "estimated": 0, "not_counted": 0}

    def prorate(scopes, total):
        prev = sum(scopes.values()) or 1
        for k, v in scopes.items():
            est = int(round(v * total / prev))
            out[k] = max(1, est) if (v > 0 and total > 0) else est   # an estimate never claims "fixed"
            estimated.append(k)
        how["estimated"] += len(scopes)

    for a, plugins in tree.items():
        prev_a = sum(sum(sc.values()) for sc in plugins.values())
        ta = res["action"].get(a)
        if ta is None:
            missing.append(a); how["not_counted"] += sum(len(sc) for sc in plugins.values())
            continue
        if ta == 0 or ta == prev_a:
            for sc in plugins.values():
                out.update({k: 0 for k in sc} if ta == 0 else sc)
                how["fixed_everywhere" if ta == 0 else "unchanged"] += len(sc)
            continue
        for pid, scopes in plugins.items():
            tp = _plugin_total(a, pid, plugins, res)
            prev_p = sum(scopes.values())
            if tp is None:                                  # plugin not counted: share of the action's change
                prorate(scopes, prev_p * ta / prev_a if prev_a else 0)
                continue
            if tp == 0 or tp == prev_p:
                out.update({k: 0 for k in scopes} if tp == 0 else scopes)
                how["fixed_everywhere" if tp == 0 else "unchanged"] += len(scopes)
                continue
            if len(scopes) == 1:
                out[next(iter(scopes))] = tp; how["derived"] += 1
                continue
            unt = [k for k in scopes if _owner_of(k) in (UNTAGGED, OTHER)]
            tagged = [k for k in scopes if k not in unt]
            known = {}
            for k in tagged:
                if k in res["scope"]:
                    known[k] = res["scope"][k]
                elif len(plugins) > 1:
                    o = _owner_of(k)
                    ao = res["action_owner"].get(f"{a}|{o}")
                    prev_o = sum(v for sc in plugins.values() for kk, v in sc.items() if _owner_of(kk) == o)
                    if ao == 0:
                        known[k] = 0                        # owner clean across the whole action
                    elif ao is not None and ao == prev_o:
                        known[k] = scopes[k]                # owner unchanged across the whole action
            out.update(known)
            how["counted"] += len(known)
            if sum(known.values()) > tp:
                how["owner_overlap_plugins"] = how.get("owner_overlap_plugins", 0) + 1
            rest = [k for k in tagged if k not in known]
            if not rest:
                if len(unt) == 1:
                    out[unt[0]] = max(0, tp - sum(known.values())); how["derived"] += 1
                elif unt:                              # untagged and grouped tail together: split the remainder
                    prorate({k: scopes[k] for k in unt}, max(0, tp - sum(known.values())))
                continue
            # exact where counted; only the remainder is pro-rated (and marked estimated)
            prorate({k: scopes[k] for k in rest + unt}, max(0, tp - sum(known.values())))
    for it in _count_items(tr):                         # Identity IoE rows: exact count by IoE name
        if it["item_key"] in res["count"]:
            out[it["item_key"]] = res["count"][it["item_key"]]
            how["counted"] += 1
        else:
            how["not_counted"] += 1
    cur["scope_counts"] = out
    cur["scope_counts_estimated"] = estimated
    run = cur.setdefault("run", {})
    run["run_size"] = "scale"
    cyc = tr.get("cycle") or {}
    if cyc.get("tenant") and not run.get("tenant"):
        run["tenant"] = cyc["tenant"]
    if args.exposure_score is not None:
        run["exposure_score"] = args.exposure_score
    cat = cur.setdefault("owner_tag_category", _owner_category(tr, args.owner_category))
    for k in ("other_owner_values", "owner_tag_ids"):
        v = (tr.get("cycle") or {}).get(k)
        if v and not cur.get(k):
            cur[k] = v
    tags = cur.setdefault("asset_tags", {})
    for it in _scope_items(tr):
        owner = _owner_of(it["asset_id"])
        tags.setdefault(it["asset_id"], [] if owner in (UNTAGGED, OTHER) else [f"{cat}:{owner}"])
    dump(cur, args.out)
    n = len(out)
    print(json.dumps({"scopes_resolved": n, **how,
                      "pct_estimated": round(100 * how["estimated"] / n, 1) if n else 0.0,
                      "actions_missing_counts": missing[:20], "accepted_with_problems": problems}, indent=1))


# ----------------------------------------------------------------------------- churn probe (Scale tracking runs)
def probe(args):
    """Hosts fixed and new hosts affected in equal numbers leave an action's total unchanged. Re-read the sampled
    assets of unchanged actions: if most of them lost the weaknesses the action clears, flag possible churn."""
    tr = load(args.tracker)
    tree, _ = _tree(tr)
    res = _results(args.results)
    unchanged = {a for a, pl in tree.items()
                 if res["action"].get(a) not in (None, 0) and res["action"][a] == sum(sum(sc.values()) for sc in pl.values())}
    smp = ((tr.get("cycle") or {}).get("scale_summary") or {}).get("sampled_assets") or []
    per_action = {}
    for s in smp:
        for a in (s.get("actions") or {}):
            if a in unchanged:
                per_action.setdefault(a, []).append(s)
    if not args.assets:
        ids = sorted({s["asset_id"] for lst in per_action.values() for s in lst[:args.per_action]})
        batches = [ids[i:i + 50] for i in range(0, len(ids), 50)]
        dump({"calls": [{"tool": "tenable_one_search_assets", "filters": [{"property": "asset_id", "operator": "=",
                                                                           "value": b}], "limit": len(b)} for b in batches],
              "keep": ["asset_id", "critical_weakness_count", "high_weakness_count"]}, args.out)
        print(json.dumps({"unchanged_actions": len(unchanged), "actions_with_samples": len(per_action),
                          "assets": len(ids), "calls": len(batches), "out": args.out,
                          "next": "run the calls, write one jsonl line per asset {asset_id, crit, high}, "
                                  "then rerun probe with --assets"}, indent=1))
        return
    now = {x["asset_id"]: x for x in _read_jsonl(args.assets)}
    flags = []
    for a, lst in per_action.items():
        checked = dropped = 0
        for s in lst[:args.per_action]:
            n = now.get(s["asset_id"])
            if not n:
                continue
            checked += 1
            rem = s["actions"][a]
            if any(float(n.get(b, 0) or 0) <= float(s.get(b, 0) or 0) - float(v or 0) for b, v in rem.items()):
                dropped += 1
        if checked >= 5 and dropped / checked >= 0.5:
            flags.append({"action_id": a, "sampled": checked, "fixed_on_sample": dropped,
                          "note": "total unchanged but most sampled hosts were fixed: new hosts are replacing fixed ones"})
    dump({"possible_churn": flags, "unchanged_actions": len(unchanged)}, args.out)
    print(json.dumps({"possible_churn": len(flags), "actions": [f["action_id"] for f in flags][:20], "out": args.out},
                     indent=1))


# ----------------------------------------------------------------------------- migrate v1.6.0 cycles
def _legacy_pairs(tr):
    by = {}
    for it in _scope_items(tr):
        o = _owner_of(it["asset_id"])
        if o in (OTHER, UNTAGGED):
            by.setdefault((it.get("action_id"), str(it["plugin_id"])), {})[o] = it
    return {k: v for k, v in by.items() if len(v) == 2}


def migrate(args):
    """v1.6.0 trackers have two rows per plugin outside the top owners: 'Other owners' (counted with a long tag
    list) and 'No owner tag' (derived). Since v1.6.1 both are one derived row. Merge each pair once, so the
    remainder is exact again instead of being split by estimate. Ticket fields are kept from both rows."""
    tr = load(args.tracker)
    pairs = _legacy_pairs(tr)
    drop = set()
    for (aid, pid), rows in pairs.items():
        keep, other = rows[OTHER], rows[UNTAGGED]
        for f in ("instances_baseline", "instances_open", "est_score_delta"):
            a, b = keep.get(f), other.get(f)
            if a not in (None, "") or b not in (None, ""):
                tot = float(a or 0) + float(b or 0)
                keep[f] = round(tot, 6) if f == "est_score_delta" else int(tot)
        for f in ("ticket_id", "assignee", "notes"):
            vals = [v for v in (keep.get(f), other.get(f)) if v not in (None, "")]
            keep[f] = "; ".join(dict.fromkeys(str(v) for v in vals))
        if (other.get("ticket_status") or "") not in ("", keep.get("ticket_status")):
            big = keep if float(keep.get("instances_baseline") or 0) >= float(other.get("instances_baseline") or 0) else other
            keep["ticket_status"] = big.get("ticket_status")
            keep["notes"] = (keep.get("notes") + " · " if keep.get("notes") else "") + \
                f"merged statuses: {rows[OTHER].get('ticket_status')} / {other.get('ticket_status')}"
        keep["asset_name"] = str(keep.get("asset_name", "")).replace("Other owners", "Other owners or untagged", 1)
        drop.add(other["item_key"])
    tr["items"] = [i for i in tr["items"] if i["item_key"] not in drop]
    cyc = tr.setdefault("cycle", {})
    cyc.setdefault("migrations", []).append({"to": "1.6.2 grouped remainder", "pairs_merged": len(pairs),
                                             "date": date.today().isoformat()})
    dump(tr, args.out)
    print(json.dumps({"pairs_merged": len(pairs), "rows_now": len(tr["items"]), "out": args.out,
                      "next": "use the migrated tracker as --tracker / --previous for this tracking run"}, indent=1))


# ----------------------------------------------------------------------------- candidate discovery (Step A)
def discover(args):
    """Find candidate plugins without paging every finding into the conversation.
    VM:   workbenches_list_vulnerabilities(severity=critical[/high]) = top 200 plugins per call, grouped, with counts
          (save as JSON [{plugin_id, name, count}] -> --workbench).
    Rest: the VPR>=9 findings outside VM and Identity. Small (<= --jump-max): name-jump as in scale-mode.md §3.
          Large: --stage pages samples it at evenly spaced offsets (sorted by name, 3 rows each); every plugin with
          more findings than the stride is guaranteed to be hit. --stage names counts each name seen;
          --stage summary merges everything and reports exactly how many findings no candidate covers."""
    rest_filter = json.loads(open(args.filters_json).read()) if args.filters_json else [
        {"property": "state", "operator": "=", "value": ["ACTIVE", "RESURFACED"]},
        {"property": "product", "operator": "!=", "value": ["TENABLE:VM", "TENABLE:IE"]}]
    if args.stage == "pages":
        if args.total <= args.jump_max:
            print(json.dumps({"mode": "name-jump", "total": args.total,
                              "why": f"{args.total} findings <= {args.jump_max}: name-jump with limit 20 covers every "
                                     "name exactly (scale-mode.md §3)"}, indent=1))
            return
        stride = -(-args.total // args.pages)
        qs = [{"page": k, "offset": k * stride, "limit": 3, "sort": "finding_name:asc", "vpr_min": args.vpr_min,
               "filters": rest_filter} for k in range(args.pages)]
        with open(args.out, "w", encoding="utf-8") as fh:
            for q in qs:
                fh.write(json.dumps(q, ensure_ascii=False) + "\n")
        print(json.dumps({"mode": "stride", "pages": len(qs), "stride": stride, "out": args.out,
                          "guarantee": f"every plugin with more than {stride} findings in this band is found",
                          "how": "run each with tenable_one_search_findings(offset, limit=3, sort, vpr_min, filters); "
                                 "append {\"page\": k, \"names\": [names on the page]} to the results file"}, indent=1))
        return
    if args.stage == "names":
        known = set()
        for w in (load(args.workbench) if args.workbench else []):
            known.add(str(w.get("name")))
        for x in _read_jsonl(args.known or ""):          # names already counted in an earlier round
            if "name" in x:
                known.add(x["name"])
        names = []
        for x in _read_jsonl(args.results):
            for n in x.get("names", []):
                if n not in known and n not in names:
                    names.append(n)
        with open(args.out, "w", encoding="utf-8") as fh:
            for n in names:
                fh.write(json.dumps({"name": n, "limit": 1, "vpr_min": args.vpr_min, "filters": rest_filter + [
                    {"property": "finding_name", "operator": "=", "value": [n]}]}, ensure_ascii=False) + "\n")
        print(json.dumps({"names_to_count": len(names), "out": args.out,
                          "how": "count each (limit=1); append {\"name\": …, \"total\": N} to the counts file"}, indent=1))
        return
    # summary
    rows = {}
    for w in (load(args.workbench) if args.workbench else []):
        rows[str(w.get("name"))] = {"plugin_name": w.get("name"), "plugin_id": str(w.get("plugin_id") or ""),
                                    "instances": int(w.get("count") or 0), "source": "VM workbench"}
    counted = 0
    for x in _read_jsonl(args.results):
        if "name" in x and "total" in x:
            rows.setdefault(x["name"], {"plugin_name": x["name"], "plugin_id": "", "source": "stride sample"})
            rows[x["name"]]["instances"] = int(x["total"])
            counted += int(x["total"])
    ranked = sorted(rows.values(), key=lambda r: -r["instances"])
    with open(args.out, "w", encoding="utf-8") as fh:
        for r in ranked:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    cov = {}
    if args.total:
        cov = {"rest_band_total": args.total, "rest_covered": counted,
               "rest_uncovered": max(0, args.total - counted),
               "rest_uncovered_pct": round(100 * max(0, args.total - counted) / args.total, 1)}
    if args.vm_total and args.workbench:
        top = sum(r["instances"] for r in rows.values() if r["source"] == "VM workbench")
        cov.update({"vm_band_total": args.vm_total, "vm_workbench_plugins": sum(1 for r in rows.values()
                                                                                if r["source"] == "VM workbench")})
    print(json.dumps({"candidates": len(ranked), "out": args.out, **cov,
                      "note": "rest_uncovered = findings in plugins smaller than the stride; disclose in Section G, "
                              "and run a second round at the midpoints (--pages x2) when it is above 25%"}, indent=1))


# ----------------------------------------------------------------------------- baseline owner splits (collection)
def owners(args):
    """Owner splits only for the planned units, top N owner values each; the rest (other values + no owner tag)
    is one derived scope, so no call ever carries a long list of tag values.
    Stage map:   --vm-tags <tagging_list_tag_categories_and_values output> -> owner_tag_ids {value: uuid} for the
                 owner category in candidates.json (exact filters; bare names can collide across categories).
    Stage rank:  rank owner values from tenable_one_search_tags (--tags-json: [{id, name, critical, high, assets}],
                 1-2 calls) or, without it, write one count query per value (--values-file) and rank from results.
    Stage split: one count per unit x top-N value. Stage apply: write owners{} into candidates.json, with checks."""
    cand = load(args.candidates)
    cat = cand.get("owner_tag_category", "Owner")
    ids = cand.get("owner_tag_ids") or {}
    summ = load(args.summary) if args.summary else {}
    units = summ.get("owner_split_units") or [{"unit": "plugin", "id": pid, "plugin_ids": [pid]} for pid in
                                              (summ.get("owner_split_needed") or sorted({str(p["plugin_id"])
                                               for a in cand["actions"] for p in a["plugins"]}))]
    planned = sorted({pid for u in units for pid in u["plugin_ids"]})
    res = _read_jsonl(args.results)
    rank_path = os.path.join(os.path.dirname(args.out) or ".", "owner_rank.json")

    if args.stage == "map":
        if not args.vm_tags:
            sys.exit("map needs --vm-tags (tagging_list_tag_categories_and_values output, or JSON {value: uuid})")
        ids = _parse_vm_tags(open(args.vm_tags, encoding="utf-8-sig").read(), cat)
        if not ids:
            sys.exit(f"no values found for tag category '{cat}' in {args.vm_tags}")
        cand["owner_tag_ids"] = ids
        dump(cand, args.candidates)
        print(json.dumps({"category": cat, "owner_values_mapped": len(ids), "next": "owners --stage rank"}, indent=1))
        return
    if args.stage == "rank":
        if args.tags_json:
            tags = load(args.tags_json)
            tags = tags.get("tags", tags) if isinstance(tags, dict) else tags
            by_id = {v: k for k, v in ids.items()}
            keep = None
            if args.values_file:
                keep = {v.strip() for v in open(args.values_file, encoding="utf-8-sig") if v.strip()}
            rows = []
            for t in tags:
                name = by_id.get(t.get("id")) or (str(t.get("name", "")).split(":", 1)[-1])
                if by_id and t.get("id") not in by_id:
                    continue                    # with a map, only this category's tags (no name collisions)
                if keep is not None and name not in keep:
                    continue
                rows.append((name, float(t.get("critical") or 0) + 0.5 * float(t.get("high") or 0), int(t.get("assets") or 0)))
            ranked = sorted(rows, key=lambda r: -r[1])
            dump({"source": "tenable_one_search_tags severity counts (critical + 0.5 x high)",
                  "ranked": [{"owner": o, "weight": w, "assets": n} for o, w, n in ranked]}, rank_path)
            print(json.dumps({"stage": "rank", "owner_values": len(ranked), "top": [r[0] for r in ranked[:args.top]],
                              "rank_file": rank_path, "next": "owners --stage split"}, indent=1, ensure_ascii=False))
            return
        values = cand.get("owner_values") or list(ids)
        if args.values_file:
            raw = open(args.values_file, encoding="utf-8-sig").read()
            values = json.loads(raw) if raw.lstrip().startswith("[") else [v.strip() for v in raw.splitlines() if v.strip()]
        if not values:
            sys.exit("rank needs --tags-json (preferred), an owner_tag_ids map, or --values-file")
        out = [_owner_query({"owner": v, "limit": 1, "filters": _open_filter(planned)}, cat, v, None, ids) for v in values]
    else:
        if os.path.exists(rank_path) and not any("owner" in x and "plugin_id" not in x and "action_id" not in x for x in res):
            ranked = [(r["owner"], r["weight"]) for r in load(rank_path)["ranked"]]
        else:
            ranked = sorted(((x["owner"], int(x["total"])) for x in res
                             if "owner" in x and "plugin_id" not in x and "action_id" not in x), key=lambda t: -t[1])
        top = [o for o, n in ranked[:args.top] if n > 0]
        rest = [o for o, n in ranked[args.top:] if n > 0]
        if args.stage == "split":
            out = []
            for u in units:
                key = "plugin_id" if u["unit"] == "plugin" else "action_id"
                out += [_owner_query({key: u["id"], "owner": o, "limit": 1, "filters": _open_filter(u["plugin_ids"])},
                                     cat, o, None, ids) for o in top]
            no_id = [o for o in top if o not in ids]
            if no_id:
                print(f"WARNING: {len(no_id)} top owner value(s) have no tag UUID ({no_id[:3]}): counted by bare name, "
                      "which also matches same-named tags in other categories. Run owners --stage map first.")
        else:   # apply
            got, got_a = {}, {}
            for x in res:
                if "plugin_id" in x and "owner" in x:
                    got.setdefault(str(x["plugin_id"]), {})[x["owner"]] = int(x["total"])
                elif "action_id" in x and "owner" in x:
                    got_a.setdefault(str(x["action_id"]), {})[x["owner"]] = int(x["total"])
            tail_key = OTHER if rest else UNTAGGED     # with a tail, "no owner tag" joins it (one derived scope)
            over, empty = [], []

            def with_rest(unit, counts, total):
                own = {o: n for o, n in counts.items() if n > 0}
                if sum(own.values()) > int(total or 0):
                    over.append(unit)          # owner tags overlap (a host in two owners) or a name collision
                if int(total or 0) > 0 and counts and not own:
                    empty.append(unit)         # every owner filter matched nothing: wrong tag format?
                left = int(total or 0) - sum(own.values())
                if left > 0:
                    own[tail_key] = left
                return own
            done = 0
            for a in cand["actions"]:
                g = got_a.get(a["action_id"])
                if g:                                    # bundle: owner counts are findings across all its plugins
                    a["owners"] = with_rest(a["action_id"], g, sum(int(p.get("instances", 0) or 0) for p in a["plugins"]))
                    done += 1
                for p in a["plugins"]:
                    g = got.get(str(p["plugin_id"]))
                    if g:
                        p["owners"] = with_rest(str(p["plugin_id"]), g, p.get("instances", 0))
                        done += 1
            if len(empty) > max(3, 0.5 * done):
                sys.exit(f"ERROR: owner counts are 0 for {len(empty)} of {done} units that have findings - the owner "
                         "filter is not matching (use owners --stage map for tag UUIDs; never 'Category:Value' in "
                         "tag_names). Nothing written.")
            cand["other_owner_values"] = rest
            dump(cand, args.candidates)
            print(json.dumps({"units_with_owner_split": done, "top_owners": len(top), "grouped_other_values": len(rest),
                              "owner_counts_above_total": over[:10], "units_all_zero": empty[:10],
                              "note": ("owner counts exceed the plugin total on some units: a host carries two owner "
                                       "values, or a bare tag name matched another category - say so in Section G")
                              if over else "", "next": "rerun plan with the same candidates.json"}, indent=1))
            return
    with open(args.out, "w", encoding="utf-8") as fh:
        for q in out:
            fh.write(json.dumps(q, ensure_ascii=False) + "\n")
    print(json.dumps({"stage": args.stage, "queries": len(out), "planned_plugins": len(planned), "out": args.out,
                      "how": "run each with tenable_one_search_findings(limit=1, filters=<the query's filters>); append "
                             "the query's key fields (owner[, plugin_id | action_id]) plus \"total\" to the results file"},
                     indent=1))


# ----------------------------------------------------------------------------- compact embed for the dashboard
EMBED_DROP = {"cycle_id", "cycle_start", "next_run_date", "baseline_exposure_score"}
EMBED_LOOKUPS = ("plugin_name", "action_name", "locator", "suggested_owner_team", "fix_type", "owner", "owner_tag",
                 "owner_source", "severity", "plugin_source", "carryover_type", "recovery_action", "escalation_level",
                 "tenable_state", "ticket_status", "flag", "asset_type")


def embed(args):
    """gorr_tracker.json + gorr_comparison.json -> one compact JSON to inline in the dashboard HTML.
    Rows are columnar (cols + rows), empty columns dropped, repeated strings replaced by lookup indexes.
    Above --max-rows only the rows the dashboard lists in detail (Phases 1-2, carry-over, Crown Jewels) are kept;
    every count and rollup still covers all items. Decode: see tracker-schema.md §12."""
    tr = load(args.tracker)
    cmp_ = load(args.comparison) if args.comparison else {}
    items = tr.get("items", [])
    kept, truncated = items, 0
    if len(items) > args.max_rows:
        keep = [i for i in items if str(i.get("phase")) in ("1", "2") or i.get("carryover") is True or i.get("crown_jewel")]
        kept, truncated = keep[:args.max_rows], len(items) - len(keep[:args.max_rows])
    def has(v):
        return not (v is None or v is False or v == [] or (isinstance(v, str) and v == ""))
    cols = [c for c in (list(items[0].keys()) if items else []) if c not in EMBED_DROP
            and any(has(i.get(c)) for i in kept)]
    lookups = {c: [] for c in cols if c in EMBED_LOOKUPS}
    index = {c: {} for c in lookups}
    rows = []
    for i in kept:
        row = []
        for c in cols:
            v = i.get(c, "")
            if v is None or (isinstance(v, str) and v == ""):
                v = ""
            elif isinstance(v, bool):              # check bool before numbers: 0 == False in Python
                v = int(v)
            if c in lookups and v != "":
                if v not in index[c]:
                    index[c][v] = len(lookups[c]); lookups[c].append(v)
                v = index[c][v]
            elif isinstance(v, float):
                v = round(v, 3)
            row.append(v)
        rows.append(row)
    cyc = dict(tr.get("cycle") or {})
    ss = dict(cyc.get("scale_summary") or {})
    if ss.get("sampled_assets"):
        ss["sampled_assets"] = ss["sampled_assets"][:args.max_sampled]     # already CJ first, then biggest drop
        cyc["scale_summary"] = ss
    comp = {k: cmp_.get(k) for k in ("mode", "run_date", "previous_run_date", "counts", "phases", "owners", "carryover",
                                     "owner_coverage", "cycle_complete", "days_to_next_run", "warnings") if k in cmp_}
    if comp.get("owner_coverage"):
        comp["owner_coverage"] = {k: v for k, v in comp["owner_coverage"].items()
                                  if k not in ("untagged_assets", "multi_owner_assets")}
    if comp.get("warnings"):
        comp["warnings"] = comp["warnings"][:30]
    outj = {"format": "gorr-embed/1", "schema": tr.get("schema"), "cycle": cyc, "runs": tr.get("runs", []),
            "ticket_statuses": tr.get("ticket_statuses", []), "comparison": comp,
            "items_total": len(items), "rows_truncated": truncated, "cols": cols, "lookups": lookups, "rows": rows}
    txt = json.dumps(outj, ensure_ascii=False, separators=(",", ":"))
    with open(args.out, "w", encoding="utf-8") as fh:
        fh.write(txt)
    mb = len(txt.encode("utf-8")) / 1e6
    print(json.dumps({"out": args.out, "mb": round(mb, 2), "items": len(items), "rows_embedded": len(rows),
                      "rows_truncated": truncated, "cols": len(cols),
                      "note": "over 3 MB: lower --max-rows" if mb > 3 else "fits the ~3 MB dashboard budget"}, indent=1))


# ----------------------------------------------------------------------------- split per owner
def _file_slug(text):
    import unicodedata
    t = unicodedata.normalize("NFKD", str(text)).encode("ascii", "ignore").decode()   # São Paulo -> Sao Paulo
    return re.sub(r"[^A-Za-z0-9._-]+", "_", t).strip("_")[:60] or "owner"


def split(args):
    import hashlib
    tr = load(args.tracker)
    items = tr.get("items", [])
    if not items:
        sys.exit("tracker has no items")
    cols = list(items[0].keys())
    groups = {}
    for it in items:
        groups.setdefault(it.get("owner") or "No owner tag", []).append(it)   # same label as gorr_comparison.json
    os.makedirs(args.out_dir, exist_ok=True)
    index, used = [], {}
    for owner, rows in sorted(groups.items()):
        base = _file_slug(owner)
        name = base if base.lower() not in used else f"{base}_{hashlib.sha1(owner.encode()).hexdigest()[:6]}"
        used[name.lower()] = owner
        path = os.path.join(args.out_dir, f"gorr_tickets_{name}.csv")
        with open(path, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        index.append({"owner": owner, "file": os.path.basename(path), "rows": len(rows),
                      "est_score_delta": round(sum(float(r.get("est_score_delta") or 0) for r in rows), 3)})
    dump(index, os.path.join(args.out_dir, "gorr_tickets_index.json"))
    print(json.dumps({"files": len(index), "index": os.path.join(args.out_dir, "gorr_tickets_index.json"),
                      "largest": sorted(index, key=lambda r: -r["rows"])[:5]}, indent=1, ensure_ascii=False))


# ----------------------------------------------------------------------------- MSSP portfolio
def portfolio(args):
    out = []
    for path in args.trackers:
        tr = load(path)
        cyc, runs, items = tr.get("cycle", {}), tr.get("runs", []), tr.get("items", [])
        first, last = (runs[0] if runs else {}), (runs[-1] if runs else {})
        b, l = first.get("exposure_score"), last.get("exposure_score")
        fixed = sum(1 for i in items if i.get("tenable_state") == "Fixed (verified)")
        carry = sum(1 for i in items if str(i.get("carryover", "")).lower() in ("true", "yes", "1"))
        out.append({"tenant": cyc.get("tenant") or cyc.get("organization") or os.path.basename(path),
                    "organization": cyc.get("organization", ""), "file": os.path.basename(path), "path": path,
                    "cycle_id": cyc.get("cycle_id"),
                    "next_run_date": cyc.get("next_run_date"), "baseline_score": b, "latest_score": l,
                    "change_pct": round(100 * (l - b) / b, 2) if isinstance(b, (int, float)) and b and
                    isinstance(l, (int, float)) else None,
                    "items": len(items), "fixed_verified": fixed, "carryover": carry})
    labels = [r["tenant"] for r in out]
    for r in out:
        if labels.count(r["tenant"]) > 1:                 # never let two tenants look identical
            r["tenant"] = f"{r['tenant']} ({r['path']})"
    out.sort(key=lambda r: (r["change_pct"] is None, r["change_pct"] or 0))
    dump({"tenants": out, "generated": date.today().isoformat()}, args.out)
    print(json.dumps(out, indent=1, ensure_ascii=False))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan"); p.add_argument("--candidates", required=True); p.add_argument("--out-dir", default="gorr_work")
    p.set_defaults(fn=plan)
    p = sub.add_parser("migrate"); p.add_argument("--tracker", required=True); p.add_argument("--out", required=True)
    p.set_defaults(fn=migrate)
    p = sub.add_parser("discover"); p.add_argument("--stage", choices=["pages", "names", "summary"], required=True)
    p.add_argument("--total", type=int, default=0, help="VPR band total of the non-VM, non-Identity findings")
    p.add_argument("--vm-total", type=int, default=0); p.add_argument("--pages", type=int, default=200)
    p.add_argument("--jump-max", type=int, default=30000); p.add_argument("--vpr-min", default="9.0")
    p.add_argument("--filters-json", help="override the 'rest' filter (JSON list)")
    p.add_argument("--workbench", help="VM workbench rows as JSON [{plugin_id, name, count}]")
    p.add_argument("--known", help="names stage: counts already collected (jsonl) - not counted again")
    p.add_argument("--results"); p.add_argument("--out", default="gorr_work/q_discover.jsonl"); p.set_defaults(fn=discover)
    p = sub.add_parser("owners"); p.add_argument("--candidates", required=True); p.add_argument("--summary")
    p.add_argument("--stage", choices=["map", "rank", "split", "apply"], required=True)
    p.add_argument("--vm-tags", help="map stage: saved tagging_list_tag_categories_and_values output (or JSON {value: uuid})")
    p.add_argument("--values-file", help="owner tag values: one per line or a JSON list (values may contain commas)")
    p.add_argument("--tags-json", help="rank stage: tenable_one_search_tags rows as [{name, critical, high, assets}]")
    p.add_argument("--results", help="owner count results so far (jsonl)"); p.add_argument("--top", type=int, default=15)
    p.add_argument("--out", default="gorr_work/q_owners.jsonl"); p.set_defaults(fn=owners)
    p = sub.add_parser("queries"); p.add_argument("--tracker", required=True)
    p.add_argument("--stage", choices=["action", "plugin", "owner", "scope"], default="action")
    p.add_argument("--results", help="results so far (jsonl; comma-separate several files)")
    p.add_argument("--budget", type=int, help="max owner-level counts for the stage (default: 25 per moved plugin, 100-500); "
                                              "when you also run the optional owner stage, pass the scope stage what is left")
    p.add_argument("--owner-category"); p.add_argument("--out", default="gorr_work/recount_queries.jsonl")
    p.set_defaults(fn=queries)
    p = sub.add_parser("counts"); p.add_argument("--tracker", required=True)
    p.add_argument("--results", required=True, help="all recount results (jsonl; comma-separate several files)")
    p.add_argument("--queries", help="the query files generated this run (comma-separated): every one must be answered")
    p.add_argument("--allow-partial", action="store_true", help="accept missing/unknown results (estimated, disclosed)")
    p.add_argument("--current", help="optional tracking current.json to merge into (new backlog findings, tags)")
    p.add_argument("--exposure-score", type=float, help="this run's Exposure Score (official or computed)")
    p.add_argument("--owner-category")
    p.add_argument("--out", default="gorr_work/current.json"); p.set_defaults(fn=counts)
    p = sub.add_parser("probe"); p.add_argument("--tracker", required=True); p.add_argument("--results", required=True)
    p.add_argument("--assets", help="jsonl of re-read sampled assets {asset_id, crit, high}")
    p.add_argument("--per-action", type=int, default=10); p.add_argument("--out", default="gorr_work/churn.json")
    p.set_defaults(fn=probe)
    p = sub.add_parser("embed"); p.add_argument("--tracker", required=True); p.add_argument("--comparison")
    p.add_argument("--max-rows", type=int, default=4000); p.add_argument("--max-sampled", type=int, default=300)
    p.add_argument("--out", default="gorr_out/gorr_embed.json"); p.set_defaults(fn=embed)
    p = sub.add_parser("split"); p.add_argument("--tracker", required=True); p.add_argument("--out-dir", default="gorr_out/owners")
    p.set_defaults(fn=split)
    p = sub.add_parser("portfolio"); p.add_argument("trackers", nargs="+"); p.add_argument("--out", default="gorr_out/portfolio_summary.json")
    p.set_defaults(fn=portfolio)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
