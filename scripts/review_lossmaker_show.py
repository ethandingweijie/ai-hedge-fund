"""Review helper: print a replay JSON (scripts/review_lossmaker_replay.py --json) in a readable form."""
import json
import sys

d = json.load(open(sys.argv[1], encoding="utf-8"))
only = set(sys.argv[2:])
for name, r in d.items():
    if only and name not in only:
        continue
    print("=" * 100, "\n", name)
    for f in ("off", "on"):
        s = r[f]
        if "iv" not in s:
            print(f" [{f}]", s)
            continue
        lm = s.get("lossmaker") or {}
        st = lm.get("state") or {}
        print(f" [{f}] profile={s.get('profile')} sector={s.get('sector')} spot={s.get('spot')} rating={s.get('rating_state')}"
              f" ({s.get('rating_reason')}) misses={s.get('replay_misses')}")
        print(f"     IV={s['iv']} tgt={s.get('target_12m')} ind={s.get('indicative_iv')}")
        print(f"     w_dcf={s.get('weight_dcf')} iv_dcf={s.get('iv_dcf')} fcf_m_start={s.get('fcf_margin_start')}")
        print(f"     legs={s['legs']}")
        print(f"     na={s.get('methods_not_applicable')} unavail={s.get('methods_unavailable')}")
        if st:
            print(f"     kind={st.get('kind')} sig={[k for k, v in (st.get('signals') or {}).items() if v]} "
                  f"growth={st.get('growth')} oe_mean={st.get('mean_oe_margin')} oe_latest={st.get('latest_oe_margin')} "
                  f"pyears={st.get('profitable_years')}")
            p = lm.get("path") or {}
            if p:
                t = p.get("target") or p.get("withdrawn_target") or {}
                print(f"     path applied={p.get('applied')} withdrawn={p.get('withdrawn')} start={p.get('start')} "
                      f"ramp={p.get('scenario_ramps')} tgt_fcf={t.get('fcf_margin')} ebit={t.get('ebit_margin')} "
                      f"tax={t.get('tax_rate')} src={t.get('source')} key={t.get('key')}/{t.get('exchange')} "
                      f"n={len(t.get('members') or [])}")
                if t.get("members"):
                    print("       members:", [(m['symbol'], m['ebit_margin']) for m in t['members']])
                if p.get("reason"):
                    print("       reason:", p["reason"][:300])
            print(f"     runway={lm.get('runway')}")
            for na in lm.get("not_applicable") or []:
                print(f"       NA {na.get('method')} w={na.get('weight')} den={na.get('denominator_value')} -> {na.get('moved_to')} "
                      f"{(na.get('kept_reason') or '')[:150]}")
            if lm.get("ev_gross_profit_basket"):
                print("     evgp:", lm["ev_gross_profit_basket"])
        for sc in ("bear", "base", "bull"):
            x = (s.get("scen") or {}).get(sc) or {}
            mv = x.get("mv") or {}
            mw = x.get("mw") or {}
            print(f"     {sc}: iv={x.get('iv')} wdcf={x.get('weight_dcf')} ivdcf={x.get('iv_dcf')} "
                  + " ".join(f"{k}={mw.get(k)}@{(round(v, 2) if isinstance(v, (int, float)) else v)}" for k, v in mv.items()
                             if mw.get(k)))
        for fl in s.get("flags") or []:
            print("      F:", fl[:400])
