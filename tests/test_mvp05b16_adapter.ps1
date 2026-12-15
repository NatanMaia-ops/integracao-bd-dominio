Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
# Offline tests for docker-adapter.ps1. A scripted fake replaces the Docker CLI:
# no daemon, container, network, TCP, SSH or SFTP is ever touched.
$root = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts/homologacao/sftp-windows'
foreach ($file in @('verify-docker.ps1','collect-logs.ps1','verify-ssh.ps1','supervise.ps1','docker-adapter.ps1')) {
    . (Join-Path $root $file)
}
$script:Passed = 0
$script:Failed = 0
function Invoke-Test([string]$Name,[scriptblock]$Action) {
    try { & $Action; $script:Passed++; Write-Output "PASS $Name" }
    catch { $script:Failed++; Write-Output "FAIL $Name : $($_.Exception.Message)" }
}

# ---- Test-only substitutes (this process only; production code is unchanged) ----
# The real gate requires the dedicated executor SID and a protected ACL directory.
$script:SftpSupervisorExecutorSid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$script:EvidenceSubstituteAllowNonEmpty = $false
function Test-SftpEvidenceDirectory {
    param([string]$Path,[string]$ExecutorSid)
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) {
        return [pscustomobject]@{Status='NO-GO';ResolvedPath='';OwnerSid='';ExecutorSid=$ExecutorSid;Reason='TestDirectoryMissing'}
    }
    if (-not $script:EvidenceSubstituteAllowNonEmpty -and @(Get-ChildItem -LiteralPath $Path -Force).Count -ne 0) {
        return [pscustomobject]@{Status='NO-GO';ResolvedPath='';OwnerSid='';ExecutorSid=$ExecutorSid;Reason='EvidenceDirectoryNotEmpty'}
    }
    [pscustomobject]@{Status='PASS';ResolvedPath=(Resolve-Path -LiteralPath $Path).ProviderPath;OwnerSid='test';ExecutorSid=$ExecutorSid;Reason='TestSubstitute'}
}
$script:IsElevated = (New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
function Assert-GateCanPass { if ($script:IsElevated) { throw 'Run this suite in a non-elevated session: the supervisor refuses administrator tokens' } }

$script:TestRoot = Join-Path ([IO.Path]::GetTempPath()) ('ibd-mvp05b16-adapter-' + [guid]::NewGuid().ToString('N'))
[void](New-Item -ItemType Directory -Path (Join-Path $script:TestRoot 'bin'))
$script:FakeDockerPath = Join-Path $script:TestRoot 'bin\docker.exe'
[IO.File]::WriteAllBytes($script:FakeDockerPath, [byte[]]@())
$script:FakeDockerSha256 = (Get-FileHash -LiteralPath $script:FakeDockerPath -Algorithm SHA256).Hash
$script:RunCounter = 0
function New-EvidenceDir {
    $script:RunCounter++
    $path = Join-Path $script:TestRoot ('evidence-' + $script:RunCounter)
    [void](New-Item -ItemType Directory -Path $path)
    return $path
}

# ---- Fixtures ----
$script:ContainerId = '1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1'
$script:NetworkId = '53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b'
$script:ContextJson = '[{"Name":"desktop-linux","Endpoints":{"docker":{"Host":"npipe:////./pipe/dockerDesktopLinuxEngine","SkipTLSVerify":false}}}]'
$script:NetworkJson = '[{"Id":"53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b","Name":"mvp05b16-win-native-r01-net","Driver":"bridge","Internal":false}]'
$script:InspectExited = @'
[{
 "Id":"1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1",
 "Name":"/mvp05b16-win-native-r01-sftp",
 "Image":"sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c",
 "RestartCount":0,
 "HostConfig":{
   "ReadonlyRootfs":true,"Privileged":false,"PublishAllPorts":false,
   "NetworkMode":"mvp05b16-win-native-r01-net","IpcMode":"none","PidMode":"",
   "UTSMode":"","UsernsMode":"","CgroupnsMode":"private","Runtime":"runc",
   "AutoRemove":false,"Memory":268435456,"MemorySwap":268435456,
   "NanoCpus":1000000000,"PidsLimit":32,
   "CapAdd":["SETUID","SETGID","SYS_CHROOT"],"CapDrop":["ALL"],"GroupAdd":["10003"],
   "SecurityOpt":["no-new-privileges:true"],
   "Binds":[],"VolumesFrom":[],"Devices":[],"DeviceRequests":[],"DeviceCgroupRules":[],
   "Links":[],"ExtraHosts":[],"Dns":[],"DnsOptions":[],"DnsSearch":[],
   "RestartPolicy":{"Name":"no","MaximumRetryCount":0},
   "PortBindings":{"2222/tcp":[{"HostIp":"127.0.0.1","HostPort":"2222"}]},
   "Mounts":[
     {"Type":"volume","Source":"mvp05b16-win-native-r01-keys","Target":"/etc/ibd-sftp/hostkeys","ReadOnly":true,"VolumeOptions":{"NoCopy":true,"Subpath":"hostkeys"}},
     {"Type":"volume","Source":"mvp05b16-win-native-r01-keys","Target":"/etc/ibd-sftp/authorized_keys","ReadOnly":true,"VolumeOptions":{"NoCopy":true,"Subpath":"authorized_keys"}},
     {"Type":"volume","Source":"mvp05b16-win-native-r01-inbox","Target":"/srv/sftp/inbox","ReadOnly":false,"VolumeOptions":{"NoCopy":true,"Subpath":""}}
   ],
   "Tmpfs":{"/run/sshd":"rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755"},
   "Ulimits":[{"Name":"core","Soft":0,"Hard":0}],
   "LogConfig":{"Type":"local","Config":{"max-size":"10m","max-file":"2"}}
 },
 "Config":{"User":"0:0","Entrypoint":["/usr/sbin/sshd","-D","-e","-f","/etc/ibd-sftp/sshd_config"],"Cmd":[],"Labels":{"ibd.lab":"mvp05b16-win-native-r01"},"Healthcheck":{"Test":["NONE"]}},
 "State":{"Status":"exited","Running":false,"Pid":0,"OOMKilled":false,"Restarting":false,"Paused":false,"Dead":false,"Error":""},
 "NetworkSettings":{"Networks":{"mvp05b16-win-native-r01-net":{}},"Ports":{}},
 "Mounts":[
   {"Type":"volume","Name":"mvp05b16-win-native-r01-keys","Destination":"/etc/ibd-sftp/hostkeys","RW":false},
   {"Type":"volume","Name":"mvp05b16-win-native-r01-keys","Destination":"/etc/ibd-sftp/authorized_keys","RW":false},
   {"Type":"volume","Name":"mvp05b16-win-native-r01-inbox","Destination":"/srv/sftp/inbox","RW":true}
 ]
}]
'@
$script:InspectRunning = $script:InspectExited.Replace('"Status":"exited","Running":false,"Pid":0','"Status":"running","Running":true,"Pid":4321').Replace('"Ports":{}','"Ports":{"2222/tcp":[{"HostIp":"127.0.0.1","HostPort":"2222"}]}')
$script:ListenerLine = '2026-11-25T15:13:20.514103430Z Server listening on 0.0.0.0 port 2222.'
$expectedSsh = Get-SftpExpectedSshSettings
$sshLines = @(); foreach ($key in $expectedSsh.Keys) { $sshLines += ('{0} {1}' -f $key,$expectedSsh[$key]) }
$script:SshdDump = (($sshLines + @('maxauthtries 6','logingracetime 120')) -join "`n") + "`n"

function New-Raw([string]$Stdout='',[string]$Stderr='',[int]$Exit=0,[bool]$TimedOut=$false,[bool]$Truncated=$false) {
    [pscustomobject]@{ExitCode=$Exit;TimedOut=$TimedOut;Truncated=$Truncated;Stdout=$Stdout;Stderr=$Stderr;StartError='';StdoutLength=$Stdout.Length;StderrLength=$Stderr.Length}
}

function Get-FakeOperation([object[]]$Arguments) {
    $a = @($Arguments)
    if ($a.Count -ge 1 -and $a[0] -ceq 'context') { return 'ContextInspect' }
    if ($a.Count -lt 4) { return 'Unknown' }
    switch ($a[2] + ' ' + $a[3]) {
        'container inspect' { return 'ContainerInspect' }
        'network inspect'   { return 'NetworkInspect' }
        'container logs'    { return 'ContainerLogs' }
        'container start'   { return 'ContainerStart' }
        'container stop'    { return 'ContainerStop' }
        'container exec'    { if ($a -ccontains '-T') { return 'SshdEffective' } else { return 'SshdSyntax' } }
    }
    return 'Unknown'
}

function New-FakeDocker {
    $script:Docker = [pscustomobject]@{
        Calls=(New-Object System.Collections.ArrayList)
        Running=$false
        InspectOverride=$null
        InspectRunning=$script:InspectRunning
        RunningListeners=@([pscustomobject]@{LocalAddress='127.0.0.1';LocalPort=2222})
        Environment=@{}
        SleepCalls=0
        Responses=@{
            ContextInspect={ New-Raw $script:ContextJson }
            NetworkInspect={ New-Raw $script:NetworkJson }
            ContainerInspect={
                if ($null -ne $script:Docker.InspectOverride) { return (New-Raw $script:Docker.InspectOverride) }
                if ($script:Docker.Running) { return (New-Raw $script:Docker.InspectRunning) }
                return (New-Raw $script:InspectExited)
            }
            ContainerLogs={ New-Raw ($script:ListenerLine + "`n") }
            ContainerStart={ $script:Docker.Running = $true; New-Raw ($script:ContainerId + "`n") }
            ContainerStop={ $script:Docker.Running = $false; New-Raw ($script:ContainerId + "`n") }
            SshdSyntax={ New-Raw '' }
            SshdEffective={ New-Raw $script:SshdDump }
        }
    }
}

$script:FakeRunner = {
    param($FileName,$ArgumentList,$TimeoutMs)
    $operation = Get-FakeOperation $ArgumentList
    [void]$script:Docker.Calls.Add([pscustomobject]@{Operation=$operation;Arguments=@($ArgumentList);TimeoutMs=$TimeoutMs;FileName=$FileName})
    if (-not $script:Docker.Responses.ContainsKey($operation)) { throw ('FakeDockerNoResponse:' + $operation) }
    return (& $script:Docker.Responses[$operation])
}

function New-TestAdapter([string]$Sha=$script:FakeDockerSha256,[string]$ContainerId=$script:ContainerId,[string]$NetworkId=$script:NetworkId) {
    New-SftpDockerAdapter -DockerPath $script:FakeDockerPath -ApprovedDockerSha256 $Sha -ContainerId $ContainerId -NetworkId $NetworkId `
        -Runner $script:FakeRunner `
        -ListenerProvider { if ($script:Docker.Running) { $script:Docker.RunningListeners } else { @() } } `
        -EnvironmentProvider { param($Name) $script:Docker.Environment[$Name] } `
        -Clock { [DateTime]::SpecifyKind([DateTime]::ParseExact('2026-11-25T15:13:20','yyyy-MM-ddTHH:mm:ss',[Globalization.CultureInfo]::InvariantCulture),[DateTimeKind]::Utc) } `
        -Sleep { param($Milliseconds) $script:Docker.SleepCalls++ } `
        -ReadinessAttempts 3 -ReadinessDelayMs 0
}

function Get-CallCount([string]$Operation) { @($script:Docker.Calls | Where-Object { $_.Operation -eq $Operation }).Count }

function Invoke-TestRun([string]$AuthorizationId='AUTH-SYNTHETIC-0001') {
    Assert-GateCanPass
    $script:LastAdapter = New-TestAdapter
    $script:LastEvidence = New-EvidenceDir
    return (Invoke-SftpDockerSupervisedRun -Adapter $script:LastAdapter -AuthorizationId $AuthorizationId -EvidenceDirectory $script:LastEvidence)
}

function Get-Record($Result,[string]$Id) { @($Result.Records | Where-Object { $_.Id -eq $Id }) }

function Assert-Throws([scriptblock]$Action,[string]$Expected) {
    try { & $Action } catch {
        if ($_.Exception.Message -cnotlike ('*' + [Management.Automation.WildcardPattern]::Escape($Expected) + '*')) { throw ('Unexpected error: ' + $_.Exception.Message) }
        return
    }
    throw ('Expected error not raised: ' + $Expected)
}

# ---- 0. Consistency ----
Invoke-Test 'adapter identities match supervisor and verifier fixture' {
    if ($script:SftpDockerContainerId -cne $script:SftpSupervisorTargetContainerId) { throw 'container id differs from supervisor' }
    if ($script:SftpDockerContainerId -cne $script:ContainerId -or $script:SftpDockerNetworkId -cne $script:NetworkId) { throw 'fixture ids differ' }
    New-FakeDocker; $a = New-TestAdapter
    $stages = @(Invoke-SftpDockerReadOnlyPreflight -Adapter $a)
    if ($stages.Count -ne 2 -or @($stages | Where-Object { $_.Status -ne 'PASS' }).Count -ne 0) { throw ('read-only preflight did not pass: ' + (($stages | ForEach-Object { $_.Id + '=' + $_.Status + ':' + $_.Detail }) -join '; ')) }
    if ((Get-CallCount 'ContainerStart') + (Get-CallCount 'ContainerStop') + (Get-CallCount 'SshdSyntax') + (Get-CallCount 'SshdEffective') -ne 0) { throw 'read-only preflight issued a mutating operation' }
}

# ---- 1-2. Context and endpoint ----
Invoke-Test 'correct context passes' {
    New-FakeDocker; $s = Invoke-SftpDockerContextCheck -Adapter (New-TestAdapter)
    if ($s.Status -ne 'PASS') { throw $s.Detail }
}
Invoke-Test 'wrong context name rejected' {
    New-FakeDocker; $script:Docker.Responses.ContextInspect = { New-Raw $script:ContextJson.Replace('"Name":"desktop-linux"','"Name":"default"') }
    $s = Invoke-SftpDockerContextCheck -Adapter (New-TestAdapter)
    if ($s.Status -ne 'FAIL' -or $s.Detail -ne 'ContextNameMismatch') { throw ('not rejected: ' + $s.Status + ' ' + $s.Detail) }
}
Invoke-Test 'altered endpoint is a critical failure' {
    New-FakeDocker; $script:Docker.Responses.ContextInspect = { New-Raw $script:ContextJson.Replace('npipe:////./pipe/dockerDesktopLinuxEngine','tcp://192.0.2.10:2375') }
    $s = Invoke-SftpDockerContextCheck -Adapter (New-TestAdapter)
    if ($s.Status -ne 'FAIL' -or -not $s.CriticalExposure -or $s.Detail -ne 'DockerEndpointMismatch') { throw 'endpoint change accepted' }
}
Invoke-Test 'Docker environment override blocks before any call' {
    New-FakeDocker; $a = New-TestAdapter; $script:Docker.Environment['DOCKER_HOST'] = 'tcp://192.0.2.10:2375'
    $s = Invoke-SftpDockerContextCheck -Adapter $a
    if ($s.Status -ne 'FAIL' -or $s.Detail -notmatch 'DockerEnvironmentOverride:DOCKER_HOST' -or $script:Docker.Calls.Count -ne 0) { throw 'environment override not blocked' }
}

# ---- 3-4. Container and network identity ----
Invoke-Test 'unapproved container id rejected at construction' {
    New-FakeDocker; Assert-Throws { New-TestAdapter -ContainerId ('0' * 64) } 'ContainerIdNotApproved'
    Assert-Throws { New-TestAdapter -ContainerId $script:ContainerId.ToUpperInvariant() } 'ContainerIdNotApproved'
}
Invoke-Test 'inspected container id mismatch rejected' {
    New-FakeDocker; $script:Docker.InspectOverride = $script:InspectExited.Replace($script:ContainerId,('a' * 64))
    $s = Invoke-SftpDockerStructuralCheck -Adapter (New-TestAdapter) -Mode exited
    if ($s.Status -ne 'FAIL' -or $s.Detail -ne 'ContainerIdentityMismatch') { throw ('not rejected: ' + $s.Detail) }
}
Invoke-Test 'unapproved network id rejected at construction' {
    New-FakeDocker; Assert-Throws { New-TestAdapter -NetworkId ('b' * 64) } 'NetworkIdNotApproved'
}
Invoke-Test 'inspected network id mismatch rejected' {
    New-FakeDocker; $script:Docker.Responses.NetworkInspect = { New-Raw $script:NetworkJson.Replace($script:NetworkId,('c' * 64)) }
    $s = Invoke-SftpDockerStructuralCheck -Adapter (New-TestAdapter) -Mode exited
    if ($s.Status -ne 'FAIL' -or $s.Detail -ne 'NetworkIdentityMismatch') { throw ('not rejected: ' + $s.Detail) }
}

# ---- 5. docker.exe hash ----
Invoke-Test 'unapproved docker.exe hash rejected' {
    New-FakeDocker; Assert-Throws { New-TestAdapter -Sha ('F' * 64) } 'DockerExecutableHashMismatch'
    Assert-Throws { New-TestAdapter -Sha 'not-a-hash' } 'ApprovedDockerHashInvalid'
}
Invoke-Test 'docker.exe modified after approval blocks every call' {
    New-FakeDocker; $a = New-TestAdapter
    try {
        [IO.File]::WriteAllBytes($script:FakeDockerPath, [byte[]]@(77,90))
        $s = Invoke-SftpDockerContextCheck -Adapter $a
        if ($s.Status -ne 'FAIL' -or $s.Detail -notmatch 'DockerExecutableHashMismatch' -or $script:Docker.Calls.Count -ne 0) { throw 'modified executable used' }
    } finally { [IO.File]::WriteAllBytes($script:FakeDockerPath, [byte[]]@()) }
}

# ---- 6-7. Allowlist and argument construction ----
Invoke-Test 'operation outside the allowlist cannot be invoked' {
    New-FakeDocker; $a = New-TestAdapter
    foreach ($op in @('ContainerRun','ContainerCreate','ContainerRemove','ImagePull','')) {
        $blocked = $false
        try { [void](Invoke-SftpDockerOperation -Adapter $a -Operation $op) } catch { $blocked = $true }
        if (-not $blocked) { throw ('operation accepted: ' + $op) }
    }
    $parameters = (Get-Command Invoke-SftpDockerOperation).Parameters.Keys
    foreach ($name in @('Arguments','ArgumentList','Command','RawArguments')) { if ($parameters -contains $name) { throw ('generic parameter exposed: ' + $name) } }
    if ($script:Docker.Calls.Count -ne 0) { throw 'runner reached' }
}
Invoke-Test 'argument vectors are exact and fixed' {
    New-FakeDocker; $a = New-TestAdapter; $c = $script:ContainerId; $n = $script:NetworkId
    $expected = @{
        ContextInspect=@('context','inspect','desktop-linux')
        ContainerInspect=@('--context','desktop-linux','container','inspect',$c)
        NetworkInspect=@('--context','desktop-linux','network','inspect',$n)
        ContainerLogs=@('--context','desktop-linux','container','logs','--timestamps','--tail','200','--since','2026-11-25T15:13:15Z',$c)
        ContainerStart=@('--context','desktop-linux','container','start',$c)
        ContainerStop=@('--context','desktop-linux','container','stop','--time','10',$c)
        SshdSyntax=@('--context','desktop-linux','container','exec',$c,'/usr/sbin/sshd','-t','-f','/etc/ibd-sftp/sshd_config')
        SshdEffective=@('--context','desktop-linux','container','exec',$c,'/usr/sbin/sshd','-T','-f','/etc/ibd-sftp/sshd_config')
    }
    foreach ($op in $expected.Keys) {
        $actual = @(Get-SftpDockerArgumentVector -Adapter $a -Operation $op -SinceUtc '2026-11-25T15:13:15Z')
        if (($actual -join '|') -cne ($expected[$op] -join '|')) { throw ('vector differs for ' + $op + ': ' + ($actual -join ' ')) }
    }
}
Invoke-Test 'tampered or unsafe argument vectors rejected' {
    New-FakeDocker; $a = New-TestAdapter; $c = $script:ContainerId
    $bad = @(
        @('--context','desktop-linux','container','inspect',$c,'--format','x'),
        @('--context','desktop-linux','container','inspect',('d' * 64)),
        @('--context','desktop-linux','container','run',$c),
        @('--context','desktop-linux','container','inspect',($c + ' --privileged')),
        @('--context','default','container','inspect',$c),
        @('--context','desktop-linux','container','inspect')
    )
    foreach ($vector in $bad) { if (Test-SftpDockerArgumentVector -Adapter $a -Operation 'ContainerInspect' -Arguments $vector) { throw ('accepted: ' + ($vector -join ' ')) } }
    foreach ($since in @('2026-11-25 15:13:15','2026-11-25T15:13:15Z;rm','','2026-11-25T15:13:15.123Z')) {
        Assert-Throws { [void](Get-SftpDockerArgumentVector -Adapter $a -Operation ContainerLogs -SinceUtc $since) } 'LogSinceInvalid'
    }
}

# ---- 8-9. Exit code, timeout, truncation ----
Invoke-Test 'nonzero Docker exit code fails' {
    New-FakeDocker; $script:Docker.Responses.ContainerInspect = { New-Raw '' '' 1 }
    $s = Invoke-SftpDockerStructuralCheck -Adapter (New-TestAdapter) -Mode exited
    if ($s.Status -ne 'FAIL' -or $s.Detail -ne 'ContainerInspection:DockerExitCode' -or $s.ExitCode -ne 1) { throw ('not failed: ' + $s.Detail) }
}
Invoke-Test 'timeout, truncation, start error and stderr are inconclusive' {
    $cases = @(
        @{Raw={ New-Raw '' '' 0 $true }; Reason='DockerTimeout'},
        @{Raw={ New-Raw $script:InspectExited '' 0 $false $true }; Reason='DockerOutputTruncated'},
        @{Raw={ [pscustomobject]@{ExitCode=$null;TimedOut=$false;Truncated=$false;Stdout='';Stderr='';StartError='ExecutableUnavailable'} }; Reason='DockerStartError'},
        @{Raw={ New-Raw $script:InspectExited 'WARNING: unexpected' }; Reason='DockerUnexpectedStderr'}
    )
    foreach ($case in $cases) {
        New-FakeDocker; $script:Docker.Responses.ContainerInspect = $case.Raw
        $s = Invoke-SftpDockerStructuralCheck -Adapter (New-TestAdapter) -Mode exited
        if ($s.Status -ne 'INCONCLUSIVE' -or $s.Detail -ne ('ContainerInspection:' + $case.Reason)) { throw ('case ' + $case.Reason + ' produced ' + $s.Status + ' ' + $s.Detail) }
    }
}

# ---- 10-11. Persistence and authorization ----
Invoke-Test 'evidence persistence failure before start prevents start' {
    Assert-GateCanPass
    New-FakeDocker; $a = New-TestAdapter; $dir = New-EvidenceDir
    $blocker = Join-Path $dir 'capture-001-ContextInspect.json'
    [IO.File]::WriteAllText($blocker,'pre-existing')
    $script:EvidenceSubstituteAllowNonEmpty = $true
    try { $r = Invoke-SftpDockerSupervisedRun -Adapter $a -AuthorizationId 'AUTH-SYNTHETIC-0001' -EvidenceDirectory $dir }
    finally { $script:EvidenceSubstituteAllowNonEmpty = $false }
    if ($r.Started -or (Get-CallCount 'ContainerStart') -ne 0 -or $r.EvidencePersisted) { throw 'start reachable after persistence failure' }
    if ($r.Status -eq 'PASS') { throw 'persistence failure produced PASS' }
    if ([IO.File]::ReadAllText($blocker) -cne 'pre-existing') { throw 'existing evidence overwritten' }
}
Invoke-Test 'missing authorization blocks before any Docker call' {
    New-FakeDocker; $a = New-TestAdapter; $dir = New-EvidenceDir
    $r = Invoke-SftpDockerSupervisedRun -Adapter $a -AuthorizationId '' -EvidenceDirectory $dir
    if ($r.Status -ne 'NO-GO' -or $r.Started -or $script:Docker.Calls.Count -ne 0) { throw 'run progressed without authorization' }
    if (@($r.FailedPreconditions) -notcontains 'AuthorizationIdMissing') { throw 'authorization not diagnosed' }
    if (@(Get-ChildItem -LiteralPath $dir -Force).Count -ne 0) { throw 'evidence written without authorization' }
}
Invoke-Test 'mutating operations require authorization at adapter level' {
    New-FakeDocker; $a = New-TestAdapter
    foreach ($op in @('ContainerStart','ContainerStop','SshdSyntax','SshdEffective')) {
        Assert-Throws { [void](Invoke-SftpDockerOperation -Adapter $a -Operation $op -AuthorizationId '') } 'OperationalAuthorizationMissing'
        Assert-Throws { [void](Invoke-SftpDockerOperation -Adapter $a -Operation $op -AuthorizationId 'x y') } 'OperationalAuthorizationMissing'
    }
    $start = Start-SftpAuthorizedContainer -Adapter $a -AuthorizationId '' -TargetId $script:ContainerId
    if ($start.Status -ne 'FAIL' -or $a.StartAttempts -ne 0 -or $script:Docker.Calls.Count -ne 0) { throw 'start reachable without authorization' }
}

# ---- 12-13. Single start and conditional stop ----
Invoke-Test 'successful run starts once and keeps the container running' {
    New-FakeDocker; $r = Invoke-TestRun
    if ($r.Status -ne 'PASS' -or $r.Action -ne 'KEEP_RUNNING') { throw ('run did not pass: ' + $r.Status + ' ' + $r.Reason + ' ' + $r.PrimaryFailure) }
    if ((Get-CallCount 'ContainerStart') -ne 1 -or (Get-CallCount 'ContainerStop') -ne 0) { throw 'unexpected start/stop count' }
    $again = Start-SftpAuthorizedContainer -Adapter $script:LastAdapter -AuthorizationId 'AUTH-SYNTHETIC-0001' -TargetId $script:ContainerId
    if ($again.Status -ne 'FAIL' -or $again.Reason -ne 'ContainerStartAlreadyAttempted' -or (Get-CallCount 'ContainerStart') -ne 1) { throw 'second start allowed' }
    Assert-Throws { Invoke-SftpDockerSupervisedRun -Adapter $script:LastAdapter -AuthorizationId 'AUTH-SYNTHETIC-0001' -EvidenceDirectory (New-EvidenceDir) } 'AdapterAlreadyUsed'
}
Invoke-Test 'failure after start stops once and skips later Docker commands' {
    New-FakeDocker; $script:Docker.Responses.ContainerLogs = { New-Raw ($script:ListenerLine + "`n2026-11-25T15:13:21Z error: bad config`n") }
    $r = Invoke-TestRun
    if ($r.Status -ne 'FAIL' -or $r.Action -ne 'STOP') { throw ('unexpected decision: ' + $r.Status + ' ' + $r.Action) }
    if ((Get-CallCount 'ContainerStart') -ne 1 -or (Get-CallCount 'ContainerStop') -ne 1) { throw 'stop not issued exactly once' }
    if ((Get-CallCount 'SshdSyntax') + (Get-CallCount 'SshdEffective') -ne 0) { throw 'exec issued after failure' }
    $stop = @(Get-Record $r 'stop'); if ($stop.Count -ne 1 -or $stop[0].Status -ne 'PASS') { throw 'stop not confirmed' }
    if ($script:Docker.Running) { throw 'fake container left running' }
}
Invoke-Test 'stop without a start by this run is refused' {
    New-FakeDocker; $a = New-TestAdapter
    $stop = Stop-SftpAuthorizedContainer -Adapter $a -AuthorizationId 'AUTH-SYNTHETIC-0001' -TargetId $script:ContainerId
    if ($stop.Status -ne 'FAIL' -or $stop.Reason -notmatch 'StopWithoutStartByThisRun' -or $script:Docker.Calls.Count -ne 0) { throw 'stop allowed without start' }
}

# ---- 14-15. Exposure and stop failure ----
Invoke-Test 'external Windows listener forces immediate stop' {
    New-FakeDocker; $script:Docker.RunningListeners = @([pscustomobject]@{LocalAddress='0.0.0.0';LocalPort=2222})
    $r = Invoke-TestRun
    if ($r.Action -ne 'STOP_NOW' -or (Get-CallCount 'ContainerStop') -ne 1) { throw ('exposure not stopped: ' + $r.Action) }
    $rec = @(Get-Record $r 'structural-running'); if ($rec.Count -ne 1 -or -not $rec[0].CriticalExposure) { throw 'exposure not recorded' }
}
Invoke-Test 'external port binding in inspect is critical' {
    New-FakeDocker; $script:Docker.Running = $true
    $script:Docker.InspectRunning = $script:InspectRunning.Replace('"Ports":{"2222/tcp":[{"HostIp":"127.0.0.1"','"Ports":{"2222/tcp":[{"HostIp":"0.0.0.0"')
    $s = Invoke-SftpDockerStructuralCheck -Adapter (New-TestAdapter) -Mode running
    if ($s.Status -ne 'FAIL' -or -not $s.CriticalExposure) { throw 'external binding accepted' }
}
Invoke-Test 'stop failure is recorded without retry' {
    New-FakeDocker
    $script:Docker.Responses.ContainerLogs = { New-Raw ($script:ListenerLine + "`n2026-11-25T15:13:21Z fatal: synthetic`n") }
    $script:Docker.Responses.ContainerStop = { New-Raw '' '' 1 }
    $r = Invoke-TestRun
    if ($r.Status -ne 'FAIL' -or (Get-CallCount 'ContainerStop') -ne 1) { throw 'stop retried or decision changed' }
    $stop = @(Get-Record $r 'stop'); if ($stop.Count -ne 1 -or $stop[0].Status -ne 'FAIL') { throw 'stop failure not recorded' }
    $logs = @(Get-Record $r 'logs-current'); if ($logs.Count -ne 1 -or $logs[0].Status -ne 'FAIL') { throw 'primary failure lost' }
}

# ---- 16. Current-run logs ----
Invoke-Test 'logs are scoped to the current start' {
    New-FakeDocker; $r = Invoke-TestRun
    $call = @($script:Docker.Calls | Where-Object { $_.Operation -eq 'ContainerLogs' })[0]
    $index = [Array]::IndexOf([object[]]$call.Arguments,'--since')
    if ($index -lt 0 -or $call.Arguments[$index + 1] -cne '2026-11-25T15:13:15Z') { throw 'since not derived from start time' }
}
Invoke-Test 'missing listener retried within bound then fails' {
    New-FakeDocker; $script:Docker.Responses.ContainerLogs = { New-Raw '' }
    $r = Invoke-TestRun
    if ($r.Status -ne 'FAIL' -or (Get-CallCount 'ContainerLogs') -ne 3 -or $script:Docker.SleepCalls -ne 2) { throw ('retry bound not respected: logs=' + (Get-CallCount 'ContainerLogs') + ' sleeps=' + $script:Docker.SleepCalls) }
}
Invoke-Test 'logs before start are inconclusive' {
    New-FakeDocker; $s = Invoke-SftpDockerLogCheck -Adapter (New-TestAdapter)
    if ($s.Status -ne 'INCONCLUSIVE' -or $s.Detail -ne 'CurrentStartScopeMissing' -or $script:Docker.Calls.Count -ne 0) { throw 'historical logs consulted' }
}

# ---- 17. sshd ----
Invoke-Test 'sshd -T divergence fails with diagnostics' {
    New-FakeDocker; $script:Docker.Responses.SshdEffective = { New-Raw $script:SshdDump.Replace('permittty no','permittty yes') }
    $r = Invoke-TestRun
    $rec = @(Get-Record $r 'sshd-effective')
    if ($r.Status -ne 'FAIL' -or $rec.Count -ne 1 -or $rec[0].Status -ne 'FAIL') { throw 'divergence accepted' }
    if (@($rec[0].Diagnostics | Where-Object { $_.Property -eq 'permittty' }).Count -ne 1) { throw 'divergent property not reported' }
}
Invoke-Test 'sshd -t failure stops before sshd -T' {
    New-FakeDocker; $script:Docker.Responses.SshdSyntax = { New-Raw '' '' 255 }
    $r = Invoke-TestRun
    if ($r.Status -ne 'FAIL' -or (Get-CallCount 'SshdEffective') -ne 0 -or (Get-CallCount 'ContainerStop') -ne 1) { throw 'syntax failure not handled' }
}

# ---- Final persistence failures: all Docker calls use the synthetic runner ----
Invoke-Test 'stage persistence failure after start stops exactly once' {
    New-FakeDocker
    $original = (Get-Item Function:\Write-SftpEvidenceRecord).ScriptBlock
    try {
        Set-Item Function:\Write-SftpEvidenceRecord {
            param($Stream,$Record)
            if ($Record.PSObject.Properties['Kind'] -and $Record.Kind -eq 'stage' -and $Record.Phase -eq 'stage') { throw 'synthetic stage write failure' }
            & $original -Stream $Stream -Record $Record
        }
        $r = Invoke-TestRun
    } finally { Set-Item Function:\Write-SftpEvidenceRecord $original }
    if ($r.Status -ne 'FAIL' -or $r.EvidencePersisted -or $r.PrimaryFailure -notmatch 'synthetic stage write failure') { throw 'stage failure not retained' }
    if ((Get-CallCount 'ContainerStart') -ne 1 -or (Get-CallCount 'ContainerStop') -ne 1) { throw 'unexpected start/stop count' }
}
Invoke-Test 'final persistence failure stops once and preserves error' {
    New-FakeDocker
    $original = (Get-Item Function:\Write-SftpEvidenceSummary).ScriptBlock
    try {
        Set-Item Function:\Write-SftpEvidenceSummary { throw 'synthetic final write failure' }
        $r = Invoke-TestRun
    } finally { Set-Item Function:\Write-SftpEvidenceSummary $original }
    if ($r.Status -ne 'FAIL' -or $r.Action -ne 'STOP' -or $r.EvidencePersisted) { throw 'final failure produced unsafe decision' }
    if ($r.PrimaryFailure -notmatch 'synthetic final write failure') { throw 'original error missing' }
    if ((Get-CallCount 'ContainerStart') -ne 1 -or (Get-CallCount 'ContainerStop') -ne 1) { throw 'unexpected start/stop count' }
    $stop=@(Get-Record $r 'stop'); if($stop.Count -ne 1 -or $stop[0].Status -ne 'PASS'){throw 'stop not recorded'}
}
Invoke-Test 'final persistence and stop failure retain both errors without retry' {
    New-FakeDocker
    $script:Docker.Responses.ContainerStop = { New-Raw '' '' 17 }
    $original = (Get-Item Function:\Write-SftpEvidenceSummary).ScriptBlock
    try {
        Set-Item Function:\Write-SftpEvidenceSummary { throw 'synthetic final write failure' }
        $r = Invoke-TestRun
    } finally { Set-Item Function:\Write-SftpEvidenceSummary $original }
    if ($r.Status -ne 'FAIL' -or $r.Action -ne 'STOP' -or $r.PrimaryFailure -notmatch 'synthetic final write failure') { throw 'primary failure lost' }
    $stop=@(Get-Record $r 'stop')
    if ($stop.Count -ne 1 -or $stop[0].Status -ne 'FAIL' -or $stop[0].Detail -notmatch 'manual reconciliation required' -or $stop[0].Detail -notmatch 'DockerExitCode') { throw 'stop failure missing' }
    if ((Get-CallCount 'ContainerStop') -ne 1) { throw 'stop retried' }
}
Invoke-Test 'prior stop is not repeated when final persistence fails' {
    New-FakeDocker
    $script:Docker.Responses.ContainerLogs = { New-Raw ($script:ListenerLine + "`n2026-11-25T15:13:21Z error: synthetic`n") }
    $original = (Get-Item Function:\Write-SftpEvidenceSummary).ScriptBlock
    try {
        Set-Item Function:\Write-SftpEvidenceSummary { throw 'synthetic final write failure' }
        $r = Invoke-TestRun
    } finally { Set-Item Function:\Write-SftpEvidenceSummary $original }
    if ($r.Status -ne 'FAIL' -or $r.PrimaryFailure -notmatch 'synthetic final write failure') { throw 'final failure missing' }
    if ((Get-CallCount 'ContainerStop') -ne 1) { throw 'stop retried' }
}

# ---- 18. Evidence preservation ----
Invoke-Test 'evidence files are persisted and inventoried' {
    New-FakeDocker; $r = Invoke-TestRun
    if (-not $r.EvidencePersisted) { throw 'evidence not persisted' }
    $files = @(Get-ChildItem -LiteralPath $script:LastEvidence -File | ForEach-Object { $_.Name })
    foreach ($required in @('records.jsonl','summary.json','capture-001-ContextInspect.json')) { if ($files -notcontains $required) { throw ('missing ' + $required) } }
    $summary = ConvertFrom-Json -InputObject ([IO.File]::ReadAllText((Join-Path $script:LastEvidence 'summary.json')))
    $listed = @($summary.EvidenceFiles)
    if (@($listed | Where-Object { $_.Path -eq 'summary.json' }).Count -ne 0) { throw 'summary references itself' }
    if ($listed.Count -ne ($files.Count - 1)) { throw 'inventory incomplete' }
    foreach ($entry in $listed) {
        $hash = (Get-FileHash -LiteralPath (Join-Path $script:LastEvidence $entry.Path) -Algorithm SHA256).Hash
        if ($hash -cne $entry.Sha256) { throw ('hash mismatch for ' + $entry.Path) }
    }
    $journal = @(Get-Content -LiteralPath (Join-Path $script:LastEvidence 'records.jsonl'))
    if (@($journal | Where-Object { $_ -match '"Kind":"preflight-stage"' }).Count -ne 2) { throw 'preflight evidence missing' }
}
Invoke-Test 'evidence of a failed run is kept' {
    New-FakeDocker; $script:Docker.Responses.SshdSyntax = { New-Raw '' '' 255 }
    $r = Invoke-TestRun
    $files = @(Get-ChildItem -LiteralPath $script:LastEvidence -File)
    if (-not $r.EvidencePersisted -or $files.Count -lt 3 -or @($files | Where-Object { $_.Name -eq 'summary.json' }).Count -ne 1) { throw 'failed-run evidence incomplete' }
}

# Remove only this suite's scratch directory.
if ($script:TestRoot.StartsWith([IO.Path]::GetTempPath()) -and $script:TestRoot -match 'ibd-mvp05b16-adapter-[0-9a-f]{32}$') {
    Remove-Item -LiteralPath $script:TestRoot -Recurse -Force -ErrorAction SilentlyContinue
}
"SUMMARY: PASS=$script:Passed FAIL=$script:Failed"
if ($script:Failed -gt 0) { exit 1 }
