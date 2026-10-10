# Public launch barrier only. No credential reads, new target or key lifecycle.
# The existing approved owner runs in this SAME pwsh process after Job assignment.
[CmdletBinding()]
param(
    [string]$StartToken, [string]$Version, [string]$Approval,
    [string]$ApprovalSha256, [string]$PolicySha256,
    [string]$InputRoot, [string]$OutputRoot
)
$ErrorActionPreference = 'Stop'
if ($StartToken -cnotmatch '^[0-9a-f]{32}$' -or
    [Console]::ReadLine() -cne $StartToken) { throw 'Owned launch barrier rejected' }
& (Join-Path $PSScriptRoot 'Invoke-PreparedSigning.ps1') -WrapperMode `
    -Version $Version -Approval $Approval -ApprovalSha256 $ApprovalSha256 `
    -PolicySha256 $PolicySha256 -InputRoot $InputRoot -OutputRoot $OutputRoot `
    -Confirmation 'SIGN ONLY THE APPROVED CURRENT COSTFLOW ARTIFACT'
exit $LASTEXITCODE
