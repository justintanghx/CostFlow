# Public frozen bundle only. Team approval is required before -Execute.
[CmdletBinding()]
param([switch]$Execute)
$ErrorActionPreference = 'Stop'
$helper = Join-Path $PSScriptRoot 'Publish-CostFlowSigningLaunch.ps1'
$bundle = Join-Path $PSScriptRoot 'owner-launch.json'
if ((Get-FileHash -LiteralPath $helper -Algorithm SHA256).Hash.ToLowerInvariant() -cne '7518fb8a2b15ef63137e6ad004c9f547e24112c968fc1d8ce3907db5e89ef4a4') { throw 'Frozen owner helper changed' }
$mode = 'Check'
if ($Execute) { $mode = 'PublishAndDispatch' }
$global:LASTEXITCODE = 0
& $helper -Mode $mode -Bundle $bundle `
  -ApprovedBundleSha256 '8f06a8b608a48ae7f8bab2e762b3eed17c92e8118f190dae4e07961541a55d57' `
  -ApprovedWorkflowSha '15770c9ec2e8a0debe05dafb24a2ef1160e322e3'
exit $LASTEXITCODE
