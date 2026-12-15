# Candidato de laboratório: build local futuro, nunca executado nesta preparação.
# Contexto de build: src/integracao_bd_dominio; sem downloads.
FROM ibd-importer-lab:mvp05b15-20261124-r01-candidate
USER 0:0
COPY *.py /opt/venv/lib/python3.12/site-packages/integracao_bd_dominio/
USER 10002:10002
ENTRYPOINT ["/opt/venv/bin/python", "-I", "-B", "-m", "integracao_bd_dominio.sync"]
CMD ["--inbox", "/receiver/inbox", "--database", "/panel/painel.sqlite3"]
