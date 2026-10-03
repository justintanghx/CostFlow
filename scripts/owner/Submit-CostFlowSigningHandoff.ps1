<# OWNER LOCAL ONLY. Default Check reads the newly exported encrypted PFX but
   never uploads, imports a certificate, exports a key, or changes trust.
   StoreDisabled checks the exact inert bootstrap; Submit requires the reviewed
   active consumer/approval pins. No private value belongs
   in this file, its arguments, chat, a transcript, or an unattended agent session.
   Extended certificate/bag properties are permitted. Base64 is not encryption. #>
[CmdletBinding()]
param(
    [ValidateSet('Check', 'StoreDisabled', 'Submit')][string]$Mode = 'Check',
    [string]$ApprovedPfxSha256 = '',
    [long]$ApprovedPfxBytes = 0,
    [string]$ConsumerWorkflowSha = '',
    [string]$CustodyApprovalSha256 = ''
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$handoffPath = 'C:\CostFlowSigningCerts\costflow-cloud-signing-new.pfx'
$destination = 'justintanghx/CostFlow-Signing'
$password = $null; $buffer = $null; $encoded = $null; $locked = $null
$pfxInfo = $null; $certificates = @(); $stage = 'local-check'

# A bounded DER reader inspects encryption parameters only. It does not decrypt,
# import or use a private key. Unknown BER/algorithms fail rather than downgrade.
$formatSource = @'
using System;
using System.Collections.Generic;
namespace CostFlow.OwnerHandoff {
public static class PfxFormat {
    sealed class Node {
        internal byte Tag; internal byte[] Bytes; internal int Start, End;
        internal List<Node> Items() {
            var result = new List<Node>(); int at = Start;
            while (at < End) { if (result.Count >= 128) throw new FormatException(); result.Add(Read(Bytes, ref at, End)); }
            if (at != End) throw new FormatException(); return result;
        }
        internal byte[] Value() { var result = new byte[End-Start]; Array.Copy(Bytes, Start, result, 0, result.Length); return result; }
    }
    static Node Read(byte[] data, ref int at, int limit) {
        if (at + 2 > limit) throw new FormatException(); byte tag = data[at++];
        if ((tag & 31) == 31) throw new FormatException(); int length = data[at++];
        if ((length & 128) != 0) {
            int count = length & 127; if (count == 0 || count > 4 || at + count > limit || data[at] == 0) throw new FormatException();
            length = 0; for (int i=0; i<count; i++) { if (length > 36864) throw new FormatException(); length = checked(length*256+data[at++]); }
            if (length < 128) throw new FormatException();
        }
        if (length < 0 || length > 36864 || length > limit-at) throw new FormatException();
        var node = new Node { Tag=tag, Bytes=data, Start=at, End=at+length }; at += length; return node;
    }
    static Node Whole(byte[] data, byte tag) { int at=0; var node=Read(data,ref at,data.Length); if(at!=data.Length || node.Tag!=tag) throw new FormatException(); return node; }
    static List<Node> Seq(Node node) { if(node.Tag!=48) throw new FormatException(); return node.Items(); }
    static Node Explicit(Node node) { if(node.Tag!=160) throw new FormatException(); var xs=node.Items(); if(xs.Count!=1) throw new FormatException(); return xs[0]; }
    static bool Oid(Node node, string hex) { return node.Tag==6 && BitConverter.ToString(node.Value()).Replace("-","")==hex; }
    static int Integer(Node node) { if(node.Tag!=2 || node.End==node.Start || node.End-node.Start>4 || (node.Bytes[node.Start]&128)!=0) throw new FormatException(); int n=0; for(int i=node.Start;i<node.End;i++) n=checked(n*256+node.Bytes[i]); return n; }
    static void Algorithm(Node node) {
        var alg=Seq(node); if(alg.Count!=2 || !Oid(alg[0],"2A864886F70D01050D")) throw new FormatException(); // PBES2
        var p=Seq(alg[1]); if(p.Count!=2) throw new FormatException(); var k=Seq(p[0]);
        if(k.Count!=2 || !Oid(k[0],"2A864886F70D01050C")) throw new FormatException(); // PBKDF2
        var kp=Seq(k[1]); if(kp.Count<3 || kp.Count>4 || kp[0].Tag!=4 || kp[0].End-kp[0].Start<8 || Integer(kp[1])<1) throw new FormatException();
        int prf=2; if(kp[2].Tag==2) { if(Integer(kp[2])!=32) throw new FormatException(); prf++; }
        if(prf!=kp.Count-1) throw new FormatException(); var h=Seq(kp[prf]);
        if(h.Count<1 || h.Count>2 || !Oid(h[0],"2A864886F70D0209") || (h.Count==2 && (h[1].Tag!=5 || h[1].End!=h[1].Start))) throw new FormatException(); // HMAC SHA256
        var c=Seq(p[1]); if(c.Count!=2 || !Oid(c[0],"60864801650304012A") || c[1].Tag!=4 || c[1].End-c[1].Start!=16) throw new FormatException(); // AES256 CBC
    }
    public static bool Check(byte[] data) {
        if(data==null || data.Length==0 || data.Length>36864) throw new FormatException();
        var pfx=Seq(Whole(data,48)); if(pfx.Count!=3 || Integer(pfx[0])!=3) throw new FormatException();
        var outer=Seq(pfx[1]); if(outer.Count!=2 || !Oid(outer[0],"2A864886F70D010701")) throw new FormatException();
        var octets=Explicit(outer[1]); if(octets.Tag!=4) throw new FormatException();
        var mac=Seq(pfx[2]); if(mac.Count<2 || mac.Count>3 || mac[1].Tag!=4 || mac[1].End-mac[1].Start<8 || (mac.Count==3 && Integer(mac[2])<1)) throw new FormatException();
        var digest=Seq(mac[0]); if(digest.Count!=2 || digest[1].Tag!=4 || digest[1].End-digest[1].Start!=32) throw new FormatException();
        var dh=Seq(digest[0]); if(dh.Count<1 || dh.Count>2 || !Oid(dh[0],"608648016503040201") || (dh.Count==2 && (dh[1].Tag!=5 || dh[1].End!=dh[1].Start))) throw new FormatException();
        var contents=Seq(Whole(octets.Value(),48)); if(contents.Count<1 || contents.Count>4) throw new FormatException(); int keys=0;
        foreach(var content in contents) {
            var ci=Seq(content); if(ci.Count!=2) throw new FormatException(); var value=Explicit(ci[1]);
            if(Oid(ci[0],"2A864886F70D010701")) {
                if(value.Tag!=4) throw new FormatException(); var bags=Seq(Whole(value.Value(),48));
                foreach(var bag in bags) {
                    var b=Seq(bag); if(b.Count<2 || b.Count>3) throw new FormatException();
                    if(b.Count==3 && b[2].Tag!=49) throw new FormatException(); // extended bag properties are allowed
                    if(Oid(b[0],"2A864886F70D010C0A0102")) {
                        var encrypted=Seq(Explicit(b[1])); if(encrypted.Count!=2 || encrypted[1].Tag!=4 || encrypted[1].End-encrypted[1].Start<16 || (encrypted[1].End-encrypted[1].Start)%16!=0) throw new FormatException();
                        Algorithm(encrypted[0]); keys++;
                    } else if(!Oid(b[0],"2A864886F70D010C0A0103")) throw new FormatException(); // certificate bag only; reject plaintext keyBag
                }
            } else if(Oid(ci[0],"2A864886F70D010706")) {
                var encrypted=Seq(value); if(encrypted.Count!=2 || Integer(encrypted[0])!=0) throw new FormatException();
                var ec=Seq(encrypted[1]); if(ec.Count!=3 || !Oid(ec[0],"2A864886F70D010701") || ec[2].Tag!=128 || ec[2].End-ec[2].Start<16 || (ec[2].End-ec[2].Start)%16!=0) throw new FormatException(); Algorithm(ec[1]);
            } else throw new FormatException();
        }
        if(keys!=1) throw new FormatException(); return true;
    }
}
}
'@

function Hash-OwnerBytes([byte[]]$Bytes) {
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { return [BitConverter]::ToString($hasher.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
}
function Invoke-OwnerGh([string[]]$Arguments, [string]$PrivateInput = $null) {
    $start = New-Object Diagnostics.ProcessStartInfo
    $start.FileName = $script:ghPath
    $start.UseShellExecute = $false
    $start.EnvironmentVariables['GH_HOST'] = 'github.com'
    $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
    $start.RedirectStandardInput = $true
    # All arguments below are fixed names or validated public hexadecimal pins.
    $start.Arguments = $Arguments -join ' '
    $child = New-Object Diagnostics.Process
    $child.StartInfo = $start
    try {
        if (-not $child.Start()) { throw 'GH_START_FAILED' }
        $stdout = $child.StandardOutput.ReadToEndAsync(); $stderr = $child.StandardError.ReadToEndAsync()
        # Exact UTF-8 bytes, no BOM/newline/clipboard/argv value, including on
        # Windows PowerShell 5.1 with a non-UTF-8 console code page.
        $writer = [IO.StreamWriter]::new($child.StandardInput.BaseStream, [Text.UTF8Encoding]::new($false), 4096, $true)
        try { if ($null -ne $PrivateInput) { $writer.Write($PrivateInput) }; $writer.Flush() }
        finally { $writer.Dispose(); $child.StandardInput.Close() }
        if (-not $child.WaitForExit(45000)) { $child.Kill(); throw 'GH_RESPONSE_UNCERTAIN' }
        $reply = $stdout.GetAwaiter().GetResult(); [void]$stderr.GetAwaiter().GetResult()
        if ($child.ExitCode -ne 0) { throw 'GH_RESPONSE_UNCERTAIN' }
        return $reply
    } finally { $child.Dispose() }
}
function Get-OwnerSecretNames {
    $raw = Invoke-OwnerGh @('secret','list','--repo',$destination,'--app','actions','--json','name')
    return @($raw | ConvertFrom-Json | ForEach-Object { $_.name })
}
function Assert-DisabledOwnerBootstrap {
    # These five public bytes were uploaded by the owner and inspected before
    # custody approval. This is a storage-only boundary, not signing readiness.
    $bootstrap = '6896550fc696b6c18fe79f9dafa8c51c4a973396'
    $pins = @{
        '.gitattributes' = @(177,'e3e1a5b95bb024014f821acb85dcb17e9c56ccd3fa7421ca57c05eb39b4b74a7')
        '.github/workflows/cloud-signing-prepared.yml' = @(1453,'cc18372d4474944fd08500fc245868d5f26ab7679c9d6ff53054f1423b1e9695')
        'README.md' = @(2627,'28d3051142cadc4f12754cac80819016a669b7e9b94eceaa41b85ca419224053')
        'scripts/cloud_signing_approval.json' = @(2539,'d958958e314292cd61551ea38ded3a3a9363268109e32f8dbfabfb006d07fa99')
        'scripts/cloud_signing_policy.json' = @(1792,'99d5cbb9c9dc19cde58fb6f0e9c5d388ddd0560dcd711e8d4eb13f9fe5fe754b')
    }
    $ref = (Invoke-OwnerGh @('api',"repos/$destination/git/ref/heads/main",'--jq','.object.sha')).Trim()
    if ($ref -cne $bootstrap) { throw 'DISABLED_BOOTSTRAP_REF_CHANGED' }
    $branches = @(Invoke-OwnerGh @('api',"repos/$destination/branches?per_page=100") | ConvertFrom-Json)
    if ($branches.Count -ne 1 -or $branches[0].name -cne 'main') { throw 'UNREVIEWED_SIGNING_BRANCH_PRESENT' }
    $tree = Invoke-OwnerGh @('api',"repos/$destination/git/trees/$bootstrap`?recursive=1") | ConvertFrom-Json
    $blobs = @($tree.tree | Where-Object { $_.type -eq 'blob' })
    if ($tree.truncated -ne $false -or $blobs.Count -ne 5 -or
        @($tree.tree | Where-Object { $_.type -notin @('tree','blob') }).Count -ne 0 -or
        @($blobs | Where-Object { $_.mode -cne '100644' -or -not $pins.ContainsKey($_.path) }).Count -ne 0) { throw 'DISABLED_BOOTSTRAP_INVENTORY_CHANGED' }
    foreach ($name in $pins.Keys) {
        $content = (Invoke-OwnerGh @('api',"repos/$destination/contents/$name`?ref=$bootstrap",'--jq','.content')).Trim()
        $publicBytes = [Convert]::FromBase64String($content)
        if ($publicBytes.Length -ne $pins[$name][0] -or (Hash-OwnerBytes $publicBytes) -cne $pins[$name][1]) { throw 'DISABLED_BOOTSTRAP_BYTES_CHANGED' }
    }
    $runs = Invoke-OwnerGh @('api',"repos/$destination/actions/runs?per_page=1") | ConvertFrom-Json
    if ($runs.total_count -ne 0) { throw 'UNEXPECTED_SIGNING_RUN_PRESENT' }
}
try {
    $remote = Get-Variable -Name PSSenderInfo -ErrorAction SilentlyContinue
    if ($env:OS -ne 'Windows_NT' -or $Host.Name -ne 'ConsoleHost' -or ($null -ne $remote -and $null -ne $remote.Value)) { throw 'OWNER_LOCAL_WINDOWS_CONSOLE_REQUIRED' }
    if ($Mode -ne 'Check' -and ($ApprovedPfxSha256 -cnotmatch '^[0-9a-f]{64}$' -or
        $ApprovedPfxBytes -le 0 -or $ApprovedPfxBytes -gt 36864)) { throw 'REVIEWED_PFX_PUBLIC_PINS_REQUIRED' }
    if ($Mode -eq 'Submit' -and ($ConsumerWorkflowSha -cnotmatch '^[0-9a-f]{40}$' -or
        $CustodyApprovalSha256 -cnotmatch '^[0-9a-f]{64}$')) { throw 'REVIEWED_PUBLIC_SUBMISSION_PINS_REQUIRED' }
    $item = Get-Item -LiteralPath $handoffPath
    $parent = Get-Item -LiteralPath (Split-Path -Parent $handoffPath)
    if ($item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        ($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.Length -le 0 -or $item.Length -gt 36864) { throw 'PFX_PATH_OR_SIZE_REJECTED' }
    $locked = [IO.File]::Open($handoffPath, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    if ($locked.Length -ne $item.Length) { throw 'PFX_CHANGED' }
    $buffer = New-Object byte[] ([int]$locked.Length)
    $offset = 0
    while ($offset -lt $buffer.Length) { $read = $locked.Read($buffer, $offset, $buffer.Length-$offset); if ($read -eq 0) { throw 'PFX_TRUNCATED' }; $offset += $read }
    $pfxHash = Hash-OwnerBytes $buffer
    $base64Length = 4 * [Math]::Ceiling($buffer.Length / 3.0)
    if ($base64Length -gt 49152) { throw 'GITHUB_SECRET_48K_LIMIT_EXCEEDED' }
    Add-Type -TypeDefinition $formatSource -ErrorAction Stop
    if (-not [CostFlow.OwnerHandoff.PfxFormat]::Check($buffer)) { throw 'PFX_ENCRYPTION_REJECTED' }
    $password = Read-Host 'New PFX password (hidden; local only)' -AsSecureString
    if ($password.Length -eq 0) { throw 'EMPTY_PASSWORD_REJECTED' }
    $pfxInfo = Get-PfxData -FilePath $handoffPath -Password $password
    $leaves = @($pfxInfo.EndEntityCertificates)
    $others = @($pfxInfo.OtherCertificates | Where-Object { $null -ne $_ })
    $certificates = @($leaves) + @($others)
    if ($leaves.Count -ne 1 -or $others.Count -ne 0 -or
        $leaves[0].Thumbprint -cne '91BBE2E6D18AB05DBF80BC02DDE18C358D58E896' -or
        (Hash-OwnerBytes $leaves[0].RawData) -cne '7b250c5ba84981a81d2077fb3a5392be0d6610903c3e7bf6557e34e426b3e19e') { throw 'EXACT_LEAF_ONLY_IDENTITY_REQUIRED' }
    if ($leaves[0].NotBefore.ToUniversalTime() -gt [DateTime]::UtcNow -or $leaves[0].NotAfter.ToUniversalTime() -le [DateTime]::UtcNow) { throw 'LEAF_VALIDITY_REJECTED' }
    $ekus = @($leaves[0].Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' } | ForEach-Object { $_.EnhancedKeyUsages } | ForEach-Object { $_.Value })
    if ($ekus -notcontains '1.3.6.1.5.5.7.3.3') { throw 'CODE_SIGNING_EKU_REQUIRED' }
    if ($Mode -eq 'Check') {
        [pscustomobject]@{schema='costflow.owner_pfx_check.v1'; passed=$true; leaf_only=$true;
            leaf_identity_match=$true; visible_key_encryption='PBES2-AES256-CBC-PBKDF2-HMACSHA256'; mac='SHA256';
            pfx_sha256=$pfxHash; pfx_bytes=$buffer.Length; base64_bytes=$base64Length;
            private_key_use_proved=$false; private_values_uploaded=$false} | ConvertTo-Json -Compress
    } else {
        $stage = 'submission-preflight'
        if ($pfxHash -cne $ApprovedPfxSha256 -or $buffer.Length -ne $ApprovedPfxBytes) { throw 'APPROVED_PFX_BYTES_DIFFER' }
        if ($env:GH_DEBUG -or $env:GH_TOKEN -or $env:GITHUB_TOKEN -or ($env:GH_HOST -and $env:GH_HOST -cne 'github.com')) { throw 'OWNER_AUTH_CONTEXT_OVERRIDE_REJECTED' }
        $script:ghPath = (Get-Command gh.exe -CommandType Application).Source
        $login = (Invoke-OwnerGh @('api','user','--jq','.login')).Trim()
        $repoInfo = Invoke-OwnerGh @('repo','view',$destination,'--json','nameWithOwner,isPrivate,viewerPermission,defaultBranchRef') | ConvertFrom-Json
        if ($login -cne 'justintanghx' -or $repoInfo.nameWithOwner -cne $destination -or $repoInfo.isPrivate -ne $true -or $repoInfo.viewerPermission -cne 'ADMIN') { throw 'PRIVATE_OWNER_DESTINATION_REQUIRED' }
        if ($Mode -eq 'StoreDisabled') {
            if ($repoInfo.defaultBranchRef.name -cne 'main') { throw 'DISABLED_DEFAULT_BRANCH_CHANGED' }
            Assert-DisabledOwnerBootstrap
        } else {
        $ref = (Invoke-OwnerGh @('api',"repos/$destination/git/ref/heads/cloud/signing-owner-activation",'--jq','.object.sha')).Trim()
        if ($ref -cne $ConsumerWorkflowSha) { throw 'REVIEWED_CONSUMER_REF_CHANGED' }
        $approvalContent = (Invoke-OwnerGh @('api',"repos/$destination/contents/scripts/cloud_signing_approval.json?ref=$ConsumerWorkflowSha",'--jq','.content')).Trim()
        $approvalBytes = [Convert]::FromBase64String($approvalContent)
        if ((Hash-OwnerBytes $approvalBytes) -cne $CustodyApprovalSha256) { throw 'REVIEWED_CUSTODY_RECORD_CHANGED' }
        $custody = [Text.Encoding]::UTF8.GetString($approvalBytes) | ConvertFrom-Json
        if ($custody.schema -cne 'costflow.prepared_signing_approval.v3' -or $custody.enabled -ne $true -or
            $custody.repository -cne $destination -or $custody.custody.approved -ne $true -or
            $custody.custody.pfx_sha256 -cne $pfxHash -or $custody.custody.pfx_bytes -ne $buffer.Length) { throw 'EXACT_CUSTODY_RECORD_REQUIRED' }
        }
        $names = @(Get-OwnerSecretNames)
        if ($names -notcontains 'COSTFLOW_BUILD_READ_TOKEN' -or $names -contains 'COSTFLOW_SIGNING_LEAF_PFX_B64' -or $names -contains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD') { throw 'SECRET_NAMES_NOT_READY_NO_OVERWRITE' }
        # Serialize owner submissions. Secret set is an upsert; name readback is
        # not an atomic no-overwrite guarantee against another authorized writer.
        $stage = 'paired-secret-submission'
        $encoded = [Convert]::ToBase64String($buffer)
        [void](Invoke-OwnerGh @('secret','set','COSTFLOW_SIGNING_LEAF_PFX_B64','--repo',$destination,'--app','actions') $encoded)
        $encoded = $null
        $names = @(Get-OwnerSecretNames)
        if ($names -notcontains 'COSTFLOW_SIGNING_LEAF_PFX_B64' -or $names -contains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD') { throw 'PAIRED_STATE_UNCERTAIN_STOP' }
        $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($password)
        $plain = $null
        try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr)
            [void](Invoke-OwnerGh @('secret','set','COSTFLOW_SIGNING_LEAF_PFX_PASSWORD','--repo',$destination,'--app','actions') $plain)
        } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr); $plain = $null }
        $names = @(Get-OwnerSecretNames)
        if ($names -notcontains 'COSTFLOW_SIGNING_LEAF_PFX_B64' -or $names -notcontains 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD') { throw 'PAIRED_STATE_UNCERTAIN_STOP' }
        if ($Mode -eq 'StoreDisabled') { Assert-DisabledOwnerBootstrap }
        [pscustomobject]@{schema='costflow.owner_pfx_submission.v1'; passed=$true; destination=$destination;
            pfx_sha256=$pfxHash; pfx_bytes=$buffer.Length; paired_names_present=$true;
            storage_only=($Mode -eq 'StoreDisabled'); disabled_bootstrap_unchanged=($Mode -eq 'StoreDisabled');
            leaf_cdp_present=(@($leaves[0].Extensions | Where-Object {$_.Oid.Value -eq '2.5.29.31'}).Count -gt 0);
            leaf_aia_present=(@($leaves[0].Extensions | Where-Object {$_.Oid.Value -eq '1.3.6.1.5.5.7.1.1'}).Count -gt 0);
            private_key_use_proved=$false; secret_values_read_back=$false; workflow_started=$false} | ConvertTo-Json -Compress
    }
} catch {
    Write-Output ('OWNER_HANDOFF_STOPPED stage=' + $stage + '; no retry or workflow run. Read secret names before owner recovery.')
    exit 2
} finally {
    foreach ($cert in $certificates) { if ($null -ne $cert) { $cert.Dispose() } }
    if ($null -ne $password) { $password.Dispose() }
    if ($null -ne $buffer) { [Array]::Clear($buffer, 0, $buffer.Length) }
    if ($null -ne $locked) { $locked.Dispose() }
    $password = $null; $buffer = $null; $encoded = $null; $pfxInfo = $null; $certificates = @()
    # Reference release cannot prove complete .NET string/process memory erasure.
}
