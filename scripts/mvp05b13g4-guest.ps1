#requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$ApprovedInputHash)
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function LongPath([string]$p){if($p.StartsWith('\\?\')){return $p};if($p -notmatch '^[A-Za-z]:\\'){throw 'Absolute local path required'};'\\?\'+$p}
function Hash([string]$p){(Get-FileHash -LiteralPath (LongPath $p) -Algorithm SHA256).Hash}
function Native([scriptblock]$command){ & $command; if($LASTEXITCODE -ne 0){throw "Native command failed: $LASTEXITCODE"} }
if($ApprovedInputHash -notmatch '^[A-Fa-f0-9]{64}$' -or (Hash 'C:\Input\input.json') -ine $ApprovedInputHash){throw 'Input pin mismatch'}
$inventory=Get-Content C:\Input\input.json -Raw | ConvertFrom-Json
$actual=@(Get-ChildItem -LiteralPath (LongPath 'C:\Input') -Recurse -File -Force | Where-Object FullName -ne '\\?\C:\Input\input.json')
if($actual.Count -ne $inventory.files.Count){throw 'Input file count mismatch'}
foreach($entry in $inventory.files){
    if($entry.path -match '(^|/)\.\.(/|$)|[:\\]' -or $entry.path.StartsWith('/')){throw 'Invalid inventory path'}
    $p='C:\Input\'+$entry.path.Replace('/','\')
    if((Hash $p) -ine $entry.sha256 -or (Get-Item -LiteralPath (LongPath $p)).Length -ne $entry.size){throw 'Input mismatch'}
}
if(@(Get-ChildItem -LiteralPath (LongPath 'C:\Input') -Recurse -Force | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count){throw 'Input reparse point'}
# Fail closed: no enabled non-loopback adapter and no default route.
$adapters=@(Get-NetAdapter -IncludeHidden -ErrorAction Stop | Where-Object { $_.Status -eq 'Up' -and $_.InterfaceType -ne 24 })
$routes=@(Get-NetRoute -ErrorAction Stop | Where-Object DestinationPrefix -in @('0.0.0.0/0','::/0'))
if($adapters.Count -or $routes.Count){throw 'Networking isolation not demonstrated'}
if(@(Get-ChildItem C:\Output -Force).Count -or (Test-Path C:\Build)){throw 'Output/work already exists'}
# Test mapping protection on a disposable probe created by preparation.
$denied=$false
try{$f=[IO.File]::Open('C:\Input\readonly-probe.txt','Open','Write','None');$f.Dispose()}catch [UnauthorizedAccessException]{$denied=$true}
if(-not $denied){throw 'Input mapping is writable or probe result inconclusive'}
New-Item -ItemType Directory C:\Build | Out-Null
$env:TEMP='C:\Build';$env:TMP='C:\Build'
Remove-Item Env:PYTHONPATH,Env:PYTHONHOME -ErrorAction SilentlyContinue
$env:PYTHONNOUSERSITE='1';$env:PYTHONDONTWRITEBYTECODE='1';$env:PIP_CONFIG_FILE='NUL'
$env:PIP_NO_INDEX='1';$env:UV_OFFLINE='1'
$py='C:\Input\runtime\python\python.exe'
# Bootstrap explicitly from the distribution's bundled wheel; no download.
foreach($required in @('Lib\venv\__init__.py','Lib\ensurepip\__init__.py','Lib\ensurepip\_bundled\pip-25.0.1-py3-none-any.whl','Lib\venv\scripts\nt\python.exe')){
    if(-not (Test-Path -LiteralPath ('C:\Input\runtime\python\'+$required) -PathType Leaf)){throw 'Offline pip bootstrap component missing'}
}
Native {& $py -I -B -m venv --without-pip C:\Build\venv}
Native {& 'C:\Build\venv\Scripts\python.exe' -I -B -m ensurepip --default-pip}
Native {& 'C:\Build\venv\Scripts\python.exe' -I -B -m pip --version}
$python='C:\Build\venv\Scripts\python.exe'
Native {& $python -I -B -m pip --isolated install --no-index --no-deps --require-hashes --find-links C:\Input\backend -r C:\Input\build-requirements.txt}
Copy-Item C:\Input\source C:\Build\source -Recurse
Native {& $python -I -B -m pip --isolated wheel --no-index --no-deps --no-cache-dir --no-build-isolation --wheel-dir C:\Build\wheel C:\Build\source}
# Static ZIP validation only; does not import the project or install its wheel.
Native {& $python -I -B C:\Input\mvp05b13g4-validate-wheel.py C:\Build\wheel C:\Input\source C:\Input\source-manifest.json}
$wheels=@(Get-ChildItem C:\Build\wheel -Filter *.whl)
if($wheels.Count -ne 1){throw 'Unexpected output'}
$w=$wheels[0]
Copy-Item -LiteralPath $w.FullName -Destination C:\Output
[ordered]@{status='PASS_TECHNICAL_NOT_RELEASE_APPROVAL';wheel=$w.Name;sha256=(Hash $w.FullName);size=$w.Length;input_sha256=$ApprovedInputHash;network_up_adapters=$adapters.Count;default_routes=$routes.Count} | ConvertTo-Json | Set-Content C:\Output\result.json -Encoding UTF8
Write-Output 'PASS: candidate in C:\Output. Close Sandbox before host review.'
