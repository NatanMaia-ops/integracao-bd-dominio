#requires -Version 5.1
<#
.SYNOPSIS
Manages the DACLs of the four named AUD-09 objects. Diagnose and Verify do not write DACLs.
.DESCRIPTION
Use 64-bit Windows PowerShell in a reviewed maintenance window. Apply stops on
the first failure and never restores automatically. Review the backup hash,
process start time, executable path and hash independently before Apply.
UnauthorizedPid must be an existing process of a separate, ordinary,
authenticated local user. The script does not start or stop either process.
#>
[CmdletBinding()]
param(
    [ValidateSet('Diagnose', 'Apply', 'Verify', 'Restore')]
    [string] $Mode = 'Diagnose',

    [Parameter(Mandatory)]
    [string] $ExpectedExecutablePath,

    [ValidatePattern('^[0-9a-fA-F]{64}$')]
    [string] $ExpectedExecutableSha256,

    [ValidatePattern('^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{7}Z$')]
    [string] $ExpectedProcessStartUtc,

    [ValidatePattern('^[0-9a-fA-F]{64}$')]
    [string] $ExpectedBackupSha256,

    [ValidatePattern('^[0-9a-fA-F]{64}$')]
    [string] $ExpectedParentDaclSha256,

    [ValidateSet(
        'C:\Projetos\aud09-acl-backup-20261121.txt',
        'C:\ProgramData\IBD-AUD09-Private\acl\aud09-acl-backup-20261121.txt'
    )]
    [string] $BackupPath = 'C:\Projetos\aud09-acl-backup-20261121.txt',

    [ValidateRange(1, 2147483647)]
    [int] $UnauthorizedPid,

    [switch] $AcknowledgeLiveAclChange,
    [switch] $AcknowledgeRestore
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
if (-not [Environment]::Is64BitProcess -or $env:OS -ne 'Windows_NT') {
    throw 'Use 64-bit PowerShell on Windows.'
}
$mutating = $Mode -in 'Apply', 'Restore'
if ($Mode -ne 'Diagnose' -and (
    -not $ExpectedExecutableSha256 -or -not $ExpectedProcessStartUtc -or
    -not $ExpectedBackupSha256 -or -not $ExpectedParentDaclSha256 -or -not $UnauthorizedPid
)) {
    throw 'Apply, Verify and Restore require reviewed hashes, process start time and an independent user token.'
}
if ($Mode -eq 'Apply' -and -not $AcknowledgeLiveAclChange) {
    throw 'Apply requires explicit approval for the live ACL change.'
}
if ($Mode -eq 'Restore' -and -not $AcknowledgeRestore) {
    throw 'Restore requires separate explicit approval.'
}

$Root = 'C:\Projetos\lab-sqlanywhere-snapshot'
$Parent = 'C:\Projetos'
$ProtectedBackup = 'C:\ProgramData\IBD-AUD09-Private\acl\aud09-acl-backup-20261121.txt'
if ($mutating -and $BackupPath -ine $ProtectedBackup) {
    throw 'Mutation requires the reviewed backup from protected custody.'
}
$Names = 'aud09_sintetico.db', 'aud09_sintetico.log', 'labdba-password.dpapi'
$SqlPid = 6544
$SqlAccount = 'NATANZINHO\natan'
$AdminSid = 'S-1-5-32-544'
$SystemSid = 'S-1-5-18'
$AuthenticatedSid = 'S-1-5-11'
$UsersSid = 'S-1-5-32-545'

if ('Aud09AclNative' -as [type]) {
    throw 'Start a fresh PowerShell process for this operation.'
} else {
    Add-Type -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Text;
using Microsoft.Win32.SafeHandles;

public static class Aud09AclNative {
    [StructLayout(LayoutKind.Sequential)]
    private struct FileInfo {
        public uint Attributes;
        public System.Runtime.InteropServices.ComTypes.FILETIME Creation, Access, Write;
        public uint Volume, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct GenericMapping {
        public uint Read, Write, Execute, All;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct RmProcess {
        public int Pid;
        public System.Runtime.InteropServices.ComTypes.FILETIME Start;
    }

    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    private struct RmProcessInfo {
        public RmProcess Process;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 256)] public string Name;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 64)] public string Service;
        public uint Type, Status, Session;
        [MarshalAs(UnmanagedType.Bool)] public bool Restartable;
    }

    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern SafeFileHandle OpenProcess(uint access, bool inherit, int pid);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool QueryFullProcessImageNameW(SafeFileHandle process, uint flags,
        StringBuilder name, ref uint length);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetProcessTimes(SafeFileHandle process,
        out System.Runtime.InteropServices.ComTypes.FILETIME start,
        out System.Runtime.InteropServices.ComTypes.FILETIME exit,
        out System.Runtime.InteropServices.ComTypes.FILETIME kernel,
        out System.Runtime.InteropServices.ComTypes.FILETIME user);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern uint WaitForSingleObject(SafeFileHandle handle, uint milliseconds);
    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmStartSession(out uint session, int flags, StringBuilder key);
    [DllImport("rstrtmgr.dll", CharSet = CharSet.Unicode)]
    private static extern int RmRegisterResources(uint session, uint fileCount,
        [MarshalAs(UnmanagedType.LPArray, ArraySubType = UnmanagedType.LPWStr)] string[] files,
        uint applicationCount, IntPtr applications, uint serviceCount, IntPtr services);
    [DllImport("rstrtmgr.dll")]
    private static extern int RmGetList(uint session, out uint required, ref uint count,
        [In, Out] RmProcessInfo[] list, ref uint reason);
    [DllImport("rstrtmgr.dll")]
    private static extern int RmEndSession(uint session);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern SafeFileHandle CreateFileW(string path, uint access, uint share,
        IntPtr security, uint disposition, uint flags, IntPtr template);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool GetFileInformationByHandle(SafeFileHandle handle, out FileInfo info);
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern uint GetFinalPathNameByHandleW(SafeFileHandle handle,
        StringBuilder path, uint length, uint flags);
    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr pointer);
    [DllImport("advapi32.dll")]
    private static extern uint GetSecurityInfo(SafeFileHandle handle, uint type, uint info,
        out IntPtr owner, out IntPtr group, out IntPtr dacl, out IntPtr sacl, out IntPtr descriptor);
    [DllImport("advapi32.dll")]
    private static extern uint SetSecurityInfo(SafeFileHandle handle, uint type, uint info,
        IntPtr owner, IntPtr group, IntPtr dacl, IntPtr sacl);
    [DllImport("advapi32.dll")]
    private static extern int GetSecurityDescriptorLength(IntPtr descriptor);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool OpenProcessToken(SafeFileHandle process, uint access, out SafeFileHandle token);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool DuplicateToken(SafeFileHandle token, int level, out SafeFileHandle copy);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool GetTokenInformation(SafeFileHandle token, int info, [Out] byte[] data,
        int size, out int required);
    [DllImport("advapi32.dll", EntryPoint = "GetTokenInformation", SetLastError = true)]
    private static extern bool GetTokenScalar(SafeFileHandle token, int info, out int data,
        int size, out int required);
    [DllImport("advapi32.dll", CharSet = CharSet.Unicode, ExactSpelling = true, SetLastError = true)]
    private static extern bool LookupPrivilegeValueW(string system, string name, out long luid);
    [DllImport("advapi32.dll", SetLastError = true)]
    private static extern bool AccessCheck(byte[] descriptor, SafeFileHandle token, uint desired,
        ref GenericMapping mapping, byte[] privileges, ref uint privilegeSize,
        out uint granted, out bool allowed);

    public static SafeFileHandle Pin(string path, bool directory, bool changeAcl, bool singleLink) {
        // MAXIMUM_ALLOWED prevents SetSecurityInfo from propagating the root DACL
        // to existing children. Those three files are set by their own handles.
        uint access = changeAcl ? (directory ? 0x02000000u : 0x60080u) : 0x20080u;
        // Keep FILE_SHARE_DELETE absent while operating on the object.
        SafeFileHandle handle = CreateFileW(path, access, 3,
            IntPtr.Zero, 3, 0x02200000, IntPtr.Zero);
        if (handle.IsInvalid) {
            int error = Marshal.GetLastWin32Error();
            handle.Dispose();
            throw new Win32Exception(error);
        }
        try {
            AssertPinned(handle, path, directory, singleLink);
            return handle;
        } catch {
            handle.Dispose();
            throw;
        }
    }

    public static void AssertPinned(SafeFileHandle handle, string path, bool directory, bool singleLink) {
        FileInfo info;
        if (!GetFileInformationByHandle(handle, out info))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        if ((info.Attributes & 0x400) != 0 || ((info.Attributes & 0x10) != 0) != directory ||
            (singleLink && info.Links != 1))
            throw new InvalidOperationException("Unexpected file type, reparse point or link count.");
        StringBuilder resolved = new StringBuilder(32768);
        uint length = GetFinalPathNameByHandleW(handle, resolved, (uint)resolved.Capacity, 0);
        if (length == 0 || length >= resolved.Capacity ||
            !String.Equals(resolved.ToString(), @"\\?\" + path, StringComparison.OrdinalIgnoreCase))
            throw new InvalidOperationException("Unexpected canonical path.");
    }

    public static byte[] ReadDescriptor(SafeFileHandle handle) {
        IntPtr owner, group, dacl, sacl, descriptor;
        uint result = GetSecurityInfo(handle, 1, 7, out owner, out group, out dacl, out sacl, out descriptor);
        if (result != 0) throw new Win32Exception((int)result);
        try {
            byte[] data = new byte[GetSecurityDescriptorLength(descriptor)];
            Marshal.Copy(descriptor, data, 0, data.Length);
            return data;
        } finally { LocalFree(descriptor); }
    }

    public static void WriteDacl(SafeFileHandle handle, byte[] acl, bool protect) {
        IntPtr pointer = Marshal.AllocHGlobal(acl.Length);
        try {
            Marshal.Copy(acl, 0, pointer, acl.Length);
            uint result = SetSecurityInfo(handle, 1, protect ? 0x80000004u : 0x20000004u,
                IntPtr.Zero, IntPtr.Zero, pointer, IntPtr.Zero);
            if (result != 0) throw new Win32Exception((int)result);
        } finally { Marshal.FreeHGlobal(pointer); }
    }

    public static SafeFileHandle ProcessForQuery(int pid) {
        // PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE. No VM or terminate access.
        SafeFileHandle process = OpenProcess(0x101000, false, pid);
        if (!process.IsInvalid) return process;
        int error = Marshal.GetLastWin32Error();
        process.Dispose();
        throw new Win32Exception(error);
    }

    public static bool IsRunning(SafeFileHandle process) {
        uint status = WaitForSingleObject(process, 0);
        if (status == 0) return false;
        if (status == 258) return true;
        throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    public static string ImagePath(SafeFileHandle process) {
        StringBuilder name = new StringBuilder(32768);
        uint length = (uint)name.Capacity;
        if (!QueryFullProcessImageNameW(process, 0, name, ref length))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return name.ToString();
    }

    private static long FileTime(System.Runtime.InteropServices.ComTypes.FILETIME t) {
        return ((long)t.dwHighDateTime << 32) | (uint)t.dwLowDateTime;
    }

    public static long ProcessStart(SafeFileHandle process) {
        System.Runtime.InteropServices.ComTypes.FILETIME start, exit, kernel, user;
        if (!GetProcessTimes(process, out start, out exit, out kernel, out user))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return FileTime(start);
    }

    public static bool UsesFile(string path, int pid, long started) {
        uint session;
        int result = RmStartSession(out session, 0, new StringBuilder(33));
        if (result != 0) throw new Win32Exception(result, "RmStartSession failed.");
        try {
            result = RmRegisterResources(session, 1, new[] {path}, 0, IntPtr.Zero, 0, IntPtr.Zero);
            if (result != 0) throw new Win32Exception(result, "RmRegisterResources failed.");
            uint required, count = 0, reason = 0;
            result = RmGetList(session, out required, ref count, null, ref reason);
            if (result == 0 && required == 0) return false;
            if (result != 234) throw new Win32Exception(result, "RmGetList sizing failed.");
            if (required == 0 || required > 4096)
                throw new InvalidOperationException("Restart Manager returned an unexpected inventory.");
            count = required;
            var list = new RmProcessInfo[count];
            result = RmGetList(session, out required, ref count, list, ref reason);
            if (result != 0) throw new Win32Exception(result, "RmGetList inventory failed.");
            for (int index = 0; index < count; index++) {
                var entry = list[index].Process;
                if (entry.Pid == pid && FileTime(entry.Start) == started) return true;
            }
            return false;
        } finally {
            result = RmEndSession(session);
            if (result != 0) throw new Win32Exception(result, "RmEndSession failed.");
        }
    }

    public static SafeFileHandle QueryToken(SafeFileHandle process) {
        SafeFileHandle primary;
        if (!OpenProcessToken(process, 0xAu, out primary))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        using (primary) {
            SafeFileHandle impersonation;
            if (!DuplicateToken(primary, 2, out impersonation))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            return impersonation;
        }
    }

    public static WindowsIdentity Identity(SafeFileHandle token) {
        return new WindowsIdentity(token.DangerousGetHandle());
    }

    private static int TokenInt(SafeFileHandle token, int info) {
        int required, value;
        if (!GetTokenScalar(token, info, out value, sizeof(int), out required))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return value;
    }

    public static bool IsStandardProcess(SafeFileHandle process) {
        SafeFileHandle token;
        if (!OpenProcessToken(process, 0x8u, out token))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        using (token) { return IsStandardToken(token); }
    }

    private static bool IsStandardToken(SafeFileHandle token) {
        // Default (no linked UAC token), not elevated, and never filtered.
        if (TokenInt(token, 18) != 1 || TokenInt(token, 20) != 0 || TokenInt(token, 21) != 0)
            return false;
        int needed;
        if (GetTokenInformation(token, 3, null, 0, out needed) ||
            Marshal.GetLastWin32Error() != 122 || needed < 4 || needed > 65536)
            throw new InvalidOperationException("Cannot size token privilege inventory.");
        byte[] data = new byte[needed];
        if (!GetTokenInformation(token, 3, data, data.Length, out needed))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        uint count = BitConverter.ToUInt32(data, 0);
        // TOKEN_PRIVILEGES has a DWORD count and 12-byte LUID_AND_ATTRIBUTES entries.
        if (count > (needed - 4) / 12)
            throw new InvalidOperationException("Invalid token privilege inventory.");
        foreach (string name in new[] {"SeBackupPrivilege", "SeRestorePrivilege",
            "SeTakeOwnershipPrivilege", "SeDebugPrivilege"}) {
            long luid;
            if (!LookupPrivilegeValueW(null, name, out luid))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            for (int i = 0; i < count; i++)
                if (BitConverter.ToInt64(data, 4 + i * 12) == luid) return false;
        }
        return true;
    }

    public static uint EffectiveAccess(byte[] descriptor, SafeFileHandle token) {
        GenericMapping map = new GenericMapping {
            Read = 0x120089, Write = 0x120116, Execute = 0x1200A0, All = 0x1F01FF
        };
        uint size = 4096, granted;
        byte[] privileges = new byte[size];
        bool allowed;
        if (!AccessCheck(descriptor, token, 0x02000000, ref map, privileges,
            ref size, out granted, out allowed))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        return allowed ? granted : 0;
    }

    public static Dictionary<string, RawSecurityDescriptor> ReadBackup(
        Stream stream, string rootName, string[] files) {
        if (stream.Length < 2 || stream.Length > 65536 || stream.Length % 2 != 0 || files.Length != 3)
            throw new InvalidDataException("Unexpected ACL backup length or inventory.");
        byte[] data = new byte[(int)stream.Length];
        for (int offset = 0; offset < data.Length;) {
            int count = stream.Read(data, offset, data.Length - offset);
            if (count == 0) throw new EndOfStreamException();
            offset += count;
        }
        string content = new UnicodeEncoding(false, true, true).GetString(data);
        if (content.StartsWith("\uFEFF", StringComparison.Ordinal)) content = content.Substring(1);
        string[] lines = content.Replace("\r\n", "\n").Split('\n');
        int length = lines.Length - (lines[lines.Length - 1].Length == 0 ? 1 : 0);
        if (length != 8) throw new InvalidDataException("Expected exactly four path/DACL records.");

        var expected = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { rootName };
        foreach (string file in files) expected.Add(rootName + "\\" + file);
        var records = new Dictionary<string, RawSecurityDescriptor>(StringComparer.OrdinalIgnoreCase);
        for (int i = 0; i < length; i += 2) {
            string relative = lines[i], sddl = lines[i + 1];
            // Never pass a backup-provided name to any path or filesystem API.
            if (!expected.Remove(relative) || !sddl.StartsWith("D:", StringComparison.Ordinal) ||
                sddl.IndexOf("S:", StringComparison.OrdinalIgnoreCase) >= 0 ||
                sddl.IndexOf("O:", StringComparison.OrdinalIgnoreCase) >= 0 ||
                sddl.IndexOf("G:", StringComparison.OrdinalIgnoreCase) >= 0)
                throw new InvalidDataException("Unexpected ACL backup record.");
            foreach (char c in sddl)
                if (Char.IsControl(c)) throw new InvalidDataException("Control character in SDDL.");
            var saved = new RawSecurityDescriptor(sddl);
            if (saved.DiscretionaryAcl == null || saved.Owner != null || saved.Group != null ||
                saved.SystemAcl != null || saved.DiscretionaryAcl.Count == 0 ||
                saved.DiscretionaryAcl.Count > 128)
                throw new InvalidDataException("The backup must contain only populated DACLs.");
            foreach (GenericAce generic in saved.DiscretionaryAcl) {
                CommonAce ace = generic as CommonAce;
                if (ace == null || ace.IsCallback || (ace.AceQualifier != AceQualifier.AccessAllowed &&
                    ace.AceQualifier != AceQualifier.AccessDenied))
                    throw new InvalidDataException("Unsupported ACE type in the ACL backup.");
            }
            records.Add(relative, saved);
        }
        return records;
    }
}
'@
}

function Get-Bytes([System.Security.AccessControl.GenericAcl] $Acl) {
    $bytes = [byte[]]::new($Acl.BinaryLength)
    $Acl.GetBinaryForm($bytes, 0)
    return ,$bytes
}

function Read-Descriptor($Handle) {
    return [System.Security.AccessControl.RawSecurityDescriptor]::new(
        [Aud09AclNative]::ReadDescriptor($Handle), 0
    )
}

function Get-StreamHash([IO.Stream] $Stream) {
    $sha = [Security.Cryptography.SHA256]::Create()
    try {
        return [BitConverter]::ToString($sha.ComputeHash($Stream)).Replace('-', '')
    } finally {
        $sha.Dispose()
        $Stream.Position = 0
    }
}

function Assert-Inventory {
    $entries = @(Get-ChildItem -LiteralPath $Root -Force)
    if ($entries.Count -ne $Names.Count -or @(
        $entries | Where-Object { $_.PSIsContainer -or $_.Name -notin $Names }
    ).Count -ne 0) {
        throw 'Laboratory inventory is not exactly the three authorized files.'
    }
}

function Assert-SqlProcess {
    if (-not [Aud09AclNative]::IsRunning($sql) -or
        [Aud09AclNative]::ImagePath($sql) -ine $ExpectedExecutablePath -or
        [Aud09AclNative]::ProcessStart($sql) -ne $processStart -or
        $identity.User.Value -ne $accountSid.Value) {
        throw 'SQL Anywhere process identity is no longer confirmed.'
    }
}

function Assert-DatabaseUse {
    foreach ($name in $Names[0..1]) {
        $path = Join-Path $Root $name
        [Aud09AclNative]::AssertPinned($handles[$path], $path, $false, $true)
        if (-not [Aud09AclNative]::UsesFile($path, $SqlPid, $processStart)) {
            throw "The identified process was not observed using $name."
        }
    }
    Assert-SqlProcess
}

function New-RestrictedAcl([bool] $Directory) {
    $flags = [Security.AccessControl.AceFlags]::None
    if ($Directory) {
        $flags = [Security.AccessControl.AceFlags]::ObjectInherit -bor
            [Security.AccessControl.AceFlags]::ContainerInherit
    }
    $acl = [Security.AccessControl.RawAcl]::new(2, $allowedSids.Count)
    foreach ($sid in $allowedSids) {
        $ace = [Security.AccessControl.CommonAce]::new(
            $flags, [Security.AccessControl.AceQualifier]::AccessAllowed, 0x1F01FF,
            [Security.Principal.SecurityIdentifier]::new($sid), $false, $null
        )
        $acl.InsertAce($acl.Count, $ace)
    }
    return ,$acl
}

function Test-BackupDacl($Descriptor, [string] $Path) {
    $key = if ($Path -eq $Root) { $rootName } else { "$rootName\$(Split-Path -Leaf $Path)" }
    $saved = $records[$key]
    $protectedFlag = [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected
    return (
        $null -ne $Descriptor.DiscretionaryAcl -and
        ($Descriptor.ControlFlags -band $protectedFlag) -eq ($saved.ControlFlags -band $protectedFlag) -and
        [Convert]::ToBase64String((Get-Bytes $Descriptor.DiscretionaryAcl)) -ceq
            [Convert]::ToBase64String((Get-Bytes $saved.DiscretionaryAcl))
    )
}

function Get-DaclPlan([string] $Root, [string[]] $Names, $Records, [bool] $Restore) {
    $rootName = Split-Path -Leaf $Root
    $paths = @(foreach ($name in $Names) { Join-Path $Root $name })
    if ($Restore) { $paths = @($Root) + $paths } else { $paths += $Root }
    foreach ($path in $paths) {
        $directory = $path -eq $Root
        if ($Restore) {
            $key = if ($directory) { $rootName } else { "$rootName\$(Split-Path -Leaf $path)" }
            $saved = $Records[$key]
            $acl = $saved.DiscretionaryAcl
            $protected = [bool]($saved.ControlFlags -band 0x1000)
        } else {
            $acl = New-RestrictedAcl $directory
            $protected = $true
        }
        [pscustomobject]@{ Path = $path; Directory = $directory; Acl = $acl; Protected = $protected }
    }
}

function Read-BackupRecords([IO.Stream] $Stream, [string] $RootName, [string[]] $Names) {
    return ,([Aud09AclNative]::ReadBackup($Stream, $RootName, $Names))
}

function Assert-BackupCustody($Handle, [bool] $RequireProtected) {
    $descriptor = Read-Descriptor $Handle
    if (-not $descriptor.Owner -or $descriptor.Owner.Value -notin $allowedSids -or
        $null -eq $descriptor.DiscretionaryAcl -or $descriptor.DiscretionaryAcl.Count -eq 0 -or
        ($RequireProtected -and -not ($descriptor.ControlFlags -band 0x1000))) {
        throw 'Backup custody DACL or owner is untrusted.'
    }
    foreach ($ace in $descriptor.DiscretionaryAcl) {
        if ($ace -isnot [Security.AccessControl.CommonAce] -or $ace.IsCallback -or
            $ace.AceQualifier -ne [Security.AccessControl.AceQualifier]::AccessAllowed -or
            $ace.SecurityIdentifier.Value -notin $allowedSids) {
            throw 'Backup custody grants access outside the approved identities.'
        }
    }
}

function Assert-Effective($Descriptor, [string] $Path, [bool] $Restricted) {
    $bytes = [byte[]]::new($Descriptor.BinaryLength)
    $Descriptor.GetBinaryForm($bytes, 0)
    # Full Control for the new policy. On rollback, preserve operational
    # read/write access without requiring the backup to grant WRITE_DAC.
    $required = if ($Restricted) { 0x1F01FF } else { 0x12019F }
    if (([Aud09AclNative]::EffectiveAccess($bytes, $sqlToken) -band $required) -ne $required) {
        throw "The real SQL Anywhere token lacks the required access on $Path."
    }
    if ($Restricted -and $otherToken -and
        [Aud09AclNative]::EffectiveAccess($bytes, $otherToken) -ne 0) {
        throw "The independent standard-user token retains access to $Path."
    }
}

function Assert-Restricted($Handle, [string] $Path, [bool] $Directory) {
    [Aud09AclNative]::AssertPinned($Handle, $Path, $Directory, -not $Directory)
    $actual = Read-Descriptor $Handle
    $wanted = New-RestrictedAcl $Directory
    if ($actual.Owner.Value -notin $allowedSids -or
        -not ($actual.ControlFlags -band [Security.AccessControl.ControlFlags]::DiscretionaryAclProtected) -or
        -not $actual.DiscretionaryAcl -or
        [Convert]::ToBase64String((Get-Bytes $actual.DiscretionaryAcl)) -cne
            [Convert]::ToBase64String((Get-Bytes $wanted))) {
        throw "Owner, DACL or inheritance is unexpected on $Path."
    }
    Assert-Effective $actual $Path $true
}

$resources = [System.Collections.Generic.List[IDisposable]]::new()
$changed = [System.Collections.Generic.List[string]]::new()
$inFlight = $null
$otherToken = $null
try {
    $drive = [IO.DriveInfo]::new('C')
    if ($drive.DriveType -ne [IO.DriveType]::Fixed -or $drive.DriveFormat -ne 'NTFS') {
        throw 'Expected a fixed local NTFS volume.'
    }
    $ancestors = @{}
    foreach ($ancestor in 'C:\', $Parent) {
        $ancestors[$ancestor] = [Aud09AclNative]::Pin($ancestor, $true, $false, $false)
        $resources.Add($ancestors[$ancestor])
    }
    $parentBytes = [Aud09AclNative]::ReadDescriptor($ancestors[$Parent])
    $parentStream = [IO.MemoryStream]::new($parentBytes)
    try { $parentHash = Get-StreamHash $parentStream } finally { $parentStream.Dispose() }
    if ($ExpectedParentDaclSha256 -and $parentHash -ine $ExpectedParentDaclSha256) {
        throw 'The parent security descriptor changed since review.'
    }

    $accountSid = [Security.Principal.NTAccount]::new($SqlAccount).Translate(
        [Security.Principal.SecurityIdentifier]
    )
    $caller = [Security.Principal.WindowsIdentity]::GetCurrent()
    $resources.Add($caller)
    if ($caller.User.Value -ne $accountSid.Value) {
        throw 'The operator must be the approved Windows account.'
    }
    $allowedSids = @($accountSid.Value, $SystemSid, $AdminSid)
    if ($mutating) {
        $callerProcess = [Aud09AclNative]::ProcessForQuery($PID)
        $resources.Add($callerProcess)
        $callerToken = [Aud09AclNative]::QueryToken($callerProcess)
        $resources.Add($callerToken)
        $primaryIdentity = [Aud09AclNative]::Identity($callerToken)
        $resources.Add($primaryIdentity)
        if ($primaryIdentity.User.Value -ne $accountSid.Value) {
            throw 'The primary operator token does not match the approved account.'
        }
    }

    $sql = [Aud09AclNative]::ProcessForQuery($SqlPid)
    $resources.Add($sql)
    $sqlToken = [Aud09AclNative]::QueryToken($sql)
    $resources.Add($sqlToken)
    $identity = [Aud09AclNative]::Identity($sqlToken)
    $resources.Add($identity)
    $processStart = [Aud09AclNative]::ProcessStart($sql)
    $startUtc = [DateTime]::FromFileTimeUtc($processStart).ToString('o')
    if ($ExpectedExecutablePath -notmatch '^[Cc]:\\[^:]+\\dbeng17\.exe$' -or
        [IO.Path]::GetFullPath($ExpectedExecutablePath) -ine $ExpectedExecutablePath -or
        ($ExpectedProcessStartUtc -and $ExpectedProcessStartUtc -cne $startUtc)) {
        throw 'Unexpected executable path or process start time.'
    }
    Assert-SqlProcess
    $exeParents = [System.Collections.Generic.Stack[string]]::new()
    $exeParent = Split-Path -Parent $ExpectedExecutablePath
    while ($exeParent -and $exeParent -ne 'C:\') {
        $exeParents.Push($exeParent)
        $exeParent = Split-Path -Parent $exeParent
    }
    foreach ($directory in $exeParents) {
        $resources.Add([Aud09AclNative]::Pin($directory, $true, $false, $false))
    }
    $resources.Add([Aud09AclNative]::Pin($ExpectedExecutablePath, $false, $false, $false))
    $executable = [IO.File]::Open($ExpectedExecutablePath, 'Open', 'Read', 'Read')
    $resources.Add($executable)
    $executableHash = Get-StreamHash $executable
    if ($ExpectedExecutableSha256 -and $executableHash -ine $ExpectedExecutableSha256) {
        throw 'Executable hash mismatch.'
    }

    if ($UnauthorizedPid) {
        $other = [Aud09AclNative]::ProcessForQuery($UnauthorizedPid)
        $resources.Add($other)
        $otherToken = [Aud09AclNative]::QueryToken($other)
        $resources.Add($otherToken)
        $otherIdentity = [Aud09AclNative]::Identity($otherToken)
        $resources.Add($otherIdentity)
        $otherGroups = @($otherIdentity.Groups | ForEach-Object { $_.Value })
        if (-not [Aud09AclNative]::IsRunning($other) -or
            -not [Aud09AclNative]::IsStandardProcess($other) -or
            $otherIdentity.User.Value -in $allowedSids -or
            -not $otherIdentity.User.AccountDomainSid -or
            $otherIdentity.User.AccountDomainSid.Value -ne $accountSid.AccountDomainSid.Value -or
            @($otherGroups | Where-Object { $_ -in $allowedSids }).Count -ne 0 -or
            $AuthenticatedSid -notin $otherGroups -or $UsersSid -notin $otherGroups) {
            throw 'The negative test requires a separate authenticated standard-user token.'
        }
        foreach ($ancestor in 'C:\', $Parent) {
            # DELETE_CHILD can bypass DELETE on the child. WRITE_DAC/WRITE_OWNER
            # on the parent can allow the account to obtain DELETE_CHILD.
            $ancestorAccess = [Aud09AclNative]::EffectiveAccess(
                [Aud09AclNative]::ReadDescriptor($ancestors[$ancestor]), $otherToken
            )
            if ($ancestorAccess -band 0xD0040) {
                if ($Mode -in 'Apply', 'Verify') {
                    throw "The independent standard-user token can control or remove children of $ancestor."
                }
                Write-Warning "The independent standard-user token can control or remove children of $ancestor."
            }
        }
    }

    if ($BackupPath -ieq $ProtectedBackup) {
        $programData = [Aud09AclNative]::Pin('C:\ProgramData', $true, $false, $false)
        $resources.Add($programData)
        if ($otherToken -and ([Aud09AclNative]::EffectiveAccess(
            [Aud09AclNative]::ReadDescriptor($programData), $otherToken
        ) -band 0xD0040)) {
            throw 'The independent user can replace or control children of C:\ProgramData.'
        }
        foreach ($path in 'C:\ProgramData\IBD-AUD09-Private', 'C:\ProgramData\IBD-AUD09-Private\acl') {
            $custody = [Aud09AclNative]::Pin($path, $true, $false, $false)
            $resources.Add($custody)
            Assert-BackupCustody $custody ($path -eq 'C:\ProgramData\IBD-AUD09-Private')
        }
    }
    $backupHandle = [Aud09AclNative]::Pin($BackupPath, $false, $false, $true)
    $resources.Add($backupHandle)
    if ($BackupPath -ieq $ProtectedBackup) { Assert-BackupCustody $backupHandle $false }
    $backupFile = [IO.File]::Open($BackupPath, 'Open', 'Read', 'Read')
    $resources.Add($backupFile)
    if ($backupFile.Length -gt 65536) { throw 'Unexpected ACL backup length.' }
    $backupHash = Get-StreamHash $backupFile
    if ($ExpectedBackupSha256 -and $backupHash -ine $ExpectedBackupSha256) {
        throw 'ACL backup hash mismatch.'
    }
    $rootName = Split-Path -Leaf $Root
    $records = Read-BackupRecords $backupFile $rootName $Names

    $handles = @{}
    $handles[$Root] = [Aud09AclNative]::Pin($Root, $true, $mutating, $false)
    $resources.Add($handles[$Root])
    Assert-Inventory
    $paths = @(foreach ($name in $Names) { Join-Path $Root $name }) + @($Root)
    foreach ($path in $paths) {
        if ($path -ne $Root) {
            $handles[$path] = [Aud09AclNative]::Pin($path, $false, $mutating, $true)
            $resources.Add($handles[$path])
        }
        $before = Read-Descriptor $handles[$path]
        if (-not $before.Owner -or $before.Owner.Value -notin $allowedSids -or
            -not $before.Group -or -not $before.DiscretionaryAcl) {
            throw "Unexpected owner, group or DACL on $path."
        }
        $matchesBackup = Test-BackupDacl $before $path
        if ($mutating) {
            if ($Mode -eq 'Apply' -and -not $matchesBackup) {
                throw "The current DACL of $path does not match the reviewed recovery backup."
            }
            if (-not ([Aud09AclNative]::EffectiveAccess(
                [Aud09AclNative]::ReadDescriptor($handles[$path]), $callerToken
            ) -band 0x40000)) {
                throw "The operator lacks WRITE_DAC on $path."
            }
            if ($Mode -eq 'Apply') {
                $before.DiscretionaryAcl = New-RestrictedAcl ($path -eq $Root)
                Assert-Effective $before $path $true
            } else {
                $key = if ($path -eq $Root) { $rootName } else { "$rootName\$(Split-Path -Leaf $path)" }
                $before.DiscretionaryAcl = $records[$key].DiscretionaryAcl
                Assert-Effective $before $path $false
            }
        } elseif ($Mode -eq 'Verify') {
            Assert-Restricted $handles[$path] $path ($path -eq $Root)
        } else {
            $bytes = [byte[]]::new($before.BinaryLength)
            $before.GetBinaryForm($bytes, 0)
            [pscustomobject]@{
                Path = $path
                OwnerSid = $before.Owner.Value
                Protected = [bool]($before.ControlFlags -band 0x1000)
                BackupMatchesCurrent = $matchesBackup
                SqlTokenMask = '0x{0:X}' -f [Aud09AclNative]::EffectiveAccess($bytes, $sqlToken)
                NegativeTokenMask = if ($otherToken) {
                    '0x{0:X}' -f [Aud09AclNative]::EffectiveAccess($bytes, $otherToken)
                } else { 'Not checked' }
            }
        }
    }

    Assert-DatabaseUse
    if ($mutating) {
        foreach ($item in (Get-DaclPlan $Root $Names $records ($Mode -eq 'Restore'))) {
            $path = $item.Path
            Assert-SqlProcess
            Assert-Inventory
            [Aud09AclNative]::AssertPinned($handles[$path], $path, ($path -eq $Root), ($path -ne $Root))
            $current = Read-Descriptor $handles[$path]
            if (-not $current.Owner -or $current.Owner.Value -notin $allowedSids -or
                ($Mode -eq 'Apply' -and -not (Test-BackupDacl $current $path))) {
                throw "Owner or DACL changed since preflight on $path."
            }
            $inFlight = $path
            [Aud09AclNative]::WriteDacl($handles[$path], (Get-Bytes $item.Acl), $item.Protected)
            $changed.Add($path)
            if ($Mode -eq 'Apply') {
                Assert-Restricted $handles[$path] $path ($path -eq $Root)
            } elseif (-not (Test-BackupDacl (Read-Descriptor $handles[$path]) $path)) {
                throw "The restored DACL does not match the reviewed backup on $path."
            }
            $inFlight = $null
        }
        foreach ($path in $paths) {
            if ($Mode -eq 'Apply') {
                Assert-Restricted $handles[$path] $path ($path -eq $Root)
            } else {
                $restored = Read-Descriptor $handles[$path]
                if (-not (Test-BackupDacl $restored $path)) {
                    throw "The final DACL does not match the reviewed backup on $path."
                }
                Assert-Effective $restored $path $false
            }
        }
        Assert-DatabaseUse
    }
    Assert-Inventory
    Assert-SqlProcess
    [pscustomobject]@{
        Mode = $Mode
        SqlPid = $SqlPid
        SqlAccountSid = $identity.User.Value
        ProcessStartUtc = $startUtc
        ExecutableSha256 = $executableHash
        BackupSha256 = $backupHash
        ParentDaclSha256 = $parentHash
        DatabaseAndLogObserved = $true
        BackupEntries = $records.Count
        NegativeTokenChecked = [bool]$otherToken
    }
} catch {
    if ($changed.Count -gt 0 -or $inFlight) {
        Write-Warning "Partial ACL operation. Changed: $($changed -join ', '). Last attempted: $inFlight. Stop and reconcile before any follow-up."
    }
    throw
} finally {
    for ($index = $resources.Count - 1; $index -ge 0; $index--) {
        $resources[$index].Dispose()
    }
}
