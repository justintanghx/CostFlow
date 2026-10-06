// Public certificate custody only. The native API is constructed solely by the
// hosted Windows adapter; offline tests inject a fake API and never open stores.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Security.Cryptography.X509Certificates;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
#pragma warning disable SYSLIB0057 // Public DER only; retain compatibility with older Windows PowerShell.

namespace CostFlow.SigningTrust {
public sealed class RootRow {
    public readonly string Sha256, Issuer, Serial;
    public RootRow(string sha256, string issuer, string serial) { Sha256=sha256; Issuer=issuer; Serial=serial; }
    public static RootRow FromDer(byte[] der) {
        using(var hash=SHA256.Create()) using(var cert=new X509Certificate2(der)) {
            return new RootRow(BitConverter.ToString(hash.ComputeHash(der)).Replace("-", "").ToLowerInvariant(),
                Convert.ToBase64String(cert.IssuerName.RawData), cert.SerialNumber);
        }
    }
}
public interface IRootApi {
    RootRow[] Snapshot();
    bool AddNew(byte[] der, out IntPtr context, out int error);
    byte[] ContextDer(IntPtr context);
    bool DeleteOwnedContext(IntPtr context, out int error); // consumes this context, even on failure
    bool Close();
}
public sealed class OwnedRoot {
    readonly IRootApi api; readonly RootRow expected; readonly byte[] der;
    RootRow[] before; IntPtr owned; bool opened, attempted, closed;
    public bool Preexisting, Created, MutationKnown=true, DeleteSucceeded, IntroducedAbsent, BaselinePreserved, Closed;
    public bool? AddSucceeded; public int? AddError, DeleteError;
    public bool CleanupConfirmed { get { return closed && MutationKnown && IntroducedAbsent && BaselinePreserved && Closed; } }
    public OwnedRoot(IRootApi api, RootRow expected, byte[] der) { this.api=api; this.expected=expected; this.der=der; }
    static string[] Pins(RootRow[] rows) { return rows.Select(x=>x.Sha256).OrderBy(x=>x,StringComparer.Ordinal).ToArray(); }
    public void Acquire() {
        if(opened || attempted || closed) throw new InvalidOperationException(); opened=true;
        before=api.Snapshot();
        if(before.Any(x=>x.Issuer==expected.Issuer && x.Serial==expected.Serial && x.Sha256!=expected.Sha256)) throw new InvalidOperationException();
        if(before.Any(x=>x.Sha256==expected.Sha256)) { Preexisting=true; return; }
        attempted=true; IntPtr added=IntPtr.Zero; int error=0; bool ok=false;
        try { ok=api.AddNew(der,out added,out error); AddSucceeded=ok; AddError=error; }
        catch { MutationKnown=false; throw; }
        if(!ok || added==IntPtr.Zero || error!=0) {
            // Never delete or acquire an unexpected failure handle. It may be
            // foreign, and unknown partial mutation cannot qualify cleanup.
            MutationKnown=false; throw new InvalidOperationException();
        }
        byte[] actual;
        try { actual=api.ContextDer(added); }
        catch { MutationKnown=false; throw; }
        if(!actual.SequenceEqual(der)) { MutationKnown=false; throw new InvalidOperationException(); }
        owned=added; Created=true;
        var after=api.Snapshot(); var expectedPins=Pins(before).Concat(new[]{expected.Sha256}).OrderBy(x=>x,StringComparer.Ordinal).ToArray();
        if(!Pins(after).SequenceEqual(expectedPins)) throw new InvalidOperationException();
    }
    public void Cleanup() {
        if(closed) return; closed=true;
        if(Created && owned!=IntPtr.Zero) {
            IntPtr captured=owned; owned=IntPtr.Zero;
            try { int error; DeleteSucceeded=api.DeleteOwnedContext(captured,out error); DeleteError=error;
                if(!DeleteSucceeded || error!=0) MutationKnown=false;
            } catch { MutationKnown=false; }
        }
        try {
            var after=api.Snapshot();
            IntroducedAbsent=!Created || (DeleteSucceeded && !after.Any(x=>x.Sha256==expected.Sha256));
            BaselinePreserved=before!=null && Pins(before).SequenceEqual(Pins(after));
        } catch { MutationKnown=false; }
        try { Closed=api.Close(); if(!Closed) MutationKnown=false; } catch { MutationKnown=false; }
    }
}
public sealed class WindowsCurrentUserRoot : IRootApi {
    IntPtr store;
    [StructLayout(LayoutKind.Sequential)] struct CertContext { internal uint Encoding; internal IntPtr Encoded; internal uint Length; internal IntPtr Info, Store; }
    [DllImport("crypt32.dll", CharSet=CharSet.Unicode, ExactSpelling=true, SetLastError=true)] static extern IntPtr CertOpenStore(IntPtr provider,uint encoding,IntPtr crypto,uint flags,string name);
    [DllImport("crypt32.dll",SetLastError=true)] static extern IntPtr CertEnumCertificatesInStore(IntPtr store,IntPtr previous);
    [DllImport("crypt32.dll",SetLastError=true)] static extern bool CertAddEncodedCertificateToStore(IntPtr store,uint encoding,byte[] der,uint size,uint disposition,out IntPtr added);
    [DllImport("crypt32.dll",SetLastError=true)] static extern bool CertDeleteCertificateFromStore(IntPtr cert);
    [DllImport("crypt32.dll",SetLastError=true)] static extern bool CertFreeCertificateContext(IntPtr cert);
    [DllImport("crypt32.dll",SetLastError=true)] static extern bool CertCloseStore(IntPtr store,uint flags);
    public WindowsCurrentUserRoot() {
        // CERT_STORE_PROV_SYSTEM_W, CURRENT_USER, OPEN_EXISTING. No machine store.
        Console.WriteLine("Public root stage: open CurrentUser Root begin");
        store=CertOpenStore((IntPtr)10,0,IntPtr.Zero,0x00010000|0x00004000,"Root");
        if(store==IntPtr.Zero) throw new InvalidOperationException();
        Console.WriteLine("Public root stage: open CurrentUser Root complete");
    }
    public byte[] ContextDer(IntPtr context) {
        var info=(CertContext)Marshal.PtrToStructure(context,typeof(CertContext));
        if(info.Length==0 || info.Length>16384 || info.Encoded==IntPtr.Zero) throw new InvalidOperationException();
        var bytes=new byte[info.Length]; Marshal.Copy(info.Encoded,bytes,0,bytes.Length); return bytes;
    }
    public RootRow[] Snapshot() {
        Console.WriteLine("Public root stage: snapshot begin");
        if(store==IntPtr.Zero) throw new InvalidOperationException(); var rows=new List<RootRow>(); IntPtr context=IntPtr.Zero;
        try { while(true) {
            context=CertEnumCertificatesInStore(store,context); // frees the previous enumeration context
            if(context==IntPtr.Zero) { if(Marshal.GetLastWin32Error()!=unchecked((int)0x80092004)) throw new InvalidOperationException(); break; }
            if(rows.Count>=10000) throw new InvalidOperationException(); rows.Add(RootRow.FromDer(ContextDer(context)));
        } } finally { if(context!=IntPtr.Zero) CertFreeCertificateContext(context); }
        Console.WriteLine("Public root stage: snapshot complete"); return rows.ToArray();
    }
    public bool AddNew(byte[] der,out IntPtr context,out int error) {
        Console.WriteLine("Public root stage: add exact public root begin");
        bool ok=CertAddEncodedCertificateToStore(store,1,der,(uint)der.Length,1,out context); // X509 ASN1, ADD_NEW
        error=ok ? 0 : Marshal.GetLastWin32Error(); Console.WriteLine("Public root stage: add exact public root returned"); return ok;
    }
    public bool DeleteOwnedContext(IntPtr context,out int error) {
        Console.WriteLine("Public root stage: delete captured context begin");
        bool ok=CertDeleteCertificateFromStore(context); error=ok ? 0 : Marshal.GetLastWin32Error(); Console.WriteLine("Public root stage: delete captured context returned"); return ok;
    }
    public bool Close() {
        if(store==IntPtr.Zero) return true;
        Console.WriteLine("Public root stage: close store begin");
        IntPtr captured=store; store=IntPtr.Zero; bool ok=CertCloseStore(captured,2);
        Console.WriteLine("Public root stage: close store returned"); return ok;
    }
}
}
