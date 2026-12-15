# Windows PowerShell 5.1. Dot-sourcing defines helpers only; normal invocation runs read-only preflight.
Set-StrictMode -Version Latest

function Get-SftpPreflightDependencyPins {
    [ordered]@{
        'verify-docker.ps1'='CC8DDBBA04C14FFB46297638B899A29C21DF93EC80A7445420E9E474F2C19DD0'
        'collect-logs.ps1'='A9058F9C3783905B876F8AE2582DB09A97B3C715ADC1B000004D33BC66737E52'
        'verify-ssh.ps1'='BDF26C53E239596ABD102DA1A88B1D2EAB88F9F27B76F3A41EEA8B064E1A346B'
        'supervise.ps1'='5A681D3A621F4EDC50057C20DD733F43DBB0238A0FC4F014B40EAD1E4F590674'
        'docker-adapter.ps1'='ACB5F4472F2D5811D5EC950E5E09AF08AECDA358C18672E39497E85589AFA92C'
    }
}

function Assert-SftpPreflightLocalPath {
    param([string]$Path)
    if ($Path -notmatch '^[A-Za-z]:\\' -or $Path.Substring(2).Contains(':')) { throw 'LocalAbsolutePathRequired' }
    $full = [IO.Path]::GetFullPath($Path)
    $cursor = [IO.Path]::GetPathRoot($full)
    foreach ($part in $full.Substring($cursor.Length).Split('\')) {
        if (-not $part) { continue }
        $cursor = Join-Path $cursor $part
        $node = Get-Item -LiteralPath $cursor -Force -ErrorAction Stop
        if (($node.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'PathReparsePointRejected' }
    }
}

function Assert-SftpPreflightDependencies {
    param([string]$Directory)
    foreach ($pin in (Get-SftpPreflightDependencyPins).GetEnumerator()) {
        $path = Join-Path $Directory $pin.Key
        Assert-SftpPreflightLocalPath $path
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw ('DependencyMissing:' + $pin.Key) }
        $hash = (Get-FileHash -LiteralPath $path -Algorithm SHA256 -ErrorAction Stop).Hash.ToUpperInvariant()
        if ($hash -cne $pin.Value) { throw ('DependencyHashMismatch:' + $pin.Key) }
    }
}

function Get-SftpPreflightListeners {
    param([scriptblock]$Query = { Get-NetTCPConnection -State Listen -ErrorAction Stop })
    # Query errors propagate. A successful query with no matching port returns an empty sequence.
    foreach ($row in @(& $Query)) {
        if ($null -eq $row -or $null -eq $row.PSObject.Properties['LocalPort']) { throw 'ListenerRowInvalid' }
        if ($row.LocalPort -eq 2222) {
            [pscustomobject]@{LocalAddress=[string]$row.LocalAddress;LocalPort=[int]$row.LocalPort;OwningProcess=[int]$row.OwningProcess}
        }
    }
}

function Assert-SftpPreflightStages {
    param([AllowEmptyCollection()][object[]]$Stages)
    $expected = @('docker-context','structural-exited')
    if ($Stages.Count -ne 2) { throw 'PreflightStageCountUnexpected' }
    for ($i=0; $i -lt 2; $i++) {
        if ($null -eq $Stages[$i] -or $Stages[$i].Id -cne $expected[$i]) { throw 'PreflightStageIdentityUnexpected' }
        if ($Stages[$i].Status -cne 'PASS' -or $Stages[$i].TimedOut -or $Stages[$i].Truncated -or $Stages[$i].CriticalExposure) { throw ('PreflightNotPass:' + $expected[$i]) }
    }
}

function Assert-SftpDockerPublisher {
    param([AllowNull()][string]$Publisher)
    if ($Publisher -cne 'Docker Inc') { throw 'DockerPublisherMismatch' }
}

function Invoke-SftpNativeReadOnlyPreflight {
    $ErrorActionPreference = 'Stop'
    if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'WindowsPowerShell51Required' }
    if ((Get-ExecutionPolicy) -ne 'RemoteSigned') { throw 'RemoteSignedRequired; no policy changes are performed' }
    $repo = 'C:\Projetos\integracao-bd-dominio'
    if ((Get-Location).Provider.Name -ne 'FileSystem' -or [IO.Path]::GetFullPath((Get-Location).ProviderPath) -ine $repo) { throw 'WrongWorkingDirectory' }
    $principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
    if ($principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { throw 'ElevatedSessionRejected' }
    $base = Join-Path $repo 'scripts/homologacao/sftp-windows'
    Assert-SftpPreflightDependencies -Directory $base
    $sources = @(Get-Command docker.exe -CommandType Application -All -ErrorAction Stop | ForEach-Object Source | Sort-Object -Unique)
    if ($sources.Count -ne 1) { throw 'DockerExecutableResolutionAmbiguous' }
    $dockerPath = [IO.Path]::GetFullPath($sources[0])
    Assert-SftpPreflightLocalPath $dockerPath
    if ([IO.Path]::GetFileName($dockerPath) -ine 'docker.exe' -or -not (Test-Path -LiteralPath $dockerPath -PathType Leaf)) { throw 'DockerExecutablePathRejected' }
    $signature = Get-AuthenticodeSignature -FilePath $dockerPath
    if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) { throw 'DockerAuthenticodeInvalid' }
    $publisher = $signature.SignerCertificate.GetNameInfo([Security.Cryptography.X509Certificates.X509NameType]::SimpleName,$false)
    Assert-SftpDockerPublisher $publisher
    # Provisional integrity reference for this read-only operation only.
    $dockerPin = '17CBF2F5F5F7693BBEDA46E35DC930050B40AFF06F41F9F5A69E4E2DD7FC12AA'
    if ((Get-FileHash -LiteralPath $dockerPath -Algorithm SHA256).Hash.ToUpperInvariant() -cne $dockerPin) { throw 'DockerSha256Mismatch' }
    foreach ($entry in @(Get-ChildItem Env: | Where-Object { $_.Name -like 'DOCKER_*' })) {
        if (-not [string]::IsNullOrEmpty($entry.Value)) { throw ('DockerEnvironmentOverride:' + $entry.Name) }
    }
    # All five files were verified before any project dependency is loaded.
    foreach ($name in (Get-SftpPreflightDependencyPins).Keys) { . (Join-Path $base $name) }
    $adapter = New-SftpDockerAdapter -DockerPath $dockerPath -ApprovedDockerSha256 $dockerPin -ContainerId '1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1' -NetworkId '53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b' -ListenerProvider { Get-SftpPreflightListeners }
    $stages = @(Invoke-SftpDockerReadOnlyPreflight -Adapter $adapter)
    $safe = @($stages | ForEach-Object {
        [pscustomobject]@{Id=$_.Id;Status=$_.Status;ExitCode=$_.ExitCode;TimedOut=$_.TimedOut;Truncated=$_.Truncated;CriticalExposure=$_.CriticalExposure;Detail=(Protect-SftpDiagnostic $_.Detail);Diagnostics=(Protect-SftpDiagnostics $_.Diagnostics)}
    })
    ConvertTo-Json -InputObject $safe -Depth 8
    Assert-SftpPreflightStages -Stages $stages
    'READ_ONLY_PREFLIGHT_PASS'
}

if ($MyInvocation.InvocationName -ne '.') { Invoke-SftpNativeReadOnlyPreflight }
