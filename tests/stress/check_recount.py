#!/usr/bin/env python3
"""Compares counts' scope_counts (and the tracker's states) with the hidden truth."""
import json, sys, collections

cand, truth, cur, tr = (json.load(open(p)) for p in sys.argv[1:5])
mode = {}
by = {}
seen = set()
for k, v in truth.items():
    aid, pid, owner = k.split("|", 2)
    mode[aid] = v["mode"]
    if (pid, owner) in seen:
        continue
    seen.add((pid, owner))
    by[(pid, owner)] = v["open"]

other = set(tr.get("cycle", {}).get("other_owner_values") or [])
def true_open(item_key):
    pid, owner = item_key.split(":scope:", 1)
    owners = (other | {"__untagged__"}) if owner == "__other__" else [owner]
    return sum(by.get((p, o), 0) for p in pid.split(";") for o in owners)

est = set(cur.get("scope_counts_estimated", []))
stats = collections.Counter()
abs_err = {"exact": [], "estimated": []}
false_fixed, missed_fixed = [], []
for k, v in cur["scope_counts"].items():
    if ":scope:" not in k:
        continue
    t = true_open(k)
    kind = "estimated" if k in est else "exact"
    abs_err[kind].append(abs(v - t))
    stats[(kind, "match" if v == t else "off")] += 1
    if v == 0 and t > 0:
        false_fixed.append((k, t))
    if t == 0 and v > 0:
        missed_fixed.append((k, v, kind))
items = {i["item_key"]: i for i in tr["items"]}
st = collections.Counter(i["tenable_state"] for i in tr["items"])
churn = [i for i in tr["items"] if mode.get(i.get("action_id")) == "churn"]
regress = [i for i in tr["items"] if mode.get(i.get("action_id")) == "regress"]
print("scope counts:", dict(stats))
for kind, e in abs_err.items():
    if e:
        print(f"  {kind}: n={len(e)} mean abs err={sum(e)/len(e):.1f} max={max(e)}")
print("FALSE 'fixed' (count 0, truth > 0):", len(false_fixed), false_fixed[:5])
print("fixed in truth but reported open:", len(missed_fixed), collections.Counter(x[2] for x in missed_fixed))
print("tracker states:", dict(st))
print("estimated rows shown as Open (should be 0):", sum(1 for i in tr["items"] if i["item_key"] in est and i["tenable_state"] == "Open"))
print("regressed flagged:", sum(1 for i in tr["items"] if "Regressed" in str(i.get("flag"))))
print("churn-mode items (hosts swapped, totals equal):", len(churn), "-> states", dict(collections.Counter(i['tenable_state'] for i in churn)))
print("regress-mode items:", len(regress), "-> open>baseline:",
      sum(1 for i in regress if float(i.get('instances_open') or 0) > float(i.get('instances_baseline') or 0)),
      "states", dict(collections.Counter(i['tenable_state'] for i in regress)))
