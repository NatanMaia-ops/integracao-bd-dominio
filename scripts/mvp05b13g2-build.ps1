[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$BundleRoot,
    [Parameter(Mandatory=$true)][string]$PythonRuntimeRoot,
    [Parameter(Mandatory=$true)][string]$PythonExeRelativePath,
    [string]$RunId = 'mvp05b13g2-build-20261124-01'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$BuildName = 'NATANZINHO\ibd-executor-lab'
$BuildSidExpected = 'S-1-5-21-2201511079-841582343-1191620483-1009'
$ExpectedManifestSha256 = '22AA42E9D3D73D2CFB31C1F4688FAFE255C14740446B22B8ED81D59B33F0B01A'
$ExpectedBackendSha256 = 'BF3A726F04C5EFD5BA3C7699F4113FCD98A96226E0ECF35635140AEFBD1B7195'
$ExpectedBackendName = 'uv_build-0.12.10-py3-none-win_amd64.whl'

function Stop-Build([string]$Message) { throw "NO-GO: $Message. Preserve work artifacts for reconciliation; do not retry in this RunId." }
function Get-Hash([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant() }
function Assert-RelativePath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path) -or $Path -match '(^|[\\/])\.\.([\\/]|$)' -or [IO.Path]::IsPathRooted($Path) -or $Path.Contains(':') -or $Path.Contains('\')) { Stop-Build "caminho relativo inválido: $Path" }
}
function Assert-HandoffAcl([string]$Path, [bool]$IsDirectory, [bool]$Inherited = $false) {
    $acl = Get-Acl -LiteralPath $Path
    if ($acl.AreAccessRulesProtected -eq $Inherited) { Stop-Build "handoff com herança ativa: $Path" }
    $ownerSid = (New-Object System.Security.Principal.NTAccount($acl.Owner)).Translate([System.Security.Principal.SecurityIdentifier]).Value
    $adminSid = (New-Object System.Security.Principal.NTAccount('NATANZINHO\natan')).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($ownerSid -ne $adminSid -and -not ($Inherited -and $ownerSid -eq 'S-1-5-32-544')) { Stop-Build "proprietário inesperado no handoff: $Path" }
    $allowed = @('S-1-5-18','S-1-5-32-544',$adminSid,$BuildSidExpected)
    $writeMask = [System.Security.AccessControl.FileSystemRights]'WriteData,AppendData,WriteExtendedAttributes,WriteAttributes,Delete,DeleteSubdirectoriesAndFiles,ChangePermissions,TakeOwnership'
    foreach ($rule in $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])) {
        if ($rule.IsInherited -ne $Inherited) { Stop-Build "herança inesperada: $Path" }
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or $rule.IdentityReference.Value -notin $allowed) { Stop-Build "ACE não prevista no handoff: $Path" }
        if ($rule.IdentityReference.Value -eq $BuildSidExpected -and ($rule.FileSystemRights -band $writeMask) -ne 0) { Stop-Build "executor pode alterar handoff: $Path" }
        if ($rule.IdentityReference.Value -eq $BuildSidExpected -and $IsDirectory -and ($rule.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::ReadAndExecute) -eq 0) { Stop-Build "executor sem leitura/travessia do handoff: $Path" }
        if ($rule.IdentityReference.Value -eq $BuildSidExpected -and -not $IsDirectory -and ($rule.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::Read) -eq 0) { Stop-Build "executor sem leitura do handoff: $Path" }
    }
}
function Get-AdminPinnedOfflineHash([string]$PinPath) {
    if (-not (Test-Path -LiteralPath $PinPath -PathType Leaf)) { Stop-Build 'pin administrativo de isolamento offline ausente' }
    $acl = Get-Acl -LiteralPath $PinPath
    if (-not $acl.AreAccessRulesProtected) { Stop-Build 'pin de isolamento herda ACL; não é protegido' }
    $adminSid = (New-Object System.Security.Principal.NTAccount('NATANZINHO\natan')).Translate([System.Security.Principal.SecurityIdentifier]).Value
    $ownerSid = (New-Object System.Security.Principal.NTAccount($acl.Owner)).Translate([System.Security.Principal.SecurityIdentifier]).Value
    if ($ownerSid -ne $adminSid) { Stop-Build 'proprietário do pin de isolamento não é o administrador da release' }
    Assert-HandoffAcl (Split-Path -Parent $PinPath) $true
    Assert-HandoffAcl $PinPath $false
    $allowed = @('S-1-5-18','S-1-5-32-544',$adminSid,$BuildSidExpected)
    $writeMask = [System.Security.AccessControl.FileSystemRights]'WriteData,AppendData,WriteExtendedAttributes,WriteAttributes,Delete,DeleteSubdirectoriesAndFiles,ChangePermissions,TakeOwnership'
    foreach ($rule in $acl.GetAccessRules($true,$true,[System.Security.Principal.SecurityIdentifier])) {
        if ($rule.IsInherited -ne $Inherited) { Stop-Build "herança inesperada: $Path" }
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or $rule.IdentityReference.Value -notin $allowed) { Stop-Build 'ACE não aprovada no pin de isolamento' }
        if ($rule.IdentityReference.Value -eq $BuildSidExpected -and ($rule.FileSystemRights -band $writeMask) -ne 0) { Stop-Build 'executor pode alterar o pin de isolamento' }
    }
    $pin = (Get-Content -LiteralPath $PinPath -Raw).Trim()
    if ($pin -notmatch '^[A-Fa-f0-9]{64}$') { Stop-Build 'conteúdo do pin administrativo inválido' }
    return $pin.ToUpperInvariant()
}
function Assert-RuntimeManifest([string]$Root, [string]$ManifestPath, [string]$ExpectedHash, [string]$PythonRelative) {
    Assert-RelativePath $PythonRelative
    if ($ExpectedHash -notmatch '^[A-Fa-f0-9]{64}$' -or -not (Test-Path -LiteralPath $ManifestPath -PathType Leaf)) { Stop-Build 'manifesto de runtime aprovado ausente ou pin inválido' }
    if ((Get-Hash $ManifestPath) -cne $ExpectedHash.ToUpperInvariant()) { Stop-Build 'pin do manifesto de runtime diverge' }
    $manifest = Get-Content -LiteralPath $ManifestPath -Raw | ConvertFrom-Json
    if ($manifest.python_version -ne '3.12.14' -or -not $manifest.files -or $manifest.files.Count -lt 1) { Stop-Build 'manifesto não descreve runtime CPython 3.12.14' }
    $fullRoot = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
    if ([IO.Path]::GetFullPath($ManifestPath).StartsWith($fullRoot, [StringComparison]::OrdinalIgnoreCase)) { Stop-Build 'manifesto do runtime precisa ficar fora da raiz enumerada' }
    $listed = @{}
    foreach ($entry in $manifest.files) {
        Assert-RelativePath $entry.path
        if ($entry.sha256 -notmatch '^[A-Fa-f0-9]{64}$' -or $listed.ContainsKey($entry.path)) { Stop-Build 'entrada duplicada ou SHA inválido no manifesto de runtime' }
        $path = Join-Path $Root ($entry.path.Replace('/', '\'))
        if (-not (Test-Path -LiteralPath $path -PathType Leaf) -or (Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Build "arquivo do runtime ausente ou reparse: $($entry.path)" }
        if ((Get-Hash $path) -cne $entry.sha256.ToUpperInvariant()) { Stop-Build "hash do runtime diverge: $($entry.path)" }
        $listed[$entry.path.Replace('\','/')] = $true
    }
    $actual = @(Get-ChildItem -LiteralPath $Root -File -Recurse | ForEach-Object { $_.FullName.Substring($Root.TrimEnd('\').Length + 1).Replace('\','/') })
    if ($actual.Count -ne $listed.Count) { Stop-Build 'inventário de arquivos do runtime não é fechado' }
    foreach ($path in $actual) { if (-not $listed.ContainsKey($path)) { Stop-Build "arquivo extra no runtime: $path" } }
    foreach ($directory in (Get-ChildItem -LiteralPath $Root -Directory -Recurse)) {
        if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Build "diretório reparse no runtime: $($directory.Name)" }
    }
    if (-not $listed.ContainsKey($PythonRelative.Replace('\','/'))) { Stop-Build 'PythonExeRelativePath não está aprovado no manifesto' }
    return $manifest
}

$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.Name -ine $BuildName) { Stop-Build "execute como $BuildName" }
$principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
if ($principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) { Stop-Build 'token elevado/admin detectado; backend nunca deve executar elevado' }
if ($identity.User.Value -ne $BuildSidExpected) { Stop-Build 'SID do executor diverge do aprovado' }
if ($RunId -notmatch '^mvp05b13g2-build-[a-zA-Z0-9-]+$') { Stop-Build 'RunId inválido' }

$bundle = [IO.Path]::GetFullPath($BundleRoot)
if ($bundle -notmatch '^C:\\Program Files\\IBD-MVP05B-13G2-HANDOFF-[^\\]+$') { Stop-Build 'BundleRoot precisa ser a árvore handoff separada, nunca o bundle administrativo original' }
$handoffRootItem = Get-Item -LiteralPath $bundle -Force -ErrorAction Stop
if ($handoffRootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Build 'raiz handoff é reparse point' }
Assert-HandoffAcl $bundle $true
foreach ($directory in (Get-ChildItem -LiteralPath $bundle -Directory -Recurse)) {
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Build "diretório reparse no handoff: $($directory.Name)" }
    Assert-HandoffAcl $directory.FullName $true
}
foreach ($file in (Get-ChildItem -LiteralPath $bundle -File -Recurse)) { Assert-HandoffAcl $file.FullName $false }
$inventoryPath = Join-Path $bundle 'evidence/snapshot-inventory.json'
$sourceManifestPath = Join-Path $bundle 'evidence/source-manifest.json'
$sourceRoot = Join-Path $bundle 'source'
$backendPath = Join-Path $bundle "artifacts/$ExpectedBackendName"
$requirementsPath = Join-Path $bundle 'artifacts/build-requirements.txt'
foreach ($path in @($inventoryPath,$sourceManifestPath,$backendPath,$requirementsPath)) { if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Stop-Build "artefato do bundle ausente: $path" } }
if ((Get-Hash $sourceManifestPath) -cne $ExpectedManifestSha256 -or (Get-Hash $backendPath) -cne $ExpectedBackendSha256) { Stop-Build 'hash do manifesto ou backend diverge' }
$sourceManifest = Get-Content -LiteralPath $sourceManifestPath -Raw | ConvertFrom-Json
$inventory = Get-Content -LiteralPath $inventoryPath -Raw | ConvertFrom-Json
if ($sourceManifest.file_count -ne 43 -or $inventory.approval -ne 'NOT_APPROVED' -or $inventory.source_manifest_sha256 -ne $ExpectedManifestSha256 -or $inventory.backend_sha256 -ne $ExpectedBackendSha256) { Stop-Build 'inventário do bundle inconsistente ou sem status não aprovado' }
$expectedBuildFiles = @($sourceManifest.files)
if ($expectedBuildFiles.Count -ne 43 -or $inventory.files.Count -ne $expectedBuildFiles.Count) { Stop-Build 'snapshot não contém exatamente os 43 arquivos do manifesto' }
foreach ($entry in $expectedBuildFiles) {
    $included = @($inventory.files | Where-Object path -ceq $entry.path)
    if ($included.Count -ne 1 -or $included[0].sha256 -cne $entry.sha256 -or $included[0].role -cne $entry.role -or $included[0].git_status -cne $entry.git_status -or $included[0].size_bytes -ne $entry.size_bytes) { Stop-Build "inventário administrativo diverge da fonte: $($entry.path)" }
}
$expectedRequirement = "uv-build==0.12.10 --hash=sha256:$($ExpectedBackendSha256.ToLowerInvariant())"
if ((Get-Content -LiteralPath $requirementsPath -Raw).Trim() -cne $expectedRequirement) { Stop-Build 'requirements de build diverge do pin fechado' }

# --no-index prevents package-index resolution only. Require an independently
# pinned, current host-egress attestation as a separate execution precondition.
$OfflineIsolationEvidencePath = Join-Path $bundle 'evidence/offline-isolation.json'
$OfflineIsolationPinPath = Join-Path $bundle 'evidence/offline-isolation.sha256'
if (-not (Test-Path -LiteralPath $OfflineIsolationEvidencePath -PathType Leaf)) { Stop-Build 'prova independente de isolamento de saída não foi disponibilizada no handoff' }
$offlinePin = Get-AdminPinnedOfflineHash $OfflineIsolationPinPath
if ((Get-Hash $OfflineIsolationEvidencePath) -cne $offlinePin) { Stop-Build 'hash da prova de isolamento diverge do pin protegido pelo administrador' }
$offlineEvidence = Get-Content -LiteralPath $OfflineIsolationEvidencePath -Raw | ConvertFrom-Json
if ($offlineEvidence.enforcement -ne 'OS_POLICY' -or $offlineEvidence.egress_blocked -ne $true -or
    $offlineEvidence.computer_name -ine $env:COMPUTERNAME -or $offlineEvidence.build_identity_sid -ne $BuildSidExpected -or
    [string]::IsNullOrWhiteSpace($offlineEvidence.approval_reference)) { Stop-Build 'prova não atesta bloqueio OS, máquina, identidade ou aprovação esperada' }
try { $validUntil = [DateTimeOffset]::Parse($offlineEvidence.valid_until_utc).ToUniversalTime() }
catch { Stop-Build 'valid_until_utc inválido na prova de isolamento' }
if ($validUntil -le [DateTimeOffset]::UtcNow) { Stop-Build 'prova de isolamento expirada' }

$runtimeRootFull = [IO.Path]::GetFullPath($PythonRuntimeRoot)
$runtimeRootPattern = '^C:\\IBDH\\a3debcf71eed4c16b1548bc3e0f90053\\runtime$'
if ($runtimeRootFull -notmatch $runtimeRootPattern -or
    $runtimeRootFull.StartsWith('C:\Users\natan\AppData\Roaming\uv\python\cpython-3.12.14-windows-x86_64-none', [StringComparison]::OrdinalIgnoreCase)) { Stop-Build 'runtime precisa ser uma cópia aprovada em handoff próprio; o runtime original do perfil natan é proibido' }
if ($PythonExeRelativePath -cne 'python/python.exe') { Stop-Build 'executavel relativo diferente do runtime recuperado' }
foreach ($ancestor in @('C:\IBDH', (Split-Path -Parent $runtimeRootFull), $runtimeRootFull)) {
    if ((Get-Item -LiteralPath $ancestor -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) { Stop-Build 'ancestral do runtime e reparse' }
    Assert-HandoffAcl $ancestor $true
}
$runtimeIdRoot = Split-Path -Parent $runtimeRootFull
$runtimeManifest = Join-Path (Join-Path $runtimeIdRoot 'evidence') 'runtime-manifest.json'
$runtimePinPath = Join-Path (Join-Path $runtimeIdRoot 'evidence') 'runtime-manifest.sha256'
Assert-HandoffAcl $runtimeIdRoot $true
Assert-HandoffAcl (Join-Path $runtimeIdRoot 'evidence') $true
$expectedRuntimeHash = Get-AdminPinnedOfflineHash $runtimePinPath
if ($expectedRuntimeHash -cne 'B3EED2FDA1E949BD5A89CD1638EAFD7CF8BE5069BDA099B100F5D3B0FDADBC75') { Stop-Build 'pin diferente do manifesto recuperado informado pelo operador' }
$runtimeManifest = [IO.Path]::GetFullPath($runtimeManifest)
Assert-HandoffAcl $runtimeManifest $false
Assert-HandoffAcl $runtimeRootFull $true
foreach ($directory in (Get-ChildItem -LiteralPath $runtimeRootFull -Directory -Recurse)) { Assert-HandoffAcl $directory.FullName $true $true }
foreach ($file in (Get-ChildItem -LiteralPath $runtimeRootFull -File -Recurse)) { Assert-HandoffAcl $file.FullName $false $true }
$runtimeManifest = Assert-RuntimeManifest $runtimeRootFull $runtimeManifest $expectedRuntimeHash $PythonExeRelativePath
$pythonExe = Join-Path $runtimeRootFull ($PythonExeRelativePath.Replace('/', '\'))
$pythonVersion = (& $pythonExe --version 2>&1 | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $pythonVersion -notmatch '^Python 3\.12\.14$') { Stop-Build 'interpretador aprovado não reporta Python 3.12.14' }

$workRoot = Join-Path $env:LOCALAPPDATA "IBD-MVP05B-13G2\$RunId"
if (Test-Path -LiteralPath $workRoot) { Stop-Build "área de build já existe: $workRoot" }
$sourceCopy = Join-Path $workRoot 'source'
$artifactCopy = Join-Path $workRoot 'artifacts'
$output = Join-Path $workRoot 'wheel'
$evidence = Join-Path $workRoot 'evidence'
try {
    foreach ($path in @($workRoot,$sourceCopy,$artifactCopy,$output,$evidence,(Join-Path $workRoot 'tmp'))) { [void](New-Item -ItemType Directory -Path $path -ErrorAction Stop) }
    $copyList = @($inventory.files)
    foreach ($entry in $copyList) {
        Assert-RelativePath $entry.path
        $from = Join-Path $sourceRoot ($entry.path.Replace('/', '\'))
        $to = Join-Path $sourceCopy ($entry.path.Replace('/', '\'))
        if ((Get-Hash $from) -cne $entry.sha256.ToUpperInvariant()) { Stop-Build "snapshot administrativo diverge: $($entry.path)" }
        $toDir = Split-Path -Parent $to
        if (-not (Test-Path -LiteralPath $toDir)) { [void](New-Item -ItemType Directory -Path $toDir -Force) }
        Copy-Item -LiteralPath $from -Destination $to
        if ((Get-Hash $to) -cne $entry.sha256.ToUpperInvariant()) { Stop-Build "cópia local diverge: $($entry.path)" }
    }
    Copy-Item -LiteralPath $backendPath -Destination (Join-Path $artifactCopy $ExpectedBackendName)
    Copy-Item -LiteralPath $requirementsPath -Destination (Join-Path $artifactCopy 'build-requirements.txt')
    if ((Get-Hash (Join-Path $artifactCopy $ExpectedBackendName)) -cne $ExpectedBackendSha256) { Stop-Build 'cópia local do backend diverge' }
    $venv = Join-Path $workRoot 'build-venv'
    & $pythonExe -m venv $venv
    if ($LASTEXITCODE -ne 0) { Stop-Build 'venv isolado não foi criado pelo runtime aprovado' }
    $venvPython = Join-Path $venv 'Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) { Stop-Build 'Python do ambiente isolado ausente' }

    $saved = @{}
    foreach ($name in @('PYTHONPATH','PYTHONHOME','PIP_INDEX_URL','PIP_EXTRA_INDEX_URL','PIP_FIND_LINKS','PIP_CONFIG_FILE','PIP_NO_INDEX','UV_OFFLINE','PYTHONNOUSERSITE','TEMP','TMP')) { $saved[$name] = [Environment]::GetEnvironmentVariable($name, 'Process') }
    try {
        Remove-Item Env:PYTHONPATH,Env:PYTHONHOME,Env:PIP_INDEX_URL,Env:PIP_EXTRA_INDEX_URL,Env:PIP_FIND_LINKS -ErrorAction SilentlyContinue
        $env:PIP_CONFIG_FILE = 'NUL'; $env:PIP_NO_INDEX = '1'; $env:UV_OFFLINE = '1'; $env:PYTHONNOUSERSITE = '1'
        $env:TEMP = Join-Path $workRoot 'tmp'; $env:TMP = $env:TEMP
        $requirementsCopy = Join-Path $artifactCopy 'build-requirements.txt'
        & $venvPython -m pip --isolated install --no-index --no-deps --require-hashes --find-links $artifactCopy -r $requirementsCopy
        if ($LASTEXITCODE -ne 0) { Stop-Build 'instalação offline do backend falhou; nenhum fallback online será tentado' }
        $installed = (& $venvPython -m pip --isolated show uv-build 2>&1 | Out-String)
        if ($LASTEXITCODE -ne 0 -or $installed -notmatch '(?m)^Version:\s*0\.12\.10\s*$') { Stop-Build 'backend instalado no venv não é uv_build 0.12.10' }
        Push-Location $sourceCopy
        try {
            & $venvPython -m pip --isolated wheel --no-index --no-deps --no-cache-dir --no-build-isolation --wheel-dir $output $sourceCopy
            if ($LASTEXITCODE -ne 0) { Stop-Build 'pip wheel falhou; não repetir automaticamente' }
        } finally { Pop-Location }
    } finally {
        foreach ($name in $saved.Keys) { [Environment]::SetEnvironmentVariable($name, $saved[$name], 'Process') }
    }

    $wheels = @(Get-ChildItem -LiteralPath $output -File -Filter '*.whl')
    if ($wheels.Count -ne 1 -or $wheels[0].Name -cne 'integracao_bd_dominio-0.1.0-py3-none-any.whl') { Stop-Build 'a saída não contém exatamente o wheel candidato esperado' }
    foreach ($entry in $copyList) { if ((Get-Hash (Join-Path $sourceCopy ($entry.path.Replace('/', '\')))) -cne $entry.sha256.ToUpperInvariant()) { Stop-Build "backend alterou fonte de build: $($entry.path)" } }
    $wheelHash = Get-Hash $wheels[0].FullName
    $result = [ordered]@{ result='BUILT_NOT_APPROVED'; run_id=$RunId; git_head=$inventory.git_head; git_branch=$inventory.git_branch; source_manifest_sha256=$ExpectedManifestSha256; backend_sha256=$ExpectedBackendSha256; python_runtime_manifest_sha256=$expectedRuntimeHash; python_runtime_pin_sha256=(Get-Hash $runtimePinPath); python_version=$pythonVersion; offline_evidence_sha256=(Get-Hash $OfflineIsolationEvidencePath); offline_pin_sha256=$offlinePin; wheel_name=$wheels[0].Name; wheel_sha256=$wheelHash; wheel_size_bytes=$wheels[0].Length; output_path=$wheels[0].FullName; source_file_count=$copyList.Count; built_at_local=(Get-Date).ToString('o') }
    $resultPath = Join-Path $evidence 'build-result.json'
    if (Test-Path -LiteralPath $resultPath) { Stop-Build 'arquivo de evidência já existe; não sobrescrever' }
    $result | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $resultPath -Encoding UTF8
    Write-Output "WHEEL=$($wheels[0].FullName)"
    Write-Output "SHA256=$wheelHash"
    Write-Output 'Resultado técnico do build registrado como NÃO APROVADO para release.'
} catch {
    throw "Build interrompido. Preserve '$workRoot' para reconciliação; não limpe e não repita sob o mesmo RunId. Detalhe: $($_.Exception.Message)"
}
