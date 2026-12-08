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
    {'awarded':False},
])
def test_business_identity_changes_keep_distinct_contracts(changes):
    result=classify_source_duplicates([candidate('a'),candidate('b',**changes)])
    assert all(r.state=='independent' for r in result)


def test_date_and_change_checkbox_do_not_duplicate_the_same_obligation():
    result=classify_source_duplicates([candidate('a',date_utc=None),candidate('b',change_order=True)])
    assert [r.state for r in result] == ['canonical', 'duplicate']


def test_different_totals_are_independent_contracts():
    other=candidate('b',amount='101',details=[{'project_id':'p975','code':'03-31-0030','amount':'101'}])
    result=classify_source_duplicates([candidate('a'),other])
    assert all(r.state=='independent' and r.cost_eligible for r in result)


def test_missing_real_detail_cannot_confirm_duplicate():
    result=classify_source_duplicates([candidate('a',details=[]),candidate('b',details=[])])
    assert all(r.state=='conflict' and r.reason=='financial_evidence_incomplete' for r in result)


def test_incomplete_duplicate_keeps_complete_contract_counted_once():
    rows = [candidate("a", details=[], eligible=False), candidate("b")]
    duplicate, canonical = classify_source_duplicates(rows)
    assert duplicate.canonical_source_identity == canonical.source_identity
    assert canonical.cost_eligible and not duplicate.cost_eligible


def test_distinct_proposal_files_do_not_cancel_the_obligation():
    result=classify_source_duplicates([candidate('a',proposals=[{'file_token':'one'}]),
                                      candidate('b',proposals=[{'file_token':'two'}])])
    assert [r.state for r in result] == ['canonical', 'duplicate']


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


def test_signed_files_do_not_change_business_key():
    rows = [candidate("a", contract_attachments=[{"file_token": "signedA"}]),
            candidate("b", contract_attachments=[{"file_token": "signedB"}])]
    result = classify_source_duplicates(rows)
    assert [r.state for r in result] == ["canonical", "duplicate"]


def test_attachment_roles_are_not_compared_across_roles():
    rows = [candidate("a", proposals=[{"file_token": "proposal"}]),
            candidate("b", contract_attachments=[{"file_token": "signed"}])]
    assert [r.state for r in classify_source_duplicates(rows)] == ["canonical", "duplicate"]


def test_multiple_attachment_roles_preserve_one_cost():
    rows = [candidate(key, proposals=[{"file_token": "same"}],
                      contract_attachments=[{"file_token": key}]) for key in ("a", "b")]
    assert sum(r.cost_eligible for r in classify_source_duplicates(rows)) == 1


def test_same_accounting_parent_deduplicates_within_each_physical_lot_unit():
    rows = [candidate(key, source_site_parts=[part]) for key, part in (
        ("a", "lot 4 unit 1"), ("b", "lot 4 unit 2"), ("c", "lot 4 unit 2"),
    )]
    assert [(item.state, item.cost_eligible) for item in classify_source_duplicates(rows)] == [
        ("independent", True), ("canonical", True), ("duplicate", False)]
