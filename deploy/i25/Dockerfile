FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e
USER root
RUN groupadd --gid 10001 ibd-web && groupadd --gid 10002 ibd-import && groupadd --gid 10003 ibd-inbox \
    && useradd --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin ibd-web \
    && useradd --uid 10002 --gid 10002 --groups 10001,10003 --no-create-home --shell /usr/sbin/nologin ibd-import \
    && useradd --uid 10003 --gid 10003 --no-create-home --shell /usr/sbin/nologin ibd-sftp
COPY requirements-linux.txt /opt/requirements.txt
COPY --from=wheels / /opt/wheels/
RUN --network=none python -m pip install --no-index --no-cache-dir --find-links=/opt/wheels --require-hashes -r /opt/requirements.txt
COPY --from=font /DejaVuSans.ttf /usr/share/fonts/truetype/dejavu/DejaVuSans.ttf
COPY --from=font /LICENSE.txt /usr/share/doc/ibd-dejavu/LICENSE.txt
COPY --from=app / /opt/app/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/opt/app
USER 10001:10001
WORKDIR /opt/app
CMD ["python", "-m", "uvicorn", "integracao_bd_dominio.web:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
