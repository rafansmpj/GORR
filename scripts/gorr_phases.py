#!/usr/bin/env python3
"""GORR - run scripts/tracker.py with a chosen number of phases, and re-phase a cycle when that number changes.

tracker.py is built for 4 phases (7/14/21/30 days, 10/20/30/40 %). This wrapper loads it unchanged, swaps the
phase constants for the plan the user chose, runs it, and stamps the plan into the tracker's cycle.

  # run tracker.py (baseline or tracking) with N phases; everything after "--" goes to tracker.py
  python3 gorr_phases.py run --tracker <skill>/scripts/tracker.py --phases 5 [--step 10 | --total 40] [--cycle-days 30] \
          -- --current current.json [--previous prev.json] --out-dir OUT [--run-date YYYY-MM-DD]

  # change the phase count of an open cycle (tracking run): writes a re-phased copy of the previous tracker
  python3 gorr_phases.py rephase --previous gorr_tracker.json --phases 3 [--step 10 | --total 40] \
          --run-date YYYY-MM-DD --out prev_rephased.json

Targets are cumulative: default 10 % per phase (N phases -> N x 10 %); --total spreads a total over N phases.
Phase windows split the cycle evenly (4 phases over 30 days keeps the classic 7/14/21/30). Read-only.
"""
import argparse, json, math, os, re, sys
from datetime import date, datetime, timedelta

LEGACY = {"windows": {1: 7, 2: 14, 3: 21, 4: 30}, "targets": {1: 10, 2: 20, 3: 30, 4: 40}}


def day(s):
    return datetime.strptime(str(s)[:10], "%Y-%m-%d").date()


def plan(n, step=None, total=None, cycle_days=30):
    if not 2 <= n <= 6:
        sys.exit("phases must be between 2 and 6")
    if total is not None:
        targets = {i: round(total * i / n, 1) for i in range(1, n + 1)}
    else:
        s = 10.0 if step is None else step
        targets = {i: round(s * i, 1) for i in range(1, n + 1)}
    if targets[n] >= 100:
        sys.exit(f"final target {targets[n]}% is not achievable; lower --step or --total")
    if n == 4 and cycle_days == 30 and step in (None, 10) and total in (None, 40):
        return dict(LEGACY["windows"]), dict(LEGACY["targets"])
    windows = {i: max(1, math.floor(cycle_days * i / n)) for i in range(1, n + 1)}
    windows[n] = cycle_days
    return windows, targets


def patched_tracker(path, windows, targets, cycle_days):
    src = open(path, encoding="utf-8").read()
    phase_set = "{" + ", ".join(f'"{p}"' for p in sorted(windows)) + "}"
    subs = [
        (r"^CYCLE_DAYS = \d+", f"CYCLE_DAYS = {cycle_days}"),
        (r"^PHASE_WINDOWS = \{[^}]*\}", f"PHASE_WINDOWS = {windows!r}"),
        (r"^PHASE_TARGETS = \{[^}]*\}", f"PHASE_TARGETS = {targets!r}"),
    ]
    for pat, rep in subs:
        src, n = re.subn(pat, rep, src, count=1, flags=re.M)
        if n != 1:
            sys.exit(f"tracker.py changed: could not find {pat!r} - update gorr_phases.py")
    src = src.replace('{"1", "2", "3", "4"}', phase_set)
    if '{"1", "2", "3", "4"}' in src and len(windows) != 4:
        sys.exit("tracker.py still has a hard-coded 4-phase set")
    ns = {"__name__": "gorr_tracker_phased", "__file__": path}
    exec(compile(src, path, "exec"), ns)
    return ns


def stamp(out_dir, windows, targets, cycle_days, history=None):
    p = os.path.join(out_dir, "gorr_tracker.json")
    t = json.load(open(p, encoding="utf-8"))
    cyc = t["cycle"]
    cyc["phase_count"] = len(windows)
    cyc["phase_plan"] = {"cycle_days": cycle_days, "windows_days": {str(k): v for k, v in windows.items()},
                         "targets_pct": {str(k): v for k, v in targets.items()}}
    cyc.setdefault("phase_history", history or [{"date": cyc.get("cycle_start"), "phases": len(windows),
                                                  "event": "baseline plan"}])
    json.dump(t, open(p, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    return cyc


def cmd_run(a, rest):
    prev_cycle = None
    if "--previous" in rest:
        pp = rest[rest.index("--previous") + 1]
        if pp.lower().endswith(".json"):
            prev_cycle = json.load(open(pp, encoding="utf-8-sig")).get("cycle", {})
    cycle_days = a.cycle_days
    if prev_cycle and prev_cycle.get("phase_plan"):                 # tracking run: honour the cycle's own plan
        pl = prev_cycle["phase_plan"]
        windows = {int(k): v for k, v in pl["windows_days"].items()}
        targets = {int(k): v for k, v in pl["targets_pct"].items()}
        cycle_days = pl.get("cycle_days", cycle_days)
        if a.phases and a.phases != len(windows):
            sys.exit(f"previous tracker has {len(windows)} phases but --phases {a.phases}: run 'rephase' first")
    elif prev_cycle:                                                # tracker from before phase plans = 4 phases
        n = len(prev_cycle.get("phase_due_dates") or {}) or 4
        if a.phases and a.phases != n:
            sys.exit(f"previous tracker has {n} phases but --phases {a.phases}: run 'rephase' first")
        windows, targets = plan(n, cycle_days=cycle_days)
        targets = {int(k): float(v) for k, v in (prev_cycle.get("phase_targets_pct") or targets).items()}
    else:
        windows, targets = plan(a.phases or 4, a.step, a.total, cycle_days)
    ns = patched_tracker(a.tracker, windows, targets, cycle_days)
    sys.argv = ["tracker.py"] + rest
    rc = ns["main"]()
    out_dir = rest[rest.index("--out-dir") + 1] if "--out-dir" in rest else (os.environ.get("GORR_OUT") or ("/mnt/user-data/outputs" if os.path.isdir("/mnt/user-data/outputs") else "."))
    cyc = stamp(out_dir, windows, targets, cycle_days, (prev_cycle or {}).get("phase_history"))
    print(json.dumps({"phase_count": cyc["phase_count"], "phase_due_dates": cyc["phase_due_dates"],
                      "phase_targets_pct": cyc["phase_targets_pct"]}, ensure_ascii=False))
    return rc


def cmd_rephase(a):
    t = json.load(open(a.previous, encoding="utf-8-sig"))
    cyc, items = t["cycle"], t["items"]
    run = day(a.run_date) if a.run_date else date.today()
    start, end = day(cyc["cycle_start"]), day(cyc["next_run_date"])
    old_due = {int(p): day(d) for p, d in cyc["phase_due_dates"].items()}
    old_tg = {int(p): float(v) for p, v in cyc["phase_targets_pct"].items()}
    old_n = len(old_due)
    locked = sorted(p for p, d in old_due.items() if d < run)        # windows already closed stay as they were
    k = len(locked)
    if a.phases <= k:
        sys.exit(f"{k} phase(s) already past due; the new plan needs more than {k} phases")
    _, new_tg = plan(a.phases, a.step, a.total, (end - start).days)
    due = {p: old_due[p] for p in locked}
    tg = {p: old_tg[p] for p in locked}
    span = (end - max(run, start)).days
    for j in range(k + 1, a.phases + 1):
        due[j] = max(run, start) + timedelta(days=max(1, math.floor(span * (j - k) / (a.phases - k))))
        tg[j] = new_tg[j] if not k else round(old_tg[locked[-1]] + (new_tg[a.phases] - old_tg[locked[-1]]) * (j - k) / (a.phases - k), 1)
    due[a.phases] = end
    # re-assign items of open phases, keeping each action whole and in its original order
    base = float(cyc.get("baseline_exposure_score") or 0) or None
    done = sum(float(i.get("est_score_delta") or 0) for i in items if str(i.get("phase")).isdigit() and int(i["phase"]) in locked)
    order, acts = [], {}
    for i in sorted((i for i in items if str(i.get("phase")).isdigit() and int(i["phase"]) not in locked),
                    key=lambda i: int(i["phase"])):
        aid = i.get("action_id") or i["item_key"]
        if aid not in acts:
            acts[aid] = []; order.append(aid)
        acts[aid].append(i)
    # Goals per open phase. When the targets cannot be reached with what is planned (always the case for a Scale
    # plan with pacing = "achievable"), pace the remaining planned drop evenly, like gorr_scale.py plan does;
    # comparing against unreachable targets would pile every open action into the first open phase.
    remaining = sum(float(i.get("est_score_delta") or 0) for aid in order for i in acts[aid])
    pacing = (cyc.get("scale_summary") or {}).get("pacing")
    paced = base is None or pacing == "achievable" or done + remaining < base * tg[a.phases] / 100 - 1e-9
    goal = {j: (done + remaining * (j - k) / (a.phases - k)) if paced else base * tg[j] / 100
            for j in range(k + 1, a.phases + 1)}
    p, cum, assign = k + 1, done, {}
    for aid in order:
        assign[aid] = p
        cum += sum(float(i.get("est_score_delta") or 0) for i in acts[aid])
        if p < a.phases and cum >= goal[p] - 1e-9:
            p += 1                     # same rule as the baseline: advance when the goal is met, at most one phase per action
    # no empty open phase while a later phase has actions to spare: pull its first action forward
    for q in range(k + 1, a.phases + 1):
        if any(v == q for v in assign.values()):
            continue
        for r in range(q + 1, a.phases + 1):
            in_r = [aid for aid in order if assign[aid] == r]
            if len(in_r) >= 2:
                assign[in_r[0]] = q
                break
    moved = []
    for aid in order:
        p = assign[aid]
        for i in acts[aid]:
            if str(i["phase"]) != str(p):
                moved.append({"item_key": i["item_key"], "action_id": i.get("action_id", ""), "from": i["phase"], "to": p})
            i["phase"] = p
            i["phase_due_date"] = due[p].isoformat()
    cyc["phase_due_dates"] = {str(q): due[q].isoformat() for q in sorted(due)}
    cyc["phase_targets_pct"] = {str(q): tg[q] for q in sorted(tg)}
    cyc["phase_count"] = a.phases
    cyc["phase_plan"] = {"cycle_days": (end - start).days,
                         "windows_days": {str(q): (due[q] - start).days for q in sorted(due)},
                         "targets_pct": {str(q): tg[q] for q in sorted(tg)}}
    hist = cyc.get("phase_history") or [{"date": cyc["cycle_start"], "phases": old_n, "event": "baseline plan"}]
    hist.append({"date": run.isoformat(), "phases": a.phases, "event": f"re-phased {old_n} -> {a.phases}",
                 "locked_phases": locked, "items_moved": len(moved)})
    cyc["phase_history"] = hist
    cyc["phase_planned_delta"] = {}
    for i in items:
        if str(i.get("phase")).isdigit():
            q = str(i["phase"]); cyc["phase_planned_delta"][q] = round(cyc["phase_planned_delta"].get(q, 0) + float(i.get("est_score_delta") or 0), 2)
    hist[-1]["paced"] = paced
    json.dump(t, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    moves_path = os.path.splitext(a.out)[0] + "_moves.json"     # the item-level list stays in a file, not the reply
    json.dump(moved, open(moves_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    empty = [q for q in range(k + 1, a.phases + 1) if not any(str(i.get("phase")) == str(q) for i in items)]
    by_move, act_moves = {}, {}
    for m in moved:
        by_move[f"{m['from']}->{m['to']}"] = by_move.get(f"{m['from']}->{m['to']}", 0) + 1
        act_moves.setdefault(m.get("action_id") or m["item_key"], f"{m['from']}->{m['to']}")
    per_phase = {str(q): sum(1 for i in items if str(i.get("phase")) == str(q)) for q in range(1, a.phases + 1)}
    print(json.dumps({"old_phases": old_n, "new_phases": a.phases, "locked": locked, "paced": paced,
                      "items_moved": len(moved), "actions_moved": len(act_moves), "moves": by_move,
                      "items_per_phase": per_phase, "moves_file": moves_path,
                      "phase_due_dates": cyc["phase_due_dates"], "phase_targets_pct": cyc["phase_targets_pct"],
                      "empty_phases": empty}, ensure_ascii=False, indent=1))


def main():
    argv = sys.argv[1:]
    rest = argv[argv.index("--") + 1:] if "--" in argv else []
    own = argv[:argv.index("--")] if "--" in argv else argv
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("--tracker", required=True); r.add_argument("--phases", type=int)
    r.add_argument("--step", type=float); r.add_argument("--total", type=float); r.add_argument("--cycle-days", type=int, default=30)
    q = sub.add_parser("rephase"); q.add_argument("--previous", required=True); q.add_argument("--phases", type=int, required=True)
    q.add_argument("--step", type=float); q.add_argument("--total", type=float); q.add_argument("--run-date"); q.add_argument("--out", required=True)
    a = ap.parse_args(own)
    return cmd_run(a, rest) if a.cmd == "run" else cmd_rephase(a)


if __name__ == "__main__":
    sys.exit(main())
