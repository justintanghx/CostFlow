import json
from uuid import uuid4

from business_api.linked_supplier import ONBOARDING, PAYMENT, SPEED, _approved_name, supplier_links


def test_speed_vendor_link_requires_exact_control_and_single_target():
    code = str(uuid4())
    control = {"id": "widget17688752080430001", "name": "Link approved vendor info",
               "type": "connect", "value": [code.upper()]}
    source = {"approval_code": SPEED, "form": json.dumps([control])}
    assert supplier_links(source) == (code,)
    assert not supplier_links({**source, "approval_code": ONBOARDING})
    assert not supplier_links({**source, "approval_code": PAYMENT})
    assert supplier_links({"approval_code": PAYMENT, "form": [
        {**control, "id": "widget17678306027200001", "name": "Approved Vendor Info"}]}) == (code,)
    for value in ([code, str(uuid4())], ["invalid"], [], code):
        assert not supplier_links({**source, "form": [{**control, "value": value}]})
    assert not supplier_links({**source, "form": [control, control]})


def test_onboarding_requires_approved_vendor_name():
    control = {"id": "widget17554183069430001", "name": "Vendor Name",
               "type": "input", "value": "Supplier LLC"}
    source = {"approval_code": ONBOARDING, "status": "APPROVED", "form": [control]}
    assert _approved_name(source) == "Supplier LLC"
    assert not _approved_name({**source, "status": "PENDING"})
    assert not _approved_name({**source, "reverted": True})
    assert not _approved_name({**source, "form": [control, control]})
    assert not _approved_name({**source, "form": [{**control, "name": "Applicant"}]})
