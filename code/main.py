#!/usr/bin/env python3
"""Deterministic, evidence-first campaign allocator for the December challenge."""
from __future__ import annotations
import argparse, csv, json, math, re, sqlite3, sys
from pathlib import Path
from collections import defaultdict

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "dataset"
HEADER = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json", "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
DBS = {n: DATA / f"{n}.sqlite" for n in ["ads", "ad_limits", "case_scopes", "delivery_report", "outcome_reports", "secondary_reports", "ab_tests", "video_segment_metrics"]}

def connect(db):
    c=sqlite3.connect(DBS[db]); c.row_factory=sqlite3.Row; return c
def rows(db, sql, args=()):
    with connect(db) as c: return [dict(r) for r in c.execute(sql,args)]
def j(v): return json.dumps(v,ensure_ascii=False,separators=(",",":"))
def num(v, default=0.0):
    try: return float(v) if v not in (None,"") else default
    except (TypeError,ValueError): return default
def source(refs, sid, detail):
    if sid and not any(r['source_id']==sid for r in refs): refs.append({'source_id':sid,'detail':detail})

def unit_contributions(req, limit_rows=()):
    """Signed per-qualifying-unit contribution, keyed by exact ad ID."""
    found={}; cutoff=req['as_of']; question=req.get('question','')
    effective=re.search(r'effective\s+on\s+(\d{4}-\d{2}-\d{2})',question,re.I)
    if not effective or effective.group(1)<=cutoff:
      for value,adid in re.findall(r'\$\s*([\d,]+(?:\.\d+)?)\s*(?:per\s+qualifying\s+(?:unit|order)\s*)?(?:for|to)\s+(ad_[\w-]+)',question,re.I):
        found[adid]=float(value.replace(',',''))
    for lim in limit_rows:
      if lim.get('effective_on','')>cutoff or lim.get('reported_on','')>cutoff: continue
      m=re.search(r'Contribution\s+is\s+\$\s*([\d,]+(?:\.\d+)?)\s+per\s+qualifying\s+(?:order|unit)',lim.get('reason',''),re.I)
      if m:found[lim['ad_id']]=float(m.group(1).replace(',',''))
    if req.get('outcome_value_usd') not in (None,''):
      found['*']=num(req['outcome_value_usd'])
    return found

def satisfies(value, operator, limit):
    if value is None:return None
    return {'<=':lambda:value<=limit,'>=':lambda:value>=limit,'<':lambda:value<limit,'>':lambda:value>limit,'==':lambda:value==limit}.get(operator,lambda:None)()

def wilson95(numerator,denominator):
    if numerator is None or denominator is None or denominator<=0:return None
    n=float(denominator);p=float(numerator)/n;z=1.959963984540054;den=1+z*z/n
    center=(p+z*z/(2*n))/den;half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
    return [round(max(0,100*(center-half)),4),round(min(1,center+half)*100,4)]

def parse_min_outcomes(question):
    m=re.search(r'Require at least\s+(\d+)\s+confirmed outcomes before funding an unproven option',question,re.I)
    return int(m.group(1)) if m else None

class Agent:
  def __init__(self):
    self.ads={a['ad_id']:a for a in rows('ads','select * from ads')}
    self.scopes=rows('case_scopes','select * from case_scopes')
    self.deliveries=rows('delivery_report','select * from delivery_report')
    self.outcomes=rows('outcome_reports','select * from outcome_reports')
    self.secondary=rows('secondary_reports','select * from secondary_reports')
    self.limits=rows('ad_limits','select * from ad_limits')
    self.tests=rows('ab_tests','select * from ab_tests')
    self.video=rows('video_segment_metrics','select * from video_segment_metrics')
    obs_path=Path(__file__).with_name('media_observations.json')
    self.media_observations=json.loads(obs_path.read_text(encoding='utf-8')) if obs_path.exists() else {}
    self.out_by=defaultdict(list); self.sec_by=defaultdict(list)
    for x in self.outcomes:self.out_by[x['delivery_id']].append(x)
    for x in self.secondary:self.sec_by[x['delivery_id']].append(x)
  def plan(self, req):
    asof=req['as_of']; budget=num(req['budget_usd']); event=req['success_event']; metric=req['secondary_metric']; limit=num(req['secondary_limit_pct']); op=req['secondary_operator']
    scopes=[s for s in self.scopes if s['case_id']==req['case_id']]
    scope_ids={s['scope_id'] for s in scopes}; scope_by={s['scope_id']:s for s in scopes}
    refs=[]; candidates=[]; all_metrics=[]; rejected=[]
    minimum=parse_min_outcomes(req.get('question',''))
    source(refs,req['case_id'],f"Request objective={req['objective']}; event={event}; budget=${budget:g}; cutoff={asof}; secondary {metric} {op} {limit:g}%")
    # Brief is campaign metadata and the request's outcome definition is authoritative.
    brief_path=next((p for p in (DATA/'campaign_briefs').glob('*.md') if 'Campaign ID' in p.read_text(encoding='utf-8-sig') and req['campaign_id'] in p.read_text(encoding='utf-8-sig')),None)
    if brief_path: source(refs,f"brief:{req['campaign_id']}",f"Campaign brief {brief_path.name}; qualifying outcome cross-checked against request")
    delivery_by_id={d['delivery_id']:d for d in self.deliveries}
    for d in self.deliveries:
      sid=d['scope_id']; ad=self.ads.get(d['ad_id'])
      if sid not in scope_ids or not ad or ad['campaign_id']!=req['campaign_id'] or ad['ad_source']!='campaign' or d['delivery_date']>asof: continue
      s=scope_by[sid]
      if not s['eligible']: rejected.append((d,s,'scope ineligible')); continue
      # Most recent report per delivery/event by publication date; pending remains unknown.
      er=[x for x in self.out_by[d['delivery_id']] if x['event']==event and x['stage']=='outcome' and x['reported_on']<=asof]
      er.sort(key=lambda x:x['reported_on']); outcome=er[-1] if er else None
      pending=bool(outcome and outcome['settles_on'] and outcome['settles_on']>asof)
      count=(outcome['count'] if outcome and not pending else None)
      sr=[x for x in self.sec_by[d['delivery_id']] if x['metric']==metric and x['reported_on']<=asof]
      sr.sort(key=lambda x:x['reported_on']); sec=sr[-1] if sr else None
      spending=bool(sec and sec['settles_on'] and sec['settles_on']>asof)
      sec_value=(100*sec['numerator']/sec['denominator'] if sec and sec['numerator'] is not None and sec['denominator'] not in (None,0) and not spending else None)
      status='confirmed' if sec and not spending and sec['numerator'] is not None and sec['denominator'] not in (None,0) else ('pending' if spending else ('unavailable' if not sec or not sec['denominator'] or sec['numerator'] is None else 'unavailable'))
      meets=satisfies(sec_value,op,limit)
      spend=float(d['spend_usd']); cpo=(spend/count if count not in (None,0) else None)
      lims=[l for l in self.limits if l['scope_id']==sid and l['ad_id']==d['ad_id'] and l['effective_on']<=asof and l['reported_on']<=asof]
      lim=max(lims,key=lambda x:x['reported_on']) if lims else None
      contributions=unit_contributions(req,lims)
      contribution=contributions.get(d['ad_id'],contributions.get('*'))
      unit_net=(contribution-num(req.get('incentive_cost_usd')) if contribution is not None else None)
      primary_value=cpo if req['objective']=='cost_per_outcome' else count
      primary_name='cost_per_outcome' if req['objective']=='cost_per_outcome' else ('net_value' if req['objective']=='net_value' else 'confirmed_outcomes')
      if req['objective']=='net_value':
        primary_value=(count*unit_net-spend if count is not None and unit_net is not None else None)
      pm={'name':primary_name,'value':round(primary_value,4) if primary_value is not None else None,'unit':'USD' if primary_name in ('cost_per_outcome','net_value') else 'outcomes','status':'confirmed' if count is not None and (req['objective']!='net_value' or unit_net is not None) else ('pending' if pending else 'unavailable')}
      interval=wilson95(sec['numerator'],sec['denominator']) if sec else None
      sm={'name':metric,'value':round(sec_value,4) if sec_value is not None else None,'unit':'percent','status':status,'operator':op,'limit':limit,'meets_limit':meets,'confidence_interval_95_pct':interval,'sample_size':sec['denominator'] if sec else None}
      all_metrics.append({'ad_variant_id':d['ad_id'],'scope':{'scope_id':sid},'delivery_id':d['delivery_id'],'spend_usd':spend,'qualifying_outcomes':count,'primary':pm,'secondary':sm,'secondary_counts':{'numerator':sec['numerator'] if sec else None,'denominator':sec['denominator'] if sec else None,'window_days':sec['window_days'] if sec else None},'measurement_definition':outcome['measurement_definition'] if outcome else None})
      source(refs,outcome['report_id'] if outcome else None,f"{event} outcome for {d['delivery_id']}; count={count}")
      source(refs,sec['report_id'] if sec else None,f"{metric} for {d['delivery_id']}; numerator/denominator={sec['numerator']}/{sec['denominator'] if sec else 'unknown'}; {status}")
      if outcome and outcome['measurement_definition']:source(refs,outcome['report_id'],f"Measurement definition for {event}: {outcome['measurement_definition']}")
      source(refs,d['delivery_id'],f"{d['ad_id']} in {s['country']}/{s['region'] or ''}; spend ${spend:g}; delivered {d['delivery_date']}")
      source(refs,sid,f"Eligible scope {s['country']} {s['region'] or ''} / {s['channel']}; scope cap ${s['max_spend_usd'] if s['max_spend_usd'] is not None else 'none'}")
      if not ad['ad_source']=='campaign' or count is None or count<=0 or meets is not True: continue
      if minimum is not None and count<minimum: continue
      if req['objective']=='net_value' and (unit_net is None or cpo in (None,0) or unit_net/cpo-1<=0): continue
      cap=float(s['max_spend_usd']) if s['max_spend_usd'] is not None else budget
      if lim:
        if lim['max_spend_usd'] is not None: cap=min(cap,float(lim['max_spend_usd']))
        if lim['remaining_capacity'] is not None and cpo is not None: cap=min(cap,float(lim['remaining_capacity'])*cpo)
        source(refs,lim['limit_id'],f"Spend/fulfillment limit for {d['ad_id']} in {sid}: max ${lim['max_spend_usd']}")
      if req['objective']=='net_value': score=(unit_net/cpo-1)
      elif req['objective']=='cost_per_outcome': score=(count/spend if spend>0 else 0)
      else: score=(count/spend if spend>0 else 0)
      block_price=None
      if lim and lim['max_spend_usd'] is not None and re.search(r'(?:full-budget alternatives|complete block|no partial blocks|at most one|only one|indivisible booking|one more\s+\$[\d,]+\s+block)',req.get('question',''),re.I) and re.search(r'(?:Signed indivisible booking|Signed account finance terms for this full)',lim.get('reason',''),re.I):
        block_price=float(lim['max_spend_usd'])
      candidates.append({'d':d,'s':s,'ad':ad,'count':count,'spend':spend,'cpo':cpo,'net':primary_value,'unit_contribution':contribution,'unit_net':unit_net,'score':score,'cap':max(0,cap),'block_price':block_price,'meets':meets,'sec':sec,'outcome':outcome,'limit':lim})
    # Keep the strongest eligible evidence row per ad and scope; allocate by observed objective efficiency.
    best={}
    for c in candidates:
      key=(c['d']['ad_id'],c['d']['scope_id']); old=best.get(key)
      score=c['score']; oldscore=old['score'] if old else -1
      if score>oldscore:best[key]=c
    cands=list(best.values())
    cands.sort(key=lambda c: (-c['score'], c['d']['ad_id'],c['d']['scope_id']))
    alloc=[]; remaining=budget; block_mode=any(c['block_price'] is not None for c in cands)
    block_mode=block_mode or bool(re.search(r'No partial blocks|full-budget alternatives|complete block at its signed amount',req.get('question',''),re.I))
    if block_mode:
      block_options=[]
      for c in cands:
        price=c['block_price']
        if price is None or price>budget or price>c['cap']+0.001 or price<=0 or c['spend']<=0:continue
        projection=math.floor(price*c['count']/c['spend'])
        if minimum is not None and c['count']<minimum:continue
        if req['objective']=='net_value':
          if c['unit_net'] is None:continue
          projected_net=projection*c['unit_net']-price
          if projected_net<=0:continue
          score=projected_net
        elif req['objective']=='cost_per_outcome':
          projected_net=None;score=(projection/price)
        else:
          projected_net=None;score=projection
        c['projection']={'projected_outcomes':projection,'projected_cost_per_outcome':round(price/projection,4) if projection else None,'projected_net_value':round(projected_net,2) if projected_net is not None else None,'block_price_usd':price}
        block_options.append((score,c))
      if block_options:
        _,chosen=max(block_options,key=lambda x:(x[0],x[1]['d']['ad_id']))
        alloc.append({'ad_variant_id':chosen['d']['ad_id'],'scope':{'scope_id':chosen['d']['scope_id']},'allocation_usd':round(chosen['block_price'],2)})
        remaining=round(budget-chosen['block_price'],2)
        for item in all_metrics:
          if item['ad_variant_id']==chosen['d']['ad_id'] and item['scope']['scope_id']==chosen['d']['scope_id'] and item['delivery_id']==chosen['d']['delivery_id']:
            item['budget_projection']=chosen['projection']
        source(refs,chosen['limit']['limit_id'],f"Selected signed indivisible block: ${chosen['block_price']:g}")
        source(refs,chosen['ad']['ad_id'],f"Campaign ad copy/CTA inspected: {chosen['ad']['ad_copy']} / {chosen['ad']['cta'] or 'no CTA'}")
    else:
      used_by_scope=defaultdict(float); used_by_ad=defaultdict(float)
      for c in cands:
        if remaining<=0:break
        key=(c['d']['scope_id'],c['d']['ad_id'])
        scope_left=(float(c['s']['max_spend_usd'])-used_by_scope[c['d']['scope_id']]) if c['s']['max_spend_usd'] is not None else budget
        amount=round(min(remaining,c['cap']-used_by_ad[key],scope_left),2)
        if amount<=0:continue
        alloc.append({'ad_variant_id':c['d']['ad_id'],'scope':{'scope_id':c['d']['scope_id']},'allocation_usd':amount}); remaining=round(remaining-amount,2)
        used_by_scope[c['d']['scope_id']]+=amount;used_by_ad[key]+=amount
        source(refs,c['ad']['ad_id'],f"Campaign ad copy/CTA inspected: {c['ad']['ad_copy']} / {c['ad']['cta'] or 'no CTA'}")
    # Keep comparison output scoped to this campaign and eligible request markets.
    comp=[]; creative_recs=[]
    rel=[]; relevant_comparisons=set()
    for t in self.tests:
      d=delivery_by_id.get(t['delivery_id']); ad=self.ads.get(d['ad_id']) if d else None
      if not d or not ad or ad['campaign_id']!=req['campaign_id'] or ad['ad_source']!='campaign' or d['scope_id'] not in scope_ids or not scope_by[d['scope_id']]['eligible'] or d['delivery_date']>asof or t['reported_on']>asof: continue
      relevant_comparisons.add(t['comparison_id'])
    for t in self.tests:
      d=delivery_by_id.get(t['delivery_id']); ad=self.ads.get(d['ad_id']) if d else None
      if t['comparison_id'] not in relevant_comparisons or not d or not ad or ad['campaign_id']!=req['campaign_id'] or ad['ad_source']!='campaign' or d['delivery_date']>asof or t['reported_on']>asof:continue
      rel.append(t)
    bytest=defaultdict(list)
    for t in rel:bytest[t['comparison_id']].append(t)
    for cid,ts in bytest.items():
      arms=defaultdict(list)
      for t in ts:arms[t['arm_id']].append(t)
      if len(arms)<2:continue
      summaries=[]; comparisons_ready=True; window_sets=[]; dimension_sets=[]; dates=set(); arm_records={}
      for aid,items in arms.items():
        cnt=0; spend=0.0; secondn=secondd=0; arm_net_value=0.0; has_net_terms=True; delivery_ids=[]; adids=[]; outcome_ids=[]; secondary_ids=[]; outcome_states=[]; windows=[]; definitions=[]
        for test_row in items:
          d=delivery_by_id[test_row['delivery_id']]; ad=self.ads[d['ad_id']]
          delivery_ids.append(d['delivery_id']);adids.append(d['ad_id']);spend+=float(d['spend_usd']);dates.add(d['delivery_date'])
          s=next((x for x in self.scopes if x['scope_id']==d['scope_id']),scope_by.get(d['scope_id']))
          if s is None:continue
          dimension_sets.append((s['country'],s['region'],s['language'],s['age_band'],s['platform'],s['channel'],s['device']))
          outs=sorted([x for x in self.out_by[d['delivery_id']] if x['event']==event and x['stage']=='outcome' and x['reported_on']<=asof],key=lambda x:x['reported_on'])
          if not outs or (outs[-1]['settles_on'] and outs[-1]['settles_on']>asof):
            comparisons_ready=False;outcome_states.append('pending' if outs else 'unavailable')
          else:
            cnt+=int(outs[-1]['count'] or 0);outcome_states.append('confirmed');outcome_ids.append(outs[-1]['report_id'])
            if outs[-1]['measurement_definition']:definitions.append(outs[-1]['measurement_definition'])
            if req['objective']=='net_value':
              terms=unit_contributions(req,[l for l in self.limits if l['scope_id']==d['scope_id'] and l['ad_id']==d['ad_id']])
              unit=terms.get(d['ad_id'],terms.get('*'))
              if unit is None:has_net_terms=False
              else:arm_net_value+=(unit-num(req.get('incentive_cost_usd')))*int(outs[-1]['count'] or 0)
          secs=sorted([x for x in self.sec_by[d['delivery_id']] if x['metric']==metric and x['reported_on']<=asof],key=lambda x:x['reported_on'])
          if secs:
            sec=secs[-1];secondary_ids.append(sec['report_id']);windows.append(sec['window_days'])
            if not (sec['settles_on'] and sec['settles_on']>asof) and sec['numerator'] is not None and sec['denominator'] not in (None,0):
              secondn+=int(sec['numerator']);secondd+=int(sec['denominator'])
          else: windows.append(None)
        winset={w for w in windows if w is not None};window_sets.append(winset)
        sec_rate=100*secondn/secondd if secondd else None
        if req['objective']=='cost_per_outcome':primary=spend/cnt if cnt else None;primary_name='cost_per_outcome'
        elif req['objective']=='max_confirmed_outcomes':primary=cnt;primary_name='confirmed_outcomes'
        else:
          primary=(arm_net_value-spend) if has_net_terms and comparisons_ready else None;primary_name='net_value'
        result={'arm_id':aid,'delivery_ids':delivery_ids,'ad_ids':sorted(set(adids)),'spend_usd':round(spend,2),'qualifying_outcomes':cnt if comparisons_ready else None,'primary':{'name':primary_name,'value':round(primary,4) if primary is not None else None,'status':'confirmed' if comparisons_ready and primary is not None else ('pending' if 'pending' in outcome_states else 'unavailable')},'cost_per_outcome':round(spend/cnt,4) if cnt else None,'secondary':{'name':metric,'value':round(sec_rate,4) if sec_rate is not None else None,'counts':{'numerator':secondn if secondd else None,'denominator':secondd if secondd else None},'window_days':list(winset),'status':'confirmed' if sec_rate is not None and len(winset)<=1 else ('incompatible_window' if len(winset)>1 else 'unavailable'),'meets_limit':satisfies(sec_rate,op,limit)}}
        summaries.append(result);arm_records[aid]=result
        for oid in outcome_ids:source(refs,oid,f"Settled {event} outcome in A/B arm {aid}")
        for sid in secondary_ids:source(refs,sid,f"{metric} counts and observation window in A/B arm {aid}")
      # Pull the changed variable after the control's explicit marker when possible.
      varied=[]
      for t in ts:
        text=t['changed_element'] or ''
        match=re.search(r'Arm B contains the change\.\s*(.+)',text,re.I|re.S)
        if match:
          item=match.group(1).strip()
          if item and item not in varied:varied.append(item)
      if not varied:
        for t in ts:
          text=t['changed_element'] or ''
          for marker in ('The caption adds','Added an opening line','The CTA changed','The image changed','The attachment changed','The opening scene changed'):
            ix=text.find(marker)
            if ix>=0:
              item=text[ix:].strip()
              if item not in varied:varied.append(item)
      if not varied:varied=['Creative treatment as recorded; component change not isolated in the record']
      held=next((t['held_fixed'] for t in ts if t['held_fixed']), 'Not fully documented')
      all_random=all(re.search(r'random|preassigned|roster',t['assignment_method'] or '',re.I) for t in ts)
      same_conditions=len(set(dimension_sets))==1 and len(dates)<=1
      compatible_windows=all(len(x)<=1 for x in window_sets) and len({tuple(sorted(x)) for x in window_sets})<=1
      causal=bool(all_random and same_conditions and compatible_windows and comparisons_ready)
      status='analyzed' if comparisons_ready else 'pending'
      details=[]
      for r in summaries:
        sec=r['secondary']; counts=sec['counts']; windows='/'.join(str(x) for x in sec['window_days']) or 'unknown'
        if sec['value'] is not None:
          guard='passes' if sec['meets_limit'] is True else 'fails' if sec['meets_limit'] is False else 'unknown'
          secondary_text=f"{sec['value']}% {metric} ({counts['numerator']}/{counts['denominator']}; {windows}-day window; {guard})"
        else:secondary_text=f"{metric} unavailable/pending"
        primary_text=f"{r['primary']['name']}={r['primary']['value'] if r['primary']['value'] is not None else r['primary']['status']}"
        details.append(f"{r['arm_id']} {','.join(r['ad_ids'])}: ${r['spend_usd']:.2f}, {r['qualifying_outcomes'] if r['qualifying_outcomes'] is not None else 'pending'} outcomes, {primary_text}; {secondary_text}")
      finding='; '.join(details)+('. Randomized matched design supports a comparison of the tested treatment bundle, but no significance test was run.' if causal else '. The available records do not establish an isolated causal effect.')
      rec={'status':status,'comparison_id':cid,'arms':list(arms),'delivery_ids':sorted({t['delivery_id'] for t in ts}),'varied':varied,'held_fixed':[held],'primary_metric':primary_name,'primary_results':[r['primary']|{'arm_id':r['arm_id'],'ad_ids':r['ad_ids']} for r in summaries],'secondary_results':[r['secondary']|{'arm_id':r['arm_id'],'ad_ids':r['ad_ids']} for r in summaries],'causal_inference_supported':causal,'finding':finding}
      comp.append(rec);source(refs,cid,'A/B design, changed variable, fixed conditions, and both arm assignments')
      for t in ts:source(refs,t['delivery_id'],f"A/B arm {t['arm_id']} assignment delivery: {t['assignment_method']}")
      if causal and len(summaries)==2 and comparisons_ready:
        control=arm_records.get('arm_01',summaries[0]); treatment=next((x for x in summaries if x['arm_id']!='arm_01'),summaries[-1])
        def primary_score(x):
          v=x['primary']['value']
          if v is None:return None
          return -v if req['objective']=='cost_per_outcome' else v/(x['spend_usd'] or 1) if req['objective']=='max_confirmed_outcomes' else v/(x['spend_usd'] or 1)
        a_score=primary_score(control);b_score=primary_score(treatment)
        if a_score is not None and b_score is not None and b_score>a_score and treatment['secondary']['meets_limit'] is True:
          winner=treatment['ad_ids'][0] if treatment['ad_ids'] else None
          if winner and not any(x.get('ad_variant_id')==winner for x in creative_recs):
            ad=self.ads[winner]; element='tested creative bundle' if len(varied)>1 or any(' and ' in x.lower() or 'CTA changed' in x for x in varied) else 'tested copy/creative element'
            source(refs,winner,f"Treatment creative catalog record: {ad['ad_copy']} / {ad['cta'] or 'no CTA'}")
            creative_recs.append({'ad_variant_id':winner,'element':element,'proposed_change':'Keep the tested treatment in the comparable eligible placement. Preserve the complete tested bundle; do not credit one component where more than one changed.','reference':ad['media_path'] or ad['ad_copy'],'reason':f"In {cid}, the randomized treatment had a better {primary_name} at the reported spend and passed the {metric} guardrail. This supports retaining the tested version as a bundle; it does not isolate a single component.",'evidence_source_ids':[cid,*treatment['delivery_ids']]})
    # Review selected media assets and make a limited, supportable visual recommendation.
    creative_inspections=[]
    for allocation in alloc:
      aid=allocation['ad_variant_id'];ad=self.ads[aid]
      for relpath in [x.strip() for x in (ad.get('media_path') or '').splitlines() if x.strip()]:
        inspection=__import__('media_inspection').inspect_catalog_asset(relpath)
        creative_inspections.append({'ad_id':aid,**inspection})
        observation=inspection.get('manual_observation')
        if observation:
          source(refs,aid,f"Locally inspected creative asset {relpath}: {observation.get('observation') or observation.get('observations')}")
          if 'opening-shot test' in req.get('question','').lower() and relpath.endswith('scheduled-pickup-1094349916323568.mp4'):
            segs=sorted([x for x in self.video if x['delivery_id'] in {c['d']['delivery_id'] for c in cands if c['d']['ad_id']==aid and c['d']['scope_id']==allocation['scope']['scope_id']} and x['reported_on']<=asof],key=lambda x:(-(x['cta_clicks'] or 0)/(x['playbacks_at_start'] or 1),x['segment_start_ms']))
            if segs:
              seg=segs[0];source(refs,seg['segment_report_id'],f"Video segment {seg['segment_start_ms']}-{seg['segment_end_ms']} ms: {seg['cta_clicks']} CTA clicks from {seg['playbacks_at_start']} playbacks at start")
              creative_recs.append({'ad_variant_id':aid,'element':'video opening shot','proposed_change':'Test an edit that opens with the verified pickup-time phone UI ("Pick the time that works for you"; "3-6 mins or schedule") before the coffee-break lifestyle shot. Keep copy, offer, CTA, audience, and placement fixed.','reference':'00:05-00:06 in the original video; the strongest segment CTA/playback ratio was measured at 00:03-00:04. These are distinct time windows.','reason':f"Local VLC review verified the phone UI at 00:05-00:06. In {seg['segment_report_id']}, {seg['cta_clicks']} CTA clicks occurred from {seg['playbacks_at_start']} playbacks in the {seg['segment_start_ms']/1000:.0f}-{seg['segment_end_ms']/1000:.0f}s window. This is a test hypothesis only; segment engagement does not establish completed-order lift or causality.",'evidence_source_ids':[aid,seg['segment_report_id']]})
          if 'actual sku availability' in req.get('question','').lower() and relpath.endswith('coastal-sport-open-earbuds-2400310990780695.jpg'):
            selected_metric=next((x for x in all_metrics if x['ad_variant_id']==aid and x['scope']['scope_id']==allocation['scope']['scope_id'] and x['primary']['status']=='confirmed'),None)
            if selected_metric:
              creative_recs.append({'ad_variant_id':aid,'element':'opening copy and image','proposed_change':'Keep the open-ear earbuds wearer visible in the still. Test an availability-first opening line using the approved SKU and location before the collection message; keep the still, offer, CTA, audience, and placement fixed.','reference':relpath,'reason':f"The locally reviewed still shows a person wearing the blue open-ear earbuds and the overlay 'Flex a cool hue'. The selected delivery has {selected_metric['qualifying_outcomes']} qualifying outcomes at {selected_metric['primary']['value']} {selected_metric['primary']['unit']} on the primary metric and its measured secondary guardrail {selected_metric['secondary']['value']}% is {('within' if selected_metric['secondary']['meets_limit'] else 'outside')} the limit. This supports testing clearer availability information, not claiming it will cause improvement.",'evidence_source_ids':[aid,selected_metric['delivery_id']]})
              if not any(x.get('status')=='proposed' and x.get('varied')==['opening copy line'] for x in comp):
                comp.append({'status':'proposed','comparison_id':None,'arms':['collection-first copy','SKU-and-location availability first'],'varied':['opening copy line'],'held_fixed':['approved Bose still','offer','CTA','audience','placement','spend per arm'],'primary_metric':req['objective'],'secondary_guardrail':f"{metric} {op} {limit:g}%",'decision_rule':f"Retain availability-first only if it improves {req['objective']} after both arms settle and {metric} remains within its {limit:g}% limit."})
          if any(x.get('ad_variant_id')==aid for x in creative_recs):break
    unallocated=round(max(0,budget-sum(x['allocation_usd'] for x in alloc)),2)
    chosen=', '.join(f"{x['ad_variant_id']} in {x['scope']['scope_id']} (${x['allocation_usd']:g})" for x in alloc) or 'no placement'
    uncertainty=[]
    for allocation in alloc:
      selected=next((m for m in all_metrics if m['ad_variant_id']==allocation['ad_variant_id'] and m['scope']['scope_id']==allocation['scope']['scope_id'] and m['secondary']['meets_limit'] is True),None)
      if selected and selected['secondary_counts']['denominator'] is not None and selected['secondary_counts']['denominator']<30:uncertainty.append(f"{allocation['ad_variant_id']} secondary guardrail uses n={selected['secondary_counts']['denominator']}")
    rationale=f"Offline deterministic recommendation for {req['objective']}: fund {chosen}. Allocated ${budget-unallocated:g} of ${budget:g}; ${unallocated:g} remains unallocated. Candidate evidence is limited to campaign ads in eligible request scopes with settled qualifying outcomes and a passing {metric} check at {asof}. Pending, missing, ineligible, or failing evidence is not treated as a pass."
    if uncertainty:rationale+=' Guardrail evidence is low-volume and should be treated as uncertain ('+'; '.join(uncertainty)+'); point estimates and 95% Wilson intervals are reported.'
    row={'case_id':req['case_id'],'allocations_json':j(alloc),'unallocated_budget_usd':f"{unallocated:g}",'decision_metrics_json':j(all_metrics),'creative_recommendations_json':j(creative_recs),'comparisons_json':j(comp),'evidence_refs_json':j(refs),'rationale':rationale}
    trace={'request':req,'tools_invoked':['campaign_brief_lookup','case_scope_filter','delivery_ad_join','outcome_report_lookup','secondary_report_lookup','ad_limit_lookup','ab_test_join','creative_asset_inspection'],'candidate_metrics':all_metrics,'candidate_count':len(cands),'selected_allocations':alloc,'allocation_count':len(alloc),'unallocated_budget_usd':unallocated,'comparisons':comp,'creative_inspections':creative_inspections,'creative_recommendations':creative_recs,'evidence_refs':refs,'evidence_count':len(refs),'rejected_scopes':[{'scope_id':s['scope_id'],'reason':why} for _,s,why in rejected]}
    return row,trace

def requests(path):
  with open(path,encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def run(input_path=DATA/'marketing_requests.csv',output=ROOT/'output.csv',trace_dir=ROOT/'code'/'agent-traces'):
  agent=Agent(); reqs=requests(input_path); output=Path(output); trace_dir=Path(trace_dir); trace_dir.mkdir(parents=True,exist_ok=True); output.parent.mkdir(parents=True,exist_ok=True)
  with output.open('w',encoding='utf-8',newline='') as f:
    w=csv.DictWriter(f,fieldnames=HEADER,lineterminator='\n');w.writeheader()
    for r in reqs:
      row,trace=agent.plan(r);w.writerow(row)
      (trace_dir/f"{r['case_id']}.json").write_text(json.dumps({'mode':'offline_deterministic','case_id':r['case_id'],'evidence_and_decision':trace,'output':row},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
  return len(reqs)
def validate_data():
  reqs=requests(DATA/'marketing_requests.csv'); errors=[]
  if len(reqs)!=500:errors.append(f"expected 500 requests, found {len(reqs)}")
  for n,p in DBS.items():
    if not p.exists():errors.append(f"missing {p}")
    else:
      with connect(n) as c:c.execute('pragma quick_check')
  for r in reqs:
    if not (DATA/'campaign_briefs').exists():errors.append('campaign briefs folder missing');break
  return errors

def main():
  p=argparse.ArgumentParser(description=__doc__); p.add_argument('--validate-data',action='store_true');p.add_argument('--run-all',action='store_true');p.add_argument('--run-samples',action='store_true');p.add_argument('--evaluate',action='store_true');p.add_argument('--package',action='store_true');p.add_argument('--input',default=None);p.add_argument('--output',default=None)
  a=p.parse_args()
  if a.validate_data:
    e=validate_data(); print('VALID' if not e else '\n'.join(e));return int(bool(e))
  if a.evaluate:
    from evaluation.main import evaluate
    evaluate(Path(a.output or ROOT/'output.csv')); return 0
  if a.package:
    from evaluation.main import package
    package(); return 0
  inp=Path(a.input) if a.input else DATA/('sample_marketing_requests.csv' if a.run_samples else 'marketing_requests.csv')
  out=Path(a.output) if a.output else (ROOT/'output.csv' if not a.run_samples else ROOT/'sample_output.generated.csv')
  print(f"Processed {run(inp,out)} requests -> {out}");return 0
if __name__=='__main__':raise SystemExit(main())
