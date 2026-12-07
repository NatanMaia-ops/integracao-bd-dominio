[CmdletBinding()]
param(
    [string]$RunId = 'mvp05b13g2-20261124-01',
    [string]$OfflineIsolationEvidencePath,
    [string]$ApprovedOfflineEvidenceSha256
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

# Administrative staging only: this script validates and copies bytes. It never
# imports Python, invokes a build backend, or runs project code.
$ExpectedManifestSha256 = '22AA42E9D3D73D2CFB31C1F4688FAFE255C14740446B22B8ED81D59B33F0B01A'
$ExpectedBackendSha256 = 'BF3A726F04C5EFD5BA3C7699F4113FCD98A96226E0ECF35635140AEFBD1B7195'
$ExpectedHead = 'cd0483765d98dc5084e44622d448760d98b082fa'
$ExpectedBranch = 'fix/aud09-sap-odbc-attribute'
$AdminName = 'NATANZINHO\natan'
$BuildName = 'NATANZINHO\ibd-executor-lab'
$BuildSidExpected = 'S-1-5-21-2201511079-841582343-1191620483-1009'
$ManifestSource = 'C:\Projetos\integracao-bd-dominio\docs\homologacao\mvp-05b13g1-source-manifest.json'
$BackendSource = 'C:\Program Files\IBD-MVP05B-13F2-b1bde952138c4409b998750282cd4eb2\artifacts\uv_build-0.12.10-py3-none-win_amd64.whl'
$AdminBundleRoot = "C:\Program Files\IBD-MVP05B-13G2-ADMIN-$RunId"
$HandoffRoot = "C:\Program Files\IBD-MVP05B-13G2-HANDOFF-$RunId"

function Stop-Preparation([string]$Message) { throw "NO-GO: $Message. Nenhum recurso parcial será removido automaticamente." }
function Get-Sid([string]$Name) {
    return ([System.Security.Principal.NTAccount]::new($Name)).Translate([System.Security.Principal.SecurityIdentifier])
}
function Get-Hash([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant() }
function Assert-RelativePath([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path) -or $Path -match '(^|[\\/])\.\.([\\/]|$)' -or
        [IO.Path]::IsPathRooted($Path) -or $Path.Contains(':') -or $Path.Contains('\')) {
        Stop-Preparation "caminho relativo inválido no manifesto: $Path"
    }
}
function New-ProtectedDirectorySecurity([bool]$BuildCanRead) {
    $security = New-Object System.Security.AccessControl.DirectorySecurity
    $security.SetAccessRuleProtection($true, $false)
    $security.SetOwner($script:AdminSid)
    $dirOnly = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit
    $none = [System.Security.AccessControl.PropagationFlags]::None
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:SystemSid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:AdminsSid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')))
    $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:AdminSid, 'FullControl', $dirOnly, $none, $allow)))
    if ($BuildCanRead) { $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:BuildSid, 'ReadAndExecute', $dirOnly, $none, $allow))) }
    return $security
}
function New-ProtectedFileSecurity([bool]$BuildCanRead) {
    $security = New-Object System.Security.AccessControl.FileSecurity
    $security.SetAccessRuleProtection($true, $false)
    $security.SetOwner($script:AdminSid)
    $none = [System.Security.AccessControl.InheritanceFlags]::None
    $prop = [System.Security.AccessControl.PropagationFlags]::None
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:SystemSid, 'FullControl', $none, $prop, $allow)))
    $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:AdminsSid, 'FullControl', $none, $prop, $allow)))
    $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:AdminSid, 'FullControl', $none, $prop, $allow)))
    if ($BuildCanRead) { $security.AddAccessRule((New-Object System.Security.AccessControl.FileSystemAccessRule($script:BuildSid, 'Read', $none, $prop, $allow))) }
    return $security
}
function Assert-ProtectedAcl([string]$Path, [bool]$IsDirectory, [bool]$BuildCanRead) {
    $acl = Get-Acl -LiteralPath $Path
    if (-not $acl.AreAccessRulesProtected) { Stop-Preparation "DACL não protegida em $Path" }
    $owner = $acl.Owner
    try { $ownerSid = (New-Object System.Security.Principal.NTAccount($owner)).Translate([System.Security.Principal.SecurityIdentifier]).Value }
    catch { Stop-Preparation "não foi possível validar proprietário em $Path" }
    if ($ownerSid -ne $script:AdminSid.Value) { Stop-Preparation "proprietário inesperado em $Path" }
    foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
        $sid = $rule.IdentityReference.Value
        $allowedSids = @($script:SystemSid.Value, $script:AdminsSid.Value, $script:AdminSid.Value)
        if ($BuildCanRead) { $allowedSids += $script:BuildSid.Value }
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or $sid -notin $allowedSids) {
            Stop-Preparation "ACE não prevista em $Path"
        }
        if ($sid -eq $script:BuildSid.Value) {
            if (-not $BuildCanRead) { Stop-Preparation "executor recebeu qualquer acesso à árvore administrativa: $Path" }
            $writeMask = [System.Security.AccessControl.FileSystemRights]'Write,Modify,Delete,ChangePermissions,TakeOwnership,FullControl,CreateFiles,CreateDirectories,DeleteSubdirectoriesAndFiles'
            if (($rule.FileSystemRights -band $writeMask) -ne 0) { Stop-Preparation "executor recebeu escrita em $Path" }
            if ($IsDirectory -and ($rule.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::ReadAndExecute) -eq 0) { Stop-Preparation "executor sem leitura/travessia em $Path" }
            if (-not $IsDirectory -and ($rule.FileSystemRights -band [System.Security.AccessControl.FileSystemRights]::Read) -eq 0) { Stop-Preparation "executor sem leitura do artefato $Path" }
        }
    }
}

if ($RunId -notmatch '^mvp05b13g2-[a-zA-Z0-9-]+$') { Stop-Preparation 'RunId fora do formato permitido' }
$current = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
if ($current -ine $AdminName) { Stop-Preparation "identidade atual diferente de $AdminName" }
$principal = New-Object System.Security.Principal.WindowsPrincipal([System.Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) { Stop-Preparation 'sessão administrativa elevada não confirmada' }

try { $script:AdminSid = Get-Sid $AdminName; $script:BuildSid = Get-Sid $BuildName }
catch { Stop-Preparation 'não foi possível resolver as identidades administrativas previstas' }
if ($script:BuildSid.Value -ne $BuildSidExpected) { Stop-Preparation 'SID do executor diverge do SID aprovado' }
$script:SystemSid = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-18')
$script:AdminsSid = New-Object System.Security.Principal.SecurityIdentifier('S-1-5-32-544')

if (-not (Test-Path -LiteralPath $ManifestSource -PathType Leaf)) { Stop-Preparation 'manifesto de fonte ausente' }
if (-not (Test-Path -LiteralPath $BackendSource -PathType Leaf)) { Stop-Preparation 'wheel uv_build não acessível nesta sessão administrativa' }
if ((Get-Hash $ManifestSource) -cne $ExpectedManifestSha256) { Stop-Preparation 'hash do manifesto diverge da referência fornecida' }
if ((Get-Hash $BackendSource) -cne $ExpectedBackendSha256) { Stop-Preparation 'hash do wheel uv_build diverge da referência fornecida' }
$manifest = Get-Content -LiteralPath $ManifestSource -Raw | ConvertFrom-Json
if ($manifest.file_count -ne 43 -or $manifest.files.Count -ne 43 -or $manifest.approval_status -notlike 'NOT_APPROVED*') { Stop-Preparation 'estrutura ou status do manifesto diverge do esperado' }
if ($manifest.git.head -ne $ExpectedHead -or $manifest.git.branch -ne $ExpectedBranch) { Stop-Preparation 'HEAD ou branch diverge do manifesto aprovado para inventário' }

$buildFiles = @($manifest.files)
if ($buildFiles.Count -ne 43) { Stop-Preparation 'o snapshot não contém exatamente os 43 arquivos candidatos do manifesto' }
foreach ($entry in $manifest.files) {
    Assert-RelativePath $entry.path
    if ($entry.sha256 -notmatch '^[A-Fa-f0-9]{64}$') { Stop-Preparation "SHA-256 inválido no manifesto: $($entry.path)" }
    $sourcePath = Join-Path 'C:\Projetos\integracao-bd-dominio' ($entry.path.Replace('/', '\'))
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf) -or (Get-Hash $sourcePath) -cne $entry.sha256.ToUpperInvariant()) { Stop-Preparation "fonte diverge do manifesto: $($entry.path)" }
}

# Parse metadata as data only. Stop if the backend has an unbundled runtime dependency.
Add-Type -AssemblyName System.IO.Compression.FileSystem
$zip = [System.IO.Compression.ZipFile]::OpenRead($BackendSource)
try {
    $metadataEntries = @($zip.Entries | Where-Object { $_.FullName -match '^[^/]+\.dist-info/METADATA$' })
    if ($metadataEntries.Count -ne 1) { Stop-Preparation 'wheel não contém exatamente um METADATA' }
    $reader = New-Object IO.StreamReader($metadataEntries[0].Open(), [Text.Encoding]::UTF8)
    try { $metadataText = $reader.ReadToEnd() } finally { $reader.Dispose() }
    $nameMatch = [regex]::Match($metadataText, '(?im)^Name:\s*([^\r\n]+)')
    $versionMatch = [regex]::Match($metadataText, '(?im)^Version:\s*([^\r\n]+)')
    $requires = [regex]::Matches($metadataText, '(?im)^Requires-Dist:\s*([^\r\n]+)')
    if (-not $nameMatch.Success -or ($nameMatch.Groups[1].Value -replace '[-_.]', '').ToLowerInvariant() -ne 'uvbuild' -or
        -not $versionMatch.Success -or $versionMatch.Groups[1].Value.Trim() -ne '0.12.10') { Stop-Preparation 'metadados de nome/versão do backend divergentes' }
    if ($requires.Count -gt 0) { Stop-Preparation 'uv_build declara dependências; falta bundle/lock offline dessas dependências' }
} finally { $zip.Dispose() }

$parents = @('C:\', 'C:\Program Files')
foreach ($parent in $parents) { if (-not (Test-Path -LiteralPath $parent -PathType Container)) { Stop-Preparation "ancestral indisponível: $parent" } }
$trustedParentWriters = @('S-1-5-18','S-1-5-32-544',(Get-Sid 'NT SERVICE\TrustedInstaller').Value)
$writeMask = [System.Security.AccessControl.FileSystemRights]'Write,Modify,Delete,ChangePermissions,TakeOwnership,FullControl,CreateFiles,CreateDirectories,DeleteSubdirectoriesAndFiles'
foreach ($parent in $parents) {
    foreach ($rule in (Get-Acl -LiteralPath $parent).GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
        $inheritOnly = (($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0)
        if (-not $inheritOnly -and $rule.AccessControlType -eq [System.Security.AccessControl.AccessControlType]::Allow -and ($rule.FileSystemRights -band $writeMask) -ne 0 -and $rule.IdentityReference.Value -notin $trustedParentWriters) { Stop-Preparation "ancestral concede escrita a principal não administrativo: $parent" }
    }
}
if (Test-Path -LiteralPath $AdminBundleRoot) { Stop-Preparation "bundle administrativo já existe: $AdminBundleRoot" }
if (Test-Path -LiteralPath $HandoffRoot) { Stop-Preparation "handoff já existe: $HandoffRoot" }
if ([string]::IsNullOrWhiteSpace($OfflineIsolationEvidencePath) -xor [string]::IsNullOrWhiteSpace($ApprovedOfflineEvidenceSha256)) { Stop-Preparation 'informe conjuntamente a evidência de egress e seu SHA-256 aprovado, ou deixe ambos ausentes' }
if (-not [string]::IsNullOrWhiteSpace($OfflineIsolationEvidencePath)) {
    if ($ApprovedOfflineEvidenceSha256 -notmatch '^[A-Fa-f0-9]{64}$' -or -not (Test-Path -LiteralPath $OfflineIsolationEvidencePath -PathType Leaf)) { Stop-Preparation 'evidência ou pin independente de egress inválido' }
    if ((Get-Hash $OfflineIsolationEvidencePath) -cne $ApprovedOfflineEvidenceSha256.ToUpperInvariant()) { Stop-Preparation 'hash da evidência de egress diverge do pin aprovado' }
}

try {
    $rootSecurity = New-ProtectedDirectorySecurity $false
    [void][System.IO.Directory]::CreateDirectory($AdminBundleRoot, $rootSecurity)
    foreach ($relative in @('source', 'evidence', 'artifacts')) {
        $path = Join-Path $AdminBundleRoot $relative
        [void][System.IO.Directory]::CreateDirectory($path, (New-ProtectedDirectorySecurity $false))
    }
    foreach ($entry in $buildFiles) {
        $relative = $entry.path
        $destination = Join-Path (Join-Path $AdminBundleRoot 'source') ($relative.Replace('/', '\'))
        $destinationDirectory = Split-Path -Parent $destination
        if (-not (Test-Path -LiteralPath $destinationDirectory)) {
            $relativeDirectory = $destinationDirectory.Substring((Join-Path $AdminBundleRoot 'source').Length).TrimStart('\')
            $cursor = Join-Path $AdminBundleRoot 'source'
            foreach ($part in ($relativeDirectory -split '\\')) {
                if ($part) { $cursor = Join-Path $cursor $part; if (-not (Test-Path -LiteralPath $cursor)) { [void][IO.Directory]::CreateDirectory($cursor, (New-ProtectedDirectorySecurity $false)) } }
            }
        }
        $sourcePath = Join-Path 'C:\Projetos\integracao-bd-dominio' ($relative.Replace('/', '\'))
        Copy-Item -LiteralPath $sourcePath -Destination $destination
        Set-Acl -LiteralPath $destination -AclObject (New-ProtectedFileSecurity $false)
        if ((Get-Hash $sourcePath) -cne $entry.sha256.ToUpperInvariant() -or (Get-Hash $destination) -cne $entry.sha256.ToUpperInvariant()) { Stop-Preparation "hash divergiu após cópia: $relative" }
    }
    $manifestCopy = Join-Path $AdminBundleRoot 'evidence/source-manifest.json'
    Copy-Item -LiteralPath $ManifestSource -Destination $manifestCopy
    Set-Acl -LiteralPath $manifestCopy -AclObject (New-ProtectedFileSecurity $false)
    if ((Get-Hash $manifestCopy) -cne $ExpectedManifestSha256) { Stop-Preparation 'hash do manifesto copiado divergiu' }
    $backendCopy = Join-Path $AdminBundleRoot 'artifacts/uv_build-0.12.10-py3-none-win_amd64.whl'
    Copy-Item -LiteralPath $BackendSource -Destination $backendCopy
    Set-Acl -LiteralPath $backendCopy -AclObject (New-ProtectedFileSecurity $false)
    if ((Get-Hash $backendCopy) -cne $ExpectedBackendSha256) { Stop-Preparation 'hash do backend copiado divergiu' }
    $requirements = "uv-build==0.12.10 --hash=sha256:$($ExpectedBackendSha256.ToLowerInvariant())`r`n"
    $requirementsPath = Join-Path $AdminBundleRoot 'artifacts/build-requirements.txt'
    Set-Content -LiteralPath $requirementsPath -Value $requirements -Encoding ASCII
    Set-Acl -LiteralPath $requirementsPath -AclObject (New-ProtectedFileSecurity $false)
    $included = @($buildFiles | ForEach-Object { [pscustomobject]@{ path=$_.path; role=$_.role; git_status=$_.git_status; sha256=$_.sha256.ToUpperInvariant(); size_bytes=$_.size_bytes } })
    $inventory = [ordered]@{ run_id=$RunId; approval='NOT_APPROVED'; source_manifest_sha256=$ExpectedManifestSha256; backend_sha256=$ExpectedBackendSha256; git_head=$manifest.git.head; git_branch=$manifest.git.branch; included_file_count=$included.Count; modified_included=@($included | Where-Object git_status -eq 'M' | ForEach-Object path); untracked_included=@($included | Where-Object git_status -eq '??' | ForEach-Object path); files=$included }
    $inventoryPath = Join-Path $AdminBundleRoot 'evidence/snapshot-inventory.json'
    $inventory | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $inventoryPath -Encoding UTF8
    Set-Acl -LiteralPath $inventoryPath -AclObject (New-ProtectedFileSecurity $false)
    if (-not [string]::IsNullOrWhiteSpace($OfflineIsolationEvidencePath)) {
        $evidenceCopy = Join-Path $AdminBundleRoot 'evidence/offline-isolation.json'
        Copy-Item -LiteralPath $OfflineIsolationEvidencePath -Destination $evidenceCopy
        Set-Acl -LiteralPath $evidenceCopy -AclObject (New-ProtectedFileSecurity $false)
        $pinPath = Join-Path $AdminBundleRoot 'evidence/offline-isolation.sha256'
        Set-Content -LiteralPath $pinPath -Value $ApprovedOfflineEvidenceSha256.ToUpperInvariant() -Encoding ASCII
        Set-Acl -LiteralPath $pinPath -AclObject (New-ProtectedFileSecurity $false)
        if ((Get-Hash $evidenceCopy) -cne $ApprovedOfflineEvidenceSha256.ToUpperInvariant()) { Stop-Preparation 'cópia da evidência de egress divergiu do pin' }
    }

    # The executor receives a separate read-only handoff copy; it gets no ACE on AdminBundleRoot.
    [void][IO.Directory]::CreateDirectory($HandoffRoot, (New-ProtectedDirectorySecurity $true))
    foreach ($relative in @('source','evidence','artifacts')) { [void][IO.Directory]::CreateDirectory((Join-Path $HandoffRoot $relative), (New-ProtectedDirectorySecurity $true)) }
    foreach ($file in (Get-ChildItem -LiteralPath $AdminBundleRoot -File -Recurse)) {
        $relative = $file.FullName.Substring($AdminBundleRoot.Length + 1)
        $destination = Join-Path $HandoffRoot $relative
        $destinationDirectory = Split-Path -Parent $destination
        if (-not (Test-Path -LiteralPath $destinationDirectory)) {
            $relativeDirectory = $destinationDirectory.Substring($HandoffRoot.Length).TrimStart('\')
            $cursor = $HandoffRoot
            foreach ($part in ($relativeDirectory -split '\\')) { if ($part) { $cursor = Join-Path $cursor $part; if (-not (Test-Path -LiteralPath $cursor)) { [void][IO.Directory]::CreateDirectory($cursor, (New-ProtectedDirectorySecurity $true)) } } }
        }
        Copy-Item -LiteralPath $file.FullName -Destination $destination
        Set-Acl -LiteralPath $destination -AclObject (New-ProtectedFileSecurity $true)
        if ((Get-Hash $destination) -cne (Get-Hash $file.FullName)) { Stop-Preparation "hash do handoff divergiu: $relative" }
    }
    Get-ChildItem -LiteralPath $AdminBundleRoot -File -Recurse | ForEach-Object { Assert-ProtectedAcl $_.FullName $false $false }
    Get-ChildItem -LiteralPath $AdminBundleRoot -Directory -Recurse | ForEach-Object { Assert-ProtectedAcl $_.FullName $true $false }
    Assert-ProtectedAcl $AdminBundleRoot $true $false
    Get-ChildItem -LiteralPath $HandoffRoot -File -Recurse | ForEach-Object { Assert-ProtectedAcl $_.FullName $false $true }
    Get-ChildItem -LiteralPath $HandoffRoot -Directory -Recurse | ForEach-Object { Assert-ProtectedAcl $_.FullName $true $true }
    Assert-ProtectedAcl $HandoffRoot $true $true
    Write-Output "ADMIN_BUNDLE=$AdminBundleRoot"
    Write-Output "READ_ONLY_HANDOFF=$HandoffRoot"
    Write-Output "FILES_COPIED=$($included.Count); MODIFIED=$(@($inventory.modified_included).Count); UNTRACKED=$(@($inventory.untracked_included).Count)"
    Write-Output 'Executor tem leitura apenas no handoff; nenhum ACE do executor existe na árvore administrativa. Nenhum build foi executado.'
} catch {
    throw "Falha durante staging. Preserve e reconcilie os recursos parciais '$AdminBundleRoot' e '$HandoffRoot'; não os reutilize nem remova automaticamente. Detalhe: $($_.Exception.Message)"
}
