Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$path=Join-Path $PSScriptRoot 'test_mvp05b16_ntfs_integration.ps1'
. $path
$script:passed=0
function Check([string]$TestLabel,[scriptblock]$Body){& $Body;$script:passed++;"PASS $TestLabel"}
function Reject([scriptblock]$Body){$failed=$false;try{& $Body}catch{$failed=$true};if(-not $failed){throw 'Expected rejection'}}
Check 'wrong root rejected' {Reject {Assert-NtfsLabInputs 'C:\other' 'run-01' $true $true}}
Check 'repository rejected' {Reject {Assert-NtfsLabInputs 'C:\Projetos\integracao-bd-dominio' 'run-01' $true $true}}
Check 'ProgramData rejected' {Reject {Assert-NtfsLabInputs 'C:\ProgramData\IBD' 'run-01' $true $true}}
Check 'non-elevated rejected' {Reject {Assert-NtfsLabInputs 'C:\IBD-NTFS-SYNTHETIC' 'run-01' $false $true}}
Check 'missing explicit elevated consent rejected' {Reject {Assert-NtfsLabInputs 'C:\IBD-NTFS-SYNTHETIC' 'run-01' $true $false}}
Check 'unsafe round name rejected' {Reject {Assert-NtfsLabInputs 'C:\IBD-NTFS-SYNTHETIC' '..\bad' $true $true}}
Check 'reparse ancestor rejected' {$item=[pscustomobject]@{PSIsContainer=$true;Attributes=[IO.FileAttributes]::ReparsePoint};Reject {Assert-NtfsLabAncestor $item $null}}
Check 'missing ACL fails closed' {$item=[pscustomobject]@{PSIsContainer=$true;Attributes=[IO.FileAttributes]::Directory};Reject {Assert-NtfsLabAncestor $item $null}}
Check 'lab contract stays distinct and fails closed' {
    $r=Get-NtfsLabReadiness
    if($r.Contract -cne 'DISPOSABLE_NTFS_LAB_ONLY' -or $r.Status -cne 'NO-GO' -or $r.CustodyApply -cne 'OUT_OF_SCOPE'){throw 'unsafe contract'}
    if($r.Missing -cnotcontains 'EffectiveAccessForAllRelevantPrincipalsOnAncestors' -or $r.Missing -cnotcontains 'StableAncestorIdentityDuringCreateAndVerify'){throw 'missing blocker hidden'}
}
function New-GateChecks {
    @('IdentityAuthorization','ApprovedRoot','UniqueRunId','LocalNtfs','ReparseFree','AncestorAccess','ObjectIdentity','DependencyHashes') | ForEach-Object { [pscustomobject]@{Name=$_;Status='PASS'} }
}
Check 'complete synthetic evidence passes gate' {if((Test-NtfsLabGate @(New-GateChecks)).Status -cne 'PASS'){throw 'synthetic gate failed'}}
foreach($name in @('IdentityAuthorization','ApprovedRoot','UniqueRunId','LocalNtfs','ReparseFree','AncestorAccess','ObjectIdentity','DependencyHashes')) {
    Check ('failure blocks '+$name) {
        $checks=@(New-GateChecks);$matches=@($checks|Where-Object { $_.Name -ceq $name })
        if($matches.Count -ne 1){throw ('FAIL: expected exactly one control ' + $name + '; found ' + $matches.Count + '; available: ' + (($checks | ForEach-Object { $_.Name }) -join ', '))}
        $matches[0].Status='FAIL'
        $gate=Test-NtfsLabGate $checks
        if($gate.Status -cne 'FAIL' -or $gate.Failed -cnotcontains $name){throw 'failure not blocked'}
    }
    Check ('inconclusive blocks '+$name) {
        $checks=@(New-GateChecks);$matches=@($checks|Where-Object { $_.Name -ceq $name })
        if($matches.Count -ne 1){throw ('FAIL: expected exactly one control ' + $name + '; found ' + $matches.Count + '; available: ' + (($checks | ForEach-Object { $_.Name }) -join ', '))}
        $matches[0].Status='INCONCLUSIVE'
        $gate=Test-NtfsLabGate $checks
        if($gate.Status -cne 'INCONCLUSIVE' -or $gate.Inconclusive -cnotcontains $name){throw 'inconclusive not blocked'}
    }
}
Check 'duplicate evidence blocks' {$c=@(New-GateChecks);$c+= $c[0];if((Test-NtfsLabGate $c).Status -cne 'INCONCLUSIVE'){throw 'duplicate accepted'}}
Check 'missing evidence blocks' {$c=@(New-GateChecks|Where-Object Name -cne 'ObjectIdentity');if((Test-NtfsLabGate $c).Status -cne 'INCONCLUSIVE'){throw 'missing accepted'}}
Check 'failed or inconclusive gate never reaches creation' {
    foreach($status in @('FAIL','INCONCLUSIVE')){
        $checks=@(New-GateChecks);$checks[0].Status=$status;$calls=0
        if((Test-NtfsLabGate $checks).Status -ceq 'PASS'){$calls++}
        if($calls -ne 0){throw 'creation reached'}
    }
}
Check 'no automatic deletion or Docker' {$t=$null;$e=$null;$ast=[Management.Automation.Language.Parser]::ParseFile($path,[ref]$t,[ref]$e);$commands=@($ast.FindAll({param($x)$x -is [Management.Automation.Language.CommandAst]},$true)|ForEach-Object {$_.GetCommandName()});if(@($commands|Where-Object {$_ -match '^(docker|Remove-Item|Set-Acl|Move-Item)'}).Count){throw 'forbidden command'}}
"SUMMARY PASS=$script:passed FAIL=0"
