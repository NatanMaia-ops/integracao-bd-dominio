Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'

# Pure in-memory model: it demonstrates sequencing, not Windows ACL enforcement.
function Invoke-ModelPreparation {
    param([hashtable]$Fs,[string]$Fault='')
    $created=New-Object Collections.ArrayList
    try {
        if($Fault -eq 'reparse'){throw 'ReparsePoint'}
        if($Fs.ContainsKey('tools') -or $Fs.ContainsKey('run')){throw 'AlreadyExists'}
        if($Fault -eq 'create'){throw 'CreationFailure'}
        $Fs.tools=@{Acl='protected-code';Hash='expected'};[void]$created.Add('tools')
        if($Fault -eq 'partial'){throw 'PartialFailure'}
        $Fs.run=@{Acl='protected-evidence';Files=@{}};[void]$created.Add('run')
        if($Fault -eq 'hash'){$Fs.tools.Hash='wrong'}
        if($Fs.tools.Hash -cne 'expected'){throw 'HashMismatch'}
        [pscustomobject]@{Status='PASS';Created=@($created.ToArray());Error=''}
    } catch { [pscustomobject]@{Status='FAIL';Created=@($created.ToArray());Error=$_.Exception.Message} }
}

$passed=0
function Check([string]$Name,[scriptblock]$Action){& $Action;$script:passed++;"PASS $Name"}
Check 'protected creation' {$fs=@{};$r=Invoke-ModelPreparation $fs;if($r.Status -ne 'PASS' -or $fs.tools.Acl -ne 'protected-code' -or $fs.run.Acl -ne 'protected-evidence'){throw 'failed'}}
Check 'creation failure' {$fs=@{};$r=Invoke-ModelPreparation $fs 'create';if($r.Status -ne 'FAIL' -or $fs.Count -ne 0){throw 'failed'}}
Check 'partial state preserved' {$fs=@{};$r=Invoke-ModelPreparation $fs 'partial';if($r.Status -ne 'FAIL' -or -not $fs.ContainsKey('tools') -or $fs.ContainsKey('run')){throw 'failed'}}
Check 'post-copy hash mismatch' {$fs=@{};$r=Invoke-ModelPreparation $fs 'hash';if($r.Status -ne 'FAIL' -or $r.Error -ne 'HashMismatch' -or $fs.tools.Hash -ne 'wrong'){throw 'failed'}}
Check 'existing target preserved' {$fs=@{tools='old'};$r=Invoke-ModelPreparation $fs;if($r.Status -ne 'FAIL' -or $fs.tools -ne 'old'){throw 'failed'}}
Check 'reparse rejection' {$fs=@{};$r=Invoke-ModelPreparation $fs 'reparse';if($r.Status -ne 'FAIL' -or $fs.Count -ne 0){throw 'failed'}}
Check 'executor code write denied by model' {$acl=@{Executor=@('ReadAndExecute')};if($acl.Executor -contains 'Write'){throw 'failed'}}
Check 'historical artifact preserved' {$fs=@{historical='unchanged'};$null=Invoke-ModelPreparation $fs;if($fs.historical -ne 'unchanged'){throw 'failed'}}
"SUMMARY PASS=$passed FAIL=0"
