[CmdletBinding()]
param([switch]$SmokeTwoEntries)

# Authorized 31-entry concurrent release gate; the full regression remains background-only.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location $repo
$cap = 4

function Get-JunitNodeId([System.Xml.XmlElement]$case) {
    $parts = @($case.classname -split '\.')
    if ($parts.Count -lt 2) { throw "unexpected JUnit classname: $($case.classname)" }
    $module = $case.classname
    return "$module::$($case.name)"
}

function Normalize-NodeId([string]$node) {
    $first = $node.IndexOf('::')
    if ($first -lt 1) { throw "unexpected pytest node id: $node" }
    $module = ($node.Substring(0, $first) -replace '/', '.' -replace '\.py$', '')
    $rest = $node.Substring($first + 2)
    $paramIndex = $rest.IndexOf('[')
    if ($paramIndex -ge 0) {
        $beforeParams = $rest.Substring(0, $paramIndex)
        $bracket = $rest.Substring($paramIndex, 1)
        $params = $rest.Substring($paramIndex + 1)
    } else {
        $beforeParams = $rest
        $bracket = ''
        $params = ''
    }
    $members = @($beforeParams -split '::')
    if ($members.Count -eq 2) { $module = $module + '.' + $members[0] }
    elseif ($members.Count -ne 1) { throw "unexpected pytest node id: $node" }
    return "$module::$($members[-1])$bracket$params"
}

function Write-ProgressLine($jobs, $entryTotal, $nodeTotal, $failed, $start, $outputRoot) {
    $completed = @($jobs | Where-Object { $_.Processed }).Count
    $executed = @($jobs | Where-Object { $_.Processed } | ForEach-Object { $_.NodeCount } | Measure-Object -Sum).Sum
    $elapsed = ((Get-Date) - $start).TotalMinutes
    $rate = if ($elapsed -gt 0) { $completed / $elapsed } else { 0 }
    $eta = if ($rate -gt 0) { ($entryTotal - $completed) / $rate } else { 'unknown' }
    Write-Host ("release-gate progress entries={0}/{1} nodes={2}/{3} failures={4} elapsed={5:N1}m throughput={6:N2} entries/m eta={7}" -f $completed,$entryTotal,$executed,$nodeTotal,$failed,$elapsed,$rate,$eta)
    $progress = [ordered]@{ start_time = $start.ToString('o'); total_entries = $entryTotal; total_nodes = $nodeTotal; completed_entries = $completed; executed_nodes = $executed; failures = $failed; elapsed_minutes = $elapsed; throughput_entries_per_minute = $rate; eta_minutes = $eta }
    $tmp = Join-Path $outputRoot 'progress.json.tmp'
    $target = Join-Path $outputRoot 'progress.json'
    $progress | ConvertTo-Json | Set-Content -LiteralPath $tmp -Encoding utf8
    Move-Item -LiteralPath $tmp -Destination $target -Force
}

python -m compileall -q costflow business_api tests CostFlow.py
if ($LASTEXITCODE) { exit 1 }
python scripts/gen_docs.py --check
if ($LASTEXITCODE) { exit 1 }
python scripts/phase9_encoding_guard.py --all
if ($LASTEXITCODE) { exit 1 }

$rows = Get-Content (Join-Path $PSScriptRoot 'release_gate_31.txt') |
    Where-Object { $_.Trim() -and -not $_.StartsWith('#') } |
    ForEach-Object {
        $fields = $_ -split "`t", 2
        [pscustomobject]@{ Path = $fields[0]; Keyword = if ($fields.Count -eq 2) { $fields[1] } else { '' } }
    }
if ($rows.Count -ne 31) { throw "release gate must contain exactly 31 entries; found $($rows.Count)" }
if ($SmokeTwoEntries) { $rows = @($rows | Select-Object -First 2); Write-Host 'release-gate smoke mode: two entries only' }
& python -m ruff check @($rows.Path)
if ($LASTEXITCODE) { exit 1 }

$root = Join-Path $repo ('release_gate_out\' + (Get-Date -Format 'yyyyMMddTHHmmss'))
New-Item -ItemType Directory -Path $root | Out-Null
Write-Host "release-gate artifacts=$root"
$jobs = @()
$failed = 0
$start = Get-Date
$expected = [System.Collections.Generic.HashSet[string]]::new([System.StringComparer]::Ordinal)
try {
    foreach ($row in $rows) {
        $collectArgs = @('-m', 'pytest', '--collect-only', '-q', $row.Path)
        if ($row.Keyword) { $collectArgs += @('-k', $row.Keyword) }
        $nodes = @(& python @collectArgs | Where-Object { $_ -match '::' })
        if (-not $nodes.Count) { throw "empty collection: $($row.Path)" }
        foreach ($node in $nodes) {
            if (-not $expected.Add((Normalize-NodeId $node))) { throw "duplicate collected node id: $node" }
        }
        $id = $jobs.Count
        $nodeFile = Join-Path $root "$id.nodes"
        $xmlFile = Join-Path $root "$id.xml"
        $stdoutFile = Join-Path $root "$id.stdout.txt"
        $stderrFile = Join-Path $root "$id.stderr.txt"
        Set-Content -LiteralPath $nodeFile -Value $nodes -Encoding utf8
        $job = Start-Job -ArgumentList $repo,$nodeFile,$xmlFile,$stdoutFile,$stderrFile -ScriptBlock {
            param($cwd, $nodesPath, $junitPath, $stdoutPath, $stderrPath)
            Set-Location $cwd
            $nodeIds = Get-Content -LiteralPath $nodesPath
            & python -m pytest -q "--junitxml=$junitPath" @nodeIds 1> $stdoutPath 2> $stderrPath
            exit $LASTEXITCODE
        }
        $jobs += [pscustomobject]@{ Job = $job; Id = $id; NodeFile = $nodeFile; XmlFile = $xmlFile; NodeCount = $nodes.Count; Processed = $false }
    }

    $totalNodes = @($jobs | ForEach-Object { $_.NodeCount } | Measure-Object -Sum).Sum
    while (@($jobs | Where-Object { -not $_.Processed }).Count -gt 0) {
        foreach ($item in @($jobs | Where-Object { -not $_.Processed -and $_.Job.State -in @('Completed', 'Failed', 'Stopped') })) {
            Receive-Job $item.Job -ErrorAction SilentlyContinue | Write-Output
            # Start-Job marks its child Stopped after `exit`, even for exit 0;
            # parent completion plus the JUnit verdict is the authoritative result.
            if ($item.Job.State -ne 'Completed') { $failed++; $item.Processed = $true; continue }
            if (-not (Test-Path -LiteralPath $item.XmlFile)) { $failed++; $item.Processed = $true; continue }
            python scripts/ci_check_pytest.py $item.XmlFile
            if ($LASTEXITCODE) { $failed++; $item.Processed = $true; continue }
            [xml]$report = Get-Content -LiteralPath $item.XmlFile
            $cases = @($report.SelectNodes('//testcase'))
            if ($cases.Count -ne $item.NodeCount -or @($report.SelectNodes('//testcase[skipped]')).Count -gt 0) { $failed++; $item.Processed = $true; continue }
            foreach ($case in $cases) {
                $actual = Get-JunitNodeId $case
                if (-not $expected.Remove($actual)) { $failed++ }
            }
            $item.Processed = $true
        }
        Write-ProgressLine $jobs $rows.Count $totalNodes $failed $start $root
        if (@($jobs | Where-Object { -not $_.Processed }).Count -gt 0) { Start-Sleep -Seconds 5 }
    }
    if ($failed -or $expected.Count) { throw "release gate failed: entries=$failed missing_or_duplicate_nodes=$($expected.Count)" }
} finally {
    $jobs | ForEach-Object { Remove-Job $_.Job -Force -ErrorAction SilentlyContinue }
}
