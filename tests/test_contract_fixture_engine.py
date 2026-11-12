"""Fixed Engine read parser/config tests, no pipe or Docker calls."""
import json

import pytest

from scripts.contract_fixture_engine import (
    ENGINE_ID,
    ENGINE_REQUEST,
    LocalDocker,
    parse_engine_response,
)


def response(body):
    return (b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: '
            +str(len(body)).encode()+b'\r\n\r\n'+body)


def test_exact_readonly_request_and_response():
    assert len(ENGINE_REQUEST)==99
    assert ENGINE_REQUEST.startswith(b'GET /v1.56/info HTTP/1.1\r\n')
    assert parse_engine_response(response(json.dumps({'ID':ENGINE_ID}).encode()))==ENGINE_ID


@pytest.mark.parametrize('body',[b'{"ID":"a","ID":"b"}',b'{"ID":NaN}',b'{"ID":"bad id"}',b'[]'])
def test_bad_engine_identity_json_rejected(body):
    with pytest.raises(RuntimeError):
        parse_engine_response(response(body))


def test_trailing_bytes_rejected():
    with pytest.raises(RuntimeError):
        parse_engine_response(response(b'{"ID":"a"}')+b'not another response')


def test_private_config_does_not_inherit_context_or_proxy(tmp_path,monkeypatch):
    monkeypatch.setenv('DOCKER_HOST','tcp://untrusted')
    monkeypatch.setenv('DOCKER_CONTEXT','untrusted')
    monkeypatch.setenv('HTTP_PROXY','http://untrusted')
    cli=LocalDocker(tmp_path)
    assert not {'DOCKER_HOST','DOCKER_CONTEXT','HTTP_PROXY'} & set(cli.env)
    assert cli.args('inspect','fixed')[3:5]==['--host','npipe:////./pipe/dockerDesktopLinuxEngine']
    assert json.loads((cli.config/'config.json').read_bytes())['auths']=={}
    LocalDocker(tmp_path)  # Worker validates the same owner-created config.
    (cli.config/'config.json').write_text('{"credsStore":"untrusted"}')
    with pytest.raises(RuntimeError):
        LocalDocker(tmp_path)
