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
  -ApprovedBundleSha256 '95fd68334c3c604dee75ee5f4fdd43dc694c2f332236d3b956d2f8c43c17b600' `
  -ApprovedWorkflowSha '6eaca346f22113ef7bce9ee82a8a787113548f06'
exit $LASTEXITCODE
