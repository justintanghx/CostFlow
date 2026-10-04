<# Offline only: compile the production owner, inject a fake native API, and
   exercise failure/cancellation. Never construct its Windows API or call any
   native key/store function. Public synthetic bytes and ordinary temp files. #>
param([string]$Helper, [string]$Scratch)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$source = [IO.File]::ReadAllText($Helper)
$code = [regex]::Match($source, "(?s)\`$namedKeyCode = @'\r?\n(.*?)\r?\n'@").Groups[1].Value
if (-not $code) { throw 'Production owner source missing' }
$nativeSource = [IO.File]::ReadAllText((Join-Path (Split-Path -Parent $Helper) 'Invoke-SigningNativeRehearsal.ps1'))
$nativeProbe = [regex]::Match($nativeSource, "(?s)\`$probeCode = @'\r?\n(.*?)\r?\n'@").Groups[1].Value
if (-not $nativeProbe) { throw 'Actual fixture guard source missing' }
$probe = @'
using System;
using System.Collections.Generic;
public sealed class FakeSigningNative : ICostFlowSigningNative {
    public readonly string Mode;
    public bool ForeignKeyAlive=true, ForeignCertificateAlive=true, NewKeyAlive, NewCertificateAlive;
    public readonly List<long> KeyDeletes=new List<long>(), CertificateDeletes=new List<long>(), KeyFrees=new List<long>();
    public int Creates, Loads, Policies, Adds, Finalizes, ProviderFrees;
    public int? ProviderOpenStatus { get; private set; }
    public int? NativeCreateStatus { get; private set; }
    public int? ProviderFreeStatus { get; private set; }
    public FakeSigningNative(string mode) { Mode=mode; }
    public int Create(string name, out IntPtr key) {
        Creates++; ProviderOpenStatus=0; key=IntPtr.Zero;
        NativeCreateStatus=Mode.StartsWith("key_collision") ? unchecked((int)0x8009000f) : Mode.StartsWith("key_failure") ? 7 : 0;
        if (Mode=="provider_failure_collision" || Mode=="missing_create_collision") {
            ProviderOpenStatus=Mode=="provider_failure_collision" ? unchecked((int)0x8009000f) : 0;
            NativeCreateStatus=null; return unchecked((int)0x8009000f);
        }
        if (Mode=="inconsistent_create_success") { NativeCreateStatus=7; key=(IntPtr)9; return 0; }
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
    public int LoadPrivateBlob(IntPtr key,byte[] input) {
        Loads++;
        if(key!=(IntPtr)11 || !NewKeyAlive) throw new InvalidOperationException("No created context");
        if(Mode=="blob_failure" || Mode=="borrow_unfinalized" || Mode=="add_unfinalized") return 7;
        if(Mode=="blob_cancellation") throw new OperationCanceledException("PRIVATE_DIAGNOSTIC_MUST_NOT_APPEAR");
        return 0;
    }
    public int SetNoExport(IntPtr key) {
        Policies++;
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
        if (Mode=="key_delete_failure" || Mode=="key_free_throw" || Mode=="key_free_failure") return 7;
        NewKeyAlive=false; return 0;
    }
    public int FreeKey(IntPtr key) {
        KeyFrees.Add(key.ToInt64());
        if (Mode=="key_free_failure") return 7;
        if (Mode=="key_free_throw") throw new OperationCanceledException();
        return 0;
    }
    public int ReleaseProvider() {
        ProviderFrees++;
        if(Mode=="provider_free_throw") throw new OperationCanceledException("PRIVATE_DIAGNOSTIC_MUST_NOT_APPEAR");
        ProviderFreeStatus=Mode=="provider_free_failure" ? 7 : 0;
        return ProviderFreeStatus.Value;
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
    public bool DeleteCertificate(IntPtr added,out int error) {
        error=0;
        CertificateDeletes.Add(added.ToInt64());
        if (added==(IntPtr)19) ForeignCertificateAlive=false;
        if (Mode=="certificate_delete_throw") { NewCertificateAlive=false; throw new OperationCanceledException(); }
        if (Mode=="certificate_delete_failure") { error=7; return false; } // context consumed; entry remains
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
                Require(api.Creates==1 && api.Loads==1 && api.Adds==1);
            }
        } catch {
            rejected=true;
            if(mode=="borrow_unfinalized") {
                bool guard=false; try { owner.BorrowKey(); } catch(InvalidOperationException) { guard=true; }
                Require(guard);
                Require(api.Finalizes==0);
            }
            if(mode=="add_unfinalized") {
                bool guard=false; try { owner.AddCertificate((IntPtr)1,(IntPtr)2); } catch(InvalidOperationException) { guard=true; }
                Require(guard);
                Require(api.Adds==0);
            }
        }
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
        bool invalidCreate=mode=="provider_failure_collision" || mode=="missing_create_collision" || mode=="inconsistent_create_success";
        bool keyAcquired=!(invalidCreate || mode.StartsWith("key_collision") || mode.StartsWith("key_failure") || mode=="key_success_null" || mode=="key_partial_throw");
        bool certificateAcquired=keyAcquired && !(mode.StartsWith("blob_") || mode.EndsWith("unfinalized") || mode.StartsWith("policy_") || mode.StartsWith("finalize_") || mode.StartsWith("store_")
            || mode=="after_import_cancellation" || mode=="borrow_failure");
        Require(owner.KeyCreated==keyAcquired && owner.CertificateCreated==certificateAcquired);
        bool known=!(invalidCreate || mode=="key_collision_handle" || mode.StartsWith("key_failure") || mode=="key_success_null" || mode=="key_partial_throw"
            || mode=="store_collision_handle" || mode.StartsWith("store_failure") || mode.StartsWith("store_partial") || mode=="store_success_null");
        Require(owner.MutationOutcomeKnown==known);
        bool keyDeleted=keyAcquired && mode!="abrupt_cancellation" && mode!="key_delete_failure" && mode!="key_delete_throw" && mode!="key_free_throw" && mode!="key_free_failure";
        bool certificateDeleted=certificateAcquired && mode!="abrupt_cancellation" && !mode.StartsWith("certificate_delete_");
        Require(owner.KeyDeleteSucceeded==keyDeleted && owner.CertificateDeleteSucceeded==certificateDeleted);
        Require(api.KeyDeletes.Count==(keyAcquired && mode!="abrupt_cancellation" ? 1 : 0));
        Require(api.CertificateDeletes.Count==(certificateAcquired && mode!="abrupt_cancellation" ? 1 : 0));
        Require(api.KeyFrees.Count==(mode=="key_delete_failure" || mode=="key_free_throw" || mode=="key_free_failure" ? 1 : 0));
        bool providerReleased=mode!="abrupt_cancellation" && mode!="key_delete_throw" && mode!="key_free_throw" && mode!="key_free_failure" && known;
        // Unknown store outcome still leaves an exclusively created known key.
        if(mode.StartsWith("store_")) providerReleased=true;
        Require(api.ProviderFrees==(providerReleased ? 1 : 0));
        Require(owner.ProviderReleaseSucceeded==(providerReleased && mode!="provider_free_failure" && mode!="provider_free_throw"));
        if(!keyAcquired) Require(api.Loads==0 && api.Policies==0 && api.Finalizes==0);
        if(mode.StartsWith("blob_") || mode.EndsWith("unfinalized")) Require(api.Policies==0 && api.Finalizes==0 && !owner.KeyFinalized);
        if(mode=="success") {
            Require(owner.Codes.Create=="0x00000000" && owner.Codes.LoadPrivateBlob=="0x00000000" &&
                owner.Codes.KeyDelete=="0x00000000" && owner.Codes.KeyFree==null &&
                owner.Codes.ProviderFree=="0x00000000" && owner.Codes.CertificateDeleteError=="0x00000000");
        }
        if(mode=="key_collision") Require(owner.Codes.Create=="0x8009000F" && owner.Codes.LoadPrivateBlob==null && owner.Codes.KeyDelete==null);
        if(mode=="key_free_failure") Require(owner.Codes.KeyDelete=="0x00000007" && owner.Codes.KeyFree=="0x00000007" && owner.Codes.ProviderFree==null && !owner.KeyDeleteSucceeded);
        if(mode=="blob_cancellation") Require(owner.Codes.ExceptionOperations.Length==1 && owner.Codes.ExceptionOperations[0]=="load_private_blob");
        if (mode.StartsWith("policy_")) Require(api.Finalizes==0);
        if (mode=="success" || mode=="repeat_acquisition" || mode=="abrupt_cancellation" || mode.StartsWith("provider_free")) Require(!rejected);
        else Require(rejected || mode.Contains("delete") || mode.StartsWith("key_free"));
        if (mode=="abrupt_cancellation") Require(api.NewKeyAlive && api.NewCertificateAlive);
        if (mode=="key_partial_throw" || mode=="key_success_null") Require(api.NewKeyAlive && !owner.KeyDeleteSucceeded);
        if (mode.StartsWith("store_partial") || mode=="store_success_null") Require(api.NewCertificateAlive && !owner.CertificateDeleteSucceeded);
        return true;
    }
}
// RSA base + fixed artificial arrays only. No RSA.Create/import/generation/native call.
public sealed class OfflineRsa : System.Security.Cryptography.RSA {
    public System.Security.Cryptography.RSAParameters Parameters;
    public override int KeySize { get { return 2048; } set { throw new NotSupportedException(); } }
    public override System.Security.Cryptography.RSAParameters ExportParameters(bool includePrivateParameters) { return Parameters; }
    public override void ImportParameters(System.Security.Cryptography.RSAParameters p) { throw new NotSupportedException(); }
    public override byte[] Encrypt(byte[] p,System.Security.Cryptography.RSAEncryptionPadding x) { throw new NotSupportedException(); }
    public override byte[] Decrypt(byte[] p,System.Security.Cryptography.RSAEncryptionPadding x) { throw new NotSupportedException(); }
    public override byte[] SignHash(byte[] h,System.Security.Cryptography.HashAlgorithmName n,System.Security.Cryptography.RSASignaturePadding p) { throw new NotSupportedException(); }
    public override bool VerifyHash(byte[] h,byte[] s,System.Security.Cryptography.HashAlgorithmName n,System.Security.Cryptography.RSASignaturePadding p) { throw new NotSupportedException(); }
}
public static class BlobProbe {
    static byte[] Fill(int n,byte value) { var a=new byte[n]; Array.Fill(a,value); a[1]=(byte)(value+1); a[n-1]=(byte)(value+2); return a; }
    static System.Security.Cryptography.RSAParameters Parameters() { return new System.Security.Cryptography.RSAParameters {
        Exponent=new byte[]{1,0,1},Modulus=Fill(256,0xA1),P=Fill(128,0xB2),Q=Fill(128,0xC3),
        D=Fill(256,0xD4),DP=Fill(128,0xE5),DQ=Fill(128,0xF6),InverseQ=Fill(128,0xA7)}; }
    public static bool Run(string mode) {
        var p=Parameters(); var rsa=new OfflineRsa {Parameters=p}; byte[] blob=null;
        try {
            if(mode=="rsa_blob_format") {
                blob=CostFlowRsaPrivateBlob.Encode(p,2048);
                if(blob.Length!=539 || BitConverter.ToUInt32(blob,0)!=0x32415352 ||
                    BitConverter.ToUInt32(blob,4)!=2048 || BitConverter.ToUInt32(blob,8)!=3 ||
                    BitConverter.ToUInt32(blob,12)!=256 || BitConverter.ToUInt32(blob,16)!=128 ||
                    BitConverter.ToUInt32(blob,20)!=128 || blob[24]!=1 || blob[27]!=0xA1 ||
                    blob[28]!=0xA2 || blob[282]!=0xA3 || blob[283]!=0xB2 || blob[284]!=0xB3 ||
                    blob[410]!=0xB4 || blob[411]!=0xC3 || blob[412]!=0xC4 || blob[538]!=0xC5) return false;
            } else if(mode=="rsa_blob_bounds") {
                foreach(int bits in new[]{0,1024,2049,32768}) {
                    bool rejected=false; try { CostFlowRsaPrivateBlob.Encode(p,bits); } catch(InvalidOperationException) { rejected=true; }
                    if(!rejected) return false;
                }
            } else {
                if(mode=="rsa_parameter_clear_failure") rsa.Parameters.P=null;
                bool rejected=false; try { blob=CostFlowRsaPrivateBlob.Export(rsa); } catch(InvalidOperationException) { rejected=true; }
                if(rejected!=(mode=="rsa_parameter_clear_failure")) return false;
                if(!rejected && (blob[283]!=0xB2 || blob[411]!=0xC3)) return false;
                foreach(var a in new[]{rsa.Parameters.Exponent,rsa.Parameters.Modulus,rsa.Parameters.P,rsa.Parameters.Q,
                    rsa.Parameters.D,rsa.Parameters.DP,rsa.Parameters.DQ,rsa.Parameters.InverseQ})
                    if(a!=null && Array.Exists(a,b=>b!=0)) return false;
            }
            return true;
        } finally { if(blob!=null) System.Security.Cryptography.CryptographicOperations.ZeroMemory(blob); rsa.Dispose(); }
    }
}
public static class NativeCollisionGuardProbe {
    public static bool Run(string mode) {
        bool expectedCollision=mode=="key_collision", returnedHandle=mode=="success";
        var fake=new FakeSigningNative(mode);
        var api=new CostFlowNativeRehearsal.TrackedNative("key_collision",fake);
        var owner=new CostFlowSigningOwnership(api);
        bool rejected=false;
        try { owner.Import(new byte[]{1,2,3},"synthetic-name"); } catch { rejected=true; }
        finally { owner.CleanupCertificate(); owner.CleanupKey(); }
        return rejected && !owner.KeyCreated && fake.ForeignKeyAlive && fake.ForeignCertificateAlive &&
            fake.Loads==0 && fake.Policies==0 && fake.Finalizes==0 && fake.KeyDeletes.Count==0 && fake.KeyFrees.Count==0 &&
            api.UnexpectedCollisionReturn==!expectedCollision && api.CreateHandleReturned==returnedHandle &&
            api.UnderlyingCreateCode==(expectedCollision ? "0x8009000F" : returnedHandle ? "0x00000000" : null) &&
            owner.MutationOutcomeKnown==expectedCollision && fake.ProviderFrees==(expectedCollision ? 1 : 0);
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
Add-Type -TypeDefinition ($code + "`nnamespace CostFlowNativeRehearsal {`n" + $nativeProbe + "`n}`nnamespace CostFlowOfflineProbe {`n" + $probe + "`n}")
$cases = @('success', 'key_collision', 'key_collision_handle', 'key_failure', 'key_failure_handle',
    'key_success_null', 'key_partial_throw', 'policy_failure', 'policy_cancellation', 'finalize_failure',
    'finalize_cancellation', 'after_import_cancellation', 'borrow_failure', 'store_collision',
    'store_collision_handle', 'store_failure', 'store_failure_handle', 'store_partial_failure',
    'store_partial_throw', 'store_success_null', 'after_add_cancellation', 'identity_failure',
    'certificate_delete_failure', 'certificate_delete_throw', 'key_delete_failure', 'key_delete_throw',
    'key_free_throw', 'repeat_acquisition', 'abrupt_cancellation', 'blob_failure', 'blob_cancellation',
    'key_free_failure', 'provider_free_failure', 'provider_free_throw', 'borrow_unfinalized', 'add_unfinalized',
    'provider_failure_collision', 'missing_create_collision', 'inconsistent_create_success')
$results = [ordered]@{}
foreach ($case in $cases) { $results[$case] = [CostFlowOfflineProbe.SigningOwnershipProbe]::Run($case) }
foreach ($case in @('rsa_blob_format', 'rsa_blob_bounds', 'rsa_parameter_clear_success', 'rsa_parameter_clear_failure')) {
    $results[$case] = [CostFlowOfflineProbe.BlobProbe]::Run($case)
}
$results['native_collision_unexpected_success_stopped'] = [CostFlowOfflineProbe.NativeCollisionGuardProbe]::Run('success')
$results['native_collision_expected_rejection_preserves_fixture'] = [CostFlowOfflineProbe.NativeCollisionGuardProbe]::Run('key_collision')
$results['native_collision_provider_error_rejected'] = [CostFlowOfflineProbe.NativeCollisionGuardProbe]::Run('provider_failure_collision')
$results['native_collision_missing_create_rejected'] = [CostFlowOfflineProbe.NativeCollisionGuardProbe]::Run('missing_create_collision')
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
foreach ($name in @('Get-SigningExceptionType','Add-SigningCleanupFailure')) {
    $function = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
}
$clearFinally = $ast.Find({ param($node) $node -is [Management.Automation.Language.TryStatementAst] -and
    $node.Finally -and $node.Finally.Extent.Text.Contains('if ($nativePrivateBlob)') }, $true).Finally.Extent.Text
foreach ($disposeFailure in @($false, $true)) {
    # Execute only the real cleanup finally with ordinary public byte arrays and
    # one disposable double. No owner, key, RSA, store or signing body is invoked.
    $ownership=$null; $leaf=$null; $ownedKey=$null; $store=$null; $collection=$null
    $rsa=[pscustomobject]@{Fail=$disposeFailure}
    $rsa | Add-Member ScriptMethod Dispose { if ($this.Fail) { throw 'synthetic dispose failure' } }
    $privateBytes=[byte[]]@(1,2,3); $nativePrivateBlob=[byte[]]@(4,5,6)
    $privateAlias=$privateBytes; $nativeAlias=$nativePrivateBlob
    $encoded='public fake reference'; $password='public fake reference'; $outputOwned=$false
    $success=$true; $identityVerified=$false; $keyAbsent=$false; $storeAbsent=$false
    $diagnosticState=@{cleanup_errors=@();cleanup_errors_truncated=$false}
    . ([scriptblock]::Create($clearFinally.Substring(1,$clearFinally.Length-2)))
    $case=if ($disposeFailure) { 'actual_private_buffers_clear_dispose_failure' } else { 'actual_private_buffers_clear_success' }
    $results[$case]=@($privateAlias | Where-Object { $_ -ne 0 }).Count -eq 0 -and
        @($nativeAlias | Where-Object { $_ -ne 0 }).Count -eq 0 -and $null -eq $privateBytes -and
        $null -eq $nativePrivateBlob -and $null -eq $encoded -and $null -eq $password -and $success -eq (-not $disposeFailure)
}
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
