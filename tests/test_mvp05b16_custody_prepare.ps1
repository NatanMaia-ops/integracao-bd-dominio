Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$path=Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\homologacao\sftp-windows\prepare-operational-custody.ps1'
. $path
$script:passed=0
function Check([string]$Name,[scriptblock]$Body){& $Body;$script:passed++;"PASS $Name"}
function Reject([scriptblock]$Body,[string]$Expected){try{& $Body}catch{if($_.Exception.Message -notlike ('*'+$Expected+'*')){throw};return};throw 'Expected rejection'}
Check 'invalid run id rejected' {Reject {Get-CustodyPlan '..\outside'} 'RunIdInvalid'}
Check 'fixed paths and five pinned scripts' {$p=Get-CustodyPlan 'synthetic-01';if($p.Files.Count -ne 5 -or $p.Run -cne 'C:\ProgramData\IBD\homologacao\mvp-05b-runs\synthetic-01'){throw 'plan differs'}}
Check 'apply without confirmation rejected' {Reject {Invoke-CustodyPreparation Apply 'synthetic-01' $false} 'AdministrativeConfirmationRequired'}
Check 'apply with confirmation remains blocked' {Reject {Invoke-CustodyPreparation Apply 'synthetic-01' $true} 'ApplyBlocked'}
Check 'protected ACL observation does not claim effective rights' {
    $acl=[pscustomobject]@{Owner='synthetic-owner';AreAccessRulesProtected=$true;Access=@()}
    $result=ConvertTo-CustodyAclObservation 'synthetic' $acl
    if(-not $result.DaclProtected -or $result.EffectiveRights -cne 'NOT_PROVEN'){throw 'unexpected ACL result'}
}
Check 'unprotected ACL observation preserves inheritance state' {
    $acl=[pscustomobject]@{Owner='synthetic-owner';AreAccessRulesProtected=$false;Access=@()}
    $result=ConvertTo-CustodyAclObservation 'synthetic' $acl
    if($result.DaclProtected -or $result.EffectiveRights -cne 'NOT_PROVEN'){throw 'unexpected ACL result'}
}
Check 'no Docker or filesystem mutators in code' {$t=$null;$e=$null;$ast=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$t,[ref]$e);$commands=@($ast.FindAll({param($n)$n -is [Management.Automation.Language.CommandAst]},$true)|ForEach-Object {$_.GetCommandName()});if(@($commands|Where-Object {$_ -match '^(docker|New-Item|Remove-Item|Copy-Item|Set-Acl|Set-Item|Move-Item)' }).Count){throw 'mutator found'}}
"SUMMARY PASS=$script:passed FAIL=0"
