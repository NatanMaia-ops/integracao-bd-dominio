# H2-D.3 — Encerramento da homologação sintética POSIX

Projeto Integração BD Domínio. Registro documental H2-D.3-R7, de 23/11/2026.

**PASS — Homologação sintética POSIX do verificador offline H2-D.3.**

## 1. Escopo e origem das evidências

Este relatório formaliza as rodadas R5-A, R5-B, R6-A, R6-C e R6-D. Seu escopo
é o verificador offline de histórico de incidentes v2 e sua suíte sintética.

Os resultados Docker/POSIX, os identificadores, os horários e os controles de
isolamento abaixo foram fornecidos pelo responsável nesta solicitação. Não
houve reinspeção do daemon, acesso ao contêiner ou repetição dos testes em R7.

As verificações locais de R7 confirmaram a branch, o HEAD, a ausência prévia
deste documento e os hashes atuais dos dois arquivos Python. A coincidência
dos hashes vincula os arquivos locais aos artefatos declarados como homologados;
não constitui uma nova execução independente.

Branch local: `fix/aud09-sap-odbc-attribute`.

HEAD local: `cd0483765d98dc5084e44622d448760d98b082fa`.

O checkout já continha alterações anteriores, inclusive os dois arquivos Python
não rastreados. Este registro não constitui commit nem atesta working tree limpo.

Documentos anteriores relacionados, existentes no checkout:

- [Homologação sintética do histórico de incidentes](homologacao-incidentes.md):
  contexto histórico de homologações anteriores, distinto desta execução H2.
- [Plano de provisionamento A34-E1-R5](a34-e1-r5-plano-provisionamento.md):
  planejamento operacional que mantém suas autorizações separadas.

A pesquisa documental local em `docs/` não localizou relatórios específicos
R6-A/R6-C/R6-D. Seus resultados são registrados aqui como evidências fornecidas;
os caminhos dos relatórios primários não foram informados nesta solicitação.

## 2. Identificação dos artefatos homologados

Imagem Docker:

```text
sha256:a88557f5139acf0f69c29159e0d72aaac60865bcb2c2dec579bb349ef01fcd49
```

Contêiner R2:

```text
158251dec69c18210b12ad70f5b05a62f85a63e10c68a0b37c1f9a3b0e8b9f29
```

SHA-256 de `scripts/verify_incidents_v2_offline.py`:

```text
EE659D95D36DC8D4C7EB59793043226E2F98039013B0B50F770A013B6968F62B
```

SHA-256 de `tests/test_verify_incidents_v2_offline.py`:

```text
5E153925CFF3603E5117A5E64F6F7D6620EEA94DC957DC36F494D6202AB46934
```

Os dois hashes foram conferidos localmente antes da criação deste documento.

## 3. Resultado POSIX informado — R6-D

| Evidência | Resultado registrado |
|---|---|
| Testes aprovados | 383 |
| Falhas | 0 |
| Tempo informado pelo pytest | 1,58 segundo |
| Código de saída do comando Docker | 0 |
| Estado final do contêiner | `exited` |
| Exit code do contêiner | 0 |
| OOMKilled | `false` |
| RestartCount | 0 |

Horários registrados, em UTC:

```text
Início: 2026-11-23T17:15:15.397706661Z
Fim:    2026-11-23T17:15:18.205317804Z
```

O tempo pytest e o intervalo de vida do contêiner são medidas distintas; não
devem ser tratados como o mesmo tempo de execução.

## 4. Controles de isolamento informados — R6-C/R6-D

| Controle | Configuração registrada |
|---|---|
| Rede | `none` |
| IPC | `none` |
| Root filesystem | Somente leitura |
| Bind mounts | Dois arquivos individuais, ambos somente leitura |
| Área sintética | tmpfs `/work`, limite de 32 MiB |
| Usuário | `1000:1000` |
| Capabilities | Todas removidas |
| Privilégios adicionais | `no-new-privileges:true` |
| Memória | 256 MiB |
| CPU | 1 |
| Limite de PIDs | 32 |
| Core dumps | Desativados |
| Logging | `local`, máximo de 10 MiB por arquivo, dois arquivos |
| Reinicialização automática | Desabilitada |
| Healthcheck | Desabilitado |

Arquivos individuais montados:

| Origem Windows | Destino Linux | Acesso |
|---|---|---|
| `C:\Projetos\integracao-bd-dominio\scripts\verify_incidents_v2_offline.py` | `/suite/scripts/verify_incidents_v2_offline.py` | Somente leitura |
| `C:\Projetos\integracao-bd-dominio\tests\test_verify_incidents_v2_offline.py` | `/suite/tests/test_verify_incidents_v2_offline.py` | Somente leitura |

Esta tabela consolida as evidências fornecidas de isolamento; não representa
uma nova inspeção realizada em R7. Não há inferência de acesso ao P1 a partir
da execução das fixtures.

## 5. Histórico resumido

| Rodada | Registro |
|---|---|
| R1 | 321 testes: 257 aprovados, 64 falhas; código de saída 1 |
| R5-A | Correção da interpretação lexical de caminhos entre plataformas: o texto validado passa a ser o texto usado na construção do caminho nativo |
| R5-B | Substituição da CLI baseada em `argparse` por parser lexical sem I/O incidental de localização |
| R6-A | Auditoria estática informada como aprovada |
| R6-C | Criação única do R2 e auditoria de isolamento informadas como concluídas |
| R6-D | 383 testes POSIX aprovados, nenhuma falha |

**R1 e R2 executaram versões diferentes da suíte.** A diferença entre 321 e
383 casos inclui as regressões acrescentadas em R5-A/R5-B. Não é válido
interpretar a comparação apenas como repetição da mesma suíte sem alterações.

Na R1, as 64 falhas foram reconciliadas como 58 casos CLI e seis casos de
interpretação de caminhos ou expectativas. As correções foram objeto das
rodadas R5-A e R5-B antes da execução R2.

## 6. Limitações e alcance do aceite

- Foram utilizados exclusivamente dados e fixtures sintéticos.
- Não houve acesso ao P1 na homologação informada.
- Não foram executadas consultas ao banco Domínio real.
- Credenciais operacionais não foram homologadas.
- O driver ODBC não foi validado contra o servidor real.
- A execução não aprova implantação em produção nem integração operacional.
- O resultado não elimina completamente riscos de TOCTOU, ACLs, aliases,
  montagens ou diferenças entre volumes.
- Verificação de bits POSIX não equivale a uma auditoria completa de ACLs.
- Resultados de testes não constituem prova absoluta de ausência de
  vulnerabilidades ou de resistência a concorrência adversarial.
- A confirmação dos hashes locais é uma observação desta etapa; os resultados
  do contêiner são evidências fornecidas e não foram reproduzidos em R7.

Os estados e registros anteriores devem ser preservados. Este encerramento não
autoriza limpeza, reexecução, instalação no Ubuntu, uso do par P1 ou qualquer
operação conectada. Os NO-GO operacionais dos planos anteriores não são
revogados por este aceite sintético.

## 7. Parecer e controle desta alteração

**PASS — Homologação sintética POSIX do verificador offline H2-D.3.**

Parecer limitado aos artefatos identificados pelos hashes acima, ao ambiente
sintético informado e aos controles registrados. Não há aprovação de produção.

Em R7 foi criado somente `docs/h2-d3-homologacao-posix.md`. Não foram executados
Docker, pytest, instalações, builds, conexões ou comandos operacionais. Não
houve alteração de código, testes, documentos existentes ou índice Git, nem
commit ou push. O documento permanece sujeito à revisão humana.
