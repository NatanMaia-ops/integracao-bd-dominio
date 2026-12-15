#!/bin/sh
# One-shot initializer for the synthetic MVP-05B.15 SFTP keys volume.
# Operational invocation is fixed to /keys and /input/ibd-sftp-lab.pub.

EXPECTED_OPENSSH_VERSION='1:9.2p1-2+deb12u10'
SSH_KEYGEN='/usr/bin/ssh-keygen'
DPKG_QUERY='/usr/bin/dpkg-query'
KEY_ROOT='/keys'
CLIENT_INPUT_DIR='/input'
CLIENT_PUBLIC_KEY='/input/ibd-sftp-lab.pub'
HOSTKEY_DIR='/keys/hostkeys'
HOSTKEY='/keys/hostkeys/ssh_host_ed25519_key'
AUTHORIZED_DIR='/keys/authorized_keys'
AUTHORIZED_KEY='/keys/authorized_keys/ibd-sftp-lab'

stage='preflight'
mutation_started=0

failure() {
    code=$1
    if [ "$mutation_started" -eq 1 ]; then
        printf 'FAIL:%s:PARTIAL_STATE_PRESERVED\n' "$code" >&2
    else
        printf 'FAIL:%s:NO_VOLUME_WRITES\n' "$code" >&2
    fi
    return 1
}

metadata() {
    /usr/bin/stat -c '%F|%u|%g|%a|%h' -- "$1" 2>/dev/null
}

is_link() {
    [ -L "$1" ]
}

expect_metadata() {
    path=$1
    expected_type=$2
    expected_owner=$3
    expected_group=$4
    expected_mode=$5
    expected_links=$6
    actual=$(metadata "$path") || return 1
    old_ifs=$IFS
    IFS='|'
    set -- $actual
    IFS=$old_ifs
    [ "$#" -eq 5 ] || return 1
    [ "$1" = "$expected_type" ] || return 1
    [ "$2" = "$expected_owner" ] || return 1
    [ "$3" = "$expected_group" ] || return 1
    [ "$4" = "$expected_mode" ] || return 1
    [ "$5" = "$expected_links" ] || return 1
}

key_fingerprint() {
    output=$("$SSH_KEYGEN" -lf "$1" -E sha256 2>/dev/null) || return 1
    fingerprint=$(printf '%s\n' "$output" | /usr/bin/awk '
        NF >= 2 && $1 == "256" && substr($2, 1, 7) == "SHA256:" {
            count++
            value=$2
        }
        END { if (count == 1) print value; else exit 1 }
    ') || return 1
    printf '%s\n' "$fingerprint" | /usr/bin/awk '
        {
            count++
            encoded=substr($0, 8)
            if (substr($0, 1, 7) != "SHA256:" || length(encoded) != 43 || encoded ~ /[^A-Za-z0-9+\/]/) invalid=1
        }
        END { exit(count == 1 && !invalid ? 0 : 1) }
    ' || return 1
    printf '%s' "$fingerprint"
}

check_toolchain() {
    [ -x "$SSH_KEYGEN" ] && [ -x "$DPKG_QUERY" ] || return 1
    owner=$("$DPKG_QUERY" -S "$SSH_KEYGEN" 2>/dev/null) || return 1
    [ "$owner" = 'openssh-client: /usr/bin/ssh-keygen' ] || return 1
    version=$("$DPKG_QUERY" -W -f='${Version}' openssh-client 2>/dev/null) || return 1
    [ "$version" = "$EXPECTED_OPENSSH_VERSION" ] || return 1
}

check_mount_mode() {
    target=$1
    expected=$2
    /usr/bin/awk -v target="$target" -v expected="$expected" '
        $5 == target {
            count++
            n=split($6, options, ",")
            for (i=1; i<=n; i++) if (options[i] == expected) matched=1
        }
        END { exit(count == 1 && matched ? 0 : 1) }
    ' /proc/self/mountinfo 2>/dev/null
}

check_public_key() {
    path=$1
    [ -f "$path" ] && ! is_link "$path" || return 1
    actual=$(metadata "$path") || return 1
    old_ifs=$IFS
    IFS='|'
    set -- $actual
    IFS=$old_ifs
    [ "$#" -eq 5 ] && [ "$1" = 'regular file' ] && [ "$5" -eq 1 ] || return 1
    size=$(/usr/bin/wc -c < "$path" | /usr/bin/tr -d ' ') || return 1
    case "$size" in ''|*[!0-9]*) return 1 ;; esac
    [ "$size" -gt 0 ] && [ "$size" -le 8192 ] || return 1
    lines=$(/usr/bin/awk 'END { print NR }' "$path") || return 1
    [ "$lines" -eq 1 ] || return 1
    old_ifs=$IFS
    IFS=' '
    read -r algorithm blob remainder < "$path"
    read_status=$?
    IFS=$old_ifs
    [ "$read_status" -eq 0 ] || return 1
    [ "$algorithm" = 'ssh-ed25519' ] && [ -n "$blob" ] || return 1
    case "$blob" in *[!A-Za-z0-9+/=]*) return 1 ;; esac
    printf '%s' "$blob" | /usr/bin/base64 -d >/dev/null 2>&1 || return 1
    key_fingerprint "$path" >/dev/null || return 1
}

run_host_keygen() {
    "$SSH_KEYGEN" -q -t ed25519 -N '' \
        -C 'mvp05b15-20261124-r01 synthetic SFTP host key' \
        -f "$HOSTKEY" >/dev/null 2>&1
}

derive_host_public_key() {
    "$SSH_KEYGEN" -y -f "$HOSTKEY" 2>/dev/null
}

initialize_paths() {
    root=$1
    client_key=$2
    KEY_ROOT=$root
    CLIENT_INPUT_DIR=${client_key%/*}
    CLIENT_PUBLIC_KEY=$client_key
    HOSTKEY_DIR="$KEY_ROOT/hostkeys"
    HOSTKEY="$HOSTKEY_DIR/ssh_host_ed25519_key"
    AUTHORIZED_DIR="$KEY_ROOT/authorized_keys"
    AUTHORIZED_KEY="$AUTHORIZED_DIR/ibd-sftp-lab"

    stage=preflight
    check_toolchain || { failure ssh_keygen_provenance; return 1; }
    check_mount_mode "$KEY_ROOT" rw || { failure sftp_keys_mount; return 1; }
    check_mount_mode "$CLIENT_INPUT_DIR" ro || { failure client_key_mount; return 1; }
    [ -d "$KEY_ROOT" ] && ! is_link "$KEY_ROOT" || {
        failure volume_root_type
        return 1
    }
    expect_metadata "$KEY_ROOT" directory 0 0 755 2 || {
        failure volume_root_metadata
        return 1
    }
    check_public_key "$CLIENT_PUBLIC_KEY" || {
        failure client_public_key_invalid
        return 1
    }
    [ -d "$CLIENT_INPUT_DIR" ] && ! is_link "$CLIENT_INPUT_DIR" || {
        failure client_input_directory_type
        return 1
    }
    input_entries=$(/usr/bin/find "$CLIENT_INPUT_DIR" -mindepth 1 -maxdepth 1 -printf '%f\n' 2>/dev/null) || {
        failure client_input_read
        return 1
    }
    [ "$input_entries" = 'ibd-sftp-lab.pub' ] || {
        failure client_input_unexpected_entries
        return 1
    }
    entries=$(/usr/bin/find "$KEY_ROOT" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null) || {
        failure volume_read
        return 1
    }
    [ -z "$entries" ] || { failure volume_not_empty; return 1; }
    [ ! -e "$HOSTKEY_DIR" ] && [ ! -L "$HOSTKEY_DIR" ] \
        && [ ! -e "$AUTHORIZED_DIR" ] && [ ! -L "$AUTHORIZED_DIR" ] || {
            failure target_preexists
            return 1
        }

    stage=directory_creation
    mutation_started=1
    (umask 077 && /usr/bin/mkdir "$HOSTKEY_DIR") || {
        failure hostkeys_create
        return 1
    }
    /usr/bin/chmod 0700 "$HOSTKEY_DIR" 2>/dev/null || {
        failure hostkeys_mode
        return 1
    }
    /usr/bin/mkdir "$AUTHORIZED_DIR" 2>/dev/null || {
        failure authorized_keys_create
        return 1
    }
    /usr/bin/chmod 0755 "$AUTHORIZED_DIR" 2>/dev/null || {
        failure authorized_keys_mode
        return 1
    }
    expect_metadata "$HOSTKEY_DIR" directory 0 0 700 2 || {
        failure hostkeys_metadata
        return 1
    }
    expect_metadata "$AUTHORIZED_DIR" directory 0 0 755 2 || {
        failure authorized_keys_directory_metadata
        return 1
    }

    stage=host_key_generation
    run_host_keygen || { failure host_key_generation; return 1; }
    /usr/bin/chmod 0600 "$HOSTKEY" 2>/dev/null || {
        failure hostkey_private_mode
        return 1
    }
    /usr/bin/chmod 0644 "$HOSTKEY.pub" 2>/dev/null || {
        failure hostkey_public_mode
        return 1
    }

    stage=authorized_key_publication
    (set -C; /bin/cat "$CLIENT_PUBLIC_KEY" > "$AUTHORIZED_KEY") 2>/dev/null || {
        failure authorized_key_publish
        return 1
    }
    /usr/bin/chmod 0644 "$AUTHORIZED_KEY" 2>/dev/null || {
        failure authorized_key_mode
        return 1
    }

    stage=post_validation
    expect_metadata "$HOSTKEY" 'regular file' 0 0 600 1 || {
        failure hostkey_private_metadata
        return 1
    }
    expect_metadata "$HOSTKEY.pub" 'regular file' 0 0 644 1 || {
        failure hostkey_public_metadata
        return 1
    }
    expect_metadata "$AUTHORIZED_KEY" 'regular file' 0 0 644 1 || {
        failure authorized_key_metadata
        return 1
    }
    [ "$(/usr/bin/find "$HOSTKEY_DIR" -mindepth 1 -maxdepth 1 -printf '%f\n' | /usr/bin/sort)" \
        = "ssh_host_ed25519_key
ssh_host_ed25519_key.pub" ] || {
            failure hostkeys_entries
            return 1
        }
    [ "$(/usr/bin/find "$AUTHORIZED_DIR" -mindepth 1 -maxdepth 1 -printf '%f\n')" \
        = 'ibd-sftp-lab' ] || {
            failure authorized_keys_entries
            return 1
        }
    generated=$(/bin/cat "$HOSTKEY.pub") || { failure hostkey_public_read; return 1; }
    derived=$(derive_host_public_key) || {
        failure hostkey_pair
        return 1
    }
    [ "$generated" = "$derived" ] || { failure hostkey_pair; return 1; }
    key_fingerprint "$AUTHORIZED_KEY" >/dev/null || {
        failure authorized_key_validation
        return 1
    }
    host_fingerprint=$(key_fingerprint "$HOSTKEY.pub") || {
        failure hostkey_fingerprint
        return 1
    }
    stage=complete
    printf 'PASS:SFTP_KEYS_INITIALIZED\nhost_fingerprint=%s\n' "$host_fingerprint"
}

initialize_volume() {
    [ "$#" -eq 0 ] || { failure arguments_not_allowed; return 1; }
    initialize_paths /keys /input/ibd-sftp-lab.pub
}

main() {
    trap 'handle_interrupt SIGINT' INT
    trap 'handle_interrupt SIGTERM' TERM
    trap 'handle_interrupt SIGHUP' HUP
    initialize_volume "$@"
}

handle_interrupt() {
    signal=$1
    if [ "$mutation_started" -eq 1 ]; then
        printf 'INTERRUPTED:%s:PARTIAL_STATE_PRESERVED;DO_NOT_RETRY\n' "$signal" >&2
    else
        printf 'INTERRUPTED:%s:NO_VOLUME_WRITES\n' "$signal" >&2
    fi
    exit 128
}

if [ "${0##*/}" = 'mvp05b15-init-sftp-keys.sh' ]; then
    main "$@"
    exit $?
fi
