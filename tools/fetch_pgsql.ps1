param(
    [string]$Version = '16.4',
    [string]$Dest = (Join-Path $PSScriptRoot '..\vendor')
)

# ASCII-only on purpose: Windows PowerShell 5.1 reads .ps1 without a BOM in
# the system code page, so UTF-8 Cyrillic text would be garbled.
$ErrorActionPreference = 'Stop'
$Dest = [IO.Path]::GetFullPath($Dest)
$pgsql = Join-Path $Dest 'pgsql'
$pgctl = Join-Path $pgsql 'bin\pg_ctl.exe'

if (Test-Path $pgctl) {
    Write-Host "PostgreSQL is already unpacked: $pgsql"
    exit 0
}

New-Item -ItemType Directory -Force -Path $Dest | Out-Null
$zip = Join-Path $Dest "postgresql-$Version-1-windows-x64-binaries.zip"
$url = "https://get.enterprisedb.com/postgresql/postgresql-$Version-1-windows-x64-binaries.zip"

Write-Host "Downloading PostgreSQL $Version from get.enterprisedb.com ..."
Invoke-WebRequest -Uri $url -OutFile $zip -UseBasicParsing

Write-Host "Unpacking ..."
Expand-Archive -Path $zip -DestinationPath $Dest -Force
Remove-Item $zip -Force

if (-not (Test-Path $pgctl)) {
    throw "The archive has no pgsql\bin\pg_ctl.exe - check version $Version."
}

Write-Host "Done: $pgsql"
