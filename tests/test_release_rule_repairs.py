"""Bounded regression controls from the exposed CUAD diagnostic. Author: Ethan."""
from pathlib import Path
import json
import yaml
from fastapi.testclient import TestClient
from backend.workbench.engine import analyze, validate_evidence
from backend.workbench.models import Playbook
from backend.workbench.parsing import extract
from backend.workbench import store
from backend.workbench.main import app, save_playbook

ROOT=Path(__file__).parents[1]
def policy(): return Playbook.model_validate(yaml.safe_load((ROOT/'playbooks/commercial.yaml').read_text()))

def test_operating_fee_cap_and_without_cause_right_are_located_with_exact_evidence():
    # Adapted wording, not a held-out test or a lawyer-authored risk judgment.
    text="Supplier's liability for damages to Customer for any cause whatsoever, regardless of the form of action, and whether in contract or tort, including negligence, shall be limited to one month's fees and prepaid fees.\nEither party may terminate this Agreement without cause at any time effective upon thirty (30) days' written notice."
    document=extract(text.encode());issues,checks=analyze(document,policy())
    for rid in ['liability-cap']:
        found=[i for i in issues if i['rule_id']==rid]
        assert found and all(not i['absence'] and validate_evidence(i,document) for i in found)
        assert next(c for c in checks if c['rule_id']==rid)['outcome']=='NEEDS_REVIEW'
    # This sentence expressly meets the configured mutual 30-day condition.
    # A configured match creates no issue; it is not a legal-approval judgment.
    assert next(c for c in checks if c['rule_id']=='termination-convenience')['outcome']=='COMPLIANT'
    assert not any(i['rule_id']=='termination-convenience' for i in issues)

def test_service_limits_and_cause_only_termination_do_not_supply_the_missing_rules():
    document=extract(b'Services are limited to one hour per month.\nEither party may terminate for material breach after thirty days to cure.')
    issues,_=analyze(document,policy())
    assert all(next(i for i in issues if i['rule_id']==rid)['absence'] for rid in ['liability-cap','termination-convenience'])

def test_no_cause_negation_is_not_an_acceptable_termination_right():
    doc=extract(b'Neither party may terminate without cause. Either party must give 30 days notice of breach.')
    issues,checks=analyze(doc,policy())
    assert next(c for c in checks if c['rule_id']=='termination-convenience')['outcome']=='NEEDS_REVIEW'
    assert next(i for i in issues if i['rule_id']=='termination-convenience')['confidence']=='NEEDS_REVIEW'

def test_corrected_policy_is_added_without_rewriting_saved_policy(tmp_path,monkeypatch):
    monkeypatch.setattr(store,'DATA',tmp_path);monkeypatch.setattr(store,'RETENTION_DAYS',0)
    store.initialize();old=yaml.safe_load((ROOT/'playbooks/commercial.yaml').read_text());old['version']='1.0.0';old['name']='Existing reviewer policy'
    save_playbook('commercial',yaml.safe_dump(old))
    original=json.dumps(store.get('playbooks','commercial'),sort_keys=True)
    with TestClient(app,base_url='http://127.0.0.1') as client:
        assert json.dumps(client.get('/api/playbooks/commercial').json(),sort_keys=True)==original
        latest=policy().version
        assert client.get(f'/api/playbooks/commercial-{latest}').json()['version']==latest


def test_headings_and_breach_notice_cannot_supply_a_convenience_right():
    doc=extract(b'Headings are for convenience only. Either party may terminate for material breach on 30 days notice.')
    issues,checks=analyze(doc,policy())
    # Policy 1.0.2: neither sentence is a no-cause right, so none is located.
    assert next(c for c in checks if c['rule_id']=='termination-convenience')['outcome']!='COMPLIANT'
    assert next(i for i in issues if i['rule_id']=='termination-convenience')['absence']


def test_plain_notice_rights_are_located_and_triggered_rights_are_not():
    # Policy 1.0.2 wording forms, adapted from CUAD development-split examples.
    from backend.workbench.safety import convenience_right
    for text in ['Either party may terminate this Agreement at any time with 30 days written notice.',
                 'This Agreement may also be terminated by either party upon ninety (90) days written notice.',
                 'The Company may in its discretion and at its option terminate this Agreement upon five days prior written notice.',
                 'This Agreement may be terminated (a) by the written agreement of the Parties or (b) by either Party upon 5 days written notice.',
                 'Either Party may terminate this agreement for non-cause with a sixty (60) day written notice.']:
        assert convenience_right(text), text
    for text in ['Either party may terminate this Agreement upon 30 days written notice if the other party materially breaches.',
                 'If the Supplier fails to deliver, Customer may terminate this Agreement upon 10 days notice.',
                 'Either party may terminate this Agreement upon a change of control of the other party on 30 days notice.',
                 'This Agreement may be terminated by mutual written consent of the parties.',
                 'In the event this Agreement is terminated for any reason, Supplier shall return all materials.']:
        assert not convenience_right(text), text


def test_damages_exclusion_is_located_but_not_treated_as_a_monetary_cap():
    doc=extract(b'In no event shall either party be liable for any indirect, incidental or consequential damages.')
    issues,checks=analyze(doc,policy())
    check=next(c for c in checks if c['rule_id']=='liability-cap')
    issue=next(i for i in issues if i['rule_id']=='liability-cap')
    assert check['outcome']=='NEEDS_REVIEW' and not issue['absence']
    assert 'no monetary liability cap was located' in issue['explanation']
    assert validate_evidence(issue,doc)


def test_cap_with_indemnity_carve_out_is_located():
    doc=extract(b"EXCEPT FOR INDEMNIFICATION OBLIGATIONS, IN NO EVENT SHALL EITHER PARTY'S TOTAL LIABILITY EXCEED THE FEES PAID IN THE PRIOR 12 MONTHS.")
    _,checks=analyze(doc,policy())
    assert next(c for c in checks if c['rule_id']=='liability-cap')['outcome']!='NOT_APPLICABLE'
