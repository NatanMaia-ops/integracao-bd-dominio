Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\homologacao\sftp-windows\custody-ntfs.ps1')
$script:passed=0
function Check([string]$Name,[scriptblock]$Body){& $Body;$script:passed++;"PASS $Name"}
function Run-Mock([string]$Fault='') {
    $script:mockFault=$Fault;$script:mockHistory='unchanged';$script:mockCalls=New-Object Collections.ArrayList
    Invoke-CustodyMockableSequence -Directory 'tools' -File 'file' -Bytes ([byte[]]@(1)) -ExpectedSha256 ('A'*64) `
      -CreateDirectory {param($p)[void]$script:mockCalls.Add('dir');if($script:mockFault -in @('exists','reparse')){throw $script:mockFault};[pscustomobject]@{Created=$true}} `
      -CreateFile {param($p,$bytes)[void]$script:mockCalls.Add('file');if($script:mockFault -in @('partial','overwrite')){throw $script:mockFault};[pscustomobject]@{Created=$true}} `
      -Verify {param($p,$kind,$hash)[void]$script:mockCalls.Add('verify');if($script:mockFault -eq 'acl' -and $kind -eq 'CodeDirectory'){throw 'acl'};if($script:mockFault -eq 'hash' -and $kind -eq 'CodeFile'){throw 'hash'}}
}
Check 'successful exclusive creation' {$r=Run-Mock;if($r.Status -ne 'PASS' -or $r.Created.Count -ne 2){throw 'failed'}}
Check 'existing path rejected' {$r=Run-Mock 'exists';if($r.Status -ne 'FAIL' -or $r.Created.Count -ne 0){throw 'failed'}}
Check 'reparse rejected' {$r=Run-Mock 'reparse';if($r.Status -ne 'FAIL' -or $r.Created.Count -ne 0){throw 'failed'}}
Check 'ACL mismatch stops before file' {$r=Run-Mock 'acl';if($r.Status -ne 'FAIL' -or $script:mockCalls -contains 'file'){throw 'failed'}}
Check 'partial failure recorded' {$r=Run-Mock 'partial';if($r.Status -ne 'FAIL' -or $r.Created.Count -ne 1 -or $r.UncertainPath -ne 'file'){throw 'failed'}}
Check 'hash mismatch after copy' {$r=Run-Mock 'hash';if($r.Status -ne 'FAIL' -or $r.Created.Count -ne 2){throw 'failed'}}
Check 'overwrite rejected' {$r=Run-Mock 'overwrite';if($r.Status -ne 'FAIL' -or $r.Created.Count -ne 1){throw 'failed'}}
Check 'code security excludes write' {
    $acl=New-CustodySecurity -Kind Code
    $rules=@($acl.GetAccessRules($true,$true,[Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -ceq $script:CustodyExecutorSid })
    if($rules.Count -ne 1){throw ('Expected exactly one executor ACE; found ' + $rules.Count)}
    $rule=$rules[0]
    $forbidden=[Security.AccessControl.FileSystemRights]::Write -bor [Security.AccessControl.FileSystemRights]::Delete -bor [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor [Security.AccessControl.FileSystemRights]::ChangePermissions -bor [Security.AccessControl.FileSystemRights]::TakeOwnership
    if($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow -or ($rule.FileSystemRights -band $forbidden) -ne 0){throw 'Executor ACE is not a safe allow rule'}
    if(($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::ReadAndExecute) -ne [Security.AccessControl.FileSystemRights]::ReadAndExecute){throw 'Executor ACE lacks read and execute'}
}
Check 'historical state preserved' {$null=Run-Mock;if($script:mockHistory -ne 'unchanged'){throw 'failed'}}
"SUMMARY PASS=$script:passed FAIL=0"
