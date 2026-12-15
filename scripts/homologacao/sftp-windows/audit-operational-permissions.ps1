[CmdletBinding()]
param(
    [string]$CodeDirectory,
    [string]$EvidenceDirectory,
    [string]$DockerPath='C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$script:AuditExecutorSid='S-1-5-21-2201511079-841582343-1191620483-1009'

function Get-AuditAceRisk {
    param([long]$Rights,[string]$Type)
    $masks=[ordered]@{Write=0x116;Delete=0x10040;ChangeAcl=0x40000;TakeOwnership=0x80000;GenericWrite=0x40000000;GenericAll=0x10000000}
    $flags=@(foreach($name in $masks.Keys){if(($Rights -band [long]$masks[$name]) -ne 0){$name}})
    [pscustomobject]@{Type=$Type;PotentialRights=$flags;EffectiveRights='NOT_PROVEN'}
}

function Get-AuditPathState {
    param([string]$Path,[scriptblock]$Reader)
    try { return (& $Reader $Path) }
    catch [System.UnauthorizedAccessException] { return [pscustomobject]@{Path=$Path;Status='ACCESS_DENIED';Reason=$_.Exception.Message} }
    catch [System.Management.Automation.ItemNotFoundException] { return [pscustomobject]@{Path=$Path;Status='NOT_FOUND';Reason=$_.Exception.Message} }
    catch { return [pscustomobject]@{Path=$Path;Status='INCONCLUSIVE';Reason=$_.Exception.Message} }
}

function Test-AuditHash { param([string]$Observed,[string]$Expected) return $Observed -cmatch '^[0-9A-F]{64}$' -and $Observed -ceq $Expected }
function Test-AuditSignature { param([string]$Status,[string]$Publisher) return $Status -ceq 'Valid' -and $Publisher -ceq 'Docker Inc' }
function Get-AuditAclIndicators {
    param([bool]$Protected,[object[]]$Aces)
    $trusted=@('S-1-5-18','S-1-5-32-544',$script:AuditExecutorSid)
    $unexpected=@($Aces | Where-Object { $_.Sid -notin $trusted })
    [pscustomobject]@{DaclProtected=$Protected;UnexpectedAceCount=$unexpected.Count;EffectiveRights='NOT_PROVEN'}
}

function Assert-AuditNoReparseAncestors {
    param([string]$Path)
    $full=[IO.Path]::GetFullPath($Path)
    $cursor=[IO.Path]::GetPathRoot($full)
    foreach($part in $full.Substring($cursor.Length).Split('\')) {
        if (-not $part) { continue }
        $cursor=Join-Path $cursor $part
        $node=Get-Item -LiteralPath $cursor -Force -ErrorAction Stop
        if (($node.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'ReparsePointInPath' }
    }
}

function Read-AuditAcl {
    param([string]$Path)
    Assert-AuditNoReparseAncestors $Path
    $item=Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
        return [pscustomobject]@{Path=$Path;Status='REPARSE_POINT';EffectiveRights='NOT_PROVEN'}
    }
    $acl=Get-Acl -LiteralPath $Path -ErrorAction Stop
    $rules=@(foreach($ace in $acl.Access){
        $sid=try{$ace.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value}catch{'UNRESOLVED'}
        $risk=Get-AuditAceRisk -Rights ([long]$ace.FileSystemRights) -Type ([string]$ace.AccessControlType)
        [pscustomobject]@{Identity=[string]$ace.IdentityReference;Sid=$sid;Rights=[string]$ace.FileSystemRights;Mask=[long]$ace.FileSystemRights;Type=[string]$ace.AccessControlType;Inherited=$ace.IsInherited;Inheritance=[string]$ace.InheritanceFlags;Propagation=[string]$ace.PropagationFlags;PotentialRights=$risk.PotentialRights}
    })
    [pscustomobject]@{Path=$Path;Status='OBSERVED';Owner=$acl.Owner;DaclProtected=$acl.AreAccessRulesProtected;IsDirectory=[bool]$item.PSIsContainer;Aces=$rules;Indicators=(Get-AuditAclIndicators -Protected $acl.AreAccessRulesProtected -Aces $rules);EffectiveRights='NOT_PROVEN'}
}

function Invoke-OperationalPermissionAudit {
    if ([string]::IsNullOrWhiteSpace($CodeDirectory) -or [string]::IsNullOrWhiteSpace($EvidenceDirectory)) { throw 'CodeAndEvidenceDirectoriesRequired' }
    if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'WindowsPowerShell51Required' }
    $identity=[Security.Principal.WindowsIdentity]::GetCurrent()
    $principal=New-Object Security.Principal.WindowsPrincipal($identity)
    $executor=try { $u=Get-LocalUser -Name 'ibd-executor-lab' -ErrorAction Stop; [pscustomobject]@{Status='OBSERVED';Sid=$u.SID.Value;Enabled=$u.Enabled;SidMatches=($u.SID.Value -ceq $script:AuditExecutorSid)} } catch { [pscustomobject]@{Status='INCONCLUSIVE';Reason=$_.Exception.Message;SidMatches=$false} }
    $repo='C:\Projetos\integracao-bd-dominio'
    $dockerExpected='17CBF2F5F5F7693BBEDA46E35DC930050B40AFF06F41F9F5A69E4E2DD7FC12AA'
    $pins=[ordered]@{
        'verify-docker.ps1'='CC8DDBBA04C14FFB46297638B899A29C21DF93EC80A7445420E9E474F2C19DD0'
        'collect-logs.ps1'='A9058F9C3783905B876F8AE2582DB09A97B3C715ADC1B000004D33BC66737E52'
        'verify-ssh.ps1'='BDF26C53E239596ABD102DA1A88B1D2EAB88F9F27B76F3A41EEA8B064E1A346B'
        'supervise.ps1'='5A681D3A621F4EDC50057C20DD733F43DBB0238A0FC4F014B40EAD1E4F590674'
        'docker-adapter.ps1'='ACB5F4472F2D5811D5EC950E5E09AF08AECDA358C18672E39497E85589AFA92C'
        'invoke-readonly-preflight.ps1'='BCB8F4E43BAE8C666E70ACC4F0A1AD97681F47D88DB8122AA3842E622719F7DA'
    }
    $paths=New-Object Collections.ArrayList
    foreach($target in @($CodeDirectory,$EvidenceDirectory,$repo,(Join-Path $repo 'scripts\homologacao\sftp-windows'),$DockerPath)) {
        if ($target -notmatch '^[A-Za-z]:\\' -or $target.Substring(2).Contains(':')) { throw 'LocalAbsolutePathRequired' }
        $path=[IO.Path]::GetFullPath($target)
        while($path) { if(-not $paths.Contains($path)){[void]$paths.Add($path)}; $parent=[IO.Directory]::GetParent($path); if($null -eq $parent){break}; $path=$parent.FullName }
    }
    foreach($name in $pins.Keys) {
        foreach($directory in @((Join-Path $repo 'scripts\homologacao\sftp-windows'),$CodeDirectory)) {
            $candidate=Join-Path $directory $name
            if(-not $paths.Contains($candidate)){[void]$paths.Add($candidate)}
        }
    }
    $aclResults=@(foreach($path in $paths){Get-AuditPathState -Path $path -Reader ${function:Read-AuditAcl}})
    $files=@(foreach($name in $pins.Keys){
        foreach($directory in @((Join-Path $repo 'scripts\homologacao\sftp-windows'),$CodeDirectory)) {
            $p=Join-Path $directory $name
            Get-AuditPathState -Path $p -Reader { param($p) Assert-AuditNoReparseAncestors $p; $i=Get-Item -LiteralPath $p -Force -ErrorAction Stop; if($i.PSIsContainer -or ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'FileTypeOrReparseRejected'}; $h=(Get-FileHash -LiteralPath $p -Algorithm SHA256 -ErrorAction Stop).Hash; [pscustomobject]@{Path=$p;Status='OBSERVED';Sha256=$h;Expected=$pins[$name];Matches=(Test-AuditHash $h $pins[$name])} }
        }
    })
    $docker=Get-AuditPathState -Path $DockerPath -Reader { param($p) Assert-AuditNoReparseAncestors $p; $i=Get-Item -LiteralPath $p -Force -ErrorAction Stop; if($i.PSIsContainer -or ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'FileTypeOrReparseRejected'}; $h=(Get-FileHash -LiteralPath $p -Algorithm SHA256 -ErrorAction Stop).Hash; $s=Get-AuthenticodeSignature -FilePath $p -ErrorAction Stop; $publisher=if($s.SignerCertificate){$s.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false)}else{''}; [pscustomobject]@{Path=$p;Status='OBSERVED';Sha256=$h;MatchesReference=(Test-AuditHash $h $dockerExpected);Signature=[string]$s.Status;Publisher=$publisher;SignatureMatches=(Test-AuditSignature ([string]$s.Status) $publisher);OperationalApproval='NOT_GRANTED'} }
    [pscustomobject]@{Token=[pscustomobject]@{User=$identity.Name;Sid=$identity.User.Value;IsAdministrator=$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)};Executor=$executor;Paths=$aclResults;ScriptHashes=$files;Docker=$docker;EffectiveRights='NOT_PROVEN';Decision='INCONCLUSIVE_REQUIRES_REVIEW'} | ConvertTo-Json -Depth 9
}

if ($MyInvocation.InvocationName -ne '.') { Invoke-OperationalPermissionAudit }
