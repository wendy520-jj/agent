from pathlib import Path
import json
root=Path('evaluations/independent_v1/live')
def read(p):return json.loads(p.read_bytes())
rows=read(root/'outcomes.json')
def folder(r):return root/(r['case']+'-'+r['arm'])
from decimal import Decimal
from collections import Counter
assert len(rows)==24
stats={}
for arm in ('dynamic','fixed'):
 group=[r for r in rows if r['arm']==arm]
 calls=[c for r in group for c in read(folder(r)/'paid-calls.json')]
 assert len(calls)==sum(r['calls'] for r in group)
 drafts=[read(folder(r)/'result.json')['compact_draft']['attempts'] for r in group if r['attempts']]
 stats[arm]=dict(tasks=len(group),models=dict(Counter(c['actual_model'] for c in calls)),calls=len(calls),input=sum(c['usage']['prompt_tokens'] for c in calls),output=sum(c['usage']['completion_tokens'] for c in calls),estimate_cny=str(sum(Decimal(c['estimated_cny_peak_no_cache']) for c in calls)),exposure=Counter(x for r in group for x in r['seen']),reports=len(drafts),first_structure=sum(a[0]['assessment']['checks']['structure_passed'] for a in drafts),final_structure=sum(a[-1]['assessment']['checks']['structure_passed'] for a in drafts),errors=Counter(r['failure'] for r in group if r['failure']),revisions=sum(len(a)-1 for a in drafts))
assert sum(s['calls'] for s in stats.values())==read(root/'global-budget.json')['calls']
print(stats)
assert stats==read(Path(__file__).with_name('metrics.json'))
