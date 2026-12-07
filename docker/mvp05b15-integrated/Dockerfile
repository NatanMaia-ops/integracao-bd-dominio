FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e

LABEL ibd.lab="mvp05b15-20261124-r01" \
      ibd.artifact.sha256="E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED" \
      ibd.scope="synthetic-importer-only-not-full-application"

USER 0:0
# Fail on name or ID collisions. No package downloads or inherited app image.
RUN --network=none set -eu; \
    absent() { if getent "$1" "$2" >/dev/null; then return 1; else test "$?" -eq 2; fi; }; \
    for pair in 'group ibd-web' 'group 10001' 'group ibd-import' 'group 10002' \
                'group ibd-inbox' 'group 10003' 'passwd ibd-web' 'passwd 10001' \
                'passwd ibd-import' 'passwd 10002' 'passwd ibd-sftp-lab' 'passwd 10003'; do \
        absent $pair; \
    done; \
    groupadd --gid 10001 ibd-web; \
    groupadd --gid 10002 ibd-import; \
    groupadd --gid 10003 ibd-inbox; \
    useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ibd-web; \
    useradd --uid 10003 --gid 10003 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ibd-sftp-lab; \
    useradd --uid 10002 --gid 10002 --groups 10001,10003 --no-create-home \
        --home-dir /nonexistent --shell /usr/sbin/nologin ibd-import

# approved_wheel is an explicit local BuildKit context, never a source build.
COPY --from=approved_wheel /integracao_bd_dominio-0.1.0-py3-none-any.whl /opt/artifacts/integracao_bd_dominio-0.1.0-py3-none-any.whl
COPY importer-requirements.txt /opt/artifacts/importer-requirements.txt
RUN --network=none set -eu; \
    echo 'e870db5c030073436a67fab5b649e9a8a39a3f28600d5571f70bb1ca6c4c71ed  /opt/artifacts/integracao_bd_dominio-0.1.0-py3-none-any.whl' | sha256sum -c -; \
    python -I -m venv --without-pip /opt/venv; \
    python -I -m pip --isolated --python /opt/venv install \
        --no-index --no-deps --no-cache-dir --require-hashes \
        -r /opt/artifacts/importer-requirements.txt

# Intentionally no third-party runtime dependencies: sync/maintenance use stdlib.
# This image does not claim full wheel dependency closure or panel readiness.
COPY init-layout.py /opt/lab/init-layout.py
COPY recover-inbox-setgid.py /opt/lab/recover-inbox-setgid.py
COPY finalize-layout.py /opt/lab/finalize-layout.py
RUN --network=none set -eu; \
    install -d -o root -g root -m 0755 /receiver /panel; \
    chmod 0644 /opt/lab/init-layout.py /opt/lab/recover-inbox-setgid.py /opt/lab/finalize-layout.py; \
    test "$(id -u ibd-import)" = 10002; \
    test "$(id -g ibd-import)" = 10002; \
    getent passwd 10003 >/dev/null

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONNOUSERSITE=1 \
    PIP_NO_INDEX=1 PIP_DISABLE_PIP_VERSION_CHECK=1 HOME=/nonexistent TMPDIR=/work
WORKDIR /work
USER 10002:10002
HEALTHCHECK NONE
ENTRYPOINT ["/opt/venv/bin/python", "-I", "-B", "-m", "integracao_bd_dominio.sync"]
CMD ["--inbox", "/receiver/inbox", "--database", "/panel/painel.sqlite3"]
