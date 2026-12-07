FROM docker.io/atmoz/sftp:debian@sha256:54efe2a6cda236d713042e17a836d970342eea5a7568e4f60800432cec4da205

LABEL org.opencontainers.image.title="IBD synthetic SFTP candidate" \
      org.opencontainers.image.base.name="docker.io/atmoz/sftp:debian" \
      org.opencontainers.image.base.digest="sha256:54efe2a6cda236d713042e17a836d970342eea5a7568e4f60800432cec4da205"

USER 0:0

# No downloads, package installation, upstream entrypoint or user helper.
RUN set -eu; \
    test "$(dpkg-query -W -f='${Version}' openssh-server)" = '1:9.2p1-2+deb12u10'; \
    test -x /usr/sbin/sshd; \
    test -x /usr/sbin/nologin; \
    require_absent() { \
        if getent "$1" "$2" >/dev/null; then \
            echo 'Account, group or numeric ID already exists' >&2; return 1; \
        else \
            result=$?; test "$result" -eq 2; \
        fi; \
    }; \
    require_absent passwd ibd-sftp-lab; \
    require_absent passwd 10003; \
    require_absent group ibd-mvp05b-inbox; \
    require_absent group 10003; \
    groupadd --gid 10003 ibd-mvp05b-inbox; \
    useradd --uid 10003 --gid 10003 --no-create-home \
        --home-dir /inbox --shell /usr/sbin/nologin \
        --password '!' --expiredate '' ibd-sftp-lab; \
    install -d -o root -g root -m 0755 /srv /srv/sftp /run/sshd \
        /etc/ibd-sftp /etc/ibd-sftp/authorized_keys; \
    install -d -o root -g root -m 0700 /etc/ibd-sftp/hostkeys; \
    rm -f /entrypoint /usr/local/bin/create-sftp-user

COPY sshd_config /etc/ibd-sftp/sshd_config
COPY pam-sshd /etc/pam.d/sshd

RUN set -eu; \
    chown root:root /etc/ibd-sftp/sshd_config /etc/pam.d/sshd; \
    chmod 0644 /etc/ibd-sftp/sshd_config /etc/pam.d/sshd; \
    test ! -e /srv/sftp/inbox; \
    test ! -e /etc/ibd-sftp/hostkeys/ssh_host_ed25519_key; \
    test ! -e /etc/ibd-sftp/authorized_keys/ibd-sftp-lab

# EXPOSE is metadata only; the base also declares 22/tcp. Never use -P.
EXPOSE 2222/tcp
HEALTHCHECK NONE
ENTRYPOINT ["/usr/sbin/sshd", "-D", "-e", "-f", "/etc/ibd-sftp/sshd_config"]
CMD []
