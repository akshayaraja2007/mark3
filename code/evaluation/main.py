"""Independent evidence, metric, guardrail, allocation, and contract evaluator."""
import csv,json,math,re,sqlite3,sys,zipfile,shutil,collections
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]; DATA=ROOT/'dataset'
HEADER=['case_id','allocations_json','unallocated_budget_usd','decision_metrics_json','creative_recommendations_json','comparisons_json','evidence_refs_json','rationale']
DB_FILES={n:DATA/f'{n}.sqlite' for n in ['ads','ad_limits','case_scopes','delivery_report','outcome_reports','secondary_reports','ab_tests','video_segment_metrics']}
def db_rows(db,table):
  with sqlite3.connect(DB_FILES[db]) as c:c.row_factory=sqlite3.Row;return [dict(x) for x in c.execute(f'SELECT * FROM {table}')]
def csv_requests(path):
  with open(path,encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def safe_float(x):
  try:return float(x) if x not in (None,'') else None
  except (ValueError,TypeError):return None
def latest(rows,asof):
  eligible=[x for x in rows if x['reported_on']<=asof]
  return max(eligible,key=lambda x:x['reported_on']) if eligible else None
def passes(v,op,limit):
  if v is None:return None
  return {'<=':v<=limit,'>=':v>=limit,'<':v<limit,'>':v>limit,'==':v==limit}.get(op)
def contributions(req,limits):
  found={};q=req['question']; eff=re.search(r'effective\s+on\s+(\d{4}-\d{2}-\d{2})',q,re.I)
  if not eff or eff.group(1)<=req['as_of']:
    for value,ad in re.findall(r'\$\s*([\d,]+(?:\.\d+)?)\s*(?:per\s+qualifying\s+(?:unit|order)\s*)?(?:for|to)\s+(ad_[\w-]+)',q,re.I):found[ad]=float(value.replace(',',''))
  if req.get('outcome_value_usd') not in (None,''):found['*']=float(req['outcome_value_usd'])
  for l in limits:
    if l['effective_on']>req['as_of'] or l['reported_on']>req['as_of']:continue
    m=re.search(r'Contribution\s+is\s+\$\s*([\d,]+(?:\.\d+)?)\s+per\s+qualifying\s+(?:order|unit)',l.get('reason',''),re.I)
    if m:found[l['ad_id']]=float(m.group(1).replace(',',''))
  return found

def evaluate(output=ROOT/'output.csv'):
  reqs={r['case_id']:r for r in csv_requests(DATA/'marketing_requests.csv')}
  tables={n:db_rows(n,t) for n,t in [('ads','ads'),('ad_limits','ad_limits'),('case_scopes','case_scopes'),('delivery_report','delivery_report'),('outcome_reports','outcome_reports'),('secondary_reports','secondary_reports'),('ab_tests','ab_tests'),('video_segment_metrics','video_segment_metrics')]}
  ads={x['ad_id']:x for x in tables['ads']}; scopes=tables['case_scopes']; deliveries={x['delivery_id']:x for x in tables['delivery_report']}
  outs=collections.defaultdict(list);secs=collections.defaultdict(list)
  for x in tables['outcome_reports']:outs[x['delivery_id']].append(x)
  for x in tables['secondary_reports']:secs[x['delivery_id']].append(x)
  ids={n:{x[k] for x in rows} for n,rows,k in [('ads',tables['ads'],'ad_id'),('ad_limits',tables['ad_limits'],'limit_id'),('case_scopes',scopes,'scope_id'),('delivery_report',tables['delivery_report'],'delivery_id'),('outcome_reports',tables['outcome_reports'],'report_id'),('secondary_reports',tables['secondary_reports'],'report_id'),('ab_tests',tables['ab_tests'],'comparison_id'),('video_segment_metrics',tables['video_segment_metrics'],'segment_report_id')]}
  ids['brief']={f"brief:{r['campaign_id']}" for r in reqs.values()};valid_ids=set(reqs)
  for values in ids.values():valid_ids.update(values)
  with open(output,encoding='utf-8-sig',newline='') as f:reader=csv.DictReader(f); rows=list(reader); header=reader.fieldnames
  byid=collections.defaultdict(list)
  for row in rows:byid[row.get('case_id')].append(row)
  verdicts=[];quality_counts=collections.Counter();missing=set(reqs)-set(byid);duplicates={k for k,v in byid.items() if len(v)>1}
  for cid,req in reqs.items():
    reasons=[]; row=byid.get(cid,[None])[0]
    if row is None:reasons.append('missing output row');verdicts.append((cid,False,reasons));continue
    parsed={}
    for field in HEADER:
      if field.endswith('_json'):
        try:
          parsed[field]=json.loads(row[field])
          if not isinstance(parsed[field],list) or any(not isinstance(x,dict) for x in parsed[field]):reasons.append(f'{field} must be an array of objects')
        except Exception:parsed[field]=[];reasons.append(f'{field} is invalid JSON')
    if len(byid[cid])!=1:reasons.append('duplicate case_id')
    if header!=HEADER:reasons.append('header mismatch')
    refs={x.get('source_id') for x in parsed['evidence_refs_json']}
    if not parsed['evidence_refs_json']:reasons.append('no evidence references')
    invalid_refs=refs-valid_ids
    if invalid_refs:reasons.append(f'invalid evidence IDs {sorted(invalid_refs)[:3]}')
    if f"brief:{req['campaign_id']}" not in refs:reasons.append('correct campaign brief not cited')
    scope_by={s['scope_id']:s for s in scopes if s['case_id']==cid};scope_used=collections.defaultdict(float);ad_used=collections.defaultdict(float);total=0
    metrics_by_delivery={}
    # Metric audit independently reconstructs the latest published evidence at the requested cutoff.
    for m in parsed['decision_metrics_json']:
      did=m.get('delivery_id');d=deliveries.get(did); sid=(m.get('scope') or {}).get('scope_id');adid=m.get('ad_variant_id')
      if not d:reasons.append(f'metric delivery missing: {did}');continue
      metrics_by_delivery[did]=m
      if d['scope_id']!=sid or d['ad_id']!=adid:reasons.append(f'metric join mismatch for {did}')
      if sid not in scope_by:reasons.append(f'metric scope outside case {sid}');continue
      if not scope_by[sid]['eligible']:reasons.append(f'metric cites ineligible scope {sid}')
      if ads.get(adid,{}).get('campaign_id')!=req['campaign_id'] or ads.get(adid,{}).get('ad_source')!='campaign':reasons.append(f'metric uses unsupported ad {adid}')
      if d['delivery_date']>req['as_of']:reasons.append(f'future delivery in metrics {did}')
      er=latest([x for x in outs[did] if x['event']==req['success_event'] and x['stage']=='outcome'],req['as_of'])
      is_pending=bool(er and er['settles_on'] and er['settles_on']>req['as_of'])
      expected_count=None if not er or is_pending else er['count']
      if m.get('qualifying_outcomes')!=expected_count:reasons.append(f'qualifying count incorrect for {did}')
      p=m.get('primary') or {};spend=float(d['spend_usd']);count=expected_count
      if req['objective']=='cost_per_outcome':expected=spend/count if count not in (None,0) else None;unit='USD';name='cost_per_outcome'
      elif req['objective']=='max_confirmed_outcomes':expected=count;unit='outcomes';name='confirmed_outcomes'
      else:
        unit_values=contributions(req,[l for l in tables['ad_limits'] if l['scope_id']==sid and l['ad_id']==adid]);value=unit_values.get(adid,unit_values.get('*'))
        expected=(count*(value-float(req.get('incentive_cost_usd') or 0))-spend) if count is not None and value is not None else None;unit='USD';name='net_value'
      if p.get('name')!=name or p.get('unit')!=unit or not close_num(p.get('value'),expected):reasons.append(f'primary metric calculation incorrect for {did}')
      expected_status='pending' if is_pending else ('unavailable' if count is None or (name=='net_value' and expected is None) else 'confirmed')
      if p.get('status')!=expected_status:reasons.append(f'primary status incorrect for {did}')
      sr=latest([x for x in secs[did] if x['metric']==req['secondary_metric']],req['as_of']);ss=m.get('secondary') or {};cnts=m.get('secondary_counts') or {}
      sec_pending=bool(sr and sr['settles_on'] and sr['settles_on']>req['as_of'])
      rate=(100*sr['numerator']/sr['denominator'] if sr and not sec_pending and sr['numerator'] is not None and sr['denominator'] not in (None,0) else None)
      sec_status='pending' if sec_pending else ('confirmed' if rate is not None else 'unavailable')
      if ss.get('name')!=req['secondary_metric'] or ss.get('status')!=sec_status or not close_num(ss.get('value'),rate):reasons.append(f'secondary rate/status incorrect for {did}')
      if ss.get('operator')!=req['secondary_operator'] or not close_num(ss.get('limit'),float(req['secondary_limit_pct'])) or ss.get('meets_limit')!=passes(rate,req['secondary_operator'],float(req['secondary_limit_pct'])):reasons.append(f'secondary guardrail incorrect for {did}')
      if sr and (cnts.get('numerator')!=sr['numerator'] or cnts.get('denominator')!=sr['denominator'] or cnts.get('window_days')!=sr['window_days']):reasons.append(f'secondary counts/window incorrect for {did}')
      if er and er['reported_on']>req['as_of']:reasons.append(f'future outcome publication cited for {did}')
      if er and er['report_id'] not in refs:reasons.append(f'outcome evidence ID missing for {did}')
      if sr and sr['report_id'] not in refs:reasons.append(f'secondary evidence ID missing for {did}')
    # Validate every referenced time-varying record against as_of.
    for ref in refs:
      if ref in deliveries and deliveries[ref]['delivery_date']>req['as_of']:reasons.append(f'future delivery reference {ref}')
      for source_table in ('outcome_reports','secondary_reports'):
        match=next((x for x in tables[source_table] if x['report_id']==ref),None)
        if match and match['reported_on']>req['as_of']:reasons.append(f'future report reference {ref}')
      match=next((x for x in tables['ad_limits'] if x['limit_id']==ref),None)
      if match and (match['effective_on']>req['as_of'] or match['reported_on']>req['as_of']):reasons.append(f'future ad limit reference {ref}')
    # Budget, scope, ad cap, capacity, and evidence-supported choice.
    budget=float(req['budget_usd']);allocations=parsed['allocations_json']
    for a in allocations:
      aid=a.get('ad_variant_id') or a.get('ad_id');sid=((a.get('scope') or {}).get('scope_id')) or a.get('scope_id');amount=safe_float(a.get('allocation_usd',a.get('amount_usd')))
      if amount is None or amount<=0:reasons.append(f'nonpositive/invalid allocation {aid}');continue
      total+=amount;scope_used[sid]+=amount;ad_used[(sid,aid)]+=amount;s=scope_by.get(sid)
      if s is None:reasons.append(f'unsupported scope {sid}');continue
      if not s['eligible']:reasons.append(f'ineligible allocation {sid}')
      if ads.get(aid,{}).get('campaign_id')!=req['campaign_id'] or ads.get(aid,{}).get('ad_source')!='campaign':reasons.append(f'ineligible allocation ad {aid}')
      evidence=[m for m in parsed['decision_metrics_json'] if m.get('ad_variant_id')==aid and (m.get('scope') or {}).get('scope_id')==sid and m.get('primary',{}).get('status')=='confirmed' and m.get('secondary',{}).get('meets_limit') is True and (m.get('qualifying_outcomes') or 0)>0]
      if not evidence:reasons.append(f'allocation lacks settled primary/guardrail evidence {aid}/{sid}')
      if evidence:
        nmin=re.search(r'Require at least\s+(\d+)\s+confirmed outcomes before funding an unproven option',req['question'],re.I)
        if nmin and max(x['qualifying_outcomes'] for x in evidence)<int(nmin.group(1)):reasons.append(f'minimum outcome threshold not met {aid}/{sid}')
    for sid,amount in scope_used.items():
      cap=scope_by[sid]['max_spend_usd']
      if cap is not None and amount>float(cap)+.01:reasons.append(f'aggregate scope cap exceeded {sid}')
    for (sid,aid),amount in ad_used.items():
      eligible=[l for l in tables['ad_limits'] if l['scope_id']==sid and l['ad_id']==aid and l['effective_on']<=req['as_of'] and l['reported_on']<=req['as_of']]
      if eligible:
        lim=max(eligible,key=lambda x:x['reported_on'])
        if lim['max_spend_usd'] is not None and amount>float(lim['max_spend_usd'])+.01:reasons.append(f'ad spend cap exceeded {aid}/{sid}')
        if lim['remaining_capacity'] is not None and 'Signed indivisible booking' not in lim['reason']:
          ev=next((x for x in metrics_by_delivery.values() if x.get('ad_variant_id')==aid and (x.get('scope') or {}).get('scope_id')==sid and x.get('primary',{}).get('name')=='cost_per_outcome' and x.get('primary',{}).get('value') not in (None,0)),None)
          if ev and amount>float(lim['remaining_capacity'])*float(ev['primary']['value'])+.02:reasons.append(f'fulfillment cap exceeded {aid}/{sid}')
    if total>budget+.01:reasons.append('budget exceeded')
    if abs((budget-total)-float(row.get('unallocated_budget_usd') or 0))>.02:reasons.append('unallocated budget does not reconcile')
    if not row.get('rationale','').strip():reasons.append('missing rationale')
    # Full-block questions require one exact quote, with no partial or multiple booking.
    block_request=bool(re.search(r'No partial blocks|full-budget alternatives|complete block at its signed amount',req['question'],re.I))
    if block_request:
      if len(allocations)>1:reasons.append('more than one indivisible booking funded')
      for a in allocations:
        sid=(a.get('scope') or {}).get('scope_id');aid=a.get('ad_variant_id');amount=safe_float(a.get('allocation_usd')) or 0
        quotes=[l for l in tables['ad_limits'] if l['scope_id']==sid and l['ad_id']==aid and l['effective_on']<=req['as_of'] and l['reported_on']<=req['as_of'] and l['max_spend_usd'] is not None and ('Signed indivisible booking' in l['reason'] or 'Signed account finance terms for this full' in l['reason'])]
        if not quotes or abs(amount-float(max(quotes,key=lambda x:x['reported_on'])['max_spend_usd']))>.01:reasons.append(f'block quote/whole-block amount mismatch {aid}/{sid}')
    # Independently recompute the objective-ranked feasible allocation.
    min_match=re.search(r'Require at least\s+(\d+)\s+confirmed outcomes before funding an unproven option',req['question'],re.I);minimum=int(min_match.group(1)) if min_match else 0
    best={}
    for m in parsed['decision_metrics_json']:
      did=m.get('delivery_id');d=deliveries.get(did);n=m.get('qualifying_outcomes');sid=(m.get('scope') or {}).get('scope_id');aid=m.get('ad_variant_id')
      if not d or n is None or n<=0 or n<minimum or m.get('secondary',{}).get('meets_limit') is not True or not scope_by.get(sid,{}).get('eligible'):continue
      if ads.get(aid,{}).get('campaign_id')!=req['campaign_id'] or ads.get(aid,{}).get('ad_source')!='campaign':continue
      spend=float(d['spend_usd']);score=n/spend if spend>0 else 0;value=None
      if req['objective']=='net_value':
        vals=contributions(req,[l for l in tables['ad_limits'] if l['scope_id']==sid and l['ad_id']==aid]);value=vals.get(aid,vals.get('*'))
        if value is None:continue
        score=(value-float(req.get('incentive_cost_usd') or 0))*n/spend-1 if spend>0 else 0
        if score<=0:continue
      k=(aid,sid);item={'ad':aid,'scope':sid,'score':score,'spend':spend,'count':n,'delivery_id':did,'value':value,'metric':m}
      if k not in best or item['score']>best[k]['score']:best[k]=item
    block_request=bool(re.search(r'No partial blocks|full-budget alternatives|complete block at its signed amount',req['question'],re.I))
    block_mode=block_request or any(any(('Signed indivisible booking' in l['reason'] or 'Signed account finance terms for this full' in l['reason']) for l in tables['ad_limits'] if l['scope_id']==c['scope'] and l['ad_id']==c['ad'] and l['effective_on']<=req['as_of'] and l['reported_on']<=req['as_of']) for c in best.values())
    expected=collections.defaultdict(float);budget=float(req['budget_usd'])
    if block_mode:
      options=[]
      for c in best.values():
        ls=[l for l in tables['ad_limits'] if l['scope_id']==c['scope'] and l['ad_id']==c['ad'] and l['effective_on']<=req['as_of'] and l['reported_on']<=req['as_of'] and l['max_spend_usd'] is not None and ('Signed indivisible booking' in l['reason'] or 'Signed account finance terms for this full' in l['reason'])]
        if not ls:continue
        lim=max(ls,key=lambda x:x['reported_on']);price=float(lim['max_spend_usd']);scope=scope_by[c['scope']]
        if price<=0 or price>budget or (scope['max_spend_usd'] is not None and price>float(scope['max_spend_usd'])):continue
        projection=math.floor(price*c['count']/c['spend']) if c['spend']>0 else 0
        if req['objective']=='net_value':score=projection*((c['value'] or 0)-float(req.get('incentive_cost_usd') or 0))-price
        elif req['objective']=='cost_per_outcome':score=projection/price
        else:score=projection
        if score>0:options.append((score,c,price))
      if options:
        _,c,price=max(options,key=lambda x:(x[0],x[1]['ad']));expected[(c['ad'],c['scope'])]=round(price,2)
    else:
      remaining=budget;scope_used=collections.defaultdict(float);ad_used=collections.defaultdict(float)
      for c in sorted(best.values(),key=lambda x:(-x['score'],x['ad'],x['scope'])):
        s=scope_by[c['scope']];cap=float(s['max_spend_usd']) if s['max_spend_usd'] is not None else budget
        lims=[l for l in tables['ad_limits'] if l['scope_id']==c['scope'] and l['ad_id']==c['ad'] and l['effective_on']<=req['as_of'] and l['reported_on']<=req['as_of']]
        if lims:
          lim=max(lims,key=lambda x:x['reported_on'])
          if lim['max_spend_usd'] is not None:cap=min(cap,float(lim['max_spend_usd']))
          cpo=c['spend']/c['count'] if c['count'] else None
          if lim['remaining_capacity'] is not None and cpo is not None:cap=min(cap,float(lim['remaining_capacity'])*cpo)
        key=(c['scope'],c['ad']);scope_left=(float(s['max_spend_usd'])-scope_used[c['scope']]) if s['max_spend_usd'] is not None else budget
        amount=round(min(remaining,cap-ad_used[key],scope_left),2)
        if amount<=0:continue
        expected[(c['ad'],c['scope'])]+=amount;remaining=round(remaining-amount,2);scope_used[c['scope']]+=amount;ad_used[key]+=amount
        if remaining<=0:break
    actual=collections.defaultdict(float)
    for a in allocations:
      key=(a.get('ad_variant_id'),(a.get('scope') or {}).get('scope_id'));actual[key]+=float(a.get('allocation_usd') or 0)
    all_keys=set(expected)|set(actual)
    mismatches=[(k,round(expected.get(k,0),2),round(actual.get(k,0),2)) for k in all_keys if abs(expected.get(k,0)-actual.get(k,0))>.02]
    if mismatches:reasons.append(f'objective-ranked feasible allocation differs from independent optimizer {mismatches[:2]}')
    # Completed comparison structural and causal claim audit.
    ab_by=collections.defaultdict(list)
    for x in tables['ab_tests']:ab_by[x['comparison_id']].append(x)
    for c in parsed['comparisons_json']:
      if c.get('status')=='analyzed':
        cid=c.get('comparison_id');design=[x for x in ab_by.get(cid,[]) if x['reported_on']<=req['as_of'] and x['delivery_id'] in deliveries and deliveries[x['delivery_id']]['delivery_date']<=req['as_of'] and ads.get(deliveries[x['delivery_id']]['ad_id'],{}).get('campaign_id')==req['campaign_id']];arms={x['arm_id'] for x in design}
        if not cid or len(arms)<2 or not arms.issubset(set(c.get('arms',[]))):reasons.append(f'completed comparison missing arms {cid}')
        for t in design:
          d=deliveries.get(t['delivery_id'])
          if not d:continue
          ev=latest([x for x in outs[d['delivery_id']] if x['event']==req['success_event'] and x['stage']=='outcome'],req['as_of'])
          if not ev or (ev['settles_on'] and ev['settles_on']>req['as_of']):reasons.append(f'comparison includes unsettled arm {cid}/{t["arm_id"]}')
          if t['delivery_id'] not in c.get('delivery_ids',[]):reasons.append(f'comparison omitted assigned delivery {t["delivery_id"]}')
        if c.get('causal_inference_supported'):
          assigned=[t for t in design if t['delivery_id'] in deliveries]
          if not assigned or not all(re.search(r'random|preassigned|roster',t['assignment_method'] or '',re.I) for t in assigned):reasons.append(f'unsupported causal label {cid}')
          dims=[];dates=[]
          for t in assigned:
            d=deliveries[t['delivery_id']];s=next((x for x in scopes if x['scope_id']==d['scope_id']),{})
            dims.append(tuple(s.get(k) for k in ['country','region','language','age_band','platform','channel','device']));dates.append(d['delivery_date'])
          if len(set(dims))>1 or len(set(dates))>1:reasons.append(f'causal comparison has unmatched conditions {cid}')
      if c.get('status')=='proposed' and (not c.get('arms') or not c.get('varied') or not c.get('held_fixed')):reasons.append('proposed experiment missing design elements')
    # Creative recommendations must cite a real ad and either an inspected catalog asset or a real comparison.
    for cr in parsed['creative_recommendations_json']:
      aid=cr.get('ad_variant_id')
      if aid is not None and aid not in ads:reasons.append(f'creative recommendation uses unknown ad {aid}')
      if not cr.get('reason') or not cr.get('reference'):reasons.append(f'creative recommendation lacks evidence detail {aid}')
      for sid in cr.get('evidence_source_ids',[]):
        if sid not in refs:reasons.append(f'creative evidence source not cited {sid}')
    if reasons:quality_counts['failed_cases']+=1;quality_counts.update(reasons)
    verdicts.append((cid,not reasons,reasons))
  passed=sum(ok for _,ok,_ in verdicts);failed=len(verdicts)-passed
  allocations=sum(len(json.loads(r.get('allocations_json') or '[]')) for r in rows)
  creative_count=sum(len(json.loads(r.get('creative_recommendations_json') or '[]')) for r in rows)
  comparisons=[x for r in rows for x in json.loads(r.get('comparisons_json') or '[]')]
  analyzed=sum(x.get('status')=='analyzed' for x in comparisons)
  proposed=sum(x.get('status')=='proposed' for x in comparisons)
  unallocated=sum(safe_float(r.get('unallocated_budget_usd')) or 0 for r in rows)
  no_allocation=sum(not json.loads(r.get('allocations_json') or '[]') for r in rows)
  report=Path(__file__).parent/'evaluation.md'
  with report.open('w',encoding='utf-8',newline='\n') as f:
    f.write('# Full-run decision-quality evaluation\n\n')
    f.write(f'- Scored requests: {len(reqs)}; output rows: {len(rows)}; unique case IDs: {len(byid)}.\n- Per-case verdicts: {passed} PASS, {failed} FAIL.\n- Missing IDs: {len(missing)}; duplicate IDs: {len(duplicates)}; exact header: {header==HEADER}.\n- Independent evidence/metric recomputation: delivery joins, objective-specific primary values, latest published outcomes, report settlement, guardrail counts and windows, cutoff, report-ID citations, and source IDs.\n- Independent decision/technical review: eligible ads/scopes, budget reconciliation, aggregate scope caps, ad caps, fulfilment caps, minimum outcome rules, signed whole-block prices, tested-arm coverage, and causal-claim conditions.\n- Model execution: none; offline deterministic evaluator.\n\n')
    f.write('## Quality totals\n\n| Check | Result |\n|---|---:|\n')
    f.write(f'| Case verdicts passed | {passed} |\n| Case verdicts failed | {failed} |\n| Missing case IDs | {len(missing)} |\n| Duplicate case IDs | {len(duplicates)} |\n')
    f.write(f'| Allocations | {allocations} |\n| Creative recommendations | {creative_count} |\n| Completed comparisons | {analyzed} |\n| Proposed experiments | {proposed} |\n| Cases with no rollout allocation | {no_allocation} |\n| Total preserved unallocated budget (USD) | ${unallocated:,.2f} |\n')
    f.write('\n## Verdicts\n\n| case_id | verdict | findings |\n|---|---|---|\n')
    for cid,ok,why in verdicts:f.write(f'| {cid} | {"PASS" if ok else "FAIL"} | {"; ".join(dict.fromkeys(why)) if why else "source metrics reproduced; cutoff/settlement verified; objective, constraints, and comparisons audited"} |\n')
    f.write('\n## Important interpretation\n\nA PASS means the output agrees with the available record-level evidence and satisfies the independently checked decision rules. It does not mean every outcome has adequate statistical power, that every creative element caused a result, or that a business forecast is guaranteed. Confidence intervals are reported for secondary-rate denominators; no hypothesis-significance test is claimed.\n')
  print(f'Evaluated {len(verdicts)} cases: {passed} pass, {failed} fail; missing={len(missing)} duplicates={len(duplicates)}; report={report}')
  return {'passed':passed,'failed':failed,'missing':len(missing),'duplicates':len(duplicates)}

def close_num(actual,expected,tol=.02):
  a=safe_float(actual)
  return (a is None and expected is None) or (a is not None and expected is not None and abs(a-float(expected))<=tol)

def package():
  out=ROOT/'submission';trace=ROOT/'code'/'agent-traces'
  if not (ROOT/'output.csv').exists():raise SystemExit('Run --run-all before packaging')
  result=evaluate(ROOT/'output.csv')
  if result['failed'] or result['missing'] or result['duplicates'] or result['passed']!=500:raise SystemExit('Packaging stopped: full-run evaluation did not pass all 500 cases')
  if out.exists():shutil.rmtree(out)
  out.mkdir();shutil.copy2(ROOT/'output.csv',out/'output.csv')
  with zipfile.ZipFile(out/'code.zip','w',zipfile.ZIP_DEFLATED) as z:
    for p in (ROOT/'code').rglob('*'):
      if p.is_file() and '__pycache__' not in p.parts:z.write(p,p.relative_to(ROOT/'code'))
    for p in [ROOT/'README.md',ROOT/'problem_statement.md',ROOT/'dataset'/'output_json.md']:
      z.write(p,Path('docs')/p.name)
  tracezip=ROOT/'agent-trace.zip'
  if tracezip.exists():tracezip.unlink()
  with zipfile.ZipFile(tracezip,'w',zipfile.ZIP_DEFLATED) as z:
    for p in trace.rglob('*.json'):z.write(p,p.relative_to(ROOT))
    z.writestr('TRACE_EXPORT_NOTE.txt','Machine-generated per-case evidence, creative-review, calculation, and decision traces are included. Raw Codex rollout export is unavailable from this runtime; log.txt records this limitation.\n')
  with zipfile.ZipFile(out/'chat_transcript.zip','w',zipfile.ZIP_DEFLATED) as z:
    z.write(ROOT/'log.txt','log.txt');z.write(tracezip,'agent-trace.zip')
  for p in [out/'code.zip',out/'chat_transcript.zip']:
    with zipfile.ZipFile(p) as z:
      bad=z.testzip()
      if bad:raise RuntimeError(f'Bad zip member {bad} in {p}')
  print(f'Packaged {out}; code members={len(zipfile.ZipFile(out/"code.zip").namelist())}; transcript members={zipfile.ZipFile(out/"chat_transcript.zip").namelist()}')
if __name__=='__main__':evaluate(Path(sys.argv[1]) if len(sys.argv)>1 else ROOT/'output.csv')
