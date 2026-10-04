// One targeted confirmation of the reviewed public CA per owned operation.
// No keyboard, mouse, focus, desktop, privilege, policy or certificate-store API.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using CostFlow.PublicRootObservation;
namespace CostFlow.PublicRootConfirmation {
public static class Consent {
    static readonly HashSet<string> consumed=new HashSet<string>(StringComparer.Ordinal);
    delegate bool EnumProc(IntPtr hwnd,IntPtr parameter);
    [DllImport("user32.dll",SetLastError=true)] static extern bool EnumThreadWindows(uint thread,EnumProc callback,IntPtr parameter);
    [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr hwnd,uint flag);
    [DllImport("user32.dll")] static extern int GetDlgCtrlID(IntPtr hwnd);
    [DllImport("user32.dll")] static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32.dll",ExactSpelling=true)] static extern int GetWindowLongW(IntPtr hwnd,int index);
    [DllImport("user32.dll",CharSet=CharSet.Unicode,ExactSpelling=true,SetLastError=true)]
    static extern IntPtr SendMessageTimeoutW(IntPtr hwnd,uint message,UIntPtr wparam,IntPtr lparam,uint flags,uint milliseconds,out UIntPtr result);
    public sealed class Result {
        public bool Attempted, MessageCompleted; public int Error; public string Reason;
    }
    sealed class WindowInfo {
        public uint Pid,Tid; public bool Visible; public string Class;
    }
    public sealed class WindowSet {
        public bool Complete,Pending; public int Error,Scanned; public string Reason;
        public IntPtr[] Windows=new IntPtr[0];
    }
    // The production callback path is shared by discovery and both consent
    // rechecks; the callback rejects drift rather than skipping unknown rows.
    static WindowSet CollectThreadWindows(uint pid,uint tid,
        Func<uint,Func<IntPtr,bool>,bool> enumerate,Func<IntPtr,WindowInfo> read) {
        var result=new WindowSet {Reason=""};var windows=new List<IntPtr>();
        if(pid==0 || tid==0) {result.Reason="target_thread_binding_not_proved";return result;}
        var clock=Stopwatch.StartNew();bool finished=false;
        try {
            finished=enumerate(tid,hwnd=>{
                if(clock.ElapsedMilliseconds>=200) {result.Reason="target_window_enumeration_timeout";return false;}
                result.Scanned++;
                WindowInfo row;
                try {row=read(hwnd);} catch {result.Reason="target_window_enumeration_exception";return false;}
                if(row==null || row.Pid!=pid || row.Tid!=tid) {result.Reason="target_window_identity_changed";return false;}
                if(!row.Visible) return true;
                if(row.Class!="#32770") {result.Reason="unexpected_target_window";return false;}
                windows.Add(hwnd);
                if(windows.Count>1) {result.Reason="multiple_target_windows";return false;}
                return true;
            });
        } catch {result.Reason="target_window_enumeration_exception";}
        if(clock.ElapsedMilliseconds>=200) result.Reason="target_window_enumeration_timeout";
        if(!finished && result.Reason=="") result.Reason="target_window_enumeration_failed";
        result.Complete=finished && result.Reason=="";result.Windows=windows.ToArray();return result;
    }
    static bool BoundImporter(Process process,uint pid,uint tid,string sid,int session,long started) {
        return !process.HasExited && process.StartTime.ToUniversalTime().Ticks==started && process.SessionId==session &&
            Native.ProcessSid(pid)==sid && Native.WindowStation()=="WinSta0" && Native.ThreadDesktop(tid)=="Default";
    }
    public static WindowSet FindTargetWindows(uint pid,uint tid,string sid,int session,long started) {
        var failed=new WindowSet {Reason="fresh_importer_binding_not_proved"};
        if(pid==0 || tid==0 || sid==null || session<0 || started<=0) return failed;
        try {using(var process=Process.GetProcessById((int)pid)) {
            if(!BoundImporter(process,pid,tid,sid,session,started)) return failed;
            int error=0;
            var found=CollectThreadWindows(pid,tid,(thread,visit)=>{
                Marshal.SetLastPInvokeError(0);
                bool complete=EnumThreadWindows(thread,(hwnd,unused)=>visit(hwnd),IntPtr.Zero);
                error=complete ? 0 : Marshal.GetLastWin32Error();return complete;
            },hwnd=>{
                uint actualPid=Native.ProcessId(hwnd),actualTid=Native.ThreadId(hwnd);
                // Handle reuse/teardown must not be ignored as an unrelated row.
                if(Native.ProcessId(hwnd)!=actualPid) actualPid=0;
                bool visible=actualPid==pid && actualTid==tid && Native.Visible(hwnd);
                return new WindowInfo {Pid=actualPid,Tid=actualTid,Visible=visible,
                    Class=visible ? Native.ClassName(hwnd) : null};
            });
            found.Error=error;
            if(!BoundImporter(process,pid,tid,sid,session,started)) return failed;
            // EnumThreadWindows also returns false when no windows exist.
            // Only a zero-callback, zero-error result may wait for the dialog;
            // it is never complete, never consent authority, never absence proof.
            if(found.Reason=="target_window_enumeration_failed" && found.Scanned==0 && error==0) {
                found.Pending=true;found.Reason="target_window_pending";
            }
            return found;
        }} catch {return failed;}
    }
    static Result Refused(string reason) {return new Result {Reason=reason};}
    static bool Button(IntPtr button,IntPtr dialog,uint pid,uint tid,int id,string text) {
        if(Native.ClassName(button)!="Button" || GetAncestor(button,1)!=dialog ||
            Native.ProcessId(button)!=pid || Native.ThreadId(button)!=tid) return false;
        var value=Native.ReadText(button); int style=GetWindowLongW(button,-16)&0xf;
        return Native.ClassName(button)=="Button" && GetAncestor(button,1)==dialog &&
            Native.ProcessId(button)==pid && Native.ThreadId(button)==tid && GetDlgCtrlID(button)==id &&
            Native.Visible(button) && IsWindowEnabled(button) && (style==0 || style==1) &&
            value.Success && !value.CharacterCapReached && (value.Value==text || value.Value=="&"+text);
    }
    public static Result TryConfirm(IntPtr dialog,uint pid,uint tid,string sid,int session,long started,
        string stage,bool ownedCleanup,byte[] publicDer) {
        string operation=stage=="add exact public root begin" ? "add" : stage=="delete captured context begin" && ownedCleanup ? "delete" : null;
        if(operation==null || pid==0 || tid==0 || dialog==IntPtr.Zero || sid==null || session<0)
            return Refused("operation_binding_not_proved");
        using(var hash=SHA256.Create()) {
            if(BitConverter.ToString(hash.ComputeHash(publicDer)).Replace("-","").ToLowerInvariant()!=
                "5d4e6ba6d3bb0ac2a39e270874f3ea6a9afa3239c05cb9d706583b0cbd44e5a9") return Refused("public_der_changed");
        }
        using(var process=Process.GetProcessById((int)pid)) {
            if(!BoundImporter(process,pid,tid,sid,session,started))
                return Refused("fresh_importer_binding_not_proved");
            var targets=FindTargetWindows(pid,tid,sid,session,started);
            if(!targets.Complete) return Refused(targets.Reason);
            if(targets.Windows.Length!=1 || targets.Windows[0]!=dialog || !Native.Visible(dialog) || Native.ClassName(dialog)!="#32770" ||
                Native.ProcessId(dialog)!=pid || Native.ThreadId(dialog)!=tid) return Refused("unique_fresh_dialog_not_proved");
            var controls=Native.Windows(dialog);
            if(controls.Length==0 || controls.Length>=16) return Refused("control_enumeration_incomplete");
            // Inspect every class before requesting any text. Only Static/Button
            // is accepted here, even though read-only observation permits edits.
            foreach(var control in controls) if((Native.ClassName(control)!="Static" && Native.ClassName(control)!="Button") ||
                Native.ProcessId(control)!=pid || Native.ThreadId(control)!=tid || GetAncestor(control,2)!=dialog)
                return Refused("unexpected_control_class");
            IntPtr yes=IntPtr.Zero,no=IntPtr.Zero; int buttons=0,bytes=0; string publicText="";
            foreach(var control in controls) {
                var read=Native.ReadText(control);
                if(!read.Success || read.CharacterCapReached) return Refused("fresh_text_incomplete");
                bytes+=System.Text.Encoding.UTF8.GetByteCount(read.Value);
                if(bytes>2048) return Refused("fresh_text_cap");
                if(Native.ClassName(control)=="Button") {
                    buttons++;
                    if(Button(control,dialog,pid,tid,6,"Yes")) {if(yes!=IntPtr.Zero)return Refused("duplicate_yes");yes=control;}
                    else if(Button(control,dialog,pid,tid,7,"No")) {if(no!=IntPtr.Zero)return Refused("duplicate_no");no=control;}
                    else return Refused("unexpected_button");
                } else publicText+=read.Value+"\n";
            }
            string hex=System.Text.RegularExpressions.Regex.Replace(publicText.ToUpperInvariant(),"[^0-9A-F]","");
            string question=operation=="add" ? "Do you want to install this certificate?" : "Do you want to DELETE the following certificate from the Root Store?";
            if(buttons!=2 || yes==IntPtr.Zero || no==IntPtr.Zero ||
                !publicText.Contains("CostFlow Internal CA",StringComparison.Ordinal) ||
                !hex.Contains("87734B6EF04C407D3DC2E14906C8ECBEEAEB8EC4",StringComparison.Ordinal) ||
                !publicText.Contains(question,StringComparison.Ordinal)) return Refused("exact_operation_text_not_proved");
            // Recheck the actual control handles immediately before sending.
            var finalTargets=FindTargetWindows(pid,tid,sid,session,started);
            if(!finalTargets.Complete) return Refused(finalTargets.Reason);
            if(finalTargets.Windows.Length!=1 || finalTargets.Windows[0]!=dialog || process.HasExited ||
                !Button(yes,dialog,pid,tid,6,"Yes") || !Button(no,dialog,pid,tid,7,"No"))
                return Refused("final_button_binding_changed");
            string key=pid+":"+started+":"+operation;
            lock(consumed) {if(!consumed.Add(key))return Refused("operation_already_consumed");}
            UIntPtr ignored; Marshal.SetLastPInvokeError(0);
            // BM_CLICK to this one button only, zero parameters, 200 ms cap.
            // Message completion is not certificate mutation or cleanup proof.
            bool completed=SendMessageTimeoutW(yes,0x00F5,UIntPtr.Zero,IntPtr.Zero,3,200,out ignored)!=IntPtr.Zero;
            return new Result {Attempted=true,MessageCompleted=completed,
                Error=completed ? 0 : Marshal.GetLastWin32Error(),Reason=completed ? "targeted_message_completed" : "targeted_message_uncertain"};
        }
    }
}
}
