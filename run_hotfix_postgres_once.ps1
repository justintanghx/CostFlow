param(
    [string[]]$TestPaths = @(
        'tests/test_cost_code_override_runtime_acl_postgres.py',
        'tests/test_cloud_edit_responsiveness_postgres.py::test_two_desktops_edit_code_and_amount_without_waiting_for_other_project'
    )
)
$ErrorActionPreference = 'Stop'
$name = 'costflow-hotfix-089-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$adminPassword = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
$runtimePassword = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(24))
$started = $false
try {
    $container = docker run --rm -d --name $name `
        -e "POSTGRES_PASSWORD=$adminPassword" -e POSTGRES_DB=costflow_shadow `
        -p 127.0.0.1::5432 postgres:16-alpine
    if ($LASTEXITCODE -ne 0) { throw 'Isolated PostgreSQL failed to start' }
    $started = $true
    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        # The image briefly starts a socket-only server during initdb, then
        # stops it. Do not mistake that transient server for the final one.
        $startupLog = docker logs $name 2>&1 | Out-String
        if ($startupLog.Contains('PostgreSQL init process complete; ready for start up.')) {
            docker exec $name pg_isready -U postgres -d costflow_shadow *> $null
            if ($LASTEXITCODE -eq 0) { $ready = $true; break }
        }
        Start-Sleep -Milliseconds 500
    }
    if (-not $ready) { throw 'Isolated PostgreSQL did not become ready' }
    $sql = "create role costflow_business login password '$runtimePassword'"
    $roleOutput = docker exec $name psql -U postgres -d costflow_shadow -v ON_ERROR_STOP=1 -c $sql 2>&1 | Out-String
    if ($LASTEXITCODE -ne 0) {
        $safeOutput = $roleOutput.Replace($runtimePassword, '[redacted]')
        throw "Isolated runtime role setup failed: $safeOutput"
    }
    docker exec $name psql -U postgres -d costflow_shadow -v ON_ERROR_STOP=1 `
        -c 'create role anon; create role authenticated' *> $null
    if ($LASTEXITCODE -ne 0) { throw 'Isolated Supabase-compatible role setup failed' }
    $portLine = docker port $name 5432/tcp
    $port = [int]([regex]::Match($portLine, ':(\d+)$').Groups[1].Value)
    if ($port -le 0) { throw 'Isolated loopback port was not resolved' }
    $env:COSTFLOW_TEST_POSTGRES_ADMIN_DSN = "postgresql://postgres:$adminPassword@127.0.0.1:$port/costflow_shadow"
    $env:COSTFLOW_TEST_POSTGRES_DSN = "postgresql://costflow_business:$runtimePassword@127.0.0.1:$port/costflow_shadow"
    $env:QT_QPA_PLATFORM = 'offscreen'
    Write-Host "Running isolated PostgreSQL regression on 127.0.0.1:$port"
    & '..\venv-e1753a97-3137-private-temp\Scripts\python.exe' -m pytest -q @TestPaths
    if ($LASTEXITCODE -ne 0) { throw 'Isolated PostgreSQL regression failed' }
}
finally {
    Remove-Item Env:COSTFLOW_TEST_POSTGRES_DSN -ErrorAction SilentlyContinue
    Remove-Item Env:COSTFLOW_TEST_POSTGRES_ADMIN_DSN -ErrorAction SilentlyContinue
    Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue
    if ($started) { docker stop $name *> $null }
}
