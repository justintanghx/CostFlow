<# Invoked only by release.ps1 -ReleasePhase SignPrepared. No build, packaging,
   trust import, candidate execution, upload or promotion. Checked-in activation
   is disabled. Native Windows rehearsal remains required before owner activation. #>
[CmdletBinding()]
param(
    [string]$Version, [string]$Approval, [string]$ApprovalSha256,
    [string]$PolicySha256, [string]$InputRoot, [string]$OutputRoot,
    [string]$Confirmation
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$repo = Split-Path -Parent $PSScriptRoot
$policyPath = Join-Path $PSScriptRoot 'cloud_signing_policy.json'
$checker = Join-Path $PSScriptRoot 'release_signing_preflight.py'
$stage = 'authorization'
$success = $false
$store = $null; $leaf = $null; $rsa = $null; $collection = $null; $ownedKey = $null
$keyName = $null; $keyProvider = $null; $ownership = $null
$keyAbsent = $false; $storeAbsent = $false; $identityVerified = $false
$privateBytes = $null; $password = $null
$outputOwned = $false
$attempts = @()
$readbackHash = ''
$pkcs8 = $null
# Copy only into this process, then immediately remove inherited values before
# ANY subprocess (including the read-only verifier). No password in argv/files.
$encoded = $env:COSTFLOW_SIGNING_LEAF_PFX_B64
$password = $env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD
$env:COSTFLOW_SIGNING_LEAF_PFX_B64 = $null
$env:COSTFLOW_SIGNING_LEAF_PFX_PASSWORD = $null

function Hash-Bytes([byte[]]$Bytes) {
    return [Convert]::ToHexString([Security.Cryptography.SHA256]::HashData($Bytes)).ToLowerInvariant()
}
function Hash-File([string]$Path) {
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}
function Write-NewJson([string]$Path, $Value) {
    $stream = [IO.File]::Open($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
    try {
        $bytes = [Text.Encoding]::UTF8.GetBytes(($Value | ConvertTo-Json -Depth 20 -Compress))
        $stream.Write($bytes, 0, $bytes.Length)
    } finally { $stream.Dispose() }
}
function Check-Python([string[]]$Arguments) {
    $reply = & python $checker @Arguments 2>$null
    if ($LASTEXITCODE -ne 0) { throw 'Prepared bytes or approval rejected' }
    return $reply
}
function Invoke-SignTool([string[]]$Arguments) {
    # Fixed executable, ArgumentList, sanitized output, bounded wait. No shell.
    $start = [Diagnostics.ProcessStartInfo]::new($approved.signing.signtool_path)
    $start.UseShellExecute = $false
    $start.RedirectStandardOutput = $true; $start.RedirectStandardError = $true
    foreach ($arg in $Arguments) { $start.ArgumentList.Add($arg) }
    $process = [Diagnostics.Process]::new(); $process.StartInfo = $start
    try {
        if (-not $process.Start()) { throw 'Native tool start failed' }
        $stdout = $process.StandardOutput.ReadToEndAsync()
        $stderr = $process.StandardError.ReadToEndAsync()
        if (-not $process.WaitForExit(180000)) {
            $process.Kill($true); $process.WaitForExit(); throw 'Native tool timeout'
        }
        # No native diagnostic string is echoed or saved. Exit 2 is failure.
        [void]$stdout.GetAwaiter().GetResult(); [void]$stderr.GetAwaiter().GetResult()
        return $process.ExitCode
    } finally { $process.Dispose() }
}
function Check-Leaf($Certificate) {
    $eku = @($Certificate.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' })
    if ($Certificate.Thumbprint -cne $policy.signer.thumbprint -or
        (Hash-Bytes $Certificate.RawData) -cne $policy.signer.certificate_sha256 -or
        $Certificate.Subject -cne $policy.signer.subject -or $Certificate.Issuer -cne $policy.signer.issuer -or
        $eku.Count -ne 1 -or '1.3.6.1.5.5.7.3.3' -notin @($eku[0].EnhancedKeyUsages.Value) -or
        $Certificate.NotBefore.ToUniversalTime() -gt [DateTime]::UtcNow -or
        $Certificate.NotAfter.ToUniversalTime() -le [DateTime]::UtcNow) { throw 'Leaf identity or validity rejected' }
}
function Check-NativeChain($Certificate, [string]$Purpose, [DateTime]$At) {
    $chain = [Security.Cryptography.X509Certificates.X509Chain]::new()
    try {
        $chain.ChainPolicy.RevocationMode = 'Online'
        $chain.ChainPolicy.RevocationFlag = 'ExcludeRoot'
        $chain.ChainPolicy.VerificationFlags = 'NoFlag'
        $chain.ChainPolicy.VerificationTime = $At
        $chain.ChainPolicy.UrlRetrievalTimeout = [TimeSpan]::FromSeconds(15)
        [void]$chain.ChainPolicy.ApplicationPolicy.Add([Security.Cryptography.Oid]::new($Purpose))
        if (-not $chain.Build($Certificate)) { throw 'Existing native chain unavailable' }
        if ($Purpose -eq '1.3.6.1.5.5.7.3.3' -and
            (Hash-Bytes $chain.ChainElements[$chain.ChainElements.Count - 1].Certificate.RawData) -cne $policy.signer.root_sha256) {
            throw 'Native publisher root differs'
        }
    } finally { $chain.Dispose() }
}
function Read-Signature([string]$Path, [string]$Relative) {
    if ((Invoke-SignTool @('verify', '/pa', '/all', '/tw', $Path)) -ne 0) { throw 'Native PE verification failed' }
    $signature = Get-AuthenticodeSignature -LiteralPath $Path
    if ($signature.Status -ne 'Valid') { throw 'Native Authenticode failed' }
    Check-Leaf $signature.SignerCertificate
    Check-NativeChain $signature.SignerCertificate '1.3.6.1.5.5.7.3.3' ([DateTime]::UtcNow)
    # Reuse existing bounded PE parser; CMS is public material, never executed.
    $payload = Check-Python @('cms', '--artifact-root', $Path)
    $cms = [Security.Cryptography.Pkcs.SignedCms]::new()
    $cms.Decode([Convert]::FromBase64String($payload))
    if ($cms.SignerInfos.Count -ne 1) { throw 'Ambiguous embedded signer' }
    $cms.CheckSignature($true)
    $signer = $cms.SignerInfos[0]; Check-Leaf $signer.Certificate
    $attributes = @($signer.UnsignedAttributes | Where-Object { $_.Oid.Value -eq '1.3.6.1.4.1.311.3.3.1' })
    if ($attributes.Count -ne 1 -or $attributes[0].Values.Count -ne 1) { throw 'One RFC3161 timestamp required' }
    $raw = $attributes[0].Values[0].RawData
    $token = $null; $consumed = 0; $authority = $null
    if (-not [Security.Cryptography.Pkcs.Rfc3161TimestampToken]::TryDecode(
        [ReadOnlyMemory[byte]]::new($raw), [ref]$token, [ref]$consumed) -or $consumed -ne $raw.Length -or
        $token.TokenInfo.HashAlgorithmId.Value -ne '2.16.840.1.101.3.4.2.1' -or
        -not $token.VerifySignatureForSignerInfo($signer, [ref]$authority, $null)) { throw 'Timestamp signature/imprint invalid' }
    $at = $token.TokenInfo.Timestamp
    if ($at -gt [DateTimeOffset]::UtcNow.AddMinutes(5)) { throw 'Future timestamp rejected' }
    Check-NativeChain $authority '1.3.6.1.5.5.7.3.8' $at.UtcDateTime
    return [ordered]@{path=$Relative; sha256=(Hash-File $Path); signer=$policy.signer;
        code_signing_eku=$true; authenticode='Valid'; native_trust=$true; signtool_exit_code=0;
        timestamp=@{protocol='RFC3161'; digest='sha256'; verified=$true;
            authority_certificate_sha256=(Hash-Bytes $authority.RawData); utc=$at.UtcDateTime.ToString('o')}}
}

# Retain successful creation handles in an owner allocated BEFORE mutation.
# Names/thumbprints are readback predicates, never deletion authority. Unknown
# native outcomes fail closed; do not attempt lookup-based recovery/deletion.
# The injected API is for offline tests of this exact state machine only. The
# runner constructs the fixed Windows implementation, never an input-selected API.
$namedKeyCode = @'
using System;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Microsoft.Win32.SafeHandles;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
public interface ICostFlowSigningNative {
    int Import(byte[] input, string name, out IntPtr key);
    int SetNoExport(IntPtr key);
    int FinalizeKey(IntPtr key);
    int DeleteKey(IntPtr key);
    int FreeKey(IntPtr key);
    bool AddCertificate(IntPtr store, IntPtr leaf, out IntPtr added, out int error);
    bool DeleteCertificate(IntPtr added);
}
public sealed class CostFlowSigningOwnership {
    // SafeNCryptKeyHandle's parent constructor borrows; its ReleaseHandle only
    // releases the parent reference. This parent never frees/deletes the raw key.
    sealed class BorrowedLifetime : SafeHandle {
        public BorrowedLifetime(IntPtr value) : base(IntPtr.Zero, true) { SetHandle(value); }
        public override bool IsInvalid { get { return handle == IntPtr.Zero; } }
        protected override bool ReleaseHandle() { return true; }
    }
    readonly ICostFlowSigningNative native;
    IntPtr key, certificate;
    bool importAttempted, addAttempted, keyCleanupAttempted, certificateCleanupAttempted;
    public bool KeyCreated { get; private set; }
    public bool CertificateCreated { get; private set; }
    public bool MutationOutcomeKnown { get; private set; } = true;
    public bool KeyDeleteSucceeded { get; private set; }
    public bool CertificateDeleteSucceeded { get; private set; }
    public IntPtr CertificateContext { get { return certificate; } }
    public CostFlowSigningOwnership() : this(new CostFlowSigningNative()) { }
    public CostFlowSigningOwnership(ICostFlowSigningNative native) {
        this.native = native ?? throw new ArgumentNullException(nameof(native));
    }
    public void Import(byte[] input, string name) {
        if (importAttempted || keyCleanupAttempted) throw new InvalidOperationException("Import is one-shot");
        importAttempted = true;
        IntPtr created = IntPtr.Zero;
        int status;
        try { status = native.Import(input, name, out created); }
        catch { MutationOutcomeKnown = false; throw; }
        if (status != 0 || created == IntPtr.Zero) {
            // Only the documented no-overwrite collision with NO returned
            // handle proves no mutation. Never delete/free an error output.
            MutationOutcomeKnown = status == unchecked((int)0x8009000f) && created == IntPtr.Zero; // NTE_EXISTS
            throw new InvalidOperationException("Owned CNG import rejected");
        }
        key = created; KeyCreated = true; // positive ownership before further calls
        if (native.SetNoExport(key) != 0 || native.FinalizeKey(key) != 0)
            throw new InvalidOperationException("Owned CNG finalization rejected");
    }
    public CngKey BorrowKey() {
        if (!KeyCreated || key == IntPtr.Zero || keyCleanupAttempted)
            throw new InvalidOperationException("No owned key handle");
        // Borrow without transferring native ownership; all managed wrappers
        // must be disposed before CleanupKey deletes the retained raw handle.
        using (var lifetime = new BorrowedLifetime(key))
        using (var borrowed = new SafeNCryptKeyHandle(key, lifetime))
            return CngKey.Open(borrowed, CngKeyHandleOpenOptions.None);
    }
    public void AddCertificate(IntPtr store, IntPtr leaf) {
        if (!KeyCreated || key == IntPtr.Zero || addAttempted || certificateCleanupAttempted)
            throw new InvalidOperationException("Store add requires owned key and is one-shot");
        addAttempted = true;
        IntPtr added = IntPtr.Zero;
        int error;
        bool success;
        try { success = native.AddCertificate(store, leaf, out added, out error); }
        catch { MutationOutcomeKnown = false; throw; }
        if (!success || added == IntPtr.Zero) {
            // A propagated property-copy error can leave uncertain store state.
            // No positive add => no context deletion, including a nonzero output.
            MutationOutcomeKnown = !success && error == unchecked((int)0x80092005)
                && added == IntPtr.Zero; // CRYPT_E_EXISTS with CERT_STORE_ADD_NEW
            throw new InvalidOperationException("Owned certificate add rejected");
        }
        certificate = added; CertificateCreated = true;
    }
    public void CleanupCertificate() {
        if (certificateCleanupAttempted) return;
        certificateCleanupAttempted = true;
        if (certificate == IntPtr.Zero) return;
        IntPtr owned = certificate; certificate = IntPtr.Zero;
        // CertDelete consumes its context even on FALSE. Never retry/free it.
        try { CertificateDeleteSucceeded = native.DeleteCertificate(owned); }
        catch { CertificateDeleteSucceeded = false; }
    }
    public void CleanupKey() {
        if (keyCleanupAttempted) return;
        keyCleanupAttempted = true;
        if (key == IntPtr.Zero) return;
        IntPtr owned = key; key = IntPtr.Zero;
        try {
            KeyDeleteSucceeded = native.DeleteKey(owned) == 0;
            if (!KeyDeleteSucceeded) native.FreeKey(owned); // release handle, NOT proof of deletion
        } catch {
            // An exceptional delete has an unknown consumption outcome. Never
            // retry/free a possibly consumed handle, or claim deletion succeeded.
            KeyDeleteSucceeded = false;
        }
    }
}
public sealed class CostFlowSigningNative : ICostFlowSigningNative {
    [StructLayout(LayoutKind.Sequential)] struct Buffer { public int size, type; public IntPtr value; }
    [StructLayout(LayoutKind.Sequential)] struct Descriptor { public int version, count; public IntPtr buffers; }
    [DllImport("ncrypt.dll", CharSet=CharSet.Unicode)] static extern int NCryptOpenStorageProvider(out IntPtr provider, string name, int flags);
    [DllImport("ncrypt.dll", CharSet=CharSet.Unicode)] static extern int NCryptImportKey(IntPtr provider, IntPtr importKey, string kind, ref Descriptor parameters, out IntPtr key, byte[] input, int length, int flags);
    [DllImport("ncrypt.dll", CharSet=CharSet.Unicode)] static extern int NCryptSetProperty(IntPtr key, string name, byte[] input, int length, int flags);
    [DllImport("ncrypt.dll")] static extern int NCryptFinalizeKey(IntPtr key, int flags);
    [DllImport("ncrypt.dll")] static extern int NCryptDeleteKey(IntPtr key, int flags);
    [DllImport("ncrypt.dll")] static extern int NCryptFreeObject(IntPtr handle);
    [DllImport("crypt32.dll", SetLastError=true)] [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool CertAddCertificateContextToStore(IntPtr store, IntPtr leaf, int disposition, out IntPtr added);
    [DllImport("crypt32.dll", SetLastError=true)] [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool CertDeleteCertificateFromStore(IntPtr certificate);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, ExactSpelling=true, SetLastError=true)] [return: MarshalAs(UnmanagedType.Bool)]
    static extern bool CreateDirectoryW(string path, IntPtr security);
    public static void CreateDirectoryExclusive(string path) {
        // Native TRUE means a new directory was created. No reuse/overwrite.
        if (!CreateDirectoryW(path, IntPtr.Zero)) throw new InvalidOperationException("Fresh directory required");
    }
    public int Import(byte[] pkcs8, string name, out IntPtr key) {
        IntPtr provider=IntPtr.Zero, text=IntPtr.Zero, list=IntPtr.Zero;
        key=IntPtr.Zero;
        try {
            int status=NCryptOpenStorageProvider(out provider, "Microsoft Software Key Storage Provider", 0);
            if (status != 0) return status;
            text=Marshal.StringToHGlobalUni(name);
            var buffer=new Buffer { size=(name.Length+1)*2, type=45, value=text }; // NCRYPTBUFFER_PKCS_KEY_NAME
            list=Marshal.AllocHGlobal(Marshal.SizeOf<Buffer>());
            Marshal.StructureToPtr(buffer, list, false);
            var descriptor=new Descriptor { version=0, count=1, buffers=list };
            // SILENT | DO_NOT_FINALIZE; intentionally NO OVERWRITE_KEY_FLAG.
            return NCryptImportKey(provider, IntPtr.Zero, "PKCS8_PRIVATEKEY", ref descriptor, out key, pkcs8, pkcs8.Length, 0x40 | 0x400);
        } finally {
            if (provider != IntPtr.Zero) NCryptFreeObject(provider);
            if (list != IntPtr.Zero) Marshal.FreeHGlobal(list);
            if (text != IntPtr.Zero) Marshal.FreeHGlobal(text);
        }
    }
    public int SetNoExport(IntPtr key) { return NCryptSetProperty(key, "Export Policy", BitConverter.GetBytes(0), 4, 0); }
    public int FinalizeKey(IntPtr key) { return NCryptFinalizeKey(key, 0x40); }
    public int DeleteKey(IntPtr key) { return NCryptDeleteKey(key, 0x40); }
    public int FreeKey(IntPtr key) { return NCryptFreeObject(key); }
    public bool AddCertificate(IntPtr store, IntPtr leaf, out IntPtr added, out int error) {
        bool success=CertAddCertificateContextToStore(store, leaf, 1, out added); // CERT_STORE_ADD_NEW, never REPLACE/USE_EXISTING
        error=success ? 0 : Marshal.GetLastWin32Error();
        return success;
    }
    public bool DeleteCertificate(IntPtr added) { return CertDeleteCertificateFromStore(added); }
}
'@

try {
    if (-not $IsWindows -or $PSVersionTable.PSVersion.Major -lt 7 -or
        $Confirmation -cne 'SIGN ONLY THE APPROVED CURRENT COSTFLOW ARTIFACT') { throw 'Explicit Windows signing authority required' }
    foreach ($hash in @($ApprovalSha256, $PolicySha256, $env:FROZEN_UNSIGNED_MANIFEST_SHA256)) {
        if ($hash -cnotmatch '^[0-9a-f]{64}$') { throw 'Immutable approval unavailable' }
    }
    $policy = Get-Content -LiteralPath $policyPath -Raw | ConvertFrom-Json
    $approved = Get-Content -LiteralPath $Approval -Raw | ConvertFrom-Json
    if ($approved.enabled -ne $true -or $Version -cne $policy.source.release_version) { throw 'Disabled or wrong-version approval' }
    Add-Type -TypeDefinition $namedKeyCode
    $ownership = [CostFlowSigningOwnership]::new()
    $input = [IO.Path]::GetFullPath($InputRoot)
    $output = [IO.Path]::GetFullPath($OutputRoot)
    # Only literal runner-owned child, never an existing or arbitrary cleanup root.
    $expectedOutput = Join-Path $env:RUNNER_TEMP 'costflow-prepared-signing'
    if ($output -cne [IO.Path]::GetFullPath($expectedOutput) -or (Test-Path -LiteralPath $output)) { throw 'Fresh bounded output required' }
    $context = @{repository=$env:GITHUB_REPOSITORY; event=$env:GITHUB_EVENT_NAME;
        actor=$env:GITHUB_ACTOR; triggering_actor=$env:GITHUB_TRIGGERING_ACTOR;
        attempt=[int]$env:GITHUB_RUN_ATTEMPT; workflow_sha=$env:GITHUB_WORKFLOW_SHA;
        approved_workflow_sha=$env:APPROVED_WORKFLOW_SHA; ref=$env:GITHUB_REF;
        implementation=@{commit=((& git -C $repo rev-parse HEAD).Trim()); tree=((& git -C $repo rev-parse 'HEAD^{tree}').Trim())}}
    if ($LASTEXITCODE -ne 0 -or @(& git -C $repo status --porcelain).Count -ne 0) { throw 'Clean implementation required' }
    [CostFlowSigningNative]::CreateDirectoryExclusive($output); $outputOwned = $true
    Write-NewJson (Join-Path $output 'context.json') $context
    $base = @('--policy', $policyPath, '--policy-sha256', $PolicySha256,
        '--manifest', (Join-Path $input 'unsigned.json'), '--manifest-sha256', $env:FROZEN_UNSIGNED_MANIFEST_SHA256,
        '--artifact-root', (Join-Path $input 'payload'))
    [void](Check-Python (@('input') + $base + @('--source-archive', (Join-Path $input 'source.zip'))))
    [void](Check-Python (@('approval') + $base[0..7] + @('--artifact-root', $input,
        '--approval', $Approval, '--approval-sha256', $ApprovalSha256, '--context', (Join-Path $output 'context.json'),
        '--run', (Join-Path $env:RUNNER_TEMP 'costflow-signing-api/run.json'),
        '--artifact', (Join-Path $env:RUNNER_TEMP 'costflow-signing-api/artifact.json'))))
    if ((Hash-File $approved.signing.signtool_path) -cne $approved.signing.signtool_sha256) { throw 'Native tool hash differs' }
    Add-Type -AssemblyName System.Security.Cryptography.Pkcs
    if (-not ([Security.Cryptography.Pkcs.Rfc3161TimestampToken].GetMethods().Name -contains 'VerifySignatureForSignerInfo')) {
        throw 'Required native timestamp API unavailable'
    }
    $manifest = Get-Content -LiteralPath (Join-Path $input 'unsigned.json') -Raw | ConvertFrom-Json
    $payloadRoot = Join-Path $output 'payload'
    [void](New-Item -ItemType Directory -Path $payloadRoot)
    foreach ($row in $manifest.files) {
        $destination = Join-Path $payloadRoot $row.path
        [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($destination))
        [IO.File]::Copy((Join-Path (Join-Path $input 'payload') $row.path), $destination, $false)
    }
    [void](Check-Python (@('input') + $base[0..7] + @('--artifact-root', $payloadRoot,
        '--source-archive', (Join-Path $input 'source.zip'))))
    # Reject already-signed targets. Third-party signatures remain unchanged.
    foreach ($target in $manifest.sign_targets) {
        if ((Get-AuthenticodeSignature -LiteralPath (Join-Path $payloadRoot $target)).Status -ne 'NotSigned') {
            throw 'Approved owned target must be unsigned'
        }
    }
    $stage = 'private-validation'
    if (-not $encoded -or $encoded.Length -gt 49152 -or -not $password) { throw 'Bounded leaf handoff unavailable' }
    $privateBytes = [Convert]::FromBase64String($encoded); $encoded = $null
    if ($privateBytes.Length -ne $approved.custody.pfx_bytes -or
        (Hash-Bytes $privateBytes) -cne $approved.custody.pfx_sha256) { throw 'Custody bytes differ' }
    $collection = [Security.Cryptography.X509Certificates.X509Certificate2Collection]::new()
    $collection.Import($privateBytes, $password,
        ([Security.Cryptography.X509Certificates.X509KeyStorageFlags]::EphemeralKeySet -bor
         [Security.Cryptography.X509Certificates.X509KeyStorageFlags]::Exportable))
    if ($collection.Count -ne 1 -or -not $collection[0].HasPrivateKey) { throw 'Leaf-only private key required' }
    Check-Leaf $collection[0]
    Check-NativeChain $collection[0] '1.3.6.1.5.5.7.3.3' ([DateTime]::UtcNow)
    $rsa = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($collection[0])
    if ($rsa -isnot [Security.Cryptography.RSACng] -or
        $rsa.Key.Provider.Provider -ne 'Microsoft Software Key Storage Provider') {
        throw 'Only rehearsed software CNG leaf supported'
    }
    $challenge = [Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
    $proof = $rsa.SignData($challenge, [Security.Cryptography.HashAlgorithmName]::SHA256, [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $public = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPublicKey($collection[0])
    try { if (-not $public.VerifyData($challenge, $proof, [Security.Cryptography.HashAlgorithmName]::SHA256,
        [Security.Cryptography.RSASignaturePadding]::Pkcs1)) { throw 'Private key possession failed' } }
    finally { $public.Dispose() }
    # Store availability is checked before any persisted import. No overwrite.
    $store = [Security.Cryptography.X509Certificates.X509Store]::new('My', 'CurrentUser')
    $store.Open([Security.Cryptography.X509Certificates.OpenFlags]::ReadWrite)
    if ($store.Certificates.Find('FindByThumbprint', $policy.signer.thumbprint, $false).Count -ne 0) { throw 'Pre-existing leaf refused' }
    $stage = 'transient-import'
    $keyName = 'CostFlowPrepared-' + [Guid]::NewGuid().ToString('N')
    $keyProvider = [Security.Cryptography.CngProvider]::MicrosoftSoftwareKeyStorageProvider
    if ([Security.Cryptography.CngKey]::Exists($keyName, $keyProvider)) { throw 'Existing key container refused' }
    $pkcs8 = $rsa.ExportPkcs8PrivateKey() # RAM only; separate transient-key approval.
    if ($pkcs8.Length -gt 16384) { throw 'Private blob size limit exceeded' }
    $ownership.Import($pkcs8, $keyName)
    [Array]::Clear($pkcs8, 0, $pkcs8.Length); $pkcs8 = $null
    $ownedKey = $ownership.BorrowKey()
    if ($ownedKey.IsEphemeral -or $ownedKey.IsMachineKey -or $ownedKey.KeyName -cne $keyName -or
        $ownedKey.Provider.Provider -cne $keyProvider.Provider -or
        $ownedKey.ExportPolicy -ne [Security.Cryptography.CngExportPolicies]::None -or -not $ownedKey.UniqueName) {
        throw 'Owned user CNG identity or export policy differs'
    }
    $rsa.Dispose(); $rsa = [Security.Cryptography.RSACng]::new($ownedKey)
    $publicLeaf = [Security.Cryptography.X509Certificates.X509Certificate2]::new($collection[0].RawData)
    try { $leaf = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::CopyWithPrivateKey($publicLeaf, $rsa) }
    finally { $publicLeaf.Dispose() }
    Check-Leaf $leaf
    [Array]::Clear($privateBytes, 0, $privateBytes.Length); $privateBytes = $null; $password = $null
    $ownership.AddCertificate($store.StoreHandle, $leaf.Handle)
    # Read back the exact returned store context, including the named provider
    # association. No thumbprint lookup is used to acquire ownership.
    $storedLeaf = [Security.Cryptography.X509Certificates.X509Certificate2]::new($ownership.CertificateContext)
    $storedRsa = $null
    try {
        Check-Leaf $storedLeaf
        $storedRsa = [Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($storedLeaf)
        if ($storedRsa -isnot [Security.Cryptography.RSACng] -or $storedRsa.Key.UniqueName -cne $ownedKey.UniqueName -or
            $storedRsa.Key.KeyName -cne $keyName -or $storedRsa.Key.IsMachineKey -or
            $storedRsa.Key.Provider.Provider -cne $keyProvider.Provider -or
            $storedRsa.Key.ExportPolicy -ne [Security.Cryptography.CngExportPolicies]::None) {
            throw 'Added certificate/key association differs'
        }
        $identityVerified = $true
    } finally { if ($storedRsa) { $storedRsa.Dispose() }; $storedLeaf.Dispose() }
    $stage = 'signing'
    $signatures = @()
    foreach ($target in $manifest.sign_targets) {
        $path = Join-Path $payloadRoot $target
        $signed = $false
        foreach ($server in $policy.timestamp.servers) {
            # Each retry uses the original approved unsigned byte, no append/resign.
            [IO.File]::Copy((Join-Path (Join-Path $input 'payload') $target), $path, $true)
            $approvedTarget = @($manifest.files | Where-Object { $_.path -ceq $target })
            if ($approvedTarget.Count -ne 1 -or (Get-Item -LiteralPath $path).Length -ne $approvedTarget[0].bytes -or
                (Hash-File $path) -cne $approvedTarget[0].sha256) { throw 'Exact target bytes changed before signing' }
            $code = Invoke-SignTool @('sign', '/sha1', $policy.signer.thumbprint, '/s', 'My', '/fd', 'sha256', '/tr', $server, '/td', 'sha256', $path)
            $attempts += @{path=$target; endpoint=$server; exit_code=$code}
            if ($code -eq 0) { $signed = $true; break }
        }
        if (-not $signed) { throw 'Bounded timestamped signing failed' }
        $stage = 'readback'; $signatures += Read-Signature $path $target; $stage = 'signing'
    }
    $files = @($manifest.files | ForEach-Object {
        $path = Join-Path $payloadRoot $_.path
        @{path=$_.path; bytes=(Get-Item -LiteralPath $path).Length; sha256=(Hash-File $path)}
    })
    $readback = @{schema='costflow.cloud_signing_readback.v1'; source=$policy.source;
        unsigned_manifest_sha256=$env:FROZEN_UNSIGNED_MANIFEST_SHA256; files=$files; signatures=$signatures}
    Write-NewJson (Join-Path $output 'readback.json') $readback
    $readbackHash = Hash-File (Join-Path $output 'readback.json')
    [void](Check-Python @('readback', '--policy', $policyPath, '--policy-sha256', $PolicySha256,
        '--manifest', (Join-Path $output 'readback.json'), '--manifest-sha256', (Hash-File (Join-Path $output 'readback.json')),
        '--artifact-root', $payloadRoot, '--unsigned-manifest', (Join-Path $input 'unsigned.json'),
        '--unsigned-manifest-sha256', $env:FROZEN_UNSIGNED_MANIFEST_SHA256))
    $success = $true; $stage = 'complete'
} catch {
    # Fixed stage only. Never echo native errors, PFX, key names or password.
    $success = $false
} finally {
    # Separate cleanup steps cannot prevent later steps when a dispose/readback
    # fails. Only successful creation handles authorize deletion. No file/directory
    # deletion occurs, including incomplete output; all writes use CreateNew/copy
    # no-overwrite except resetting the already copied public signing target.
    if ($ownership) { $ownership.CleanupCertificate() }
    foreach ($disposable in @($rsa, $leaf, $ownedKey)) {
        if ($disposable) { try { $disposable.Dispose() } catch { $success = $false } }
    }
    if ($ownership) {
        $ownership.CleanupKey()
        try {
            if ($ownership.KeyDeleteSucceeded) { $keyAbsent = -not [Security.Cryptography.CngKey]::Exists($keyName, $keyProvider) }
        } catch { $keyAbsent = $false }
        try {
            if ($ownership.CertificateDeleteSucceeded) {
                $storeAbsent = $store.Certificates.Find('FindByThumbprint', $policy.signer.thumbprint, $false).Count -eq 0
            }
        } catch { $storeAbsent = $false }
    }
    if ($privateBytes) { [Array]::Clear($privateBytes, 0, $privateBytes.Length) }
    if ($pkcs8) { [Array]::Clear($pkcs8, 0, $pkcs8.Length) }
    if ($store) { try { $store.Dispose() } catch { $success = $false } }
    if ($collection) { foreach ($item in $collection) { try { $item.Dispose() } catch { $success = $false } } }
    $encoded = $null; $password = $null; $privateBytes = $null; $pkcs8 = $null
    $cleanupConfirmed = ($ownership -and $ownership.MutationOutcomeKnown -and $ownership.KeyCreated -and
        $ownership.CertificateCreated -and $ownership.KeyDeleteSucceeded -and $ownership.CertificateDeleteSucceeded -and
        $identityVerified -and $keyAbsent -and $storeAbsent)
    if ($outputOwned) {
        $receipt = @{schema='costflow.prepared_signing_result.v2'; stage=$stage;
            succeeded=($success -and $cleanupConfirmed); release_qualified=$false; promotion_allowed=$false;
            source=$policy.source; approval_sha256=$ApprovalSha256; unsigned_manifest_sha256=$env:FROZEN_UNSIGNED_MANIFEST_SHA256;
            readback_sha256=$readbackHash; attempts=$attempts;
            cleanup=@{certificate_absent=$storeAbsent; key_container_absent=$keyAbsent;
                mutation_outcome_known=($ownership -and $ownership.MutationOutcomeKnown);
                key_creation_confirmed=($ownership -and $ownership.KeyCreated);
                certificate_creation_confirmed=($ownership -and $ownership.CertificateCreated);
                key_handle_delete_succeeded=($ownership -and $ownership.KeyDeleteSucceeded);
                certificate_context_delete_succeeded=($ownership -and $ownership.CertificateDeleteSucceeded);
                ownership_identity_verified=$identityVerified;
                script_private_blob_file_created=$false; buffer_clear_attempted=$true; secret_references_released=$true;
                abrupt_termination_proved=$false}}
        Write-NewJson (Join-Path $output 'result.json') $receipt
    }
}
if (-not $success -or -not $cleanupConfirmed) {
    Write-Host 'Prepared signing failed or cleanup unverified; publication blocked'
    exit 2
}
Write-Host 'Prepared signing readback and cleanup complete; release qualification remains pending'
exit 0
