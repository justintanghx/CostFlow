param([Parameter(Mandatory=$true)][string]$BlocksPath)
$ErrorActionPreference = 'Stop'
$blocks = Get-Content -LiteralPath $BlocksPath -Raw | ConvertFrom-Json
$count = 0
foreach ($block in $blocks) {
  $tokens = $null
  $errors = $null
  $null = [System.Management.Automation.Language.Parser]::ParseInput($block.run, [ref]$tokens, [ref]$errors)
  if ($errors.Count -ne 0) { throw 'Workflow PowerShell parsing failed' }
  $count++
}
@{ parsed_blocks = $count; windows_execution = $false; status = 'passed' } | ConvertTo-Json -Compress
