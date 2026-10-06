// Read-only public-root UI observation. No store, signing, input or privilege API.
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
[assembly: DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
#pragma warning disable SYSLIB0009
namespace CostFlow.PublicRootObservation {
public static class Native {
    delegate bool EnumProc(IntPtr hwnd, IntPtr parameter);
    [DllImport("user32.dll")] static extern bool EnumWindows(EnumProc callback, IntPtr parameter);
    [DllImport("user32.dll")] static extern bool EnumChildWindows(IntPtr parent, EnumProc callback, IntPtr parameter);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, ExactSpelling=true)] static extern int GetClassNameW(IntPtr hwnd, StringBuilder value, int count);
    [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32.dll")] static extern IntPtr GetWindow(IntPtr hwnd, uint command);
    [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll", ExactSpelling=true)] static extern int GetWindowLongW(IntPtr hwnd, int index);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, ExactSpelling=true, SetLastError=true)] static extern IntPtr SendMessageTimeoutW(IntPtr hwnd, uint message, UIntPtr count, StringBuilder text, uint flags, uint milliseconds, out UIntPtr result);
    [DllImport("user32.dll")] static extern IntPtr GetProcessWindowStation();
    [DllImport("user32.dll", SetLastError=true)] static extern IntPtr GetThreadDesktop(uint thread);
    [DllImport("user32.dll", SetLastError=true)] static extern IntPtr OpenInputDesktop(uint flags, bool inherit, uint access);
    [DllImport("user32.dll", SetLastError=true)] static extern bool CloseDesktop(IntPtr desktop);
    [DllImport("user32.dll", CharSet=CharSet.Unicode, ExactSpelling=true, SetLastError=true)] static extern bool GetUserObjectInformationW(IntPtr handle, int index, StringBuilder name, uint bytes, out uint needed);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr handle);
    [StructLayout(LayoutKind.Sequential)] public struct Rect { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll", SetLastError=true)] public static extern bool GetWindowRect(IntPtr hwnd, out Rect rect);
    [DllImport("user32.dll", SetLastError=true)] public static extern bool PrintWindow(IntPtr hwnd, IntPtr dc, uint flags);
    public static IntPtr[] Windows(IntPtr parent) {
        var values = new List<IntPtr>();
        EnumProc visit = (hwnd, unused) => { values.Add(hwnd); return values.Count < 32; };
        if (parent == IntPtr.Zero) EnumWindows(visit, IntPtr.Zero); else EnumChildWindows(parent, visit, IntPtr.Zero);
        return values.ToArray();
    }
    public static string ClassName(IntPtr hwnd) { var value=new StringBuilder(64); GetClassNameW(hwnd,value,64); return value.ToString(); }
    public static uint ProcessId(IntPtr hwnd) { uint pid; GetWindowThreadProcessId(hwnd,out pid); return pid; }
    public static uint ThreadId(IntPtr hwnd) { uint pid; return GetWindowThreadProcessId(hwnd,out pid); }
    public static IntPtr Owner(IntPtr hwnd) { return GetWindow(hwnd,4); } // GW_OWNER, read only
    public static bool Visible(IntPtr hwnd) { return IsWindowVisible(hwnd); }
    public static bool ReadOnlyEdit(IntPtr hwnd) { int style=GetWindowLongW(hwnd,-16); return (style & 0x800)!=0 && (style & 0x20)==0; }
    public static bool PasswordEdit(IntPtr hwnd) { return (GetWindowLongW(hwnd,-16) & 0x20)!=0; }
    public sealed class TextRead {
        public string Value; public bool Success; public int Error; public bool CharacterCapReached;
    }
    public static TextRead ReadText(IntPtr hwnd) {
        var value=new StringBuilder(1025); UIntPtr length;
        // WM_GETTEXT only. Never command, input, focus or confirmation messages.
        Marshal.SetLastPInvokeError(0);
        bool success=SendMessageTimeoutW(hwnd,0x000D,(UIntPtr)1025,value,3,50,out length)!=IntPtr.Zero;
        return new TextRead { Value=success ? value.ToString() : "", Success=success,
            Error=success ? 0 : Marshal.GetLastWin32Error(), CharacterCapReached=success && value.Length>=1024 };
    }
    public static string ProcessSid(uint pid) {
        IntPtr process=OpenProcess(0x1000,false,pid), token=IntPtr.Zero; // QUERY_LIMITED_INFORMATION
        if(process==IntPtr.Zero) return null;
        try {
            if(!OpenProcessToken(process,8,out token)) return null; // TOKEN_QUERY only
            using(var identity=new WindowsIdentity(token)) return identity.User.Value;
        } finally { if(token!=IntPtr.Zero) CloseHandle(token); CloseHandle(process); }
    }
    public static string ObjectName(IntPtr handle) {
        if(handle==IntPtr.Zero) return null;
        var name=new StringBuilder(256); uint needed;
        return GetUserObjectInformationW(handle,2,name,512,out needed) ? name.ToString() : null;
    }
    public static string WindowStation() { return ObjectName(GetProcessWindowStation()); }
    public static string ThreadDesktop(uint thread) { return ObjectName(GetThreadDesktop(thread)); }
    public static string InputDesktop(out int error) {
        IntPtr desktop=OpenInputDesktop(0,false,1); // DESKTOP_READOBJECTS; no SWITCHDESKTOP
        error=desktop==IntPtr.Zero ? Marshal.GetLastWin32Error() : 0;
        if(desktop==IntPtr.Zero) return null;
        try { return ObjectName(desktop); } finally { CloseDesktop(desktop); }
    }
}
}
