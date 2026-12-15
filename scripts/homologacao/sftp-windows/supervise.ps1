Set-StrictMode -Version Latest

$script:SftpSupervisorMaxDetailChars = 512
$script:SftpSupervisorMaxSummaryBytes = 16384
$script:SftpSupervisorExecutorSid = 'S-1-5-21-2201511079-841582343-1191620483-1009'
$script:SftpSupervisorTargetContainerId = '1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1'

function Protect-SftpDiagnostic {
    param([AllowNull()][string]$Text)
    if ($null -eq $Text) { return '' }
    $safe = $Text -replace '(?im)-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', '[private-key-redacted]'
    $safe = $safe -replace '(?i)(password|passphrase|token|secret)\s*[:=]\s*\S+', '$1=[redacted]'
    if ($safe.Length -gt $script:SftpSupervisorMaxDetailChars) {
        return $safe.Substring(0, $script:SftpSupervisorMaxDetailChars) + '[truncated]'
    }
    return $safe
}

function Protect-SftpDiagnosticValue {
    param([AllowNull()]$Value)
    if ($null -eq $Value) { return '<null>' }
    if ($Value -is [string]) { return Protect-SftpDiagnostic $Value }
    if ($Value -is [ValueType]) { return [string]$Value }
    try { return Protect-SftpDiagnostic (ConvertTo-Json -InputObject $Value -Compress -Depth 4) }
    catch { return '[diagnostic-unserializable]' }
}

function Protect-SftpDiagnostics {
    param([AllowNull()][object[]]$Diagnostics = @())
    $safe = New-Object System.Collections.ArrayList
    foreach ($item in $Diagnostics) {
        if ($null -eq $item) { [void]$safe.Add([pscustomobject]@{Detail='<null>'}); continue }
        $property = $item.PSObject.Properties['Property']
        if ($null -eq $property) { $property = $item.PSObject.Properties['Field'] }
        if ($null -ne $property) {
            $expected = $item.PSObject.Properties['Expected']
            $observed = $item.PSObject.Properties['Observed']
            $reason = $item.PSObject.Properties['Reason']
            $safeName = Protect-SftpDiagnosticValue $property.Value
            $safeExpected = if ($null -eq $expected) {'<missing>'} else {Protect-SftpDiagnosticValue $expected.Value}
            $safeObserved = if ($null -eq $observed) {'<missing>'} else {Protect-SftpDiagnosticValue $observed.Value}
            $safeReason = if ($null -eq $reason) {'<unspecified>'} else {Protect-SftpDiagnosticValue $reason.Value}
            [void]$safe.Add([pscustomobject]@{Property=$safeName;Expected=$safeExpected;Observed=$safeObserved;Reason=$safeReason})
        } else {
            [void]$safe.Add([pscustomobject]@{Detail=(Protect-SftpDiagnosticValue $item)})
        }
    }
    return ,@($safe.ToArray())
}

function New-SftpStageRecord {
    param(
        [Parameter(Mandatory=$true)][string]$Id,
        [Parameter(Mandatory=$true)][ValidateSet('PASS','FAIL','INCONCLUSIVE')][string]$Status,
        [AllowNull()][Nullable[int]]$ExitCode,
        [bool]$TimedOut = $false,
        [bool]$Truncated = $false,
        [AllowNull()][string]$Detail = '',
        [bool]$CriticalExposure = $false,
        [AllowNull()][object[]]$Diagnostics = @()
    )
    [pscustomobject]@{
        Id=$Id
        TimestampUtc=[DateTime]::UtcNow.ToString('o')
        Status=$Status
        ExitCode=$ExitCode
        TimedOut=$TimedOut
        Truncated=$Truncated
        CriticalExposure=$CriticalExposure
        Detail=(Protect-SftpDiagnostic $Detail)
        Diagnostics=(Protect-SftpDiagnostics $Diagnostics)
    }
}

function Get-SftpOptionalField {
    param($Object,[string]$Name,$Default)
    if ($null -eq $Object) { return $Default }
    $property = $Object.PSObject.Properties[$Name]
    if ($null -eq $property) { return $Default }
    return ,$property.Value
}

function Get-SftpRunDecision {
    param(
        [Parameter(Mandatory=$true)][object[]]$Stages,
        [Parameter(Mandatory=$true)][string[]]$RequiredStageIds,
        [bool]$EvidencePersisted = $true
    )
    $present = @($Stages | ForEach-Object { $_.Id })
    $duplicates = @($present | Group-Object | Where-Object { $_.Count -gt 1 } | ForEach-Object { $_.Name })
    $missing = @($RequiredStageIds | Where-Object { $present -notcontains $_ })
    $critical = @($Stages | Where-Object { $_.CriticalExposure })
    if ($critical.Count -gt 0) {
        return [pscustomobject]@{Status='FAIL';Action='STOP_NOW';Reason='CriticalExposure';MissingStages=$missing}
    }
    if (-not $EvidencePersisted) {
        return [pscustomobject]@{Status='FAIL';Action='STOP';Reason='EvidencePersistenceFailure';MissingStages=$missing}
    }
    if ($duplicates.Count -gt 0) {
        return [pscustomobject]@{Status='INCONCLUSIVE';Action='STOP';Reason='DuplicateStageIds';MissingStages=$missing;DuplicateStages=$duplicates}
    }
    if ($missing.Count -gt 0) {
        return [pscustomobject]@{Status='INCONCLUSIVE';Action='STOP';Reason='RequiredEvidenceMissing';MissingStages=$missing}
    }
    if (@($Stages | Where-Object { $_.Status -eq 'FAIL' }).Count -gt 0) {
        return [pscustomobject]@{Status='FAIL';Action='STOP';Reason='CheckFailed';MissingStages=@()}
    }
    if (@($Stages | Where-Object { $_.Status -ne 'PASS' }).Count -gt 0) {
        return [pscustomobject]@{Status='INCONCLUSIVE';Action='STOP';Reason='CheckInconclusive';MissingStages=@()}
    }
    return [pscustomobject]@{Status='PASS';Action='KEEP_RUNNING';Reason='AllRequiredChecksPassed';MissingStages=@()}
}

function Write-SftpEvidenceRecord {
    param(
        [Parameter(Mandatory=$true)][System.IO.Stream]$Stream,
        [Parameter(Mandatory=$true)]$Record
    )
    $json = ConvertTo-Json -InputObject $Record -Compress -Depth 8
    if ([Text.Encoding]::UTF8.GetByteCount($json) -gt $script:SftpSupervisorMaxSummaryBytes) {
        throw 'EvidenceRecordTooLarge'
    }
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes($json + [string][char]10)
    $Stream.Write($bytes, 0, $bytes.Length)
    $Stream.Flush()
    if ($Stream -is [System.IO.FileStream]) { $Stream.Flush($true) }
}

function Get-SftpEvidenceInventory {
    [CmdletBinding()]
    param([Parameter(Mandatory=$true)][string]$Directory)
    $resolved = (Resolve-Path -LiteralPath $Directory -ErrorAction Stop).ProviderPath
    $root = Get-Item -LiteralPath $resolved -Force -ErrorAction Stop
    if (-not $root.PSIsContainer -or (($root.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw 'EvidenceRootInvalidOrReparsePoint'
    }
    $rows = New-Object System.Collections.ArrayList
    foreach ($item in (Get-ChildItem -LiteralPath $resolved -Force -Recurse -ErrorAction Stop)) {
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw 'EvidenceEntryReparsePoint'
        }
        if ($item.PSIsContainer) { continue }
        $relative = $item.FullName.Substring($resolved.TrimEnd([IO.Path]::DirectorySeparatorChar).Length + 1).Replace('\','/')
        $hash = (Get-FileHash -LiteralPath $item.FullName -Algorithm SHA256 -ErrorAction Stop).Hash
        [void]$rows.Add([pscustomobject]@{Path=$relative;Length=[long]$item.Length;Sha256=$hash})
    }
    return ,@($rows.ToArray() | Sort-Object Path)
}

function New-SftpEvidenceJournal {
    param([Parameter(Mandatory=$true)][string]$Directory,[Parameter(Mandatory=$true)][string]$ExecutorSid)
    $check = Test-SftpEvidenceDirectory -Path $Directory -ExecutorSid $ExecutorSid
    if ($check.Status -ne 'PASS') { throw ('EvidenceDirectory:' + $check.Reason) }
    $journalPath = Join-Path $check.ResolvedPath 'records.jsonl'
    $stream = New-Object IO.FileStream($journalPath,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    try {
        Write-SftpEvidenceRecord -Stream $stream -Record ([pscustomobject]@{Kind='run';TimestampUtc=[DateTime]::UtcNow.ToString('o');Status='STARTED'})
        return [pscustomobject]@{Path=$journalPath;Stream=$stream}
    } catch {
        $stream.Dispose()
        throw
    }
}

function Write-SftpEvidenceSummary {
    param([Parameter(Mandatory=$true)][string]$Directory,[Parameter(Mandatory=$true)]$Summary)
    $resolved = (Resolve-Path -LiteralPath $Directory -ErrorAction Stop).ProviderPath
    $path = Join-Path $resolved 'summary.json'
    # Get-SftpEvidenceInventory returns ,@(...): wrapping it again in @() would nest the inventory.
    $payload = [pscustomobject]@{
        Summary=$Summary
        EvidenceFiles=(Get-SftpEvidenceInventory -Directory $resolved)
    }
    $json = ConvertTo-Json -InputObject $payload -Compress -Depth 10
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes($json)
    if ($bytes.Length -gt $script:SftpSupervisorMaxSummaryBytes) { throw 'EvidenceSummaryTooLarge' }
    $stream = New-Object IO.FileStream($path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    try { $stream.Write($bytes,0,$bytes.Length);$stream.Flush($true) }
    finally { $stream.Dispose() }
}

function ConvertTo-WindowsProcessArgument {
    param([AllowEmptyString()][string]$Value)
    if ($Value.Length -gt 0 -and $Value -notmatch '[\s"]') { return $Value }
    $builder = New-Object Text.StringBuilder
    [void]$builder.Append('"')
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ($character -eq [char]92) { $slashes++; continue }
        if ($character -eq [char]34) {
            [void]$builder.Append(('\' * (($slashes * 2) + 1)))
            [void]$builder.Append('"')
            $slashes = 0
            continue
        }
        if ($slashes -gt 0) { [void]$builder.Append(('\' * $slashes)); $slashes=0 }
        [void]$builder.Append($character)
    }
    if ($slashes -gt 0) { [void]$builder.Append(('\' * ($slashes * 2))) }
    [void]$builder.Append('"')
    $builder.ToString()
}

function Invoke-CapturedNative {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$FileName,
        [Parameter(Mandatory=$true)][string[]]$ArgumentList,
        [ValidateRange(1,600000)][int]$TimeoutMs = 15000,
        [ValidateRange(256,1048576)][int]$MaxCharsPerStream = 65536
    )
    if (-not [IO.Path]::IsPathRooted($FileName) -or -not (Test-Path -LiteralPath $FileName -PathType Leaf)) {
        return [pscustomobject]@{ExitCode=$null;TimedOut=$false;Truncated=$false;Stdout='';Stderr='';StartError='ExecutableUnavailable';StdoutLength=0;StderrLength=0}
    }
    $psi = New-Object Diagnostics.ProcessStartInfo
    $psi.FileName = $FileName
    $psi.Arguments = (($ArgumentList | ForEach-Object { ConvertTo-WindowsProcessArgument ([string]$_) }) -join ' ')
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = New-Object Text.UTF8Encoding($false)
    $psi.StandardErrorEncoding = New-Object Text.UTF8Encoding($false)
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $psi
    try {
        if (-not $process.Start()) {
            return [pscustomobject]@{ExitCode=$null;TimedOut=$false;Truncated=$false;Stdout='';Stderr='';StartError='ProcessStartReturnedFalse';StdoutLength=0;StderrLength=0}
        }
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        $timedOut = -not $process.WaitForExit($TimeoutMs)
        if ($timedOut) {
            $process.Kill()
            $process.WaitForExit()
        }
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderr = $stderrTask.GetAwaiter().GetResult()
        $stdoutLength = $stdout.Length
        $stderrLength = $stderr.Length
        $truncated = $stdoutLength -gt $MaxCharsPerStream -or $stderrLength -gt $MaxCharsPerStream
        if ($stdoutLength -gt $MaxCharsPerStream) { $stdout = $stdout.Substring(0,$MaxCharsPerStream) }
        if ($stderrLength -gt $MaxCharsPerStream) { $stderr = $stderr.Substring(0,$MaxCharsPerStream) }
        [pscustomobject]@{
            ExitCode=$process.ExitCode;TimedOut=$timedOut;Truncated=$truncated
            Stdout=$stdout;Stderr=$stderr;StartError='';StdoutLength=$stdoutLength;StderrLength=$stderrLength
        }
    } catch {
        [pscustomobject]@{ExitCode=$null;TimedOut=$false;Truncated=$false;Stdout='';Stderr='';StartError=(Protect-SftpDiagnostic $_.Exception.Message);StdoutLength=0;StderrLength=0}
    } finally {
        $process.Dispose()
    }
}

function Test-SftpEvidenceDirectory {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$Path,
        [Parameter(Mandatory=$true)][string]$ExecutorSid
    )
    try {
        $resolved = (Resolve-Path -LiteralPath $Path -ErrorAction Stop).ProviderPath
        $item = Get-Item -LiteralPath $resolved -Force -ErrorAction Stop
        if (-not $item.PSIsContainer) { throw 'EvidencePathNotDirectory' }

        $current = [IO.Path]::GetPathRoot($resolved)
        $relative = $resolved.Substring($current.Length)
        $chain = @($current)
        foreach ($part in $relative.Split([IO.Path]::DirectorySeparatorChar)) {
            if ($part) { $current = Join-Path $current $part; $chain += $current }
        }
        foreach ($ancestor in $chain) {
            $node = Get-Item -LiteralPath $ancestor -Force -ErrorAction Stop
            if (($node.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw 'EvidencePathReparsePoint'
            }
        }

        $acl = Get-Acl -LiteralPath $resolved -ErrorAction Stop
        if (-not $acl.AreAccessRulesProtected) { throw 'EvidenceDaclInherited' }
        $ownerSid = (New-Object Security.Principal.NTAccount($acl.Owner)).Translate([Security.Principal.SecurityIdentifier]).Value
        if ($ownerSid -notin @('S-1-5-18','S-1-5-32-544')) { throw 'EvidenceOwnerNotTrusted' }

        $trusted = @('S-1-5-18','S-1-5-32-544',$ExecutorSid)
        $broad = @('S-1-1-0','S-1-5-11','S-1-5-32-545')
        $executorAllow = $false
        $systemFull = $false
        $administratorsFull = $false
        $executorRequired = [Security.AccessControl.FileSystemRights]::ReadAndExecute -bor
            [Security.AccessControl.FileSystemRights]::CreateFiles -bor
            [Security.AccessControl.FileSystemRights]::ListDirectory -bor
            [Security.AccessControl.FileSystemRights]::Synchronize
        $executorInheritance = [Security.AccessControl.InheritanceFlags]::ContainerInherit -bor
            [Security.AccessControl.InheritanceFlags]::ObjectInherit
        $forbidden = [Security.AccessControl.FileSystemRights]::Delete -bor
            [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor
            [Security.AccessControl.FileSystemRights]::ChangePermissions -bor
            [Security.AccessControl.FileSystemRights]::TakeOwnership
        foreach ($rule in $acl.Access) {
            if ($rule.IsInherited) { throw 'EvidenceInheritedAce' }
            try { $sid = $rule.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value }
            catch { throw 'EvidenceUnresolvableAce' }
            if ($sid -in $broad) { throw 'EvidenceBroadPrincipal' }
            if ($sid -notin $trusted) { throw 'EvidenceUnexpectedPrincipal' }
            if ($rule.AccessControlType -ne [Security.AccessControl.AccessControlType]::Allow) {
                throw 'EvidenceDenyAcePresent'
            }
            if ($sid -eq 'S-1-5-18' -and
                ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl) {
                $systemFull = $true
            }
            if ($sid -eq 'S-1-5-32-544' -and
                ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl) {
                $administratorsFull = $true
            }
            if ($sid -eq $ExecutorSid -and $rule.AccessControlType -eq [Security.AccessControl.AccessControlType]::Allow) {
                if (($rule.FileSystemRights -band $forbidden) -ne 0 -or
                    ($rule.FileSystemRights -band [Security.AccessControl.FileSystemRights]::FullControl) -eq [Security.AccessControl.FileSystemRights]::FullControl) {
                    throw 'EvidenceExecutorCanDeleteOrReconfigure'
                }
                if (($rule.FileSystemRights -band $executorRequired) -eq $executorRequired -and
                    ($rule.InheritanceFlags -band $executorInheritance) -eq $executorInheritance) {
                    $executorAllow = $true
                }
            }
        }
        if (-not $systemFull -or -not $administratorsFull) { throw 'EvidenceAdminRecoveryAclMissing' }
        if (-not $executorAllow) { throw 'EvidenceExecutorWriteRightsMissing' }
        if (@(Get-ChildItem -LiteralPath $resolved -Force -ErrorAction Stop).Count -ne 0) {
            throw 'EvidenceDirectoryNotEmpty'
        }
        [pscustomobject]@{Status='PASS';ResolvedPath=$resolved;OwnerSid=$ownerSid;ExecutorSid=$ExecutorSid;Reason='ProtectedEmptyDirectory'}
    } catch {
        [pscustomobject]@{Status='NO-GO';ResolvedPath='';OwnerSid='';ExecutorSid=$ExecutorSid;Reason=(Protect-SftpDiagnostic $_.Exception.Message)}
    }
}

function Invoke-SftpSupervisorRun {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][ValidateSet('ValidateOnly','AuthorizedOperational')][string]$Mode,
        [AllowNull()][string]$AuthorizationId,
        [AllowNull()][string]$ContainerId,
        [AllowNull()][string]$ExpectedContainerId,
        [AllowNull()][string]$EvidenceDirectory,
        [Parameter(Mandatory=$true)][scriptblock]$Preflight,
        [Parameter(Mandatory=$true)][scriptblock[]]$ValidationStages,
        [string[]]$RequiredStageIds = @(),
        [AllowNull()][scriptblock]$StartAction,
        [AllowNull()][scriptblock]$StopAction,
        [AllowNull()][scriptblock]$PersistAction
    )
    $records = New-Object System.Collections.ArrayList
    $started = $false
    $primaryFailure = ''
    $evidenceOk = $true

    if ($Mode -eq 'AuthorizedOperational') {
        $actualSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
        $evidenceCheck = if ([string]::IsNullOrWhiteSpace($EvidenceDirectory)) {
            [pscustomobject]@{Status='NO-GO';Reason='EvidenceDirectoryMissing'}
        } else {
            Test-SftpEvidenceDirectory -Path $EvidenceDirectory -ExecutorSid $script:SftpSupervisorExecutorSid
        }
        # Same gate as before; each failed precondition is now named for the operator.
        $failedPreconditions = New-Object System.Collections.ArrayList
        if ([string]::IsNullOrWhiteSpace($AuthorizationId)) { [void]$failedPreconditions.Add('AuthorizationIdMissing') }
        if ([string]::IsNullOrWhiteSpace($ContainerId)) { [void]$failedPreconditions.Add('ContainerIdMissing') }
        if ([string]::IsNullOrWhiteSpace($ExpectedContainerId)) { [void]$failedPreconditions.Add('ExpectedContainerIdMissing') }
        if ($ContainerId -cne $ExpectedContainerId) { [void]$failedPreconditions.Add('ContainerIdDiffersFromExpected') }
        if ($ContainerId -cne $script:SftpSupervisorTargetContainerId) { [void]$failedPreconditions.Add('ContainerIdNotApprovedTarget') }
        if ($actualSid -cne $script:SftpSupervisorExecutorSid) { [void]$failedPreconditions.Add('ExecutorSidMismatch') }
        if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { [void]$failedPreconditions.Add('AdministratorToken') }
        if ($evidenceCheck.Status -ne 'PASS') { [void]$failedPreconditions.Add('EvidenceDirectory:' + (Protect-SftpDiagnostic ([string]$evidenceCheck.Reason))) }
        if ($null -eq $StartAction) { [void]$failedPreconditions.Add('StartActionMissing') }
        if ($null -eq $StopAction) { [void]$failedPreconditions.Add('StopActionMissing') }
        if ($null -eq $PersistAction) { [void]$failedPreconditions.Add('PersistActionMissing') }
        if ($failedPreconditions.Count -gt 0) {
            return [pscustomobject]@{Status='NO-GO';Started=$false;Records=@();Reason='OperationalAuthorizationIdentityOrEvidencePreconditionFailed';FailedPreconditions=@($failedPreconditions.ToArray())}
        }
    }

    try {
        $preflightResult = & $Preflight
        if ($null -eq $preflightResult -or $preflightResult.Status -ne 'PASS') {
            $status = if ($null -ne $preflightResult -and $preflightResult.Status -eq 'FAIL') {'FAIL'} else {'INCONCLUSIVE'}
            [void]$records.Add((New-SftpStageRecord -Id 'preflight' -Status $status -Detail 'Preflight did not pass'))
            $primaryFailure = 'Preflight did not pass'
        } else {
            [void]$records.Add((New-SftpStageRecord -Id 'preflight' -Status 'PASS' -Detail 'Preflight passed'))
        }

        if ($primaryFailure -eq '' -and $Mode -eq 'AuthorizedOperational') {
            try {
                & $PersistAction 'pre-start' @($records.ToArray())
            } catch {
                $evidenceOk = $false
                $primaryFailure = 'Evidence persistence failed before start: ' + $_.Exception.Message
            }
            if ($evidenceOk) {
                try {
                    $startResult = & $StartAction $ContainerId
                    $started = $true
                    if ($null -eq $startResult -or $startResult.Status -ne 'PASS') {
                        $primaryFailure = 'Single start action did not pass'
                        [void]$records.Add((New-SftpStageRecord -Id 'start' -Status 'FAIL' -Detail $primaryFailure))
                    } else {
                        [void]$records.Add((New-SftpStageRecord -Id 'start' -Status 'PASS' -ExitCode $startResult.ExitCode -TimedOut $startResult.TimedOut -Truncated $startResult.Truncated -Detail 'One start attempt completed'))
                    }
                } catch {
                    $started = $true
                    $primaryFailure = 'Start outcome uncertain: ' + $_.Exception.Message
                    [void]$records.Add((New-SftpStageRecord -Id 'start' -Status 'INCONCLUSIVE' -Detail $primaryFailure))
                }
            }
        }

        if ($primaryFailure -eq '' -and $Mode -eq 'AuthorizedOperational') {
            foreach ($stageAction in $ValidationStages) {
                try {
                    $stage = & $stageAction
                    $stageId = Get-SftpOptionalField $stage 'Id' ''
                    $stageStatus = Get-SftpOptionalField $stage 'Status' 'INCONCLUSIVE'
                    if ([string]::IsNullOrWhiteSpace([string]$stageId) -or $stageStatus -notin @('PASS','FAIL','INCONCLUSIVE')) {
                        throw 'StageResultInvalid'
                    }
                    $stageExitCode = Get-SftpOptionalField $stage 'ExitCode' $null
                    $stageTimedOut = [bool](Get-SftpOptionalField $stage 'TimedOut' $false)
                    $stageTruncated = [bool](Get-SftpOptionalField $stage 'Truncated' $false)
                    $stageDetail = [string](Get-SftpOptionalField $stage 'Detail' '')
                    $stageExposure = [bool](Get-SftpOptionalField $stage 'CriticalExposure' $false)
                    # Get-SftpOptionalField returns ,value: enumerate it instead of nesting it in @().
                    $stageDiagnosticValue = Get-SftpOptionalField $stage 'Diagnostics' @()
                    $stageDiagnostics = @($stageDiagnosticValue | Where-Object { $null -ne $_ })
                    [void]$records.Add((New-SftpStageRecord -Id ([string]$stageId) -Status $stageStatus -ExitCode $stageExitCode -TimedOut $stageTimedOut -Truncated $stageTruncated -Detail $stageDetail -CriticalExposure $stageExposure -Diagnostics $stageDiagnostics))
                    if ($stageExposure) {
                        $primaryFailure = 'Critical exposure detected'
                        break
                    }
                } catch {
                    $primaryFailure = 'Validation stage error: ' + $_.Exception.Message
                    [void]$records.Add((New-SftpStageRecord -Id 'validation-exception' -Status 'INCONCLUSIVE' -Detail $primaryFailure))
                }
                try {
                    & $PersistAction 'stage' @($records.ToArray())
                } catch {
                    $evidenceOk = $false
                    $primaryFailure = if ($primaryFailure -ne '') {$primaryFailure + '; evidence persistence failed: ' + $_.Exception.Message} else {'Evidence persistence failed: ' + $_.Exception.Message}
                    break
                }
                if ($primaryFailure -ne '') { break }
            }
        } elseif ($Mode -eq 'ValidateOnly' -and $primaryFailure -eq '') {
            [void]$records.Add((New-SftpStageRecord -Id 'lifecycle' -Status 'INCONCLUSIVE' -Detail 'ValidateOnly never starts or stops a container'))
        }
    } catch {
        $primaryFailure = 'Supervisor error: ' + $_.Exception.Message
        [void]$records.Add((New-SftpStageRecord -Id 'supervisor-exception' -Status 'INCONCLUSIVE' -Detail $primaryFailure))
    }

    $required = @('preflight') + @($RequiredStageIds)
    if ($Mode -eq 'AuthorizedOperational') { $required += 'start' }
    $decision = Get-SftpRunDecision -Stages @($records.ToArray()) -RequiredStageIds $required -EvidencePersisted $evidenceOk
    if ($primaryFailure -ne '' -and $decision.Status -eq 'PASS') {
        $decision = [pscustomobject]@{Status='FAIL';Action='STOP';Reason='PrimaryError';MissingStages=@()}
    }

    $stopAttempted = $false
    if ($Mode -eq 'AuthorizedOperational' -and $started -and $decision.Action -in @('STOP','STOP_NOW')) {
        $stopAttempted = $true
        try {
            $stopResult = & $StopAction $ContainerId
            if ($null -eq $stopResult -or $stopResult.Status -ne 'PASS') {
                $stopReason = Get-SftpOptionalField $stopResult 'Reason' 'No stop result'
                [void]$records.Add((New-SftpStageRecord -Id 'stop' -Status 'FAIL' -Detail ('Stop result not confirmed; manual reconciliation required: ' + $stopReason)))
            } else {
                [void]$records.Add((New-SftpStageRecord -Id 'stop' -Status 'PASS' -ExitCode $stopResult.ExitCode -Detail 'Target stop confirmed'))
            }
        } catch {
            [void]$records.Add((New-SftpStageRecord -Id 'stop' -Status 'FAIL' -Detail ('Stop action failed; manual reconciliation required: ' + $_.Exception.Message)))
        }
    }

    if ($Mode -eq 'AuthorizedOperational' -and $evidenceOk) {
        try { & $PersistAction 'final' @($records.ToArray()) }
        catch {
            $evidenceOk = $false
            if ($primaryFailure -eq '') { $primaryFailure = 'Final evidence persistence failed: ' + $_.Exception.Message }
            else { $primaryFailure += '; final evidence persistence failed: ' + $_.Exception.Message }
            $decision = [pscustomobject]@{Status='FAIL';Action='STOP';Reason='EvidencePersistenceFailure';MissingStages=@()}
            if ($started -and -not $stopAttempted) {
                $stopAttempted = $true
                try {
                    $stopResult = & $StopAction $ContainerId
                    if ($null -eq $stopResult -or $stopResult.Status -ne 'PASS') {
                        $stopReason = Get-SftpOptionalField $stopResult 'Reason' 'No stop result'
                        [void]$records.Add((New-SftpStageRecord -Id 'stop' -Status 'FAIL' -Detail ('Stop result not confirmed; manual reconciliation required: ' + $stopReason)))
                    } else {
                        [void]$records.Add((New-SftpStageRecord -Id 'stop' -Status 'PASS' -ExitCode $stopResult.ExitCode -Detail 'Target stop confirmed'))
                    }
                } catch {
                    [void]$records.Add((New-SftpStageRecord -Id 'stop' -Status 'FAIL' -Detail ('Stop action failed; manual reconciliation required: ' + $_.Exception.Message)))
                }
            }
        }
    }

    [pscustomobject]@{
        Status=if ($decision.Status -eq 'PASS' -and -not $evidenceOk) {'FAIL'} else {$decision.Status}
        Action=$decision.Action
        Reason=$decision.Reason
        Started=$started
        EvidencePersisted=$evidenceOk
        PrimaryFailure=(Protect-SftpDiagnostic $primaryFailure)
        Records=@($records.ToArray())
    }
}

