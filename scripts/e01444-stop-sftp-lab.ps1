[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $ManifestPath,
    [Parameter(Mandatory = $true)][switch] $AuthorizeStop
)
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
$docker = 'C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'
if (-not $AuthorizeStop) { throw 'StopNotAuthorized' }
# An attacker-controlled manifest and labels do not prove round ownership.
throw 'NO_GO:ManifestCustodyUnprovenManualReconciliationRequired'
if (-not [IO.Path]::IsPathRooted($ManifestPath) -or !(Test-Path -LiteralPath $ManifestPath -PathType Leaf)) { throw 'InvalidManifest' }
$m = Get-Content -LiteralPath $ManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
if ($m.run_id -cnotmatch '^[0-9a-f]{32}$' -or $m.container_id -cnotmatch '^[0-9a-f]{64}$' -or
    $m.container_name -cne ('ibd-e01444-' + $m.run_id + '-sftp') -or
    $m.image -cne 'sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c') { throw 'InvalidManifestIdentity' }
if (@(Get-ChildItem Env: | Where-Object { $_.Name -match '^DOCKER_' }).Count) { throw 'DockerEnvironmentOverride' }
$ctx = & $docker context show
if ($LASTEXITCODE -ne 0 -or $ctx -cne 'desktop-linux') { throw 'ContextMismatch' }
$endpoint = & $docker context inspect desktop-linux --format '{{.Endpoints.docker.Host}}'
if ($LASTEXITCODE -ne 0 -or $endpoint -cne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw 'DockerEndpointMismatch' }
$json = & $docker --context desktop-linux container inspect $m.container_id
if ($LASTEXITCODE -ne 0) { throw 'ContainerInspectionFailed' }
$items = @($json | ConvertFrom-Json)
if ($items.Count -ne 1) { throw 'ContainerIdentityAmbiguous' }
$c = $items[0]
if ($c.Id -cne $m.container_id -or $c.Name -cne ('/' + $m.container_name) -or
    $c.Image -cne $m.image -or $c.Config.Labels.'ibd.lab' -cne ('ibd-e01444-' + $m.run_id)) { throw 'ContainerIdentityMismatch' }
if ($c.State.Running) {
    & $docker --context desktop-linux stop --time 10 $m.container_id | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'StopFailedManualReconciliationRequired' }
}
$state = & $docker --context desktop-linux inspect --format '{{.State.Running}}' $m.container_id
if ($LASTEXITCODE -ne 0 -or $state -cne 'false') { throw 'StopUnconfirmedManualReconciliationRequired' }
Write-Output 'PASS: container stopped; network, volumes and evidence preserved.'
