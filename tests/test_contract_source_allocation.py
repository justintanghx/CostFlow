from dataclasses import replace

import pytest

from costflow.services.contract_source_allocation import (
    ContractDetail,
    FlowDetail,
    SourceContract,
    allocate_original_flow,
    allocate_source_detail,
    assess_contract,
    money_minor,
)

CODES = frozenset({'03-31-0030', '03-32-0030', '08-50-0030', '32-90-0030'})


def contract(identity='c1', codes=('03-31-0030',), amounts=(10000,), *, project='p975', supplier='v1'):
    return SourceContract(identity, 'table1', 'record-' + identity, supplier, sum(amounts),
                          True, (project,), codes,
                          tuple(ContractDetail(identity + '-' + str(i), project, code, amount,
                                               'fields.details[' + str(i) + ']')
                                for i, (code, amount) in enumerate(zip(codes, amounts, strict=True))), True)


def allowed(*contracts):
    return tuple(assess_contract(c, CODES) for c in contracts)


def flow(code='', amount=10000, **kwargs):
    return FlowDetail('source-row-1', 'p975', 'v1', amount, code, **kwargs)


@pytest.mark.parametrize('value, expected', [('0', 0), (0, 0), ('27426.21', 2742621), ('-0.01', -1), ('1.005', 101)])
def test_money_minor(value, expected):
    assert money_minor(value) == expected


@pytest.mark.parametrize('value', [None, '', True, 'bad', 'NaN', 'Infinity'])
def test_money_does_not_invent_zero(value):
    with pytest.raises(ValueError):
        money_minor(value)


@pytest.mark.parametrize('code', ['', '08-50-0030', '03-32-0030'])
def test_only_contract_single_code_aligns_empty_or_wrong_code(code):
    result = allocate_source_detail(flow(code), allowed(contract()))
    assert [(r.contract_id, r.code, r.amount_minor) for r in result] == [('c1', '03-31-0030', 10000)]
    assert not result[0].assumed_average


def test_matching_requires_same_project_and_exact_supplier():
    for c in [contract(project='pOther'), contract(supplier='v10'), contract(supplier='')]:
        result = allocate_source_detail(flow(), allowed(c))
        assert result[0].contract_id == ''
        assert result[0].amount_minor == 10000


def test_explicit_original_amount_relations_are_preserved():
    c = contract(codes=('03-31-0030', '08-50-0030'), amounts=(2697069, 45552))
    details = (FlowDetail('row1', 'p975', 'v1', 2697069, '03-31-0030'),
               FlowDetail('row2', 'p975', 'v1', 45552, '08-50-0030'))
    result = allocate_original_flow(2742621, details, allowed(c))
    assert [r.amount_minor for r in result] == [2697069, 45552]
    assert len(result) == 2
    assert all(not r.assumed_average for r in result)


def test_first_level_unique_code():
    c = contract(codes=('03-31-0030', '32-90-0030'), amounts=(5000, 5000))
    result = allocate_source_detail(flow('03-32-0030'), allowed(c))
    assert len(result) == 1 and result[0].code == '03-31-0030'
    assert result[0].basis == 'first_level_cost_code'


def test_contracts_share_equally_before_internal_codes():
    one = contract('one', ('03-31-0030', '08-50-0030'), (10000, 10000))
    two = contract('two', ('32-90-0030',), (10000,))
    result = allocate_source_detail(flow(amount=100000), allowed(one, two))
    assert [(r.contract_id, r.amount_minor) for r in result] == [('one', 25000), ('one', 25000), ('two', 50000)]
    assert all(r.assumed_average for r in result)


def test_same_code_multiple_contracts_not_first_contract():
    result = allocate_source_detail(flow('03-31-0030'), allowed(contract('one'), contract('two')))
    assert len(result) == 2
    assert [r.amount_minor for r in result] == [5000, 5000]


def test_original_reference_narrows_remaining_candidates():
    result = allocate_source_detail(flow('03-31-0030', source_contract_reference=('table1', 'record-two')),
                                    allowed(contract('one'), contract('two')))
    assert len(result) == 1 and result[0].contract_id == 'two'
    assert result[0].basis == 'original_contract_reference'


def test_conflicting_source_reference_not_arbitrarily_averaged():
    result = allocate_source_detail(flow(source_contract_reference=('table1', 'missing')), allowed(contract()))
    assert result[0].contract_id == '' and result[0].basis == 'source_reference_conflict'


@pytest.mark.parametrize('amount', [1, 101, -1, -101, 0, 1000001])
def test_minor_unit_remainder_stable_and_amount_not_capped(amount):
    cs = allowed(contract('a'), contract('b'), contract('c'))
    forward = allocate_source_detail(flow(amount=amount), cs)
    reverse = allocate_source_detail(flow(amount=amount), tuple(reversed(cs)))
    assert forward == reverse
    assert sum(r.amount_minor for r in forward) == amount


@pytest.mark.parametrize('mutation, reason', [
    ({'total_minor': None}, 'contract_total_missing_or_invalid'),
    ({'total_minor': 10001}, 'contract_detail_total_mismatch'),
    ({'awarded': False}, 'not_awarded'),
    ({'awarded': 'false'}, 'not_awarded'),
    ({'details_complete': False}, 'source_detail_structure_incomplete'),
    ({'projects': ('p975', 'missing')}, 'source_projects_not_fully_allocated'),
    ({'codes': ('03-31-0030', '32-90-0030')}, 'source_codes_not_fully_allocated'),
])
def test_incomplete_contract_retained_but_excluded(mutation, reason):
    c = replace(contract(), **mutation)
    assessment = assess_contract(c, CODES)
    assert not assessment.eligible and reason in assessment.reasons
    assert assessment.contract == c
    assert allocate_source_detail(flow(), (assessment,))[0].contract_id == ''


def test_missing_detail_amount_never_equal_split_to_make_contract_valid():
    c = contract(codes=('03-31-0030', '08-50-0030'), amounts=(5000, 5000))
    c = replace(c, details=(c.details[0], replace(c.details[1], amount_minor=None)))
    assert 'detail_amount_missing_or_invalid' in assess_contract(c, CODES).reasons


def test_multi_project_validate_global_then_allocate_local():
    c = contract()
    c = replace(c, projects=('p975', 'pOther'), total_minor=20000,
                details=c.details + (ContractDetail('other', 'pOther', '03-31-0030', 10000, 'rows[1]'),))
    details = (FlowDetail('row1', 'p975', 'v1', 1234), FlowDetail('row2', 'pOther', 'v1', 2345))
    result = allocate_original_flow(3579, details, allowed(c))
    assert [(r.project_id, r.amount_minor) for r in result] == [('p975', 1234), ('pOther', 2345)]
    assert all(r.contract_id == 'c1' for r in result)


def test_duplicate_same_code_details_do_not_bias_equal_allocation():
    c = contract(codes=('03-31-0030', '03-31-0030', '08-50-0030'), amounts=(2500, 2500, 5000))
    result = allocate_source_detail(flow(), allowed(c))
    assert [r.amount_minor for r in result] == [5000, 5000]
    assert len(result[0].contract_line_ids) == 2


def test_source_amount_mismatch_fails_before_allocation():
    with pytest.raises(ValueError, match='original_flow_detail_total_mismatch'):
        allocate_original_flow(10000, (flow(amount=9000),), allowed(contract()))


def test_duplicate_original_detail_identity_rejected():
    with pytest.raises(ValueError, match='duplicate_flow_source_item_identity'):
        allocate_original_flow(20000, (flow(), flow()), allowed(contract()))


def test_duplicate_provider_identity_cannot_change_average_weights():
    one = contract('one')
    duplicate = replace(one, contract_id='duplicate')
    with pytest.raises(ValueError, match='duplicate_candidate_source_or_contract_identity'):
        allocate_source_detail(flow(), allowed(one, duplicate, contract('two')))


def test_completeness_is_boolean_evidence_not_truthy_text():
    c = replace(contract(), details_complete='false')
    assert 'source_detail_structure_incomplete' in assess_contract(c, CODES).reasons


def test_missing_project_is_not_a_successful_publishable_flow():
    item = replace(flow(), project_id='')
    assert allocate_source_detail(item, allowed(contract()))[0].basis == 'source_project_unresolved'
    with pytest.raises(ValueError, match='original_flow_project_unresolved'):
        allocate_original_flow(10000, (item,), allowed(contract()))


def test_missing_supplier_retains_missing_state_and_independent_amount():
    item = replace(flow(), supplier_key='')
    result = allocate_original_flow(10000, (item,), allowed(contract()))
    assert result[0].basis == 'source_supplier_unresolved'
    assert result[0].contract_id == '' and result[0].amount_minor == 10000


def test_explicit_reference_conflict_with_code_requires_review():
    one = contract('one')
    two = contract('two', ('08-50-0030',), (10000,))
    item = flow('03-31-0030', source_contract_reference=('table1', 'record-two'))
    assert allocate_source_detail(item, allowed(one, two))[0].basis == 'source_reference_conflict'


def test_original_work_description_chooses_contract_without_row_order():
    one = replace(contract('one'), scope='Framing')
    two = replace(contract('two'), scope='Windows')
    result = allocate_source_detail(flow(work_description='  framing  '), allowed(two, one))
    assert len(result) == 1 and result[0].contract_id == 'one'
    assert result[0].basis == 'original_work_description'


def test_internal_code_rounding_and_source_order_are_stable():
    c=contract(codes=('08-50-0030', '03-31-0030'), amounts=(5000,5000))
    a=replace(flow(amount=1), source_item_id='a')
    b=replace(flow(amount=3), source_item_id='b')
    forward=allocate_original_flow(4, (a,b), allowed(c))
    reverse=allocate_original_flow(4, (b,a), allowed(c))
    assert forward == reverse
    assert [(r.source_item_id,r.amount_minor) for r in forward] == [('a',1),('a',0),('b',2),('b',1)]


def test_original_work_scope_inside_invoice_text_precedes_averaging():
    framing=replace(contract('framing'),scope='Framing')
    window=replace(contract('window',('08-50-0030',)),scope='Window')
    result=allocate_source_detail(flow(work_description='Vendor name\nFraming Works\nRetention\nInvoice Amount: $100.00'),allowed(framing,window))
    assert [(row.contract_id,row.amount_minor) for row in result]==[('framing',10000)]
    assert result[0].basis=='original_work_description' and not result[0].assumed_average


def test_work_scope_does_not_match_another_word_substring():
    paint=replace(contract('paint'),scope='Paint')
    window=replace(contract('window',('08-50-0030',)),scope='Window')
    result=allocate_source_detail(flow(work_description='Painting works'),allowed(paint,window))
    assert len(result)==2 and all(row.assumed_average for row in result)


def test_multiple_explicit_scopes_do_not_choose_first_contract():
    framing=replace(contract('framing'),scope='Framing')
    window=replace(contract('window',('08-50-0030',)),scope='Window')
    result=allocate_source_detail(flow(work_description='Framing and Window works'),allowed(framing,window))
    assert len(result)==2 and [row.amount_minor for row in result]==[5000,5000]


def test_negated_scope_does_not_create_false_original_work_match():
    framing=replace(contract('framing'),scope='Framing')
    window=replace(contract('window',('08-50-0030',)),scope='Window')
    result=allocate_source_detail(flow(work_description='Framing is not included'),allowed(framing,window))
    assert len(result)==2 and all(row.assumed_average for row in result)


# Minimized original invoice descriptions; identities are not allocation rules.
SCOPE_CONFLICT_CASES = (
    (4288000, 4498000, "Foundation", "Foundation works\nFIRST DRAW- EXCAVATION AND REMOVAL OF SPOILS FROM SITE\nPROGRESS PAYMENT- FORMING AND REBAR INSTALLED\nContract Amount: $52,560.00\nInvoice Amount: $42,880.00\nInvoice Number: 2341\nPercentage: 81.58%", "source_contract_amount_conflict"),
    (3586000, 4498000, "Foundation", "Foundation works\nFINAL- COMPLETION OF FOUNDATION, PIERS, PORCH AND GARAGE. STRIPPED\nAND CLEAN\nEXTRA- RAISED FOOTING PIER CHANGE ORDER\nInvoice Amount: $35,860.00\nInvoice Number: 2352", "source_contract_change_order_conflict"),
    (2778000, 5216000, "Foundation", "Foundation works\nFIRST DRAW\n-HARDSCAPE DRIVEWAY STARTED\n EXCAVATION AND ROCK PLACED\nCHANGE ORDER\nContract Amount: $875,000.00\nChange Order: $1,780.00\nInvoice Amount: $27,780.00\nInvoice Number: 2369\nPercentage: 2.97%", "source_contract_change_order_conflict"),
    (80775, 4600000, "Roofing", "Roofing Works\nChange Order: Downspout Damage Repair\nContract Amount: $807.75\nInvoice Amount: $807.75\nInvoice Number: 25-2724-003", "source_contract_change_order_conflict"),
)


@pytest.mark.parametrize("amount,total,scope,work,reason", SCOPE_CONFLICT_CASES)
def test_original_scope_conflicts_do_not_become_base_contract_coverage(amount, total, scope, work, reason):
    candidate = replace(contract(amounts=(total,)), scope=scope)
    item = flow("03-31-0030", amount=amount, work_description=work)
    result = allocate_source_detail(item, allowed(candidate))
    assert len(result) == 1 and result[0].basis == reason
    assert not result[0].contract_id and not result[0].contract_line_ids
    assert result[0].amount_minor == amount and result[0].code == item.code
    assert not result[0].assumed_average


def test_declared_amount_checks_whole_contract_not_one_line_or_flow_amount():
    candidate = replace(contract(codes=("03-31-0030", "08-50-0030"), amounts=(10000, 20000)), scope="Foundation")
    result = allocate_source_detail(flow("03-31-0030", amount=99999,
        work_description="Foundation Works\nContract Amount: $300.00\nInvoice Amount: $999.99"), allowed(candidate))
    assert result[0].contract_id == "c1" and result[0].amount_minor == 99999
    assert result[0].basis == "original_work_description"


def test_declared_amount_does_not_pick_between_same_scope_contracts():
    candidates = allowed(contract("one", amounts=(10000,)), contract("two", amounts=(20000,)))
    result = allocate_source_detail(flow("03-31-0030", work_description="Contract Amount: $100.00"), candidates)
    assert len(result) == 1 and result[0].basis == "source_contract_amount_conflict"
    assert not result[0].contract_id


@pytest.mark.parametrize("work", ["Roofing Works", "Roofing Works\nContract Amount: unknown",
    "Roofing Works\nContract Amount: " + "9" * 100,
    "Roofing Works\nContract Amount: $46,000.00\nInvoice Amount: $4,600.00\nPercentage: 100%",
    "Roofing Works\nContract Amount: $46,000.00\nInvoice Amount: $41,400.00\nPercentage: 90%",
    "Roofing Works\nNo Change Order", "Roofing Works\nChange Order not included",
    "Roofing Works\nChange Order: None", "Roofing Works\nChange Orders: excluded"])
def test_valid_base_work_and_unknown_totals_are_not_invented_conflicts(work):
    candidate = replace(contract(amounts=(4600000,)), scope="Roofing")
    result = allocate_source_detail(flow(work_description=work), allowed(candidate))
    assert result[0].contract_id == "c1"


def test_real_change_order_flag_is_required_not_a_scope_name_or_truthy_text():
    item = flow(work_description="Roofing Change Order\nContract Amount: $100.00")
    candidate = replace(contract(), scope="Roofing", change_order=True)
    assert allocate_source_detail(item, allowed(candidate))[0].contract_id == "c1"
    for flag in (False, None, "true"):
        result = allocate_source_detail(item, allowed(replace(candidate, change_order=flag)))
        assert not result[0].contract_id
        assert result[0].basis == "source_contract_change_order_conflict"


def test_explicit_source_reference_cannot_erase_a_conflicting_invoice():
    item = flow(work_description="Contract Amount: $200.00", source_contract_reference=("table1", "record-c1"))
    assert allocate_source_detail(item, allowed(contract()))[0].basis == "source_contract_amount_conflict"


@pytest.mark.parametrize("declared", ("188,915.01", "188,914.99"))
def test_unique_original_scope_allows_one_cent_total_rounding_only(declared):
    candidate = replace(contract(amounts=(18891500,)), scope="Framing")
    item = flow(work_description=f"Framing Works\nContract Amount: ${declared}")
    result = allocate_source_detail(item, allowed(candidate))
    assert result[0].contract_id == "c1"
    assert result[0].amount_minor == item.amount_minor
    assert not result[0].assumed_average


@pytest.mark.parametrize("work", (
    "Contract Amount: $188,915.01",
    "Framing is not included\nContract Amount: $188,915.01",
    "Framing Works\nContract Amount: $188,915.02",
    "Framing Works\nContract Amount: $179,804.64",
    "Windows Works\nContract Amount: $9,110.37",
))
def test_one_cent_rule_cannot_infer_scope_components_or_larger_tolerance(work):
    candidate = replace(contract(amounts=(18891500,)), scope="Framing")
    result = allocate_source_detail(flow(work_description=work), allowed(candidate))
    assert result[0].basis == "source_contract_amount_conflict"
    assert not result[0].contract_id


def test_one_cent_rule_cannot_select_between_same_scope_agreements():
    candidates = allowed(
        replace(contract("one", amounts=(18891500,)), scope="Framing"),
        replace(contract("two", amounts=(18891501,)), scope="Framing"),
    )
    result = allocate_source_detail(flow(work_description=
        "Framing Works\nContract Amount: $188,915.01"), candidates)
    assert result[0].basis == "source_contract_amount_conflict"
    assert not result[0].contract_id


@pytest.mark.parametrize("total,declared", ((0, "0.01"), (1, "0.00"), (-100, "-0.99")))
def test_one_cent_rule_does_not_convert_zero_or_credit_amounts(total, declared):
    candidate = replace(contract(amounts=(total,)), scope="Framing")
    result = allocate_source_detail(flow(work_description=
        f"Framing Works\nContract Amount: ${declared}"), allowed(candidate))
    assert result[0].basis == "source_contract_amount_conflict"
    assert not result[0].contract_id
