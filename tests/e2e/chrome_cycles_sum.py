#!/usr/bin/env python3
"""One line per cycle of a chrome_cycles.sh result file: verdict, crash dumps, canaries, repairs, timings.
usage: chrome_cycles_sum.py FILE"""
import json,sys
for l in open(sys.argv[1]):
    c=json.loads(l); r=c['r'] or {}
    bad={u:{k:v for k,v in t.items() if k not in ('media','storage_diff')} for u,t in (r.get('tabs') or {}).items() if not t.get('ok')}
    st=r.get('steps') or []
    canary=[x[1] for x in st if x[0].startswith('page2:loop')]
    print(c["cycle"], "pkeys", r.get("pkeys"), 'PASS' if r.get('pass') else 'FAIL', 'dumps', c['crash_dumps'], (r.get('error') or '')[:120], 'canary', canary, 'repaired', [x.get('why') for x in (r.get('verify') or {}).get('repaired',[])], {k:r.get(k) for k in ('dump_s','image_mb','restore_s')}, bad or '', [(m['before'],m['after'],m['later']) for t in (r.get('tabs') or {}).values() for m in t.get('media',[])])
