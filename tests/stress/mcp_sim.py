#!/usr/bin/env python3
"""Answers gorr_scale.py recount queries the way tenable_one_search_findings(limit=1) would, from truth.json.

A count is tenant-wide: a plugin's open total sums every action that contains it (as Tenable would),
and a filter with several detection IDs counts the union (sum, one finding per plugin x asset).
Usage: mcp_sim.py candidates.json truth.json queries.jsonl >> results.jsonl
"""
import json, sys

cand = json.load(open(sys.argv[1]))
truth = json.load(open(sys.argv[2]))
by_pid_owner, by_pid = {}, {}
seen = set()
for k, v in truth.items():
    aid, pid, owner = k.split("|", 2)
    if (pid, owner) in seen:           # a shared plugin is one set of findings in Tenable: count it once
        continue
    seen.add((pid, owner))
    by_pid_owner[(pid, owner)] = v["open"]
    by_pid[pid] = by_pid.get(pid, 0) + v["open"]

cat = cand.get("owner_tag_category", "Owner")
calls = 0
for line in open(sys.argv[3], encoding="utf-8"):
    q = json.loads(line)
    flt = {f["property"]: f["value"] for f in q["filters"]}
    if "product" in flt:                                  # IoE recount: answered from ioe.json if present
        import os
        ioe = json.load(open(os.environ["IOE"])) if os.environ.get("IOE") else {}
        total = ioe.get(flt["finding_name"][0], 0)
    else:
        ids = flt["finding_detection_id"]
        tags = flt.get("tag_names") or ([q["tag"]] if q.get("tag") else None)
        if flt.get("tag_ids"):
            import os
            idmap = {v: k for k, v in json.load(open(os.environ["TAGMAP"])).items()}
            tags = [idmap[u] for u in flt["tag_ids"]]
        catpfx = lambda t: t.startswith(cat + ":")      # live: "Category:Value" in tag_names matches nothing
        if tags:
            owners = [t for t in tags if not catpfx(t)] if flt.get("tag_names") else list(tags)
            total = sum(by_pid_owner.get((p, o), 0) for p in ids for o in owners)
        else:
            total = sum(by_pid.get(p, 0) for p in ids)
    out = {k: q[k] for k in ("action_id", "plugin_id", "action_owner", "item_key", "owner", "count_item") if k in q}
    out["total"] = total
    print(json.dumps(out, ensure_ascii=False))
    calls += 1
print(f"[sim] answered {calls} count calls", file=sys.stderr)
