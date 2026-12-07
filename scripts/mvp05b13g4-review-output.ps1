#requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$PreparationRoot)
$ErrorActionPreference='Stop'
function Assert-WheelMetadata([string]$Path){
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $z=[IO.Compression.ZipFile]::OpenRead($Path)
    try {
        $prefix='integracao_bd_dominio-0.1.0.dist-info/'
        $names=@{};foreach($e in $z.Entries){if($names.ContainsKey($e.FullName)){throw 'Duplicate ZIP entry'};$names[$e.FullName]=$e}
        function TextEntry([string]$Name){
            if(-not $names.ContainsKey($Name)){throw 'Missing wheel metadata'}
            $reader=[IO.StreamReader]::new($names[$Name].Open(),[Text.Encoding]::UTF8)
            try{$reader.ReadToEnd()}finally{$reader.Dispose()}
        }
        $meta=TextEntry ($prefix+'METADATA')
        foreach($spec in @(@('Name','integracao-bd-dominio'),@('Version','0.1.0'))){
            $matchesFound=[regex]::Matches($meta,'(?m)^'+$spec[0]+': ([^\r\n]+)\r?$')
            if($matchesFound.Count -ne 1 -or $matchesFound[0].Groups[1].Value -cne $spec[1]){throw 'METADATA mismatch'}
        }
        $wm=TextEntry ($prefix+'WHEEL')
        foreach($spec in @(@('Wheel-Version','1.0'),@('Root-Is-Purelib','true'),@('Tag','py3-none-any'))){
            $matchesFound=[regex]::Matches($wm,'(?m)^'+$spec[0]+': ([^\r\n]+)\r?$')
            if($matchesFound.Count -ne 1 -or $matchesFound[0].Groups[1].Value -cne $spec[1]){throw 'WHEEL mismatch'}
        }
        $record=TextEntry ($prefix+'RECORD')
        $rows=@($record | ConvertFrom-Csv -Header path,hash,size)
        $fileNames=@($z.Entries | Where-Object { -not $_.FullName.EndsWith('/') } | ForEach-Object FullName)
        $seen=@{}
        foreach($row in $rows){
            if($seen.ContainsKey($row.path) -or -not $names.ContainsKey($row.path)){throw 'RECORD path mismatch'}
            $seen[$row.path]=$true
            if($row.path.EndsWith('/')){
                $empty='sha256=47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU'
                if($names[$row.path].Length -ne 0 -or -not (([string]::IsNullOrEmpty($row.hash) -and [string]::IsNullOrEmpty($row.size)) -or ($row.hash -ceq $empty -and $row.size -ceq '0'))){throw 'Invalid directory RECORD'}
                continue
            }
            if($row.path -ceq ($prefix+'RECORD')){
                if(-not [string]::IsNullOrEmpty($row.hash) -or -not [string]::IsNullOrEmpty($row.size)){throw 'RECORD self digest must be empty'}
                continue
            }
            if($row.hash -cnotmatch '^sha256=[A-Za-z0-9_-]{43}$' -or $row.size -notmatch '^\d+$'){throw 'RECORD digest/size invalid'}
            $entry=$names[$row.path];$stream=$entry.Open();$alg=[Security.Cryptography.SHA256]::Create()
            try{$digest=$alg.ComputeHash($stream)}finally{$stream.Dispose();$alg.Dispose()}
            $encoded=[Convert]::ToBase64String($digest).TrimEnd('=').Replace('+','-').Replace('/','_')
            if($row.hash -cne ('sha256='+$encoded) -or [long]$row.size -ne $entry.Length){throw 'RECORD integrity mismatch'}
        }
        foreach($n in $fileNames){if(-not $seen.ContainsKey($n)){throw 'File missing from RECORD'}}
    }finally{$z.Dispose()}
}
# Run only AFTER closing Sandbox. Reads output without loading code from it.
if($PreparationRoot -notmatch '^C:\\Program Files\\IBD-MVP05B-13G4-[a-fA-F0-9]{32}$'){throw 'Unexpected root'}
$out=$PreparationRoot+'\output'
$files=@(Get-ChildItem -LiteralPath $out -Force)
if($files.Count -ne 2 -or @($files|Where-Object {$_.PSIsContainer -or ($_.Attributes -band [IO.FileAttributes]::ReparsePoint)}).Count){throw 'Unexpected output'}
$r=Get-Content -LiteralPath ($out+'\result.json') -Raw|ConvertFrom-Json
if($r.status -cne 'PASS_TECHNICAL_NOT_RELEASE_APPROVAL' -or $r.wheel -cne 'integracao_bd_dominio-0.1.0-py3-none-any.whl'){throw 'Output not validated'}
$wheel=$out+'\'+$r.wheel
if((Get-FileHash -LiteralPath $wheel -Algorithm SHA256).Hash -ine $r.sha256 -or (Get-Item -LiteralPath $wheel).Length -ne $r.size){throw 'Output hash/size mismatch'}
$inputHash=(Get-FileHash -LiteralPath ($PreparationRoot+'\input\input.json') -Algorithm SHA256).Hash
if($inputHash -ine $r.input_sha256){throw 'Input provenance mismatch'}
Add-Type -AssemblyName System.IO.Compression.FileSystem
Assert-WheelMetadata $wheel
$zip=[IO.Compression.ZipFile]::OpenRead($wheel)
try {
    $manifest=Get-Content ($PreparationRoot+'\input\source-manifest.json') -Raw|ConvertFrom-Json
    $expected=@{};foreach($e in $manifest.files){if($e.role -eq 'package-source-candidate'){$expected[$e.path.Substring(4)]=$e}}
    $allowedDirs=@{'integracao_bd_dominio-0.1.0.dist-info/'=$true}
    foreach($n in $expected.Keys){$parts=$n.Split('/');for($i=1;$i -lt $parts.Length;$i++){$allowedDirs[($parts[0..($i-1)] -join '/')+'/']=$true}}
    $names=@{};$packageCount=0
    foreach($e in $zip.Entries){
        if($names.ContainsKey($e.FullName) -or $e.FullName -match '(^|/)\.\.(/|$)|[:\\]' -or $e.FullName.StartsWith('/')){throw 'Invalid ZIP path'}
        $names[$e.FullName]=$true
        if(@($e.FullName.TrimEnd('/').Split('/') | Where-Object { $_ -in @('','.','..') }).Count){throw 'Invalid ZIP component'}
        $kind=($e.ExternalAttributes -shr 16) -band 61440
        if($e.FullName.EndsWith('/')){
            if(-not $allowedDirs.ContainsKey($e.FullName) -or $e.Length -ne 0 -or $kind -notin @(0,16384)){throw 'Unexpected directory entry'}
            continue
        }
        if($kind -notin @(0,32768)){throw 'Special ZIP entry'}
        if($e.FullName.StartsWith('integracao_bd_dominio/')){
            if(-not $expected.ContainsKey($e.FullName)){throw 'Unexpected package file'}
            $entry=$expected[$e.FullName];$s=$e.Open();$alg=[Security.Cryptography.SHA256]::Create()
            try{$hash=([BitConverter]::ToString($alg.ComputeHash($s))).Replace('-','')}finally{$s.Dispose();$alg.Dispose()}
            if($hash -ine $entry.sha256 -or $e.Length -ne $entry.size_bytes){throw 'Package differs from snapshot'}
            $packageCount++
        } elseif(-not $e.FullName.StartsWith('integracao_bd_dominio-0.1.0.dist-info/')){throw 'Unexpected archive content'}
    }
    if($packageCount -ne $expected.Count){throw 'Incomplete package'}
} finally {$zip.Dispose()}
Write-Output "PASS_STATIC_REVIEW_NOT_RELEASE_APPROVAL=$wheel"
Write-Output "SHA256=$($r.sha256)"
