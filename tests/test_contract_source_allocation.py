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


def test_explicit_expense_requires_contract_coverage_and_never_crosses_trades():
    item = flow("03-31-0010", selected_code=True)
    unmatched, = allocate_source_detail(item, allowed(contract(codes=("08-50-0030",))))
    assert not unmatched.contract_id and unmatched.code == item.code
    parent = assess_contract(contract(codes=("03-00-0000",)), CODES | {"03-00-0000"})
    covered, = allocate_source_detail(item, (parent,))
    assert (covered.contract_id, covered.code, item.code) == ("c1", "03-00-0000", "03-31-0010")
    original = replace(item, original_code_description="Retired labor")
    assert not allocate_source_detail(original, (parent,))[0].contract_id


def test_priced_milestones_never_use_unrelated_contract_balances():
    from costflow.services.source_flow_details import _priced_milestones

    item = flow(amount=15000000, work_description=(
        "6- After roof install $50,000.00\n10- After floor & tiles installation $50,000.00\n"
        "13- After exterior finish $50,000.00\nInvoice Amount: $150,000.00"))
    parts = _priced_milestones(item)
    roofing = replace(contract("r"), scope="Roofing")
    pool = allowed(roofing, replace(contract("t"), scope="Tiles"), replace(contract("s"), scope="Stucco"))
    result = allocate_original_flow(item.amount_minor, parts, pool)
    assert len({r.source_item_id for r in result}) == 3
    assert [(r.contract_id, r.amount_minor) for r in result] == [("r", 5000000), ("", 5000000), ("", 5000000)]
    assert all(r.basis == "source_contract_source_item_review" for r in result[1:])
    assert not allocate_source_detail(parts[0], allowed(roofing, replace(contract("r2"), scope="Roofing")))[0].contract_id
    assert len(_priced_milestones(replace(item, amount_minor=item.amount_minor+1))) == 1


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


def test_contract_codes_fill_in_order_and_keep_overpayment():
    one = contract('one', ('03-31-0030', '08-50-0030'), (10000, 10000))
    two = contract('two', ('32-90-0030',), (10000,))
    result = allocate_source_detail(flow(amount=100000), allowed(one, two))
    assert [(r.contract_id, r.amount_minor) for r in result] == [('one', 10000), ('one', 10000), ('two', 80000)]
    assert all(r.basis.startswith("remaining_contract_amount:") for r in result)


def test_same_code_multiple_contracts_not_first_contract():
    result = allocate_source_detail(flow('03-31-0030'), allowed(contract('one'), contract('two')),
                                    covered={('p975','one','03-31-0030'):4000})
    assert len(result) == 2
    assert [r.amount_minor for r in result] == [6000, 4000]


def test_original_reference_narrows_remaining_candidates():
    result = allocate_source_detail(flow('03-31-0030', source_contract_reference=('table1', 'record-two')),
                                    allowed(contract('one'), contract('two')))
    assert len(result) == 1 and result[0].contract_id == 'two'
    assert result[0].basis == 'original_contract_reference'


def test_explicit_sibling_reserves_capacity_before_unresolved_sibling():
    one = contract('one', amounts=(10000,))
    two = contract('two', amounts=(10000,))
    explicit = replace(flow(amount=8000, source_contract_reference=('table1', 'record-one')), source_item_id='z')
    other = replace(flow(amount=7000), source_item_id='a')
    covered = {('p975','one','03-31-0030'):1000}
    results = allocate_original_flow(15000, (other,explicit), allowed(two,one), covered=covered)
    assert [(r.source_item_id,r.contract_id,r.amount_minor) for r in results] == [
        ('a','one',1000), ('a','two',6000), ('z','one',8000)]
    assert covered == {('p975','one','03-31-0030'):1000}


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


def test_missing_project_keeps_one_independent_charge():
    item = replace(flow(), project_id='')
    assert allocate_source_detail(item, allowed(contract()))[0].basis == 'source_project_unresolved'
    row, = allocate_original_flow(10000, (item,), allowed(contract()))
    assert (row.project_id, row.contract_id, row.amount_minor) == ("", "", 10000)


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
    assert [(r.source_item_id,r.amount_minor) for r in forward] == [('a',1),('b',3)]
    assert {r.code for r in forward} == {'03-31-0030'}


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
    assert [(r.contract_id,r.amount_minor,r.basis) for r in result] == [
        ("paint",10000,"remaining_contract_amount:same_project_supplier_candidates")]


def test_multiple_explicit_scopes_do_not_choose_first_contract():
    framing=replace(contract('framing'),scope='Framing')
    window=replace(contract('window',('08-50-0030',)),scope='Window')
    result=allocate_source_detail(flow(work_description='Framing and Window works'),allowed(framing,window))
    assert [(r.contract_id,r.amount_minor,r.basis) for r in result] == [
        ("framing",10000,"remaining_contract_amount:original_work_description")]


def test_negated_scope_does_not_create_false_original_work_match():
    framing=replace(contract('framing'),scope='Framing')
    window=replace(contract('window',('08-50-0030',)),scope='Window')
    result=allocate_source_detail(flow(work_description='Framing is not included'),allowed(framing,window))
    assert [(r.contract_id,r.amount_minor,r.basis) for r in result] == [
        ("framing",10000,"remaining_contract_amount:same_project_supplier_candidates")]


# Minimized original invoice descriptions; identities are not allocation rules.
SCOPE_CONFLICT_CASES = (
    (4288000, 4498000, "Foundation", "Foundation works\nFIRST DRAW- EXCAVATION AND REMOVAL OF SPOILS FROM SITE\nPROGRESS PAYMENT- FORMING AND REBAR INSTALLED\nContract Amount: $52,560.00\nInvoice Amount: $42,880.00\nInvoice Number: 2341\nPercentage: 81.58%", ""),
    (3586000, 4498000, "Foundation", "Foundation works\nFINAL- COMPLETION OF FOUNDATION, PIERS, PORCH AND GARAGE. STRIPPED\nAND CLEAN\nEXTRA- RAISED FOOTING PIER CHANGE ORDER\nInvoice Amount: $35,860.00\nInvoice Number: 2352", ""),
    (2778000, 5216000, "Foundation", "Foundation works\nFIRST DRAW\n-HARDSCAPE DRIVEWAY STARTED\n EXCAVATION AND ROCK PLACED\nCHANGE ORDER\nContract Amount: $875,000.00\nChange Order: $1,780.00\nInvoice Amount: $27,780.00\nInvoice Number: 2369\nPercentage: 2.97%", ""),
    (80775, 4600000, "Roofing", "Roofing Works\nChange Order: Downspout Damage Repair\nContract Amount: $807.75\nInvoice Amount: $807.75\nInvoice Number: 25-2724-003", ""),
)


@pytest.mark.parametrize("amount,total,scope,work,reason", SCOPE_CONFLICT_CASES)
def test_invoice_totals_and_generic_change_mentions_do_not_veto_attribution(amount, total, scope, work, reason):
    candidate = replace(contract(amounts=(total,)), scope=scope)
    item = flow("03-31-0030", amount=amount, work_description=work)
    result = allocate_source_detail(item, allowed(candidate))
    assert len(result) == 1 and result[0].contract_id == "c1"
    assert result[0].contract_line_ids
    assert result[0].amount_minor == amount and result[0].code == item.code
    assert not result[0].assumed_average


def test_declared_amount_checks_whole_contract_not_one_line_or_flow_amount():
    candidate = replace(contract(codes=("03-31-0030", "08-50-0030"), amounts=(10000, 20000)), scope="Foundation")
    result = allocate_source_detail(flow("03-31-0030", amount=99999,
        work_description="Foundation Works\nContract Amount: $300.00\nInvoice Amount: $999.99"), allowed(candidate))
    assert result[0].contract_id == "c1" and result[0].amount_minor == 99999
    assert result[0].basis == "original_work_description"


def test_unclassified_progress_invoice_does_not_consume_an_unrelated_trade_balance():
    framing = replace(contract("framing"), scope="Framing")
    painting = replace(contract("painting", ("08-50-0030",)), scope="Painting")
    candidates = allowed(framing, painting)
    text = "Start of trenching work\nInvoice Amount: $100.00"
    result = allocate_source_detail(flow(work_description=text), candidates)
    assert [(r.code, r.contract_id, r.amount_minor, r.basis) for r in result] == [
        ("", "", 10000, "source_contract_source_item_review")]
    matched = allocate_source_detail(flow(work_description="Framing\nInvoice Amount: $100.00"), candidates)
    assert len(matched) == 1 and matched[0].contract_id == "framing"


def test_same_accounting_project_keeps_separate_unit_invoices_on_their_own_agreements():
    from costflow.services.contract_source_allocation import billing_part

    one, two = allowed(contract("one", amounts=(4000,)), contract("two", amounts=(20000,)))
    pool = (replace(one, billing_part=billing_part("Unit 01 | final Prices", scope=True)),
            replace(two, billing_part=billing_part("Unit 2", scope=True)))
    work = flow("03-31-0030", work_description="Progress payment - Unit 2")
    rows = allocate_source_detail(work, pool)
    assert [(r.contract_id, r.amount_minor) for r in rows] == [("two", 10000)]
    conflict = allocate_source_detail(replace(work, work_description="Progress payment Unit 3"), pool)
    assert not conflict[0].contract_id and conflict[0].basis == "source_contract_source_item_review"
    assert not billing_part("Unit 1-4")
    assert not billing_part("Lot 1, 2 and 3")
    assert billing_part("Lot 4 Unit 02") != billing_part("Lot 6 Unit 02")


def test_declared_amount_does_not_pick_between_same_scope_contracts():
    candidates = allowed(contract("one", amounts=(10000,)), contract("two", amounts=(20000,)))
    result = allocate_source_detail(flow("03-31-0030", work_description="Contract Amount: $100.00"), candidates)
    assert [(r.contract_id,r.amount_minor,r.basis) for r in result] == [
        ("one",10000,"remaining_contract_amount:exact_cost_code")]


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


def test_generic_change_order_does_not_require_a_special_contract_flag():
    item = flow(work_description="Roofing Change Order\nContract Amount: $100.00")
    candidate = replace(contract(), scope="Roofing", change_order=True)
    assert allocate_source_detail(item, allowed(candidate))[0].contract_id == "c1"
    for flag in (False, None, "true"):
        result = allocate_source_detail(item, allowed(replace(candidate, change_order=flag)))
        assert result[0].contract_id == "c1"


def test_explicit_source_reference_is_not_vetoed_by_invoice_total():
    item = flow(work_description="Contract Amount: $200.00", source_contract_reference=("table1", "record-c1"))
    assert allocate_source_detail(item, allowed(contract()))[0].contract_id == "c1"


@pytest.mark.parametrize("declared", ("188,915.01", "188,914.99"))
def test_unique_original_scope_accepts_one_cent_total_rounding(declared):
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
def test_declared_total_and_component_differences_do_not_veto_unique_contract(work):
    candidate = replace(contract(amounts=(18891500,)), scope="Framing")
    result = allocate_source_detail(flow(work_description=work), allowed(candidate))
    assert result[0].contract_id == "c1"


def test_declared_total_does_not_select_between_same_scope_agreements():
    candidates = allowed(
        replace(contract("one", amounts=(18891500,)), scope="Framing"),
        replace(contract("two", amounts=(18891501,)), scope="Framing"),
    )
    result = allocate_source_detail(flow(work_description=
        "Framing Works\nContract Amount: $188,915.01"), candidates)
    assert [row.contract_id for row in result] == ["one"]
    assert sum(row.amount_minor for row in result) == 10000


@pytest.mark.parametrize("total,declared", ((0, "0.01"), (1, "0.00"), (-100, "-0.99")))
def test_declared_total_does_not_veto_zero_or_credit_contracts(total, declared):
    candidate = replace(contract(amounts=(total,)), scope="Framing")
    result = allocate_source_detail(flow(work_description=
        f"Framing Works\nContract Amount: ${declared}"), allowed(candidate))
    assert result[0].contract_id == "c1"


def test_separately_priced_change_only_reviews_its_own_item():
    base = replace(contract(amounts=(18891500,)), scope="Framing")
    change = flow(work_description="Change Order 1012\nCO Contract Amount: $10,514.29", amount=1051429)
    assert allocate_source_detail(change, allowed(base))[0].basis == "source_contract_change_order_conflict"
    referenced_base = replace(change, source_contract_reference=(base.source_table, base.source_record_id))
    assert allocate_source_detail(referenced_base, allowed(base))[0].basis == "source_contract_change_order_conflict"
    # An independently represented amount need not carry a special boolean flag.
    independent = replace(contract('change', amounts=(1051429,)), scope="Change Order 1012")
    result = allocate_source_detail(change, allowed(base, independent))
    assert result[0].contract_id == "change" and result[0].amount_minor == 1051429
    referenced_change = replace(change, source_contract_reference=(independent.source_table, independent.source_record_id))
    assert allocate_source_detail(referenced_change, allowed(base, independent))[0].contract_id == "change"
    details = (replace(flow(amount=18891501), source_item_id="base"), change)
    rows = allocate_original_flow(19942930, details, allowed(base))
    assert [(r.contract_id, r.amount_minor) for r in rows] == [("c1",18891501),("",1051429)]


def test_s0014_mixed_stucco_payment_keeps_base_attribution():
    # Captured request202511170143: this $8,500 mention did not establish that
    # the entire $30,000 invoice was an independent change-order payment.
    code = "07-24-0000"
    base = replace(contract(codes=(code,), amounts=(6000000,), project="S0014", supplier="VEN-0234"), scope="Stucco")
    item = FlowDetail("speed_lark:5769291929615361912:original-total", "S0014", "VEN-0234", 3000000, code,
        "Top One Construction\n2 Lowery Dr, Atherton\nStucco Works\nContract Amount: $60,000.00\n"
        "Change Order: $8,500.00 (Extra trim around windows and doors)\nInvoice Amount: $30,000.00\n"
        "Invoice Number: 326\nPercentage: 100%\nStucco Works")
    rows = allocate_source_detail(item, (assess_contract(base, frozenset({code})),))
    assert len(rows) == 1 and rows[0].contract_id == base.contract_id
    assert rows[0].code == code and rows[0].amount_minor == 3000000
    assert rows[0].basis == "original_work_description"


@pytest.mark.parametrize("amount", [500, 1000, 1500])
@pytest.mark.parametrize("scope", ["selected", "other_code", "other_project"])
def test_included_change_uses_only_selected_real_detail_scope(scope, amount):
    base = contract(codes=("03-31-0030", "08-50-0030"), amounts=(10000, 1000))
    if scope == "other_project":
        base = replace(base, projects=("p975", "other"),
            details=(base.details[0], replace(base.details[1], project_id="other")))
    code = "03-31-0030" if scope == "other_code" else "08-50-0030"
    item = flow(code, amount=amount, work_description="CO Contract Amount: $10.00")
    result = allocate_source_detail(item, allowed(base))
    assert result[0].amount_minor == amount
    if scope == "selected":
        assert result[0].contract_id == base.contract_id
        assert result[0].contract_line_ids == (base.details[1].line_id,)
    else:
        assert not result[0].contract_id
        assert result[0].basis == "source_contract_change_order_conflict"
    assert base.total_minor == 11000 and sum(line.amount_minor for line in base.details) == 11000


@pytest.mark.parametrize("amount", [500, 1000, 1500])
@pytest.mark.parametrize("heading", ["Change Order 1012", "CO #1013", "Change Order: Extra trim",
    "Roofing Change Order 1012", "Stucco Works - Change Order",
    "Roofing Change Order 1012: repair covered patio", "Change Order 1012: includes extra framing"])
def test_explicit_change_heading_stays_local_despite_base_summary(amount, heading):
    work = f"{heading}\nContract Amount: $100.00\nCO Contract Amount: $10.00"
    row = allocate_source_detail(flow("03-31-0030", amount=amount, work_description=work), allowed(contract()))[0]
    assert not row.contract_id and row.amount_minor == amount
    assert row.basis == "source_contract_change_order_conflict"


def test_complete_three_item_relation_does_not_erase_two_base_items():
    work = "Framing\nContract Amount: $280.00\nCO Contract Amount: $8.50\nInvoice Amount: $999.00"
    components = (("base-one", 1000), ("base-two", 17500), ("co", 850))
    candidate = contract(amounts=(28000,))
    rows = [allocate_source_detail(FlowDetail(item, "p975", "v1", amount, "03-31-0030", work,
        invoice_components=components, invoice_relation_state="bound"), allowed(candidate))[0]
        for item, amount in components]
    assert [row.contract_id for row in rows] == [candidate.contract_id, candidate.contract_id, ""]
    assert [row.amount_minor for row in rows] == [1000, 17500, 850]


@pytest.mark.parametrize("caption", ["CO: None", "Change Orders excluded", "Historical Roofing Change Order 1012",
    "Roofing CO already included", "Roofing Works include a change order", "base includes CO",
    "CO is covered by base contract"])
def test_background_change_mentions_do_not_identify_current_item(caption):
    item = flow("03-31-0030", amount=4000,
        work_description=f"{caption}\nContract Amount: $100.00\nCO Contract Amount: $10.00")
    row = allocate_source_detail(item, allowed(contract()))[0]
    assert row.contract_id == "c1" and row.amount_minor == 4000
