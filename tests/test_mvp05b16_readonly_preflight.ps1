Set-StrictMode -Version Latest
$ErrorActionPreference='Stop'
if ((Get-ExecutionPolicy) -ne 'RemoteSigned') { throw 'Run under approved RemoteSigned policy; do not bypass' }
$base=Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts/homologacao/sftp-windows'
. (Join-Path $base 'invoke-readonly-preflight.ps1')
$script:passed=0
function Check([string]$Name,[scriptblock]$Body) { & $Body; $script:passed++; "PASS $Name" }
function Reject([scriptblock]$Body) { $caught=$false; try { & $Body } catch { $caught=$true }; if(-not $caught){throw 'Expected rejection'} }
function Stages { @([pscustomobject]@{Id='docker-context';Status='PASS';TimedOut=$false;Truncated=$false;CriticalExposure=$false},[pscustomobject]@{Id='structural-exited';Status='PASS';TimedOut=$false;Truncated=$false;CriticalExposure=$false}) }
Check 'actual Docker publisher accepted' { Assert-SftpDockerPublisher 'Docker Inc' }
Check 'different publisher rejected' { Reject { Assert-SftpDockerPublisher 'Other Publisher' } }
Check 'actual dependency hashes' { Assert-SftpPreflightDependencies $base }
Check 'wrong hash rejected before loading' {
    function Get-FileHash { [pscustomobject]@{Hash=('0'*64)} }
    Reject { Assert-SftpPreflightDependencies $base }
}
Check 'missing file rejected' { Reject { Assert-SftpPreflightDependencies (Join-Path $base 'missing-directory') } }
Check 'successful query with no listeners' { if(@(Get-SftpPreflightListeners -Query { @() }).Count -ne 0){throw 'not empty'} }
Check 'other port filtered' { if(@(Get-SftpPreflightListeners -Query { [pscustomobject]@{LocalPort=5432} }).Count -ne 0){throw 'not filtered'} }
Check 'expected listener properties retained' {
    $x=@(Get-SftpPreflightListeners -Query { [pscustomobject]@{LocalPort=[uint16]2222;LocalAddress='127.0.0.1';OwningProcess=123} })
    if($x.Count -ne 1 -or $x[0].LocalAddress -cne '127.0.0.1' -or $x[0].OwningProcess -ne 123){throw 'listener changed'}
}
Check 'external listener retained for validator' {
    $x=@(Get-SftpPreflightListeners -Query { [pscustomobject]@{LocalPort=2222;LocalAddress='0.0.0.0';OwningProcess=123} })
    if($x.Count -ne 1 -or $x[0].LocalAddress -cne '0.0.0.0'){throw 'exposure hidden'}
}
Check 'query failure propagates' { Reject { Get-SftpPreflightListeners -Query { throw 'SyntheticQueryFailure' } } }
Check 'two PASS stages accepted' { Assert-SftpPreflightStages (Stages) }
Check 'missing stage rejected' { Reject { Assert-SftpPreflightStages @((Stages)[0]) } }
Check 'duplicated stage rejected' { Reject { Assert-SftpPreflightStages @((Stages)[0],(Stages)[0]) } }
Check 'FAIL rejected' { $s=Stages; $s[1].Status='FAIL'; Reject { Assert-SftpPreflightStages $s } }
Check 'INCONCLUSIVE rejected' { $s=Stages; $s[1].Status='INCONCLUSIVE'; Reject { Assert-SftpPreflightStages $s } }
Check 'critical exposure rejected even if labelled PASS' { $s=Stages; $s[1].CriticalExposure=$true; Reject { Assert-SftpPreflightStages $s } }
Check 'mock Docker read-only route' {
    Assert-SftpPreflightDependencies $base
    foreach($name in (Get-SftpPreflightDependencyPins).Keys){ . (Join-Path $base $name) }
    $script:ops=New-Object Collections.ArrayList
    function Invoke-SftpDockerOperation {
        param($Adapter,$Operation)
        if($Operation -cne 'ContextInspect'){throw ('UnexpectedDockerOperation:'+ $Operation)}
        [void]$script:ops.Add($Operation)
        [pscustomobject]@{Status='PASS';Stdout='[{"Name":"desktop-linux","Endpoints":{"docker":{"Host":"npipe:////./pipe/dockerDesktopLinuxEngine"}}}]';ExitCode=0;TimedOut=$false;Truncated=$false}
    }
    function Invoke-SftpDockerStructuralCheck { param($Adapter,$Mode); if($Mode -cne 'exited'){throw 'wrong mode'}; New-SftpDockerStage -Id 'structural-exited' -Status PASS }
    $stages=@(Invoke-SftpDockerReadOnlyPreflight -Adapter ([pscustomobject]@{}))
    Assert-SftpPreflightStages $stages
    if($script:ops.Count -ne 1){throw 'unexpected call count'}
}
Check 'entrypoint has only read-only adapter invocation' {
    $t=$null;$e=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $base 'invoke-readonly-preflight.ps1'),[ref]$t,[ref]$e)
    $commands=@($ast.FindAll({param($n) $n -is [Management.Automation.Language.CommandAst]},$true)|ForEach-Object {$_.GetCommandName()})
    if($commands -contains 'Invoke-SftpDockerSupervisedRun' -or @($commands|Where-Object {$_ -match '^(Start|Stop)-Sftp|^Invoke-SftpDockerOperation$|^docker(\.exe)?$'}).Count){throw 'mutable entrypoint'}
    if(@($commands|Where-Object {$_ -eq 'Invoke-SftpDockerReadOnlyPreflight'}).Count -ne 1){throw 'read-only entrypoint missing'}
}
"SUMMARY PASS=$script:passed FAIL=0"
