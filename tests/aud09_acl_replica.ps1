#requires -Version 5.1
[CmdletBinding()]
param([switch] $ExerciseNativeAcl)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

# Load only the helper definitions. Never invoke the live script or its modes.
$script = Join-Path (Split-Path -Parent $PSScriptRoot) 'scripts\aud09-lab-acl.ps1'
$tokens = $null
$errorsFound = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $script, [ref]$tokens, [ref]$errorsFound
)
if ($errorsFound.Count) { throw ($errorsFound.Message -join ', ') }
$source = $ast.Find({
    param($node)
    $node -is [System.Management.Automation.Language.StringConstantExpressionAst] -and
        $node.Value.StartsWith('using System;')
}, $true)
if (-not ('Aud09AclNative' -as [type])) { Add-Type -TypeDefinition $source.Value }
foreach ($name in 'Get-Bytes', 'Read-Descriptor', 'New-RestrictedAcl', 'Read-BackupRecords',
                  'Test-BackupDacl', 'Get-DaclPlan') {
    $helper = $ast.Find({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq $name
    }, $false)
    if (-not $helper) { throw "Missing helper: $name" }
    . ([scriptblock]::Create($helper.Extent.Text))
}

function Assert-True([bool] $Condition, [string] $Message) {
    if (-not $Condition) { throw $Message }
}

function Convert-Records([string[]] $Lines) {
    $bytes = [Text.Encoding]::Unicode.GetBytes(($Lines -join "`r`n") + "`r`n")
    $stream = [IO.MemoryStream]::new($bytes)
    try { return ,(Read-BackupRecords $stream $rootName $names) } finally { $stream.Dispose() }
}

function Assert-Rejected([string[]] $Lines, [string] $Case) {
    $rejected = $false
    try { $null = Convert-Records $Lines } catch { $rejected = $true }
    Assert-True $rejected "The parser accepted: $Case"
}

$temp = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$drive = [IO.DriveInfo]::new([IO.Path]::GetPathRoot($temp))
if ($drive.DriveType -ne [IO.DriveType]::Fixed -or $drive.DriveFormat -ne 'NTFS' -or
    $temp -ieq 'C:\Projetos' -or $temp.StartsWith('C:\Projetos\', [StringComparison]::OrdinalIgnoreCase)) {
    throw 'The test requires a fixed, local NTFS temporary directory outside C:\Projetos.'
}
for ($directory = [IO.DirectoryInfo]::new($temp); $directory; $directory = $directory.Parent) {
    if ($directory.Attributes -band [IO.FileAttributes]::ReparsePoint) {
        throw 'A temporary directory ancestor is redirected.'
    }
}

$rootName = 'aud09-acl-replica-' + [Guid]::NewGuid().ToString('N')
$root = Join-Path $temp $rootName
$names = 'fixture.db', 'fixture.log', 'dummy.dpapi'
$files = @(foreach ($name in $names) { Join-Path $root $name })
$handles = @{}
$createdRoot = $false
try {
    $null = New-Item -ItemType Directory -Path $root
    $createdRoot = $true
    foreach ($file in $files) {
        $stream = [IO.File]::Open($file, 'CreateNew', 'Write', 'None')
        $stream.Dispose()
    }
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try { $allowedSids = @($identity.User.Value, 'S-1-5-18', 'S-1-5-32-544') }
    finally { $identity.Dispose() }

    # A disposable NTFS replica supplies the original descriptors. In the
    # default run, the planned changes and round-trip stay in memory.
    $baseline = @{}
    $lines = @(foreach ($path in @($root) + $files) {
        $isDirectory = $path -eq $root
        $handles[$path] = [Aud09AclNative]::Pin($path, $isDirectory, $ExerciseNativeAcl.IsPresent, -not $isDirectory)
        $descriptor = Read-Descriptor $handles[$path]
        $baseline[$path] = $descriptor.GetSddlForm([Security.AccessControl.AccessControlSections]::All)
        if ($isDirectory) { $rootName } else { "$rootName\$(Split-Path -Leaf $path)" }
        $descriptor.GetSddlForm([Security.AccessControl.AccessControlSections]::Access)
    })
    $records = Convert-Records $lines
    Assert-True ($records.Count -eq 4) 'Expected four validated records.'
    foreach ($badPath in '..\outside', "$rootName\..\outside", 'C:\Windows',
                         '\\host\share\file', "$rootName\fixture.db:stream",
                         "$rootName\fixture.db.", "$rootName\fixture.db ", "$rootName/fixture.db",
                         "$rootName\fixture`0.db", "$rootName\FIXTURE.LOG", "$rootName\extra") {
        $bad = [string[]]$lines.Clone()
        $bad[2] = $badPath
        Assert-Rejected $bad $badPath
    }
    foreach ($badSddl in 'D:NO_ACCESS_CONTROL', 'D:', 'D:invalid', 'D:(A;;FA;;;SY)S:(AU;SA;FA;;;SY)') {
        $bad = [string[]]$lines.Clone()
        $bad[3] = $badSddl
        Assert-Rejected $bad $badSddl
    }
    Assert-Rejected $lines[0..6] 'missing DACL'
    Assert-Rejected ($lines + @($rootName, $lines[1])) 'extra record'

    $applyPlan = @(Get-DaclPlan $root $names $records $false)
    $restorePlan = @(Get-DaclPlan $root $names $records $true)
    Assert-True ($applyPlan[-1].Path -eq $root -and $restorePlan[0].Path -eq $root) 'Wrong plan order.'
    $model = @{}
    $process = [Aud09AclNative]::ProcessForQuery($PID)
    try { $token = [Aud09AclNative]::QueryToken($process) } finally { $process.Dispose() }
    try {
        foreach ($item in $applyPlan + $restorePlan) {
            Assert-True ($item.Path -in (@($root) + $files)) 'Plan escaped the replica.'
            $descriptor = [Security.AccessControl.RawSecurityDescriptor]::new($baseline[$item.Path])
            $descriptor.DiscretionaryAcl = $item.Acl
            $flags = $descriptor.ControlFlags -band (-bnot 0x1000)
            if ($item.Protected) { $flags = $flags -bor 0x1000 }
            $descriptor.SetFlags([Security.AccessControl.ControlFlags]$flags)
            $model[$item.Path] = $descriptor
            if ($ExerciseNativeAcl) {
                [Aud09AclNative]::WriteDacl($handles[$item.Path], (Get-Bytes $item.Acl), $item.Protected)
                $model[$item.Path] = Read-Descriptor $handles[$item.Path]
            }
            if ($item -in $applyPlan) {
                $bytes = [byte[]]::new($model[$item.Path].BinaryLength)
                $model[$item.Path].GetBinaryForm($bytes, 0)
                Assert-True (([Aud09AclNative]::EffectiveAccess($bytes, $token) -band 0x1F01FF) -eq 0x1F01FF) 'Expected caller Full Control.'
                Assert-True ($model[$item.Path].DiscretionaryAcl.Count -eq 3) 'Expected three ACEs.'
                $expectedFlags = if ($item.Directory) { 3 } else { 0 }
                foreach ($ace in $model[$item.Path].DiscretionaryAcl) {
                    Assert-True ([int]$ace.AceFlags -eq $expectedFlags) 'Wrong inheritance flags.'
                }
            }
        }
        foreach ($path in $model.Keys) {
            Assert-True (Test-BackupDacl $model[$path] $path) 'Restored DACL did not match backup.'
        }
    } finally { $token.Dispose() }

    if (-not $ExerciseNativeAcl) {
        foreach ($path in $baseline.Keys) {
            $actual = (Read-Descriptor $handles[$path]).GetSddlForm([Security.AccessControl.AccessControlSections]::All)
            Assert-True ($actual -ceq $baseline[$path]) 'The default test changed an actual descriptor.'
        }
        'PASS: NTFS replica, rejected paths/DACLs, applied and restored descriptor model, real token AccessCheck. No DACL was written.'
    } else {
        'PASS: NTFS replica, actual DACL application and restoration.'
    }
} finally {
    foreach ($handle in $handles.Values) { $handle.Dispose() }
    if ($createdRoot) {
        foreach ($file in $files) { if ([IO.File]::Exists($file)) { [IO.File]::Delete($file) } }
        [IO.Directory]::Delete($root)
    }
}
