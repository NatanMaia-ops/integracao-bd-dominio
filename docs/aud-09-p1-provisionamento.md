# AUD-09 P1 — Provisionamento sintético supervisionado

Este documento reúne o roteiro planejado e as evidências da execução
supervisionada de 21/11/2026. A rodada criou as seis tabelas sintéticas,
confirmou V0 em nova conexão, criou as contas dedicadas, aplicou os grants
mínimos e concluiu a auditoria inicial dessas tabelas.

A avaliação de privilégios herdados de `PUBLIC`, a verificação de
`request_timeout=15` e a persistência após reinicialização do servidor
seguem pendentes, assim como os testes de atualização efetiva, reversão
e concorrência. A auditoria inicial, por si só, não libera o ensaio V0/V1.
Sender, agendamento e integração com dados reais ficam fora deste marco.

As instruções de pré-verificação e execução são referência para futuras
etapas autorizadas. Cada etapa conectada requer autorização específica.

## Estado confirmado antes do P1

Registro histórico da situação anterior à execução de 21/11/2026.
Para as evidências posteriores, consulte o registro da execução
supervisionada ao final deste documento.

- O banco `aud09_sintetico` foi criado e passou por verificação física.
  A instância identificada usava SQL Anywhere `17.0.11.8360`, servidor
  `IBD_AUD09_LAB` e identidade administrativa `aud09_admin`.
- Os arquivos verificados, `aud09_sintetico.db` e `aud09_sintetico.log`,
  ficam em `C:\Users\natan\AppData\Local\IBD-AUD09-Lab`. A DACL da raiz
  é restrita a `natan`, `SYSTEM` e Administradores.
- O SNAPSHOT foi habilitado e `SnapshotIsolationState = On` foi observado
  na instância então verificada. A persistência após nova inicialização
  continua pendente.
- A última instância identificada do laboratório, PID `22964`, foi
  encerrada corretamente. A verificação também identificou uma instância
  adicional, PID `26592`, de finalidade indeterminada. Esses PIDs são
  históricos. O inventário atual deve confirmar quais processos existem
  e a que instância e arquivos pertencem.
- O esquema AUD-09, as contas `aud09_reader` e `aud09_writer` e a massa V0
  aguardam provisionamento. O acesso efetivo de `aud09_admin`, incluindo
  `MONITOR` e os demais privilégios das etapas P1, ainda precisa ser
  comprovado.
- Os seis scripts P1 foram corrigidos e seus SHA-256 foram registrados.
  A última execução offline relatou 202 testes aprovados e zero falhas.
  A execução conectada dos scripts P1 ainda depende de autorização.

Os seis scripts repetem o mesmo literal de caminho completo na guarda
de identidade. A comparação normaliza apenas barras e maiúsculas.
Revise os seis juntos em qualquer mudança de destino. O executor V0/V1
continua vinculado ao caminho anterior e requer revisão separada antes
de ser usado com o novo destino.

## Pré-verificação do host e da instância

1. A partir do registro de criação do laboratório, confirme que o banco foi
   criado vazio para o ensaio, sem cópia ou restauração de dados reais.
   Ausência de objetos inesperados, caminho conhecido e UUID são controles
   complementares. Preserve a evidência de procedência antes de qualquer DDL.
2. No Windows, confira o volume fixo local e o caminho efetivo, incluindo
   todos os ancestrais até a raiz do volume. Rejeite links, junções,
   pontos de montagem inesperados e redirecionamento. Examine proprietário,
   ACLs e direitos efetivos para leitura, escrita, exclusão e substituição do
   arquivo, diretório, ancestrais e arquivos auxiliares. Confirme que identidades
   não autorizadas não podem trocar o banco ou seus auxiliares.
3. Correlacione o PID do servidor com o executável SAP local verificado,
   SQL Anywhere 17.0.11.8360, configuração de inicialização e os arquivos
   `C:\Users\natan\AppData\Local\IBD-AUD09-Lab\aud09_sintetico.db` e
   `C:\Users\natan\AppData\Local\IBD-AUD09-Lab\aud09_sintetico.log`.
   Identifique os processos presentes no momento da verificação, inclusive
   qualquer instância adicional. Confirme que só o banco sintético está
   carregado na instância alvo e que a conexão administrativa usará
   SharedMemory. Interrompa diante de processo, arquivo auxiliar, volume,
   permissão ou origem inconclusivos.
4. Registre os SHA-256 dos scripts revisados. Trabalhe numa janela de manutenção
   exclusiva, sem outros clientes nem ferramentas que reconectem
   automaticamente. O administrador precisa de visibilidade de todas as
   conexões, incluindo `MONITOR` e acesso a `sa_conn_info`. Confirme também
   os privilégios de criação de usuários e esquema, carga e concessão
   exigidos em cada etapa. Uma lista com
   visibilidade restrita não comprova exclusividade. Entre verificações, a
   exclusividade depende do controle de acesso à instância.

Comandos **propostos** para inspeção local, a partir do checkout revisado.
Confira também o arquivo de log do banco após identificar seu caminho por
metadados, sem abrir seu conteúdo.

```powershell
Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:'" |
    Select-Object DeviceID, DriveType, ProviderName
$db = 'C:\Users\natan\AppData\Local\IBD-AUD09-Lab\aud09_sintetico.db'
$targets = @(
    $db
    for ($ancestor = [IO.DirectoryInfo]::new((Split-Path -Parent $db)); $ancestor; $ancestor = $ancestor.Parent) {
        $ancestor.FullName
    }
)
foreach ($target in $targets) {
    Get-Item -LiteralPath $target -Force | Select-Object FullName, Attributes, LinkType, Target
    Get-Acl -LiteralPath $target | Select-Object Path, Owner, Access
}
Get-CimInstance Win32_Process -Filter "Name='dbsrv17.exe' OR Name='dbeng17.exe'" |
    Select-Object ProcessId, ExecutablePath
Get-ChildItem -LiteralPath .\docs\sql\aud09-p1 -Filter '*.sql' -File |
    Get-FileHash -Algorithm SHA256
```

`DriveType=3` é o resultado esperado. Faça a correlação da configuração de
inicialização em visualização administrativa protegida. Evite exportar a linha de
comando do processo, que pode conter valores sensíveis.

> **Roteiro para uma nova cópia vazia.** A criação do esquema, a carga V0,
> a criação das contas e a aplicação dos grants já foram executadas no
> banco `aud09_sintetico`. Não repita essas etapas na instância provisionada.
> Reutilize este roteiro somente em uma nova cópia sintética vazia, após nova
> verificação da identidade física e com autorização específica.
>
> Na instância existente, qualquer retomada deve começar pela reconciliação
> somente leitura da identidade, dos objetos, do marcador V0, das contas,
> das permissões e das transações.

## Sessão administrativa e execução por pontos de parada

1. **Identidade e catálogo, somente leitura.** Inicie a versão verificada de
   Interactive SQL com `dbisql.exe -nohistory -onerror exit`. Na tela de
   conexão use `aud09_admin` na instância já em execução e verificada
   após uma reabertura autorizada separadamente. Use os parâmetros
   `ServerName=IBD_AUD09_LAB;DatabaseName=aud09_sintetico;LINKS=SharedMemory;ASTART=NO`.
   Se a instância estiver indisponível, interrompa a etapa.
   Forneça a autenticação apenas pelos campos protegidos do cliente. Mantenha
   `SQLCONNECT` ausente, sem DSN ou fallback. Confira o perfil antes de abrir
   a sessão. Use uma única sessão administrativa por vez.

   No Interactive SQL, use temporariamente:

   ```sql
   SET TEMPORARY OPTION auto_commit = 'Off';
   SET TEMPORARY OPTION commit_on_exit = 'Off';
   SET TEMPORARY OPTION isql_print_result_set = 'All';
   ```

   Execute cada `READ` separadamente com caminho absoluto para o arquivo
   conferido. Exemplo para o checkout habitual, com barras invertidas
   escapadas no literal:

   ```sql
   READ 'C:\\Projetos\\integracao-bd-dominio\\docs\\sql\\aud09-p1\\00-inspect.sql';
   ```

   Após reabrir a instância e antes de qualquer DDL/DML, exija nova
   confirmação de `SnapshotIsolationState = On` no destino verificado.
   Confira servidor, nome do banco, caminho físico completo, versão,
   SharedMemory, `aud09_admin` e ID de sessão. Confirme `MONITOR` efetivo e
   visibilidade integral de sessões, além dos privilégios necessários à
   etapa seguinte. Interrompa se qualquer verificação falhar ou for
   inconclusiva. O inventário deve conter somente a base
   autorizada de objetos do catálogo, sem objetos de aplicação desconhecidos.
   Para início limpo, os três nomes reservados de usuário devem estar ausentes
   e os nomes das seis tabelas reservadas devem estar livres em todos os
   esquemas. Exija que `sa_db_list` mostre somente o banco autorizado e que
   `sa_conn_info` mostre somente a conexão administrativa, sem operações
   pendentes. Inspecione cada conjunto de resultados antes de avançar.
   Após reconectar, repita a inspeção com um novo ID de sessão.
2. **Esquema.** Execute `READ` de `10-schema.sql`. O arquivo prepara o
   proprietário separado `bethadba`, sem senha, e as seis tabelas. Não
   configure mapeamentos externos para esse proprietário. Inspecione tipos, PKs,
   FKs e ausência de triggers, objetos proxy ou outros efeitos colaterais.
   Confirme que todas as tabelas estão vazias. DDL pode confirmar
   implicitamente. Uma falha pode deixar proprietário ou parte do esquema.
3. **V0 e marcador.** Gere um UUID v4 fora do banco, por exemplo
   `[Guid]::NewGuid().ToString('D')` no PowerShell. Registre-o no controle
   administrativo junto da identificação da cópia e das aprovações. Crie uma
   variável de conexão com o valor desse registro. O exemplo abaixo é um molde
   deliberadamente incompleto e deve ser preenchido com o UUID aprovado:

   ```sql
   CREATE VARIABLE p1_uuid UNIQUEIDENTIFIER;
   -- SET p1_uuid = CAST('<UUID v4 aprovado>' AS UNIQUEIDENTIFIER);
   ```

   Execute `READ` de `20-seed-v0.sql`, seguido de `25-verify-v0.sql` na
   mesma sessão. A carga exige modo transacional, marcador v4 e tabelas vazias.
   Verifique todos os resultados, inclusive a linha de cada entidade e
   `marker_matches = 1`. Somente após essa conferência, autorize e execute
   um `COMMIT` explícito. Diante de falha antes do commit, faça rollback
   apenas da sessão de carga identificada, quando ainda estiver acessível.
   Em nova sessão verificada, redefina `p1_uuid` e confirme V0 persistida com
   `25-verify-v0.sql`. A versão v4 armazenada em `VARCHAR(36)` mantém o
   formato textual esperado pelo executor ODBC.
4. **Contas.** Crie os dois usuários no SQL Central, um por vez, em contexto
   cuja identidade física e UUID tenham sido conferidos na própria conexão
   administrativa. Use os campos protegidos para senhas novas e distintas,
   compatíveis com a política de login e a serialização conservadora do
   conector. Não use scripts, argumentos de processo ou evidências para
   transportar senhas. A forma SQL de referência é
   `CREATE USER aud09_reader IDENTIFIED BY <segredo>` e
   `CREATE USER aud09_writer IDENTIFIED BY <segredo>`. Verifique cada conta
   após salvar. Mantenha as credenciais sob controle administrativo até
   completar a auditoria. Feche o SQL Central antes de voltar a uma sessão
   Interactive SQL exclusiva, repita a identidade e configure `p1_uuid`
   pelo registro. Execute `READ` de `30-grants-minimo.sql` uma única vez.
   Inspecione os grants e sua persistência antes de seguir. Trate criação de
   conta e concessões como potencialmente persistidas após falha.
5. **Auditoria e handoff.** Execute `READ` de `40-audit.sql` na mesma
   instância comprovada. Revise cada resultado e o painel **Show Inherited**
   do SQL Central. Cruze concessões de tabela e coluna com a hierarquia de
   cada conta, incluindo `PUBLIC`. O script exige `MONITOR` e
   `MANAGE ROLES`. Avalie também propriedade de
   objetos, delegação, rotinas executáveis com direitos do definidor,
   mapeamentos de login e privilégios administrativos, inclusive concedidos
   indiretamente. Recuse qualquer resultado não explicado pela matriz.
   Prove, em verificações de leitura autorizadas das contas dedicadas, o
   acesso ao marcador esperado e a configuração efetiva prevista de
   `request_timeout=15`. Configurar essa opção, se necessário, requer
   aprovação própria, restrita às contas do laboratório. Encerre cada sessão
   e reconcilie o inventário de conexões no servidor. Só então registre a
   revisão com o UUID para a futura variável
   `IBD_AUD09_PRIVILEGES_REVIEWED_ID`. Não ligue as flags do ensaio.

Se `READ` falhar, o cliente deve parar com `-onerror exit`. Fechamento do
cliente ou perda de conexão exigem verificação do servidor antes de assumir
rollback. O esquema e os grants não devem ser tratados como transação única.
[SAP — Interactive SQL](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/813b167e6ce210149a60c94ce1563ea7.html)
· [SAP — opções do cliente](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/81783b066ce210148892e3cd8a7e768b.html)
· [SAP — commits implícitos](https://help.sap.com/docs/SAP_SQL_Anywhere/8534f27c56354283bd00fc8f77adaf94/3bf212776c5f1014bb1ae6f683282f1e.html?locale=en-US&state=PRODUCTION&version=17.0)
· [SAP — criação de usuários](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/816d263c6ce210148f909e2f4155d76c.html)
· [SAP — auditoria de privilégios](https://help.sap.com/docs/SAP_SQL_Anywhere/61ecb3d4d8be4baaa07cc4db0ddb5d0a/8152c3d16ce21014bd218a44b5c602eb.html)

## Esquema, V0 e matriz de acesso

| Objeto `bethadba` | PK e relação | Conteúdo V0 | Leitora | Escritora |
|---|---|---|---|---|
| `geempre` | `codi_emp` | Empresa 909, `AUD09 V0` | SELECT | SELECT da chave e UPDATE de `nome_emp` |
| `fofiliais` | Empresa + filial, FK para empresa | Empresa 909, filial 1, `AUD09 FILIAL` | SELECT | Sem grant |
| `foempregados` | Empresa + empregado, FK composta para filial | Empresa 909, empregado 1, filial 1, `AUD09 V0`, matrícula `AUD09-1`, admissão 2024-01-01 | SELECT | SELECT das chaves e UPDATE de `nome` |
| `FOFERIAS_AQUISITIVOS` | Empresa + empregado + período, FK composta para empregado | 909/1/1, 2024-01-01 a 2024-12-31, limite 2025-12-31, dias 30/0/0, situação `V0` | SELECT | SELECT das chaves e UPDATE de `situacao`, `dias_gozados` |
| `FOEMPREGADOS_ATESTADOS_OCUPACIONAIS` | Empresa + empregado + ASO, FK composta para empregado | 909/1/1, 2025-01-01, tipo `V0`, validade 2026-01-01 | SELECT | SELECT das chaves e UPDATE de `tipo` (sem INSERT ou DELETE) |
| `aud09_provisioning` | `provisioning_id` | Um UUID v4 aprovado | SELECT | SELECT |

O DDL usa `INTEGER` nas chaves, `VARCHAR` no texto, `DATE` nas datas e
`DECIMAL(6,2)` nos dias. O SELECT das chaves da escritora atende aos
predicados de UPDATE com verificação ANSI. Não altere essa opção
para facilitar o ensaio. A escritora não recebe DDL, administração ou
delegação. Não foram concedidos `INSERT` ou `DELETE` diretamente às
contas dedicadas nas tabelas sintéticas. Os privilégios de `UPDATE` são
restritos às colunas indicadas na matriz. A avaliação do acesso efetivo,
incluindo privilégios herdados de `PUBLIC`, continua pendente.
[SAP — GRANT](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/8170c6fc6ce2101493ffcb6a7d1caba8.html)
· [SAP — privilégios por coluna](https://help.sap.com/docs/SAP_SQL_Anywhere/93079d4ba8e44920ae63ffb4def91f5b/3be726d16c5f1014a99fa1418cc708d9.html)

## Recuperação e aceite

- Erro de identidade, visibilidade, autorização, esquema ou privilégios
  interrompe a etapa. Preserve a ordem dos comandos, o último resultado
  confirmado, IDs de sessão e diagnósticos sanitizados.
- Após falha parcial, recoloque a instância sob acesso administrativo
  exclusivo e reconcilie em modo somente leitura objetos, UUID, V0,
  contas, grants e transações. Use `sa_conn_info` e `UncommitOps` para
  observar sessões que ainda existam. Se o COMMIT foi enviado e o retorno
  se perdeu, trate o resultado como incerto até reconciliar o estado de uma
  nova sessão. Não repita os scripts nem faça limpeza automaticamente.
- Se a reconstrução for aprovada, preserve a cópia anterior e seus
  auxiliares. Depois da parada controlada da instância identificada, use
  uma nova cópia descartável em outra raiz, com outro UUID. Um caminho novo
  exige revisão explícita do destino antes de voltar a usar o executor.
  Não sobrescreva arquivo ativo nem restaure automaticamente um estado
  desconhecido. Uma retomada pontual exige novo plano e autorização.
- P1 só é aceito com procedência, destino físico, esquema, V0 e UUID
  persistidos, contas com acesso efetivo aderente à matriz e encerramento
  verificado. O registro de 21/11/2026 documenta os resultados da execução
  no build 8360, a persistência de V0 e do UUID após reconexão e as
  verificações iniciais de acesso. A auditoria inicial ainda não comprova
  o atendimento integral aos critérios de aceite. A validação dos tipos
  retornados pelo driver ainda requer evidência em etapa autorizada.

## Registro da execução supervisionada - 2026-11-21

Este registro consolida as evidências da rodada. Cada resultado vale
para as condições observadas naquela execução. As validações em aberto
estão listadas em **Pendências e limites**.

### Ambiente e dados sintéticos

- Servidor validado: `IBD_AUD09_LAB`, SQL Anywhere 17.0.11.8360.
- Processo observado durante a execução: PID `708`.
- Banco: `aud09_sintetico`, no diretório local protegido do laboratório.
- Seis tabelas criadas sob propriedade de `bethadba`.
- Carga V0 confirmada com `COMMIT` explícito.
- Persistência de V0 verificada após reconexão administrativa.
- UUID V0: `1871b842-ca6e-4fc7-9468-0b49989bda32`.
- Contagens finais verificadas: um registro em cada uma das seis tabelas.
- Empresa 909: `AUD09 V0`, preservada após os testes de permissões.

### Contas e permissões

- `aud09_reader` e `aud09_writer` criados no laboratório.
- Concessões aplicadas conforme `30-grants-minimo.sql`.
- `aud09_reader`: SELECT nas seis tabelas sintéticas.
- `aud09_writer`: SELECT limitado e UPDATE em colunas específicas.
- Nenhum `INSERT` ou `DELETE` foi concedido diretamente às contas dedicadas nessas tabelas.
- Auditoria do catálogo: 11 entradas de permissão de tabela
  e 14 entradas de permissão por coluna.
- As 14 concessões por coluna apresentam `is_grantable = N`.

### Testes e auditoria

- Autenticação de ambas as contas validada.
- Leitura das seis tabelas pelo reader validada.
- UPDATE do reader em geempre bloqueado.
- SELECT não autorizado do writer em nome_emp bloqueado.
- UPDATE do writer com predicado `1 = 0` aceito sem erro relatado.
- Nenhuma linha foi modificada nesse teste.
- `40-audit.sql` executado e resultados analisados.
- Última verificação: sessão administrativa 16, `UncommitOps = 0`.

### Pendências e limites

- Testes de atualização efetiva, reversão e concorrência ainda pendentes.
- Persistência após reinicialização do servidor ainda não comprovada.
- Privilégios gerais herdados de `PUBLIC` exigem avaliação separada.
- Verificação de `request_timeout=15` ainda pendente.
- Sender, agendamento e integração com dados reais fora deste marco.
- Nenhuma flag de habilitação do ensaio deve ser ativada
  apenas com base nestas evidências.
