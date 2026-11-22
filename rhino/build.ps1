param(
    [string]$Output = '',
    # Folder holding RhinoCommon.dll and Eto.dll; found from the installed Rhino when omitted.
    [string]$RhinoSystem = ''
)
# Compiles DrawingIntelligence.rhp with the C# compiler included in Windows (.NET Framework 4.x).
# It is built against the oldest installed Rhino (7 or newer), so the one file loads in Rhino 7, 8, and later.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$appRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if (-not $Output) { $Output = Join-Path $PSScriptRoot 'dist\DrawingIntelligence.rhp' }
$csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
if (-not (Test-Path -LiteralPath $csc)) { $csc = Join-Path $env:WINDIR 'Microsoft.NET\Framework\v4.0.30319\csc.exe' }
if (-not (Test-Path -LiteralPath $csc)) { throw 'The .NET Framework 4.8 C# compiler was not found.' }
if (-not $RhinoSystem) {
    foreach ($version in @('7', '8', '9')) {
        $candidates = @()
        $key = "HKLM:\SOFTWARE\McNeel\Rhinoceros\$version.0\Install"
        if (Test-Path -LiteralPath $key) {
            $installed = (Get-ItemProperty -LiteralPath $key).PSObject.Properties['Path']
            if ($installed -and $installed.Value) { $candidates += $installed.Value }
        }
        $candidates += Join-Path $env:ProgramFiles "Rhino $version\System"
        foreach ($candidate in $candidates) {
            if (-not $RhinoSystem -and (Test-Path -LiteralPath (Join-Path $candidate 'RhinoCommon.dll'))) {
                $RhinoSystem = $candidate
            }
        }
    }
}
if (-not $RhinoSystem -or -not (Test-Path -LiteralPath (Join-Path $RhinoSystem 'RhinoCommon.dll'))) {
    throw 'Rhino 7 or newer is required to build the plug-in: RhinoCommon.dll was not found. Supply its folder with -RhinoSystem.'
}
$icon = Join-Path $appRoot 'wizard\icon\app.ico'
$logo = Join-Path $appRoot 'wizard\icon\app.png'
$sources = Get-ChildItem -LiteralPath (Join-Path $PSScriptRoot 'src') -Filter '*.cs' | ForEach-Object { $_.FullName }
New-Item -ItemType Directory -Force -Path (Split-Path -Parent $Output) | Out-Null
$references = @('System.dll', 'System.Core.dll', 'System.Drawing.dll',
    (Join-Path $RhinoSystem 'RhinoCommon.dll'), (Join-Path $RhinoSystem 'Eto.dll'))
# Eto is built for .NET Standard on some Rhino versions; the facade lets this compiler read it.
$facade = Join-Path (Split-Path -Parent $csc) 'netstandard.dll'
if (Test-Path -LiteralPath $facade) { $references += $facade }
$arguments = @('/nologo', '/warnaserror+', '/optimize+', '/target:library', '/platform:anycpu', "/out:$Output",
    "/resource:$icon,DrawingIntelligence.RhinoLink.app.ico", "/resource:$logo,DrawingIntelligence.RhinoLink.app.png")
foreach ($reference in $references) { $arguments += "/r:$reference" }
& $csc @arguments @sources
if ($LASTEXITCODE -ne 0) { throw 'The Rhino plug-in did not compile.' }
Write-Output "Built $Output against $RhinoSystem"
