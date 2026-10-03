param([Parameter(Mandatory=$true)][string]$Receipt)
$ErrorActionPreference = 'Stop'
# One direct PowerShell7 worker; in-process Roslyn, no compiler/helper invocation.
$report = [ordered]@{schema='costflow.windows_baseline_inventory.v1';complete=$false;stage='compile';windows=@();processes=@();security_counts=@{};classified_safe_windows=$false}
function Save-Checkpoint {
    $json = ConvertTo-Json -InputObject $report -Depth 12 -Compress
    if ([Text.Encoding]::UTF8.GetByteCount($json) -gt 262144) { throw 'Receipt cap exceeded' }
    [IO.File]::WriteAllText($Receipt, $json, (New-Object Text.UTF8Encoding($false)))
}
function Failure($exception) { for($i=0;$i -lt 3 -and $null -ne $exception.InnerException;$i++){$exception=$exception.InnerException};return @{kind=$exception.GetType().Name;hresult=('0x{0:x8}' -f ($exception.HResult -band 0xffffffffL))} }
function Clean-Class([string]$text) { return [regex]::Replace($text.Substring(0,[Math]::Min(255,$text.Length)),'[^\x20-\x7e]','?') }
function Safe-Path([string]$path) {
    if ($env:USERPROFILE -and $path.StartsWith($env:USERPROFILE,[StringComparison]::OrdinalIgnoreCase)) { return '<profile>'+ $path.Substring($env:USERPROFILE.Length) }
    return $path
}
$report.observer_runtime=@{edition=$(if($PSVersionTable.PSEdition -eq 'Core'){'Core'}else{'other'});version=$PSVersionTable.PSVersion.ToString();addtype_mode='not-invoked'}
Save-Checkpoint
try {
    if($PSVersionTable.PSEdition -ne 'Core' -or $PSVersionTable.PSVersion.Major -ne 7){throw 'Existing PowerShell7 required'}
    $report.observer_runtime.addtype_mode='in-process-Roslyn'
Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
[ComImport,Guid("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface InventoryAutomation {
  [PreserveSig]int UnusedCompareElements(IntPtr a,IntPtr b,out int equal);
  [PreserveSig]int UnusedCompareRuntimeIds(IntPtr a,IntPtr b,out int equal);
  [PreserveSig]int UnusedGetRootElement(out IntPtr element);
  [PreserveSig]int ElementFromHandle(IntPtr hwnd,[MarshalAs(UnmanagedType.Interface)]out InventoryElement element);
}
[ComImport,Guid("d22108aa-8ac5-49a5-837b-37bbb3d7591e"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface InventoryElement {
  [PreserveSig]int UnusedSetFocus();
  [PreserveSig]int UnusedRuntimeId(out IntPtr id);
  [PreserveSig]int UnusedFindFirst(int scope,IntPtr condition,out IntPtr result);
  [PreserveSig]int UnusedFindAll(int scope,IntPtr condition,out IntPtr result);
  [PreserveSig]int UnusedFindFirstBuildCache(int scope,IntPtr condition,IntPtr cache,out IntPtr result);
  [PreserveSig]int UnusedFindAllBuildCache(int scope,IntPtr condition,IntPtr cache,out IntPtr result);
  [PreserveSig]int UnusedBuildUpdatedCache(IntPtr cache,out IntPtr result);
  [PreserveSig]int UnusedGetCurrentPropertyValue(int id,[MarshalAs(UnmanagedType.Struct)]out object value);
  [PreserveSig]int GetCurrentPropertyValueEx(int id,[MarshalAs(UnmanagedType.Bool)]bool ignoreDefault,[MarshalAs(UnmanagedType.Struct)]out object value);
}
public static class BaselineNative {
  public delegate bool Callback(IntPtr hwnd, IntPtr arg);
  [DllImport("user32",SetLastError=true)] public static extern IntPtr OpenInputDesktop(uint flags,bool inherit,uint access);
  [DllImport("user32",SetLastError=true)] public static extern bool CloseDesktop(IntPtr desktop);
  [DllImport("user32",SetLastError=true)] public static extern bool EnumDesktopWindows(IntPtr desktop,Callback callback,IntPtr arg);
  [DllImport("user32",SetLastError=true,CharSet=CharSet.Unicode)] public static extern bool GetUserObjectInformation(IntPtr handle,int index,StringBuilder text,uint bytes,out uint needed);
  [DllImport("user32")] public static extern IntPtr GetProcessWindowStation();
  [DllImport("user32")] public static extern IntPtr GetThreadDesktop(uint tid);
  [DllImport("kernel32")] public static extern uint GetCurrentThreadId();
  [DllImport("user32")] public static extern IntPtr GetShellWindow();
  [DllImport("user32")] public static extern IntPtr GetDesktopWindow();
  [DllImport("user32",SetLastError=true)] public static extern IntPtr GetParent(IntPtr hwnd);
  [DllImport("user32")] public static extern IntPtr GetAncestor(IntPtr hwnd,uint flags);
  [DllImport("kernel32",CharSet=CharSet.Unicode)] public static extern uint GetWindowsDirectory(StringBuilder text,uint count);
  [DllImport("kernel32",CharSet=CharSet.Unicode,SetLastError=true)] static extern IntPtr LoadLibraryEx(string name,IntPtr reserved,uint flags);
  [DllImport("user32")] public static extern bool IsWindowVisible(IntPtr hwnd);
  [DllImport("user32")] public static extern bool IsWindow(IntPtr hwnd);
  [DllImport("user32",SetLastError=true)] public static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
  [DllImport("user32",SetLastError=true,CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr hwnd,StringBuilder text,int count);
  [DllImport("user32",SetLastError=true)] public static extern IntPtr GetWindow(IntPtr hwnd,uint command);
  [DllImport("kernel32",SetLastError=true)] public static extern bool ProcessIdToSessionId(uint pid,out uint session);
  [DllImport("wtsapi32",SetLastError=true)] static extern bool WTSQuerySessionInformation(IntPtr server,int session,int info,out IntPtr buffer,out int bytes);
  [DllImport("wtsapi32")] static extern void WTSFreeMemory(IntPtr buffer);
  [StructLayout(LayoutKind.Sequential,CharSet=CharSet.Unicode)] struct FileInfoW { public uint size; public string path; public IntPtr handle; public IntPtr subject; }
  [StructLayout(LayoutKind.Sequential)] struct TrustData { public uint size; public IntPtr policy,sip; public uint ui,revocation,choice; public IntPtr file; public uint action; public IntPtr state,url; public uint flags,context; public IntPtr signature; }
  [DllImport("wintrust",ExactSpelling=true)] static extern int WinVerifyTrust(IntPtr hwnd,ref Guid action,ref TrustData data);
  static BaselineNative(){if(LoadLibraryEx("wintrust.dll",IntPtr.Zero,0x800)==IntPtr.Zero)throw new System.ComponentModel.Win32Exception();}
  public static string WindowsDirectory(){var text=new StringBuilder(1024);uint n=GetWindowsDirectory(text,1024);if(n==0||n>=1024)throw new System.ComponentModel.Win32Exception();return text.ToString();}
  public static string Name(IntPtr handle) { uint needed;var s=new StringBuilder(256);if(!GetUserObjectInformation(handle,2,s,512,out needed))throw new System.ComponentModel.Win32Exception();return s.ToString(); }
  public static bool Active(int session) { IntPtr buffer=IntPtr.Zero;int bytes;bool ok=WTSQuerySessionInformation(IntPtr.Zero,session,8,out buffer,out bytes);try{if(!ok)throw new System.ComponentModel.Win32Exception();if(bytes!=4||buffer==IntPtr.Zero)throw new InvalidOperationException();return Marshal.ReadInt32(buffer)==0;}finally{if(buffer!=IntPtr.Zero)WTSFreeMemory(buffer);} }
  public static bool InputDefault(){IntPtr desktop=OpenInputDesktop(0,false,1);if(desktop==IntPtr.Zero)return false;bool closed=false;bool normal=false;try{normal=Name(desktop)=="Default";}finally{closed=CloseDesktop(desktop);}return normal&&closed;}
  public static Dictionary<string,object> Windows(IntPtr desktop) {
    var rows=new List<Dictionary<string,object>>();Exception error=null;
    Callback collect=(hwnd,arg)=>{try{if(rows.Count>=128||!IsWindow(hwnd))throw new InvalidOperationException();uint pid;uint tid=GetWindowThreadProcessId(hwnd,out pid);var s=new StringBuilder(256);int n=GetClassName(hwnd,s,256);if(tid==0||pid==0||n<=0||n>=255)throw new InvalidOperationException();rows.Add(new Dictionary<string,object>{{"hwnd",hwnd.ToInt64()},{"pid",pid},{"tid",tid},{"class",s.ToString()},{"visible",IsWindowVisible(hwnd)},{"owner_hwnd",GetWindow(hwnd,4).ToInt64()},{"parent_hwnd",GetParent(hwnd).ToInt64()},{"root_owner_hwnd",GetAncestor(hwnd,3).ToInt64()}});return true;}catch(Exception e){error=e;return false;}};
    bool ok=EnumDesktopWindows(desktop,collect,IntPtr.Zero);return new Dictionary<string,object>{{"rows",rows.ToArray()},{"complete",ok&&error==null},{"error_kind",error==null?null:error.GetType().Name},{"os_error",Marshal.GetLastWin32Error()}};
  }
  public static string LocalPath(string path) {
    if(String.IsNullOrEmpty(path)||path.StartsWith(@"\\")||path.Length<3||path[1]!=':'||!Path.IsPathRooted(path))throw new InvalidOperationException();
    if(new DriveInfo(Path.GetPathRoot(path)).DriveType!=DriveType.Fixed)throw new InvalidOperationException();
    string current=Path.GetPathRoot(path);foreach(string part in path.Substring(current.Length).Split('\\')){if(part==".."||part=="."||part.Length==0)throw new InvalidOperationException();current=Path.Combine(current,part);if((File.GetAttributes(current)&FileAttributes.ReparsePoint)!=0)throw new InvalidOperationException();}return path;
  }
  public static string Hash(string path) { var f=new FileInfo(LocalPath(path));long length=f.Length;long modified=f.LastWriteTimeUtc.Ticks;long created=f.CreationTimeUtc.Ticks;if(length<=0||length>268435456)throw new InvalidOperationException();using(var stream=File.Open(path,FileMode.Open,FileAccess.Read,FileShare.ReadWrite|FileShare.Delete))using(var sha=SHA256.Create()){if(stream.Length!=length)throw new InvalidOperationException();var buffer=new byte[1048576];long total=0;int count;while((count=stream.Read(buffer,0,buffer.Length))!=0){total+=count;if(total>268435456)throw new InvalidOperationException();sha.TransformBlock(buffer,0,count,null,0);}sha.TransformFinalBlock(new byte[0],0,0);f.Refresh();if(total!=length||stream.Length!=length||f.Length!=length||f.LastWriteTimeUtc.Ticks!=modified||f.CreationTimeUtc.Ticks!=created)throw new InvalidOperationException();return BitConverter.ToString(sha.Hash).Replace("-","").ToLowerInvariant();} }
  public static Dictionary<string,object> Identity(int pid) { using(var p=Process.GetProcessById(pid)){uint session;if(!ProcessIdToSessionId((uint)pid,out session))throw new System.ComponentModel.Win32Exception();string path=LocalPath(p.MainModule.FileName);return new Dictionary<string,object>{{"pid",pid},{"created_utc_ticks",p.StartTime.ToUniversalTime().Ticks},{"session_id",session},{"path",path},{"sha256",Hash(path)}};} }
  public static Dictionary<string,object> RootUIA(IntPtr hwnd) {
    object automation=null;InventoryElement element=null;
    try{automation=Activator.CreateInstance(Type.GetTypeFromCLSID(new Guid("ff48dba4-60ef-4201-aa87-54103eef594e")));Marshal.ThrowExceptionForHR(((InventoryAutomation)automation).ElementFromHandle(hwnd,out element));if(element==null)throw new InvalidOperationException();var result=new Dictionary<string,object>{{"root_only",true}};
      int[] ids={30003,30020,30002,30010,30022};string[] names={"control_type_id","native_hwnd","pid","enabled","offscreen"};
      for(int i=0;i<ids.Length;i++){object value;Marshal.ThrowExceptionForHR(element.GetCurrentPropertyValueEx(ids[i],true,out value));if(i<3?!(value is int):!(value is bool)){if(value!=null&&Marshal.IsComObject(value))Marshal.ReleaseComObject(value);throw new InvalidOperationException();}result[names[i]]=value;}return result;
    }finally{if(element!=null)Marshal.FinalReleaseComObject(element);if(automation!=null)Marshal.FinalReleaseComObject(automation);}
  }
  public static Dictionary<string,object> Trust(string path) {
    var file=new FileInfoW{size=(uint)Marshal.SizeOf(typeof(FileInfoW)),path=LocalPath(path)};IntPtr pointer=Marshal.AllocHGlobal(Marshal.SizeOf(typeof(FileInfoW)));Marshal.StructureToPtr(file,pointer,false);
    var data=new TrustData{size=(uint)Marshal.SizeOf(typeof(TrustData)),ui=2,choice=1,file=pointer,action=1,flags=0x1000|0x10};var guid=new Guid("00aac56b-cd44-11d0-8cc2-00c04fc295ee");int status;int closed;
    try{status=WinVerifyTrust(new IntPtr(-1),ref guid,ref data);}finally{data.action=2;closed=WinVerifyTrust(new IntPtr(-1),ref guid,ref data);Marshal.DestroyStructure(pointer,typeof(FileInfoW));Marshal.FreeHGlobal(pointer);}
    return new Dictionary<string,object>{{"status",String.Format("0x{0:x8}",(uint)status)},{"trusted",status==0},{"state_closed",closed==0},{"policy","cache-only-no-revocation"}};
  }
}
'@

} catch { $report.error=Failure $_.Exception;Save-Checkpoint;exit 1 }
$report.stage='context'
$desktop = [IntPtr]::Zero
try {
    $sid = [uint32]0
    if (-not [BaselineNative]::ProcessIdToSessionId($PID,[ref]$sid)) { throw 'Session unreadable' }
    $desktop = [BaselineNative]::OpenInputDesktop(0,$false,1)
    if ($desktop -eq [IntPtr]::Zero) { throw 'Input desktop unavailable' }
    $context = @{session_id=$sid;active=[BaselineNative]::Active($sid);input_desktop=[BaselineNative]::Name($desktop);station=[BaselineNative]::Name([BaselineNative]::GetProcessWindowStation());thread_desktop=[BaselineNative]::Name([BaselineNative]::GetThreadDesktop([BaselineNative]::GetCurrentThreadId()));shell_hwnd=[BaselineNative]::GetShellWindow().ToInt64();desktop_hwnd=[BaselineNative]::GetDesktopWindow().ToInt64();windows_directory=[BaselineNative]::WindowsDirectory()}
    $report.observer_identity=[BaselineNative]::Identity($PID)
    $report.context = $context
    Save-Checkpoint
    if ($sid -eq 0 -or -not $context.active -or $context.input_desktop -cne 'Default' -or $context.station -cne 'WinSta0' -or $context.thread_desktop -cne 'Default') { throw 'Eligible input desktop unavailable' }
    $report.stage = 'native-windows'
    $enumerated=[BaselineNative]::Windows($desktop)
    $raw = @($enumerated['rows'])
    $report.native_enumeration=@{complete=$enumerated['complete'];error_kind=$enumerated['error_kind'];os_error=$enumerated['os_error']}
    foreach ($w in $raw) { $row=@{};foreach($k in $w.Keys){$row[$k]=$w[$k]};$row.class=Clean-Class $row.class;$report.windows+= $row }
    foreach ($name in @('consent','smartscreen','SecurityHealthHost','LogonUI')) { $report.security_counts[$name]=@(Get-Process -Name $name -ErrorAction SilentlyContinue).Count }
    Save-Checkpoint
    $report.stage = 'process-identities'
    $ids=@($raw | ForEach-Object { [int]$_['pid'] } | Sort-Object -Unique)
    if ($ids.Count -gt 32) { throw 'Process cap exceeded' }
    $identities=@{}
    foreach ($id in $ids) {
        $row=@{pid=$id;readable=$false;signature=@{status='unknown';microsoft_subject_candidate=$false}}
        try {
            $identity=[BaselineNative]::Identity($id);$identities[$id]=$identity
            foreach($k in $identity.Keys){$row[$k]=$identity[$k]};$row.path=Safe-Path $identity['path'];$row.path_sha256=[BitConverter]::ToString([Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($identity['path']))).Replace('-','').ToLowerInvariant();$row.readable=$true
            $row.signature=[BaselineNative]::Trust($identity['path'])
            try { $cert=New-Object Security.Cryptography.X509Certificates.X509Certificate2 ([Security.Cryptography.X509Certificates.X509Certificate]::CreateFromSignedFile($identity['path']));$row.signature.embedded_leaf_thumbprint=$cert.Thumbprint;$row.signature.microsoft_subject_candidate=($cert.Subject -match '(^|,\s*)O=Microsoft Corporation(,|$)');$row.signature.signer_source='embedded';$cert.Dispose() }
            catch { $row.signature.signer_source='embedded-unavailable-catalog-not-inspected';$row.signature.microsoft_subject_candidate=$false }
        } catch { $row.error=Failure $_.Exception }
        $report.processes+= $row
        Save-Checkpoint
    }
    $report.stage='root-uia'
    if(-not [BaselineNative]::InputDefault()){throw 'Input desktop changed'}
    foreach ($w in $report.windows) {
        if (-not $w.visible) { continue }
        try {
            $w.uia=[BaselineNative]::RootUIA([IntPtr]$w.hwnd)
        } catch { $w.uia=@{root_only=$true;error=(Failure $_.Exception)} }
        Save-Checkpoint
    }
    $report.stage='identity-readback'
    $after_enumerated=[BaselineNative]::Windows($desktop)
    $after=@($after_enumerated['rows'])
    $report.windows_stable=($enumerated['complete'] -and $after_enumerated['complete'] -and (ConvertTo-Json -InputObject $raw -Depth 4 -Compress) -ceq (ConvertTo-Json -InputObject $after -Depth 4 -Compress))
    $report.processes_stable=$true
    foreach($id in $identities.Keys){try{$now=[BaselineNative]::Identity($id);if((ConvertTo-Json $now -Compress) -cne (ConvertTo-Json $identities[$id] -Compress)){$report.processes_stable=$false}}catch{$report.processes_stable=$false}}
    $report.context_stable=([BaselineNative]::Active($sid) -and [BaselineNative]::InputDefault() -and [BaselineNative]::Name([BaselineNative]::GetProcessWindowStation()) -ceq 'WinSta0' -and [BaselineNative]::Name([BaselineNative]::GetThreadDesktop([BaselineNative]::GetCurrentThreadId())) -ceq 'Default' -and [BaselineNative]::GetShellWindow().ToInt64() -eq $context.shell_hwnd)
    $report.complete=($report.windows_stable -and $report.processes_stable -and $report.context_stable -and @($report.processes | Where-Object {-not $_.readable}).Count -eq 0)
    $report.stage='finished'
} catch { $report.error=Failure $_.Exception }
finally { if($desktop -ne [IntPtr]::Zero){$report.desktop_handle_closed=[BaselineNative]::CloseDesktop($desktop);if(-not $report.desktop_handle_closed){$report.complete=$false}};Save-Checkpoint }
