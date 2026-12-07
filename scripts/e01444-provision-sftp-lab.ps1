[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][string] $EvidenceParent,
    [Parameter(Mandatory = $true)][switch] $AuthorizeProvision
)
Set-StrictMode -Version 2
$ErrorActionPreference = 'Stop'
if (-not $AuthorizeProvision) { throw 'ProvisionNotAuthorized' }
# Docker volume create is idempotent, not exclusive. Ancestor custody is also
# unproven. Never reach any filesystem or Docker operation until both are solved.
throw 'NO_GO:VolumeExclusivityAndEvidenceCustodyUnproven'
$docker = 'C:\Users\natan\AppData\Local\Programs\DockerDesktop\resources\bin\docker.exe'
$keygen = 'C:\Windows\System32\OpenSSH\ssh-keygen.exe'
$image = 'sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c'
function D([string[]] $a) {
    $value = & $docker --context desktop-linux @a
    if ($LASTEXITCODE -ne 0) { throw ('DockerFailed:' + $a[0]) }
    return $value
}
function Save-New([string] $path, [string] $content) {
    $bytes = [Text.UTF8Encoding]::new($false).GetBytes($content)
    $stream = [IO.File]::Open($path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'WindowsPowerShell51Required' }
if (!(Test-Path -LiteralPath $docker -PathType Leaf) -or !(Test-Path -LiteralPath $keygen -PathType Leaf)) { throw 'ExecutableMissing' }
if (@(Get-ChildItem Env: | Where-Object { $_.Name -match '^DOCKER_' }).Count) { throw 'DockerEnvironmentOverride' }
$context = & $docker context show
if ($LASTEXITCODE -ne 0 -or $context -cne 'desktop-linux') { throw 'ContextMismatch' }
$endpoint = & $docker context inspect desktop-linux --format '{{.Endpoints.docker.Host}}'
if ($LASTEXITCODE -ne 0 -or $endpoint -cne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw 'DockerEndpointMismatch' }
$version = D @('version', '--format', '{{.Server.Version}}')
if ([string]::IsNullOrWhiteSpace($version)) { throw 'DockerEngineUnavailable' }
$actualImage = D @('image', 'inspect', '--format', '{{.Id}}', $image)
if ($actualImage -cne $image) { throw 'ImageMismatch' }
if (@(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq 2223).Count) { throw 'PortAlreadyInUse' }
if (![IO.Path]::IsPathRooted($EvidenceParent) -or $EvidenceParent.StartsWith('\\') -or !(Test-Path -LiteralPath $EvidenceParent -PathType Container)) { throw 'InvalidEvidenceParent' }
$parent = (Get-Item -LiteralPath $EvidenceParent).FullName
$cursor = Get-Item -LiteralPath $parent
while ($null -ne $cursor) {
    if (($cursor.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { throw 'ReparsePointRejected' }
    $cursor = $cursor.Parent
}
$run = [guid]::NewGuid().ToString('N')
$prefix = 'ibd-e01444-' + $run
$network = $prefix + '-net'
$hosts = $prefix + '-hostkeys'
$keys = $prefix + '-keys'
$inbox = $prefix + '-inbox'
$name = $prefix + '-sftp'
$all = @((D @('network','ls','--format','{{.Name}}'))) + @((D @('volume','ls','--format','{{.Name}}'))) + @((D @('ps','-a','--format','{{.Names}}')))
foreach ($n in @($network,$hosts,$keys,$inbox,$name)) { if ($n -cin $all) { throw 'ResourceCollision' } }

# DACL protected at directory creation, restricted to the current identity and administrators.
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().User
$system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
$admins = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
$acl = [Security.AccessControl.DirectorySecurity]::new()
$acl.SetOwner($identity)
$acl.SetAccessRuleProtection($true, $false)
foreach ($sid in @($identity,$system,$admins)) {
    $rule = [Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
}
$root = Join-Path $parent $prefix
# CreateDirectoryW fails when the target exists; the DACL is applied at creation.
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class E01444Directory {
  [StructLayout(LayoutKind.Sequential)] public struct SA {
    public int Length; public IntPtr Descriptor; [MarshalAs(UnmanagedType.Bool)] public bool Inherit;
  }
  [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)]
  [return: MarshalAs(UnmanagedType.Bool)] public static extern bool CreateDirectoryW(string path, ref SA attributes);
}
'@
$descriptor = $acl.GetSecurityDescriptorBinaryForm()
$memory = [Runtime.InteropServices.Marshal]::AllocHGlobal($descriptor.Length)
try {
    [Runtime.InteropServices.Marshal]::Copy($descriptor, 0, $memory, $descriptor.Length)
    $attributes = [E01444Directory+SA]::new()
    $attributes.Length = [Runtime.InteropServices.Marshal]::SizeOf($attributes)
    $attributes.Descriptor = $memory
    if (-not [E01444Directory]::CreateDirectoryW($root, [ref]$attributes)) {
        throw (New-Object ComponentModel.Win32Exception([Runtime.InteropServices.Marshal]::GetLastWin32Error()))
    }
} finally { [Runtime.InteropServices.Marshal]::FreeHGlobal($memory) }
$actualAcl = Get-Acl -LiteralPath $root
$sections = [Security.AccessControl.AccessControlSections]::Owner -bor [Security.AccessControl.AccessControlSections]::Access
if (-not $actualAcl.AreAccessRulesProtected -or
    $actualAcl.GetSecurityDescriptorSddlForm($sections) -cne $acl.GetSecurityDescriptorSddlForm($sections)) { throw 'EvidenceAclMismatch' }
$journalPath = Join-Path $root 'resources.txt'
Save-New $journalPath ('run_id=' + $run + "`n")
function Record([string] $entry) {
    $stream = [IO.File]::Open($journalPath, [IO.FileMode]::Append, [IO.FileAccess]::Write, [IO.FileShare]::Read)
    try { $b = [Text.Encoding]::UTF8.GetBytes($entry + "`n"); $stream.Write($b,0,$b.Length); $stream.Flush($true) } finally { $stream.Dispose() }
}
$private = Join-Path $root 'client_ed25519'
& $keygen -q -t ed25519 -N '""' -f $private
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath "$private.pub" -PathType Leaf)) { throw 'ClientKeyGenerationFailed' }
$pub = (Get-Content -LiteralPath "$private.pub" -Raw).Trim()
if ($pub -cnotmatch '^ssh-ed25519 [A-Za-z0-9+/=]+(?: [^\r\n]*)?$') { throw 'InvalidClientPublicKey' }
$clientBlob = ($pub -split ' ')[1]

# The sole SFTP container initializes its three fresh volumes, then execs sshd.
$init = @'
set -eu
fail() { echo E01444_INIT_FAILED >&2; exit 1; }
for d in /etc/ibd-sftp/hostkeys /etc/ibd-sftp/authorized_keys /srv/sftp/inbox; do
  test -d $d && test ! -L $d || fail
  entries=$(find $d -mindepth 1 -maxdepth 1 -print -quit) || fail
  test x$entries = x || fail
done
umask 077
chmod 0700 /etc/ibd-sftp/hostkeys
chmod 0755 /etc/ibd-sftp/authorized_keys
chown 10003:10003 /srv/sftp/inbox
chmod 0750 /srv/sftp/inbox
ssh-keygen -q -t ed25519 -N '' -f /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key
chmod 0600 /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key
chmod 0644 /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key.pub
( set -C; printf 'ssh-ed25519 %s\n' $LAB_CLIENT_BLOB > /etc/ibd-sftp/authorized_keys/ibd-sftp-lab )
chmod 0644 /etc/ibd-sftp/authorized_keys/ibd-sftp-lab
/usr/sbin/sshd -t -f /etc/ibd-sftp/sshd_config
exec /usr/sbin/sshd -D -e -f /etc/ibd-sftp/sshd_config
'@
# The script runs inside Linux; PowerShell here-strings may contain CRLF.
$init = $init.Replace("`r`n", "`n")

$createdId = $null
$startAttempted = $false
try {
    $netId = D @('network','create','--driver','bridge','--label',"ibd.lab=$prefix",$network)
    if ($netId -cnotmatch '^[0-9a-f]{64}$') { throw 'NetworkIdentityMismatch' }
    Record ('network_id=' + $netId)
    $net = @((D @('network','inspect',$netId) | ConvertFrom-Json))[0]
    if ($net.Id -cne $netId -or $net.Name -cne $network -or $net.Driver -cne 'bridge' -or $net.Internal -or $net.Labels.'ibd.lab' -cne $prefix) { throw 'NetworkConfigurationMismatch' }
    foreach ($n in @($hosts,$keys,$inbox)) {
        $v = D @('volume','create','--driver','local','--label',"ibd.lab=$prefix",$n)
        if ($v -cne $n) { throw 'VolumeIdentityMismatch' }
        Record ('volume=' + $v)
        $vi = @((D @('volume','inspect',$n) | ConvertFrom-Json))[0]
        if ($vi.Name -cne $n -or $vi.Driver -cne 'local' -or $vi.Labels.'ibd.lab' -cne $prefix) { throw 'VolumeConfigurationMismatch' }
    }
    $createdId = D @('create','--name',$name,'--label',"ibd.lab=$prefix",'--network',$network,
        '--restart','no','--publish','127.0.0.1:2223:2222/tcp','--read-only',
        '--cap-drop','ALL','--cap-add','CHOWN','--cap-add','DAC_OVERRIDE','--cap-add','FOWNER',
        '--cap-add','SETUID','--cap-add','SETGID','--cap-add','SYS_CHROOT',
        '--security-opt','no-new-privileges:true','--tmpfs','/run/sshd:rw,nosuid,nodev,noexec,size=1m,mode=0755',
        '--mount',"type=volume,source=$hosts,target=/etc/ibd-sftp/hostkeys,volume-nocopy",
        '--mount',"type=volume,source=$keys,target=/etc/ibd-sftp/authorized_keys,volume-nocopy",
        '--mount',"type=volume,source=$inbox,target=/srv/sftp/inbox,volume-nocopy",
        '--env',"LAB_CLIENT_BLOB=$clientBlob",'--entrypoint','/bin/sh',$image,'-c',$init)
    if ($createdId -cnotmatch '^[0-9a-f]{64}$') { throw 'InvalidContainerId' }
    Record ('container_id=' + $createdId)
    $manifest = [ordered]@{ run_id=$run; image=$image; network_id=$netId; volumes=@($hosts,$keys,$inbox); container_name=$name; container_id=$createdId }
    Save-New (Join-Path $root 'manifest.json') (($manifest | ConvertTo-Json -Depth 4) + "`n")
    $c = @((D @('inspect',$createdId) | ConvertFrom-Json))[0]
    if ($c.Id -cne $createdId -or $c.Image -cne $image -or $c.Name -cne ('/' + $name) -or
        $c.HostConfig.RestartPolicy.Name -cne 'no' -or $c.Config.Labels.'ibd.lab' -cne $prefix) { throw 'ContainerConfigurationMismatch' }
    $binding = @($c.HostConfig.PortBindings.'2222/tcp')
    if ($binding.Count -ne 1 -or $binding[0].HostIp -cne '127.0.0.1' -or $binding[0].HostPort -cne '2223' -or @($c.HostConfig.PortBindings.PSObject.Properties).Count -ne 1) { throw 'BindingMismatch' }
    if (!$c.HostConfig.ReadonlyRootfs -or $c.HostConfig.Privileged -or @($c.Mounts).Count -ne 3 -or
        $c.NetworkSettings.Networks.$network.NetworkID -cne $netId) { throw 'ContainerIsolationMismatch' }
    $mounts = @{
        '/etc/ibd-sftp/hostkeys' = $hosts
        '/etc/ibd-sftp/authorized_keys' = $keys
        '/srv/sftp/inbox' = $inbox
    }
    foreach ($dest in $mounts.Keys) {
        $match = @($c.Mounts | Where-Object { $_.Destination -ceq $dest -and $_.Type -ceq 'volume' -and $_.Name -ceq $mounts[$dest] -and $_.RW })
        if ($match.Count -ne 1) { throw 'ContainerMountMismatch' }
    }
    $startAttempted = $true
    $null = D @('start',$createdId)
    Record 'container_started=true'
    $running = @((D @('inspect',$createdId) | ConvertFrom-Json))[0]
    $published = @($running.NetworkSettings.Ports.'2222/tcp')
    if (!$running.State.Running -or $published.Count -ne 1 -or $published[0].HostIp -cne '127.0.0.1' -or $published[0].HostPort -cne '2223') { throw 'EffectiveBindingMismatch' }
    $listeners = @(Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq 2223)
    if ($listeners.Count -ne 1 -or $listeners[0].LocalAddress -cne '127.0.0.1') { throw 'WindowsListenerMismatch' }
    # Obtain the public key directly from the dedicated volume, never by SSH.
    $public = $null
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $candidate = & $docker --context desktop-linux exec $createdId cat /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key.pub 2>$null
        if ($LASTEXITCODE -eq 0) { $public = $candidate; break }
        Start-Sleep -Milliseconds 250
    }
    if (@($public).Count -ne 1 -or $public -cnotmatch '^ssh-ed25519 [A-Za-z0-9+/=]+(?: .*)?$') { throw 'ServerPublicKeyUnavailable' }
    $derived = D @('exec',$createdId,'ssh-keygen','-y','-f','/etc/ibd-sftp/hostkeys/ssh_host_ed25519_key')
    $publicFields = $public -split ' '
    $derivedFields = $derived -split ' '
    if ($derivedFields.Count -lt 2 -or $publicFields[0] -cne $derivedFields[0] -or $publicFields[1] -cne $derivedFields[1]) { throw 'HostKeyPairMismatch' }
    $metadata = D @('exec',$createdId,'stat','-c','%u:%g:%a',
        '/etc/ibd-sftp/hostkeys','/etc/ibd-sftp/hostkeys/ssh_host_ed25519_key',
        '/etc/ibd-sftp/authorized_keys','/etc/ibd-sftp/authorized_keys/ibd-sftp-lab','/srv/sftp/inbox')
    if (($metadata -join ',') -cne '0:0:700,0:0:600,0:0:755,0:0:644,10003:10003:750') { throw 'VolumePermissionsMismatch' }
    $sshConfig = @(D @('exec',$createdId,'/usr/sbin/sshd','-T','-f','/etc/ibd-sftp/sshd_config','-C','user=ibd-sftp-lab,host=localhost,addr=127.0.0.1'))
    foreach ($line in @('port 2222','allowusers ibd-sftp-lab','passwordauthentication no',
            'pubkeyauthentication yes','chrootdirectory /srv/sftp',
            'forcecommand internal-sftp -d /inbox -u 0027')) {
        if (@($sshConfig | Where-Object { $_ -ceq $line }).Count -ne 1) { throw 'EffectiveSshConfigurationMismatch' }
    }
    $known = Join-Path $root 'known_hosts'
    Save-New $known ('[127.0.0.1]:2223 ' + $publicFields[0] + ' ' + $publicFields[1] + "`n")
    $fingerprint = & $keygen -lf $known -E sha256
    if ($LASTEXITCODE -ne 0 -or $fingerprint -notmatch 'SHA256:[A-Za-z0-9+/]{43}') { throw 'HostFingerprintInvalid' }
    Save-New (Join-Path $root 'host-fingerprint.txt') ($Matches[0] + "`n")
    Write-Output ('Prepared; independently approve host fingerprint: ' + $Matches[0])
    Write-Output ('Manifest: ' + (Join-Path $root 'manifest.json'))
} catch {
    $primaryFailure = $_
    Write-Warning ('Provision incomplete. Preserve all resources and evidence in ' + $root)
    if ($createdId -and $createdId -cmatch '^[0-9a-f]{64}$') {
        if ($startAttempted) {
            try {
                $null = D @('stop','--time','10',$createdId)
                Record 'safety_stop=returned_success'
            } catch {
                Write-Warning 'Safety stop failed or could not be recorded; manual reconciliation is required.'
            }
        }
        Write-Warning ('Inspect and reconcile only container ID ' + $createdId + '; no resources were removed.')
    }
    throw $primaryFailure
}
