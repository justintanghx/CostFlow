from copy import deepcopy

import pytest

from costflow.services.contract_source_dedup import classify_source_duplicates


def candidate(record='record1', **updates):
    row={'source_identity':('table',record),'project_id':'p975','vendor_id':'v1',
         'scope':['Framing'],'date_utc':'2026-01-01T00:00:00Z','awarded':True,
         'change_order':False,'amount':'100.00','codes':['03-31-0030'],
         'details':[{'project_id':'p975','code':'03-31-0030','amount':'100'}],
         'proposals':[],'eligible':True}
    row.update(updates)
    return row


def test_identical_business_and_financial_data_counts_once_retains_sources():
    rows=[candidate('b'),candidate('a')]
    result=classify_source_duplicates(rows)
    assert [r.state for r in result]==['canonical','duplicate']
    assert sum(r.cost_eligible for r in result)==1
    assert result[1].canonical_source_identity==('table','a')
    assert classify_source_duplicates(list(reversed(rows)))==result


@pytest.mark.parametrize('changes',[
    {'scope':['Windows']},{'project_id':'other'},{'vendor_id':'other'},
    {'date_utc':'2026-01-02T00:00:00Z'},{'awarded':False},{'change_order':True},
])
def test_business_identity_changes_keep_distinct_contracts(changes):
    result=classify_source_duplicates([candidate('a'),candidate('b',**changes)])
    assert all(r.state=='independent' for r in result)


def test_missing_date_not_duplicate_evidence():
    result=classify_source_duplicates([candidate('a',date_utc=None),candidate('b',date_utc=None)])
    assert all(r.state=='independent' for r in result)


def test_conflicting_amounts_not_merged_or_summed():
    other=candidate('b',amount='101',details=[{'project_id':'p975','code':'03-31-0030','amount':'101'}])
    result=classify_source_duplicates([candidate('a'),other])
    assert all(r.state=='conflict' and not r.cost_eligible for r in result)


def test_missing_real_detail_cannot_confirm_duplicate():
    result=classify_source_duplicates([candidate('a',details=[]),candidate('b',details=[])])
    assert all(r.state=='conflict' and r.reason=='financial_evidence_incomplete' for r in result)


def test_conflicting_nonempty_attachment_evidence_requires_review():
    result=classify_source_duplicates([candidate('a',proposals=[{'file_token':'one'}]),
                                      candidate('b',proposals=[{'file_token':'two'}])])
    assert all(r.state=='conflict' and not r.cost_eligible for r in result)


def test_same_source_twice_is_not_two_contracts():
    with pytest.raises(ValueError,match='duplicate_source_identity_in_capture'):
        classify_source_duplicates([candidate(),candidate()])


def test_repeat_batch_and_source_date_update_are_stable():
    rows=[candidate('a'),candidate('b')]
    assert classify_source_duplicates(rows)==classify_source_duplicates(deepcopy(rows))
    changed=candidate('a',date_utc='2026-02-01T00:00:00Z')
    result=classify_source_duplicates([changed])
    assert result[0].source_identity==('table','a')


def test_zero_amount_is_valid_duplicate_evidence():
    rows=[candidate('a',amount='0',details=[{'project_id':'p975','code':'03-31-0030','amount':'0'}]),
          candidate('b',amount='0',details=[{'project_id':'p975','code':'03-31-0030','amount':'0'}])]
    assert [r.state for r in classify_source_duplicates(rows)]==['canonical','duplicate']


def test_different_signed_contract_files_are_not_deduplicated():
    rows = [candidate("a", contract_attachments=[{"file_token": "signedA"}]),
            candidate("b", contract_attachments=[{"file_token": "signedB"}])]
    result = classify_source_duplicates(rows)
    assert all(r.state == "conflict" and r.reason == "different_attachment_sources" for r in result)


def test_attachment_roles_are_not_compared_across_roles():
    rows = [candidate("a", proposals=[{"file_token": "proposal"}]),
            candidate("b", contract_attachments=[{"file_token": "signed"}])]
    assert [r.state for r in classify_source_duplicates(rows)] == ["canonical", "duplicate"]


def test_same_proposal_does_not_hide_signed_file_conflict():
    rows = [candidate(key, proposals=[{"file_token": "same"}],
                      contract_attachments=[{"file_token": key}]) for key in ("a", "b")]
    assert all(r.state == "conflict" for r in classify_source_duplicates(rows))
