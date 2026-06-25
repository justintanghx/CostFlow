<#
  纯 PowerShell 验证 Velopack `Update.exe apply --waitPid <pid>` 真实行为 — 不重建任何东西, 用真实 Update.exe。
  证明升级"全程可见"修复所依赖的机制:
    ① apply 起来后等指定 PID 退出才换 current/  (→ 我们"正在安装更新"框能一直盖到 os._exit)
    ② 该 PID 退出后才换码并自动重启新版        (→ 退出瞬间无缝接管, 自动打开)
  全靠真实文件状态 + velopack 日志 + 进程列表 + 时间戳。测完自动还原回 2.1.14。
#>
$ErrorActionPreference = "Continue"
$base = "C:\Users\thuai\AppData\Local\CostFlow"
$upd  = "$base\Update.exe"
$sq   = "$base\current\sq.version"
$target = "$base\packages\CostFlow-2.1.13-full.nupkg"
$restore = "$base\packages\CostFlow-2.1.14-full.nupkg"
$log  = "$env:TEMP\waitpid_test_velopack.log"
function Ver { (Select-String -Path $sq -Pattern '<version>([^<]+)</version>' -ErrorAction SilentlyContinue).Matches.Groups[1].Value }
function Stamp($m){ Write-Host ("[{0}] {1}" -f (Get-Date -Format HH:mm:ss), $m) }

if (-not (Test-Path $target)) { Stamp "FAIL: 目标包不在 $target"; exit 1 }
Remove-Item $log -ErrorAction SilentlyContinue
Get-Process CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2

$v0 = Ver
Stamp "换码前 current\sq.version = $v0  (目标降级包=2.1.13)"

# 1) dummy 进程当"老版 CostFlow 进程"
$dummy = Start-Process powershell -ArgumentList '-NoProfile','-Command','Start-Sleep 600' -PassThru -WindowStyle Hidden
Stamp "起 dummy PID=$($dummy.Id) (模拟老版进程)"

# 2) apply --waitPid <dummy>  非 silent(应显进度窗)  无 --norestart(应自动重启)
$a = Start-Process $upd -ArgumentList 'apply','--package',"`"$target`"",'--waitPid',$dummy.Id,'--verbose','--log',"`"$log`"" -PassThru
Stamp "起 Update.exe apply --waitPid $($dummy.Id) PID=$($a.Id)  (非silent/会重启)"

# 3) dummy 存活, 观察 8 秒 current/ 是否被换 (预期: 不动, apply 在等)
Stamp "--- 阶段A: dummy 存活, 预期 apply 等待中, current/ 不动 ---"
$changedAlive = $false
for ($i=0; $i -lt 8; $i++) {
  Start-Sleep -Seconds 1
  $v = Ver
  if ($v -ne $v0) { $changedAlive = $true; Stamp "  WARN sq.version 在 dummy 存活时就变了=$v (不该!)"; break }
}
if (-not $changedAlive) { Stamp "  OK dummy 存活 8 秒内 sq.version 始终=$(Ver) (apply 在等我们退出)" }
Stamp "  velopack 日志此刻尾部 (应见等待 PID):"
if (Test-Path $log) { Get-Content $log -Tail 6 | ForEach-Object { Write-Host "     $_" } }

# 4) 杀 dummy = 模拟我们 os._exit
Stamp "--- 阶段B: 杀 dummy PID=$($dummy.Id) (模拟老版 os._exit) ---"
Stop-Process -Id $dummy.Id -Force
$tk = Get-Date
$swappedAt = $null
for ($i=0; $i -lt 120; $i++) {
  Start-Sleep -Milliseconds 500
  $v = Ver
  if ($v -ne $v0) { $swappedAt = ((Get-Date) - $tk).TotalSeconds; Stamp ("  OK 换码完成! sq.version {0} -> {1}  (dummy 退出后 {2:N1} 秒)" -f $v0,$v,$swappedAt); break }
}
if (-not $swappedAt) { Stamp "  当前 sq.version=$(Ver) (60秒内未见版本变化)" }

# 5) 自动重启? 等几秒看新 CostFlow 进程
Stamp "--- 阶段C: 看是否自动重启 (auto-open) ---"
$started = $false
for ($i=0; $i -lt 30; $i++) {
  Start-Sleep -Seconds 1
  $p = Get-Process CostFlow -ErrorAction SilentlyContinue
  if ($p) { $started = $true; Stamp "  OK CostFlow 自动重启! PID=$(($p | Select-Object -First 1).Id) 内存=$([math]::Round((($p|Select-Object -First 1).WorkingSet64)/1MB))MB"; break }
}
if (-not $started) { Stamp "  未见 CostFlow 进程 (可能 apply 仍在收尾或未重启)" }

# 6) velopack 日志关键时间戳
Stamp "--- velopack apply 日志尾 40 行 (含时间戳, 证先等PID再换码) ---"
if (Test-Path $log) { Get-Content $log -Tail 40 | ForEach-Object { Write-Host "   $_" } }

# 7) 结论
Write-Host ""
if (-not $changedAlive -and $swappedAt) {
  Stamp "结论: PASS  --waitPid 确认: apply 等我们退出才换码, 退出后换码并(尝试)自动重启。"
  Stamp "      → '正在安装更新'框可盖到 os._exit, 退出瞬间 Velopack 接管 = 无空窗; 换码后自动打开。"
} else {
  Stamp "结论: 看上面日志判读 (changedAlive=$changedAlive swappedAt=$swappedAt started=$started)"
}

# 8) 还原回 2.1.14
Stamp "--- 还原: apply 2.1.14 回去 ---"
Get-Process CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Sleep -Seconds 2
if (Test-Path $restore) {
  $r = Start-Process $upd -ArgumentList 'apply','--package',"`"$restore`"",'--silent','--norestart' -PassThru -Wait
  Start-Sleep -Seconds 3
  Stamp "还原后 sq.version=$(Ver)"
} else { Stamp "还原包 2.1.14 不在, 跳过 (当前=$(Ver))" }
Get-Process CostFlow -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
Stamp "测试结束。"
