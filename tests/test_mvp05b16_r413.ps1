Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$root = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts/homologacao/sftp-windows'
. (Join-Path $root 'verify-docker.ps1')
. (Join-Path $root 'collect-logs.ps1')
. (Join-Path $root 'verify-ssh.ps1')
. (Join-Path $root 'supervise.ps1')
$script:Passed = 0
$script:Failed = 0
function Invoke-Test([string]$Name,[scriptblock]$Action,[bool]$ExpectFailure=$false) {
    try {
        & $Action
        if ($ExpectFailure) { throw 'Expected rejection did not occur' }
        $script:Passed++; Write-Output "PASS $Name"
    } catch {
        if ($ExpectFailure -and $_.Exception.Message -ne 'Expected rejection did not occur') {
            $script:Passed++; Write-Output "PASS $Name"
        } else {
            $script:Failed++; Write-Output "FAIL $Name : $($_.Exception.Message)"
        }
    }
}
function New-InspectFixture {
    $template = @'
{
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
}
'@
    ConvertFrom-Json -InputObject $template
}
function New-NetworkFixture {
    ConvertFrom-Json -InputObject '{"Id":"53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b","Name":"mvp05b16-win-native-r01-net","Driver":"bridge","Internal":false}'
}
function Invoke-Structural($Inspect,$Mode='exited',$Listeners=@()) {
    Verify-Sftp -Inspect $Inspect -Network (New-NetworkFixture) -WindowsListeners $Listeners -Mode $Mode
}
function Expect-StructuralFailure([string]$Name,[scriptblock]$Mutate,[string]$ExpectedDiagnostic,[string]$Mode='exited',[string]$ExpectedObserved='') {
    Invoke-Test $Name {
        $fixture=New-InspectFixture
        & $Mutate $fixture
        try { Invoke-Structural $fixture $Mode @() }
        catch {
            $message=$_.Exception.Message
            # Ordinal literal comparison: field paths such as Mount[/etc/...] contain
            # wildcard metacharacters that -like would treat as a character class.
            if (-not $message.StartsWith($ExpectedDiagnostic + ' : ',[StringComparison]::Ordinal)) {
                throw ('Rejected for an unexpected reason: ' + $message)
            }
            if ($ExpectedObserved -ne '' -and -not $message.Contains('observed=' + $ExpectedObserved)) {
                throw ('Rejected with an unexpected observed value: ' + $message)
            }
            return
        }
        throw 'Expected rejection did not occur'
    }
}
Invoke-Test 'structural baseline exited' { $x=New-InspectFixture; Invoke-Structural $x 'exited' @() }
Invoke-Test 'UInt16 running listener accepted' {
    $x=New-InspectFixture;$x.State.Status='running';$x.State.Running=$true;$x.State.Pid=4321
    $x.NetworkSettings.Ports=ConvertFrom-Json -InputObject '{"2222/tcp":[{"HostIp":"127.0.0.1","HostPort":"2222"}]}'
    Invoke-Structural $x 'running' @([pscustomobject]@{LocalAddress='127.0.0.1';LocalPort=[uint16]2222})
}
Expect-StructuralFailure 'extra capability rejected' {param($x)$x.HostConfig.CapAdd += 'NET_ADMIN'} 'HostConfig.CapAdd.Count'
Expect-StructuralFailure 'extra mount rejected' {param($x)$x.HostConfig.Mounts += $x.HostConfig.Mounts[0]} 'HostConfig.Mounts.Targets.Count'
Expect-StructuralFailure 'duplicate mount rejected' {param($x)$x.Mounts += $x.Mounts[0]} 'Mounts.Destinations.Count'
Expect-StructuralFailure 'wrong source volume rejected' {param($x)$x.HostConfig.Mounts[0].Source='other-volume'} 'Mount[/etc/ibd-sftp/hostkeys].Source' 'exited' '"other-volume"'
Expect-StructuralFailure 'wrong volume subpath rejected' {param($x)$x.HostConfig.Mounts[0].VolumeOptions.Subpath='other'} 'Mount[/etc/ibd-sftp/hostkeys].Subpath' 'exited' '"other"'
Expect-StructuralFailure 'resource limit divergence rejected' {param($x)$x.HostConfig.Memory=536870912} 'HostConfig.Memory'
Expect-StructuralFailure 'missing required property rejected' {param($x)[void]$x.HostConfig.PSObject.Properties.Remove('Memory')} 'HostConfig.Memory'
Expect-StructuralFailure 'external IPv4 binding rejected' {param($x)$x.HostConfig.PortBindings.'2222/tcp'[0].HostIp='0.0.0.0'} 'HostConfig.PortBindings.HostIp' 'running'
Expect-StructuralFailure 'external IPv6 effective binding rejected' {
    param($x);$x.State.Status='running';$x.State.Running=$true;$x.State.Pid=1
    $x.NetworkSettings.Ports=ConvertFrom-Json -InputObject '{"2222/tcp":[{"HostIp":"::","HostPort":"2222"}]}'
} 'NetworkSettings.Ports.HostIp' 'running'
Invoke-Test 'integer CLR types able to represent 2222 are equivalent' {
    foreach($v in @([int16]2222,[uint16]2222,[int32]2222,[uint32]2222,[int64]2222,[uint64]2222)){Equal-Field 'port' 2222 $v}
    foreach($e in @([int16]2222,[uint16]2222,[int64]2222,[uint64]2222)){Equal-Field 'port' $e ([int32]2222)}
}
Invoke-Test 'SByte and Byte values within range accepted' {
    # Negative literals must be parenthesized: in argument mode a bare -5 is bound as the string '-5'.
    Equal-Field 'small' 100 ([sbyte]100); Equal-Field 'small' ([sbyte]100) ([byte]100); Equal-Field 'small' (-5) ([sbyte]-5)
    Equal-Field 'limit' 255 ([byte]255); Equal-Field 'limit' (-128) ([sbyte]-128); Equal-Field 'limit' 127 ([sbyte]127)
}
Invoke-Test 'values outside representable range rejected without wraparound' {
    # Wrapped results of 2222/256 and sign reinterpretation must never match.
    $cases=@(@(2222,[byte]174),@(2222,[sbyte]-82),@([uint64]::MaxValue,[int64]-1),@(-1,[uint64]::MaxValue),@(256,[byte]0))
    foreach($c in $cases){
        $rejected=$false
        try { Equal-Field 'range' $c[0] $c[1] }
        catch { if($_.Exception.Message.StartsWith('range : ',[StringComparison]::Ordinal)){$rejected=$true}else{throw} }
        if(-not $rejected){throw ('wraparound accepted: {0} vs {1}' -f $c[0],$c[1])}
    }
    foreach($t in @([sbyte],[byte])){
        $converted=$true
        try { $null=[Convert]::ChangeType(2222,$t) } catch { $converted=$false }
        if($converted){throw ('{0} represented 2222' -f $t.Name)}
    }
}
Invoke-Test 'string bool and fractional numeric rejected' {
    foreach($v in @('2222',$true,2222.5)){try{Equal-Field 'port' 2222 $v;throw 'Expected rejection'}catch{if($_.Exception.Message -eq 'Expected rejection'){throw}}}
}
$expected=Get-SftpExpectedSshSettings
$goodLines=@()
foreach($key in $expected.Keys){$goodLines += ('{0} {1}' -f $key,$expected[$key])}
$goodText=$goodLines -join [Environment]::NewLine
Invoke-Test 'SSH complete settings pass' {
    $r=Compare-SshdSettings -Output $goodText
    if($r.Status -ne 'PASS' -or $r.Properties.Count -ne $expected.Count){throw 'baseline mismatch'}
}
Invoke-Test 'ForceCommand full value required' {
    $badText=$goodText.Replace('forcecommand internal-sftp -d /inbox -u 0027','forcecommand internal-sftp')
    $r=Compare-SshdSettings -Output $badText
    if($r.Status -ne 'FAIL' -or @($r.Properties|Where-Object {$_.Property -eq 'forcecommand' -and $_.Reason -eq 'ValueMismatch'}).Count -ne 1){throw 'truncated ForceCommand accepted'}
}
Invoke-Test 'one and multiple SSH mismatches retained' {
    $changed=$goodText.Replace('permittty no','permittty yes').Replace('allowtcpforwarding no','allowtcpforwarding yes')
    $r=Compare-SshdSettings -Output $changed
    if($r.Status -ne 'FAIL' -or @($r.Properties|Where-Object Status -eq 'FAIL').Count -ne 2){throw 'mismatches not fully reported'}
}
Invoke-Test 'missing and duplicated SSH properties rejected' {
    $missing=Compare-SshdSettings -Output ($goodText.Replace(('permittty no'+[Environment]::NewLine),''))
    $duplicate=Compare-SshdSettings -Output ($goodText+[Environment]::NewLine+'permittty no')
    if($missing.Status -ne 'FAIL' -or $duplicate.Status -ne 'FAIL'){throw 'missing/duplicate accepted'}
}
Invoke-Test 'SSH property casing and Subsystem parsing' {
    $mixed=$goodText.Replace('forcecommand ','ForceCommand ').Replace('subsystem ','Subsystem ')
    if((Compare-SshdSettings -Output $mixed).Status -ne 'PASS'){throw 'case handling failed'}
}
$since='2026-11-25T15:13:17.367544096Z'
function New-LogCapture($Out,$Err='',[int]$Exit=0,[bool]$Timeout=$false) {
    [pscustomobject]@{ExitCode=$Exit;TimedOut=$Timeout;Stdout=$Out;Stderr=$Err;Since=$since}
}
$line='2026-11-25T15:13:17.514103430Z Server listening on 0.0.0.0 port 2222.'
Invoke-Test 'listener message in stdout' {if((Test-SftpLogCapture (New-LogCapture $line)).Result -ne 'PASS'){throw 'stdout rejected'}}
Invoke-Test 'listener message in stderr' {if((Test-SftpLogCapture (New-LogCapture '' $line)).Result -ne 'PASS'){throw 'stderr rejected'}}
Invoke-Test 'listener message in both streams' {if((Test-SftpLogCapture (New-LogCapture $line $line)).Result -ne 'PASS'){throw 'both rejected'}}
Invoke-Test 'missing listener rejected' {if((Test-SftpLogCapture (New-LogCapture '')).Result -eq 'PASS'){throw 'missing accepted'}}
Invoke-Test 'Docker exit error rejected' {if((Test-SftpLogCapture (New-LogCapture $line '' 1)).Result -eq 'PASS'){throw 'exit failure accepted'}}
Invoke-Test 'timeout rejected' {if((Test-SftpLogCapture (New-LogCapture $line '' 0 $true)).Result -eq 'PASS'){throw 'timeout accepted'}}
Invoke-Test 'critical error rejected' {if((Test-SftpLogCapture (New-LogCapture ($line+[Environment]::NewLine+'2026-11-25T15:13:17Z error: bad config'))).Result -eq 'PASS'){throw 'critical accepted'}}
Invoke-Test 'termination rejected' {if((Test-SftpLogCapture (New-LogCapture ($line+[Environment]::NewLine+'2026-11-25T15:13:18Z Received signal 15; terminating.'))).Result -eq 'PASS'){throw 'termination accepted'}}
Invoke-Test 'current mode requires start scope' {$c=New-LogCapture $line;$c.Since='';if((Test-SftpLogCapture $c -Mode Current).Reason -ne 'CurrentStartScopeMissing'){throw 'scope not required'}}
Invoke-Test 'unknown log output rejected' {if((Test-SftpLogCapture (New-LogCapture ($line+[Environment]::NewLine+'2026-11-25T15:13:17Z unexpected'))).Result -eq 'PASS'){throw 'unknown accepted'}}
Invoke-Test 'historical logs cannot prove current readiness' {
    $r=Test-SftpLogCapture (New-LogCapture $line) -Mode Historical
    if($r.Result -ne 'NO-GO' -or $r.Reason -ne 'HistoricalLogsCannotProveCurrentReadiness'){throw 'historical readiness accepted'}
}

Invoke-Test 'diagnostics redacted and bounded' {
    $r=New-SftpStageRecord -Id 'ssh' -Status 'FAIL' -Detail ('password=abc '+('x'*1000))
    if($r.Detail -match 'abc' -or $r.Detail.Length -gt 530){throw 'diagnostic unsafe or unbounded'}
}
Invoke-Test 'missing required stage is inconclusive' {
    $s=New-SftpStageRecord -Id 'preflight' -Status PASS
    $d=Get-SftpRunDecision -Stages @($s) -RequiredStageIds @('preflight','ssh')
    if($d.Status -ne 'INCONCLUSIVE' -or $d.Action -ne 'STOP'){throw 'missing evidence accepted'}
}
Invoke-Test 'exposure forces immediate stop' {
    $s=New-SftpStageRecord -Id 'binding' -Status FAIL -CriticalExposure $true
    $d=Get-SftpRunDecision -Stages @($s) -RequiredStageIds @('binding')
    if($d.Status -ne 'FAIL' -or $d.Action -ne 'STOP_NOW'){throw 'exposure not critical'}
}
Invoke-Test 'evidence persistence failure blocks pass' {
    $s=New-SftpStageRecord -Id 'preflight' -Status PASS
    $d=Get-SftpRunDecision -Stages @($s) -RequiredStageIds @('preflight') -EvidencePersisted $false
    if($d.Status -ne 'FAIL' -or $d.Action -ne 'STOP'){throw 'persistence failure accepted'}
}
Invoke-Test 'duplicate stage identifiers block pass' {
    $one=New-SftpStageRecord -Id 'ssh' -Status PASS
    $two=New-SftpStageRecord -Id 'ssh' -Status PASS
    $d=Get-SftpRunDecision -Stages @($one,$two) -RequiredStageIds @('ssh')
    if($d.Status -ne 'INCONCLUSIVE' -or $d.Reason -ne 'DuplicateStageIds'){throw 'duplicate stages accepted'}
}
Invoke-Test 'structured diagnostics redact secrets' {
    $diagnostic=[pscustomobject]@{Property='ssh';Expected='publickey';Observed='password=synthetic';Reason='Mismatch'}
    $r=New-SftpStageRecord -Id 'ssh' -Status FAIL -Diagnostics @($diagnostic)
    $json=ConvertTo-Json -InputObject $r -Compress -Depth 8
    if($json -match 'synthetic' -or $r.Diagnostics[0].Property -ne 'ssh' -or $r.Diagnostics[0].Observed -notmatch '\[redacted\]') {throw 'diagnostic was not safely structured'}
}
Invoke-Test 'native process nonzero exit is retained' {
    $cmd=Join-Path $env:SystemRoot 'System32/cmd.exe'
    $r=Invoke-CapturedNative -FileName $cmd -ArgumentList @('/d','/c','exit','7') -TimeoutMs 5000
    if($r.StartError -ne '' -or $r.TimedOut -or $r.ExitCode -ne 7){throw 'child exit code lost'}
}
Invoke-Test 'native process output streams remain separate' {
    $cmd=Join-Path $env:SystemRoot 'System32/cmd.exe'
    $r=Invoke-CapturedNative -FileName $cmd -ArgumentList @('/d','/c','echo stdout-marker & echo stderr-marker 1>&2') -TimeoutMs 5000
    if($r.ExitCode -ne 0 -or $r.Stdout -notmatch 'stdout-marker' -or $r.Stderr -notmatch 'stderr-marker'){throw 'native streams not captured separately'}
}
Invoke-Test 'native process timeout is retained' {
    $ps=Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $r=Invoke-CapturedNative -FileName $ps -ArgumentList @('-NoProfile','-Command','Start-Sleep -Seconds 3') -TimeoutMs 100
    if(-not $r.TimedOut){throw 'child timeout not detected'}
}
Invoke-Test 'native process output truncation is marked' {
    $cmd=Join-Path $env:SystemRoot 'System32/cmd.exe'
    $payload='x'*400
    $r=Invoke-CapturedNative -FileName $cmd -ArgumentList @('/d','/c',('echo '+$payload)) -TimeoutMs 5000 -MaxCharsPerStream 256
    if(-not $r.Truncated -or $r.Stdout.Length -ne 256 -or $r.StdoutLength -le 256){throw 'truncation not reported'}
}
function Invoke-SyntheticOperationalRun([string]$AuthorizationId) {
    # Synthetic callbacks only: no Docker command, process or file is touched.
    $script:startCalls=0;$script:stopCalls=0;$script:stageCalls=0;$script:preflightCalls=0;$script:persistCalls=0
    $stages=@({ $script:stageCalls++; [pscustomobject]@{Id='synthetic-stage';Status='PASS'} })
    Invoke-SftpSupervisorRun -Mode AuthorizedOperational -AuthorizationId $AuthorizationId `
        -ContainerId $script:SftpSupervisorTargetContainerId -ExpectedContainerId $script:SftpSupervisorTargetContainerId `
        -EvidenceDirectory $null -RequiredStageIds @('synthetic-stage') -ValidationStages $stages `
        -Preflight { $script:preflightCalls++; [pscustomobject]@{Status='PASS'} } `
        -StartAction { $script:startCalls++; [pscustomobject]@{Status='PASS'} } `
        -StopAction { $script:stopCalls++; [pscustomobject]@{Status='PASS'} } `
        -PersistAction { $script:persistCalls++ }
}
Invoke-Test 'no authorization cannot invoke start callback' {
    $r=Invoke-SyntheticOperationalRun ''
    if($r.Status -notin @('NO-GO','FAIL')){throw ('unexpected status: ' + $r.Status)}
    if($r.Started -or @($r.Records).Count -ne 0){throw 'run progressed without authorization'}
    if(($script:startCalls+$script:stopCalls+$script:stageCalls+$script:preflightCalls+$script:persistCalls) -ne 0){throw 'callback reachable without authorization'}
    if(@($r.FailedPreconditions) -notcontains 'AuthorizationIdMissing'){throw 'missing authorization not diagnosed'}
}
Invoke-Test 'authorization diagnostic is specific to the missing identifier' {
    $r=Invoke-SyntheticOperationalRun 'AUTH-SYNTHETIC-0001'
    if($r.Status -ne 'NO-GO' -or $r.Started -or $script:startCalls -ne 0){throw 'run progressed in synthetic environment'}
    if(@($r.FailedPreconditions) -contains 'AuthorizationIdMissing'){throw 'authorization reported missing although supplied'}
    if(@($r.FailedPreconditions).Count -eq 0){throw 'blocking preconditions not diagnosed'}
}
"SUMMARY: PASS=$script:Passed FAIL=$script:Failed"
if($script:Failed -gt 0){exit 1}

