#requires -Version 5.1
[CmdletBinding()]
param([string]$RunId=([guid]::NewGuid().ToString('N')))
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
function LongPath([string]$p){if($p.StartsWith('\\?\')){return $p};if($p -notmatch '^[A-Za-z]:\\'){throw 'Absolute local path required'};'\\?\'+$p}
function Hash([string]$p){(Get-FileHash -LiteralPath (LongPath $p) -Algorithm SHA256).Hash.ToUpperInvariant()}
function Check([string]$p,[string]$hash){if((Hash $p) -cne $hash){throw "Hash mismatch: $p"}}
function SafeTree([string]$p){
    $stack=New-Object 'Collections.Generic.Stack[string]';$stack.Push((LongPath $p))
    $files=New-Object 'Collections.Generic.List[object]'
    while($stack.Count){
        $dir=$stack.Pop()
        if((Get-Item -LiteralPath $dir -Force).Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse refused'}
        foreach($i in @(Get-ChildItem -LiteralPath $dir -Force)){
            if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse refused'}
            if($i.PSIsContainer){$stack.Push($i.FullName)}else{$files.Add([pscustomobject]@{FullName=$i.FullName.Replace('\\?\','');Length=$i.Length})}
        }
    }
    $files.ToArray()
}
$id=[Security.Principal.WindowsIdentity]::GetCurrent()
if($id.Name -ine 'NATANZINHO\natan' -or -not ([Security.Principal.WindowsPrincipal]::new($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Authorized elevated administrator required'}
if($RunId -notmatch '^[a-fA-F0-9]{32}$'){throw 'Invalid run id'}
$repo=Split-Path -Parent $PSScriptRoot
$runtime='C:\IBDH\a3debcf71eed4c16b1548bc3e0f90053'
$runtimeHash='B3EED2FDA1E949BD5A89CD1638EAFD7CF8BE5069BDA099B100F5D3B0FDADBC75'
$sourceHash='22AA42E9D3D73D2CFB31C1F4688FAFE255C14740446B22B8ED81D59B33F0B01A'
$backendHash='BF3A726F04C5EFD5BA3C7699F4113FCD98A96226E0ECF35635140AEFBD1B7195'
$backend='C:\Program Files\IBD-MVP05B-13F2-b1bde952138c4409b998750282cd4eb2\artifacts\uv_build-0.12.10-py3-none-win_amd64.whl'
$sourceManifest=Join-Path $repo 'docs\homologacao\mvp-05b13g1-source-manifest.json'
Check $sourceManifest $sourceHash;Check ($runtime+'\evidence\runtime-manifest.json') $runtimeHash;Check $backend $backendHash
if((Get-Content ($runtime+'\evidence\runtime-manifest.sha256') -Raw).Trim() -cne $runtimeHash){throw 'Runtime pin mismatch'}
$rm=Get-Content ($runtime+'\evidence\runtime-manifest.json') -Raw|ConvertFrom-Json
$sm=Get-Content $sourceManifest -Raw|ConvertFrom-Json
if($sm.files.Count -ne 43 -or $rm.files.Count -ne 3378 -or $rm.python_exe_relative_path -cne 'python/python.exe'){throw 'Unexpected manifest structure'}
foreach($e in $sm.files){
    if($e.path -match '(^|/)\.\.(/|$)|[:\\]' -or $e.path.StartsWith('/')){throw 'Invalid source path'}
    Check (Join-Path $repo $e.path) $e.sha256.ToUpperInvariant()
}
$root='C:\Program Files\IBD-MVP05B-13G4-'+$RunId
if(Test-Path -LiteralPath $root){throw 'Destination exists; preserve and reconcile'}
$acl=New-Object Security.AccessControl.DirectorySecurity
$acl.SetAccessRuleProtection($true,$false);$acl.SetOwner($id.User)
foreach($sid in @($id.User.Value,'S-1-5-18','S-1-5-32-544')){
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new($sid),'FullControl','ContainerInherit,ObjectInherit','None','Allow'))
}
# No ACL changes to existing objects. New root starts protected.
[void][IO.Directory]::CreateDirectory($root,$acl)
$inputRoot=$root+'\input';$outputRoot=$root+'\output'
foreach($d in @($inputRoot,$outputRoot,$inputRoot+'\backend',$inputRoot+'\source')){[void][IO.Directory]::CreateDirectory($d)}
& "$env:SystemRoot\System32\robocopy.exe" ($runtime+'\runtime') ($inputRoot+'\runtime') /E /COPY:DAT /DCOPY:DAT /R:0 /W:0 /XJ /NP
if($LASTEXITCODE -ge 8 -or $LASTEXITCODE -lt 0){throw 'Runtime copy failed; preserve partial bundle'}
$files=@(SafeTree ($inputRoot+'\runtime'))
if($files.Count -ne 3378){throw 'Runtime file count mismatch'}
foreach($e in $rm.files){
    if($e.path -match '(^|/)\.\.(/|$)|[:\\]' -or $e.path.StartsWith('/')){throw 'Invalid runtime path'}
    $p=$inputRoot+'\runtime\'+$e.path.Replace('/','\')
    Check $p $e.sha256.ToUpperInvariant()
    if((Get-Item -LiteralPath (LongPath $p)).Length -ne $e.size_bytes){throw 'Runtime size mismatch'}
}
foreach($e in $sm.files){
    $to=Join-Path ($inputRoot+'\source') $e.path
    [void][IO.Directory]::CreateDirectory((Split-Path -Parent $to))
    Copy-Item -LiteralPath (Join-Path $repo $e.path) -Destination $to
    Check $to $e.sha256.ToUpperInvariant()
}
Copy-Item -LiteralPath $sourceManifest -Destination ($inputRoot+'\source-manifest.json')
Copy-Item -LiteralPath ($runtime+'\evidence\runtime-manifest.json') -Destination ($inputRoot+'\runtime-manifest.json')
Copy-Item -LiteralPath $backend -Destination ($inputRoot+'\backend')
Check ($inputRoot+'\backend\'+(Split-Path $backend -Leaf)) $backendHash
foreach($name in @('mvp05b13g4-guest.ps1','mvp05b13g4-validate-wheel.py')){Copy-Item -LiteralPath (Join-Path $PSScriptRoot $name) -Destination $inputRoot}
Set-Content -LiteralPath ($inputRoot+'\readonly-probe.txt') -Value 'synthetic write-open probe' -Encoding ASCII
Set-Content -LiteralPath ($inputRoot+'\build-requirements.txt') -Value ('uv-build==0.12.10 --hash=sha256:'+$backendHash.ToLowerInvariant()) -Encoding ASCII
$list=@(SafeTree $inputRoot | ForEach-Object {[ordered]@{path=$_.FullName.Substring($inputRoot.Length+1).Replace('\','/');size=$_.Length;sha256=(Hash $_.FullName)}})
[ordered]@{files=$list;source_manifest_sha256=$sourceHash;runtime_manifest_sha256=$runtimeHash;backend_sha256=$backendHash} | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath ($inputRoot+'\input.json') -Encoding UTF8
$pin=Hash ($inputRoot+'\input.json')
$template=Get-Content (Join-Path $PSScriptRoot 'mvp05b13g4-sandbox.wsb') -Raw
$xml=$template.Replace('__INPUT__',[Security.SecurityElement]::Escape($inputRoot)).Replace('__OUTPUT__',[Security.SecurityElement]::Escape($outputRoot))
[void][xml]$xml
Set-Content -LiteralPath ($root+'\build.wsb') -Value $xml -Encoding UTF8
Write-Output "CONFIG=$root\build.wsb"
Write-Output "APPROVE_INPUT_SHA256=$pin"
Write-Output 'No Sandbox or Python started. Review config and approve input pin independently before opening.'
