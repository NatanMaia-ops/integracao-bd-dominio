[CmdletBinding()]
param(
    [ValidateSet('ValidateOnly','Apply')][string]$Mode='ValidateOnly',
    [string]$RunId='',
    [switch]$ConfirmAdministrativeOperation
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'

function Get-CustodyPlan {
    param([string]$RunId)
    if ($RunId -notmatch '^[a-z0-9][a-z0-9-]{2,63}$') { throw 'RunIdInvalid' }
    [pscustomobject]@{
        Tools='C:\ProgramData\IBD\homologacao\mvp-05b-tools'
        Run=('C:\ProgramData\IBD\homologacao\mvp-05b-runs\' + $RunId)
        ExecutorSid='S-1-5-21-2201511079-841582343-1191620483-1009'
        Files=[ordered]@{
            'verify-docker.ps1'='CC8DDBBA04C14FFB46297638B899A29C21DF93EC80A7445420E9E474F2C19DD0'
            'collect-logs.ps1'='A9058F9C3783905B876F8AE2582DB09A97B3C715ADC1B000004D33BC66737E52'
            'verify-ssh.ps1'='BDF26C53E239596ABD102DA1A88B1D2EAB88F9F27B76F3A41EEA8B064E1A346B'
            'supervise.ps1'='5A681D3A621F4EDC50057C20DD733F43DBB0238A0FC4F014B40EAD1E4F590674'
            'docker-adapter.ps1'='ACB5F4472F2D5811D5EC950E5E09AF08AECDA358C18672E39497E85589AFA92C'
        }
    }
}

function Get-CustodyPathStatus {
    param([string]$Path)
    $ancestors=New-Object Collections.ArrayList
    $current=''
    try {
        $absolute=[IO.Path]::GetFullPath($Path)
        $current=[IO.Path]::GetPathRoot($absolute)
        $rootItem=Get-Item -LiteralPath $current -Force -ErrorAction Stop
        if(($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){return [pscustomobject]@{Path=$Path;Status='REPARSE_POINT';At=$current;Ancestors=@()}}
        $rootAcl=Get-Acl -LiteralPath $current -ErrorAction Stop
        [void]$ancestors.Add((ConvertTo-CustodyAclObservation -Path $current -Acl $rootAcl))
        foreach($part in $absolute.Substring($current.Length).Split('\')) {
            if(-not $part){continue}
            $current=Join-Path $current $part
            $item=Get-Item -LiteralPath $current -Force -ErrorAction Stop
            if(($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0){return [pscustomobject]@{Path=$Path;Status='REPARSE_POINT';At=$current;Ancestors=@($ancestors.ToArray())}}
            $acl=Get-Acl -LiteralPath $current -ErrorAction Stop
            [void]$ancestors.Add((ConvertTo-CustodyAclObservation -Path $current -Acl $acl))
        }
        [pscustomobject]@{Path=$Path;Status='EXISTS_UNVERIFIED';At=$absolute;Ancestors=@($ancestors.ToArray());EffectiveRights='NOT_PROVEN'}
    } catch [System.Management.Automation.ItemNotFoundException] {
        [pscustomobject]@{Path=$Path;Status='NOT_FOUND';At=$current;Ancestors=@($ancestors.ToArray())}
    } catch {
        [pscustomobject]@{Path=$Path;Status='INCONCLUSIVE';At=$current;Reason=$_.Exception.Message;Ancestors=@($ancestors.ToArray())}
    }
}

function ConvertTo-CustodyAclObservation {
    param([string]$Path,$Acl)
    $rules=@(foreach($rule in $Acl.Access){
        $sid=try{$rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value}catch{'UNRESOLVED'}
        [pscustomobject]@{Identity=[string]$rule.IdentityReference;Sid=$sid;Rights=[string]$rule.FileSystemRights;Type=[string]$rule.AccessControlType;Inherited=[bool]$rule.IsInherited;Inheritance=[string]$rule.InheritanceFlags;Propagation=[string]$rule.PropagationFlags}
    })
    [pscustomobject]@{Path=$Path;Owner=[string]$Acl.Owner;DaclProtected=[bool]$Acl.AreAccessRulesProtected;Aces=$rules;EffectiveRights='NOT_PROVEN'}
}

function Invoke-CustodyPreparation {
    param([string]$Mode,[string]$RunId,[bool]$Confirmed)
    $plan=Get-CustodyPlan $RunId
    $created=@()
    if($Mode -eq 'Apply') {
        if(-not $Confirmed){throw 'AdministrativeConfirmationRequired'}
        # Fail closed until effective rights and atomic protected creation are independently validated.
        throw 'ApplyBlocked: effective ancestor rights and protected creation are not verified; no resources created'
    }
    $identity=try { $u=Get-LocalUser -Name 'ibd-executor-lab' -ErrorAction Stop; [pscustomobject]@{Status='OBSERVED';Sid=$u.SID.Value;Matches=($u.SID.Value -ceq $plan.ExecutorSid);Enabled=$u.Enabled} } catch { [pscustomobject]@{Status='INCONCLUSIVE';Reason=$_.Exception.Message} }
    $source=Join-Path $PSScriptRoot ''
    $files=@(foreach($entry in $plan.Files.GetEnumerator()) {
        $path=Join-Path $source $entry.Key
        $state=Get-CustodyPathStatus $path
        if($state.Status -ne 'EXISTS_UNVERIFIED'){[pscustomobject]@{File=$entry.Key;Status=$state.Status};continue}
        try { $item=Get-Item -LiteralPath $path -Force -ErrorAction Stop; if($item.PSIsContainer){throw 'NotFile'}; $hash=(Get-FileHash -LiteralPath $path -Algorithm SHA256 -ErrorAction Stop).Hash; [pscustomobject]@{File=$entry.Key;Status=if($hash -ceq $entry.Value){'MATCH'}else{'MISMATCH'};Sha256=$hash} } catch { [pscustomobject]@{File=$entry.Key;Status='INCONCLUSIVE';Reason=$_.Exception.Message} }
    })
    [pscustomobject]@{Mode=$Mode;Decision='NO-GO';Reason='Effective ancestor rights and protected creation require independent validation';Identity=$identity;Tools=(Get-CustodyPathStatus $plan.Tools);Run=(Get-CustodyPathStatus $plan.Run);Files=$files;Created=$created} | ConvertTo-Json -Depth 7
}

if($MyInvocation.InvocationName -ne '.') { Invoke-CustodyPreparation -Mode $Mode -RunId $RunId -Confirmed ([bool]$ConfirmAdministrativeOperation) }
