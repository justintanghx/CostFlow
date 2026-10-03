"""Offline checks of owner intake; synthetic DER contains no key or certificate."""
from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "scripts/owner/Submit-CostFlowSigningHandoff.ps1"


def der(tag, raw):
    n = len(raw)
    length = bytes([n]) if n < 128 else bytes([128 + (n.bit_length() + 7) // 8]) + n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + length + raw


def seq(*nodes):
    return der(48, b"".join(nodes))


def oid(value):
    return der(6, bytes.fromhex(value))


def integer(value):
    return der(2, bytes([value]))


def pfx(*, prf="2A864886F70D0209", cipher="60864801650304012A", bag="2A864886F70D010C0A0102", keys=1, attributes=False, encrypted_certificates=False):
    algorithm = seq(oid("2A864886F70D01050D"), seq(
        seq(oid("2A864886F70D01050C"), seq(der(4, b"synthetic-salt"), integer(10), seq(oid(prf), der(5, b"")))),
        seq(oid(cipher), der(4, b"I" * 16))))
    encrypted = seq(algorithm, der(4, b"C" * 32))
    key = seq(oid(bag), der(160, encrypted), *([der(49, seq(oid("2A03"), der(49, der(4, b"public-property"))))] if attributes else []))
    contents = [seq(oid("2A864886F70D010701"), der(160, der(4, seq(*([key] * keys)))))]
    if encrypted_certificates:
        contents.append(seq(oid("2A864886F70D010706"), der(160, seq(integer(0), seq(oid("2A864886F70D010701"), algorithm, der(128, b"C" * 32))))))
    auth = seq(oid("2A864886F70D010701"), der(160, der(4, seq(*contents))))
    mac = seq(seq(seq(oid("608648016503040201"), der(5, b"")), der(4, b"M" * 32)), der(4, b"mac-salt"), integer(10))
    return seq(integer(3), auth, mac)


def run_pwsh(script, tmp_path):
    pwsh = os.environ.get("COSTFLOW_TEST_PWSH") or shutil.which("pwsh")
    if not pwsh:
        pytest.skip("PowerShell is needed to compile the actual public intake parser")
    path = tmp_path / "offline.ps1"
    path.write_text(script)
    env = os.environ.copy()
    for name in ("COSTFLOW_SIGNING_LEAF_PFX_B64", "COSTFLOW_SIGNING_LEAF_PFX_PASSWORD", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(name, None)
    for name, child in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        env[name] = str(tmp_path / child)
    result = subprocess.run([pwsh, "-NoLogo", "-NoProfile", "-NonInteractive", "-File", str(path)],
                            capture_output=True, text=True, timeout=40, env=env, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_actual_parser_accepts_export_shape_and_refuses_plain_or_weaker_keys(tmp_path):
    text = HELPER.read_text()
    source = text.split("$formatSource = @'", 1)[1].split("'@", 1)[0]
    values = {"aes_leaf": pfx(), "extended_properties": pfx(attributes=True),
              "encrypted_certificates": pfx(encrypted_certificates=True),
              "sha1_prf": pfx(prf="2A864886F70D0207"),
              "aes128": pfx(cipher="608648016503040102"),
              "plaintext_key_bag": pfx(bag="2A864886F70D010C0A0101"),
              "missing_key": pfx(keys=0), "duplicate_keys": pfx(keys=2),
              "trailing_bytes": pfx() + b"trailing", "truncated": pfx()[:-1],
              "indefinite_BER": b"\x30\x80\x00\x00", "oversized": b"x" * 36865}
    encoded = json.dumps({name: base64.b64encode(raw).decode() for name, raw in values.items()})
    script = "$ErrorActionPreference='Stop'\nAdd-Type -TypeDefinition @'\n" + source + "\n'@\n"
    script += "$vectors = '" + encoded + "' | ConvertFrom-Json\n$result=@{}\n"
    script += "foreach($p in $vectors.PSObject.Properties){try{$result[$p.Name]=[CostFlow.OwnerHandoff.PfxFormat]::Check([Convert]::FromBase64String($p.Value))}catch{$result[$p.Name]=$false}}\n$result | ConvertTo-Json -Compress"
    result = run_pwsh(script, tmp_path)
    assert result == {name: name in {"aes_leaf", "extended_properties", "encrypted_certificates"} for name in values}


def test_actual_script_ast_is_valid_and_default_does_not_submit(tmp_path):
    path = str(HELPER).replace("'", "''")
    result = run_pwsh(f"$tokens=$null;$errors=$null;[void][Management.Automation.Language.Parser]::ParseFile('{path}',[ref]$tokens,[ref]$errors);@{{errors=@($errors).Count}}|ConvertTo-Json -Compress", tmp_path)
    assert result["errors"] == 0
    text = HELPER.read_text()
    assert "[string]$Mode = 'Check'" in text
    assert "C:\\CostFlowSigningCerts\\costflow-cloud-signing-new.pfx" in text
    assert "code-signing.pfx" not in text
    assert "Export-PfxCertificate" not in text and "Import-PfxCertificate" not in text
    assert "--body" not in text and "Set-Clipboard" not in text and "WriteAll" not in text
    assert "$base64Length -gt 49152" in text and "$item.Length -gt 36864" in text
    assert "PRIVATE_OWNER_DESTINATION_REQUIRED" in text and "SECRET_NAMES_NOT_READY_NO_OVERWRITE" in text
    assert "REVIEWED_CONSUMER_REF_CHANGED" in text and "REVIEWED_CUSTODY_RECORD_CHANGED" in text
    assert "'StoreDisabled'" in text and "DISABLED_BOOTSTRAP_BYTES_CHANGED" in text
    assert text.count("Assert-DisabledOwnerBootstrap") == 3  # definition plus before/after storage checks


def test_storage_guard_checks_inert_inventory_without_active_consumer(tmp_path):
    # Exercise the real decision function with public synthetic metadata. SHA
    # computation itself is standard SHA256; no actual GitHub or private input.
    path = str(HELPER).replace("'", "''")
    script = f"$source=[IO.File]::ReadAllText('{path}');$ast=[Management.Automation.Language.Parser]::ParseInput($source,[ref]$null,[ref]$null)\n"
    script += "$function=$ast.Find({param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Assert-DisabledOwnerBootstrap'},$true);. ([scriptblock]::Create($function.Extent.Text))\n"
    script += r'''
$destination='justintanghx/CostFlow-Signing'
$fixturePins=@{
 '.gitattributes'=@(177,'e3e1a5b95bb024014f821acb85dcb17e9c56ccd3fa7421ca57c05eb39b4b74a7')
 '.github/workflows/cloud-signing-prepared.yml'=@(1453,'cc18372d4474944fd08500fc245868d5f26ab7679c9d6ff53054f1423b1e9695')
 'README.md'=@(2627,'28d3051142cadc4f12754cac80819016a669b7e9b94eceaa41b85ca419224053')
 'scripts/cloud_signing_approval.json'=@(2539,'d958958e314292cd61551ea38ded3a3a9363268109e32f8dbfabfb006d07fa99')
 'scripts/cloud_signing_policy.json'=@(1792,'99d5cbb9c9dc19cde58fb6f0e9c5d388ddd0560dcd711e8d4eb13f9fe5fe754b')
}
function Hash-OwnerBytes([byte[]]$Bytes){if($mode -eq 'changed_bytes'){return ('0'*64)};return $script:expectedHash}
function Invoke-OwnerGh([string[]]$Arguments){
 $uri=$Arguments[1]
 if($uri -match 'git/ref') {if($mode -eq 'changed_ref'){return ('0'*40)};return '6896550fc696b6c18fe79f9dafa8c51c4a973396'}
 if($uri -match '/branches') {if($mode -eq 'extra_branch'){return '[{"name":"main"},{"name":"other"}]'};return '[{"name":"main"}]'}
 if($uri -match 'git/trees') {
  $items=@($fixturePins.Keys|ForEach-Object{@{path=$_;type='blob';mode='100644'}})
  if($mode -eq 'extra_workflow'){$items+=@{path='.github/workflows/other.yml';type='blob';mode='100644'}}
  if($mode -eq 'link'){$items[0].mode='120000'}
  return (@{tree=$items;truncated=($mode -eq 'truncated')}|ConvertTo-Json -Depth 5 -Compress)
 }
 if($uri -match '/contents/(.+)\?ref=') {
  $name=$Matches[1];$script:expectedHash=$fixturePins[$name][1];$size=$fixturePins[$name][0]
  if($mode -eq 'changed_size'){$size++};return [Convert]::ToBase64String([byte[]]::new($size))
 }
 if($uri -match 'actions/runs'){return (@{total_count=$(if($mode -eq 'run_present'){1}else{0})}|ConvertTo-Json -Compress)}
 throw 'UNEXPECTED_TEST_METADATA'
}
$result=@{}
foreach($mode in ('inert','changed_ref','extra_branch','extra_workflow','link','truncated','changed_bytes','changed_size','run_present')){
 try{Assert-DisabledOwnerBootstrap;$result[$mode]=$true}catch{$result[$mode]=$false}
}
$result|ConvertTo-Json -Compress
'''
    result = run_pwsh(script, tmp_path)
    assert result == {name: name == "inert" for name in result}


def test_cli_transfer_uses_exact_utf8_stdin_without_secret_arguments(tmp_path):
    fake = tmp_path / "public-gh-fixture"
    fake.write_text("#!/usr/bin/env python3\nimport hashlib,json,os,sys\nprint(json.dumps({'args':sys.argv[1:],'stdin_sha256':hashlib.sha256(sys.stdin.buffer.read()).hexdigest(),'host':os.environ.get('GH_HOST')}))\n")
    fake.chmod(0o700)
    helper = str(HELPER).replace("'", "''")
    cli = str(fake).replace("'", "''")
    synthetic = "synthetic-not-a-credential-中文-🚀"
    script = f"$source=[IO.File]::ReadAllText('{helper}');$ast=[Management.Automation.Language.Parser]::ParseInput($source,[ref]$null,[ref]$null)\n"
    script += "$function=$ast.Find({param($n)$n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'Invoke-OwnerGh'},$true);. ([scriptblock]::Create($function.Extent.Text))\n"
    script += f"$script:ghPath='{cli}';Invoke-OwnerGh @('secret','set','PUBLIC_SYNTHETIC_FIXTURE') '{synthetic}'\n"
    result = run_pwsh(script, tmp_path)
    import hashlib
    assert result == {"args": ["secret", "set", "PUBLIC_SYNTHETIC_FIXTURE"],
                      "stdin_sha256": hashlib.sha256(synthetic.encode()).hexdigest(), "host": "github.com"}


@pytest.mark.parametrize("size", [1, 36863, 36864, 36865])
def test_binary_and_base64_limits_align(size):
    length = 4 * ((size + 2) // 3)
    assert (size <= 36864) == (length <= 49152)
