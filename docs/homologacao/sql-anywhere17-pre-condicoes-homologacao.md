# SQL Anywhere 17 — pré-condições para homologação de metadados

**Estado: NO-GO para execução conectada enquanto houver item bloqueante pendente.**
Este checklist prepara uma futura rodada supervisionada de metadados; não autoriza
conexão, consulta de registros de negócio, extração, transporte ou produção contínua.

## Evidência disponível e limites

- O histórico desta conversa registra **23 PASS** na suíte do supervisor e
  **141 PASS** na regressão local após as correções P0, sem consultas reais nessa
  rodada. São resultados sintéticos no ambiente de desenvolvimento, não uma
  prova no Windows do cliente; não foram repetidos para este checklist.
- O [registro da validação real](sql-anywhere17-validacao-real-2026-11.md) relata
  conexão anterior e leitura controlada; a conta utilizada **não foi comprovada
  exclusivamente de leitura**. A compatibilidade daquela conexão não comprova
  automaticamente o TLS, a identidade ou os privilégios desta futura rodada.
- O [guia do verificador](sql-anywhere17-verificador-metadados.md) descreve escopo,
  funcionamento, interpretações e limitações. A referência histórica de situação
  funcional em [MVP-03B](mvp-03b-situacao-funcional-dominio.md) refere-se a uma
  cópia local, não confirma os códigos no banco de produção.

## Pré-condições bloqueantes

Em cada linha, registrar **PASS / FAIL / INCONCLUSIVE**, data, responsável e
referência a evidência protegida. Ausência de evidência ou resultado inconclusivo
equivale a **NO-GO** para iniciar. Não registrar segredos nem identificadores
sensíveis no checklist ou em logs compartilhados.

| Requisito | Responsável | Evidência de PASS | Onde |
|---|---|---|---|
| Autorização | Responsável do cliente e responsável técnico | Autorização específica para a identidade executora, janela, destino e consulta das seis tabelas **somente por metadados**; responsável por interromper e custodiar resultado designado. | Cliente; antes de conectar |
| Artefatos e runtime | Responsável técnico e administrador Windows | Python 64 bits, pyodbc, supervisor e verificador de procedência aprovada; hashes conferidos com registro aprovado independente; arquivos e ancestrais protegidos contra substituição pelo executor ou identidades não autorizadas. Hash observado sozinho não é aprovação. | Desenvolvimento e cliente |
| Driver ODBC | Administrador Windows e DBA | Driver SQL Anywhere 17 de 64 bits instalado, procedência e versão aprovadas; arquitetura compatível com Python; chamadas ODBC de metadados disponíveis. | Cliente; diagnóstico local sem conexão |
| Job Object | Administrador Windows e responsável técnico | Na mesma identidade, sessão e política do cliente, teste sintético autorizado demonstra criação suspensa, associação antes da retomada, timeout e encerramento de worker e descendente; processo externo de teste permanece ativo. Atribuição incompatível com Job existente implica NO-GO. | Cliente; teste sintético separado |
| Console e credenciais | Administrador Windows e operador | Terminal interativo local com entrada e saída de console comprovadas; entrada oculta sem fallback ou eco. Credenciais entregues ao operador por canal aprovado, sem registro em argumento, variável, arquivo ou relatório. Não testar com credenciais reais no pré-voo local. | Cliente; sem conexão no pré-voo |
| TLS e âncora | Administrador Windows, DBA e responsável técnico | Identidade do certificado e âncora aprovadas por canal independente; SHA-256 da âncora conferido; arquivo e ancestrais protegidos contra substituição; driver e servidor comprovadamente suportam os parâmetros TLS utilizados. A verificação de hash não elimina por si só a janela de substituição anterior ao uso pelo driver. | Cliente; teste conectado requer autorização própria |
| Destino e banco | DBA e responsável técnico | Identidades aprovadas de servidor, banco e arquivo obtidas por canal independente e comparadas pelo verificador; verificação de TLS e identidade ocorre antes de coletar metadados. Divergência ou propriedade indisponível bloqueia a coleta. Valores não são registrados no relatório. | Referência antes da conexão; confirmação durante a sessão autorizada |
| Identidade e privilégios SQL | DBA e responsável do cliente | Identidade SQL efetiva e privilégios de sistema/objetos verificados por procedimento somente leitura previamente autorizado; acesso limitado aos metadados necessários, sem depender do nome do papel. A credencial ou o destino não são publicados. O verificador atual não confirma `CURRENT USER` por conta própria. | Cliente; consulta de privilégios requer autorização própria |
| Limites e evidências | Responsável técnico e operador | Prazo de 1–600 s, local de custódia e plano de interrupção aprovados; console apropriado; limite de saída ativo; procedimento para conferir encerramento do Job e preservar resultado sanitizado. Tempo para digitar valores não integra o timeout; chamadas Windows de criação e limpeza podem excedê-lo. | Cliente |

O supervisor compara as propriedades de sessão **após a conexão**. Portanto, a
autenticidade do destino na transmissão inicial de credenciais depende da validação
TLS pelo driver com certificado e âncora aprovados; a comparação posterior do nome
do banco não substitui essa garantia. Não abrir exceção se TLS for incompatível.

## Diagnósticos sem credenciais ou conexão ao banco

Os comandos a seguir são propostos para execução local pelo operador no diretório
do projeto; não foram executados no cliente nesta etapa. Não exibem credenciais nem
abrem conexão ODBC. Confirmar que o diretório e os artefatos são os aprovados antes
de executá-los. A listagem de caminhos e hashes deve permanecer em custódia adequada.

```powershell
.\.venv\Scripts\python.exe -I -B -c "import sys,struct; print('Python:',sys.version.split()[0], 'bits:',struct.calcsize('P')*8)"
.\.venv\Scripts\python.exe -I -B -c "import pyodbc; print('pyodbc:',pyodbc.version); print('driver SQL Anywhere 17:', 'SQL Anywhere 17' in pyodbc.drivers())"
Get-FileHash -Algorithm SHA256 scripts\supervise_sqlanywhere17_metadata.py, scripts\verify_sqlanywhere17_metadata.py
```

`pyodbc.drivers()` lista instalações ODBC; não demonstra conexão, versão exata do
driver nem compatibilidade funcional. Conferir versão e procedência por inventário
aprovado, sem alterar o Registro ou DSNs. Os hashes dos scripts observados na cópia
de desenvolvimento durante a preparação deste checklist são:

| Artefato | SHA-256 observado — não constitui aprovação |
|---|---|
| `supervise_sqlanywhere17_metadata.py` | `CECFD0D6C310BB78AE93F9001527E104F57A9C7D5C913A4AF41594446AFD21F5` |
| `verify_sqlanywhere17_metadata.py` | `EBB29BDB7E2061FFBE25E56510E9366BB5E25E41276C2AB32D8969725FAFF01C` |

Uma nova versão exige nova identificação e aprovação; não substituir a referência
aprovada automaticamente. Os testes sintéticos do guia não usam banco nem
credenciais, mas criam arquivos temporários e processos descartáveis; sua execução
no cliente exige autorização adequada para testes locais e não é mera inspeção de
metadados do sistema. Preservar diretórios e processos históricos.

## Verificações com autorização específica

1. O administrador e o DBA aprovam a identidade e os privilégios efetivos, sem
   experimentar escrita e sem alterar contas, políticas, firewall ou DSNs.
2. Em ambiente e janela autorizados, o responsável técnico revisa TLS, destino,
   limites e custódia; o operador executa somente o supervisor documentado no
   [guia](sql-anywhere17-verificador-metadados.md). A opção de linha de comando não
   substitui a autorização. Dados de conexão e senha são inseridos diretamente no
   terminal oculto, nunca enviados ao Codex ou incluídos na evidência.
3. Durante a sessão autorizada, identidade do servidor, banco, arquivo e criptografia
   são verificadas antes da coleta de metadados. A identidade SQL efetiva não é
   automaticamente validada pelo verificador e deve estar comprovada por um
   procedimento independente aprovado pelo DBA.
4. Apenas metadados das seis tabelas previstas são coletados. Agregados ou dados de
   empregados, ASOs e férias requerem novo plano e autorização independentes.
5. Registrar somente resultado sanitizado e sua integridade em área aprovada. A
   ausência de uma coluna ou FK nos metadados pode ser inconclusiva por permissões
   ou limitações do driver; não presumir ausência no esquema.

## Checklist final de autorização

- [ ] Cliente e responsável técnico aprovaram escopo, identidade, janela e custódia.
- [ ] Administrador Windows aprovou runtime, driver, integridade e proteção dos arquivos.
- [ ] Teste sintético de Job e console na identidade e sessão previstas: PASS.
- [ ] DBA comprovou identidade SQL e privilégios efetivos mínimos: PASS.
- [ ] DBA e responsável técnico aprovaram destino, TLS, certificado e âncora: PASS.
- [ ] Operador confirmou prazo, preservação do resultado e plano de interrupção: PASS.

**GO apenas para a coleta autorizada de metadados** se todos os itens estiverem
PASS e a autorização específica estiver vigente. Qualquer FAIL, INCONCLUSIVE ou
evidência ausente significa NO-GO. Um GO de coleta não é aceite do esquema, dos
relatórios ou da operação contínua.

## Interrupção e recuperação

Em divergência de identidade/TLS, privilégio não comprovado, erro de console,
timeout, cancelamento, saída inválida ou limpeza não confirmada: interromper, não
repetir automaticamente, preservar o resultado sanitizado e comunicar o responsável
pelo procedimento acordado. O Job encerra somente processos sob seu controle; se a
limpeza não for comprovada, o administrador deve reconciliar manualmente os
processos identificados, sem encerrar serviços por nome. A falha ou o término forçado
não são PASS; verificar também eventual sessão remanescente com o DBA antes de
qualquer nova autorização. Não registrar credenciais, strings de conexão ou dados
pessoais na evidência.
