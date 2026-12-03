<#
.SYNOPSIS
    One-time setup of pdx-local-ai v0.0.1 for GhostFleet approvals (Windows x64).
.DESCRIPTION
    Downloads the public release, checks its SHA-256, installs it under .tools\ (never committed),
    creates a profile, registers .ghostfleet\approvals as a source root, and writes
    .ghostfleet\pdx-local.json. Read WINDOWS-RUNTIME-TERMS.txt and THIRD-PARTY-NOTICES.txt in the
    downloaded package first; you must pass -AcceptWindowsRuntimeTerms yourself.
#>
[CmdletBinding()]
param(
    [switch]$AcceptWindowsRuntimeTerms,
    [string]$Principal = "ghostfleet-local",
    [string]$WorkspaceId = "00000000-0000-4000-8000-0000000000a1"
)
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
$tools = Join-Path $root ".tools"
$zip = Join-Path $tools "pdx-local-ai.zip"
$expected = "eb206a6fc39d92cb1d487e8c31e27bbcf275bfd85de8bf6eed40ad346acb6954"
$url = "https://github.com/prodocux/pdx-local-ai/releases/download/v0.0.1/pdx-local-ai-windows-x64-v0.0.1.zip"

New-Item -ItemType Directory -Force $tools | Out-Null
if (-not (Test-Path $zip)) { Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $zip }
$actual = (Get-FileHash $zip -Algorithm SHA256).Hash.ToLower()
if ($actual -ne $expected) { throw "pdx-local-ai.zip SHA-256 mismatch: $actual" }
$pkg = Join-Path $tools "pdx-local-ai"
Expand-Archive $zip $pkg -Force
$installer = Get-ChildItem $pkg -Recurse -Filter install.ps1 | Select-Object -First 1
if (-not $AcceptWindowsRuntimeTerms) {
    Write-Host "Read the terms in $($installer.DirectoryName), then rerun with -AcceptWindowsRuntimeTerms."
    exit 1
}
$app = Join-Path $tools "runtime\app"
$profileDir = Join-Path $tools "runtime\profile"
& $installer.FullName -TargetDir $app -ProfileDir $profileDir -AcceptWindowsRuntimeTerms
$exe = Join-Path $app "pdx-local.exe"
& $exe init --profile-dir $profileDir --workspace-id $WorkspaceId --principal-id $Principal | Out-Host

$approvals = Join-Path $root ".ghostfleet\approvals"
New-Item -ItemType Directory -Force $approvals | Out-Null
Set-Content (Join-Path $approvals "README.md") "GhostFleet approval requests are written here for pdx-local-ai." -Encoding UTF8
$out = & $exe source add $approvals --principal-id $Principal --inherit-read --profile-dir $profileDir | Out-String
$rootId = [regex]::Match($out, 'Root ID:\s*([0-9a-f-]{36})').Groups[1].Value
if (-not $rootId) { throw "could not read the source root id:`n$out" }
& $exe source scan $rootId --profile-dir $profileDir | Out-Host

[ordered]@{
    exe = $exe; catalog = (Join-Path $profileDir "catalog.sqlite"); profile_dir = $profileDir
    workspace_id = $WorkspaceId; principal_id = $Principal; evidence_dir = $approvals; evidence_root_id = $rootId
} | ConvertTo-Json | Set-Content (Join-Path $root ".ghostfleet\pdx-local.json") -Encoding UTF8
Write-Host "pdx-local-ai is ready. Approve GhostFleet tasks with: $exe task approve <task_id> --profile-dir `"$profileDir`""
