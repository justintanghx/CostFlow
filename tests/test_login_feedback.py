import json
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QLineEdit, QPushButton

from costflow.services.business_api_client import BusinessApiClient, BusinessApiError
from costflow.views.cloud_login_dialog import LoginForm
from costflow.workers.cloud_session import CloudSessionLoginWorker


@pytest.mark.parametrize("http_status,code", [(401, "login_rejected"), (429, "login_temporarily_locked")])
def test_server_login_counts_reach_worker_without_changing_failure_signal(qapp, http_status, code):
    status = {"failure_count": 2, "remaining_attempts": 0, "retry_after_seconds": 60}
    api = BusinessApiClient(base_url="https://login.invalid", token_provider=lambda: "")
    with pytest.raises(BusinessApiError) as caught:
        api._handle(http_status, json.dumps({"code": code, "login_status": status}))
    error = caught.value

    def login(*args, **kwargs):
        raise error

    worker = CloudSessionLoginWorker(SimpleNamespace(login_and_establish_session=login), "user", "sample",
                                    remember=False, remember_password=False)
    failed = []
    worker.failed.connect(lambda reason, diagnostic: failed.append(reason))
    worker.run()
    assert failed == [code]
    assert worker.login_status == status
    assert worker._password == ""


def test_password_visibility_and_server_countdown(qapp, monkeypatch, request):
    from costflow.services.i18n import current_language, set_language

    previous_language = current_language()
    request.addfinalizer(lambda: set_language(previous_language))

    from costflow.views import cloud_login_dialog as module

    now = [100.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    client = SimpleNamespace(is_configured=True, remembered_user=lambda: None, remembered_password=lambda: None)
    form = LoginForm(client)
    form.update_panel.login_allowed = True
    button = form.findChild(QPushButton, "password_visibility")
    assert form.edt_password.echoMode() == QLineEdit.EchoMode.Password
    button.click()
    assert form.edt_password.echoMode() == QLineEdit.EchoMode.Normal
    button.click()
    assert form.edt_password.echoMode() == QLineEdit.EchoMode.Password
    worker = SimpleNamespace(login_status={"failure_count": 5, "remaining_attempts": 0, "retry_after_seconds": 60})
    form._login_worker = worker
    form._login_failed(worker, "login_temporarily_locked", "")
    assert "5" in form.lbl_error.text() and "60" in form.lbl_error.text()
    assert not form.btn_login.isEnabled()
    now[0] = 160.0
    form._refresh_login_failure()
    assert not form._login_retry_timer.isActive()
    assert form.btn_login.isEnabled()
    form._login_worker = None
    form.close()
