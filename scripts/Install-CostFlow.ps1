# Windows PowerShell 5.1+. Download and verify only. Never run an installer automatically.
[CmdletBinding()]
param(
    [string]$Directory = (Join-Path ([Environment]::GetFolderPath('UserProfile')) 'Downloads'),
    [switch]$Checkout,
    [switch]$Offline
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

function Test-PackageFile([string]$Path, [long]$Bytes, [string]$Digest) {
    if (!(Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    $item = Get-Item -LiteralPath $Path -Force
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected file link' }
    if ($item.Length -ne $Bytes) { return $false }
    $hash = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try {
        return [BitConverter]::ToString($hash.ComputeHash($stream)).Replace('-','') -eq $Digest
    } finally {
        $stream.Dispose()
        $hash.Dispose()
    }
}

try {
    $repo = 'justintanghx/CostFlow'
    $index = 'docs/releases/velopack/releases.win.json'
    if ($Checkout) {
        $feed = Get-Content -Raw -LiteralPath (Join-Path (Split-Path $PSScriptRoot) $index) | ConvertFrom-Json
    } else {
        if ($Offline) { throw 'Offline requires checkout' }
        $feed = Invoke-RestMethod "https://raw.githubusercontent.com/$repo/main/$index" -TimeoutSec 60 -MaximumRedirection 0
    }
    $setup = $feed.Installer
    $version = $setup.Version
    $name = $setup.FileName
    if ($version -cnotmatch '^[0-9]+\.[0-9]+\.[0-9]+\z' -or
        $name -cnotmatch "^CostFlow-Full-Setup-$([regex]::Escape($version))(-r[0-9]+)?\.exe\z" -or
        $setup.SHA256 -notmatch '^[0-9a-f]{64}\z' -or
        $setup.Parts.Count -lt 1 -or $setup.Parts.Count -gt 32) { throw 'Invalid installer' }
    $sum = 0L
    $n = 0
    foreach ($part in $setup.Parts) {
        $n++
        $expected = if ($setup.Parts.Count -eq 1) { $name } else { '{0}.part{1:D3}' -f $name,$n }
        if ($part.name -cne $expected -or $part.bytes -lt 1 -or $part.bytes -ge 2147483648 -or
            $part.sha256 -notmatch '^[0-9a-f]{64}\z') { throw 'Invalid part' }
        $sum += [long]$part.bytes
    }
    if ($sum -ne $setup.Size) { throw 'Invalid total' }
    $folder = [IO.Directory]::CreateDirectory([IO.Path]::GetFullPath($Directory))
    if ($folder.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw 'Unexpected directory link' }
    $dest = Join-Path $folder.FullName $name
    if (Test-Path -LiteralPath $dest) {
        if (!(Test-PackageFile $dest $sum $setup.SHA256)) { throw 'File conflict' }
    } else {
        $sources = @()
        foreach ($part in $setup.Parts) {
            $file = Join-Path $folder.FullName $part.name
            if ($file -eq $dest) { $file += '.download' }
            if (!(Test-PackageFile $file $part.bytes $part.sha256)) {
                if ($Offline -or (Test-Path -LiteralPath $file)) { throw 'Invalid cached file' }
                $url = "https://github.com/$repo/releases/download/v$version/$($part.name)"
                $partial = "$file.partial"
                if (!(Test-Path -LiteralPath $partial)) {
                    [IO.File]::Open($partial, 'CreateNew').Dispose()
                } else {
                    # An existing partial is untrusted. Never append through a link.
                    $item = Get-Item -LiteralPath $partial -Force
                    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $item.LinkType) {
                        throw 'Unexpected cache link'
                    }
                }
                if ((Get-Item -LiteralPath $partial).Length -lt $part.bytes) {
                    & "$env:SystemRoot\System32\curl.exe" -q --fail --location --proto '=https' --proto-redir '=https' --retry 3 --connect-timeout 30 --speed-time 90 --speed-limit 1 --continue-at - --silent --output $partial $url 2>$null
                    if ($LASTEXITCODE -ne 0) { throw 'Transfer interrupted' }
                }
                if (!(Test-PackageFile $partial $part.bytes $part.sha256)) { throw 'Invalid download' }
                [IO.File]::Move($partial,$file)
            }
            $sources += $file
        }
        $temp = Join-Path $folder.FullName ([IO.Path]::GetRandomFileName())
        $out = [IO.File]::Open($temp, 'CreateNew')
        try {
            foreach ($file in $sources) {
                $inputStream = [IO.File]::OpenRead($file)
                try { $inputStream.CopyTo($out) } finally { $inputStream.Dispose() }
            }
        } finally { $out.Dispose() }
        if (!(Test-PackageFile $temp $sum $setup.SHA256)) { throw 'Invalid installer digest' }
        [IO.File]::Move($temp,$dest)
    }
    Write-Output "SHA256 verified $name $($setup.SHA256)"
} catch {
    [Console]::Error.WriteLine('CostFlow download or verification failed. Retry interrupted transfers. For damaged files use an empty folder. No setup launched.')
    exit 1
}
