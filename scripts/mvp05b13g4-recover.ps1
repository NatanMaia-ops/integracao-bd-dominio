#requires -Version 5.1
[CmdletBinding()]
param()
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

function Relative([string]$p) {
    if([string]::IsNullOrWhiteSpace($p) -or $p.Contains('\') -or $p.Contains(':') -or $p.StartsWith('/')){throw 'Invalid relative path'}
    foreach($part in $p.Split('/')){
        if($part -in @('','.','..') -or $part.EndsWith('.') -or $part.EndsWith(' ') -or $part -match '[<>:"|?*\x00-\x1f]'){throw 'Invalid path component'}
    }
}
function SyncFile([string]$Source,[string]$Destination,[string]$Expected,[long]$Size) {

    Check $Source $Expected
    if((Get-Item -LiteralPath (LongPath $Source)).Length -ne $Size){throw 'Source size mismatch'}
    if(Test-Path -LiteralPath (LongPath $Destination)){
        if((Get-Item -LiteralPath (LongPath $Destination)).Length -eq $Size -and (Hash $Destination) -ceq $Expected){return $false}
    }
    $parent=Split-Path -Parent $Destination
    if(-not (Test-Path -LiteralPath (LongPath $parent))){New-Item -ItemType Directory -Path (LongPath $parent) -Force | Out-Null}
    if((Split-Path -Leaf $Source) -cne (Split-Path -Leaf $Destination)){
        # Metadata aliases only; runtime copies always retain their filenames.
        Copy-Item -LiteralPath (LongPath $Source) -Destination (LongPath $Destination) -Force
        Check $Destination $Expected
        if((Get-Item -LiteralPath (LongPath $Destination)).Length -ne $Size){throw 'Metadata copy size mismatch'}
        return $true
    }
    # Force copy only this already identified missing/divergent file.
    $log=@(& "$env:SystemRoot\System32\robocopy.exe" (Split-Path -Parent $Source) $parent (Split-Path -Leaf $Source) /COPY:DAT /DCOPY:DAT /IS /IT /R:0 /W:0 /XJ /NP /NFL /NDL /NJH /NJS 2>&1)
    $code=$LASTEXITCODE
    if($code -lt 0 -or $code -ge 8){throw "Robocopy failed: $code"}
    Check $Destination $Expected
    if((Get-Item -LiteralPath (LongPath $Destination)).Length -ne $Size){throw 'Destination size mismatch'}
    return $true
}
function InspectPartial([string]$Root,$AllowedFiles,$AllowedDirs,[string]$AdminSid){
    $stack=New-Object 'Collections.Generic.Stack[string]';$stack.Push($Root)
    while($stack.Count){
        $dir=$stack.Pop()
        $item=Get-Item -LiteralPath (LongPath $dir) -Force
        if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse refused'}
        $acl=Get-Acl -LiteralPath (LongPath $dir)
        if($acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin @($AdminSid,'S-1-5-32-544')){throw 'Unexpected owner'}
        if($dir -eq $Root -and -not $acl.AreAccessRulesProtected){throw 'Root DACL not protected'}
        foreach($r in $acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])){
            if($r.AccessControlType -ne 'Allow' -or $r.IdentityReference.Value -notin @($AdminSid,'S-1-5-18','S-1-5-32-544')){throw 'Unexpected partial ACL'}
        }
        foreach($i in @(Get-ChildItem -LiteralPath (LongPath $dir) -Force)){
            $full=$i.FullName.Replace('\\?\','')
            $rel=$full.Substring($Root.Length+1).Replace('\','/')
            if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse refused'}
            if($i.PSIsContainer){
                if(-not $AllowedDirs.ContainsKey($rel)){throw "Unexpected directory: $rel"}
                $stack.Push($full)
            }else{
                if(-not $AllowedFiles.ContainsKey($rel)){throw "Unexpected file/evidence: $rel"}
                $fa=Get-Acl -LiteralPath (LongPath $full)
                foreach($r in $fa.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier])){
                    if($r.AccessControlType -ne 'Allow' -or $r.IdentityReference.Value -notin @($AdminSid,'S-1-5-18','S-1-5-32-544')){throw 'Unexpected file ACL'}
                }
            }
        }
    }
}
function WriteExclusive([string]$Path,[string]$Text){
    $stream=[IO.File]::Open($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::None)
    try{$b=[Text.UTF8Encoding]::new($false).GetBytes($Text);$stream.Write($b,0,$b.Length)}finally{$stream.Dispose()}
}
$id=[Security.Principal.WindowsIdentity]::GetCurrent()
if($id.Name -ine 'NATANZINHO\natan' -or -not ([Security.Principal.WindowsPrincipal]::new($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Authorized elevated administrator required'}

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
$root='C:\Program Files\IBD-MVP05B-13G4-bd42a89b36a743e99080e6aa62cabf43'
$inputRoot=$root+'\input';$outputRoot=$root+'\output'
# Refuse any existing final evidence, including a partially written one.
foreach($path in @($root+'\build.wsb',$inputRoot+'\input.json')){
    if(Test-Path -LiteralPath $path){throw 'Final evidence exists; manual reconciliation required'}
}
if(@(Get-ChildItem -LiteralPath $outputRoot -Force).Count){throw 'Output must be empty'}
$allowed=@{};$dirs=@{'input'=$true;'output'=$true;'input/runtime'=$true;'input/source'=$true;'input/backend'=$true}
$plan=New-Object 'Collections.Generic.List[object]'
function AddPlan([string]$rel,[string]$src,[long]$size,[string]$hash){
    Relative $rel
    if($allowed.ContainsKey($rel)){throw 'Duplicate planned path'}
    $allowed[$rel]=$true
    $plan.Add([pscustomobject]@{relative=$rel;source=$src;size=$size;hash=$hash.ToUpperInvariant()})
    $parts=$rel.Split('/')
    for($i=1;$i -lt $parts.Length;$i++){$dirs[($parts[0..($i-1)] -join '/')]=$true}
}
$runtimeTree=@(SafeTree ($runtime+'\runtime'))
if($runtimeTree.Count -ne 3378){throw 'Source runtime count mismatch'}
foreach($e in $rm.files){Relative $e.path;AddPlan ('input/runtime/'+$e.path) ($runtime+'\runtime\'+$e.path.Replace('/','\')) $e.size_bytes $e.sha256}
foreach($e in $sm.files){Relative $e.path;AddPlan ('input/source/'+$e.path) (Join-Path $repo $e.path) $e.size_bytes $e.sha256}
# Preserve empty runtime directories too; reject reparse before traversal.
$stack=New-Object 'Collections.Generic.Stack[string]';$stack.Push($runtime+'\runtime')
while($stack.Count){
    $dir=$stack.Pop()
    foreach($i in @(Get-ChildItem -LiteralPath (LongPath $dir) -Force)){
        if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Source reparse refused'}
        if($i.PSIsContainer){
            $full=$i.FullName.Replace('\\?\','');$rel=$full.Substring(($runtime+'\runtime').Length+1).Replace('\','/')
            Relative $rel;$dirs['input/runtime/'+$rel]=$true;$stack.Push($full)
        }
    }
}
foreach($pair in @(
@('source-manifest.json',$sourceManifest),
@('runtime-manifest.json',($runtime+'\evidence\runtime-manifest.json')),
@(('backend/'+(Split-Path $backend -Leaf)),$backend),
@('mvp05b13g4-guest.ps1',(Join-Path $PSScriptRoot 'mvp05b13g4-guest.ps1')),
@('mvp05b13g4-validate-wheel.py',(Join-Path $PSScriptRoot 'mvp05b13g4-validate-wheel.py'))
)){
    AddPlan ('input/'+$pair[0]) $pair[1] (Get-Item -LiteralPath $pair[1]).Length (Hash $pair[1])
}
$allowed['input/readonly-probe.txt']=$true;$allowed['input/build-requirements.txt']=$true
InspectPartial $root $allowed $dirs $id.User.Value
# Prevalidate every source before the first mutation.
foreach($e in $plan){Check $e.source $e.hash;if((Get-Item -LiteralPath (LongPath $e.source)).Length -ne $e.size){throw 'Source size mismatch'}}
$changed=0;$reused=0
foreach($rel in @($dirs.Keys | Sort-Object Length)){
    $p=$root+'\'+$rel.Replace('/','\')
    if(-not (Test-Path -LiteralPath (LongPath $p))){New-Item -ItemType Directory -Path (LongPath $p) | Out-Null}
}
foreach($e in $plan){
    if(SyncFile $e.source ($root+'\'+$e.relative.Replace('/','\')) $e.hash $e.size){$changed++}else{$reused++}
}
$generated=@{
'readonly-probe.txt'='synthetic write-open probe'+[Environment]::NewLine
'build-requirements.txt'='uv-build==0.12.10 --hash=sha256:'+$backendHash.ToLowerInvariant()+[Environment]::NewLine
}
foreach($name in $generated.Keys){
    $p=$inputRoot+'\'+$name
    if(Test-Path -LiteralPath $p){
        if([IO.File]::ReadAllText($p) -cne $generated[$name]){throw 'Existing generated input differs; preserve for reconciliation'}
    }else{WriteExclusive $p $generated[$name]}
}
InspectPartial $root $allowed $dirs $id.User.Value
foreach($e in $plan){Check ($root+'\'+$e.relative.Replace('/','\')) $e.hash}
$list=@(SafeTree $inputRoot | ForEach-Object {[ordered]@{path=$_.FullName.Substring($inputRoot.Length+1).Replace('\','/');size=$_.Length;sha256=(Hash $_.FullName)}})
if($list.Count -ne ($plan.Count+2)){throw 'Final file count mismatch'}
$template=Get-Content (Join-Path $PSScriptRoot 'mvp05b13g4-sandbox.wsb') -Raw
$xml=$template.Replace('__INPUT__',[Security.SecurityElement]::Escape($inputRoot)).Replace('__OUTPUT__',[Security.SecurityElement]::Escape($outputRoot))
[void][xml]$xml
WriteExclusive ($inputRoot+'\input.json') ([ordered]@{files=$list;source_manifest_sha256=$sourceHash;runtime_manifest_sha256=$runtimeHash;backend_sha256=$backendHash} | ConvertTo-Json -Depth 6)
WriteExclusive ($root+'\build.wsb') $xml
Write-Output "PASS: reused=$reused copied_or_repaired=$changed runtime=3378"
Write-Output ("APPROVE_INPUT_SHA256="+(Hash ($inputRoot+'\input.json')))
Write-Output "CONFIG=$root\build.wsb"
# Failure/interrupt: preserve everything. Never auto-retry or clean up.