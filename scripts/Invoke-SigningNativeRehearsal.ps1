<# DISABLED preparation. Future owner-approved hosted Windows rehearsal only.
   Synthetic self-signed test leaves, RAM-only private blob, CurrentUser/My.
   Extract the production owner; never source/execute the signing runner. #>
param([Parameter(Mandatory)][string]$Approval,
      [Parameter(Mandatory)][string]$ApprovalSha256,
      [switch]$ValidateOnly, [string]$Confirmation = '')
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# These inherited variables are removed without reading their values.
foreach ($name in @('COSTFLOW_SIGNING_LEAF_PFX_B64', 'COSTFLOW_SIGNING_LEAF_PFX_PASSWORD')) {
    [Environment]::SetEnvironmentVariable($name, $null, 'Process')
}
$root = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$source = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'Invoke-PreparedSigning.ps1'))
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'NATIVE_HELPER_PARSE_REJECTED' }
$writer = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Write-NewJson' }, $true)
if (-not $writer) { throw 'NATIVE_HELPER_JSON_WRITER_MISSING' }
. ([scriptblock]::Create($writer.Extent.Text))
if (-not $IsWindows -or $PSVersionTable.PSVersion.Major -lt 7 -or
    $env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_ENVIRONMENT -cne 'github-hosted' -or
    $env:RUNNER_OS -cne 'Windows') { throw 'NATIVE_HOSTED_WINDOWS_REQUIRED' }
foreach ($pin in @($env:FROZEN_PROBE_SHA, $env:FROZEN_PROBE_TREE, $env:ACTIVATION_SHA)) {
    if ($pin -cnotmatch '^[0-9a-f]{40}$') { throw 'NATIVE_ENV_IMMUTABLE_PINS_REQUIRED' }
}
if ($env:GITHUB_EVENT_NAME -cne 'push' -or $env:GITHUB_SHA -cne $env:ACTIVATION_SHA -or
    $env:GITHUB_WORKFLOW_SHA -cne $env:ACTIVATION_SHA) { throw 'NATIVE_ENV_INITIAL_PUSH_REQUIRED' }
try {
    $event = [IO.File]::ReadAllText($env:GITHUB_EVENT_PATH) | ConvertFrom-Json -AsHashtable
    $push = @{ created = $event.created; deleted = $event.deleted; forced = $event.forced
               before = $event.before; after = $event.after }
} catch { throw 'NATIVE_PUSH_EVENT_UNAVAILABLE' }
$head = (& git -C $root rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw 'NATIVE_SOURCE_COMMIT_UNAVAILABLE' }
$tree = (& git -C $root rev-parse 'HEAD^{tree}').Trim()
if ($LASTEXITCODE -ne 0) { throw 'NATIVE_SOURCE_TREE_UNAVAILABLE' }
$dirty = & git -C $root status --porcelain --untracked-files=all
if ($LASTEXITCODE -ne 0) { throw 'NATIVE_SOURCE_STATUS_UNAVAILABLE' }
if ($dirty) { throw 'NATIVE_SOURCE_DIRTY' }
if ($head -cne $env:FROZEN_PROBE_SHA) { throw 'NATIVE_SOURCE_COMMIT_DIFFERS' }
if ($tree -cne $env:FROZEN_PROBE_TREE) { throw 'NATIVE_SOURCE_TREE_DIFFERS' }
$context = @{
    repository = $env:GITHUB_REPOSITORY; event = $env:GITHUB_EVENT_NAME
    actor = $env:GITHUB_ACTOR; triggering_actor = $env:GITHUB_TRIGGERING_ACTOR
    attempt = [int]$env:GITHUB_RUN_ATTEMPT; job = $env:GITHUB_JOB; ref = $env:GITHUB_REF
    workflow_sha = $env:GITHUB_WORKFLOW_SHA; activation_sha = $env:ACTIVATION_SHA; push = $push
    hosted = $env:RUNNER_ENVIRONMENT; os = $env:RUNNER_OS
    implementation = @{ commit = $head; tree = $tree }
}
$contextName = if ($ValidateOnly) { 'costflow-native-validate-context.json' } else { 'costflow-native-execute-context.json' }
$contextPath = Join-Path $env:RUNNER_TEMP $contextName
try { Write-NewJson $contextPath $context } catch { throw 'NATIVE_PUBLIC_CONTEXT_WRITE_FAILED' }
$validation = & python (Join-Path $PSScriptRoot 'release_signing_preflight.py') native-rehearsal `
    --approval $Approval --approval-sha256 $ApprovalSha256 --context $contextPath --artifact-root $root
$validationExit = $LASTEXITCODE
try {
    $validated = $validation | ConvertFrom-Json
    if ($validated.reason_code -isnot [string] -or
        $validated.reason_code -cnotmatch '^[A-Z][A-Z0-9_]+$' -or
        $validated.validation_stage -cnotin @('arguments', 'approval_file', 'context_file', 'approval_and_context', 'complete')) {
        throw 'Invalid public reply'
    }
} catch { throw 'NATIVE_VALIDATOR_REPLY_INVALID' }
# The frozen pure checker emits allowlisted public hashes and fixed codes only.
Write-Host ($validation -join [Environment]::NewLine)
if ($validationExit -ne 0) {
    throw ('NATIVE_APPROVAL_REJECTED:' + $validated.validation_stage + ':' + $validated.reason_code)
}
if ($validated.native_rehearsal_approval_consistent -ne $true) { throw 'NATIVE_APPROVAL_INCONSISTENT' }
if ($ValidateOnly) { Write-Host 'Approval consistent; no native verification performed'; exit 0 }
if ($Confirmation -cne 'REHEARSE ONLY TWO SYNTHETIC CURRENTUSER TEST IDENTITIES') {
    throw 'Exact synthetic-only confirmation required'
}
$namedKeyCode = [regex]::Match($source, "(?s)\`$namedKeyCode = @'\r?\n(.*?)\r?\n'@").Groups[1].Value
if (-not $namedKeyCode) { throw 'Production ownership code missing' }
$probeCode = @'
using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
using System.Threading;

// Real create/load/add/delete APIs. Policy/finalize codes may be injected only
// AFTER positive exclusive creation. Unexpected collision success is stopped
// before loading private bytes or claiming ownership of a possible fixture alias.
public sealed class TrackedNative : ICostFlowSigningNative {
    readonly ICostFlowSigningNative native;
    readonly string mode;
    IntPtr key, certificate;
    public int Creates, BlobLoads, KeyDeletes, CertificateDeletes, KeyFrees, ProviderReleases;
    public string UnderlyingCreateCode;
    public bool CreateHandleReturned, UnexpectedCollisionReturn;
    public int? ProviderOpenStatus { get { return native.ProviderOpenStatus; } }
    public int? NativeCreateStatus { get { return native.NativeCreateStatus; } }
    public int? ProviderFreeStatus { get { return native.ProviderFreeStatus; } }
    public TrackedNative(string mode) : this(mode,new CostFlowSigningNative()) { }
    // Assembly-local offline seam; hosted Session always uses the fixed default.
    internal TrackedNative(string mode,ICostFlowSigningNative native) { this.mode=mode; this.native=native; }
    public int Create(string name,out IntPtr output) {
        Creates++;
        int status=native.Create(name,out output);
        UnderlyingCreateCode=native.NativeCreateStatus.HasValue ? "0x"+unchecked((uint)native.NativeCreateStatus.Value).ToString("X8") : null;
        CreateHandleReturned=output!=IntPtr.Zero;
        if(mode=="key_collision" && (native.ProviderOpenStatus!=0 ||
            native.NativeCreateStatus!=unchecked((int)0x8009000f) ||
            status!=unchecked((int)0x8009000f) || output!=IntPtr.Zero)) {
            UnexpectedCollisionReturn=true;
            throw new InvalidOperationException("Unexpected native collision result; ownership unconfirmed");
        }
        if(status==0 && output!=IntPtr.Zero) key=output;
        return status;
    }
    public int LoadPrivateBlob(IntPtr input,byte[] blob) { BlobLoads++; return native.LoadPrivateBlob(input,blob); }
    public int ReleaseProvider() { ProviderReleases++; return native.ReleaseProvider(); }
    public int SetNoExport(IntPtr input) { return mode=="policy_failure" ? 7 : native.SetNoExport(input); }
    public int FinalizeKey(IntPtr input) { return mode=="finalize_failure" ? 7 : native.FinalizeKey(input); }
    public int DeleteKey(IntPtr input) {
        if(input==IntPtr.Zero || input!=key || ++KeyDeletes!=1) throw new InvalidOperationException("Unowned key cleanup rejected");
        return native.DeleteKey(input);
    }
    public int FreeKey(IntPtr input) {
        if(input==IntPtr.Zero || input!=key || ++KeyFrees!=1) throw new InvalidOperationException("Unowned key free rejected");
        return native.FreeKey(input);
    }
    public bool AddCertificate(IntPtr store,IntPtr leaf,out IntPtr output,out int error) {
        bool added=native.AddCertificate(store,leaf,out output,out error);
        if(added && output!=IntPtr.Zero) certificate=output;
        return added;
    }
    public bool DeleteCertificate(IntPtr input,out int error) {
        if(input==IntPtr.Zero || input!=certificate || ++CertificateDeletes!=1) throw new InvalidOperationException("Unowned leaf cleanup rejected");
        return native.DeleteCertificate(input,out error);
    }
}
public sealed class CaseReceipt {
    public string Case {get;set;}
    public bool Passed {get;set;}
    public bool Rejected {get;set;}
    public bool MutationKnown {get;set;}
    public bool KeyCreated {get;set;}
    public bool LeafCreated {get;set;}
    public bool KeyDeleteSucceeded {get;set;}
    public bool LeafDeleteSucceeded {get;set;}
    public bool? KeyAbsent {get;set;}
    public bool? LeafAbsent {get;set;}
    public bool IdentityReadback {get;set;}
    public bool BorrowedViewsDisposed {get;set;}
    public int KeyDeleteCalls {get;set;}
    public int LeafDeleteCalls {get;set;}
    public int CreateCalls {get;set;}
    public int BlobLoadCalls {get;set;}
    public int KeyFreeCalls {get;set;}
    public int ProviderReleaseCalls {get;set;}
    public bool KeyFinalized {get;set;}
    public bool ProviderReleaseSucceeded {get;set;}
    public bool KeyReadbackUnavailable {get;set;}
    public bool LeafReadbackUnavailable {get;set;}
    public bool? FixturePreserved {get;set;}
    public string FailureOperation {get;set;}
    public string UnderlyingCreateCode {get;set;}
    public bool CreateHandleReturned {get;set;}
    public bool UnexpectedCollisionReturn {get;set;}
    public CostFlowSigningNativeCodes NativeCodes {get;set;}
}
public sealed class Fixtures : IDisposable {
    public CngKey Key;
    public RSACng Rsa;
    public X509Certificate2 Owned, Collision;
    public byte[] PrivateBlob, PublicKey;
    public Fixtures() {
        try {
            var parameters=new CngKeyCreationParameters {
                Provider=CngProvider.MicrosoftSoftwareKeyStorageProvider,
                ExportPolicy=CngExportPolicies.AllowPlaintextExport
            };
            parameters.Parameters.Add(new CngProperty("Length",BitConverter.GetBytes(2048),CngPropertyOptions.None));
            Key=CngKey.Create(CngAlgorithm.Rsa,null,parameters); // null name: ephemeral, never persisted
            Rsa=new RSACng(Key);
            Probe.Require(Key.IsEphemeral && !Key.IsMachineKey && Key.KeyName==null &&
                Key.Provider==CngProvider.MicrosoftSoftwareKeyStorageProvider && Rsa.KeySize==2048);
            PrivateBlob=CostFlowRsaPrivateBlob.Export(Rsa);
            Probe.Require(PrivateBlob.Length>0 && PrivateBlob.Length<=16384);
            PublicKey=Rsa.ExportSubjectPublicKeyInfo();
            Owned=MakeLeaf(Probe.OwnedSubject); Collision=MakeLeaf(Probe.CollisionSubject);
        } catch { Dispose(); throw; }
    }
    // Public DER constructor also works on the runner's .NET 8/9. No PFX load.
#pragma warning disable SYSLIB0057
    X509Certificate2 MakeLeaf(string subject) {
        var request=new CertificateRequest(subject,Rsa,HashAlgorithmName.SHA256,RSASignaturePadding.Pkcs1);
        request.CertificateExtensions.Add(new X509BasicConstraintsExtension(false,false,0,true));
        var usages=new OidCollection(); usages.Add(new Oid("1.3.6.1.5.5.7.3.3"));
        request.CertificateExtensions.Add(new X509EnhancedKeyUsageExtension(usages,true));
        var start=DateTimeOffset.UtcNow;
        using(var signed=request.CreateSelfSigned(start,start.AddHours(1))) {
            return new X509Certificate2(signed.RawData); // public copy only; blob remains in RAM
        }
    }
#pragma warning restore SYSLIB0057
    public void Dispose() {
        if(PrivateBlob!=null) { CryptographicOperations.ZeroMemory(PrivateBlob); PrivateBlob=null; }
        try { Owned?.Dispose(); } finally {
            try { Collision?.Dispose(); } finally {
                try { Rsa?.Dispose(); } finally { Key?.Dispose(); }
            }
        }
    }
}
public sealed class Session {
    readonly Fixtures fixtures;
    readonly X509Store store;
    readonly X509Certificate2 expected;
    readonly string name, mode;
    readonly TrackedNative api;
    readonly CostFlowSigningOwnership owner;
    CngKey borrowed; RSACng rsa; X509Certificate2 leaf;
    bool identity, viewsDisposed=true;
    string failureOperation="";
    public readonly ManualResetEventSlim Ready=new ManualResetEventSlim(false);
    public Session(Fixtures fixtures,X509Store store,string name,string mode,bool collisionLeaf=false) {
        this.fixtures=fixtures; this.store=store; this.name=name; this.mode=mode;
        expected=collisionLeaf ? fixtures.Collision : fixtures.Owned;
        api=new TrackedNative(mode); owner=new CostFlowSigningOwnership(api); // before mutations
    }
    public void Open(bool add) {
        string operation="create_load_policy_finalize";
        try {
        owner.Import(fixtures.PrivateBlob,name);
        operation="borrow_key";
        borrowed=owner.BorrowKey(); rsa=new RSACng(borrowed);
        operation="key_identity_readback";
        Probe.Require(!borrowed.IsEphemeral && !borrowed.IsMachineKey && borrowed.KeyName==name &&
            borrowed.Provider==CngProvider.MicrosoftSoftwareKeyStorageProvider && borrowed.ExportPolicy==CngExportPolicies.None &&
            rsa.ExportSubjectPublicKeyInfo().SequenceEqual(fixtures.PublicKey));
        if(add) {
            operation="certificate_copy";
            leaf=expected.CopyWithPrivateKey(rsa);
            operation="certificate_add";
            owner.AddCertificate(store.StoreHandle,leaf.Handle);
            operation="certificate_identity_readback";
            using(var added=new X509Certificate2(owner.CertificateContext)) {
                Probe.Require(added.RawData.SequenceEqual(expected.RawData));
                Probe.AssertAssociation(added,name,borrowed.UniqueName,fixtures.PublicKey);
            }
        }
        identity=true; Ready.Set();
        } catch { failureOperation=operation; throw; }
    }
    public void Cleanup() {
        owner.CleanupCertificate(); // consumes exactly the positively retained context
        bool disposed=true;
        var leafView=leaf; leaf=null;
        var rsaView=rsa; rsa=null;
        var keyView=borrowed; borrowed=null;
        try { leafView?.Dispose(); } catch { disposed=false; }
        try { rsaView?.Dispose(); } catch { disposed=false; }
        try { keyView?.Dispose(); } catch { disposed=false; }
        viewsDisposed=viewsDisposed && disposed;
        owner.CleanupKey(); // raw handle owner only, after borrowed views
    }
    public CaseReceipt Receipt(string label,bool rejected,bool add,bool expectRejection) {
        var result=new CaseReceipt {
            Case=label,Rejected=rejected,MutationKnown=owner.MutationOutcomeKnown,
            KeyCreated=owner.KeyCreated,LeafCreated=owner.CertificateCreated,
            KeyDeleteSucceeded=owner.KeyDeleteSucceeded,LeafDeleteSucceeded=owner.CertificateDeleteSucceeded,
            IdentityReadback=identity,BorrowedViewsDisposed=viewsDisposed,
            KeyDeleteCalls=api.KeyDeletes,LeafDeleteCalls=api.CertificateDeletes,
            CreateCalls=api.Creates,BlobLoadCalls=api.BlobLoads,KeyFreeCalls=api.KeyFrees,
            ProviderReleaseCalls=api.ProviderReleases,KeyFinalized=owner.KeyFinalized,
            ProviderReleaseSucceeded=owner.ProviderReleaseSucceeded,NativeCodes=owner.Codes,
            UnderlyingCreateCode=api.UnderlyingCreateCode,CreateHandleReturned=api.CreateHandleReturned,
            UnexpectedCollisionReturn=api.UnexpectedCollisionReturn,FailureOperation=failureOperation
        };
        try { if(owner.KeyCreated && owner.KeyDeleteSucceeded) result.KeyAbsent=!CngKey.Exists(name,CngProvider.MicrosoftSoftwareKeyStorageProvider); }
        catch { result.KeyReadbackUnavailable=true; }
        try { if(owner.CertificateCreated && owner.CertificateDeleteSucceeded) result.LeafAbsent=!Probe.HasLeaf(store,expected.Thumbprint); }
        catch { result.LeafReadbackUnavailable=true; }
        bool collision=mode=="key_collision";
        result.Passed=owner.MutationOutcomeKnown && rejected==expectRejection && viewsDisposed &&
            owner.ProviderReleaseSucceeded && !result.KeyReadbackUnavailable && !result.LeafReadbackUnavailable &&
            (collision ? !owner.KeyCreated && api.KeyDeletes==0 : owner.KeyCreated && owner.KeyDeleteSucceeded && result.KeyAbsent==true && api.KeyDeletes==1) &&
            (owner.CertificateCreated ? owner.CertificateDeleteSucceeded && result.LeafAbsent==true && api.CertificateDeletes==1 : api.CertificateDeletes==0) &&
            owner.CertificateCreated==add && (expectRejection || identity);
        return result;
    }
}
public static class Probe {
    public const string OwnedName="CostFlowPrepared-Native-Owned-7f5708ba";
    public const string CollisionName="CostFlowPrepared-Native-Collision-7f5708ba";
    public const string OwnedSubject="CN=CostFlow Native Owned TEST ONLY";
    public const string CollisionSubject="CN=CostFlow Native Collision TEST ONLY";
    [DllImport("crypt32.dll",SetLastError=true)] static extern IntPtr CertOpenStore(IntPtr provider,uint encoding,IntPtr crypt,uint flags,IntPtr parameter);
    [DllImport("crypt32.dll",SetLastError=true)] [return:MarshalAs(UnmanagedType.Bool)] static extern bool CertCloseStore(IntPtr store,uint flags);
    public static void Require(bool value) { if(!value) throw new InvalidOperationException("Synthetic native assertion failed"); }
    public static bool HasLeaf(X509Store store,string thumb) {
        bool found=false; foreach(var leaf in store.Certificates) { using(leaf) { if(leaf.Thumbprint==thumb) found=true; } } return found;
    }
    public static string[] PublicSnapshot(X509Store store,bool rejectTestSubjects) {
        var rows=new List<string>();
        foreach(var leaf in store.Certificates) { using(leaf) {
            if(rejectTestSubjects) Require(!String.Equals(leaf.Subject,OwnedSubject,StringComparison.OrdinalIgnoreCase) &&
                !String.Equals(leaf.Subject,CollisionSubject,StringComparison.OrdinalIgnoreCase));
            rows.Add(Convert.ToHexString(SHA256.HashData(leaf.RawData)));
        } }
        rows.Sort(StringComparer.Ordinal); return rows.ToArray();
    }
    public static void AssertAssociation(X509Certificate2 leaf,string name,string unique,byte[] publicKey) {
        using(var rsa=leaf.GetRSAPrivateKey()) {
            var cng=rsa as RSACng; Require(cng!=null);
            Require(cng.Key.KeyName==name && cng.Key.UniqueName==unique && !cng.Key.IsMachineKey &&
                !cng.Key.IsEphemeral && cng.Key.Provider==CngProvider.MicrosoftSoftwareKeyStorageProvider &&
                cng.Key.ExportPolicy==CngExportPolicies.None && cng.ExportSubjectPublicKeyInfo().SequenceEqual(publicKey));
        }
    }
    public static void AssertFixture(X509Store store,Fixtures fixtures,string unique) {
        int count=0; foreach(var leaf in store.Certificates) { using(leaf) {
            if(leaf.Thumbprint!=fixtures.Collision.Thumbprint) continue;
            count++; Require(leaf.RawData.SequenceEqual(fixtures.Collision.RawData));
            AssertAssociation(leaf,CollisionName,unique,fixtures.PublicKey);
        } } Require(count==1 && CngKey.Exists(CollisionName,CngProvider.MicrosoftSoftwareKeyStorageProvider));
    }
    public static string FixtureUniqueName() {
        using(var view=CngKey.Open(CollisionName,CngProvider.MicrosoftSoftwareKeyStorageProvider)) return view.UniqueName;
        // Read-only borrowed lookup; never delete or free this key by name.
    }
    public static bool Memory(Fixtures fixtures) {
        IntPtr store=IntPtr.Zero,owned=IntPtr.Zero,collision=IntPtr.Zero;
        bool passed=false,clean=true;
        var native=new CostFlowSigningNative();
        try {
            store=CertOpenStore((IntPtr)2,0,IntPtr.Zero,0,IntPtr.Zero); Require(store!=IntPtr.Zero);
            int error; IntPtr output;
            bool added=native.AddCertificate(store,fixtures.Owned.Handle,out output,out error);
            if(added && output!=IntPtr.Zero) owned=output;
            Require(added && owned!=IntPtr.Zero);
            using(var view=new X509Certificate2(owned)) Require(view.RawData.SequenceEqual(fixtures.Owned.RawData) && !view.HasPrivateKey);
            added=native.AddCertificate(store,fixtures.Owned.Handle,out output,out error);
            Require(!added && output==IntPtr.Zero && error==unchecked((int)0x80092005));
            added=native.AddCertificate(store,fixtures.Collision.Handle,out output,out error);
            if(added && output!=IntPtr.Zero) collision=output;
            Require(added && collision!=IntPtr.Zero);
            using(var view=new X509Certificate2(collision)) Require(view.RawData.SequenceEqual(fixtures.Collision.RawData) && !view.HasPrivateKey);
            passed=true;
        } finally {
            // Detach before every consuming call, including CHECK close failure.
            if(collision!=IntPtr.Zero) { var handle=collision; collision=IntPtr.Zero; try { clean=native.DeleteCertificate(handle,out _) && clean; } catch { clean=false; } }
            if(owned!=IntPtr.Zero) { var handle=owned; owned=IntPtr.Zero; try { clean=native.DeleteCertificate(handle,out _) && clean; } catch { clean=false; } }
            if(store!=IntPtr.Zero) { var handle=store; store=IntPtr.Zero; try { clean=CertCloseStore(handle,2) && clean; } catch { clean=false; } }
        }
        Require(clean); return passed && clean;
    }
}
'@
Add-Type -TypeDefinition ($namedKeyCode + "`nnamespace CostFlowNativeRehearsal {`n" + $probeCode + "`n}")
$outputRoot = Join-Path $env:RUNNER_TEMP 'costflow-signing-native-rehearsal'
[CostFlowSigningNative]::CreateDirectoryExclusive($outputRoot)
$receipt = [ordered]@{
    schema = 'costflow.native_signing_rehearsal_result.v1'; succeeded = $false; stage = 'preflight'
    implementation = @{ commit = $head; tree = $tree }; approval_sha256 = $ApprovalSha256
    control_flow = 'separate 53-case mock step'; process_local_passed = $false
    active_case = ''; primary_failure_stage = ''; primary_failure_case = ''
    persisted_cases = @(); preflight_absence_confirmed = $false; final_absence_confirmed = $false
    preexisting_public_store_preserved = $false; release_qualified = $false; promotion_allowed = $false
    real_identity_used = $false; trust_store_changed = $false; artifact_signed = $false
    private_blob_file_created = $false; abrupt_termination_proved = $false
    live_session_cleanup_unverified = $false
}
$store = $null; $fixtures = $null; $collision = $null; $baseline = $null
$unconfirmedLiveSession = $false
try {
    foreach ($name in @([CostFlowNativeRehearsal.Probe]::OwnedName, [CostFlowNativeRehearsal.Probe]::CollisionName)) {
        if ([Security.Cryptography.CngKey]::Exists($name, [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider)) {
            throw 'Preexisting synthetic key name rejected; nothing removed'
        }
    }
    $store = [Security.Cryptography.X509Certificates.X509Store]::new('My', 'CurrentUser')
    $store.Open([Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite -bor [Security.Cryptography.X509Certificates.OpenFlags]::OpenExistingOnly)
    $baseline = [CostFlowNativeRehearsal.Probe]::PublicSnapshot($store, $true)
    $receipt.preflight_absence_confirmed = $true
    $receipt.stage = 'process_local'
    $fixtures = [CostFlowNativeRehearsal.Fixtures]::new()
    if ([CostFlowNativeRehearsal.Probe]::HasLeaf($store, $fixtures.Owned.Thumbprint) -or
        [CostFlowNativeRehearsal.Probe]::HasLeaf($store, $fixtures.Collision.Thumbprint)) { throw 'Planned synthetic leaf already exists' }
    $receipt.process_local_passed = [CostFlowNativeRehearsal.Probe]::Memory($fixtures)
    $receipt.stage = 'persisted'
    $collision = [CostFlowNativeRehearsal.Session]::new($fixtures, $store, [CostFlowNativeRehearsal.Probe]::CollisionName, 'success', $true)
    $collision.Open($true)
    $fixtureUnique = [CostFlowNativeRehearsal.Probe]::FixtureUniqueName()
    foreach ($mode in @('success', 'key_collision', 'policy_failure', 'finalize_failure', 'store_collision', 'stop_after_import', 'stop_after_add')) {
        $receipt.active_case = $mode
        $keyName = if ($mode -ceq 'key_collision') { [CostFlowNativeRehearsal.Probe]::CollisionName } else { [CostFlowNativeRehearsal.Probe]::OwnedName }
        $add = $mode -cin @('success', 'store_collision', 'stop_after_add')
        $expectRejection = $mode -cin @('key_collision', 'policy_failure', 'finalize_failure', 'store_collision')
        $expectedLeafCreated = $mode -cin @('success', 'stop_after_add')
        $session = [CostFlowNativeRehearsal.Session]::new($fixtures, $store, $keyName, $mode, ($mode -ceq 'store_collision'))
        $rejected = $false; $pipeline = $null; $terminationConfirmed = $true; $pipelineFailure = $false
        $fixturePreserved = $false
        $gracefulStopConfirmed = -not $mode.StartsWith('stop_')
        try {
            if ($mode.StartsWith('stop_')) {
                $pipeline = [powershell]::Create()
                [void]$pipeline.AddScript({
                    param($Session, $Add)
                    try {
                        $Session.Open($Add)
                        while ($true) { Start-Sleep -Milliseconds 50 }
                    } finally { $Session.Cleanup() }
                }).AddArgument($session).AddArgument($add)
                $pending = $pipeline.BeginInvoke()
                if (-not $session.Ready.Wait(5000)) { throw 'Native cancellation setup unavailable' }
                $pipeline.Stop()
                try { [void]$pipeline.EndInvoke($pending) } catch [Management.Automation.PipelineStoppedException] { }
                $gracefulStopConfirmed = $pipeline.InvocationStateInfo.State -eq [Management.Automation.PSInvocationState]::Stopped
            } else {
                try { $session.Open($add) } catch { $rejected = $true }
            }
        } finally {
            if ($pipeline) {
                try { $pipeline.Stop() } catch { $pipelineFailure = $true }
                $terminationConfirmed = $pipeline.InvocationStateInfo.State -in @(
                    [Management.Automation.PSInvocationState]::Stopped,
                    [Management.Automation.PSInvocationState]::Completed,
                    [Management.Automation.PSInvocationState]::Failed)
                if ($terminationConfirmed) {
                    try { $pipeline.Dispose() } catch { $pipelineFailure = $true }
                }
            }
            # Never delete a live session's key concurrently after uncertain Stop.
            if ($terminationConfirmed) {
                try { $session.Cleanup() } finally { $session.Cleanup() }
                # Always check the original fixture association, including a
                # rejected/unknown collision; no lookup is deletion authority.
                try { [CostFlowNativeRehearsal.Probe]::AssertFixture($store, $fixtures, $fixtureUnique); $fixturePreserved = $true }
                catch { $fixturePreserved = $false }
            } else { $unconfirmedLiveSession = $true }
        }
        if (-not $terminationConfirmed -or $pipelineFailure -or -not $gracefulStopConfirmed) {
            throw 'Native graceful cancellation or pipeline termination unverified'
        }
        $case = $session.Receipt($mode, $rejected, $expectedLeafCreated, $expectRejection)
        $case.FixturePreserved = $fixturePreserved
        $case.Passed = $case.Passed -and $fixturePreserved
        $receipt.persisted_cases += $case
        if (-not $case.Passed) { throw 'Native case or cleanup unverified' }
        [CostFlowNativeRehearsal.Probe]::AssertFixture($store, $fixtures, $fixtureUnique)
    }
    $receipt.stage = 'cleanup_readback'
} catch {
    # Never emit exception contents, stack, key data, or arbitrary external text.
    $receipt.primary_failure_stage = $receipt.stage
    $receipt.primary_failure_case = $receipt.active_case
    $receipt.stage = 'failed_' + $receipt.stage
} finally {
    # Shared fixtures/store may still be in use by an unconfirmed native call.
    # Do not zero/dispose them, remove the fixture, or claim absence concurrently.
    if ($unconfirmedLiveSession) {
        $receipt.live_session_cleanup_unverified = $true
        $receipt.stage = 'failed_live_session_cleanup_unverified'
    } else {
        if ($collision) {
            try {
                try { $collision.Cleanup() } finally { $collision.Cleanup() }
                $case = $collision.Receipt('collision_fixture_cleanup', $false, $true, $false)
                $receipt.persisted_cases += $case
                if (-not $case.Passed) { $receipt.stage = 'failed_fixture_cleanup' }
            } catch { $receipt.stage = 'failed_fixture_cleanup' }
        }
        if ($store -and $receipt.preflight_absence_confirmed) {
            try {
                $current = [CostFlowNativeRehearsal.Probe]::PublicSnapshot($store, $true)
                $receipt.preexisting_public_store_preserved = [Linq.Enumerable]::SequenceEqual([string[]]$baseline, [string[]]$current)
                $receipt.final_absence_confirmed = -not [Security.Cryptography.CngKey]::Exists([CostFlowNativeRehearsal.Probe]::OwnedName, [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider) -and
                    -not [Security.Cryptography.CngKey]::Exists([CostFlowNativeRehearsal.Probe]::CollisionName, [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider)
            } catch { $receipt.stage = 'failed_final_readback' }
        }
        try { if ($fixtures) { $fixtures.Dispose() } } catch { $receipt.stage = 'failed_fixture_disposal' }
        try { if ($store) { $store.Dispose() } } catch { $receipt.stage = 'failed_store_disposal' }
    }
}
$receipt.succeeded = $receipt.stage -ceq 'cleanup_readback' -and $receipt.process_local_passed -and
    $receipt.persisted_cases.Count -eq 8 -and $receipt.preexisting_public_store_preserved -and $receipt.final_absence_confirmed
Write-NewJson (Join-Path $outputRoot 'result.json') $receipt
Write-Host ('Synthetic native rehearsal accepted: ' + [string]$receipt.succeeded + '; release qualified: false')
if (-not $receipt.succeeded) { exit 1 }
exit 0
