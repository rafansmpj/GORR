#!/bin/bash
# usage: run_cycle.sh <skill_dir> <tenant_dir> [extra plan json patch]
set -e
SK=$1; T=$2; S=$SK/scripts; H=$(cd $(dirname $0) && pwd)
cd $T; rm -rf w; mkdir -p w
t0=$(date +%s.%N)
python3 $S/gorr_scale.py plan --candidates candidates.json --out-dir w > w/plan.out
t1=$(date +%s.%N); echo "plan_seconds $(echo "$t1-$t0"|bc)"
python3 $H/check_plan.py candidates.json w/current.json w/plan_summary.json | sed -n '/FAIL/,$p'
python3 $S/gorr_phases.py run --tracker $S/tracker.py --phases 4 -- --current w/current.json --out-dir w/out --run-date 2026-11-30 > w/base.out 2>&1 || { tail -5 w/base.out; exit 1; }
echo "baseline_stdout_bytes $(wc -c < w/base.out)"
TR=w/out/gorr_tracker.json; R=w/recount.jsonl; Q=""
for st in action plugin scope; do
  python3 $S/gorr_scale.py queries --tracker $TR --stage $st --results $R --out w/q_$st.jsonl > w/q_$st.out
  echo "queries_$st $(wc -l < w/q_$st.jsonl) $(grep -h budget w/q_$st.out | head -1)"
  python3 $H/mcp_sim.py candidates.json truth.json w/q_$st.jsonl >> $R
  Q="$Q${Q:+,}w/q_$st.jsonl"
done
python3 $S/gorr_scale.py counts --tracker $TR --results $R --queries $Q --exposure-score 628.4 --out w/cur_t1.json | tr -d '\n ' ; echo
python3 $S/gorr_phases.py run --tracker $S/tracker.py --phases 4 -- --current w/cur_t1.json --previous $TR --out-dir w/out2 --run-date 2026-12-10 > w/t1.out 2>&1 || { tail -5 w/t1.out; exit 1; }
echo "tracking_stdout_bytes $(wc -c < w/t1.out)"
python3 $S/gorr_phases.py run --tracker $S/tracker.py -- --current w/cur_t1.json --previous $TR --out-dir w/out2q --run-date 2026-12-10 --quiet > w/t1q.out 2>&1; echo "quiet_stdout_bytes $(wc -c < w/t1q.out)"
python3 $H/check_recount.py candidates.json truth.json w/cur_t1.json w/out2/gorr_tracker.json
python3 $S/gorr_phases.py rephase --previous w/out2/gorr_tracker.json --phases 3 --run-date 2026-12-10 --out w/prev_re.json > w/re.out
echo "rephase_stdout_bytes $(wc -c < w/re.out)"; python3 -c "import json;d=json.load(open('w/re.out'));print('rephase', d['paced'], d['items_per_phase'], 'empty', d['empty_phases'])"
python3 $S/gorr_scale.py embed --tracker w/out2/gorr_tracker.json --comparison w/out2/gorr_comparison.json --out w/embed.json | python3 -c "import json,sys;d=json.load(sys.stdin);print('embed', d['mb'],'MB', d['rows_embedded'],'/',d['items'],'rows')"
python3 $S/gorr_scale.py split --tracker w/out2/gorr_tracker.json --out-dir w/owners > /dev/null; echo "split_files $(ls w/owners | wc -l): $(ls w/owners | grep -v BU- | tr '\n' ' ')"
python3 $S/gorr_scale.py probe --tracker $TR --results $R --out w/probe_calls.json | python3 -c "import json,sys;d=json.load(sys.stdin);print('probe_calls', d['calls'], 'assets', d['assets'])"
echo "tracker_json_MB $(python3 -c "import os;print(round(os.path.getsize('w/out2/gorr_tracker.json')/1e6,2))")"
