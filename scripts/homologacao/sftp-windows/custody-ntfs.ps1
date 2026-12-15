# Candidate primitives only. Not wired to Apply and not approved for production use.
Set-StrictMode -Version Latest
$script:CustodyExecutorSid='S-1-5-21-2201511079-841582343-1191620483-1009'

function New-CustodySecurity {
    param([ValidateSet('Code','Evidence')][string]$Kind,[bool]$File=$false)
    $security=if($File){New-Object Security.AccessControl.FileSecurity}else{New-Object Security.AccessControl.DirectorySecurity}
    $security.SetAccessRuleProtection($true,$false)
    $admin=New-Object Security.Principal.SecurityIdentifier('S-1-5-32-544')
    $system=New-Object Security.Principal.SecurityIdentifier('S-1-5-18')
    $executor=New-Object Security.Principal.SecurityIdentifier($script:CustodyExecutorSid)
    $security.SetOwner($admin)
    $inherit=if($File){[Security.AccessControl.InheritanceFlags]::None}else{[Security.AccessControl.InheritanceFlags]::ContainerInherit -bor [Security.AccessControl.InheritanceFlags]::ObjectInherit}
    foreach($sid in @($system,$admin)) {
        $security.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,[Security.AccessControl.FileSystemRights]::FullControl,$inherit,[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow)))
    }
    $rights=[Security.AccessControl.FileSystemRights]::ReadAndExecute -bor [Security.AccessControl.FileSystemRights]::Synchronize
    if($Kind -eq 'Evidence' -and -not $File){$rights=$rights -bor [Security.AccessControl.FileSystemRights]::CreateFiles -bor [Security.AccessControl.FileSystemRights]::ListDirectory}
    $security.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($executor,$rights,$inherit,[Security.AccessControl.PropagationFlags]::None,[Security.AccessControl.AccessControlType]::Allow)))
    return $security
}

function Assert-CustodyPathChain {
    param([string]$Path)
    if($Path -notmatch '^[A-Za-z]:\\' -or $Path.Substring(2).Contains(':')){throw 'LocalAbsolutePathRequired'}
    $full=[IO.Path]::GetFullPath($Path)
    $cursor=[IO.Path]::GetPathRoot($full)
    $parent=[IO.Directory]::GetParent($full)
    if($null -eq $parent){throw 'RootTargetRejected'}
    foreach($part in $parent.FullName.Substring($cursor.Length).Split('\')){
        if(-not $part){continue};$cursor=Join-Path $cursor $part
        $item=Get-Item -LiteralPath $cursor -Force -ErrorAction Stop
        if(-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)){throw 'UnsafeAncestor'}
    }
}

function Assert-CustodySecurity {
    param($Actual,$Expected)
    if(-not $Actual.AreAccessRulesProtected){throw 'DaclNotProtected'}
    $sections=[Security.AccessControl.AccessControlSections]::Owner -bor [Security.AccessControl.AccessControlSections]::Access
    if($Actual.GetSecurityDescriptorSddlForm($sections) -cne $Expected.GetSecurityDescriptorSddlForm($sections)){throw 'SecurityDescriptorMismatch'}
}

function Initialize-CustodyNativeApi {
    if('IbdCustody.Native' -as [type]){return}
    Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
namespace IbdCustody {
  public static class Native {
    [StructLayout(LayoutKind.Sequential)] public struct SecurityAttributes {
      public int Length; public IntPtr Descriptor; [MarshalAs(UnmanagedType.Bool)] public bool Inherit;
    }
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    public static extern bool CreateDirectoryW(string path, ref SecurityAttributes attributes);
  }
}
'@
}

function New-CustodyExclusiveDirectory {
    param([string]$Path,[ValidateSet('Code','Evidence')][string]$Kind)
    Assert-CustodyPathChain $Path
    $security=New-CustodySecurity -Kind $Kind
    Initialize-CustodyNativeApi
    $descriptor=$security.GetSecurityDescriptorBinaryForm()
    $memory=[Runtime.InteropServices.Marshal]::AllocHGlobal($descriptor.Length)
    try {
        [Runtime.InteropServices.Marshal]::Copy($descriptor,0,$memory,$descriptor.Length)
        $attributes=New-Object IbdCustody.Native+SecurityAttributes
        $attributes.Length=[Runtime.InteropServices.Marshal]::SizeOf($attributes)
        $attributes.Descriptor=$memory;$attributes.Inherit=$false
        if(-not [IbdCustody.Native]::CreateDirectoryW($Path,[ref]$attributes)){
            $code=[Runtime.InteropServices.Marshal]::GetLastWin32Error()
            throw (New-Object ComponentModel.Win32Exception($code))
        }
    } finally {[Runtime.InteropServices.Marshal]::FreeHGlobal($memory)}
    # The caller must record creation even if the following verification fails.
    return [pscustomobject]@{Path=$Path;Created=$true;VerificationRequired=$true}
}

function Write-CustodyExclusiveFile {
    param([string]$Path,[byte[]]$Bytes)
    Assert-CustodyPathChain $Path
    $security=New-CustodySecurity -Kind Code -File $true
    $rights=[Security.AccessControl.FileSystemRights]::Write -bor [Security.AccessControl.FileSystemRights]::ReadPermissions
    $stream=New-Object IO.FileStream($Path,[IO.FileMode]::CreateNew,$rights,[IO.FileShare]::None,4096,[IO.FileOptions]::None,$security)
    try {$stream.Write($Bytes,0,$Bytes.Length);$stream.Flush($true)} finally {$stream.Dispose()}
    return [pscustomobject]@{Path=$Path;Created=$true;VerificationRequired=$true}
}

function Test-CustodyCreatedObject {
    param([string]$Path,[ValidateSet('CodeDirectory','EvidenceDirectory','CodeFile')][string]$Kind,[string]$ExpectedSha256='')
    Assert-CustodyPathChain $Path
    $item=Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if($item.Attributes -band [IO.FileAttributes]::ReparsePoint){throw 'TargetReparsePoint'}
    $isFile=$Kind -eq 'CodeFile'
    if($item.PSIsContainer -eq $isFile){throw 'TargetTypeMismatch'}
    $expected=New-CustodySecurity -Kind $(if($Kind -eq 'EvidenceDirectory'){'Evidence'}else{'Code'}) -File $isFile
    Assert-CustodySecurity -Actual (Get-Acl -LiteralPath $Path -ErrorAction Stop) -Expected $expected
    if($isFile){
        if($ExpectedSha256 -cnotmatch '^[0-9A-F]{64}$'){throw 'ExpectedHashInvalid'}
        if((Get-FileHash -LiteralPath $Path -Algorithm SHA256 -ErrorAction Stop).Hash -cne $ExpectedSha256){throw 'HashMismatch'}
    } elseif($Kind -eq 'EvidenceDirectory' -and @(Get-ChildItem -LiteralPath $Path -Force -ErrorAction Stop).Count -ne 0){throw 'EvidenceNotEmpty'}
    return [pscustomobject]@{Path=$Path;Status='VERIFIED';EffectiveRights='NOT_PROVEN'}
}

function Invoke-CustodyMockableSequence {
    param([string]$Directory,[string]$File,[byte[]]$Bytes,[string]$ExpectedSha256,[scriptblock]$CreateDirectory,[scriptblock]$CreateFile,[scriptblock]$Verify)
    $created=New-Object Collections.ArrayList
    $attempted=''
    try {
        $attempted=$Directory
        $result=& $CreateDirectory $Directory
        if($null -eq $result -or $result.Created -ne $true){throw 'DirectoryCreationNotConfirmed'}
        [void]$created.Add($Directory)
        & $Verify $Directory 'CodeDirectory' '' | Out-Null
        $attempted=$File
        $result=& $CreateFile $File $Bytes
        if($null -eq $result -or $result.Created -ne $true){throw 'FileCreationNotConfirmed'}
        [void]$created.Add($File)
        & $Verify $File 'CodeFile' $ExpectedSha256 | Out-Null
        [pscustomobject]@{Status='PASS';Created=@($created.ToArray());UncertainPath='';Error=''}
    } catch {[pscustomobject]@{Status='FAIL';Created=@($created.ToArray());UncertainPath=$attempted;Error=$_.Exception.Message}}
}
