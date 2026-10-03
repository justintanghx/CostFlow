<# Offline only: compile the production owner, inject a fake native API, and
   exercise failure/cancellation. Never construct its Windows API or call any
   native key/store function. Public synthetic bytes and ordinary temp files. #>
param([string]$Helper, [string]$Scratch)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$source = [IO.File]::ReadAllText($Helper)
$code = [regex]::Match($source, "(?s)\`$namedKeyCode = @'\r?\n(.*?)\r?\n'@").Groups[1].Value
if (-not $code) { throw 'Production owner source missing' }
$probe = @'
using System;
using System.Collections.Generic;
public sealed class FakeSigningNative : ICostFlowSigningNative {
    public readonly string Mode;
    public bool ForeignKeyAlive=true, ForeignCertificateAlive=true, NewKeyAlive, NewCertificateAlive;
    public readonly List<long> KeyDeletes=new List<long>(), CertificateDeletes=new List<long>(), KeyFrees=new List<long>();
    public int Imports, Adds, Finalizes;
    public FakeSigningNative(string mode) { Mode=mode; }
    public int Import(byte[] input, string name, out IntPtr key) {
        Imports++; key=IntPtr.Zero;
        if (Mode=="key_collision") return unchecked((int)0x8009000f);
        if (Mode=="key_collision_handle") { key=(IntPtr)9; return unchecked((int)0x8009000f); }
        if (Mode=="key_failure_handle") { key=(IntPtr)9; return 7; }
        if (Mode=="key_failure") return 7;
        NewKeyAlive=true;
        if (Mode=="key_success_null") return 0;
        key=(IntPtr)11;
        if (Mode=="key_partial_throw") throw new OperationCanceledException();
        return 0;
    }
    public int SetNoExport(IntPtr key) {
        if (Mode=="policy_failure") return 7;
        if (Mode=="policy_cancellation") throw new OperationCanceledException();
        return 0;
    }
    public int FinalizeKey(IntPtr key) {
        Finalizes++;
        if (Mode=="finalize_failure") return 7;
        if (Mode=="finalize_cancellation") throw new OperationCanceledException();
        return 0;
    }
    public int DeleteKey(IntPtr key) {
        KeyDeletes.Add(key.ToInt64());
        if (key==(IntPtr)9) ForeignKeyAlive=false;
        if (Mode=="key_delete_throw") { NewKeyAlive=false; throw new OperationCanceledException(); }
        if (Mode=="key_delete_failure" || Mode=="key_free_throw") return 7;
        NewKeyAlive=false; return 0;
    }
    public int FreeKey(IntPtr key) {
        KeyFrees.Add(key.ToInt64());
        if (Mode=="key_free_throw") throw new OperationCanceledException();
        return 0;
    }
    public bool AddCertificate(IntPtr store, IntPtr leaf, out IntPtr added, out int error) {
        Adds++; added=IntPtr.Zero; error=0;
        if (Mode=="store_collision" || Mode=="store_collision_handle") {
            if (Mode.EndsWith("handle")) added=(IntPtr)19;
            error=unchecked((int)0x80092005); return false;
        }
        if (Mode=="store_failure") { error=7; return false; }
        if (Mode=="store_failure_handle") { added=(IntPtr)19; error=7; return false; }
        NewCertificateAlive=true;
        if (Mode=="store_success_null") return true;
        added=(IntPtr)21;
        if (Mode=="store_partial_failure") { error=7; return false; }
        if (Mode=="store_partial_throw") throw new OperationCanceledException();
        return true;
    }
    public bool DeleteCertificate(IntPtr added) {
        CertificateDeletes.Add(added.ToInt64());
        if (added==(IntPtr)19) ForeignCertificateAlive=false;
        if (Mode=="certificate_delete_throw") { NewCertificateAlive=false; throw new OperationCanceledException(); }
        if (Mode=="certificate_delete_failure") return false; // context consumed; entry remains
        NewCertificateAlive=false; return true;
    }
}
public static class SigningOwnershipProbe {
    static void Require(bool yes) { if (!yes) throw new InvalidOperationException("Offline ownership assertion failed"); }
    public static bool Run(string mode) {
        var api=new FakeSigningNative(mode);
        var owner=new CostFlowSigningOwnership(api); // assigned before either mutation
        bool rejected=false;
        try {
            owner.Import(new byte[]{1,2,3}, "synthetic-name"); // NOT a real private blob
            if (mode=="after_import_cancellation" || mode=="borrow_failure") throw new OperationCanceledException();
            owner.AddCertificate((IntPtr)1, (IntPtr)2);
            if (mode=="after_add_cancellation" || mode=="identity_failure") throw new OperationCanceledException();
            if (mode=="repeat_acquisition") {
                try { owner.Import(new byte[]{1}, "another-name"); Require(false); } catch (InvalidOperationException) { }
                try { owner.AddCertificate((IntPtr)1, (IntPtr)2); Require(false); } catch (InvalidOperationException) { }
                Require(api.Imports==1 && api.Adds==1);
            }
        } catch { rejected=true; }
        finally {
            if (mode!="abrupt_cancellation") {
                owner.CleanupCertificate(); owner.CleanupKey();
                owner.CleanupCertificate(); owner.CleanupKey(); // must be idempotent even after failure
            }
        }
        Require(api.ForeignKeyAlive && api.ForeignCertificateAlive);
        Require(api.KeyDeletes.TrueForAll(handle=>handle==11) && api.CertificateDeletes.TrueForAll(handle=>handle==21));
        Require(api.KeyFrees.TrueForAll(handle=>handle==11));
        Require(api.KeyDeletes.Count<=1 && api.CertificateDeletes.Count<=1 && api.KeyFrees.Count<=1);
        bool keyAcquired=!(mode.StartsWith("key_collision") || mode.StartsWith("key_failure") || mode=="key_success_null" || mode=="key_partial_throw");
        bool certificateAcquired=keyAcquired && !(mode.StartsWith("policy_") || mode.StartsWith("finalize_") || mode.StartsWith("store_")
            || mode=="after_import_cancellation" || mode=="borrow_failure");
        Require(owner.KeyCreated==keyAcquired && owner.CertificateCreated==certificateAcquired);
        bool known=!(mode=="key_collision_handle" || mode.StartsWith("key_failure") || mode=="key_success_null" || mode=="key_partial_throw"
            || mode=="store_collision_handle" || mode.StartsWith("store_failure") || mode.StartsWith("store_partial") || mode=="store_success_null");
        Require(owner.MutationOutcomeKnown==known);
        bool keyDeleted=keyAcquired && mode!="abrupt_cancellation" && mode!="key_delete_failure" && mode!="key_delete_throw" && mode!="key_free_throw";
        bool certificateDeleted=certificateAcquired && mode!="abrupt_cancellation" && !mode.StartsWith("certificate_delete_");
        Require(owner.KeyDeleteSucceeded==keyDeleted && owner.CertificateDeleteSucceeded==certificateDeleted);
        Require(api.KeyDeletes.Count==(keyAcquired && mode!="abrupt_cancellation" ? 1 : 0));
        Require(api.CertificateDeletes.Count==(certificateAcquired && mode!="abrupt_cancellation" ? 1 : 0));
        Require(api.KeyFrees.Count==(mode=="key_delete_failure" || mode=="key_free_throw" ? 1 : 0));
        if (mode.StartsWith("policy_")) Require(api.Finalizes==0);
        if (mode=="success" || mode=="repeat_acquisition" || mode=="abrupt_cancellation") Require(!rejected);
        else Require(rejected || mode.Contains("delete") || mode=="key_free_throw");
        if (mode=="abrupt_cancellation") Require(api.NewKeyAlive && api.NewCertificateAlive);
        if (mode=="key_partial_throw" || mode=="key_success_null") Require(api.NewKeyAlive && !owner.KeyDeleteSucceeded);
        if (mode.StartsWith("store_partial") || mode=="store_success_null") Require(api.NewCertificateAlive && !owner.CertificateDeleteSucceeded);
        return true;
    }
}
public static class CancellationProbe {
    public static FakeSigningNative Api;
    public static CostFlowSigningOwnership Owner;
    public static readonly System.Threading.ManualResetEventSlim Ready=new System.Threading.ManualResetEventSlim(false);
    public static void Reset() {
        Ready.Reset(); Api=new FakeSigningNative("success"); Owner=new CostFlowSigningOwnership(Api);
    }
    public static bool Verify(bool added) {
        return Api.ForeignKeyAlive && Api.ForeignCertificateAlive && Owner.KeyCreated && Owner.KeyDeleteSucceeded
            && Api.KeyDeletes.Count==1 && Api.KeyDeletes[0]==11 && Owner.CertificateCreated==added
            && Owner.CertificateDeleteSucceeded==added && Api.CertificateDeletes.Count==(added ? 1 : 0)
            && (!added || Api.CertificateDeletes[0]==21);
    }
}
'@
Add-Type -TypeDefinition ($code + "`nnamespace CostFlowOfflineProbe {`n" + $probe + "`n}")
$cases = @('success', 'key_collision', 'key_collision_handle', 'key_failure', 'key_failure_handle',
    'key_success_null', 'key_partial_throw', 'policy_failure', 'policy_cancellation', 'finalize_failure',
    'finalize_cancellation', 'after_import_cancellation', 'borrow_failure', 'store_collision',
    'store_collision_handle', 'store_failure', 'store_failure_handle', 'store_partial_failure',
    'store_partial_throw', 'store_success_null', 'after_add_cancellation', 'identity_failure',
    'certificate_delete_failure', 'certificate_delete_throw', 'key_delete_failure', 'key_delete_throw',
    'key_free_throw', 'repeat_acquisition', 'abrupt_cancellation')
$results = [ordered]@{}
foreach ($case in $cases) { $results[$case] = [CostFlowOfflineProbe.SigningOwnershipProbe]::Run($case) }
# Actual PowerShell pipeline cancellation, still using only fake native APIs.
# The finally shape matches the runner; Stop must not lose a successful handle.
foreach ($added in @($false, $true)) {
    [CostFlowOfflineProbe.CancellationProbe]::Reset()
    $pipeline = [powershell]::Create()
    try {
        [void]$pipeline.AddScript({
            param($Add)
            $owner = [CostFlowOfflineProbe.CancellationProbe]::Owner
            try {
                $owner.Import([byte[]]@(1, 2, 3), 'synthetic-name')
                if ($Add) { $owner.AddCertificate([IntPtr]1, [IntPtr]2) }
                [CostFlowOfflineProbe.CancellationProbe]::Ready.Set()
                while ($true) { Start-Sleep -Milliseconds 50 }
            } finally { $owner.CleanupCertificate(); $owner.CleanupKey() }
        }).AddArgument($added)
        $pending = $pipeline.BeginInvoke()
        if (-not [CostFlowOfflineProbe.CancellationProbe]::Ready.Wait(5000)) { throw 'Offline cancellation setup timed out' }
        $pipeline.Stop()
        try { [void]$pipeline.EndInvoke($pending) } catch [Management.Automation.PipelineStoppedException] { }
        $name = if ($added) { 'powershell_stop_after_add' } else { 'powershell_stop_after_import' }
        $results[$name] = [CostFlowOfflineProbe.CancellationProbe]::Verify($added)
    } finally { $pipeline.Dispose() }
}
# Load ONLY the existing public JSON writer function; do not execute the helper.
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseInput($source, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Helper parse rejected' }
$writer = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Write-NewJson' }, $true)
. ([scriptblock]::Create($writer.Extent.Text))
$existing = Join-Path $Scratch 'existing-public.json'
[IO.File]::WriteAllText($existing, 'pre-existing file')
$failed = $false
try { Write-NewJson $existing @{synthetic=$true} } catch { $failed = $true }
$results['existing_file_collision'] = $failed -and [IO.File]::ReadAllText($existing) -ceq 'pre-existing file'
$new = Join-Path $Scratch 'new-public.json'
Write-NewJson $new @{synthetic=$true}
$failed = $false
try { Write-NewJson $new @{replaced=$true} } catch { $failed = $true }
$results['repeated_file_write'] = $failed -and ([IO.File]::ReadAllText($new) | ConvertFrom-Json).synthetic
$results | ConvertTo-Json -Compress
