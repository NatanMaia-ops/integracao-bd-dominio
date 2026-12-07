#requires -Version 5.1
[CmdletBinding()]
param([string]$RunId = ([guid]::NewGuid().ToString('N')))

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
$stage = $null

$AdminName = 'NATANZINHO\natan'
$ExecutorName = 'NATANZINHO\ibd-executor-lab'
$ExecutorSidExpected = 'S-1-5-21-2201511079-841582343-1191620483-1009'
$SystemSid = 'S-1-5-18'
$AdminsSid = 'S-1-5-32-544'
$SourceRoot = 'C:\Program Files\IBD-MVP05B-13H2-f64995d47fd24de3820bcbd75db91e79'
$SourceRuntime = Join-Path $SourceRoot 'runtime'
$SourceManifest = Join-Path $SourceRoot 'runtime-manifest.json'
$SourcePin = Join-Path $SourceRoot 'runtime-manifest.sha256'
$ExpectedSourceManifestSha256 = '5D2BB29A4E43A0667F6352E600672BDBD64828C839B41BC65955DB7FFE444F4A'
$ExpectedArchiveSha256 = 'E90C1B6419DA3BD812DD73BB3DE40287A21ABF153438147639EC5E20375EA93F'
$HandoffParent = 'C:\IBDH'

function Stop-Run([string]$Message) { throw $Message }
function Get-Hash([string]$Path) { (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToUpperInvariant() }
function Get-AccountSid([string]$Name) {
    ([System.Security.Principal.NTAccount]::new($Name)).Translate(
        [System.Security.Principal.SecurityIdentifier]
    ).Value
}
function New-DirectoryAcl([string]$AdminSid, [string]$ExecutorSid) {
    $acl = New-Object System.Security.AccessControl.DirectorySecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner([System.Security.Principal.SecurityIdentifier]::new($AdminSid))
    $both = [System.Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [System.Security.AccessControl.InheritanceFlags]::ObjectInherit
    $none = [System.Security.AccessControl.PropagationFlags]::None
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    foreach ($sid in @($SystemSid, $AdminsSid, $AdminSid)) {
        [void]$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new($sid), [System.Security.AccessControl.FileSystemRights]::FullControl, $both, $none, $allow))
    }
    [void]$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new($ExecutorSid), [System.Security.AccessControl.FileSystemRights]::ReadAndExecute, $both, $none, $allow))
    $acl
}
function New-FileAcl([string]$AdminSid, [string]$ExecutorSid) {
    $acl = New-Object System.Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner([System.Security.Principal.SecurityIdentifier]::new($AdminSid))
    $none = [System.Security.AccessControl.InheritanceFlags]::None
    $prop = [System.Security.AccessControl.PropagationFlags]::None
    $allow = [System.Security.AccessControl.AccessControlType]::Allow
    foreach ($sid in @($SystemSid, $AdminsSid, $AdminSid)) {
        [void]$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new($sid), [System.Security.AccessControl.FileSystemRights]::FullControl, $none, $prop, $allow))
    }
    [void]$acl.AddAccessRule([System.Security.AccessControl.FileSystemAccessRule]::new([System.Security.Principal.SecurityIdentifier]::new($ExecutorSid), [System.Security.AccessControl.FileSystemRights]::Read, $none, $prop, $allow))
    $acl
}
function Assert-SourceAcl([string]$Path, [string]$AdminSid, [bool]$Root) {
    $acl = Get-Acl -LiteralPath $Path
    $owner = $acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value
    $allowedOwners = if ($Root) { @($AdminSid) } else { @($AdminSid, $AdminsSid) }
    if ($owner -notin $allowedOwners) { Stop-Run "Proprietario inesperado no staging: $Path" }
    if ($Root -and -not $acl.AreAccessRulesProtected) { Stop-Run 'DACL da raiz administrativa nao esta protegida.' }
    if (-not $Root -and $acl.AreAccessRulesProtected) { Stop-Run "DACL filha inesperadamente protegida: $Path" }
    # Staging 13H.2 confirmado: somente SYSTEM e conta administrativa,
    # ambas com FullControl; filhos herdam as ACEs da raiz protegida.
    $allowed = @($SystemSid, $AdminSid)
    $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
    if ($rules.Count -ne 2) { Stop-Run "Quantidade inesperada de ACEs no staging: $Path" }
    $seen = @{}
    foreach ($rule in $rules) {
        $sid = $rule.IdentityReference.Value
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or
            $sid -notin $allowed -or $seen.ContainsKey($sid) -or
            $rule.FileSystemRights -ne [System.Security.AccessControl.FileSystemRights]::FullControl -or
            ($Root -and $rule.IsInherited) -or
            (-not $Root -and -not $rule.IsInherited)) {
            Stop-Run "ACE nao autorizada no staging: $Path"
        }
        $seen[$sid] = $true
    }
}
function Assert-HandoffAcl([string]$Path, [bool]$IsDirectory, [string]$AdminSid, [string]$ExecutorSid, [bool]$Inherited = $false) {
    $acl = Get-Acl -LiteralPath $Path
    if ($acl.AreAccessRulesProtected -eq $Inherited) { Stop-Run "Protecao de DACL inesperada: $Path" }
    $allowedOwners = if ($Inherited) { @($AdminSid, $AdminsSid) } else { @($AdminSid) }
    if ($acl.GetOwner([System.Security.Principal.SecurityIdentifier]).Value -notin $allowedOwners) { Stop-Run "Proprietario inesperado no handoff: $Path" }
    $rules = @($acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier]))
    if ($rules.Count -ne 4) { Stop-Run "Quantidade inesperada de ACEs no handoff: $Path" }
    foreach ($rule in $rules) {
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow -or ($rule.IsInherited -ne $Inherited)) { Stop-Run "Heranca de ACE inesperada no handoff: $Path" }
        $sid = $rule.IdentityReference.Value
        if (@($SystemSid, $AdminsSid, $AdminSid, $ExecutorSid) -notcontains $sid) { Stop-Run "Principal não permitido no handoff: $Path" }
        if ($sid -eq $ExecutorSid) {
            # O Windows pode acrescentar Synchronize a direitos de leitura.
            # Aceitar somente o conjunto esperado, sem direitos de escrita.
            $baseRights = if ($IsDirectory -or $Inherited) {
                [System.Security.AccessControl.FileSystemRights]::ReadAndExecute
            } else {
                [System.Security.AccessControl.FileSystemRights]::Read
            }
            $expected = $baseRights -bor [System.Security.AccessControl.FileSystemRights]::Synchronize
            if ($rule.FileSystemRights -ne $expected) { Stop-Run "Direito de escrita ou direito inesperado do executor: $Path" }
        } elseif ($rule.FileSystemRights -ne [System.Security.AccessControl.FileSystemRights]::FullControl) {
            Stop-Run "Direito administrativo inesperado: $Path"
        }
    }
}
function Assert-SafeAncestor([string]$Path, [string[]]$TrustedSids) {
    $item = Get-Item -LiteralPath $Path -Force
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Stop-Run "Reparse point no ancestral: $Path" }
    $acl = Get-Acl -LiteralPath $Path
    $danger = [System.Security.AccessControl.FileSystemRights]::WriteData -bor [System.Security.AccessControl.FileSystemRights]::AppendData -bor [System.Security.AccessControl.FileSystemRights]::WriteAttributes -bor [System.Security.AccessControl.FileSystemRights]::WriteExtendedAttributes -bor [System.Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor [System.Security.AccessControl.FileSystemRights]::Delete -bor [System.Security.AccessControl.FileSystemRights]::ChangePermissions -bor [System.Security.AccessControl.FileSystemRights]::TakeOwnership
    foreach ($rule in $acl.GetAccessRules($true, $true, [System.Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne [System.Security.AccessControl.AccessControlType]::Allow) { continue }
        if (($rule.PropagationFlags -band [System.Security.AccessControl.PropagationFlags]::InheritOnly) -ne 0) { continue }
        if ($TrustedSids -contains $rule.IdentityReference.Value) { continue }
        # Excecao restrita ao C:\ ja observada: Authenticated Users pode criar
        # subdiretorios no proprio volume (AppendData), sem heranca.
        # Nenhuma excecao e aplicada a C:\Program Files nem aos filhos.
        if ($Path.TrimEnd('\') -ieq 'C:' -and
            $rule.IdentityReference.Value -eq 'S-1-5-11' -and
            $rule.FileSystemRights -eq [System.Security.AccessControl.FileSystemRights]::AppendData -and
            $rule.InheritanceFlags -eq [System.Security.AccessControl.InheritanceFlags]::None -and
            $rule.PropagationFlags -eq [System.Security.AccessControl.PropagationFlags]::None) {
            continue
        }
        if (($rule.FileSystemRights -band $danger) -ne 0) { Stop-Run "Direito de escrita/controle nao confiavel no ancestral: $Path" }
    }
}
function Assert-Relative([string]$Relative) {
    if ([string]::IsNullOrWhiteSpace($Relative) -or $Relative.Contains('\') -or $Relative.Contains(':') -or [IO.Path]::IsPathRooted($Relative)) { Stop-Run "Caminho relativo inválido: $Relative" }
    foreach ($part in $Relative.Split('/')) {
        if ($part -in @('', '.', '..') -or $part.EndsWith('.') -or $part.EndsWith(' ') -or $part -match '[<>:"|?*\x00-\x1F]' -or $part -match '^(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?$') { Stop-Run "Componente de caminho inválido: $Relative" }
    }
}
function Get-Tree([string]$Root) {
    $files = New-Object 'System.Collections.Generic.List[object]'
    $dirs = New-Object 'System.Collections.Generic.List[string]'
    $stack = New-Object 'System.Collections.Generic.Stack[string]'
    $stack.Push($Root)
    while ($stack.Count -gt 0) {
        $current = $stack.Pop()
        foreach ($item in @(Get-ChildItem -LiteralPath $current -Force)) {
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Stop-Run "Reparse point encontrado: $($item.FullName)" }
            $relative = $item.FullName.Substring($Root.TrimEnd('\').Length + 1).Replace('\', '/')
            if ($item.PSIsContainer) {
                $dirs.Add($relative)
                $stack.Push($item.FullName)
            } else {
                $files.Add([pscustomobject]@{ Path = $relative; FullName = $item.FullName; Length = $item.Length })
            }
        }
    }
    @{ Files = @($files.ToArray()); Directories = @($dirs.ToArray()) }
}

try {
    if ($RunId -notmatch '^[A-Fa-f0-9]{32}$') { Stop-Run 'RunId deve ser GUID sem separadores.' }
    $identity = [System.Security.Principal.WindowsIdentity]::GetCurrent()
    if ($identity.Name -ine $AdminName) { Stop-Run "Execute somente como $AdminName." }
    $principal = [System.Security.Principal.WindowsPrincipal]::new($identity)
    if (-not $principal.IsInRole([System.Security.Principal.WindowsBuiltInRole]::Administrator)) { Stop-Run 'Sessão não elevada.' }
    $adminSid = $identity.User.Value
    $executorSid = Get-AccountSid $ExecutorName
    if ($executorSid -ne $ExecutorSidExpected) { Stop-Run 'SID do executor diverge da referência aprovada.' }

    foreach ($path in @($SourceRoot, $SourceRuntime, $SourceManifest, $SourcePin)) {
        $item = Get-Item -LiteralPath $path -Force
        if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Stop-Run "Origem contém reparse point: $path" }
        Assert-SourceAcl $path $adminSid ($path -eq $SourceRoot)
    }
    if ((Get-Hash $SourceManifest) -cne $ExpectedSourceManifestSha256) { Stop-Run 'Hash do manifesto administrativo diverge.' }
    $pinText = (Get-Content -LiteralPath $SourcePin -Raw).Trim()
    $pinMatch = [regex]::Match($pinText, '^([A-Fa-f0-9]{64})(?:\s+runtime-manifest\.json)?$')
    if (-not $pinMatch.Success -or $pinMatch.Groups[1].Value.ToUpperInvariant() -cne $ExpectedSourceManifestSha256) { Stop-Run 'Pin administrativo ausente ou divergente.' }

    $sourceManifest = Get-Content -LiteralPath $SourceManifest -Raw | ConvertFrom-Json
    if ($sourceManifest.runtime -cne 'CPython 3.12.14, Windows x86-64, install_only, build 20260901' -or ([string]$sourceManifest.source_archive_sha256).ToUpperInvariant() -cne $ExpectedArchiveSha256) { Stop-Run 'Identidade da distribuição diverge do manifesto esperado.' }
    $sourceFiles = @($sourceManifest.files)
    if ($sourceFiles.Count -ne 3378) { Stop-Run 'Manifesto sem arquivos.' }
    $sourceTree = Get-Tree $SourceRuntime
    if ($sourceTree.Files.Count -ne $sourceFiles.Count) { Stop-Run 'Contagem da origem diverge do manifesto.' }

    $sourceByPath = @{}
    foreach ($entry in $sourceFiles) {
        Assert-Relative $entry.path
        $key = $entry.path.ToUpperInvariant()
        if ($sourceByPath.ContainsKey($key) -or $entry.sha256 -notmatch '^[A-Fa-f0-9]{64}$') { Stop-Run 'Entrada duplicada ou SHA inválido no manifesto.' }
        $path = Join-Path $SourceRuntime ($entry.path.Replace('/', '\'))
        $file = Get-Item -LiteralPath $path -Force
        if ($file.PSIsContainer -or ($file.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { Stop-Run "Arquivo ausente ou reparse: $($entry.path)" }
        if ($file.Length -ne [int64]$entry.size -or (Get-Hash $path) -cne $entry.sha256.ToUpperInvariant()) { Stop-Run "Tamanho/hash diverge: $($entry.path)" }
        $sourceByPath[$key] = $entry
    }
    foreach ($file in $sourceTree.Files) {
        if (-not $sourceByPath.ContainsKey($file.Path.ToUpperInvariant())) { Stop-Run "Arquivo extra na origem: $($file.Path)" }
    }

    # O TAR contem tambem python/Lib/venv/scripts/nt/python.exe (template de venv).
    # Somente o executavel na raiz da distribuicao e o runtime principal sao aceitos.
    $pythonEntries = @($sourceFiles | Where-Object { $_.path -ceq 'python/python.exe' })
    $dllEntries = @($sourceFiles | Where-Object { $_.path -ceq 'python/python312.dll' })
    $licenseEntries = @($sourceFiles | Where-Object {
        [IO.Path]::GetFileName(($_.path -replace '/', '\')) -match '^(?i:LICENSE|COPYING|NOTICE)(\.|$)'
    })
    if ($pythonEntries.Count -ne 1 -or $dllEntries.Count -ne 1 -or $licenseEntries.Count -lt 1) {
        Stop-Run 'Executavel principal, python312.dll ou avisos de licenca ausentes.'
    }
    $pythonRelative = 'python/python.exe'

    $trusted = @($adminSid, $SystemSid, $AdminsSid, 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    foreach ($ancestor in @('C:\', 'C:\Program Files')) { Assert-SafeAncestor $ancestor $trusted }

    # C:\IBDH sera criado com DACL protegida desde o primeiro instante.
    # Nao reutilizar uma raiz preexistente sem validar sua ACL.
    if (-not (Test-Path -LiteralPath $HandoffParent)) {
        [void][IO.Directory]::CreateDirectory($HandoffParent, (New-DirectoryAcl $adminSid $executorSid))
    }
    if ((Get-Item -LiteralPath $HandoffParent -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
        Stop-Run 'HandoffParent e reparse point.'
    }
    Assert-HandoffAcl $HandoffParent $true $adminSid $executorSid
    $stage = Join-Path $HandoffParent $RunId
    if (Test-Path -LiteralPath $stage) { Stop-Run "Handoff já existe: $stage" }
    [void][IO.Directory]::CreateDirectory($stage, (New-DirectoryAcl $adminSid $executorSid))
    Assert-HandoffAcl $stage $true $adminSid $executorSid

    $runtimeTarget = Join-Path $stage 'runtime'
    $evidenceTarget = Join-Path $stage 'evidence'
    [void][IO.Directory]::CreateDirectory($runtimeTarget, (New-DirectoryAcl $adminSid $executorSid))
    [void][IO.Directory]::CreateDirectory($evidenceTarget, (New-DirectoryAcl $adminSid $executorSid))

    # /COPY:DAT excludes security descriptors; descendants inherit target ACLs.
    $robocopy = Join-Path $env:SystemRoot 'System32\robocopy.exe'
    if (-not (Test-Path -LiteralPath $robocopy -PathType Leaf)) {
        Stop-Run 'Robocopy indisponivel.'
    }
    & $robocopy $SourceRuntime $runtimeTarget /E /COPY:DAT /DCOPY:DAT /R:0 /W:0 /XJ /NP
    $copyCode = $LASTEXITCODE
    if ($copyCode -lt 0 -or $copyCode -ge 8) {
        Stop-Run "Robocopy falhou: $copyCode"
    }
    # Codes 0-7 require the same closed-tree/hash validation below.
    Write-Output "RobocopyExitCode=$copyCode"
    $manifestFiles = New-Object 'System.Collections.Generic.List[object]'
    foreach ($entry in $sourceFiles) {
        $manifestFiles.Add([ordered]@{ path = $entry.path; size_bytes = [int64]$entry.size; sha256 = $entry.sha256.ToUpperInvariant() })
    }
    $handoffManifest = [ordered]@{
        format = 'ibd-cpython-runtime-build-handoff-v1'
        python_version = '3.12.14'
        architecture = 'windows-x86_64'
        distribution = 'python-build-standalone install_only build 20260901'
        source_manifest_sha256 = $ExpectedSourceManifestSha256
        source_archive_sha256 = $ExpectedArchiveSha256
        python_exe_relative_path = $pythonRelative
        directories = @($sourceTree.Directories | Sort-Object)
        files = @($manifestFiles.ToArray() | Sort-Object path)
    }

    $sourceManifestCopy = Join-Path $evidenceTarget 'source-runtime-manifest.json'
    if (Test-Path -LiteralPath $sourceManifestCopy) {
        Stop-Run 'Manifesto de origem já existe no destino; sem sobrescrita.'
    }
& $robocopy `
    (Split-Path -Parent $SourceManifest) `
    $evidenceTarget `
    (Split-Path -Leaf $SourceManifest) `
    /COPY:DAT /R:0 /W:0 /XJ /NP

$manifestCopyExitCode = $LASTEXITCODE

if ($manifestCopyExitCode -lt 0 -or $manifestCopyExitCode -ge 8) {
    Stop-Run "Falha ao copiar manifesto: $manifestCopyExitCode"
}

$copiedManifest = Join-Path $evidenceTarget 'runtime-manifest.json'

if (-not (Test-Path -LiteralPath $copiedManifest -PathType Leaf)) {
    Stop-Run 'Manifesto copiado não encontrado.'
}

if ((Get-Hash $copiedManifest) -cne $ExpectedSourceManifestSha256) {
    Stop-Run 'SHA-256 do manifesto copiado divergente.'
}

Rename-Item -LiteralPath $copiedManifest `
    -NewName 'source-runtime-manifest.json' `
    -ErrorAction Stop
    [IO.File]::SetAccessControl($sourceManifestCopy, (New-FileAcl $adminSid $executorSid))
    $manifestPath = Join-Path $evidenceTarget 'runtime-manifest.json'
    $pinPath = Join-Path $evidenceTarget 'runtime-manifest.sha256'
    $utf8 = New-Object System.Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($manifestPath, (ConvertTo-Json -InputObject $handoffManifest -Depth 8), $utf8)
    $manifestHash = Get-Hash $manifestPath
    [IO.File]::WriteAllText($pinPath, ($manifestHash + [Environment]::NewLine), $utf8)
    [IO.File]::SetAccessControl($manifestPath, (New-FileAcl $adminSid $executorSid))
    [IO.File]::SetAccessControl($pinPath, (New-FileAcl $adminSid $executorSid))

        foreach ($dir in @(Get-ChildItem -LiteralPath $stage -Directory -Force -Recurse)) {
        $inRuntime = $dir.FullName.StartsWith($runtimeTarget.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
        Assert-HandoffAcl $dir.FullName $true $adminSid $executorSid $inRuntime
    }
        foreach ($file in @(Get-ChildItem -LiteralPath $stage -File -Force -Recurse)) {
        $inRuntime = $file.FullName.StartsWith($runtimeTarget.TrimEnd('\') + '\', [StringComparison]::OrdinalIgnoreCase)
        Assert-HandoffAcl $file.FullName $false $adminSid $executorSid $inRuntime
    }

    $targetTree = Get-Tree $runtimeTarget
    if ($targetTree.Files.Count -ne $sourceFiles.Count) { Stop-Run 'Contagem final de arquivos diverge.' }
    $dirDiff = @(Compare-Object -ReferenceObject @($sourceTree.Directories | Sort-Object) -DifferenceObject @($targetTree.Directories | Sort-Object) -CaseSensitive)
    if ($dirDiff.Count -ne 0) { Stop-Run 'Diretórios finais divergem da origem.' }
    foreach ($entry in $sourceFiles) {
        $path = Join-Path $runtimeTarget ($entry.path.Replace('/', '\'))
        if ((Get-Item -LiteralPath $path).Length -ne [int64]$entry.size -or (Get-Hash $path) -cne $entry.sha256.ToUpperInvariant()) { Stop-Run "Tamanho/hash final diverge: $($entry.path)" }
    }
    foreach ($file in $targetTree.Files) {
        if (-not $sourceByPath.ContainsKey($file.Path.ToUpperInvariant())) { Stop-Run "Arquivo extra no handoff: $($file.Path)" }
    }
    if ((Get-Hash $manifestPath) -cne $manifestHash -or (Get-Content -LiteralPath $pinPath -Raw).Trim() -cne $manifestHash) { Stop-Run 'Manifesto/pin final divergente.' }

    Write-Output "PASS: handoff somente leitura preparado em $stage"
    Write-Output "PythonExeRelativePath=$pythonRelative"
    Write-Output "RuntimeManifestSHA256=$manifestHash (hash observado; aprovação da release separada)"
    Write-Output 'Python/build não executados; staging administrativo original preservado.'
}
catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    if ($stage) { Write-Output "HANDOFF PARCIAL PRESERVADO PARA RECONCILIAÇÃO: $stage" }
    exit 1
}
