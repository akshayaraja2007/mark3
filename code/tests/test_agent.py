import csv,json,sys
from pathlib import Path
import sqlite3
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
import media_inspection

def test_input_and_database_integrity():
    assert main.validate_data()==[]
    assert len(main.requests(main.DATA/'marketing_requests.csv'))==500

def test_report_tables_and_scope_join():
    a=main.Agent()
    assert a.ads and a.scopes and a.deliveries and a.outcomes and a.secondary
    assert all(d['ad_id'] in a.ads for d in a.deliveries)
    assert all(d['scope_id'] in {s['scope_id'] for s in a.scopes} for d in a.deliveries)

def test_pending_is_not_confirmed_and_zero_guard():
    # Metric division is guarded in the production agent; zero and unknown remain distinct.
    assert main.num('0')==0
    a=main.Agent(); r=next(r for r in main.requests(main.DATA/'sample_marketing_requests.csv') if r['case_id']=='case_01')
    out,_=a.plan(r); parsed=json.loads(out['decision_metrics_json'])
    assert all(x['primary']['value'] is None or x['primary']['value']>=0 for x in parsed)
    assert any(x['secondary']['status']=='pending' for x in parsed)

def test_scope_ineligibility_blocks_allocation():
    a=main.Agent(); req=next(r for r in main.requests(main.DATA/'sample_marketing_requests.csv') if r['case_id']=='case_02')
    row,_=a.plan(req); allocations=json.loads(row['allocations_json'])
    assert all(next(s for s in a.scopes if s['scope_id']==x['scope']['scope_id'])['eligible'] for x in allocations)

def test_output_schema_and_budget_conservation(tmp_path):
    n=main.run(main.DATA/'sample_marketing_requests.csv',tmp_path/'out.csv',tmp_path/'trace')
    assert n==37
    with (tmp_path/'out.csv').open(encoding='utf-8',newline='') as f:
        rd=csv.DictReader(f); rows=list(rd)
    assert rd.fieldnames==main.HEADER
    assert len(rows)==37 and len({x['case_id'] for x in rows})==37
    for r in rows:
        for k in main.HEADER:
            if k.endswith('_json'): assert isinstance(json.loads(r[k]),list)

def test_signed_ad_specific_value_terms_are_both_parsed():
    req=next(r for r in main.requests(main.DATA/'marketing_requests.csv') if r['case_id']=='case_36')
    values=main.unit_contributions(req)
    assert values['ad_09']==22
    assert values['ad_11']==25

def test_missing_denominator_is_not_zero_rate():
    assert main.wilson95(0,0) is None
    assert main.wilson95(None,10) is None
    assert main.wilson95(0,10)[0]==0
    assert main.wilson95(0,10)[1]>0

def test_funded_allocations_obey_combined_scope_caps():
    scopes={s['scope_id']:s for s in main.Agent().scopes}
    with (main.ROOT/'output.csv').open(encoding='utf-8',newline='') as f:
        rows=list(csv.DictReader(f))
    for row in rows:
        used={}
        for item in json.loads(row['allocations_json']):
            sid=item['scope']['scope_id']; used[sid]=used.get(sid,0)+float(item['allocation_usd'])
        for sid,amount in used.items():
            cap=scopes[sid]['max_spend_usd']
            assert cap is None or amount<=float(cap)+.01,(row['case_id'],sid,amount,cap)

def test_media_inspection_reports_real_asset_and_observation():
    result=media_inspection.inspect_catalog_asset('media/bose/coastal-sport-open-earbuds-2400310990780695.jpg')
    assert result['exists'] and result['kind']=='image'
    assert result['width']>0 and result['height']>0
    assert 'open-ear earbuds' in result['manual_observation']['observation']

def test_video_container_timing_metadata_is_read_from_asset():
    info=media_inspection.mp4_video_info(media_inspection.DATA/'media/att/bring-your-phone-video-1001434886017838.mp4')
    assert info['duration_seconds']==12.0
    assert info['fps_estimate']==30.0
    assert 'MP4' in info['metadata_status']

def test_full_output_uses_exact_ids_and_valid_json():
    expected={r['case_id'] for r in main.requests(main.DATA/'marketing_requests.csv')}
    with (main.ROOT/'output.csv').open(encoding='utf-8',newline='') as f:
        reader=csv.DictReader(f); rows=list(reader)
    assert reader.fieldnames==main.HEADER
    ids=[r['case_id'] for r in rows]
    assert len(ids)==500 and len(set(ids))==500 and set(ids)==expected
    for row in rows:
        for field in main.HEADER:
            if field.endswith('_json'): assert isinstance(json.loads(row[field]),list)

