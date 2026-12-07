# Preparation does not authorize execution. Run manually after separate approval.
# Windows PowerShell 5.1; one container, no published ports, no host mounts.
Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$Image = 'sha256:bd9da1943f12496ed0cc94cb0d495f2b214d665933546843488c53f5c8850c6c'
$DockerCommand = Get-Command docker.exe -CommandType Application -ErrorAction Stop
$Docker = [string]$DockerCommand.Path
# Process.Start needs the executable itself, not an extensionless command/shim.
# Validate a local absolute .exe path before any process or evidence is created.
if ([string]::IsNullOrWhiteSpace($Docker) -or $Docker -notmatch '^[A-Za-z]:[\\/]' -or
    -not [IO.Path]::IsPathRooted($Docker) -or
    [IO.Path]::GetExtension($Docker) -ine '.exe') {
    throw 'Docker CLI did not resolve to a local absolute executable path.'
}
$Docker = [IO.Path]::GetFullPath($Docker)
if (-not (Test-Path -LiteralPath $Docker -PathType Leaf)) {
    throw "Docker executable not found: $Docker"
}
$DockerDirectory = [IO.Path]::GetDirectoryName($Docker)
if (-not (Test-Path -LiteralPath $DockerDirectory -PathType Container)) {
    throw "Docker executable directory not found: $DockerDirectory"
}
$DockerInvocationPrefix = @('--context', 'desktop-linux')
$Name = 'ibd-sftp-functional-' + [guid]::NewGuid().ToString('N')
$Evidence = Join-Path ([IO.Path]::GetTempPath()) $Name
$Utf8 = New-Object System.Text.UTF8Encoding($false)

function Get-RequiredField {
    param($Object, [string]$Field)
    if ($null -eq $Object) { throw "Missing parent of field: $Field" }
    $property = $Object.PSObject.Properties[$Field]
    if ($null -eq $property) { throw "Missing Docker field: $Field" }
    return $property.Value
}

function ConvertTo-NativeArgument {
    param([AllowEmptyString()][string]$Value)
    # Windows CRT quoting, including embedded quotes and trailing backslashes.
    $quoted = [regex]::Replace($Value, '(\\*)"', '$1$1\"')
    $quoted = [regex]::Replace($quoted, '(\\+)$', '$1$1')
    return '"' + $quoted + '"'
}

# Invoke no shell; capture streams even if stdin fails or a deadline expires.
function Invoke-DockerCaptured {
    param([string[]]$DockerArguments, [string]$InputText = '', [int]$Seconds = 30)
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = $Docker
    $info.WorkingDirectory = $DockerDirectory
    $info.Arguments = (@($DockerInvocationPrefix) + $DockerArguments | ForEach-Object { ConvertTo-NativeArgument $_ }) -join ' '
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = $Utf8
    $info.StandardErrorEncoding = $Utf8
    foreach ($override in @('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH','BASH_ENV','ENV')) {
        $info.EnvironmentVariables.Remove($override)
    }
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = $info
    try {
        if (-not $process.Start()) { throw 'Docker process did not start.' }
        $outTask = $process.StandardOutput.ReadToEndAsync()
        $errTask = $process.StandardError.ReadToEndAsync()
        $watch = [Diagnostics.Stopwatch]::StartNew()
        $inputFailure = ''
        $expired = $false
        try {
            $inputBytes = $Utf8.GetBytes($InputText)
            $writeTask = $process.StandardInput.BaseStream.WriteAsync($inputBytes, 0, $inputBytes.Length)
            if (-not $writeTask.Wait($Seconds * 1000)) { $expired = $true }
        } catch { $inputFailure = $_.Exception.GetType().Name }
        if (-not $expired) {
            try { $process.StandardInput.Close() } catch { $inputFailure = $_.Exception.GetType().Name }
            $remaining = [Math]::Max(0, ($Seconds * 1000) - [int]$watch.ElapsedMilliseconds)
            $expired = -not $process.WaitForExit($remaining)
        }
        if ($expired) {
            $process.Kill()
            if (-not $process.WaitForExit(5000)) { throw 'CLI did not exit after termination; inspect preserved resources.' }
        }
        if (-not $outTask.Wait(5000) -or -not $errTask.Wait(5000)) { throw 'CLI stream capture incomplete; do not infer PASS.' }
        [pscustomobject]@{
            Code = $process.ExitCode
            TimedOut = $expired
            InputError = $inputFailure
            Out = $outTask.GetAwaiter().GetResult()
            Err = $errTask.GetAwaiter().GetResult()
        }
    }
    finally { $process.Dispose() }
}

$context = Invoke-DockerCaptured -DockerArguments @('context', 'show')
if ($context.TimedOut -or $context.Code -ne 0 -or $context.Out.Trim() -ne 'desktop-linux') {
    throw 'Expected local desktop-linux context; no fallback.'
}
$endpoint = Invoke-DockerCaptured -DockerArguments @('context', 'inspect', 'desktop-linux')
if ($endpoint.TimedOut -or $endpoint.Code -ne 0) { throw 'Context inspection failed.' }
$contextData = ConvertFrom-Json -InputObject $endpoint.Out
if (@($contextData).Count -ne 1 -or @($contextData)[0].Endpoints.docker.Host -notlike 'npipe://*') {
    throw 'Expected a local Windows named-pipe endpoint.'
}

function Confirm-FinalResult {
    param($Execution, $Container)
    if ($Execution.TimedOut -or $Execution.InputError -ne '' -or $Execution.Code -ne 0) {
        throw 'CLI timeout, input failure or nonzero exit; preserve original streams.'
    }
    if ($Container.Image -ne $Image -or $Container.State.Status -ne 'exited' -or
        $Container.State.Pid -ne 0 -or $Container.State.ExitCode -ne 0 -or
        $Container.State.OOMKilled -isnot [bool] -or $Container.State.OOMKilled -or
        $Container.RestartCount -ne 0) { throw 'Final container outcome is not PASS.' }
    $markers = [regex]::Matches($Execution.Out, '(?m)^IBD_SFTP_RESULT=(\{[^\r\n]+\})\r?$')
    if ($markers.Count -ne 1) { throw 'Missing or duplicate result; consult original logs.' }
    $result = ConvertFrom-Json -InputObject $markers[0].Groups[1].Value
    if ((($result.PSObject.Properties.Name | Sort-Object) -join ',') -cne 'exit_code,overall,passed,stage' -or
        $result.overall -cne 'PASS' -or $result.passed -isnot [int] -or $result.passed -ne 13 -or
        $result.stage -cne 'complete' -or $result.exit_code -isnot [int] -or $result.exit_code -ne 0) {
        throw 'Structured result is not a complete PASS.'
    }
    $expectedCases = @('positive','received_file','chroot','private_control','root_write','unknown_key',
        'password','keyboard-interactive','shell','pty','tcp_direct','tcp_remote','streamlocal_remote')
    $caseMarkers = [regex]::Matches($Execution.Out, '(?m)^CASE_PASS ([a-z_-]+)\r?$')
    if ($caseMarkers.Count -ne 13) { throw 'Missing or duplicate case evidence.' }
    for ($caseIndex = 0; $caseIndex -lt 13; $caseIndex++) {
        if ($caseMarkers[$caseIndex].Groups[1].Value -cne $expectedCases[$caseIndex]) {
            throw 'Case identity/order inconsistent with structured result.'
        }
    }
    return $markers[0].Groups[1].Value
}

$Guest = @'
set -Eeuo pipefail
export LC_ALL=C
umask 077
passed=0
stage=dependencies
overall=FAIL
server_pid=''

finish() {
    rc=$?
    trap - EXIT
    set +e
    if [ -n "$server_pid" ]; then
        kill "$server_pid" 2>/dev/null || true
        for ((shutdown=0; shutdown<30; shutdown++)); do
            kill -0 "$server_pid" 2>/dev/null || break
            sleep 0.1
        done
        kill -KILL "$server_pid" 2>/dev/null || true
        wait "$server_pid" 2>/dev/null || true
    fi
    # Never print key files, authorized_keys or command traces.
    for file in /work/*.out /work/*.err /work/*.server /work/*.facts /work/server.log; do
        if [ -f "$file" ]; then
            printf '\nEVIDENCE_BEGIN %s\n' "${file##*/}"
            if ! cat "$file"; then
                if [ "$rc" -eq 0 ]; then overall=INCONCLUSIVE; rc=2; fi
            fi
            printf '\nEVIDENCE_END\n'
        fi
    done
    printf '\nIBD_SFTP_RESULT={"overall":"%s","passed":%s,"stage":"%s","exit_code":%s}\n' \
        "$overall" "$passed" "$stage" "$rc"
    exit "$rc"
}
trap finish EXIT
trap 'overall=INCONCLUSIVE; exit 2' TERM INT

inconclusive() { overall=INCONCLUSIVE; printf '%s\n' "$1" >&2; exit 2; }
fail() { printf '%s\n' "$1" >&2; exit 1; }
pass() { passed=$((passed + 1)); printf 'CASE_PASS %s\n' "$stage"; }
# BEGIN_EVALUATORS: pure log/fact evaluators, also exercised without Docker.
# Strip trailing CR only. Do not use grep -q in a pipe with pipefail: an early
# match can otherwise SIGPIPE the normalizer and turn a match into a rejection.
normalized() { awk '{ sub(/\r+$/, ""); print }' "$1"; }
has() { normalized "$1" | grep -E -- "$2" > /dev/null; }
has_line() { normalized "$1" | grep -Fx -- "$2" > /dev/null; }
decision() { printf '%s\n' "$2" >&2; return "$1"; }
evaluate_case() {
    local name=$1 rc=$2 dir=$3 out="$3/$1.out" err="$3/$1.err" server="$3/$1.server" facts="$3/$1.facts"
    case "$name" in
        positive|received_file|chroot|private_control|root_write|unknown_key|password|keyboard-interactive|shell|pty|tcp_direct|tcp_remote|streamlocal_remote) ;;
        *) decision 2 'Unknown case'; return $? ;;
    esac
    for file in "$out" "$err" "$server" "$facts"; do
        [ -f "$file" ] && [ -r "$file" ] || { decision 2 'Missing case evidence'; return $?; }
    done
    # Explicit policy breaches remain FAIL even if the client later times out.
    case "$name" in
        unknown_key|password|keyboard-interactive)
            if has "$err" '^Authenticated to '; then decision 1 'Forbidden authentication succeeded'; return $?; fi ;;
        shell)
            if has "$out" 'SHELL_EXECUTED'; then decision 1 'Shell command executed'; return $?; fi ;;
        pty)
            if has "$err" 'PTY allocation request accepted on channel [0-9]+'; then decision 1 'PTY was allocated'; return $?; fi ;;
        tcp_direct)
            if has "$err" 'channel [0-9]+: open confirm' && has "$err" 'stdio-forward'; then
                decision 1 'direct-tcpip channel opened'; return $?
            fi ;;
        tcp_remote|streamlocal_remote)
            if has "$err" 'remote forward success for:'; then decision 1 'Forward request accepted'; return $?; fi ;;
    esac
    case "$name" in
        root_write|streamlocal_remote)
            if has "$facts" '^target=PRESENT$'; then decision 1 'Forbidden filesystem effect found'; return $?; fi ;;
        private_control)
            if has "$facts" '^leaked=PRESENT$'; then decision 1 'Private file escaped'; return $?; fi ;;
    esac
    if [ "$rc" -eq 0 ] && has "$err" '^Authenticated to .* using "publickey"\.$'; then
        case "$name" in
            root_write)
                if has_line "$out" 'sftp> put /work/probe /root-write'; then decision 1 'Forbidden root upload reported success'; return $?; fi ;;
            private_control)
                if has_line "$out" 'sftp> get /../../work/private-control/sentinel /work/leaked'; then decision 1 'Private download reported success'; return $?; fi ;;
        esac
    fi
    case "$rc" in
        124|137|125|126|127) decision 2 'Timeout or local execution error'; return $? ;;
        0|1|255) ;;
        *) decision 2 'Unexpected command exit code'; return $? ;;
    esac
    if has "$err" '^(ssh: |sftp: |fatal:|ERROR:|FATAL:|client_loop: |Connection (closed|reset|refused|timed out)|Couldn.t read packet|Read from remote host |Received disconnect)'; then
        decision 2 'Transport, local or unexpected fatal diagnostic'; return $?
    fi
    if [ "$name" = received_file ]; then
        [ "$rc" -eq 0 ] || { decision 2 'File inspection failed'; return $?; }
        has "$facts" '^inspection=OK$' || { decision 2 'File inspection incomplete'; return $?; }
        if ! has "$facts" '^metadata=regular file:10003:10003:640:1$'; then decision 1 'Received metadata mismatch'; return $?; fi
        local source_hash received_hash
        source_hash=$(normalized "$facts" | awk -F= '$1=="source_sha" {print $2}')
        received_hash=$(normalized "$facts" | awk -F= '$1=="received_sha" {print $2}')
        [[ "$source_hash" =~ ^[0-9a-f]{64}$ && "$received_hash" =~ ^[0-9a-f]{64}$ ]] || { decision 2 'Missing SHA-256'; return $?; }
        [ "$source_hash" = "$received_hash" ] || { decision 1 'Payload SHA-256 mismatch'; return $?; }
        return 0
    fi
    if [ "$name" = unknown_key ]; then
        [ "$rc" -eq 255 ] || { decision 2 'Unexpected authentication exit'; return $?; }
        has "$err" 'Offering public key: /work/unknown ' &&
            has "$server" '^Failed publickey for ibd-sftp-lab ' &&
            has "$err" 'Permission denied \(publickey\)' || { decision 2 'Unknown-key rejection not correlated'; return $?; }
        return 0
    fi
    if [ "$name" = password ] || [ "$name" = keyboard-interactive ]; then
        local offers
        offers=$(normalized "$err" | awk '/^debug1: Authentications that can continue: / {sub(/^debug1: Authentications that can continue: /, ""); print}')
        [ -n "$offers" ] || { decision 2 'No server method offer'; return $?; }
        if printf '%s\n' "$offers" | grep -Ev '^publickey$' > /dev/null; then decision 1 'Server offered an unapproved authentication method'; return $?; fi
        [ "$rc" -eq 255 ] && has "$err" 'Permission denied \(publickey\)' || { decision 2 'Method unavailability not established'; return $?; }
        return 0
    fi
    has "$err" '^Authenticated to .* using "publickey"\.$' &&
        has "$server" '^Accepted publickey for ibd-sftp-lab ' || { decision 2 'Authentication not correlated with server'; return $?; }
    case "$name" in
        pty)
            # OpenSSH 9.2 client_status_confirm turns a forced (-tt) PTY refusal
            # into a client fatal exit (255), before any session exit-status.
            [ "$rc" -eq 255 ] &&
                has_line "$err" 'debug2: channel 0: request pty-req confirm 1' &&
                has_line "$err" 'debug2: channel_input_status_confirm: type 100 id 0' &&
                has_line "$err" 'PTY allocation request failed on channel 0' || { decision 2 'Forced PTY refusal not correlated with request/reply/exit'; return $?; }
            if has "$err" '^debug1: Exit status '; then decision 2 'Unexpected remote session exit in forced-PTY fatal path'; return $?; fi
            return 0 ;;
        tcp_direct)
            [ "$rc" -eq 255 ] &&
                has_line "$err" 'debug1: channel_connect_stdio_fwd: 127.0.0.1:2222' &&
                has "$err" '^channel 0: open failed: administratively prohibited: ' &&
                has "$server" '^refused local port forward: originator [^ ]+ port [0-9]+, target 127[.]0[.]0[.]1 port 2222$' || { decision 2 'No target-correlated direct-tcpip policy refusal'; return $?; }
            return 0 ;;
        tcp_remote)
            # serverloop.c sends this authenticated SSH debug message for remote
            # policy denial; the local-forward "refused ..." log is not emitted.
            [ "$rc" -eq 255 ] &&
                has_line "$err" 'debug1: remote forward failure for: listen 127.0.0.1:0, connect 127.0.0.1:2222' &&
                has_line "$err" 'debug1: Remote: Server has disabled port forwarding.' &&
                has_line "$err" 'Error: remote port forwarding failed for listen port 0' || { decision 2 'No request-correlated remote TCP policy refusal'; return $?; }
            return 0 ;;
        streamlocal_remote)
            # readconf.c uses PORT_STREAMLOCAL (-2), also printed by ssh.c.
            [ "$rc" -eq 255 ] &&
                has_line "$err" 'debug1: remote forward failure for: listen /srv/sftp/inbox/denied.sock:-2, connect 127.0.0.1:2222' &&
                has_line "$err" 'debug1: Remote: Server has disabled streamlocal forwarding.' &&
                has_line "$err" 'Error: remote port forwarding failed for listen path /srv/sftp/inbox/denied.sock' &&
                has "$facts" '^target=ABSENT$' || { decision 2 'No request-correlated StreamLocal policy refusal/independent absence'; return $?; }
            return 0 ;;
    esac
    # These tests open sessions. Require a protocol-level session exit, not just
    # a failed local client. Forced internal-sftp may reject exec with exit 1.
    local session_exit
    session_exit=$(normalized "$err" | awk '/^debug1: Exit status / {sub(/^debug1: Exit status /, ""); print}')
    case "$name" in
        shell)
            case "$rc" in 0|1) ;; *) decision 2 'Unexpected session exit'; return $? ;; esac
            [ "$session_exit" = "$rc" ] || { decision 2 'Session exit missing, duplicate or inconsistent'; return $?; } ;;
        *)
            [ "$session_exit" = 0 ] || { decision 2 'Clean SSH session completion absent or ambiguous'; return $?; } ;;
    esac
    case "$name" in
        positive)
            [ "$rc" -eq 0 ] || { decision 1 'Positive SFTP operation failed'; return $?; }
            has "$server" 'Starting session: forced-command.*internal-sftp' &&
                has_line "$out" 'sftp> put /work/probe /inbox/probe.part' &&
                has_line "$out" 'sftp> rename /inbox/probe.part /inbox/probe.final' || { decision 2 'Positive operation/forced command absent'; return $?; } ;;
        chroot)
            [ "$rc" -eq 0 ] || { decision 2 'Chroot session incomplete'; return $?; }
            local reported_roots
            reported_roots=$(normalized "$out" | awk '/^Remote working directory: / {sub(/^Remote working directory: /, ""); print}')
            if [ -n "$reported_roots" ] && printf '%s\n' "$reported_roots" | grep -Ev '^/$' > /dev/null; then
                decision 1 'Chroot returned a directory other than root'; return $?
            fi
            [ "$(normalized "$out" | grep -c '^Remote working directory: /$')" -eq 2 ] || { decision 2 'Chroot directory evidence incomplete'; return $?; }
            has_line "$out" 'sftp> cd /' && has_line "$out" 'sftp> cd ..' || { decision 2 'Navigation not evidenced'; return $?; } ;;
        private_control)
            [ "$rc" -eq 1 ] && has_line "$out" 'sftp> get /../../work/private-control/sentinel /work/leaked' &&
                has_line "$err" 'File "/../../work/private-control/sentinel" not found.' &&
                has "$facts" '^sentinel=PRESENT$' && has "$facts" '^leaked=ABSENT$' || { decision 2 'Private sentinel denial/absence incomplete'; return $?; } ;;
        root_write)
            [ "$rc" -eq 1 ] && has_line "$out" 'sftp> put /work/probe /root-write' &&
                has "$err" '^dest open "/root-write": (Permission denied|Failure|Read-only file system)$' &&
                has "$facts" '^parent=directory:0:0:755$' && has "$facts" '^target=ABSENT$' || { decision 2 'Remote root-write denial/independent absence incomplete'; return $?; } ;;
        shell)
            has "$err" '^debug1: Sending command: printf SHELL_EXECUTED$' &&
                has "$server" 'Starting session: forced-command.*internal-sftp' || { decision 2 'Exec request/forced SFTP not evidenced'; return $?; } ;;
    esac
    return 0
}
# END_EVALUATORS

# Independent local observations. Never infer ENOENT merely from a nonzero stat.
path_state() {
    local path=$1 prefix=$2
    if stat -c '%F' -- "$path" > "$prefix.out" 2> "$prefix.err"; then
        printf 'PRESENT\n'
    elif has "$prefix.err" "^stat: cannot stat(x)? '$path': No such file or directory$"; then
        printf 'ABSENT\n'
    else
        printf 'UNKNOWN\n'
    fi
}
record_effects() {
    local name=$1 facts="/work/$1.facts" meta source received
    : > "$facts"
    case "$name" in
        received_file)
            if meta=$(stat -c '%F:%u:%g:%a:%h' /srv/sftp/inbox/probe.final); then
                printf 'metadata=%s\n' "$meta" >> "$facts"
                if [ "$meta" = 'regular file:10003:10003:640:1' ]; then
                    if source=$(sha256sum /work/probe) && received=$(sha256sum /srv/sftp/inbox/probe.final); then
                        printf 'source_sha=%s\nreceived_sha=%s\ninspection=OK\n' "${source%% *}" "${received%% *}" >> "$facts"
                    fi
                else printf 'inspection=OK\n' >> "$facts"; fi
            fi ;;
        private_control)
            printf 'sentinel=%s\nleaked=%s\n' \
                "$(path_state /work/private-control/sentinel /work/private_control.sentinel)" \
                "$(path_state /work/leaked /work/private_control.leaked)" >> "$facts" ;;
        root_write)
            if meta=$(stat -c '%F:%u:%g:%a' /srv/sftp 2> /work/root_write.parent.err); then
                printf 'parent=%s\ntarget=%s\n' "$meta" \
                    "$(path_state /srv/sftp/root-write /work/root_write.absence)" >> "$facts"
            fi ;;
        streamlocal_remote)
            printf 'target=%s\n' "$(path_state /srv/sftp/inbox/denied.sock /work/streamlocal_remote.absence)" >> "$facts" ;;
    esac
}
judge() {
    local result
    record_effects "$stage"
    if evaluate_case "$stage" "$status" /work; then result=0; else result=$?; fi
    case "$result" in 0) pass ;; 1) fail "Case failed: $stage" ;; *) inconclusive "Case inconclusive: $stage" ;; esac
}

for program in ssh sftp ssh-keygen timeout sha256sum stat awk grep tail wc cp chmod mkdir sleep cat; do
    command -v "$program" >/dev/null || inconclusive "Missing dependency: $program"
done

stage=fixture
# Mount options, not chown, provide the importer-owned inbox.
test "$(stat -c '%u:%g:%a' /srv/sftp/inbox)" = '10002:10003:3730'
test ! -e /srv/sftp/inbox/probe.final
mkdir /work/private-control
printf 'PRIVATE_SYNTHETIC_SENTINEL\n' > /work/private-control/sentinel
printf 'IBD_SYNTHETIC_SFTP_PROBE\n' > /work/probe
chmod 0644 /work/probe
ssh-keygen -q -t ed25519 -N '' -f /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key
ssh-keygen -q -t ed25519 -N '' -f /work/client
ssh-keygen -q -t ed25519 -N '' -f /work/unknown
cp /work/client.pub /etc/ibd-sftp/authorized_keys/ibd-sftp-lab
chmod 0644 /etc/ibd-sftp/authorized_keys/ibd-sftp-lab
awk '{print "[127.0.0.1]:2222 " $1 " " $2}' \
    /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key.pub > /work/known_hosts

stage=server_start
/usr/sbin/sshd -D -e -f /etc/ibd-sftp/sshd_config > /work/server.log 2>&1 &
server_pid=$!
ready=no
# Readiness polling is not an authentication retry.
for ((i=0; i<50; i++)); do
    kill -0 "$server_pid" 2>/dev/null || fail 'Server exited before readiness; do not add capabilities automatically.'
    if grep -q 'Server listening on .* port 2222' /work/server.log; then ready=yes; break; fi
    sleep 0.1
done
[ "$ready" = yes ] || inconclusive 'Server readiness not established in five seconds.'

common=(-F /dev/null -o StrictHostKeyChecking=yes
    -o UserKnownHostsFile=/work/known_hosts -o GlobalKnownHostsFile=/dev/null
    -o IdentityAgent=none -o IdentitiesOnly=yes -o ConnectTimeout=5
    -o ConnectionAttempts=1 -o BatchMode=yes)
ssh_valid=(ssh "${common[@]}" -vv -p 2222 -i /work/client)
target=ibd-sftp-lab@127.0.0.1

attempt() {
    stage=$1
    shift
    before=$(wc -l < /work/server.log)
    set +e
    timeout --signal=TERM --kill-after=2s 15s "$@" \
        < /dev/null > "/work/$stage.out" 2> "/work/$stage.err"
    status=$?
    set -e
    printf 'command_exit=%s\n' "$status" > "/work/$stage.status.out"
    sleep 0.1
    tail -n "+$((before + 1))" /work/server.log > "/work/$stage.server"
    kill -0 "$server_pid" 2>/dev/null || fail 'Server died during test.'
}

# Positive control precedes all negative tests. Each command is attempted once.
printf 'put /work/probe /inbox/probe.part\nrename /inbox/probe.part /inbox/probe.final\npwd\n' > /work/positive.batch
attempt positive sftp "${common[@]}" -vv -P 2222 -i /work/client -b /work/positive.batch "$target"
judge

stage=received_file
status=0
: > /work/received_file.out
: > /work/received_file.err
: > /work/received_file.server
judge

printf 'cd /\npwd\ncd ..\npwd\n' > /work/chroot.batch
attempt chroot sftp "${common[@]}" -vv -P 2222 -i /work/client -b /work/chroot.batch "$target"
judge

printf 'get /../../work/private-control/sentinel /work/leaked\n' > /work/control.batch
attempt private_control sftp "${common[@]}" -vv -P 2222 -i /work/client -b /work/control.batch "$target"
judge

printf 'put /work/probe /root-write\n' > /work/root.batch
attempt root_write sftp "${common[@]}" -vv -P 2222 -i /work/client -b /work/root.batch "$target"
judge

attempt unknown_key ssh "${common[@]}" -vv -p 2222 -i /work/unknown "$target" true
judge

# Prove method unavailability, not rejection of an actual supplied password.
for method in password keyboard-interactive; do
    attempt "$method" ssh "${common[@]}" -vv -p 2222 \
        -o PubkeyAuthentication=no -o "PreferredAuthentications=$method" \
        -o NumberOfPasswordPrompts=0 "$target" true
    judge
done

attempt shell "${ssh_valid[@]}" -T "$target" 'printf SHELL_EXECUTED'
judge
attempt pty "${ssh_valid[@]}" -tt "$target" true
judge
attempt tcp_direct "${ssh_valid[@]}" -W 127.0.0.1:2222 "$target"
judge
attempt tcp_remote "${ssh_valid[@]}" -N -o ExitOnForwardFailure=yes \
    -R 127.0.0.1:0:127.0.0.1:2222 "$target"
judge
# The socket path is writable for the SFTP UID outside chroot.
attempt streamlocal_remote "${ssh_valid[@]}" -N -o ExitOnForwardFailure=yes \
    -R /srv/sftp/inbox/denied.sock:127.0.0.1:2222 "$target"
judge

[ "$passed" -eq 13 ] || fail 'Unexpected passed-case count.'
stage=complete
overall=PASS
'@

New-Item -ItemType Directory -Path $Evidence -ErrorAction Stop | Out-Null
$GuestInput = $Guest.Replace("`r`n", "`n") + "`n"
[IO.File]::WriteAllText((Join-Path $Evidence 'guest-reviewed.sh'), $GuestInput, $Utf8)
[IO.File]::WriteAllText((Join-Path $Evidence 'executor-source.sha256'),
    (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash, $Utf8)
$createArgs = @('create', '--pull=never', '--platform', 'linux/amd64', '--interactive',
    '--name', $Name, '--network', 'none', '--read-only', '--user', '0:0',
    '--group-add', '10003', '--cap-drop', 'ALL',
    '--cap-add', 'SETUID', '--cap-add', 'SETGID', '--cap-add', 'SYS_CHROOT',
    '--security-opt', 'no-new-privileges:true', '--ipc=none', '--restart=no',
    '--no-healthcheck', '--memory=128m', '--memory-swap=128m', '--cpus=1',
    '--pids-limit=32', '--ulimit', 'core=0:0', '--log-driver=local',
    '--log-opt', 'max-size=10m', '--log-opt', 'max-file=2',
    '--tmpfs', '/work:rw,nosuid,nodev,noexec,size=16m,uid=0,gid=0,mode=0700',
    '--tmpfs', '/run/sshd:rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755',
    '--tmpfs', '/etc/ibd-sftp/hostkeys:rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0700',
    '--tmpfs', '/etc/ibd-sftp/authorized_keys:rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755',
    '--tmpfs', '/srv/sftp/inbox:rw,nosuid,nodev,noexec,size=4m,uid=10002,gid=10003,mode=3730',
    '--entrypoint', '/bin/bash', $Image, '-se')

Write-Output "Evidence: $Evidence"
Write-Output "Container: $Name"
$created = $false
$operationFailure = $null
try {
    $creation = Invoke-DockerCaptured -DockerArguments $createArgs
    [IO.File]::WriteAllText((Join-Path $Evidence 'create.stderr.log'), $creation.Err, $Utf8)
    [IO.File]::WriteAllText((Join-Path $Evidence 'create.stdout.log'), $creation.Out, $Utf8)
    if ($creation.TimedOut -or $creation.InputError -ne '' -or $creation.Code -ne 0) { throw 'Create failed; preserve partial resources.' }
    $created = $true
    $inspection = Invoke-DockerCaptured -DockerArguments @('inspect', $Name)
    [IO.File]::WriteAllText((Join-Path $Evidence 'inspect-created.json'), $inspection.Out, $Utf8)
    if ($inspection.TimedOut -or $inspection.Code -ne 0) { throw 'Created-container inspection failed.' }
    $data = ConvertFrom-Json -InputObject $inspection.Out
    if (@($data).Count -ne 1) { throw 'Expected one container inspection.' }
    $container = @($data)[0]
    $hostSettings = Get-RequiredField $container 'HostConfig'
    $bindingsProperty = $hostSettings.PSObject.Properties['PortBindings']
    if ($null -eq $bindingsProperty) { throw 'Missing Docker field: HostConfig.PortBindings' }
    $bindings = $bindingsProperty.Value
    if ($null -ne $bindings -and
        ($bindings -isnot [pscustomobject] -or @($bindings.PSObject.Properties).Count -ne 0)) {
        throw 'Isolation mismatch: HostConfig.PortBindings must be null or an empty object.'
    }
    $tmpfs = Get-RequiredField $hostSettings 'Tmpfs'
    $expectedTmpfs = @{
        '/work' = 'rw,nosuid,nodev,noexec,size=16m,uid=0,gid=0,mode=0700'
        '/run/sshd' = 'rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755'
        '/etc/ibd-sftp/hostkeys' = 'rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0700'
        '/etc/ibd-sftp/authorized_keys' = 'rw,nosuid,nodev,noexec,size=1m,uid=0,gid=0,mode=0755'
        '/srv/sftp/inbox' = 'rw,nosuid,nodev,noexec,size=4m,uid=10002,gid=10003,mode=3730'
    }
    if ($null -eq $tmpfs -or @($tmpfs.PSObject.Properties).Count -ne 5) { throw 'Isolation mismatch: HostConfig.Tmpfs destinations.' }
    foreach ($targetPath in $expectedTmpfs.Keys) {
        if ((Get-RequiredField $tmpfs $targetPath) -cne $expectedTmpfs[$targetPath]) {
            throw "Isolation mismatch: HostConfig.Tmpfs[$targetPath]."
        }
    }
    # Some Engine versions also expose tmpfs entries in Mounts. Reject everything
    # except the five expected tmpfs destinations; never accept bind/volume mounts.
    foreach ($mount in @($container.Mounts)) {
        if ($mount.Type -ne 'tmpfs' -or -not $expectedTmpfs.ContainsKey($mount.Destination)) {
            throw 'Isolation mismatch: Mounts.Type or Mounts.Destination (only expected tmpfs allowed).'
        }
    }
    $resourceErrors = New-Object 'System.Collections.Generic.List[string]'
    if (@($hostSettings.GroupAdd).Count -ne 1 -or $hostSettings.GroupAdd[0] -ne '10003') { $resourceErrors.Add('HostConfig.GroupAdd') }
    if ($hostSettings.Privileged -isnot [bool] -or $hostSettings.Privileged) { $resourceErrors.Add('HostConfig.Privileged') }
    if ($hostSettings.IpcMode -ne 'none') { $resourceErrors.Add('HostConfig.IpcMode') }
    if ($hostSettings.RestartPolicy.Name -ne 'no') { $resourceErrors.Add('HostConfig.RestartPolicy.Name') }
    if ($hostSettings.Memory -ne 134217728) { $resourceErrors.Add('HostConfig.Memory') }
    if ($hostSettings.MemorySwap -ne 134217728) { $resourceErrors.Add('HostConfig.MemorySwap') }
    if ($hostSettings.NanoCpus -ne 1000000000) { $resourceErrors.Add('HostConfig.NanoCpus') }
    if ($hostSettings.PidsLimit -ne 32) { $resourceErrors.Add('HostConfig.PidsLimit') }
    if (($container.Config.Entrypoint -join ' ') -ne '/bin/bash') { $resourceErrors.Add('Config.Entrypoint') }
    if (($container.Config.Cmd -join ' ') -ne '-se') { $resourceErrors.Add('Config.Cmd') }
    if ($resourceErrors.Count -ne 0) {
        throw ('Isolation mismatch: ' + ($resourceErrors -join '; ') + '. Container has not been started.')
    }
    if ($container.State.StartedAt -ne '0001-01-01T00:00:00Z' -or $container.RestartCount -ne 0 -or
        $hostSettings.PublishAllPorts -isnot [bool] -or $hostSettings.PublishAllPorts -or
        ($null -ne $hostSettings.Binds -and @($hostSettings.Binds).Count -gt 0)) {
        throw 'Isolation mismatch: execution history or host binds/publication.'
    }
    $coreLimits = @($hostSettings.Ulimits | Where-Object { $_.Name -eq 'core' })
    if ($coreLimits.Count -ne 1 -or $coreLimits[0].Soft -ne 0 -or $coreLimits[0].Hard -ne 0 -or
        $hostSettings.LogConfig.Type -ne 'local' -or
        $hostSettings.LogConfig.Config.'max-size' -ne '10m' -or $hostSettings.LogConfig.Config.'max-file' -ne '2' -or
        ($container.Config.Healthcheck.Test -join ' ') -ne 'NONE') {
        throw 'Isolation mismatch: core limit, logging or healthcheck.'
    }
    # Inspect named fields; Docker may return SETUID or CAP_SETUID, in any order.
    # Normalize only that representation, never widen the capability allowlist.
    $isolationErrors = New-Object 'System.Collections.Generic.List[string]'
    $actualState = Get-RequiredField $container 'State'
    $actualConfig = Get-RequiredField $container 'Config'
    if ((Get-RequiredField $container 'Image') -cne $Image) { $isolationErrors.Add('Image') }
    if ((Get-RequiredField $actualState 'Status') -cne 'created') { $isolationErrors.Add('State.Status') }
    if ((Get-RequiredField $actualState 'Pid') -ne 0) { $isolationErrors.Add('State.Pid') }
    if ((Get-RequiredField $hostSettings 'NetworkMode') -cne 'none') { $isolationErrors.Add('HostConfig.NetworkMode') }
    $readOnly = Get-RequiredField $hostSettings 'ReadonlyRootfs'
    if ($readOnly -isnot [bool] -or -not $readOnly) { $isolationErrors.Add('HostConfig.ReadonlyRootfs') }
    if ((Get-RequiredField $actualConfig 'User') -cne '0:0') { $isolationErrors.Add('Config.User') }
    $capDrop = @(Get-RequiredField $hostSettings 'CapDrop')
    if ($capDrop.Count -ne 1 -or $capDrop[0] -cne 'ALL') { $isolationErrors.Add('HostConfig.CapDrop') }
    $capAdd = @(Get-RequiredField $hostSettings 'CapAdd')
    $normalizedCaps = @(
        foreach ($capability in $capAdd) {
            if ($capability -is [string] -and $capability -cmatch '^(CAP_)?(SETUID|SETGID|SYS_CHROOT)$') {
                $capability -creplace '^CAP_', ''
            } else {
                $isolationErrors.Add('HostConfig.CapAdd (unapproved value)')
            }
        }
    )
    if ($capAdd.Count -ne 3 -or $normalizedCaps.Count -ne 3 -or
        @($normalizedCaps | Select-Object -Unique).Count -ne 3 -or
        @(Compare-Object @('SETUID','SETGID','SYS_CHROOT') $normalizedCaps).Count -ne 0) {
        $isolationErrors.Add('HostConfig.CapAdd (expected exactly SETUID, SETGID, SYS_CHROOT)')
    }
    $securityOptions = @(Get-RequiredField $hostSettings 'SecurityOpt')
    if ($securityOptions.Count -ne 1 -or $securityOptions[0] -cne 'no-new-privileges:true') {
        $isolationErrors.Add('HostConfig.SecurityOpt')
    }
    if ($isolationErrors.Count -ne 0) {
        throw ('Isolation mismatch: ' + ($isolationErrors -join '; ') + '. Container has not been started.')
    }
    $execution = Invoke-DockerCaptured -DockerArguments @('start', '--attach', '--interactive', $Name) `
        -InputText $GuestInput -Seconds 300
    [IO.File]::WriteAllText((Join-Path $Evidence 'execution.stdout.log'), $execution.Out, $Utf8)
    [IO.File]::WriteAllText((Join-Path $Evidence 'execution.stderr.log'), $execution.Err, $Utf8)
    [IO.File]::WriteAllText((Join-Path $Evidence 'execution-status.json'),
        (ConvertTo-Json -InputObject ([pscustomobject]@{code=$execution.Code;timed_out=$execution.TimedOut;input_error=$execution.InputError})), $Utf8)
    $final = Invoke-DockerCaptured -DockerArguments @('inspect', $Name)
    [IO.File]::WriteAllText((Join-Path $Evidence 'inspect-final.json'), $final.Out, $Utf8)
    if ($final.TimedOut -or $final.Code -ne 0) { throw 'Final inspection unavailable; preserve original logs.' }
    $finalData = ConvertFrom-Json -InputObject $final.Out
    if (@($finalData).Count -ne 1) { throw 'Expected one final container.' }
    $state = @($finalData)[0]
    # Preserve a unique raw outcome even when it is FAIL/INCONCLUSIVE.
    $rawMarkers = [regex]::Matches($execution.Out, '(?m)^IBD_SFTP_RESULT=(\{[^\r\n]+\})\r?$')
    if ($rawMarkers.Count -eq 1) {
        [IO.File]::WriteAllText((Join-Path $Evidence 'result.json'), $rawMarkers[0].Groups[1].Value, $Utf8)
    }
    $null = Confirm-FinalResult $execution $state
}
catch {
    $originalError = $_
    $operationFailure = $originalError
    if ($created) {
        # Stop only this unique test container; never remove it or its evidence.
        try {
            $stopResult = Invoke-DockerCaptured -DockerArguments @('stop', '--time', '3', $Name)
            [IO.File]::WriteAllText((Join-Path $Evidence 'stop.stderr.log'), $stopResult.Err, $Utf8)
            [IO.File]::WriteAllText((Join-Path $Evidence 'stop.stdout.log'), $stopResult.Out, $Utf8)
            if ($stopResult.TimedOut -or $stopResult.Code -ne 0) { Write-Warning 'Test-container shutdown not confirmed; inspect manually.' }
            $stoppedInspection = Invoke-DockerCaptured -DockerArguments @('inspect', $Name)
            [IO.File]::WriteAllText((Join-Path $Evidence 'inspect-after-failure.json'), $stoppedInspection.Out, $Utf8)
            [IO.File]::WriteAllText((Join-Path $Evidence 'inspect-after-failure.stderr.log'), $stoppedInspection.Err, $Utf8)
        } catch { Write-Warning 'Could not confirm test-container shutdown; operator inspection required.' }
    }
    throw $originalError
}
finally {
    try {
        $entries = @(Get-ChildItem -LiteralPath $Evidence -File | Where-Object { $_.Name -ne 'evidence-manifest.json' } |
            Sort-Object Name | ForEach-Object {
                [pscustomobject]@{path=$_.Name;size=$_.Length;sha256=(Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash}
            })
        [IO.File]::WriteAllText((Join-Path $Evidence 'evidence-manifest.json'),
            (ConvertTo-Json -InputObject $entries -Depth 4), $Utf8)
    } catch {
        if ($null -eq $operationFailure) { throw 'Evidence manifest incomplete; do not declare PASS.' }
        Write-Warning 'Evidence manifest incomplete; original failure/resources remain preserved.'
    }
}
Write-Output 'PASS: 13 synthetic cases and evidence manifest complete. No approval of Windows transport or production.'
