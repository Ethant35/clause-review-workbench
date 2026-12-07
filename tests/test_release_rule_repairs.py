"""Policy 1.0.2 cap coverage and the convenience-termination withdrawal. Author: Ethan."""
from pathlib import Path
import json
import yaml
from fastapi.testclient import TestClient
from backend.workbench.engine import analyze, validate_evidence
from backend.workbench.models import Playbook
from backend.workbench.parsing import extract
from backend.workbench.reports import export
from backend.workbench.safety import WITHDRAWN_RULES, review_view
from backend.workbench import store
from backend.workbench.main import app, save_playbook

ROOT=Path(__file__).parents[1]
def policy(): return Playbook.model_validate(yaml.safe_load((ROOT/'playbooks/commercial.yaml').read_text()))

def legacy_policy():
    """A saved 1.0.x-style policy that still lists termination-convenience."""
    data=yaml.safe_load((ROOT/'playbooks/commercial.yaml').read_text())
    data['version']='1.0.1'
    base=next(r for r in data['rules'] if r['id']=='termination-breach')
    data['rules'].append({**base,'id':'termination-convenience','category':'Termination for convenience',
        'presence':['convenience'],'acceptable_all':[['(?:either|each) party'],['30.{0,12}days?.{0,30}notice']],'unacceptable_any':['no right']})
    return Playbook.model_validate(data)

def test_operating_fee_cap_is_located_with_exact_evidence():
    # Adapted wording, not a held-out test or a lawyer-authored risk judgment.
    text="Supplier's liability for damages to Customer for any cause whatsoever, regardless of the form of action, and whether in contract or tort, including negligence, shall be limited to one month's fees and prepaid fees."
    document=extract(text.encode());issues,checks=analyze(document,policy())
    found=[i for i in issues if i['rule_id']=='liability-cap']
    assert found and all(not i['absence'] and validate_evidence(i,document) for i in found)
    assert next(c for c in checks if c['rule_id']=='liability-cap')['outcome']=='NEEDS_REVIEW'

def test_service_limits_do_not_supply_a_cap():
    document=extract(b'Services are limited to one hour per month.')
    issues,_=analyze(document,policy())
    assert next(i for i in issues if i['rule_id']=='liability-cap')['absence']

def test_damages_exclusion_is_located_but_not_treated_as_a_monetary_cap():
    doc=extract(b'In no event shall either party be liable for any indirect, incidental or consequential damages.')
    issues,checks=analyze(doc,policy())
    check=next(c for c in checks if c['rule_id']=='liability-cap')
    issue=next(i for i in issues if i['rule_id']=='liability-cap')
    assert check['outcome']=='NEEDS_REVIEW' and not issue['absence']
    assert 'no monetary liability cap was located' in issue['explanation']
    assert validate_evidence(issue,doc)

def test_damages_exclusion_does_not_block_a_compliant_fee_cap():
    doc=extract(b"Each party's aggregate liability will not exceed the fees paid in the preceding 12 months.\n\nIn no event shall either party be liable for consequential damages.")
    _,checks=analyze(doc,policy())
    assert next(c for c in checks if c['rule_id']=='liability-cap')['outcome']=='COMPLIANT'

def test_cap_with_indemnity_carve_out_is_located():
    doc=extract(b"EXCEPT FOR INDEMNIFICATION OBLIGATIONS, IN NO EVENT SHALL EITHER PARTY'S TOTAL LIABILITY EXCEED THE FEES PAID IN THE PRIOR 12 MONTHS.")
    _,checks=analyze(doc,policy())
    assert next(c for c in checks if c['rule_id']=='liability-cap')['outcome']!='NOT_APPLICABLE'

def test_shipped_policy_no_longer_offers_convenience_termination():
    assert 'termination-convenience' not in {r.id for r in policy().rules}

def test_saved_policy_with_withdrawn_rule_returns_withdrawn_check_and_no_findings():
    doc=extract(b'Either party may terminate this Agreement for convenience on 30 days written notice.\n\nUpon termination for convenience, Customer shall pay all remaining fees for the term.')
    issues,checks=analyze(doc,legacy_policy())
    check=next(c for c in checks if c['rule_id']=='termination-convenience')
    assert check['outcome']=='WITHDRAWN' and check['properties']['withdrawn']
    assert not any(i['rule_id']=='termination-convenience' for i in issues)
    assert not any(l['kind']=='termination-cost' for i in issues for l in i.get('interactions',[]))

def test_commercial_review_view_and_exports_state_the_unchecked_category():
    doc=extract(b'Governing law is Delaware.')
    pol=policy();issues,checks=analyze(doc,pol)
    review={'id':'r','document_id':'d','playbook_name':pol.name,'playbook_snapshot':pol.model_dump(),'issues':issues,'checks':checks,
            'ai_status':'not requested','review_revision':7,'extraction_revision':6}
    view=review_view(review)
    assert 'Not checked: Termination for convenience' in view['unsupported_notice']
    for fmt in ('markdown','json'):
        body,_,_=export(review,{'id':'d','name':'x.txt','sha256':'0'*64,'format':'txt'},fmt)
        assert b'Not checked: Termination for convenience' in body
    nda=Playbook.model_validate(yaml.safe_load((ROOT/'playbooks/nda.yaml').read_text()))
    assert review_view({**review,'playbook_name':nda.name,'playbook_snapshot':nda.model_dump()})['unsupported_notice'] is None

def test_corrected_policy_is_added_without_rewriting_saved_policy(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DATA',tmp_path);monkeypatch.setattr(store,'RETENTION_DAYS',0)
    store.initialize();old=yaml.safe_load((ROOT/'playbooks/commercial.yaml').read_text());old['version']='1.0.0';old['name']='Existing reviewer policy'
    save_playbook('commercial',yaml.safe_dump(old))
    original=json.dumps(store.get('playbooks','commercial'),sort_keys=True)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        assert json.dumps(client.get('/api/playbooks/commercial').json(),sort_keys=True)==original
        latest=policy().version
        assert client.get(f'/api/playbooks/commercial-{latest}').json()['version']==latest
        assert client.get('/api/health').json()['withdrawn_rules'][0]['id']=='termination-convenience'
