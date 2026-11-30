#!/usr/bin/env python3
"""Invariant checks on gorr_scale.py plan output vs. the candidates it was built from."""
import json, sys, collections

cand = json.load(open(sys.argv[1]))
cur = json.load(open(sys.argv[2]))
summ = json.load(open(sys.argv[3]))
bad, ok = [], []

acts = {a["action_id"]: a for a in cand["actions"]}
planned = {x["action_id"]: (p["phase"], x) for p in summ["phases"] for x in p["actions"]}

# 1 pinned actions land in phase 1
for a in cand["actions"]:
    if a.get("compromise") or a.get("exploited"):
        ph = planned.get(a["action_id"], (None,))[0]
        (ok if ph == 1 else bad).append(f"pinned {a['action_id']} -> phase {ph}")

# 2 item keys unique (tracker keys on plugin_id x asset_id)
keys = collections.Counter((f["plugin_id"], f["asset_id"]) for f in cur["findings"])
dups = {k: v for k, v in keys.items() if v > 1}
(bad if dups else ok).append(f"duplicate plugin x scope keys: {len(dups)} {list(dups)[:3]}")
if dups:
    for (pid, sid) in list(dups)[:3]:
        rows = [f for f in cur["findings"] if f["plugin_id"] == pid and f["asset_id"] == sid]
        bad.append(f"   {pid} {sid}: actions {[r['action_id'] for r in rows]} phases {[r['phase'] for r in rows]}")

# 3 scope instances add up to plugin instances
mism = 0
for f_aid, (ph, rec) in planned.items():
    a = acts[f_aid]
    if rec.get("tracked_under") or a.get("owners") or not all(p.get("owners") for p in a["plugins"]):
        continue
    rows = [f for f in cur["findings"] if f["action_id"] == f_aid]
    if sum(r["instances_baseline"] for r in rows) != sum(
            sum(int(v) for v in (p.get("owners") or {}).values()) for p in a["plugins"]):
        mism += 1
(bad if mism else ok).append(f"actions whose scope rows don't sum to their owner counts: {mism}")

# 4 per-plugin owner counts sum to instances (input consistency the skill assumes)
inc = [p["plugin_id"] for a in cand["actions"] for p in a["plugins"]
       if p.get("owners") and sum(p["owners"].values()) != p["instances"]]
(bad if inc else ok).append(f"plugins where owners != instances in input: {len(inc)}")

# 5 est_score_delta sums back to the action delta
drift = []
for aid, (ph, rec) in planned.items():
    if rec.get("tracked_under") or any(rec2.get("tracked_under") for _, rec2 in planned.values()):
        continue
    s = sum(f["est_score_delta"] for f in cur["findings"] if f["action_id"] == aid)
    if abs(s - rec["delta"]) > max(0.01, 0.02 * rec["delta"]):
        drift.append((aid, round(s, 3), rec["delta"]))
(bad if drift else ok).append(f"actions whose est_score_delta != planned delta: {len(drift)} {drift[:4]}")

# 6 zero-delta actions not planned unless pinned
z = [x["action_id"] for p in summ["phases"] for x in p["actions"] if x["delta"] <= 0 and not x["pin"]]
(bad if z else ok).append(f"unpinned zero-delta actions in phases: {z}")

# 7 phase cumulative monotone & due dates ascending
cums = [p["cumulative_drop"] for p in summ["phases"]]
dues = [p["due"] for p in summ["phases"]]
(ok if cums == sorted(cums) and dues == sorted(dues) else bad).append(f"cumulative {cums} dues {dues}")

# 8 interval contains point
iv = [x["action_id"] for p in summ["phases"] for x in p["actions"] if not x["delta_lo"] <= x["delta"] <= x["delta_hi"]]
(bad if iv else ok).append(f"point outside 95% interval: {iv}")

# 9 sampled-assets list size
(ok if len(cur["scale_summary"]["sampled_assets"]) <= 2000 else bad).append(
    f"sampled_assets embedded: {len(cur['scale_summary']['sampled_assets'])} of {summ['sampled_assets']}")

# 10 every phased action in tracker
miss = [a for a in planned if not planned[a][1].get("tracked_under") and not any(f["action_id"] == a for f in cur["findings"])]
(bad if miss else ok).append(f"phased actions with no tracker rows: {miss}")

print("PASS:"); [print("  ", x) for x in ok]
print("FAIL:"); [print("  ", x) for x in bad]
