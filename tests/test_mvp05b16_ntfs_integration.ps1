[CmdletBinding()]
param(
    [string]$ApprovedRoot='',
    [string]$RunId='',
    [switch]$ConfirmElevatedLab
)
Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
$script:NtfsLabRoot='C:\IBD-NTFS-SYNTHETIC'

function Assert-NtfsLabInputs {
    param([string]$Root,[string]$Id,[bool]$IsAdmin,[bool]$Confirmed)
    if($Root -cne $script:NtfsLabRoot){throw 'ApprovedRootMismatch'}
    if($Id -cnotmatch '^[a-z0-9][a-z0-9-]{2,63}$'){throw 'RunIdInvalid'}
    if(-not $Confirmed -or -not $IsAdmin){throw 'ExplicitElevatedLabConfirmationRequired'}
}

function Assert-NtfsLabAncestor {
    param($Item,$Acl)
    if(-not $Item.PSIsContainer -or ($Item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'AncestorNotDirectoryOrReparse'}
    # Reject any potentially dangerous ACE for an untrusted principal. This is
    # deliberately conservative; it does not calculate effective access.
    $trusted=@('S-1-5-18','S-1-5-32-544')
    $danger=[Security.AccessControl.FileSystemRights]::Write -bor [Security.AccessControl.FileSystemRights]::Delete -bor [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor [Security.AccessControl.FileSystemRights]::ChangePermissions -bor [Security.AccessControl.FileSystemRights]::TakeOwnership
    foreach($ace in $Acl.Access){
        try{$sid=$ace.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value}catch{throw 'AncestorAceSidUnresolved'}
        if($ace.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow -and $sid -notin $trusted -and ($ace.FileSystemRights -band $danger) -ne 0){throw 'AncestorPotentiallyWritable'}
    }
}

function Get-NtfsLabReadiness {
    # Current ACL enumeration is an observation, not an effective-access check.
    # No caller-provided assertion can substitute for the missing checks.
    [pscustomobject]@{
        Contract='DISPOSABLE_NTFS_LAB_ONLY'
        Status='NO-GO'
        Missing=@('EffectiveAccessForAllRelevantPrincipalsOnAncestors',
                  'StableAncestorIdentityDuringCreateAndVerify',
                  'NtfsVolumeAndRootConfirmedAtExecution')
        CustodyApply='OUT_OF_SCOPE'
    }
}

function Test-NtfsLabGate {
    param([object[]]$Checks)
    $required=@('IdentityAuthorization','ApprovedRoot','UniqueRunId','LocalNtfs','ReparseFree','AncestorAccess','ObjectIdentity','DependencyHashes')
    $failures=New-Object Collections.ArrayList
    $unknown=New-Object Collections.ArrayList
    foreach($name in $required){
        $entries=@($Checks | Where-Object { $null -ne $_ -and $_.Name -ceq $name })
        if($entries.Count -ne 1){[void]$unknown.Add($name+':MissingOrDuplicate');continue}
        if($entries[0].Status -ceq 'FAIL'){[void]$failures.Add($name);continue}
        if($entries[0].Status -cne 'PASS'){[void]$unknown.Add($name)}
    }
    $status=if($failures.Count){'FAIL'}elseif($unknown.Count){'INCONCLUSIVE'}else{'PASS'}
    [pscustomobject]@{Contract='DISPOSABLE_NTFS_LAB_ONLY';Status=$status;Failed=@($failures.ToArray());Inconclusive=@($unknown.ToArray());CustodyApply='OUT_OF_SCOPE'}
}

function Invoke-NtfsCustodyLab {
    param([string]$Root,[string]$Id,[bool]$Confirmed)
    $principal=New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    Assert-NtfsLabInputs $Root $Id ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) $Confirmed
    if($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1){throw 'WindowsPowerShell51Required'}
    $volume=Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'" -ErrorAction Stop
    if($volume.DriveType -ne 3 -or $volume.FileSystem -cne 'NTFS'){throw 'LocalNtfsRequired'}
    foreach($ancestor in @('C:\',$Root)){
        $item=Get-Item -LiteralPath $ancestor -Force -ErrorAction Stop
        Assert-NtfsLabAncestor $item (Get-Acl -LiteralPath $ancestor -ErrorAction Stop)
    }
    # ACL inspection alone cannot establish effective access or prevent path swaps.
    # Keep the real laboratory inaccessible until a verified access-check and
    # handle-based ancestry strategy are implemented and independently tested.
    $repo=Split-Path -Parent $PSScriptRoot
    $adapter=Join-Path $repo 'scripts\homologacao\sftp-windows\custody-ntfs.ps1'
    $supervisor=Join-Path $repo 'scripts\homologacao\sftp-windows\supervise.ps1'
    $pins=@{$adapter='8CCFA80B8E991CE14C0EEF7B2CCB038E1FEE9A131E885D3342D485BA8F90356E';$supervisor='5A681D3A621F4EDC50057C20DD733F43DBB0238A0FC4F014B40EAD1E4F590674'}
    foreach($path in $pins.Keys){
        $cursor=[IO.Path]::GetPathRoot($path)
        foreach($part in $path.Substring($cursor.Length).Split('\')){if(-not $part){continue};$cursor=Join-Path $cursor $part;$node=Get-Item -LiteralPath $cursor -Force -ErrorAction Stop;if($node.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'DependencyReparsePoint'}}
        if((Get-FileHash -LiteralPath $path -Algorithm SHA256 -ErrorAction Stop).Hash -cne $pins[$path]){throw 'DependencyHashMismatch'}
    }
    $checks=@(
        [pscustomobject]@{Name='IdentityAuthorization';Status='PASS'}
        [pscustomobject]@{Name='ApprovedRoot';Status='PASS'}
        [pscustomobject]@{Name='UniqueRunId';Status='INCONCLUSIVE'}
        [pscustomobject]@{Name='LocalNtfs';Status='PASS'}
        [pscustomobject]@{Name='ReparseFree';Status='PASS'}
        [pscustomobject]@{Name='AncestorAccess';Status='INCONCLUSIVE'}
        [pscustomobject]@{Name='ObjectIdentity';Status='INCONCLUSIVE'}
        [pscustomobject]@{Name='DependencyHashes';Status='PASS'}
    )
    $gate=Test-NtfsLabGate $checks
    ConvertTo-Json -InputObject $gate -Depth 5
    if($gate.Status -cne 'PASS'){throw ('ContainmentGate:'+ $gate.Status)}
    . $adapter
    . $supervisor
    $round=Join-Path $Root $Id
    $created=New-Object Collections.ArrayList
    $attempted=$round
    try {
        $null=New-CustodyExclusiveDirectory -Path $round -Kind Code
        [void]$created.Add($round)
        $null=Test-CustodyCreatedObject -Path $round -Kind CodeDirectory
        $evidence=Join-Path $round 'evidence'
        $attempted=$evidence
        $null=New-CustodyExclusiveDirectory -Path $evidence -Kind Evidence
        [void]$created.Add($evidence)
        $null=Test-CustodyCreatedObject -Path $evidence -Kind EvidenceDirectory
        $contract=Test-SftpEvidenceDirectory -Path $evidence -ExecutorSid 'S-1-5-21-2201511079-841582343-1191620483-1009'
        if($contract.Status -ne 'PASS'){throw ('EvidenceContract:'+$contract.Reason)}
        $file=Join-Path $round 'synthetic.bin';$bytes=[byte[]]@(1,2,3)
        $attempted=$file
        $null=Write-CustodyExclusiveFile -Path $file -Bytes $bytes
        [void]$created.Add($file)
        $sha=[Security.Cryptography.SHA256]::Create();try{$hash=([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-','')}finally{$sha.Dispose()}
        $null=Test-CustodyCreatedObject -Path $file -Kind CodeFile -ExpectedSha256 $hash
        $rejected=$false
        try { Write-CustodyExclusiveFile -Path $file -Bytes $bytes | Out-Null } catch [System.IO.IOException] { $rejected=$true }
        if(-not $rejected){throw 'OverwriteNotRejected'}
        $null=Test-CustodyCreatedObject -Path $file -Kind CodeFile -ExpectedSha256 $hash
        [pscustomobject]@{Status='PASS';Run=$Id;Created=@($created.ToArray());Acl='OBSERVED';EffectiveRights='NOT_CALCULATED';ExecutorWriteAttempt='NOT_PERFORMED';EvidenceContract='PASS';FileSha256=$hash} | ConvertTo-Json -Depth 6
    } catch {
        [pscustomobject]@{Status='FAIL';Run=$Id;Created=@($created.ToArray());UncertainPath=$attempted;Error=$_.Exception.Message;PartialResourcesPreserved=$true} | ConvertTo-Json -Depth 6
        throw
    }
}
if($MyInvocation.InvocationName -ne '.') { Invoke-NtfsCustodyLab -Root $ApprovedRoot -Id $RunId -Confirmed ([bool]$ConfirmElevatedLab) }
