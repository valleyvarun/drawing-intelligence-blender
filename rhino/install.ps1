param(
    # Remove the plug-in from Rhino instead of installing it.
    [switch]$Uninstall,
    # Rhino versions to install for, such as 8 or 7,8; every installed Rhino from 7 on when omitted.
    [string[]]$Versions = @()
)
# Installs the plug-in as a Rhino package for the current user: each Rhino loads it the next time it starts.
# Nothing is written outside %APPDATA%\McNeel\Rhinoceros\packages.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$appRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$package = 'DrawingIntelligence'
$packages = Join-Path $env:APPDATA 'McNeel\Rhinoceros\packages'
$installed = @(7, 8, 9) | Where-Object {
    (Test-Path -LiteralPath "HKLM:\SOFTWARE\McNeel\Rhinoceros\$_.0\Install") -or
    (Test-Path -LiteralPath (Join-Path $env:ProgramFiles "Rhino $_\System\Rhino.exe"))
}
if (-not $installed) { throw 'Rhino 7 or newer was not found on this computer.' }
# "powershell -File" passes 7,8 as one piece of text.
$Versions = @($Versions | ForEach-Object { $_ -split ',' } | Where-Object { $_.Trim() } | ForEach-Object { [int]$_.Trim() })
if (-not $Versions) { $Versions = $installed }
foreach ($version in $Versions) {
    if ($installed -notcontains $version) {
        throw "Rhino $version is not installed here. Installed: $($installed -join ', '). Separate several versions with commas, as in -Versions 7,8."
    }
}

# A running Rhino keeps the plug-in file open. Nothing is changed for any version unless all can be.
foreach ($version in $Versions) {
    foreach ($loaded in @(Get-ChildItem -LiteralPath (Join-Path $packages "$version.0\$package") -Filter '*.rhp' -Recurse -ErrorAction SilentlyContinue)) {
        try { [IO.File]::Open($loaded.FullName, 'Open', 'ReadWrite', 'None').Dispose() }
        catch { throw "Rhino $version is using the plug-in. Close Rhino $version, then run this again." }
    }
}

if ($Uninstall) {
    foreach ($version in $Versions) {
        $folder = Join-Path $packages "$version.0\$package"
        if (Test-Path -LiteralPath $folder) {
            Remove-Item -LiteralPath $folder -Recurse -Force
            Write-Output "Removed the plug-in from Rhino $version."
        }
    }
    return
}

$plugin = Join-Path $PSScriptRoot 'dist\DrawingIntelligence.rhp'
if (-not (Test-Path -LiteralPath $plugin)) {
    & (Join-Path $PSScriptRoot 'build.ps1')
    if (-not (Test-Path -LiteralPath $plugin)) { throw 'The plug-in was not built.' }
}
$assembly = [Reflection.AssemblyName]::GetAssemblyName($plugin).Version
$release = "$($assembly.Major).$($assembly.Minor).$($assembly.Build)"
$manifest = @"
---
name: $package
version: $release
authors:
- valleyvarun
description: Live sync from Rhino to the Drawing Intelligence app.
url: https://github.com/valleyvarun/drawing-intelligence-blender
keywords:
- guid:c71f889e-2662-4479-92db-1f5e1b0c1c25
icon: icon.png
"@
$utf8 = New-Object Text.UTF8Encoding $false
foreach ($version in $Versions) {
    $folder = Join-Path $packages "$version.0\$package"
    $target = Join-Path $folder $release
    # Earlier releases of the package are replaced, as Rhino's package manager does.
    if (Test-Path -LiteralPath $folder) { Remove-Item -LiteralPath $folder -Recurse -Force }
    New-Item -ItemType Directory -Force -Path $target | Out-Null
    Copy-Item -LiteralPath $plugin -Destination $target
    Copy-Item -LiteralPath (Join-Path $appRoot 'wizard\icon\app.png') -Destination (Join-Path $target 'icon.png')
    [IO.File]::WriteAllText((Join-Path $target 'manifest.yml'), ($manifest -replace "`r`n", "`n") + "`n", $utf8)
    # Where this application is, for the play button to open it (see AppLocator in src/AppLink.cs).
    [IO.File]::WriteAllText((Join-Path $target 'app-root.txt'), $appRoot, $utf8)
    [IO.File]::WriteAllText((Join-Path $folder 'manifest.txt'), "$release`n", $utf8)
    Write-Output "Installed the plug-in for Rhino $version in $target"
}
Write-Output 'Start Rhino and run the DrawingIntelligence command to open the panel.'
