"""Source-client half of isolated original-pipe duplex. Never production release.

Controller stdout is exclusively binary protocol; this module prints no status.
Caller owns server process/waits and must independently verify its final result.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from export_capture_protocol import canonical, read_capture
from export_packet import (
    encode_return,
    protocol_scope,
    read_return,
    require,
    source_hash,
    validate_packet,
)
from preflight_protocol import read_probe, verify_probe_bytes, write_probe

HERE=Path(__file__).resolve().parent
KEYS={'nonce','client_source_hash','run_id','rebuild_id','candidate_image','org_id','project_id','protocol','deadline'}


def _remaining(binding, cap):
    seconds=(datetime.fromisoformat(binding['deadline'])-datetime.now(UTC)).total_seconds()
    require(seconds>1)
    return min(cap,seconds-0.5)


def _file_hash(path):
    digest=hashlib.sha256()
    size=0
    with path.open('rb') as file:
        while chunk:=file.read(65536):
            digest.update(chunk)
            size+=len(chunk)
    return size,digest.hexdigest()


def validate_archives(archives):
    require(type(archives) is list and len(archives)==2)
    validated=[]
    for item in archives:
        require(type(item) is dict and set(item)=={'path','bytes','sha256'})
        path=Path(item['path'])
        require(path.is_file() and not path.is_symlink() and type(item['bytes']) is int and item['bytes']>0)
        require(_file_hash(path)==(item['bytes'],item['sha256']))
        validated.append((path,item['bytes'],item['sha256']))
    return validated


def _stream_archive(writer, item):
    path,size,wanted=item
    digest=hashlib.sha256()
    written=0
    with path.open('rb') as file:
        while chunk:=file.read(65536):
            written+=len(chunk)
            require(written<=size)
            digest.update(chunk)
            writer.write(chunk)
    require(written==size and digest.hexdigest()==wanted)


def make_probe_subprocess(root,binding):
    framed=io.BytesIO()
    write_probe(framed,binding)
    flags=getattr(subprocess,'CREATE_NO_WINDOW',0)
    result=subprocess.run([sys.executable,'-B',str(Path(__file__).resolve()),'--probe',str(root)],
        input=framed.getvalue(),stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,
        timeout=_remaining(binding,30),creationflags=flags,
        env={**os.environ,'QT_QPA_PLATFORM':'offscreen','PYTHONDONTWRITEBYTECODE':'1','PYTHONUTF8':'1'})
    require(result.returncode==0 and len(result.stdout)<=2*1024*1024)
    stream=io.BytesIO(result.stdout)
    raw=read_return(stream,binding)
    require(stream.read(1)==b'')
    verify_probe_bytes(raw,binding)
    return result.stdout


def export_current_packet(root,packet,binding,output):
    """Runs the existing toolbar/Grid harness, not a replacement exporter."""
    root=Path(root)
    output=Path(output)
    output.mkdir(exist_ok=False)
    source=output/'capture.json'
    source.write_bytes(canonical(packet))
    validate_packet(source)
    require(source_hash(root)==binding['client_source_hash'])
    artifacts=output/'native'
    artifacts.mkdir()
    env={**os.environ,'PYTHONPATH':str(root)+os.pathsep+str(HERE),'PYTHONUTF8':'1',
         'PYTHONDONTWRITEBYTECODE':'1','QT_QPA_PLATFORM':'offscreen',
         'COSTFLOW_EXPORT_CHECKOUT':str(root),'COSTFLOW_EXPORT_INPUT':str(source),
         'COSTFLOW_EXPORT_OUTPUT':str(artifacts)}
    command=[sys.executable,'-m','pytest','-q','-p','tests.conftest',str(HERE/'test_live_capture_export.py'),
             '--basetemp='+str(output/'pytest-tmp'),'--junitxml='+str(output/'junit.xml')]
    with (output/'native.stdout.log').open('xb') as stdout,(output/'native.stderr.log').open('xb') as stderr:
        result=subprocess.run(command,cwd=root,env=env,stdout=stdout,stderr=stderr,
            timeout=_remaining(binding,90),creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    require(result.returncode==0 and source_hash(root)==binding['client_source_hash'])
    files=list(artifacts.glob('*.xlsx'))
    require(len(files)==1)
    raw=files[0].read_bytes()
    verified=json.loads((artifacts/'verification.json').read_text(encoding='utf8'))
    require(verified['status']=='passed' and verified['capture_binding']==binding
        and verified['sha256']==hashlib.sha256(raw).hexdigest()
        and verified['input_file_sha256']==hashlib.sha256(source.read_bytes()).hexdigest())
    return raw


def run_client_exchange(server_in, deadline_server_out, *, identity_frame, archives,
                        expected_binding, client_root, output_dir):
    """Identity -> probe -> two TARs -> capture -> NEW XLSX -> EOF.

    expected_binding is owner-selected eight public keys excluding unpredictable
    nonce. identity_frame is private bytes only, never written to evidence files.
    Caller supplies a deadline-enforcing reader AND writer/process supervisor.
    Closing stdin is not evidence the controller accepted the result.
    """
    require(type(identity_frame) is bytes and 0<len(identity_frame)<=16448)
    require(type(expected_binding) is dict and set(expected_binding)==KEYS-{'nonce'})
    expected_scope=protocol_scope(expected_binding['protocol'])
    require(source_hash(client_root)==expected_binding['client_source_hash'])
    prepared=validate_archives(archives)  # All inputs checked before private send.
    try:
        server_in.write(identity_frame)
        server_in.flush()
        binding=read_probe(deadline_server_out)
        require(set(binding)==KEYS and all(binding[k]==v for k,v in expected_binding.items()))
        require(len(binding['nonce'])==64 and all(c in '0123456789abcdef' for c in binding['nonce']))
        server_in.write(make_probe_subprocess(client_root,binding))
        server_in.flush()
        for archive in prepared:
            _stream_archive(server_in,archive)
        server_in.flush()
        packet,packet_hash=read_capture(deadline_server_out,binding)
        require(packet['capture_scope']==expected_scope)
        raw=export_current_packet(client_root,packet,binding,output_dir)
        _remaining(binding,1)
        server_in.write(encode_return(binding,raw))
        server_in.flush()
    except Exception:
        # No automatic retry; controller must treat truncated input as failure.
        try:
            server_in.close()
        except Exception:
            pass
        raise RuntimeError('Isolated client exchange failed; no server acceptance implied') from None
    server_in.close()
    return {'scope':'source_client_sent_not_controller_accepted','packet_sha256':packet_hash,
            'xlsx_sha256':hashlib.sha256(raw).hexdigest(),'binding':binding}


def _probe_main(root):
    sys.path.insert(0,str(Path(root)))
    from preflight_protocol import make_probe
    binary=sys.stdout.buffer
    binding=read_probe(sys.stdin.buffer)
    with contextlib.redirect_stdout(sys.stderr):
        reply=make_probe(root,binding)
    binary.write(reply)
    binary.flush()

if __name__=='__main__':
    if len(sys.argv)!=3 or sys.argv[1]!='--probe':
        raise SystemExit(2)
    _probe_main(sys.argv[2])
