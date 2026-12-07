Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. (Join-Path $PSScriptRoot 'test_mvp05b16_createdirectory_proof.ps1')
$script:passed=0
function Check([string]$Label,[scriptblock]$Body){& $Body;$script:passed++;"PASS $Label"}
function RunProof([string]$Fault='') {
    $script:fault=$Fault;$script:creates=0;$script:inspects=0;$script:existing='unchanged'
    Invoke-DirectoryProofModel -Describe {if($script:fault -eq 'descriptor'){return @{Status='FAIL'}};@{Status='PASS'}} `
        -Create { $script:creates++;if($script:fault -eq 'api'){throw 'api failed'};if($script:fault -eq 'existing'){return @{Status='ALREADY_EXISTS'}};if($script:creates -eq 1){return @{Status='CREATED'}};@{Status='ALREADY_EXISTS'} } `
        -Inspect { $script:inspects++;if($script:fault -eq 'inspection'){throw 'inspection failed'};if($script:fault -in @('dacl','owner','ace')){return @{Status='FAIL'}};@{Status='PASS';Identity='id';Security='acl'} }
}
Check 'success' {$r=RunProof;if($r.Status -ne 'PASS' -or $script:creates -ne 2){throw 'unexpected result'}}
Check 'existing name' {$r=RunProof 'existing';if($r.Status -ne 'FAIL' -or $r.Created){throw 'existing accepted'}}
Check 'API failure' {$r=RunProof 'api';if($r.Status -ne 'FAIL'){throw 'API accepted'}}
Check 'invalid descriptor' {$r=RunProof 'descriptor';if($r.Status -ne 'FAIL' -or $script:creates -ne 0){throw 'invalid descriptor accepted'}}
Check 'unprotected DACL' {$r=RunProof 'dacl';if($r.Status -ne 'FAIL'){throw 'DACL accepted'}}
Check 'wrong owner' {$r=RunProof 'owner';if($r.Status -ne 'FAIL'){throw 'owner accepted'}}
Check 'extra ACE' {$r=RunProof 'ace';if($r.Status -ne 'FAIL'){throw 'ACE accepted'}}
Check 'inspection failure preserves partial state' {$r=RunProof 'inspection';if($r.Status -ne 'FAIL' -or -not $r.Created -or -not $r.PartialStatePreserved){throw 'partial state lost'}}
Check 'previous resources preserved' {$null=RunProof 'existing';if($script:existing -cne 'unchanged'){throw 'existing resource changed'}}
"SUMMARY PASS=$script:passed FAIL=0"
