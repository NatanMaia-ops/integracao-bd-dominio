# E01.4.4.2: inspeção somente leitura; não cria nem inicia recursos.
[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateRange(1024, 65535)]
    [int] $Port,
    [string] $DockerPath
)

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$expectedImage = 'sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c'

function Invoke-DockerReadOnly {
    param([string[]] $DockerArguments)
    $result = & $script:dockerExe --context desktop-linux @DockerArguments
    if ($LASTEXITCODE -ne 0) { throw 'DockerReadOnlyInspectionFailed' }
    return $result
}

try {
    if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) {
        throw 'WindowsPowerShell51Required'
    }
    if ([string]::IsNullOrWhiteSpace($DockerPath)) {
        $DockerPath = (Get-Command docker.exe -CommandType Application -ErrorAction Stop).Source
    }
    if (-not [System.IO.Path]::IsPathRooted($DockerPath) -or
        -not (Test-Path -LiteralPath $DockerPath -PathType Leaf)) { throw 'DockerExecutableUnavailable' }
    $script:dockerExe = (Get-Item -LiteralPath $DockerPath -ErrorAction Stop).FullName
    $context = & $script:dockerExe context show
    if ($LASTEXITCODE -ne 0 -or @($context).Count -ne 1 -or $context -cne 'desktop-linux') {
        throw 'DockerContextMismatch'
    }
    $server = Invoke-DockerReadOnly -DockerArguments @('version', '--format', '{{.Server.Version}}')
    if (@($server).Count -ne 1 -or [string]::IsNullOrWhiteSpace($server)) { throw 'DockerEngineUnavailable' }
    $image = Invoke-DockerReadOnly -DockerArguments @('image', 'inspect', '--format', '{{.Id}}', $expectedImage)
    if (@($image).Count -ne 1 -or $image -cne $expectedImage) { throw 'DockerImageMismatch' }

    # Uma consulta bem-sucedida é obrigatória; ausência de listener não reserva a porta.
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object { $_.LocalPort -eq $Port })
    if ($listeners.Count -ne 0) { throw 'PortAlreadyListening' }

    $prefix = 'ibd-e01442-' + [guid]::NewGuid().ToString('N')
    $names = @("$prefix-net", "$prefix-keys", "$prefix-hostkeys", "$prefix-inbox", "$prefix-sftp")
    $networks = @(Invoke-DockerReadOnly -DockerArguments @('network', 'ls', '--format', '{{.Name}}'))
    $volumes = @(Invoke-DockerReadOnly -DockerArguments @('volume', 'ls', '--format', '{{.Name}}'))
    $containers = @(Invoke-DockerReadOnly -DockerArguments @('ps', '-a', '--format', '{{.Names}}'))
    foreach ($name in $names) {
        if ($name -cin $networks -or $name -cin $volumes -or $name -cin $containers) { throw 'ResourceNameCollision' }
    }
    Write-Output 'PASS: inspeção de leitura concluída; nenhuma porta ou nome foi reservado.'
    Write-Output "Docker Engine: $server"
    Write-Output "Imagem: $image"
    Write-Output "Prefixo proposto: $prefix"
    Write-Output "Porta proposta: $Port"
    Write-Output 'NO-GO: esta inspeção não autoriza criação, inicialização ou conexão.'
} catch {
    Write-Error ('NO-GO: ' + $_.Exception.Message)
    exit 1
}
