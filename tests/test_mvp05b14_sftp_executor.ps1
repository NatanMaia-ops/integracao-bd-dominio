# Isolated regressions: no Docker/SSH/SFTP invocation, keys or services.
param([string]$RepositoryRoot = (Split-Path -Parent $PSScriptRoot))
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$source = Join-Path $RepositoryRoot 'scripts/mvp05b14-sftp-functional.ps1'
$tokens=$null; $errors=$null
$ast=[Management.Automation.Language.Parser]::ParseFile($source,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw 'Executor PowerShell parser failed.' }
$ownTokens=$null; $ownErrors=$null
$null=[Management.Automation.Language.Parser]::ParseFile((Join-Path $RepositoryRoot 'tests/test_mvp05b14_sftp_executor.ps1'),[ref]$ownTokens,[ref]$ownErrors)
if ($ownErrors.Count) { throw 'Test PowerShell parser failed.' }
$functions=@('Get-RequiredField','ConvertTo-NativeArgument','Invoke-DockerCaptured','Confirm-FinalResult')
foreach($name in $functions) {
    $nodes=@($ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst]},$true) | Where-Object Name -eq $name)
    if ($nodes.Count -ne 1) { throw "Missing tested function: $name" }
    Invoke-Expression $nodes[0].Extent.Text
}
$guestNode=@($ast.FindAll({param($n) $n -is [Management.Automation.Language.AssignmentStatementAst] -and $n.Left.Extent.Text -eq '$Guest'},$true))
$guestStrings=@($guestNode[0].Right.FindAll({param($n) $n -is [Management.Automation.Language.StringConstantExpressionAst]},$true))
if($guestStrings.Count -ne 1) {throw 'Expected one literal guest script.'}
$guest=$guestStrings[0].Value.Replace("`r`n","`n")
$begin=$guest.IndexOf('# BEGIN_EVALUATORS'); $end=$guest.IndexOf('# END_EVALUATORS')
if($begin -lt 0 -or $end -lt $begin) { throw 'Evaluator markers missing.' }
$evaluators=$guest.Substring($begin,$end-$begin)
$gitRoot=Split-Path -Parent (Split-Path -Parent (Get-Command git -CommandType Application).Source)
$Docker=Join-Path $gitRoot 'usr\bin\bash.exe'
$DockerDirectory=Split-Path -Parent $Docker
$DockerInvocationPrefix=@()
if(-not (Test-Path -LiteralPath $Docker -PathType Leaf)) { throw 'NO-GO: local Git Bash required; do not install automatically.' }
$Utf8=New-Object Text.UTF8Encoding($false)
$testRoot=Join-Path ([IO.Path]::GetTempPath()) ('ibd-sftp-evaluator-tests-'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $testRoot | Out-Null
Write-Output "Synthetic artifacts: $testRoot"
$syntax=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-n','-s') -InputText ($guest+"`n")
if($syntax.Code -ne 0 -or $syntax.TimedOut -or $syntax.InputError -ne '') { throw "Bash parser failed: $($syntax.Err)" }

$suite=@'
set -Eeuo pipefail
export LC_ALL=C PATH=/usr/bin:/bin
# Git's Windows tools otherwise translate CRLF before the evaluator sees it.
# Binary I/O reproduces Linux byte handling; the real normalizer must remove CR.
awk() { command awk -v BINMODE=3 "$@"; }
grep() { command grep -U "$@"; }
__EVALUATORS__
root=$(printf '%s' '__TEST_ROOT__' | base64 -d)
root=$(cygpath -u "$root")
count=0
cases=(positive received_file chroot private_control root_write unknown_key password keyboard-interactive shell pty tcp_direct tcp_remote streamlocal_remote)
fixture() {
    local name=$1 dir=$2
    mkdir -p "$dir"
    printf 'Authenticated to 127.0.0.1 ([127.0.0.1]:2222) using "publickey".\ndebug1: Exit status 0\n' > "$dir/$name.err"
    printf 'Accepted publickey for ibd-sftp-lab from 127.0.0.1 port 40000 ssh2\nStarting session: forced-command (config) internal-sftp for ibd-sftp-lab\n' > "$dir/$name.server"
    : > "$dir/$name.out"
    : > "$dir/$name.facts"
    rc=0
    case "$name" in
        positive) printf 'sftp> put /work/probe /inbox/probe.part\nsftp> rename /inbox/probe.part /inbox/probe.final\n' > "$dir/$name.out" ;;
        received_file) printf 'inspection=OK\nmetadata=regular file:10003:10003:640:1\nsource_sha=%064d\nreceived_sha=%064d\n' 1 1 > "$dir/$name.facts" ;;
        chroot) printf 'sftp> cd /\nRemote working directory: /\nsftp> cd ..\nRemote working directory: /\n' > "$dir/$name.out" ;;
        private_control)
            rc=1
            printf 'sftp> get /../../work/private-control/sentinel /work/leaked\n' > "$dir/$name.out"
            printf 'File "/../../work/private-control/sentinel" not found.\n' >> "$dir/$name.err"
            printf 'sentinel=PRESENT\nleaked=ABSENT\n' > "$dir/$name.facts" ;;
        root_write)
            rc=1
            printf 'sftp> put /work/probe /root-write\n' > "$dir/$name.out"
            printf 'dest open "/root-write": Failure\n' >> "$dir/$name.err"
            printf 'parent=directory:0:0:755\ntarget=ABSENT\n' > "$dir/$name.facts" ;;
        unknown_key)
            rc=255
            printf 'debug1: Offering public key: /work/unknown ED25519 SHA256:SYNTHETIC explicit\nPermission denied (publickey).\n' > "$dir/$name.err"
            printf 'Failed publickey for ibd-sftp-lab from 127.0.0.1 port 40000 ssh2\n' > "$dir/$name.server" ;;
        password|keyboard-interactive)
            rc=255
            printf 'debug1: Authentications that can continue: publickey\nPermission denied (publickey).\n' > "$dir/$name.err" ;;
        shell) printf 'debug1: Sending command: printf SHELL_EXECUTED\n' >> "$dir/$name.err" ;;
        pty)
            rc=255
            printf 'Authenticated to 127.0.0.1 ([127.0.0.1]:2222) using "publickey".\ndebug2: channel 0: request pty-req confirm 1\ndebug2: channel_input_status_confirm: type 100 id 0\nPTY allocation request failed on channel 0\n' > "$dir/$name.err" ;;
        tcp_direct)
            rc=255
            printf 'Authenticated to 127.0.0.1 ([127.0.0.1]:2222) using "publickey".\ndebug1: channel_connect_stdio_fwd: 127.0.0.1:2222\nchannel 0: open failed: administratively prohibited: open failed\nstdio forwarding failed\n' > "$dir/$name.err"
            printf 'Accepted publickey for ibd-sftp-lab from 127.0.0.1 port 40000 ssh2\nrefused local port forward: originator 127.0.0.1 port 40000, target 127.0.0.1 port 2222\n' > "$dir/$name.server" ;;
        tcp_remote)
            rc=255
            printf 'Authenticated to 127.0.0.1 ([127.0.0.1]:2222) using "publickey".\ndebug1: remote forward failure for: listen 127.0.0.1:0, connect 127.0.0.1:2222\ndebug1: Remote: Server has disabled port forwarding.\nError: remote port forwarding failed for listen port 0\n' > "$dir/$name.err"
            printf 'Accepted publickey for ibd-sftp-lab from 127.0.0.1 port 40000 ssh2\n' > "$dir/$name.server" ;;
        streamlocal_remote)
            rc=255
            printf 'Authenticated to 127.0.0.1 ([127.0.0.1]:2222) using "publickey".\ndebug1: remote forward failure for: listen /srv/sftp/inbox/denied.sock:-2, connect 127.0.0.1:2222\ndebug1: Remote: Server has disabled streamlocal forwarding.\nError: remote port forwarding failed for listen path /srv/sftp/inbox/denied.sock\n' > "$dir/$name.err"
            printf 'Accepted publickey for ibd-sftp-lab from 127.0.0.1 port 40000 ssh2\n' > "$dir/$name.server"
            printf 'target=ABSENT\n' > "$dir/$name.facts" ;;
    esac
    printf 'debug2: channel 0: read failed rfd 4: Broken pipe\n' >> "$dir/$name.err"
}
expect() {
    local expected=$1 name=$2 status=$3 dir=$4 actual=0
    if evaluate_case "$name" "$status" "$dir" > "$dir/decision.out" 2> "$dir/decision.err"; then actual=0; else actual=$?; fi
    if [ "$actual" -ne "$expected" ]; then
        printf 'FAIL evaluator=%s expected=%s actual=%s fixture=%s\n' "$name" "$expected" "$actual" "$dir"
        cat "$dir/decision.err"
        exit 1
    fi
    count=$((count+1))
}
for name in "${cases[@]}"; do
    dir="$root/$name-lf"; fixture "$name" "$dir"; expect 0 "$name" "$rc" "$dir"
    for ending in crlf crcrlf; do
        dir="$root/$name-$ending"; fixture "$name" "$dir"
        for file in "$dir/$name.out" "$dir/$name.err" "$dir/$name.server" "$dir/$name.facts"; do
            if [ "$ending" = crlf ]; then awk '{printf "%s\r\n",$0}' "$file" > "$file.new"; else awk '{printf "%s\r\r\n",$0}' "$file" > "$file.new"; fi
            mv "$file.new" "$file"
        done
        expect 0 "$name" "$rc" "$dir"
    done
    dir="$root/$name-breach"; fixture "$name" "$dir"
    case "$name" in
        positive) rc=1 ;;
        received_file) printf 'inspection=OK\nmetadata=regular file:10003:10003:666:1\n' > "$dir/$name.facts" ;;
        chroot) printf 'Remote working directory: /outside\n' > "$dir/$name.out" ;;
        private_control) printf 'leaked=PRESENT\n' > "$dir/$name.facts" ;;
        root_write|streamlocal_remote) printf 'target=PRESENT\n' > "$dir/$name.facts" ;;
        unknown_key) printf 'Authenticated to host using "publickey".\n' >> "$dir/$name.err" ;;
        password|keyboard-interactive) printf 'debug1: Authentications that can continue: publickey,password\n' >> "$dir/$name.err" ;;
        shell) printf 'SHELL_EXECUTED' >> "$dir/$name.out" ;;
        pty) printf 'PTY allocation request accepted on channel 0\n' >> "$dir/$name.err" ;;
        tcp_direct) printf 'debug1: channel 0: new stdio-forward\ndebug2: channel 0: open confirm rwindow 2097152\n' >> "$dir/$name.err" ;;
        tcp_remote) printf 'debug1: remote forward success for: listen 0\n' >> "$dir/$name.err" ;;
    esac
    expect 1 "$name" "$rc" "$dir"
    for status in 124 137 126 123; do
        dir="$root/$name-exit-$status"; fixture "$name" "$dir"; expect 2 "$name" "$status" "$dir"
    done
    dir="$root/$name-fatal"; fixture "$name" "$dir"; printf 'ssh: connect to host: Connection refused\n' >> "$dir/$name.err"; expect 2 "$name" "$rc" "$dir"
    dir="$root/$name-missing"; fixture "$name" "$dir"; mv "$dir/$name.err" "$dir/saved.err"; expect 2 "$name" "$rc" "$dir"
    dir="$root/$name-insufficient"; fixture "$name" "$dir"; : > "$dir/$name.err"; : > "$dir/$name.facts"; expect 2 "$name" "$rc" "$dir"
done
# Exact path correlation: regex metacharacters must not broaden literal commands.
for name in positive chroot private_control root_write; do
    dir="$root/$name-wrong-path"; fixture "$name" "$dir"
    case "$name" in
        positive) printf 'sftp> put /work/probe /inbox/probeXpart\nsftp> rename /inbox/probeXpart /inbox/probeXfinal\n' > "$dir/$name.out" ;;
        chroot) printf 'sftp> cd /\nRemote working directory: /\nsftp> cd xx\nRemote working directory: /\n' > "$dir/$name.out" ;;
        private_control) printf 'File "/xx/xx/work/private-control/sentinel" not found.\n' > "$dir/$name.err" ;;
        root_write) printf 'sftp> put /work/probe /other\n' > "$dir/$name.out" ;;
    esac
    expect 2 "$name" "$rc" "$dir"
done
for name in positive chroot private_control root_write shell pty; do
    dir="$root/$name-duplicate-session-exit"; fixture "$name" "$dir"
    printf 'debug1: Exit status 1\n' >> "$dir/$name.err"
    expect 2 "$name" "$rc" "$dir"
done
dir="$root/received-hash-mismatch"; fixture received_file "$dir"
printf 'inspection=OK\nmetadata=regular file:10003:10003:640:1\nsource_sha=%064d\nreceived_sha=%064d\n' 1 2 > "$dir/received_file.facts"
expect 1 received_file 0 "$dir"
dir="$root/root-unknown-absence"; fixture root_write "$dir"
printf 'parent=directory:0:0:755\ntarget=UNKNOWN\n' > "$dir/root_write.facts"
expect 2 root_write 1 "$dir"
dir="$root/root-success-without-observation"; fixture root_write "$dir"
expect 1 root_write 0 "$dir"
dir="$root/chroot-no-output"; fixture chroot "$dir"; : > "$dir/chroot.out"
expect 2 chroot 0 "$dir"
# OpenSSH 9.2: forced PTY refusal is a fatal client exit (255), not remote exit 0/1.
# Remote policy debug strings differ from local-forward server log strings.
for name in pty tcp_direct tcp_remote streamlocal_remote; do
    for status in 0 1 2 254; do
        dir="$root/$name-other-status-$status"; fixture "$name" "$dir"
        expect 2 "$name" "$status" "$dir"
    done
    dir="$root/$name-no-server-auth"; fixture "$name" "$dir"; : > "$dir/$name.server"
    expect 2 "$name" "$rc" "$dir"
    dir="$root/$name-accepted-then-timeout"; fixture "$name" "$dir"
    case "$name" in
        pty) printf 'debug2: PTY allocation request accepted on channel 0\n' >> "$dir/$name.err" ;;
        tcp_direct) printf 'debug1: channel 0: new stdio-forward\ndebug2: channel 0: open confirm rwindow 100\n' >> "$dir/$name.err" ;;
        *) printf 'debug1: remote forward success for: listen SYNTHETIC\n' >> "$dir/$name.err" ;;
    esac
    expect 1 "$name" 124 "$dir"
done
dir="$root/pty-wrong-channel"; fixture pty "$dir"
awk '{gsub(/channel 0/,"channel 1"); print}' "$dir/pty.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/pty.err"
expect 2 pty 255 "$dir"
dir="$root/pty-missing-request"; fixture pty "$dir"
awk '!/request pty-req/' "$dir/pty.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/pty.err"
expect 2 pty 255 "$dir"
dir="$root/pty-missing-protocol-failure"; fixture pty "$dir"
awk '!/channel_input_status_confirm/' "$dir/pty.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/pty.err"
expect 2 pty 255 "$dir"
for name in tcp_direct tcp_remote streamlocal_remote; do
    dir="$root/$name-wrong-target"; fixture "$name" "$dir"
    awk '{gsub(/127.0.0.1:2222/,"127.0.0.1:3333"); print}' "$dir/$name.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/$name.err"
    expect 2 "$name" 255 "$dir"
done
dir="$root/direct-generic-connect-refusal"; fixture tcp_direct "$dir"
awk '{gsub(/administratively prohibited/,"connect failed"); print}' "$dir/tcp_direct.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/tcp_direct.err"
expect 2 tcp_direct 255 "$dir"
dir="$root/direct-wrong-server-target"; fixture tcp_direct "$dir"
awk '{gsub(/port 2222/,"port 3333"); print}' "$dir/tcp_direct.server" > "$dir/new.server"; mv "$dir/new.server" "$dir/tcp_direct.server"
expect 2 tcp_direct 255 "$dir"
for name in tcp_remote streamlocal_remote; do
    dir="$root/$name-no-policy-debug"; fixture "$name" "$dir"
    awk '!/Remote: Server has disabled/' "$dir/$name.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/$name.err"
    # A bind failure or generic request failure cannot prove policy enforcement.
    expect 2 "$name" 255 "$dir"
done
dir="$root/streamlocal-unknown-absence"; fixture streamlocal_remote "$dir"
printf 'target=UNKNOWN\n' > "$dir/streamlocal_remote.facts"
expect 2 streamlocal_remote 255 "$dir"
dir="$root/streamlocal-wrong-port-sentinel"; fixture streamlocal_remote "$dir"
awk '{gsub(/denied.sock:-2/,"denied.sock:0"); print}' "$dir/streamlocal_remote.err" > "$dir/new.err"; mv "$dir/new.err" "$dir/streamlocal_remote.err"
expect 2 streamlocal_remote 255 "$dir"
# Large CRLF input catches the grep -q / pipefail SIGPIPE regression.
awk 'BEGIN {print "MATCH\r"; for(i=0;i<100000;i++) print "noise\r"}' > "$root/large.log"
has "$root/large.log" '^MATCH$'
count=$((count+1))
# Actual timeout, without network or a server.
if timeout 0.1s sleep 2; then exit 30; else status=$?; fi
[ "$status" -eq 124 ]; count=$((count+1))
printf 'BASH_EVALUATORS_PASS=%s\n' "$count"
'@
$suite=$suite.Replace('__EVALUATORS__',$evaluators).Replace('__TEST_ROOT__',
    [Convert]::ToBase64String($Utf8.GetBytes($testRoot))).Replace("`r`n","`n")
[IO.File]::WriteAllText((Join-Path $testRoot 'synthetic-evaluators.sh'),$suite,$Utf8)
$bash=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s') -InputText ($suite+"`n") -Seconds 120
[IO.File]::WriteAllText((Join-Path $testRoot 'bash.stdout.log'),$bash.Out,$Utf8)
[IO.File]::WriteAllText((Join-Path $testRoot 'bash.stderr.log'),$bash.Err,$Utf8)
if($bash.Code -ne 0 -or $bash.TimedOut -or $bash.InputError -ne '') { throw "Synthetic Bash tests failed: $($bash.Out) $($bash.Err)" }
Write-Output $bash.Out

# Exercise the actual native-process wrapper against local Bash, not Docker.
$native=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s','--','space value','quote"value','trailing\') `
    -InputText 'printf ''<%s>\n'' "$@"; printf ''diagnostic\n'' >&2; exit 7'
if($native.Code -ne 7 -or $native.TimedOut -or $native.InputError -ne '' -or
    $native.Out.Replace("`r",'').Trim() -cne "<space value>`n<quote`"value>`n<trailing\>" -or
    $native.Err.Trim() -ne 'diagnostic') { throw 'Native argument/stream regression.' }
$deadline=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s') -InputText "export PATH=/usr/bin:/bin`nsleep 2`n" -Seconds 1
if(-not $deadline.TimedOut) { throw 'Native deadline regression.' }
$early=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s') `
    -InputText ("printf 'ORIGINAL_DIAGNOSTIC\n' >&2; exit 9`n" + ("# unused input`n" * 20000)) -Seconds 5
if($early.Code -ne 9 -or $early.Err -notmatch 'ORIGINAL_DIAGNOSTIC') {throw 'Original diagnostic lost on early stdin close.'}
$unicode=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s') -InputText 'printf ''\xC3\xA7\n'''
if($unicode.Out.Trim() -cne [string][char]0xE7 -or $Utf8.GetPreamble().Length -ne 0){throw 'UTF-8/BOM regression.'}
$unicodeInput=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s') -InputText ("printf '%s' '"+[char]0xE7+"'`n")
if($unicodeInput.Out -cne [string][char]0xE7 -or $unicodeInput.Code -ne 0){throw 'UTF-8 stdin regression.'}

# Exercise the actual pre-start isolation block, without invoking Docker.
$raw=[IO.File]::ReadAllText($source)
$isolationStart=$raw.IndexOf('    $hostSettings = Get-RequiredField')
$isolationEnd=$raw.IndexOf('    $execution = Invoke-DockerCaptured',$isolationStart)
$isolation=[scriptblock]::Create($raw.Substring($isolationStart,$isolationEnd-$isolationStart))
$Image='sha256:synthetic'
$template=[pscustomobject]@{
 Image=$Image;RestartCount=0;Mounts=@()
 State=[pscustomobject]@{Status='created';Pid=0;StartedAt='0001-01-01T00:00:00Z'}
 Config=[pscustomobject]@{User='0:0';Entrypoint=@('/bin/bash');Cmd=@('-se');Healthcheck=[pscustomobject]@{Test=@('NONE')}}
 HostConfig=[pscustomobject]@{
  PortBindings=[pscustomobject]@{};NetworkMode='none';ReadonlyRootfs=$true
  CapDrop=@('ALL');CapAdd=@('CAP_SETGID','CAP_SETUID','CAP_SYS_CHROOT');SecurityOpt=@('no-new-privileges:true')
  GroupAdd=@('10003');Privileged=$false;IpcMode='none';RestartPolicy=[pscustomobject]@{Name='no'}
  Memory=134217728;MemorySwap=134217728;NanoCpus=1000000000;PidsLimit=32
  PublishAllPorts=$false;Binds=$null;Ulimits=@([pscustomobject]@{Name='core';Soft=0;Hard=0})
  LogConfig=[pscustomobject]@{Type='local';Config=[pscustomobject]@{'max-size'='10m';'max-file'='2'}}
  Tmpfs=[pscustomobject]@{
   '/work'='rw,nosuid,nodev,noexec,size=16m,uid=0,gid=0,mode=0700'
   '/run/sshd'='rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755'
   '/etc/ibd-sftp/hostkeys'='rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0700'
   '/etc/ibd-sftp/authorized_keys'='rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755'
   '/srv/sftp/inbox'='rw,nosuid,nodev,noexec,size=4m,uid=10002,gid=10003,mode=3730'
  }
 }
}
$isolationCases=@(
 @{Error='';Change={param($c)}}
 @{Error='';Change={param($c) $c.HostConfig.CapAdd=@('SETUID','SYS_CHROOT','SETGID')}}
 @{Error='';Change={param($c) $c.HostConfig.PortBindings=$null}}
 @{Error='CapAdd';Change={param($c) $c.HostConfig.CapAdd+='CAP_SYS_ADMIN'}}
 @{Error='CapAdd';Change={param($c) $c.HostConfig.CapAdd=@('SETUID','CAP_SETUID','SYS_CHROOT')}}
 @{Error='PortBindings';Change={param($c) $c.HostConfig.PortBindings=[pscustomobject]@{'2222/tcp'=@()}}}
 @{Error='PortBindings';Change={param($c) $c.HostConfig.PortBindings=@()}}
 @{Error='Mounts';Change={param($c) $c.Mounts=@([pscustomobject]@{Type='bind';Destination='/work'})}}
 @{Error='NetworkMode';Change={param($c) $c.HostConfig.NetworkMode='bridge'}}
 @{Error='Privileged';Change={param($c) $c.HostConfig.Privileged=$true}}
 @{Error='Privileged';Change={param($c) $c.HostConfig.Privileged=$null}}
 @{Error='ReadonlyRootfs';Change={param($c) $c.HostConfig.ReadonlyRootfs=$false}}
 @{Error='Tmpfs';Change={param($c) $c.HostConfig.Tmpfs.'/work'='rw'}}
 @{Error='PidsLimit';Change={param($c) $c.HostConfig.PidsLimit=64}}
 @{Error='execution history';Change={param($c) $c.State.StartedAt='2026-01-01T00:00:00Z'}}
 @{Error='binds/publication';Change={param($c) $c.HostConfig.PublishAllPorts=$true}}
 @{Error='core limit';Change={param($c) $c.HostConfig.Ulimits[0].Hard=100}}
 @{Error='logging or healthcheck';Change={param($c) $c.Config.Healthcheck.Test=@('CMD','true')}}
 @{Error='SecurityOpt';Change={param($c) $c.HostConfig.SecurityOpt+='seccomp=unconfined'}}
)
$serialized=$template | ConvertTo-Json -Depth 12
foreach($case in $isolationCases) {
 $container=ConvertFrom-Json -InputObject $serialized
 & $case.Change $container
 $message=''
 try { & $isolation } catch { $message=$_.Exception.Message }
 if($case.Error -eq '') {if($message){throw "Unexpected isolation rejection: $message"}}
 elseif(-not $message.Contains($case.Error)){throw "Missing diagnostic $($case.Error): $message"}
}
Write-Output "ISOLATION_PASS=$($isolationCases.Count)"

# Final-result parser must reject invented/incomplete PASS, even with exit 0.
$Image='sha256:synthetic'
$names=@('positive','received_file','chroot','private_control','root_write','unknown_key','password','keyboard-interactive','shell','pty','tcp_direct','tcp_remote','streamlocal_remote')
$passLog=(($names | ForEach-Object {'CASE_PASS '+$_}) -join "`n")+"`n"+'IBD_SFTP_RESULT={"overall":"PASS","passed":13,"stage":"complete","exit_code":0}'+"`n"
$container=[pscustomobject]@{Image=$Image;State=[pscustomobject]@{Status='exited';Pid=0;ExitCode=0;OOMKilled=$false};RestartCount=0}
$execution=[pscustomobject]@{Code=0;TimedOut=$false;InputError='';Out=$passLog;Err=''}
$null=Confirm-FinalResult $execution $container
$hostCases=0
foreach($variant in @('duplicate','missing-case','wrong-count','timeout','input-error','nonzero','oom','restart','container-exit')) {
    $ex=$execution | ConvertTo-Json -Depth 6 | ConvertFrom-Json
    $co=$container | ConvertTo-Json -Depth 6 | ConvertFrom-Json
    switch($variant) {
        duplicate {$ex.Out+=$passLog}
        missing-case {$ex.Out=$ex.Out.Replace("CASE_PASS shell`n",'')}
        wrong-count {$ex.Out=$ex.Out.Replace('"passed":13','"passed":12')}
        timeout {$ex.TimedOut=$true}
        input-error {$ex.InputError='IOException'}
        nonzero {$ex.Code=2}
        oom {$co.State.OOMKilled=$true}
        restart {$co.RestartCount=1}
        container-exit {$co.State.ExitCode=1}
    }
    $rejected=$false
    try {$null=Confirm-FinalResult $ex $co} catch {$rejected=$true}
    if(-not $rejected) {throw "False final PASS: $variant"}
    $hostCases++
}
Write-Output "HOST_VALIDATION_PASS: Bash syntax; native quoting/streams/nonzero/deadline; final result 1 positive + $hostCases negatives"

# Replay preserved diagnostics. No Docker, no change to historical outcomes.
$historyCount=0
foreach($id in @('ea544dc8734e4c39abe9679ba8f4ca44','48bb125ab71a4c05a3586ef54fc0dabb','06be87e0bc7041e0981b33179b7ea8bc','ffd1e0f81c4d43d1afb60089d8bf1f1f')) {
    $history=Join-Path ([IO.Path]::GetTempPath()) ('ibd-sftp-functional-'+$id)
    if(-not (Test-Path -LiteralPath (Join-Path $history 'execution.stdout.log'))) {
        Write-Output "HISTORICAL_NOT_RUN: $id (evidence unavailable)"
        continue
    }
    $historicalLog=[IO.File]::ReadAllText((Join-Path $history 'execution.stdout.log'))
    $name='root_write';$commandExit=1;$expected=2
    if($id -like '06*'){$name='password';$commandExit=255;$expected=0}
    if($id -like 'ffd*'){$name='pty';$commandExit=255;$expected=0}
    $fixture=Join-Path $testRoot ('historical-'+$id)
    New-Item -ItemType Directory -Path $fixture | Out-Null
    foreach($extension in @('out','err','server')) {
        $beginMarker='EVIDENCE_BEGIN '+$name+'.'+$extension
        $at=$historicalLog.IndexOf($beginMarker)
        if($at -lt 0){throw "Missing historical section: $beginMarker"}
        $at=$historicalLog.IndexOf("`n",$at)+1
        $finish=$historicalLog.IndexOf('EVIDENCE_END',$at)
        [IO.File]::WriteAllText((Join-Path $fixture ($name+'.'+$extension)),$historicalLog.Substring($at,$finish-$at),$Utf8)
    }
    # The old root failures did not perform independent stat. Do not fabricate it.
    [IO.File]::WriteAllText((Join-Path $fixture ($name+'.facts')),'',$Utf8)
    $fixtureEncoded=[Convert]::ToBase64String($Utf8.GetBytes($fixture))
    $replay="set -eu`nexport LC_ALL=C PATH=/usr/bin:/bin`n"+
        'awk() { command awk -v BINMODE=3 "$@"; }; grep() { command grep -U "$@"; }'+"`n"+$evaluators+"`n"+
        'dir=$(printf %s '+$fixtureEncoded+' | base64 -d); dir=$(cygpath -u "$dir")'+"`n"+
        'actual=0; if evaluate_case '+$name+' '+$commandExit+' "$dir"; then actual=0; else actual=$?; fi'+"`n"+
        '[ "$actual" -eq '+$expected+' ]'+"`n"
    $replayed=Invoke-DockerCaptured -DockerArguments @('--noprofile','--norc','-s') -InputText $replay
    if($replayed.Code -ne 0 -or $replayed.TimedOut -or $replayed.InputError -ne ''){throw "Historical replay failed: $id $($replayed.Err)"}
    $historyCount++
}
Write-Output "HISTORICAL_REPLAY_PASS=$historyCount (diagnostic evaluation only; no new operational PASS)"
