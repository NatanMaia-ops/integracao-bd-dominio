[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$BundleRoot,
    [Parameter(Mandatory=$true)][string]$BuildRoot,
    [string]$RunId = 'mvp05b13g2-build-20261124-01'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$ExpectedManifestSha256 = '22AA42E9D3D73D2CFB31C1F4688FAFE255C14740446B22B8ED81D59B33F0B01A'
$ExpectedBackendSha256 = 'BF3A726F04C5EFD5BA3C7699F4113FCD98A96226E0ECF35635140AEFBD1B7195'
$ExpectedWheelName = 'integracao_bd_dominio-0.1.0-py3-none-any.whl'

function Stop-Validation([string]$Message) { throw "FAIL/INCONCLUSIVE: $Message. Preserve all artifacts; no cleanup or rebuild is performed." }
function Get-Hash([string]$Path) { return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant() }
function Read-ZipEntryBytes([System.IO.Compression.ZipArchiveEntry]$Entry) {
    $inputStream = $Entry.Open()
    $memory = New-Object IO.MemoryStream
    try { $inputStream.CopyTo($memory); return ,$memory.ToArray() } finally { $memory.Dispose(); $inputStream.Dispose() }
}
function Read-ZipEntryText([System.IO.Compression.ZipArchiveEntry]$Entry) {
    $bytes = Read-ZipEntryBytes $Entry
    return [Text.Encoding]::UTF8.GetString($bytes)
}

$identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
if ($identity.Name -ine 'NATANZINHO\ibd-executor-lab' -or $identity.User.Value -ne 'S-1-5-21-2201511079-841582343-1191620483-1009') { Stop-Validation 'execute apenas como ibd-executor-lab' }
$principal = New-Object System.Security.Principal.WindowsPrincipal($identity)
if ($principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) { Stop-Validation 'validação deve ocorrer sem token elevado' }

$bundle = [IO.Path]::GetFullPath($BundleRoot)
if ($bundle -notmatch '^C:\\Program Files\\IBD-MVP05B-13G2-HANDOFF-[^\\]+$') { Stop-Validation 'BundleRoot precisa ser o handoff separado, não a árvore administrativa original' }
$work = [IO.Path]::GetFullPath($BuildRoot)
$inventoryPath = Join-Path $bundle 'evidence/snapshot-inventory.json'
$sourceManifestPath = Join-Path $bundle 'evidence/source-manifest.json'
$buildResultPath = Join-Path $work 'evidence/build-result.json'
$wheelDirectory = Join-Path $work 'wheel'
$reportPath = Join-Path $work 'evidence/validation-result.json'
foreach ($path in @($inventoryPath,$sourceManifestPath,$buildResultPath,$wheelDirectory)) { if (-not (Test-Path -LiteralPath $path)) { Stop-Validation "entrada ausente: $path" } }
if (Test-Path -LiteralPath $reportPath) { Stop-Validation 'relatório de validação já existe; não sobrescrever' }
if ((Get-Hash $sourceManifestPath) -cne $ExpectedManifestSha256) { Stop-Validation 'hash do manifesto de fonte diverge' }
$sourceManifest = Get-Content -LiteralPath $sourceManifestPath -Raw | ConvertFrom-Json
$inventory = Get-Content -LiteralPath $inventoryPath -Raw | ConvertFrom-Json
$buildResult = Get-Content -LiteralPath $buildResultPath -Raw | ConvertFrom-Json
if ($inventory.approval -ne 'NOT_APPROVED' -or $inventory.source_manifest_sha256 -ne $ExpectedManifestSha256 -or $inventory.backend_sha256 -ne $ExpectedBackendSha256) { Stop-Validation 'inventário administrativo não confere' }
$expectedBuildFiles = @($sourceManifest.files)
if ($sourceManifest.file_count -ne 43 -or $expectedBuildFiles.Count -ne 43 -or $inventory.files.Count -ne $expectedBuildFiles.Count) { Stop-Validation 'snapshot não preserva os 43 arquivos do manifesto' }
foreach ($entry in $expectedBuildFiles) {
    $included = @($inventory.files | Where-Object path -ceq $entry.path)
    if ($included.Count -ne 1 -or $included[0].sha256 -cne $entry.sha256 -or $included[0].role -cne $entry.role -or $included[0].git_status -cne $entry.git_status -or $included[0].size_bytes -ne $entry.size_bytes) { Stop-Validation "inventário diverge do manifesto: $($entry.path)" }
}
if ($buildResult.result -ne 'BUILT_NOT_APPROVED' -or $buildResult.source_manifest_sha256 -ne $ExpectedManifestSha256 -or $buildResult.backend_sha256 -ne $ExpectedBackendSha256 -or $buildResult.run_id -ne $RunId) { Stop-Validation 'registro do build não corresponde à rodada' }

$wheelFiles = @(Get-ChildItem -LiteralPath $wheelDirectory -File -Filter '*.whl')
if ($wheelFiles.Count -ne 1 -or $wheelFiles[0].Name -cne $ExpectedWheelName) { Stop-Validation 'não há exatamente um wheel candidato com nome esperado' }
$wheel = $wheelFiles[0]
$wheelHash = Get-Hash $wheel.FullName
if ($wheelHash -cne $buildResult.wheel_sha256.ToUpperInvariant()) { Stop-Validation 'SHA-256 do wheel diverge do registro do build' }

$expectedSource = @{}
foreach ($entry in $inventory.files) {
    $sourcePath = Join-Path (Join-Path $work 'source') ($entry.path.Replace('/', '\'))
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf) -or (Get-Hash $sourcePath) -cne $entry.sha256.ToUpperInvariant()) { Stop-Validation "fonte de comparação ausente ou alterada: $($entry.path)" }
    if ($entry.role -eq 'package-source-candidate') { $expectedSource[$entry.path.Substring('src/'.Length)] = $entry }
}

Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = [System.IO.Compression.ZipFile]::OpenRead($wheel.FullName)
try {
    $names = @($archive.Entries | ForEach-Object FullName)
    if ($names.Count -ne (@($names | Select-Object -Unique)).Count) { Stop-Validation 'wheel contém caminhos duplicados' }
    foreach ($name in $names) { if ($name.StartsWith('/') -or $name.Contains('\') -or $name -match '(^|/)\.\.(/|$)' -or $name -match '^[A-Za-z]:') { Stop-Validation 'wheel contém caminho absoluto ou traversal' } }
    $metadataEntries = @($archive.Entries | Where-Object { $_.FullName -match '^integracao_bd_dominio-0\.1\.0\.dist-info/METADATA$' })
    $wheelMetadataEntries = @($archive.Entries | Where-Object { $_.FullName -match '^integracao_bd_dominio-0\.1\.0\.dist-info/WHEEL$' })
    $recordEntries = @($archive.Entries | Where-Object { $_.FullName -match '^integracao_bd_dominio-0\.1\.0\.dist-info/RECORD$' })
    if ($metadataEntries.Count -ne 1 -or $wheelMetadataEntries.Count -ne 1 -or $recordEntries.Count -ne 1) { Stop-Validation 'METADATA/WHEEL/RECORD ausente ou duplicado' }
    $metadata = Read-ZipEntryText $metadataEntries[0]
    if ($metadata -notmatch '(?im)^Name:\s*integracao-bd-dominio\s*$' -or $metadata -notmatch '(?im)^Version:\s*0\.1\.0\s*$') { Stop-Validation 'Name/Version do wheel diverge' }
    if ((Read-ZipEntryText $wheelMetadataEntries[0]) -notmatch '(?m)^Tag:\s*py3-none-any\s*$') { Stop-Validation 'tag do wheel diverge' }

    $packageEntries = @($archive.Entries | Where-Object { $_.FullName.StartsWith('integracao_bd_dominio/') -and -not $_.FullName.EndsWith('/') })
    if ($packageEntries.Count -ne $expectedSource.Count) { Stop-Validation 'quantidade de arquivos de pacote diverge da fonte candidata' }
    foreach ($entry in $packageEntries) {
        if (-not $expectedSource.ContainsKey($entry.FullName)) { Stop-Validation "arquivo adicional no pacote: $($entry.FullName)" }
        $bytes = Read-ZipEntryBytes $entry
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try { $digest = $algorithm.ComputeHash($bytes) } finally { $algorithm.Dispose() }
        $actualHex = ([BitConverter]::ToString($digest)).Replace('-', '')
        $source = $expectedSource[$entry.FullName]
        if ($actualHex -cne $source.sha256.ToUpperInvariant() -or $bytes.Length -ne [int64]$source.size_bytes) { Stop-Validation "conteúdo empacotado diverge da fonte: $($entry.FullName)" }
    }
    foreach ($path in $expectedSource.Keys) { if ($names -notcontains $path) { Stop-Validation "arquivo da fonte ausente do wheel: $path" } }

    $recordText = Read-ZipEntryText $recordEntries[0]
    $lines = @($recordText -split "`r?`n" | Where-Object { $_ -ne '' })
    if ($lines.Count -lt 2 -or $lines[0] -cne 'path,hash,size') { Stop-Validation 'formato RECORD inesperado' }
    $record = @{}
    foreach ($line in ($lines | Select-Object -Skip 1)) {
        if ($line.Contains('"')) { Stop-Validation 'RECORD com quoting não previsto; validação automática inconclusiva' }
        $parts = $line.Split(',')
        if ($parts.Count -ne 3 -or $record.ContainsKey($parts[0])) { Stop-Validation 'linha RECORD malformada ou duplicada' }
        $record[$parts[0]] = [pscustomobject]@{ hash=$parts[1]; size=$parts[2] }
    }
    if ($record.Count -ne $archive.Entries.Count) { Stop-Validation 'RECORD não enumera exatamente as entradas do ZIP' }
    foreach ($entry in $archive.Entries) {
        if (-not $record.ContainsKey($entry.FullName)) { Stop-Validation "entrada sem RECORD: $($entry.FullName)" }
        $row = $record[$entry.FullName]
        if ($entry.FullName -match '\.dist-info/RECORD$') { if ($row.hash -ne '' -or $row.size -ne '') { Stop-Validation 'RECORD deve deixar sua própria hash/tamanho vazios' }; continue }
        $recordHashMatch = [regex]::Match($row.hash, '^sha256=([A-Za-z0-9_-]+)$')
        if (-not $recordHashMatch.Success -or $row.size -notmatch '^\d+$') { Stop-Validation "hash/tamanho RECORD inválidos: $($entry.FullName)" }
        $bytes = Read-ZipEntryBytes $entry
        $algorithm = [Security.Cryptography.SHA256]::Create()
        try { $digest = $algorithm.ComputeHash($bytes) } finally { $algorithm.Dispose() }
        $encoded = [Convert]::ToBase64String($digest).TrimEnd('=').Replace('+','-').Replace('/','_')
        if ($encoded -cne $recordHashMatch.Groups[1].Value -or $bytes.Length -ne [int64]$row.size) { Stop-Validation "RECORD diverge da entrada: $($entry.FullName)" }
    }
} finally { $archive.Dispose() }

$result = [ordered]@{ result='PASS_TECHNICAL_NOT_RELEASE_APPROVAL'; run_id=$RunId; git_head=$inventory.git_head; git_branch=$inventory.git_branch; wheel_name=$wheel.Name; wheel_sha256=$wheelHash; wheel_size_bytes=$wheel.Length; package_files=$expectedSource.Count; record_entries=$record.Count; source_manifest_sha256=$ExpectedManifestSha256; backend_sha256=$ExpectedBackendSha256; validated_at_local=(Get-Date).ToString('o'); limitations=@('Static archive comparison only; this does not approve provenance or release.', 'No tests or runtime execution performed by this validator.') }
$result | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $reportPath -Encoding UTF8
Write-Output "PASS_TECHNICAL_NOT_RELEASE_APPROVAL=$($wheel.FullName)"
Write-Output "SHA256=$wheelHash"
Write-Output "EVIDENCE=$reportPath"
