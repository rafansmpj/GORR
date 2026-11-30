# GORR Scale-mode stress test (offline, no tenant needed)

Synthetic large tenants + a stand-in for the Tenable MCP count calls. Runs plan → baseline tracker →
drill-down recount → tracking run → rephase → embed → split → probe, and checks the results against the
hidden truth.

```bash
cd tests/stress
mkdir -p /tmp/T1 && python3 gen_tenant.py --out /tmp/T1/candidates.json --truth /tmp/T1/truth.json    # 210k assets, 40 owners
./run_cycle.sh "$(cd ../.. && pwd)" /tmp/T1
mkdir -p /tmp/T2 && python3 gen_tenant.py --assets 500000 --actions 1000 --owners 200 --pool 10000 --seed 11 \
        --tenant mega-mssp --out /tmp/T2/candidates.json --truth /tmp/T2/truth.json                      # 500k, 200 owners
./run_cycle.sh "$(cd ../.. && pwd)" /tmp/T2
```

Pass criteria: `check_plan.py` prints no FAIL lines (except `tracked_under` actions, which are by design),
`FALSE 'fixed'` is 0, exact counts have 0 error, `estimated rows shown as Open` is 0, and every stdout size
stays under ~4 KB.
