FROM python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY --chown=65532:65532 --chmod=0444 worker.py entrypoint.py /app/
USER 65532:65532
ENTRYPOINT ["python3", "/app/entrypoint.py"]
