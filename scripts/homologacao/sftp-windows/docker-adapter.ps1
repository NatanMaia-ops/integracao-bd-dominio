Set-StrictMode -Version Latest

# MVP-05B.16.5 Docker adapter for the synthetic SFTP laboratory.
# Fixed operations only: there is no interface that accepts arbitrary Docker arguments.
# Callers must dot-source verify-docker.ps1, collect-logs.ps1, verify-ssh.ps1 and
# supervise.ps1 before this file.

$script:SftpDockerContextName = 'desktop-linux'
$script:SftpDockerEndpoint = 'npipe:////./pipe/dockerDesktopLinuxEngine'
# Same identities as verify-docker.ps1 and supervise.ps1 (laboratory mvp05b16-win-native-r01).
$script:SftpDockerContainerId = '1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1'
$script:SftpDockerNetworkId = '53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b'
$script:SftpDockerSshdConfig = '/etc/ibd-sftp/sshd_config'
$script:SftpDockerForbiddenEnvironment = @('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_CONFIG','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH','DOCKER_API_VERSION')
$script:SftpDockerMutatingOperations = @('ContainerStart','ContainerStop','SshdSyntax','SshdEffective')
$script:SftpDockerTimeoutMs = @{
    ContextInspect=15000; ContainerInspect=15000; NetworkInspect=15000; ContainerLogs=15000
    ContainerStart=60000; ContainerStop=30000; SshdSyntax=15000; SshdEffective=15000
}
$script:SftpDockerLoopbackAddresses = @('127.0.0.1','::1')
$script:SftpDockerLogSinceMarginSeconds = 5
$script:SftpDockerCaptureMaxChars = 32768

function Assert-SftpDockerAdapterDependencies {
    foreach ($name in @('Invoke-CapturedNative','Protect-SftpDiagnostic','Get-SftpOptionalField','Invoke-SftpSupervisorRun',
                        'New-SftpEvidenceJournal','Write-SftpEvidenceRecord','Write-SftpEvidenceSummary',
                        'Verify-Sftp','Read-Field','Test-SftpLogCapture','Compare-SshdSettings')) {
        if ($null -eq (Get-Command -Name $name -CommandType Function -ErrorAction SilentlyContinue)) {
            throw ('AdapterDependencyMissing:' + $name)
        }
    }
}

function Get-SftpDockerDefaultListeners {
    @(Get-NetTCPConnection -State Listen -LocalPort 2222 -ErrorAction SilentlyContinue | ForEach-Object {
        [pscustomobject]@{LocalAddress=[string]$_.LocalAddress;LocalPort=[int]$_.LocalPort;OwningProcess=[int]$_.OwningProcess}
    })
}

function New-SftpDockerAdapter {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)][string]$DockerPath,
        [Parameter(Mandatory=$true)][string]$ApprovedDockerSha256,
        [Parameter(Mandatory=$true)][string]$ContainerId,
        [Parameter(Mandatory=$true)][string]$NetworkId,
        [scriptblock]$Runner = { param($FileName,$ArgumentList,$TimeoutMs) Invoke-CapturedNative -FileName $FileName -ArgumentList $ArgumentList -TimeoutMs $TimeoutMs },
        [scriptblock]$HashProvider = { param($Path) (Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash },
        [scriptblock]$ListenerProvider = { Get-SftpDockerDefaultListeners },
        [scriptblock]$EnvironmentProvider = { param($Name) [Environment]::GetEnvironmentVariable($Name,'Process') },
        [scriptblock]$Clock = { [DateTime]::UtcNow },
        [scriptblock]$Sleep = { param($Milliseconds) Start-Sleep -Milliseconds $Milliseconds },
        [ValidateRange(1,30)][int]$ReadinessAttempts = 10,
        [ValidateRange(0,5000)][int]$ReadinessDelayMs = 500
    )
    Assert-SftpDockerAdapterDependencies
    if (-not [IO.Path]::IsPathRooted($DockerPath) -or $DockerPath.StartsWith('\\') -or
        [IO.Path]::GetFileName($DockerPath) -ine 'docker.exe' -or
        -not (Test-Path -LiteralPath $DockerPath -PathType Leaf)) {
        throw 'DockerPathInvalid'
    }
    if ($ApprovedDockerSha256 -notmatch '^[0-9A-Fa-f]{64}$') { throw 'ApprovedDockerHashInvalid' }
    if ($ContainerId -cnotmatch '^[0-9a-f]{64}$' -or $ContainerId -cne $script:SftpDockerContainerId) { throw 'ContainerIdNotApproved' }
    if ($NetworkId -cnotmatch '^[0-9a-f]{64}$' -or $NetworkId -cne $script:SftpDockerNetworkId) { throw 'NetworkIdNotApproved' }
    $adapter = [pscustomobject]@{
        DockerPath=$DockerPath
        ApprovedDockerSha256=$ApprovedDockerSha256.ToUpperInvariant()
        Context=$script:SftpDockerContextName
        ContainerId=$ContainerId
        NetworkId=$NetworkId
        Runner=$Runner
        HashProvider=$HashProvider
        ListenerProvider=$ListenerProvider
        EnvironmentProvider=$EnvironmentProvider
        Clock=$Clock
        Sleep=$Sleep
        ReadinessAttempts=$ReadinessAttempts
        ReadinessDelayMs=$ReadinessDelayMs
        StartAttempts=0
        StopAttempts=0
        StartedAtUtc=$null
        Calls=(New-Object System.Collections.ArrayList)
        Captures=(New-Object System.Collections.ArrayList)
    }
    Assert-SftpDockerExecutable -Adapter $adapter
    return $adapter
}

function Assert-SftpDockerExecutable {
    param([Parameter(Mandatory=$true)]$Adapter)
    if (-not (Test-Path -LiteralPath $Adapter.DockerPath -PathType Leaf)) { throw 'DockerPathInvalid' }
    $observed = [string](& $Adapter.HashProvider $Adapter.DockerPath)
    if ($observed.ToUpperInvariant() -cne $Adapter.ApprovedDockerSha256) { throw 'DockerExecutableHashMismatch' }
}

function Assert-SftpDockerEnvironment {
    param([Parameter(Mandatory=$true)]$Adapter)
    foreach ($name in $script:SftpDockerForbiddenEnvironment) {
        $value = & $Adapter.EnvironmentProvider $name
        if (-not [string]::IsNullOrEmpty([string]$value)) { throw ('DockerEnvironmentOverride:' + $name) }
    }
}

function Test-SftpDockerAuthorizationId {
    param([AllowNull()][AllowEmptyString()][string]$Value)
    return (-not [string]::IsNullOrWhiteSpace($Value)) -and ($Value -cmatch '^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$')
}

function Get-SftpDockerArgumentVector {
    param(
        [Parameter(Mandatory=$true)]$Adapter,
        [Parameter(Mandatory=$true)][ValidateSet('ContextInspect','ContainerInspect','NetworkInspect','ContainerLogs','ContainerStart','ContainerStop','SshdSyntax','SshdEffective')][string]$Operation,
        [AllowEmptyString()][string]$SinceUtc = ''
    )
    $context = @('--context',$script:SftpDockerContextName)
    switch ($Operation) {
        'ContextInspect'   { return @('context','inspect',$script:SftpDockerContextName) }
        'ContainerInspect' { return @($context + @('container','inspect',$Adapter.ContainerId)) }
        'NetworkInspect'   { return @($context + @('network','inspect',$Adapter.NetworkId)) }
        'ContainerLogs' {
            if ($SinceUtc -cnotmatch '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$') { throw 'LogSinceInvalid' }
            return @($context + @('container','logs','--timestamps','--tail','200','--since',$SinceUtc,$Adapter.ContainerId))
        }
        'ContainerStart'   { return @($context + @('container','start',$Adapter.ContainerId)) }
        'ContainerStop'    { return @($context + @('container','stop','--time','10',$Adapter.ContainerId)) }
        'SshdSyntax'       { return @($context + @('container','exec',$Adapter.ContainerId,'/usr/sbin/sshd','-t','-f',$script:SftpDockerSshdConfig)) }
        'SshdEffective'    { return @($context + @('container','exec',$Adapter.ContainerId,'/usr/sbin/sshd','-T','-f',$script:SftpDockerSshdConfig)) }
    }
}

function Test-SftpDockerArgumentVector {
    param(
        [Parameter(Mandatory=$true)]$Adapter,
        [Parameter(Mandatory=$true)][string]$Operation,
        [AllowNull()][object[]]$Arguments,
        [AllowEmptyString()][string]$SinceUtc = ''
    )
    try { $expected = @(Get-SftpDockerArgumentVector -Adapter $Adapter -Operation $Operation -SinceUtc $SinceUtc) }
    catch { return $false }
    if ($null -eq $Arguments -or $Arguments.Count -ne $expected.Count) { return $false }
    for ($i = 0; $i -lt $expected.Count; $i++) {
        if ($Arguments[$i] -isnot [string]) { return $false }
        if ($Arguments[$i] -cne $expected[$i]) { return $false }
        if ($Arguments[$i] -cnotmatch '^[A-Za-z0-9._:/=-]+$') { return $false }
    }
    return $true
}

function ConvertTo-SftpDockerResult {
    param([Parameter(Mandatory=$true)][string]$Operation,[AllowNull()]$Raw)
    $exitCode = Get-SftpOptionalField $Raw 'ExitCode' $null
    $timedOut = [bool](Get-SftpOptionalField $Raw 'TimedOut' $false)
    $truncated = [bool](Get-SftpOptionalField $Raw 'Truncated' $false)
    $stdout = [string](Get-SftpOptionalField $Raw 'Stdout' '')
    $stderr = [string](Get-SftpOptionalField $Raw 'Stderr' '')
    $startError = [string](Get-SftpOptionalField $Raw 'StartError' '')
    $status = 'PASS'; $reason = 'None'
    if ($null -eq $Raw) { $status = 'INCONCLUSIVE'; $reason = 'DockerResultMissing' }
    elseif ($startError -ne '') { $status = 'INCONCLUSIVE'; $reason = 'DockerStartError' }
    elseif ($timedOut) { $status = 'INCONCLUSIVE'; $reason = 'DockerTimeout' }
    elseif ($truncated) { $status = 'INCONCLUSIVE'; $reason = 'DockerOutputTruncated' }
    elseif ($null -eq $exitCode -or $exitCode -isnot [int]) { $status = 'INCONCLUSIVE'; $reason = 'DockerExitCodeMissing' }
    elseif ($exitCode -ne 0) { $status = 'FAIL'; $reason = 'DockerExitCode' }
    elseif ($Operation -ne 'ContainerLogs' -and -not [string]::IsNullOrWhiteSpace($stderr)) {
        # Container logs legitimately use stderr; every other operation must be quiet there.
        $status = 'INCONCLUSIVE'; $reason = 'DockerUnexpectedStderr'
    }
    [pscustomobject]@{
        Operation=$Operation; Status=$status; Reason=$reason
        ExitCode=$exitCode; TimedOut=$timedOut; Truncated=$truncated
        Stdout=$stdout; Stderr=$stderr; StartError=(Protect-SftpDiagnostic $startError)
        StdoutLength=$stdout.Length; StderrLength=$stderr.Length
    }
}

function Invoke-SftpDockerOperation {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)]$Adapter,
        [Parameter(Mandatory=$true)][ValidateSet('ContextInspect','ContainerInspect','NetworkInspect','ContainerLogs','ContainerStart','ContainerStop','SshdSyntax','SshdEffective')][string]$Operation,
        [AllowEmptyString()][string]$SinceUtc = '',
        [AllowEmptyString()][string]$AuthorizationId = ''
    )
    if ($script:SftpDockerMutatingOperations -contains $Operation -and -not (Test-SftpDockerAuthorizationId $AuthorizationId)) {
        throw 'OperationalAuthorizationMissing'
    }
    Assert-SftpDockerEnvironment -Adapter $Adapter
    Assert-SftpDockerExecutable -Adapter $Adapter
    $arguments = @(Get-SftpDockerArgumentVector -Adapter $Adapter -Operation $Operation -SinceUtc $SinceUtc)
    if (-not (Test-SftpDockerArgumentVector -Adapter $Adapter -Operation $Operation -Arguments $arguments -SinceUtc $SinceUtc)) {
        throw 'DockerArgumentVectorRejected'
    }
    if ($Operation -eq 'ContainerStart') {
        if ($Adapter.StartAttempts -ne 0) { throw 'ContainerStartAlreadyAttempted' }
        $now = [DateTime](& $Adapter.Clock)
        if ($now.Kind -ne [DateTimeKind]::Utc) { throw 'ClockNotUtc' }
        $Adapter.StartedAtUtc = $now
        $Adapter.StartAttempts = 1
    }
    if ($Operation -eq 'ContainerStop') {
        if ($Adapter.StartAttempts -eq 0) { throw 'StopWithoutStartByThisRun' }
        if ($Adapter.StopAttempts -ne 0) { throw 'ContainerStopAlreadyAttempted' }
        $Adapter.StopAttempts = 1
    }
    $timestamp = ([DateTime](& $Adapter.Clock)).ToString('o')
    [void]$Adapter.Calls.Add([pscustomobject]@{Operation=$Operation;Arguments=$arguments;TimestampUtc=$timestamp})
    $raw = & $Adapter.Runner $Adapter.DockerPath $arguments $script:SftpDockerTimeoutMs[$Operation]
    $result = ConvertTo-SftpDockerResult -Operation $Operation -Raw $raw
    [void]$Adapter.Captures.Add($result)
    return $result
}

function New-SftpDockerStage {
    param(
        [Parameter(Mandatory=$true)][string]$Id,
        [Parameter(Mandatory=$true)][ValidateSet('PASS','FAIL','INCONCLUSIVE')][string]$Status,
        [AllowEmptyString()][string]$Detail = '',
        [AllowNull()]$Result = $null,
        [bool]$CriticalExposure = $false,
        [AllowNull()][object[]]$Diagnostics = @()
    )
    [pscustomobject]@{
        Id=$Id; Status=$Status
        ExitCode=(Get-SftpOptionalField $Result 'ExitCode' $null)
        TimedOut=[bool](Get-SftpOptionalField $Result 'TimedOut' $false)
        Truncated=[bool](Get-SftpOptionalField $Result 'Truncated' $false)
        Detail=(Protect-SftpDiagnostic $Detail)
        CriticalExposure=$CriticalExposure
        Diagnostics=@($Diagnostics | Where-Object { $null -ne $_ })
    }
}

function ConvertFrom-SftpDockerSingleJson {
    param([AllowEmptyString()][string]$Text,[Parameter(Mandatory=$true)][string]$What)
    if ([string]::IsNullOrWhiteSpace($Text)) { throw ($What + 'JsonEmpty') }
    try { $parsed = ConvertFrom-Json -InputObject $Text -ErrorAction Stop }
    catch { throw ($What + 'JsonInvalid') }
    $items = @($parsed)
    if ($items.Count -ne 1 -or $null -eq $items[0]) { throw ($What + 'JsonCardinality') }
    return $items[0]
}

function Get-SftpDockerExposure {
    param([AllowNull()]$Inspect,[AllowNull()][object[]]$Listeners = @())
    $found = New-Object System.Collections.ArrayList
    foreach ($listener in @($Listeners)) {
        if ($null -eq $listener) { continue }
        $address = [string](Get-SftpOptionalField $listener 'LocalAddress' '')
        if ($script:SftpDockerLoopbackAddresses -notcontains $address) {
            [void]$found.Add([pscustomobject]@{Property='Windows.Listener';Expected='loopback';Observed=$address;Reason='NonLoopbackListener'})
        }
    }
    foreach ($path in @('HostConfig.PortBindings','NetworkSettings.Ports')) {
        $names = $path.Split('.')
        $section = Get-SftpOptionalField $Inspect $names[0] $null
        $ports = Get-SftpOptionalField $section $names[1] $null
        if ($null -eq $ports -or $ports -isnot [System.Management.Automation.PSCustomObject]) { continue }
        foreach ($port in $ports.PSObject.Properties) {
            foreach ($binding in @($port.Value)) {
                if ($null -eq $binding) { continue }
                $hostIp = [string](Get-SftpOptionalField $binding 'HostIp' '')
                if ($script:SftpDockerLoopbackAddresses -notcontains $hostIp) {
                    [void]$found.Add([pscustomobject]@{Property=($path + '.' + $port.Name);Expected='loopback';Observed=$hostIp;Reason='NonLoopbackBinding'})
                }
            }
        }
    }
    return $found.ToArray()
}

function Invoke-SftpDockerContextCheck {
    param([Parameter(Mandatory=$true)]$Adapter)
    $id = 'docker-context'
    try { $result = Invoke-SftpDockerOperation -Adapter $Adapter -Operation ContextInspect }
    catch { return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail $_.Exception.Message) }
    if ($result.Status -ne 'PASS') { return (New-SftpDockerStage -Id $id -Status $result.Status -Detail ('ContextInspection:' + $result.Reason) -Result $result) }
    try {
        $context = ConvertFrom-SftpDockerSingleJson -Text $result.Stdout -What 'Context'
        $name = Read-Field $context 'Name' 'Context.Name'
        $endpoints = Read-Field $context 'Endpoints' 'Context.Endpoints'
        $docker = Read-Field $endpoints 'docker' 'Context.Endpoints.docker'
        $endpoint = Read-Field $docker 'Host' 'Context.Endpoints.docker.Host'
    } catch {
        return (New-SftpDockerStage -Id $id -Status 'INCONCLUSIVE' -Detail $_.Exception.Message -Result $result)
    }
    if ($name -isnot [string] -or $name -cne $script:SftpDockerContextName) {
        return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail 'ContextNameMismatch' -Result $result -Diagnostics @(
            [pscustomobject]@{Property='Context.Name';Expected=$script:SftpDockerContextName;Observed=$name;Reason='ContextNameMismatch'}))
    }
    if ($endpoint -isnot [string] -or $endpoint -cne $script:SftpDockerEndpoint) {
        # A different endpoint may address another daemon: treat as critical.
        return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail 'DockerEndpointMismatch' -Result $result -CriticalExposure $true -Diagnostics @(
            [pscustomobject]@{Property='Context.Endpoints.docker.Host';Expected=$script:SftpDockerEndpoint;Observed=$endpoint;Reason='DockerEndpointMismatch'}))
    }
    return (New-SftpDockerStage -Id $id -Status 'PASS' -Detail 'Context and endpoint match' -Result $result)
}

function Invoke-SftpDockerStructuralCheck {
    param([Parameter(Mandatory=$true)]$Adapter,[Parameter(Mandatory=$true)][ValidateSet('exited','running')][string]$Mode)
    $id = 'structural-' + $Mode
    try {
        $container = Invoke-SftpDockerOperation -Adapter $Adapter -Operation ContainerInspect
        if ($container.Status -ne 'PASS') { return (New-SftpDockerStage -Id $id -Status $container.Status -Detail ('ContainerInspection:' + $container.Reason) -Result $container) }
        $network = Invoke-SftpDockerOperation -Adapter $Adapter -Operation NetworkInspect
        if ($network.Status -ne 'PASS') { return (New-SftpDockerStage -Id $id -Status $network.Status -Detail ('NetworkInspection:' + $network.Reason) -Result $network) }
        $inspect = ConvertFrom-SftpDockerSingleJson -Text $container.Stdout -What 'Container'
        $networkObject = ConvertFrom-SftpDockerSingleJson -Text $network.Stdout -What 'Network'
        $listeners = @(& $Adapter.ListenerProvider)
    } catch {
        return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail $_.Exception.Message)
    }
    $observedContainer = Get-SftpOptionalField $inspect 'Id' $null
    if ($observedContainer -isnot [string] -or $observedContainer -cne $Adapter.ContainerId) {
        return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail 'ContainerIdentityMismatch' -Diagnostics @(
            [pscustomobject]@{Property='Container.Id';Expected=$Adapter.ContainerId;Observed=$observedContainer;Reason='ContainerIdentityMismatch'}))
    }
    $observedNetwork = Get-SftpOptionalField $networkObject 'Id' $null
    if ($observedNetwork -isnot [string] -or $observedNetwork -cne $Adapter.NetworkId) {
        return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail 'NetworkIdentityMismatch' -Diagnostics @(
            [pscustomobject]@{Property='Network.Id';Expected=$Adapter.NetworkId;Observed=$observedNetwork;Reason='NetworkIdentityMismatch'}))
    }
    $exposures = @(Get-SftpDockerExposure -Inspect $inspect -Listeners $listeners)
    $critical = $exposures.Count -gt 0
    try { Verify-Sftp -Inspect $inspect -Network $networkObject -WindowsListeners $listeners -Mode $Mode }
    catch { return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail $_.Exception.Message -CriticalExposure $critical -Diagnostics $exposures) }
    if ($critical) {
        return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail 'ExternalExposureDetected' -CriticalExposure $true -Diagnostics $exposures)
    }
    return (New-SftpDockerStage -Id $id -Status 'PASS' -Detail ('Structure verified in mode ' + $Mode))
}

function Invoke-SftpDockerLogCheck {
    param([Parameter(Mandatory=$true)]$Adapter)
    $id = 'logs-current'
    if ($null -eq $Adapter.StartedAtUtc) { return (New-SftpDockerStage -Id $id -Status 'INCONCLUSIVE' -Detail 'CurrentStartScopeMissing') }
    $since = ([DateTime]$Adapter.StartedAtUtc).AddSeconds(-1 * $script:SftpDockerLogSinceMarginSeconds).ToString("yyyy-MM-dd'T'HH:mm:ss'Z'",[Globalization.CultureInfo]::InvariantCulture)
    $attempt = 0
    while ($true) {
        $attempt++
        try { $result = Invoke-SftpDockerOperation -Adapter $Adapter -Operation ContainerLogs -SinceUtc $since }
        catch { return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail $_.Exception.Message) }
        if ($result.Status -eq 'INCONCLUSIVE') { return (New-SftpDockerStage -Id $id -Status 'INCONCLUSIVE' -Detail ('Logs:' + $result.Reason) -Result $result) }
        try {
            $capture = [pscustomobject]@{ExitCode=[int]$result.ExitCode;TimedOut=[bool]$result.TimedOut;Stdout=[string]$result.Stdout;Stderr=[string]$result.Stderr;Since=$since}
            $evaluation = Test-SftpLogCapture -Capture $capture -Mode Current
        } catch {
            return (New-SftpDockerStage -Id $id -Status 'INCONCLUSIVE' -Detail $_.Exception.Message -Result $result)
        }
        if ($evaluation.Result -eq 'PASS') { return (New-SftpDockerStage -Id $id -Status 'PASS' -Detail ('Listener observed on attempt ' + $attempt) -Result $result) }
        if ($evaluation.Reason -ne 'ListenerMessageMissing' -or $attempt -ge $Adapter.ReadinessAttempts) {
            return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail ('LogEvaluation:' + $evaluation.Reason + ' attempts=' + $attempt) -Result $result)
        }
        & $Adapter.Sleep $Adapter.ReadinessDelayMs
    }
}

function Invoke-SftpDockerSshdSyntaxCheck {
    param([Parameter(Mandatory=$true)]$Adapter,[Parameter(Mandatory=$true)][AllowEmptyString()][string]$AuthorizationId)
    $id = 'sshd-syntax'
    try { $result = Invoke-SftpDockerOperation -Adapter $Adapter -Operation SshdSyntax -AuthorizationId $AuthorizationId }
    catch { return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail $_.Exception.Message) }
    if ($result.Status -ne 'PASS') { return (New-SftpDockerStage -Id $id -Status $result.Status -Detail ('SshdSyntax:' + $result.Reason) -Result $result) }
    if (-not [string]::IsNullOrWhiteSpace($result.Stdout)) { return (New-SftpDockerStage -Id $id -Status 'INCONCLUSIVE' -Detail 'SshdSyntaxUnexpectedOutput' -Result $result) }
    return (New-SftpDockerStage -Id $id -Status 'PASS' -Detail 'sshd -t accepted the configuration' -Result $result)
}

function Invoke-SftpDockerSshdEffectiveCheck {
    param([Parameter(Mandatory=$true)]$Adapter,[Parameter(Mandatory=$true)][AllowEmptyString()][string]$AuthorizationId)
    $id = 'sshd-effective'
    try { $result = Invoke-SftpDockerOperation -Adapter $Adapter -Operation SshdEffective -AuthorizationId $AuthorizationId }
    catch { return (New-SftpDockerStage -Id $id -Status 'FAIL' -Detail $_.Exception.Message) }
    if ($result.Status -ne 'PASS') { return (New-SftpDockerStage -Id $id -Status $result.Status -Detail ('SshdEffective:' + $result.Reason) -Result $result) }
    try { $comparison = Compare-SshdSettings -Output $result.Stdout }
    catch { return (New-SftpDockerStage -Id $id -Status 'INCONCLUSIVE' -Detail $_.Exception.Message -Result $result) }
    if ($comparison.Status -eq 'PASS') { return (New-SftpDockerStage -Id $id -Status 'PASS' -Detail 'Effective sshd settings match' -Result $result) }
    $failed = @($comparison.Properties | Where-Object { $_.Status -ne 'PASS' })
    return (New-SftpDockerStage -Id $id -Status $comparison.Status -Detail ('SshdSettings:' + $comparison.Status + ' mismatches=' + $failed.Count) -Result $result -Diagnostics $failed)
}

function New-SftpDockerActionResult {
    param([string]$Status,[string]$Reason,[AllowNull()]$Result = $null)
    [pscustomobject]@{
        Status=$Status; Reason=(Protect-SftpDiagnostic $Reason)
        ExitCode=(Get-SftpOptionalField $Result 'ExitCode' $null)
        TimedOut=[bool](Get-SftpOptionalField $Result 'TimedOut' $false)
        Truncated=[bool](Get-SftpOptionalField $Result 'Truncated' $false)
    }
}

function Start-SftpAuthorizedContainer {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)]$Adapter,
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$AuthorizationId,
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$TargetId
    )
    if ($TargetId -cne $Adapter.ContainerId) { return (New-SftpDockerActionResult -Status 'FAIL' -Reason 'TargetIdMismatch') }
    $attemptsBefore = $Adapter.StartAttempts
    try { $result = Invoke-SftpDockerOperation -Adapter $Adapter -Operation ContainerStart -AuthorizationId $AuthorizationId }
    catch {
        # Once the single attempt was registered the outcome is uncertain: let the supervisor stop.
        if ($Adapter.StartAttempts -ne $attemptsBefore) { throw }
        return (New-SftpDockerActionResult -Status 'FAIL' -Reason $_.Exception.Message)
    }
    if ($result.Status -ne 'PASS') { return (New-SftpDockerActionResult -Status $result.Status -Reason ('Start:' + $result.Reason) -Result $result) }
    if ($result.Stdout.Trim() -cne $Adapter.ContainerId) { return (New-SftpDockerActionResult -Status 'INCONCLUSIVE' -Reason 'StartOutputIdentityMismatch' -Result $result) }
    return (New-SftpDockerActionResult -Status 'PASS' -Reason 'StartedOnce' -Result $result)
}

function Stop-SftpAuthorizedContainer {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)]$Adapter,
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$AuthorizationId,
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$TargetId
    )
    if ($TargetId -cne $Adapter.ContainerId) { return (New-SftpDockerActionResult -Status 'FAIL' -Reason 'TargetIdMismatch') }
    try { $result = Invoke-SftpDockerOperation -Adapter $Adapter -Operation ContainerStop -AuthorizationId $AuthorizationId }
    catch { return (New-SftpDockerActionResult -Status 'FAIL' -Reason $_.Exception.Message) }
    if ($result.Status -ne 'PASS') { return (New-SftpDockerActionResult -Status $result.Status -Reason ('Stop:' + $result.Reason) -Result $result) }
    if ($result.Stdout.Trim() -cne $Adapter.ContainerId) { return (New-SftpDockerActionResult -Status 'INCONCLUSIVE' -Reason 'StopOutputIdentityMismatch' -Result $result) }
    try {
        $confirmation = Invoke-SftpDockerOperation -Adapter $Adapter -Operation ContainerInspect
        if ($confirmation.Status -ne 'PASS') { return (New-SftpDockerActionResult -Status 'INCONCLUSIVE' -Reason ('StopConfirmation:' + $confirmation.Reason) -Result $result) }
        $inspect = ConvertFrom-SftpDockerSingleJson -Text $confirmation.Stdout -What 'Container'
        if ((Get-SftpOptionalField $inspect 'Id' $null) -cne $Adapter.ContainerId) { return (New-SftpDockerActionResult -Status 'FAIL' -Reason 'StopConfirmationIdentityMismatch' -Result $result) }
        $state = Read-Field $inspect 'State' 'State'
        $running = Read-Field $state 'Running' 'State.Running'
        if ($running -isnot [bool] -or $running) { return (New-SftpDockerActionResult -Status 'FAIL' -Reason 'StopNotConfirmed' -Result $result) }
    } catch {
        return (New-SftpDockerActionResult -Status 'INCONCLUSIVE' -Reason $_.Exception.Message -Result $result)
    }
    return (New-SftpDockerActionResult -Status 'PASS' -Reason 'StopConfirmed' -Result $result)
}

function Invoke-SftpDockerReadOnlyPreflight {
    # Read-only checks only: context, container, network and Windows listeners. No start, exec or stop.
    param([Parameter(Mandatory=$true)]$Adapter)
    $context = Invoke-SftpDockerContextCheck -Adapter $Adapter
    if ($context.Status -ne 'PASS') { return @($context) }
    return @($context, (Invoke-SftpDockerStructuralCheck -Adapter $Adapter -Mode exited))
}

function Invoke-SftpDockerRunPreflight {
    param([Parameter(Mandatory=$true)][hashtable]$Run)
    $stages = @(Invoke-SftpDockerReadOnlyPreflight -Adapter $Run.Adapter)
    foreach ($stage in $stages) { [void]$Run.PreflightStages.Add($stage) }
    $status = 'PASS'
    if (@($stages | Where-Object { $_.Status -eq 'FAIL' }).Count -gt 0) { $status = 'FAIL' }
    elseif (@($stages | Where-Object { $_.Status -ne 'PASS' }).Count -gt 0 -or $stages.Count -ne 2) { $status = 'INCONCLUSIVE' }
    return [pscustomobject]@{Status=$status;Stages=$stages}
}

function Invoke-SftpDockerRunStage {
    param(
        [Parameter(Mandatory=$true)][hashtable]$Run,
        [Parameter(Mandatory=$true)][ValidateSet('logs-current','structural-running','sshd-syntax','sshd-effective')][string]$Stage
    )
    # The supervisor keeps iterating after a FAIL; stop issuing Docker commands once any stage did not pass.
    if ($Run.Halted) { return (New-SftpDockerStage -Id $Stage -Status 'INCONCLUSIVE' -Detail 'SkippedAfterPreviousStageDidNotPass') }
    $result = switch ($Stage) {
        'logs-current'       { Invoke-SftpDockerLogCheck -Adapter $Run.Adapter }
        'structural-running' { Invoke-SftpDockerStructuralCheck -Adapter $Run.Adapter -Mode running }
        'sshd-syntax'        { Invoke-SftpDockerSshdSyntaxCheck -Adapter $Run.Adapter -AuthorizationId $Run.AuthorizationId }
        'sshd-effective'     { Invoke-SftpDockerSshdEffectiveCheck -Adapter $Run.Adapter -AuthorizationId $Run.AuthorizationId }
    }
    if ($null -eq $result -or $result.Status -ne 'PASS') { $Run.Halted = $true }
    return $result
}

function Protect-SftpDockerCaptureText {
    param([AllowNull()][AllowEmptyString()][string]$Text)
    if ($null -eq $Text) { return '' }
    $safe = $Text -replace '(?s)-----BEGIN [^-]*PRIVATE KEY-----.*?-----END [^-]*PRIVATE KEY-----', '[private-key-redacted]'
    $safe = $safe -replace '(?i)(password|passphrase|token|secret)\s*[:=]\s*\S+', '$1=[redacted]'
    if ($safe.Length -gt $script:SftpDockerCaptureMaxChars) { return $safe.Substring(0, $script:SftpDockerCaptureMaxChars) + '[truncated]' }
    return $safe
}

function Write-SftpDockerCaptureFile {
    param([Parameter(Mandatory=$true)][string]$Path,[Parameter(Mandatory=$true)]$Capture)
    $payload = [pscustomobject]@{
        Operation=$Capture.Operation; Status=$Capture.Status; Reason=$Capture.Reason
        ExitCode=$Capture.ExitCode; TimedOut=$Capture.TimedOut; Truncated=$Capture.Truncated
        StdoutLength=$Capture.StdoutLength; StderrLength=$Capture.StderrLength
        Stdout=(Protect-SftpDockerCaptureText $Capture.Stdout); Stderr=(Protect-SftpDockerCaptureText $Capture.Stderr)
    }
    $bytes = (New-Object Text.UTF8Encoding($false)).GetBytes((ConvertTo-Json -InputObject $payload -Compress -Depth 4))
    # CreateNew: an existing file is never overwritten; the collision becomes a persistence failure.
    $stream = New-Object IO.FileStream($Path,[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
    try { $stream.Write($bytes,0,$bytes.Length); $stream.Flush($true) }
    finally { $stream.Dispose() }
}

function Save-SftpDockerRunEvidence {
    param(
        [Parameter(Mandatory=$true)][hashtable]$Run,
        [Parameter(Mandatory=$true)][string]$Phase,
        [AllowNull()][object[]]$Records = @()
    )
    if (@('pre-start','stage','final') -notcontains $Phase) { throw 'EvidencePhaseInvalid' }
    if ($null -eq $Run.Journal) {
        $Run.Journal = New-SftpEvidenceJournal -Directory $Run.EvidenceDirectory -ExecutorSid $script:SftpSupervisorExecutorSid
        foreach ($stage in $Run.PreflightStages) {
            Write-SftpEvidenceRecord -Stream $Run.Journal.Stream -Record ([pscustomobject]@{Kind='preflight-stage';Stage=$stage})
        }
    }
    $directory = Split-Path -Parent $Run.Journal.Path
    $allRecords = @($Records)
    for ($i = $Run.WrittenRecords; $i -lt $allRecords.Count; $i++) {
        Write-SftpEvidenceRecord -Stream $Run.Journal.Stream -Record ([pscustomobject]@{Kind='stage';Phase=$Phase;Record=$allRecords[$i]})
    }
    $Run.WrittenRecords = $allRecords.Count
    $captures = @($Run.Adapter.Captures)
    for ($i = $Run.WrittenCaptures; $i -lt $captures.Count; $i++) {
        $name = 'capture-{0:D3}-{1}.json' -f ($i + 1), $captures[$i].Operation
        Write-SftpDockerCaptureFile -Path (Join-Path $directory $name) -Capture $captures[$i]
        $Run.WrittenCaptures = $i + 1
    }
    if ($Phase -eq 'final') {
        $Run.Journal.Stream.Dispose()
        $calls = @($Run.Adapter.Calls | ForEach-Object { [pscustomobject]@{Operation=$_.Operation;TimestampUtc=$_.TimestampUtc} })
        Write-SftpEvidenceSummary -Directory $directory -Summary ([pscustomobject]@{
            Kind='docker-supervised-run'; RecordCount=$allRecords.Count; Calls=$calls
            StartAttempts=$Run.Adapter.StartAttempts; StopAttempts=$Run.Adapter.StopAttempts
        })
    }
}

function Invoke-SftpDockerSupervisedRun {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory=$true)]$Adapter,
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$AuthorizationId,
        [Parameter(Mandatory=$true)][AllowEmptyString()][string]$EvidenceDirectory
    )
    if ($Adapter.StartAttempts -ne 0 -or $Adapter.Calls.Count -ne 0) { throw 'AdapterAlreadyUsed' }
    # The callbacks below resolve $sftpDockerRun through PowerShell dynamic scope while the
    # supervisor invokes them; GetNewClosure() is deliberately not used (it hides script functions).
    $sftpDockerRun = @{
        Adapter=$Adapter; AuthorizationId=$AuthorizationId; EvidenceDirectory=$EvidenceDirectory
        Journal=$null; WrittenRecords=0; WrittenCaptures=0; Halted=$false
        PreflightStages=(New-Object System.Collections.ArrayList)
    }
    try {
        $result = Invoke-SftpSupervisorRun -Mode AuthorizedOperational -AuthorizationId $AuthorizationId `
            -ContainerId $Adapter.ContainerId -ExpectedContainerId $script:SftpDockerContainerId `
            -EvidenceDirectory $EvidenceDirectory `
            -RequiredStageIds @('logs-current','structural-running','sshd-syntax','sshd-effective') `
            -Preflight { Invoke-SftpDockerRunPreflight -Run $sftpDockerRun } `
            -ValidationStages @(
                { Invoke-SftpDockerRunStage -Run $sftpDockerRun -Stage 'logs-current' },
                { Invoke-SftpDockerRunStage -Run $sftpDockerRun -Stage 'structural-running' },
                { Invoke-SftpDockerRunStage -Run $sftpDockerRun -Stage 'sshd-syntax' },
                { Invoke-SftpDockerRunStage -Run $sftpDockerRun -Stage 'sshd-effective' }) `
            -StartAction { param($TargetId) Start-SftpAuthorizedContainer -Adapter $sftpDockerRun.Adapter -AuthorizationId $sftpDockerRun.AuthorizationId -TargetId $TargetId } `
            -StopAction { param($TargetId) Stop-SftpAuthorizedContainer -Adapter $sftpDockerRun.Adapter -AuthorizationId $sftpDockerRun.AuthorizationId -TargetId $TargetId } `
            -PersistAction { param($Phase,$Records) Save-SftpDockerRunEvidence -Run $sftpDockerRun -Phase $Phase -Records $Records }
    } finally {
        if ($null -ne $sftpDockerRun.Journal) { $sftpDockerRun.Journal.Stream.Dispose() }
    }
    return $result
}
