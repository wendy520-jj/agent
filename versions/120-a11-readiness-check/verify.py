from pathlib import Path
import json
root=Path('evaluations/readiness_v1/live')
def read(p):return json.loads(p.read_bytes())
rows=read(root/'outcomes.json')
def folder(r):return root/(r['case']+'-'+r['arm'])
from decimal import Decimal

stats={}
assert len(rows)==4
for row in rows:
 p=folder(row)
 calls=read(p/'paid-calls.json')
 attempts=read(p/'result.json')['compact_draft']['attempts']
 assert len(calls)==row['calls']<= (6 if row['arm']=='dynamic' else 2)
 assert len(attempts)==row['attempts']==sum(c['phase']=='report' for c in calls)
 assert all(c['response_status']==200 and c['actual_model']=='deepseek-flash' for c in calls)
 assert [json.loads(c['raw_response'])['choices'][0]['message']['content'] for c in calls if c['phase']=='report']==[a['raw_output'] for a in attempts]
 stats[p.name]=dict(calls=len(calls),input=sum(c['usage']['prompt_tokens'] for c in calls),output=sum(c['usage']['completion_tokens'] for c in calls),peak_cny=str(sum(Decimal(c['estimated_cny_peak_no_cache']) for c in calls)),structure=[a['assessment']['checks']['structure_passed'] for a in attempts],coverage=row['seen'])
ledger=read(root/'global-budget.json')
assert sum(x['calls'] for x in stats.values())==ledger['calls']<=16
assert Decimal(ledger['reserved_cny'])<=1
print(json.dumps(stats,indent=2))
print(sum(Decimal(x['peak_cny']) for x in stats.values()))
