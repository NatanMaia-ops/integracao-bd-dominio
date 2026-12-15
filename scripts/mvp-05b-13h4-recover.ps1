#requires -Version 5.1
# Recovery only: no runtime copying, ACL repair, Python execution or cleanup.
$ErrorActionPreference='Stop'
Set-StrictMode -Version 2
$AdminName='NATANZINHO\natan'
$ExecutorName='NATANZINHO\ibd-executor-lab'
$ExecutorSidExpected='S-1-5-21-2201511079-841582343-1191620483-1009'
$SystemSid='S-1-5-18'
$AdminsSid='S-1-5-32-544'
$SourceRoot='C:\Program Files\IBD-MVP05B-13H2-f64995d47fd24de3820bcbd75db91e79'
$Stage='C:\IBDH\a3debcf71eed4c16b1548bc3e0f90053'
$ExpectedHash='5D2BB29A4E43A0667F6352E600672BDBD64828C839B41BC65955DB7FFE444F4A'
$ArchiveHash='E90C1B6419DA3BD812DD73BB3DE40287A21ABF153438147639EC5E20375EA93F'
function Stop-Run([string]$Message) { throw $Message }
function Get-AccountSid([string]$Name) {
    ([System.Security.Principal.NTAccount]::new($Name)).Translate(
        [System.Security.Principal.SecurityIdentifier]
    ).Value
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
function Long-Path([string]$Path) {
    if($Path.StartsWith('\\?\C:\',[StringComparison]::OrdinalIgnoreCase)){return $Path}
    if($Path -notmatch '^C:\\' -or $Path.Contains('/')){throw 'Only absolute local C paths accepted'}
    return '\\?\' + $Path
}
function Get-Hash([string]$Path) {
    (Get-FileHash -LiteralPath (Long-Path $Path) -Algorithm SHA256 -ErrorAction Stop).Hash.ToUpperInvariant()
}
function Read-Text([string]$Path) {
    Get-Content -LiteralPath (Long-Path $Path) -Raw -Encoding UTF8 -ErrorAction Stop
}
function Read-Tree([string]$Root) {
    $rootLong=(Long-Path $Root).TrimEnd('\')
    $stack=New-Object 'Collections.Generic.Stack[string]'
    $stack.Push($rootLong)
    $files=@{}; $dirs=New-Object 'Collections.Generic.List[string]'
    while($stack.Count){
        $dir=$stack.Pop()
        $di=Get-Item -LiteralPath $dir -Force -ErrorAction Stop
        if(-not $di.PSIsContainer -or ($di.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Invalid directory or reparse'}
        foreach($item in @(Get-ChildItem -LiteralPath $dir -Force -ErrorAction Stop)){
            if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Reparse refused'}
            $full=Long-Path $item.FullName
            $rel=$full.Substring($rootLong.Length+1).Replace('\','/')
            Assert-Relative $rel
            if($item.PSIsContainer){$dirs.Add($rel);$stack.Push($full)}
            else {
                if($files.ContainsKey($rel)){throw 'Duplicate path'}
                $files[$rel]=$item
            }
        }
    }
    @{Files=$files; Directories=@($dirs.ToArray())}
}
function Assert-Inventory([string]$Root,$Entries,[int]$Count,[long]$Bytes) {
    $tree=Read-Tree $Root
    if($tree.Files.Count -ne $Count -or @($Entries).Count -ne $Count){throw 'File count mismatch'}
    $seen=@{};[long]$total=0
    foreach($entry in $Entries){
        Assert-Relative $entry.path
        if($seen.ContainsKey($entry.path) -or $entry.sha256 -notmatch '^[A-Fa-f0-9]{64}$'){throw 'Invalid manifest entry'}
        $seen[$entry.path]=$true
        if(-not $tree.Files.ContainsKey($entry.path)){throw 'Missing file'}
        $f=$tree.Files[$entry.path]
        if($f.Length -ne [long]$entry.size -or (Get-Hash $f.FullName) -cne $entry.sha256.ToUpperInvariant()){throw 'Size/hash mismatch'}
        $total+=$f.Length
    }
    if($total -ne $Bytes){throw 'Total bytes mismatch'}
    return $tree
}
function Write-NewEvidence([string]$Path,[string]$Text,$Acl) {
    # CreateNew: preserve partial evidence and never overwrite.
    $stream=[IO.FileStream]::new($Path,[IO.FileMode]::CreateNew,[Security.AccessControl.FileSystemRights]::Write,[IO.FileShare]::None,4096,[IO.FileOptions]::None,$Acl)
    try {
        $bytes=[Text.UTF8Encoding]::new($false).GetBytes($Text)
        $stream.Write($bytes,0,$bytes.Length)
        $stream.Flush($true)
    } finally {$stream.Dispose()}
}

try {
    $id=[Security.Principal.WindowsIdentity]::GetCurrent()
    if($id.Name -ine $AdminName){throw 'Wrong administrator identity'}
    if(-not ([Security.Principal.WindowsPrincipal]::new($id)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)){throw 'Elevation required'}
    $adminSid=$id.User.Value
    $executorSid=Get-AccountSid $ExecutorName
    if($executorSid -ne $ExecutorSidExpected){throw 'Executor SID mismatch'}
    $sourceRuntime=Join-Path $SourceRoot 'runtime'
    $manifestPath=Join-Path $SourceRoot 'runtime-manifest.json'
    $pinPath=Join-Path $SourceRoot 'runtime-manifest.sha256'
    $runtime=Join-Path $Stage 'runtime'
    $evidence=Join-Path $Stage 'evidence'
    $trusted=@($adminSid,$SystemSid,$AdminsSid,'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    foreach($ancestor in @('C:\','C:\Program Files')){Assert-SafeAncestor $ancestor $trusted}
    foreach($path in @('C:\IBDH',$Stage,$runtime,$evidence)){
        $i=Get-Item -LiteralPath (Long-Path $path) -Force
        if(-not $i.PSIsContainer -or ($i.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'Invalid handoff directory'}
        Assert-HandoffAcl (Long-Path $path) $true $adminSid $executorSid
    }
    if(@(Get-ChildItem -LiteralPath (Long-Path $evidence) -Force).Count){throw 'Evidence must be empty; reconcile manually'}
    $stageEntries=@(Get-ChildItem -LiteralPath (Long-Path $Stage) -Force)
    if($stageEntries.Count -ne 2){throw 'Unexpected handoff root entry'}
    foreach($path in @($SourceRoot,$sourceRuntime,$manifestPath,$pinPath)){
        $i=Get-Item -LiteralPath (Long-Path $path) -Force
        if($i.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'Source reparse refused'}
        Assert-SourceAcl (Long-Path $path) $adminSid ($path -eq $SourceRoot)
    }
    if((Get-Hash $manifestPath) -cne $ExpectedHash){throw 'Administrative manifest hash mismatch'}
    $pin=(Read-Text $pinPath).Trim()
    if($pin -notmatch '^([A-Fa-f0-9]{64})(?:\s+runtime-manifest\.json)?$' -or $Matches[1].ToUpperInvariant() -cne $ExpectedHash){throw 'Administrative pin mismatch'}
    $m=Read-Text $manifestPath | ConvertFrom-Json
    if($m.runtime -cne 'CPython 3.12.14, Windows x86-64, install_only, build 20260901' -or $m.source_archive_sha256.ToUpperInvariant() -cne $ArchiveHash){throw 'Distribution mismatch'}
    $sourceTree=Assert-Inventory $sourceRuntime $m.files 3378 149279763
    $tree=Assert-Inventory $runtime $m.files 3378 149279763
    if($tree.Directories.Count -ne 257 -or $sourceTree.Directories.Count -ne 257){throw 'Directory count mismatch'}
    if(@(Compare-Object ($tree.Directories | Sort-Object) ($sourceTree.Directories | Sort-Object) -CaseSensitive).Count){throw 'Directory set mismatch'}
    foreach($rel in $sourceTree.Directories){Assert-SourceAcl (Long-Path ($sourceRuntime+'\'+$rel.Replace('/','\'))) $adminSid $false}
    foreach($f in $sourceTree.Files.Values){Assert-SourceAcl (Long-Path $f.FullName) $adminSid $false}
    foreach($rel in $tree.Directories){Assert-HandoffAcl (Long-Path ($runtime+'\'+$rel.Replace('/','\'))) $true $adminSid $executorSid $true}
    foreach($f in $tree.Files.Values){Assert-HandoffAcl (Long-Path $f.FullName) $false $adminSid $executorSid $true}
    if(-not $tree.Files.ContainsKey('python/python.exe') -or -not $tree.Files.ContainsKey('python/python312.dll')){throw 'Main runtime missing'}
    if(@(Get-ChildItem -LiteralPath (Long-Path $evidence) -Force).Count){throw 'Evidence changed during validation'}
    $out=[ordered]@{
        format='ibd-cpython-runtime-build-handoff-v1'
        python_version='3.12.14'
        source_manifest_sha256=$ExpectedHash
        source_archive_sha256=$ArchiveHash
        python_exe_relative_path='python/python.exe'
        files=@($m.files | ForEach-Object {[ordered]@{path=$_.path;size_bytes=[long]$_.size;sha256=$_.sha256.ToUpperInvariant()}})
    }
    $acl=New-FileAcl $adminSid $executorSid
    Write-NewEvidence ($evidence+'\source-runtime-manifest.json') (Read-Text $manifestPath) $acl
    if((Get-Hash ($evidence+'\source-runtime-manifest.json')) -cne $ExpectedHash){throw 'Source manifest evidence hash mismatch'}
    $targetManifest=$evidence+'\runtime-manifest.json'
    Write-NewEvidence $targetManifest ($out | ConvertTo-Json -Depth 7) $acl
    $hash=Get-Hash $targetManifest
    Write-NewEvidence ($evidence+'\runtime-manifest.sha256') ($hash+[Environment]::NewLine) $acl
    foreach($f in @(Get-ChildItem -LiteralPath (Long-Path $evidence) -Force)){
        Assert-HandoffAcl (Long-Path $f.FullName) $false $adminSid $executorSid
    }
    if((Get-Hash $targetManifest) -cne (Read-Text ($evidence+'\runtime-manifest.sha256')).Trim()){throw 'Final pin mismatch'}
    Write-Output "PASS_RECOVERY_NOT_RELEASE_APPROVAL: $Stage"
    Write-Output "RuntimeManifestSHA256=$hash"
} catch {
    [Console]::Error.WriteLine("NO-GO: "+$_.Exception.Message)
    [Console]::Error.WriteLine('Preserve all partial resources; no retry or cleanup performed.')
    exit 1
}
