#!/usr/bin/env python3
"""Synthetic large-tenant generator for GORR Scale mode stress tests.

Writes candidates.json (scale-mode.md §6 format) plus truth.json (the hidden per-scope reality the
recount simulator answers from). Deterministic with --seed.

Edge cases deliberately injected:
  - a plugin shared by two actions (item_key collision risk)
  - owner tag values with accents, spaces, colons, commas, slashes
  - bundle actions (> bundle_over plugins, superseded rollups)
  - pinned actions (exploited / compromise)
  - actions with tiny samples (< 10) and with assets_affected > instances (bad counts)
  - an action whose every sampled asset already sits at aes_floor (zero delta)
  - heavy sample overlap across actions (shared asset pool)
"""
import argparse, json, random


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--assets", type=int, default=210_000)
    ap.add_argument("--actions", type=int, default=250)
    ap.add_argument("--owners", type=int, default=40)
    ap.add_argument("--untagged", type=float, default=0.12)
    ap.add_argument("--sample", type=int, default=25)
    ap.add_argument("--pool", type=int, default=3000, help="distinct sampled assets shared across actions")
    ap.add_argument("--ces", type=float, default=640)
    ap.add_argument("--k", type=float, default=0.92)
    ap.add_argument("--phases", type=int, default=4)
    ap.add_argument("--max-actions", type=int, default=60)
    ap.add_argument("--tenant", default="acme-prod")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", required=True)
    ap.add_argument("--truth", required=True)
    a = ap.parse_args()
    R = random.Random(a.seed)

    weird = ["São Paulo — Infra", "Finance, Treasury", "Ops: Night shift", "R&D/Labs", "Saúde & Segurança"]
    owners = weird + [f"BU-{i:03d}" for i in range(a.owners - len(weird))]
    # Zipf-ish owner weights: a few big BUs, long tail
    ow = [1.0 / (i + 1) ** 0.9 for i in range(len(owners))]

    pool = []
    for i in range(a.pool):
        crit = R.choice([0, 0, 1, 2, 3, 5, 8, 14, 25])
        high = R.randint(0, 60)
        pool.append({"asset_id": f"a-{i:07d}", "name": f"host-{i:05d}", "asset_class": R.choice(["DEVICE"] * 8 + ["CLOUD", "IDENTITY"]),
                     "owner": R.choices(owners, ow)[0] if R.random() > a.untagged else None,
                     "crown_jewel": R.random() < 0.02, "aes": round(R.uniform(150, 990)), "acr": R.randint(3, 10),
                     "crit": crit, "high": high, "med": R.randint(0, 120), "low": R.randint(0, 40), "aes_floor": 0})

    actions, truth = [], {}
    pid_seq = 150000
    shared_pid = None
    for i in range(a.actions):
        n_pl = R.choices([1, 2, 3, 6, 12], [55, 20, 10, 10, 5])[0]
        affected = int(min(a.assets * 0.6, R.paretovariate(1.1) * 400))
        plugins = []
        for j in range(n_pl):
            pid_seq += R.randint(1, 40)
            pid = str(pid_seq)
            if i == 5 and j == 0:
                shared_pid = pid
            if i == 9 and j == 0 and shared_pid:
                pid = shared_pid                      # EDGE: same plugin in two actions
            inst = max(1, int(affected * R.uniform(0.4, 1.0))) if n_pl > 1 else affected
            unt = int(inst * a.untagged * R.uniform(0.5, 1.5))
            rest = inst - unt
            picks = R.choices(range(len(owners)), ow, k=min(len(owners), R.randint(3, len(owners))))
            own = {}
            for p in set(picks):
                own[owners[p]] = 0
            keys = list(own)
            for _ in range(rest):
                pass
            # split rest across keys with Zipf weights (vectorised by proportional split)
            wts = [ow[owners.index(k)] for k in keys]
            tot = sum(wts)
            alloc = [int(rest * w / tot) for w in wts]
            alloc[0] += rest - sum(alloc)
            own = {k: v for k, v in zip(keys, alloc) if v > 0}
            if unt:
                own["__untagged__"] = unt
            band = R.choice([9, 9, 10, 7, 8])
            plugins.append({"plugin_id": pid, "plugin_name": f"Synthetic plugin {pid}", "vpr_band": band,
                            "severity": "Critical" if band >= 9 else "High", "instances": inst,
                            "cves": [f"CVE-2026-{R.randint(10000, 99999)}"], "owners": own})
        if i == 9 and shared_pid:                    # same plugin = same findings in Tenable: same counts and owners
            src = next(p for p in actions[5]["plugins"] if p["plugin_id"] == shared_pid)
            plugins[0] = json.loads(json.dumps(src))
        bandkey = "crit" if max(p["vpr_band"] for p in plugins) >= 9 else "high"
        n_s = a.sample if affected > a.sample else affected
        if i == 3:
            n_s = 4                                   # EDGE: weak sample
        smp = []
        for s in R.sample(pool, min(n_s, len(pool))):
            per = max(1, round(sum(p["instances"] for p in plugins) / max(1, affected)))
            rem = min(per, s[bandkey]) if s[bandkey] else 0
            row = dict(s)
            row["removes"] = {bandkey: rem} if rem else {}
            if i == 11:
                row["aes_floor"] = row["aes"]          # EDGE: already at floor -> zero delta
            smp.append({k: v for k, v in row.items() if v is not None})
        act = {"action_id": f"GORR-A{i + 1:03d}", "action_name": f"Synthetic remediation {i + 1}",
               "fix_type": R.choice(["OS Patch", "App Update", "Config", "Uninstall"]), "effort": R.choice([1, 1, 2, 3, 5]),
               "assets_affected": affected, "crown_jewel_instances": R.choice([0] * 9 + [R.randint(1, 30)]),
               "chokepoint": R.random() < 0.05, "exploited": R.random() < 0.03, "compromise": i == 0,
               "suggested_owner_team": R.choice(["Infra / Windows", "Linux", "AppSec", "Cloud"]),
               "plugins": plugins, "sample": smp}
        if i == 7:
            act["assets_affected"] = sum(p["instances"] for p in plugins) * 3   # EDGE: bad count
        actions.append(act)

    cand = {"organization": "ACME Synthetic", "tenant": a.tenant, "owner_tag_category": "Owner",
            "backlog_min_vpr": 9.0,
            "score": {"ces": a.ces, "n_population": a.assets, "k": a.k, "phase_count": a.phases,
                      "phase_targets_pct": [10 * (i + 1) for i in range(a.phases)], "run_date": "2026-11-30",
                      "max_actions": a.max_actions, "bundle_over": 3},
            "actions": actions}
    json.dump(cand, open(a.out, "w"), ensure_ascii=False)

    # hidden reality for the recount: per action a behaviour, applied to every plugin x owner
    for act in actions:
        mode = R.choices(["none", "all", "partial", "regress", "churn"], [30, 15, 45, 5, 5])[0]
        frac = {"none": 0.0, "all": 1.0, "partial": R.uniform(0.1, 0.9), "regress": -0.2, "churn": 0.0}[mode]
        for p in act["plugins"]:
            for o, n in p["owners"].items():
                key = (act["action_id"], p["plugin_id"], o)
                if mode == "churn":
                    open_n = n                        # same total, but different hosts -> undetectable by totals
                elif mode == "partial":
                    open_n = max(0, int(round(n * (1 - frac * R.uniform(0.3, 1.7)))))
                else:
                    open_n = max(0, int(round(n * (1 - frac))))
                truth["|".join(key)] = {"open": open_n, "mode": mode}
    json.dump(truth, open(a.truth, "w"), ensure_ascii=False)
    tot_inst = sum(p["instances"] for x in actions for p in x["plugins"])
    print(json.dumps({"assets": a.assets, "actions": len(actions), "plugins": sum(len(x["plugins"]) for x in actions),
                      "owners": len(owners), "finding_instances": tot_inst, "sampled_pool": a.pool}))


if __name__ == "__main__":
    main()
