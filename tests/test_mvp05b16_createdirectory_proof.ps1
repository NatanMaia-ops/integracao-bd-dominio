[CmdletBinding()]
param([string]$ApprovedRoot='', [string]$RunId='', [switch]$ConfirmLab)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'

function Invoke-DirectoryProofModel {
    param([scriptblock]$Create,[scriptblock]$Inspect,[scriptblock]$Describe)
    $created=$false
    try {
        $descriptor=& $Describe
        if($null -eq $descriptor -or $descriptor.Status -cne 'PASS'){throw 'DescriptorInvalid'}
        $first=& $Create
        if($null -eq $first -or $first.Status -cne 'CREATED'){throw 'CreateNotConfirmed'}
        $created=$true
        $before=& $Inspect
        if($null -eq $before -or $before.Status -cne 'PASS'){throw 'InspectionFailed'}
        $second=& $Create
        if($null -eq $second -or $second.Status -cne 'ALREADY_EXISTS'){throw 'CollisionNotConfirmed'}
        $after=& $Inspect
        if($null -eq $after -or $after.Status -cne 'PASS' -or $after.Identity -cne $before.Identity -or $after.Security -cne $before.Security){throw 'PostCollisionChanged'}
        [pscustomobject]@{Status='PASS';Created=$true;Error='';EffectiveRights='NOT_PROVEN';AncestorStability='NOT_PROVEN'}
    } catch {
        [pscustomobject]@{Status='FAIL';Created=$created;Error=$_.Exception.Message;PartialStatePreserved=$true;EffectiveRights='NOT_PROVEN';AncestorStability='NOT_PROVEN'}
    }
}

function Invoke-RealDirectoryProof {
    param([string]$Root,[string]$Id,[bool]$Confirmed)
    if($Root -cne 'C:\IBD-NTFS-SYNTHETIC'){throw 'ApprovedRootMismatch'}
    if($Id -cnotmatch '^[a-z0-9][a-z0-9-]{2,63}$'){throw 'RunIdInvalid'}
    if(-not $Confirmed){throw 'ExplicitLabConfirmationRequired'}
    # No path-based check or operator assertion establishes effective ancestor
    # rights or prevents replacement while creating and inspecting the target.
    throw 'ProofBlocked: ancestor effective rights and path stability not proven'
}

if($MyInvocation.InvocationName -ne '.') { Invoke-RealDirectoryProof -Root $ApprovedRoot -Id $RunId -Confirmed ([bool]$ConfirmLab) }
