from dataclasses import replace

import pytest

from costflow.services.contract_manual_migration import (
    ContractLineIdentity,
    ContractReferenceIdentity,
    manual_allocation_protection,
    plan_manual_reference,
)


def old_contract():
    return ContractReferenceIdentity('old', ('tenant','table','record'), ('p975',), 'v1',
                                     'Framing', '2026-01-01', True, False,
                                     (ContractLineIdentity('old-line','p975','03-31-0030',('row1',)),))


def replacement():
    old=old_contract()
    return replace(old, contract_id='new', lines=(replace(old.lines[0],line_id='new-line'),),eligible=True)


def test_source_and_line_ids_migrate_without_changing_original_choice():
    original={'contract_id':'old','allocation_line_id':'old-line','manual':True,'amount':'20.01'}
    plan=plan_manual_reference(original,old_contract(),(replacement(),),old_line_id='old-line')
    assert plan.status=='migrated'
    assert (plan.new_contract_id,plan.new_line_id)==('new','new-line')
    assert plan.original_choice==original and plan.original_choice is not original
    assert plan.effective_for_deduplication


@pytest.mark.parametrize('candidates',[(),(replacement(),replace(replacement(),contract_id='new2'))])
def test_missing_or_ambiguous_source_preserves_snapshot(candidates):
    original={'contract_id':'old','manual':True}
    plan=plan_manual_reference(original,old_contract(),candidates,old_line_id='old-line')
    assert plan.status=='pending_restore' and plan.original_choice==original
    assert plan.new_contract_id=='' and not plan.effective_for_deduplication


def test_known_source_does_not_fallback_to_similar_other_source():
    other=replace(replacement(),source_identity=('tenant','table','other'))
    assert plan_manual_reference({},old_contract(),(other,)).status=='pending_restore'


def test_business_fallback_requires_complete_unique_identity():
    old=replace(old_contract(),source_identity=())
    plan=plan_manual_reference({},old,(replacement(),))
    assert plan.status=='migrated' and plan.basis=='unique_complete_business_identity'
    assert plan_manual_reference({},replace(old,signed_date=''),(replacement(),)).status=='pending_restore'


def test_change_order_not_merged_into_base_contract():
    old=replace(old_contract(),source_identity=())
    assert plan_manual_reference({},old,(replace(replacement(),change_order=True),)).status=='pending_restore'


def test_different_scope_not_a_duplicate():
    old=replace(old_contract(),source_identity=())
    assert plan_manual_reference({},old,(replace(replacement(),scope='Windows'),)).status=='pending_restore'


def test_manual_clear_remains_clear_without_reassignment():
    plan=plan_manual_reference({'attributed_contract':''},None,(replacement(),),explicit_clear=True)
    assert plan.status=='manual_clear' and plan.new_contract_id==''
    assert not plan.effective_for_deduplication


def test_same_source_changed_code_does_not_overwrite_manual_decision():
    target=replace(replacement(),lines=(replace(replacement().lines[0],code='08-50-0030'),))
    plan=plan_manual_reference({'recognized_cost_code':'03-31-0030'},old_contract(),(target,),
                               old_line_id='old-line',manual_code='03-31-0030')
    assert plan.status=='pending_restore' and plan.basis=='allocation_line_identity_changed'
    assert plan.original_choice['recognized_cost_code']=='03-31-0030'


def test_invalid_rebuilt_contract_reference_not_effective_dedup():
    plan=plan_manual_reference({},old_contract(),(replace(replacement(),eligible=False),),old_line_id='old-line')
    assert plan.status=='migrated' and not plan.effective_for_deduplication


def test_missing_old_contract_keeps_selection():
    plan=plan_manual_reference({'contract_id':'old'},None,())
    assert plan.status=='pending_restore' and plan.old_contract_id=='old'


def test_manual_code_clear_cannot_become_effective_contract_match():
    plan=plan_manual_reference({'recognized_cost_code':''},old_contract(),(replacement(),),
                               old_line_id='old-line',manual_code='')
    assert plan.status=='pending_restore' and not plan.effective_for_deduplication


@pytest.mark.parametrize('overrides',[
    {'recognized_cost_code':''}, {'attributed_contract':''}, {'attributed_contract':'line1'},
])
def test_presence_of_empty_manual_fields_locks_attribution(overrides):
    protection=manual_allocation_protection({'leaf_overrides_json':overrides})
    assert protection.attribution_locked
    assert not protection.amount_locked
    assert 'recognized_project_id' not in protection.protected_fields


def test_user_code_state_protects_clear_without_freezing_other_fields():
    p=manual_allocation_protection({'recognized_cost_code_state':'user','recognized_cost_code':'',
                                    'leaf_overrides_json':{'__amount_origin_v1':'auto'},'is_user_modified':1})
    assert p.attribution_locked and not p.amount_locked and not p.legacy_amount_unknown
    assert p.protected_fields==frozenset({'recognized_cost_code'})


def test_manual_amount_and_other_independent_fields_remain_separate():
    p=manual_allocation_protection({'leaf_overrides_json':{'__amount_origin_v1':'manual','note':'memo'}})
    assert p.amount_locked and not p.attribution_locked
    assert p.protected_fields==frozenset({'note'})


def test_legacy_modified_nonempty_not_misidentified_as_explicit_manual_field():
    p=manual_allocation_protection({'is_user_modified':1,'recognized_cost_code':'03-31-0030'})
    assert p.legacy_amount_unknown and not p.attribution_locked
    assert p.protected_fields==frozenset()


def test_active_contract_override_protects_empty_choice():
    p=manual_allocation_protection({},contract_override={'is_deleted':0,'contract_ids_json':'[]'})
    assert p.attribution_locked


def test_deleted_contract_override_does_not_create_a_new_lock():
    p=manual_allocation_protection({},contract_override={'is_deleted':1,'contract_ids_json':'[]'})
    assert not p.attribution_locked


def test_omitted_line_argument_reads_retained_choice_metadata():
    plan=plan_manual_reference({'raw_json':{'allocation_line_id':'old-line'}},old_contract(),(replacement(),))
    assert plan.status=='migrated' and plan.new_line_id=='new-line'


def test_manual_clear_is_derived_from_choice_not_optional_flag():
    plan=plan_manual_reference({'attributed_contract':''},old_contract(),(replacement(),))
    assert plan.status=='manual_clear' and not plan.effective_for_deduplication


def test_conflicting_line_metadata_never_silently_dropped():
    plan=plan_manual_reference({'allocation_line_id':'different-line'},old_contract(),(replacement(),),old_line_id='old-line')
    assert plan.status=='pending_restore' and not plan.effective_for_deduplication


@pytest.mark.parametrize('target',[
    replace(replacement(),contract_id=''),
    replace(replacement(),lines=(replace(replacement().lines[0],line_id=''),)),
])
def test_missing_replacement_identity_is_not_effective(target):
    plan=plan_manual_reference({'allocation_line_id':'old-line'},old_contract(),(target,))
    assert plan.status=='pending_restore' and not plan.effective_for_deduplication


@pytest.mark.parametrize('target',[
    replace(replacement(),eligible=False), replace(replacement(),eligible='false'),
    replace(replacement(),awarded=False),
])
def test_only_explicitly_eligible_awarded_target_deduplicates(target):
    plan=plan_manual_reference({'allocation_line_id':'old-line'},old_contract(),(target,))
    assert not plan.effective_for_deduplication


def test_duplicate_target_line_id_cannot_point_to_another_code():
    target=replace(replacement(),lines=(replacement().lines[0],
                   replace(replacement().lines[0],code='08-50-0030',source_identity=('other',))))
    plan=plan_manual_reference({'allocation_line_id':'old-line'},old_contract(),(target,))
    assert plan.status=='pending_restore' and plan.basis=='replacement_line_identity_duplicated'


def test_manual_code_clear_is_extracted_from_current_override():
    choice={'leaf_overrides_json':{'recognized_cost_code':'','attributed_contract':'old-line'}}
    plan=plan_manual_reference(choice,old_contract(),(replacement(),))
    assert plan.status=='pending_restore' and not plan.effective_for_deduplication


def test_contract_ids_json_cannot_silently_drop_a_second_manual_choice():
    plan=plan_manual_reference({'contract_ids_json':'["old", "old2"]'},old_contract(),(replacement(),))
    assert plan.status=='pending_restore' and not plan.effective_for_deduplication


def test_empty_contract_list_is_a_manual_clear():
    plan=plan_manual_reference({'contract_ids_json':'[]'},old_contract(),(replacement(),))
    assert plan.status=='manual_clear' and not plan.effective_for_deduplication


@pytest.mark.parametrize('choice',[
    {'contract_id':'different'},
    {'contract_id':'different','contract_ids_json':'["old"]'},
])
def test_top_level_contract_choice_must_match_old_identity(choice):
    plan=plan_manual_reference(choice,old_contract(),(replacement(),))
    assert plan.status=='pending_restore' and plan.basis=='manual_contract_metadata_conflicts'


@pytest.mark.parametrize('choice',[
    {'allocation_line_id':''}, {'raw_json':{'allocation_line_id':''}},
])
def test_retained_empty_line_is_clear_even_without_other_metadata(choice):
    plan=plan_manual_reference(choice,old_contract(),(replacement(),))
    assert plan.status=='manual_clear' and not plan.effective_for_deduplication
    conflict=plan_manual_reference(choice,old_contract(),(replacement(),),old_line_id='old-line')
    assert conflict.status=='pending_restore'
