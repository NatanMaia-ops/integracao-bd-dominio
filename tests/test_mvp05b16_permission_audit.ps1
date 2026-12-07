Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$path=Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\homologacao\sftp-windows\audit-operational-permissions.ps1'
. $path
$passed=0
function Check([string]$Name,[scriptblock]$Test) { & $Test; $script:passed++; "PASS $Name" }
Check 'protected ACL' { if(-not (Get-AuditAclIndicators $true @()).DaclProtected){throw 'protected lost'} }
Check 'unprotected ACL' { if((Get-AuditAclIndicators $false @()).DaclProtected){throw 'unprotected accepted'} }
Check 'unexpected ACE' { $a=@([pscustomobject]@{Sid='S-1-1-0'}); if((Get-AuditAclIndicators $true $a).UnexpectedAceCount -ne 1){throw 'unexpected ACE missed'} }
Check 'executor write' { if((Get-AuditAceRisk 2 'Allow').PotentialRights -notcontains 'Write'){throw 'write missed'} }
Check 'delete and ACL change' { $r=Get-AuditAceRisk (0x10000 -bor 0x40000) 'Allow'; if($r.PotentialRights -notcontains 'Delete' -or $r.PotentialRights -notcontains 'ChangeAcl'){throw 'danger missed'} }
Check 'dangerous ancestor' { if((Get-AuditAceRisk 0x40 'Allow').PotentialRights -notcontains 'Delete'){throw 'delete child missed'} }
Check 'missing path' { $x=Get-AuditPathState 'synthetic' {param($p) throw (New-Object Management.Automation.ItemNotFoundException('missing'))}; if($x.Status -ne 'NOT_FOUND'){throw 'wrong state'} }
Check 'access denied' { $x=Get-AuditPathState 'synthetic' {param($p) throw (New-Object UnauthorizedAccessException('denied'))}; if($x.Status -ne 'ACCESS_DENIED'){throw 'wrong state'} }
Check 'hash mismatch' { if(Test-AuditHash ('A'*64) ('B'*64)){throw 'hash accepted'} }
Check 'invalid certificate' { if(Test-AuditSignature 'NotSigned' 'Docker Inc'){throw 'invalid accepted'} }
Check 'unexpected publisher' { if(Test-AuditSignature 'Valid' 'Other'){throw 'publisher accepted'} }
"SUMMARY PASS=$passed FAIL=0"
