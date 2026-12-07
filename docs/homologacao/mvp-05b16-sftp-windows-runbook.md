# MVP-05B.16.5 — Homologação SFTP Windows: runbook e estado dos validadores

## Objetivo e limites

Este documento registra os validadores recuperados e o supervisor preparado para uma futura validação do OpenSSH nativo do Windows contra o laboratório sintético. Não autoriza iniciar ou parar contêineres, autenticar, transferir arquivos, executar sender/importador ou acessar produção. A homologação sintética anterior do receptor e as informações de sessões anteriores são diferenciadas de evidência coletada nesta revisão.

## Arquivos e origem

Os artefatos ficam em `scripts/homologacao/sftp-windows/`:

| Arquivo | Origem e condição |
| --- | --- |
| `verify-docker.ps1` | Recuperado integralmente do código disponível na sessão. SHA-256 confere com o hash histórico estrutural `CC8DDBBA04C14FFB46297638B899A29C21DF93EC80A7445420E9E474F2C19DD0`. |
| `collect-logs.ps1` | Recuperado do código disponível com hash histórico inicial `CB180F77EB5BDCDC33C9481C14903AD46E061FE86009BDC6473F4E47B2ECB529`. Alterado nesta consolidação para impedir que logs históricos indiquem prontidão atual; a revisão alterada tem hash próprio e exige regressão aprovada. |
| `verify-ssh.ps1` | Reconstruído a partir de `docker/mvp05b14-sftp/sshd_config` e regras confirmadas. Não é a fonte histórica do comparador e não recebe o hash histórico `57D9EC8708B7FA5D8467C5FE4E19505061CD49DED8C6DB1E0A595F7A73D1A670`. |
| `supervise.ps1` | Implementação nova do núcleo de registro, coleta de processo, avaliação, decisão e proteção de caminho de evidências. Ainda não inclui adaptador concreto de comandos Docker nem um ponto de entrada operacional completo. Não está aprovado para inicialização. |
| `tests/test_mvp05b16_r413.ps1` | Regressões sintéticas dos validadores e auxiliares; deve ser executado sob política autorizada antes de qualquer uso. |

Os relatórios das Fases 4.R.7–4.R.13 e os diretórios de evidências históricos não estavam disponíveis como arquivos locais verificáveis nesta revisão. Os resultados anteriores — incluindo execuções, IDs de contêiner e logs — permanecem relatos de operador/sessões anteriores, não foram revalidados aqui.

## Contratos técnicos preservados

O comparador usa a configuração local versionada em `docker/mvp05b14-sftp/sshd_config`. As expectativas incluem autenticação somente por chave, usuário `ibd-sftp-lab`, porta 2222, chroot `/srv/sftp`, SFTP interno, sem PTY/forwarding e o valor completo:

```text
ForceCommand internal-sftp -d /inbox -u 0027
```

O parser normaliza apenas o nome da propriedade, mantém o valor completo depois do primeiro separador e rejeita propriedades esperadas ausentes, duplicadas ou divergentes. `Subsystem` é comparado como propriedade separada.

O verificador estrutural compara campos explícitos de identidade, imagem, rede, publicação, capabilities, rootfs, mounts/subpaths, recursos e estados `exited`/`running`; não compara o JSON integral do Docker como texto. Os valores de ID de contêiner e rede são os do laboratório `mvp05b16-win-native-r01` e devem ser revistos se uma nova instância autorizada vier a substituí-los.

O coletor lê stdout e stderr separadamente e retém código de saída, timeout e truncamento. Saída desconhecida ou crítica bloqueia. A mensagem de escuta só pode comprovar o estado atual quando a captura estiver em modo `Current`, com limite temporal presente e saída/código válidos. Logs em modo `Historical` retornam NO-GO para prontidão atual.

## Supervisor, identidades e evidências

O núcleo do supervisor diferencia pré-voo, coleta, avaliação, persistência e decisão. O modo `ValidateOnly` não inicia nem para contêineres. O modo operacional exige SID dedicado `S-1-5-21-2201511079-841582343-1191620483-1009`, token não administrativo, ID de autorização, ID exato do contêiner, caminho de evidências aprovado e callbacks fornecidos pelo chamador. IDs de etapa duplicados, evidência ausente, falha de gravação, estado inconclusivo ou divergência não podem produzir PASS; exposição crítica resulta em STOP_NOW.

O supervisor ainda é uma biblioteca baseada em callbacks. Como não há adaptador Docker fixo e revisado que conecte os validadores, não fornecer uma chamada operacional neste estado. Um identificador de autorização é registro de auditoria, não substitui autorização humana específica.

O local anteriormente considerado, `C:\ProgramData\IBD\homologacao\mvp-05b`, não pôde ser inspecionado pela identidade atual; o acesso foi negado. `%TEMP%` possui ACLs amplas e não foi aprovado. Nenhuma ACL foi alterada e nenhum diretório foi criado. A futura execução requer caminho existente, owner confiável, DACL protegida e explícita, leitura/execução e criação apenas do necessário pelo executor, sem direito de excluir/reconfigurar a área, sem principal genérico e sem reparse points no caminho. Código/validadores devem permanecer em área administrativa somente leitura para o executor; evidências devem ficar em diretório exclusivo por execução.

Os registros planejados usam JSON UTF-8 sem BOM, JSONL para etapas, nomes criados sem sobrescrita e limite por registro/resumo. Um PASS futuro dependerá de hash SHA-256 dos artefatos efetivamente persistidos e de inventário final que não faça autorreferência. O núcleo presente não substitui a necessidade de integrar e testar essa etapa com um adaptador concreto.

## Testes e verificações

### Fase 4.R.24.10 — Custódia preparada por administrador

**Decisão:** alternativa A, preparação administrativa prévia para uma única rodada
sintética. Este procedimento é revisável; não autoriza criação, cópia, alteração
de ACL, inicialização ou conexão. O preparador dinâmico continua bloqueado.
Referências: `supervise.ps1`, `docker-adapter.ps1` e
`audit-operational-permissions.ps1`, em `scripts/homologacao/sftp-windows/`.

#### A. Pré-condições

1. Designar o administrador `NATANZINHO\natan` para a preparação e verificar
   sua identidade e token administrativo elevado. Identificar `ibd-executor-lab`
   como conta habilitada com SID
   `S-1-5-21-2201511079-841582343-1191620483-1009`; a rodada exige token não
   elevado dessa identidade. Não criar contas nem conceder grupos nesta etapa.
2. Reservar uma identificação única da rodada. Candidatos de caminho são
   `C:\ProgramData\IBD\homologacao\mvp-05b-tools` para código e
   `C:\ProgramData\IBD\homologacao\mvp-05b-runs\<RunId>` para evidências.
   Verificar que cada recurso a criar é novo; recurso existente, acesso negado
   ou estado ambíguo interrompe. Não reutilizar a custódia histórica.
3. Inspecionar volume local, caminho absoluto e cada ancestral, inclusive raiz:
   diretório real, proprietário, DACL, ACEs explícitas/herdadas e ausência de
   reparse points. Avaliar direitos efetivos por identidade e grupos, Allow/Deny,
   propriedade e privilégios relevantes, incluindo `Delete` no objeto e
   `DeleteSubdirectoriesAndFiles` no pai. Nenhuma identidade não autorizada
   pode substituir, remover ou redirecionar código, evidências ou ancestrais
   relevantes durante a rodada. Não alterar ACLs dos ancestrais existentes.
4. O auditor R.23 pode registrar ACLs e hashes, mas informa
   `EffectiveRights=NOT_PROVEN`: suas ACEs observadas não bastam para aprovar
   direitos efetivos. A custódia histórica retornou acesso negado ao sandbox;
   essa é uma limitação anterior, não prova sobre a área proposta. Uma avaliação
   independente feita com autoridade legítima é obrigatória. Direitos
   inconclusivos ou risco de troca entre inspeção e uso implicam NO-GO.
5. Revalidar origem, aprovação e SHA-256 dos cinco scripts abaixo antes da cópia.
   Valores são referências de conteúdo, não autorização de execução:

   | Script | SHA-256 |
   | --- | --- |
   | `verify-docker.ps1` | `CC8DDBBA04C14FFB46297638B899A29C21DF93EC80A7445420E9E474F2C19DD0` |
   | `collect-logs.ps1` | `A9058F9C3783905B876F8AE2582DB09A97B3C715ADC1B000004D33BC66737E52` |
   | `verify-ssh.ps1` | `BDF26C53E239596ABD102DA1A88B1D2EAB88F9F27B76F3A41EEA8B064E1A346B` |
   | `supervise.ps1` | `5A681D3A621F4EDC50057C20DD733F43DBB0238A0FC4F014B40EAD1E4F590674` |
   | `docker-adapter.ps1` | `ACB5F4472F2D5811D5EC950E5E09AF08AECDA358C18672E39497E85589AFA92C` |

#### B. Preparação administrativa — execução futura autorizada

Matriz para diretórios novos e arquivos, sem herança ampla:

| Identidade | Código protegido | Evidências da rodada |
| --- | --- | --- |
| SYSTEM e Administradores | FullControl | FullControl |
| Executor SID terminado em 1009 | ReadAndExecute; sem escrita, exclusão, alteração de DACL ou proprietário | ReadAndExecute, ListDirectory, CreateFiles e Synchronize conforme o supervisor; sem Delete, DeleteSubdirectoriesAndFiles, ChangePermissions ou TakeOwnership |
| Outros principais | Nenhuma ACE adicional | Nenhuma ACE adicional |

1. Após autorização separada, criar os diretórios **exclusivamente novos** com
   proprietário SYSTEM ou Administradores e DACL protegida na própria criação,
   sem intervalo com permissões amplas. Criar componentes necessários apenas sob
   ancestrais aprovados; não modificar ACLs preexistentes. Se a exclusividade ou
   proteção na criação não puder ser garantida, interromper. Não usar
   `Directory.CreateDirectory` como prova de que o caminho não existia.
2. Copiar exclusivamente os cinco scripts para arquivos novos no diretório de
   código, sem sobrescrever. A origem de revisão pode ser o checkout, mas a
   execução operacional deve usar a cópia protegida. Não adicionar testes,
   credenciais, chaves ou outros arquivos. Preservar recursos parciais se houver
   falha e registrar o caminho e a operação; sem limpeza ou correção automática.
3. Conferir após a cópia os cinco SHA-256, lista exata, tipos regulares,
   ausência de links/reparse points, proprietário e ACL efetiva de diretórios e
   arquivos. A verificação anterior à cópia não elimina substituição durante a
   cópia; uma divergência ou incerteza bloqueia a aprovação.
4. Criar o diretório novo de evidências com a matriz acima e confirmar que está
   vazio. Para compatibilidade com `Test-SftpEvidenceDirectory`, a ACE do
   executor deve incluir `ContainerInherit` e `ObjectInherit`; a DACL deve ser
   protegida, conter apenas ACEs explícitas Allow para os três SIDs e cumprir
   os direitos exigidos pelo supervisor. Outros formatos equivalentes no Windows
   podem ser rejeitados pelo código: não os presumir aprovados.

#### C. Verificação independente

Outra pessoa autorizada ou verificador independente deve conferir a lista,
hashes, propriedade, ACEs, herança e reparse points dos objetos criados e a
análise de direitos efetivos dos ancestrais. Confirmar que o executor pode ler
o código e criar os arquivos de evidência previstos, mas não modificar, excluir,
substituir, alterar DACL ou tomar posse do código; confirmar também os direitos
efetivos proibidos no diretório de evidências e a proteção contra substituição
por acesso ao pai. Documentar método, identidade/token e resultados. Um teste
de escrita ou criação exige sua própria autorização e deve usar somente um
objeto sintético dedicado, nunca os arquivos aprovados; não realizar nesta fase.

Validar em leitura o contrato `Test-SftpEvidenceDirectory` sobre o diretório
vazio usando a cópia do supervisor cujo hash foi conferido. O teste do contrato
examina ACLs e vazio, mas não calcula todos os direitos efetivos dos ancestrais.
Aprovar somente com evidência independente de ambos. O auditor R.23 é auxiliar,
não ferramenta de aprovação automática. Registrar relatório com data,
identidades, caminhos, hashes, resultados e pendências; nenhuma evidência
ausente deve virar PASS.

#### D. Autorização da rodada

Revalidar imediatamente antes: conta executora SID fixado e token não elevado;
alcance do acesso existente ao daemon Docker; assinatura, procedência,
permissões de escrita e SHA-256 de `docker.exe`; aprovação humana explícita do
hash para as operações desta rodada. O hash observado
`17CBF2F5F5F7693BBEDA46E35DC930050B40AFF06F41F9F5A69E4E2DD7FC12AA`
é provisório e não constitui aprovação operacional. Não conceder acesso Docker
neste procedimento.

Revalidar pré-voo, contexto `desktop-linux`, endpoint
`npipe:////./pipe/dockerDesktopLinuxEngine`, contêiner
`1f37c5ad29caea83d301516b790f8bd92faf9b99f3db6f0c17948fc654e2b7e1`, rede
`53e4bca76e1fefbd16a88a4808f2b69bb46643c81f490e94c03fc9a9f3051b8b`,
estado `exited`, ausência de listener conflitante, binding em loopback e demais
controles estruturais. A autorização humana deve identificar responsável,
rodada, hashes, alvos e permitir explicitamente uma inicialização, `exec`
somente para `sshd -t` e `sshd -T`, parada controlada em falha e permanência
após PASS. `AuthorizationId` é identificador de registro, não verifica por si
só a autorização humana. Autenticação e transferência exigem autorização
separada. A bridge não interna mantém risco residual de saída de rede.

#### E. Conferência e selagem posterior

O executor cria arquivos com `CreateNew`: isso evita sobrescrita na criação,
mas não comprova imutabilidade posterior nem integridade contínua durante a
rodada. Após a execução, um administrador confere a lista de evidências,
estrutura, resultados, conteúdo esperado sem segredos e SHA-256; reconcilia
eventual estado parcial e falhas antes de aprovar. Em seguida sela uma cópia ou
área de custódia sob controle administrativo, protege sua ACL contra alteração
por identidades não autorizadas, valida direitos efetivos e registra inventário
e pin independente. A selagem aprovada protege posteriormente; não prova que os
arquivos não foram alterados antes dela. Divergência impede aprovação.

#### F. Falhas e recuperação

Interromper em divergência, colisão, acesso negado, hash incorreto, falta de
evidência ou ACL/identidade inconclusiva. Preservar origens, recursos parciais e
relatório; não repetir automaticamente, apagar recursos ou reparar ACLs. Em
rodada futura autorizada, seguir o contrato do supervisor para uma única parada
do alvo iniciado por ela em caso de falha; se a parada falhar ou seu resultado
for incerto, preservar o erro original e reconciliar manualmente antes de nova
ação. Não tocar nos laboratórios anteriores.

#### G. Decisão

**GO** para solicitar autorização da rodada somente após PASS independente dos
itens A–D, incluindo direitos efetivos e aceitação explícita da limitação de
integridade durante a rodada. **NO-GO** se qualquer item for FAIL, ausente ou
INCONCLUSIVE. A selagem E é condição posterior para aprovar as evidências;
nenhuma dessas etapas autoriza produção, Domínio real ou transferência.

### Fase 4.R.24 — Preparação de custódia

O candidato `scripts/homologacao/sftp-windows/prepare-operational-custody.ps1`
possui `ValidateOnly` como padrão e verifica o SID, os cinco hashes de origem e
os caminhos propostos `C:\ProgramData\IBD\homologacao\mvp-05b-tools` e
`C:\ProgramData\IBD\homologacao\mvp-05b-runs\<RunId>`. A validação é
parcial: observa proprietários, DACLs e ACEs dos ancestrais acessíveis, mas
não confirma direitos efetivos nem compatibilidade final e retorna NO-GO.
`Apply` recusa execução mesmo com confirmação, até implementação e validação
de criação com DACL protegida e análise de direitos efetivos. Não autoriza
criação, cópia ou alteração de permissões. A área histórica não é modificada.

Os testes sintéticos preparados ficam em `tests/test_mvp05b16_custody_prepare.ps1`.
Executá-los posteriormente em PowerShell 5.1 sob política legitimamente permitida:

```powershell
& .\tests\test_mvp05b16_custody_prepare.ps1
```

O contrato futuro exige SYSTEM e Administradores com controle total, executor
com leitura/execução no código e direitos restritos de criação nas evidências,
DACLs protegidas e análise dos ancestrais. A cópia deverá ser conferida por
hash após gravação e protegida contra substituição. A implementação transacional,
as regressões completas e autorização administrativa independente ainda são
necessárias; não declarar custódia pronta. A revisão R.24.1 acrescentou apenas
observações de ACL em leitura; `Apply` continua não implementado e bloqueado.

### Fase 4.R.19.1 — Pré-voo nativo somente leitura

O procedimento está materializado em [invoke-readonly-preflight.ps1](../../scripts/homologacao/sftp-windows/invoke-readonly-preflight.ps1).
Executar posteriormente no Windows PowerShell 5.1 comum, pela conta habitual do
operador, com token não elevado, política efetiva `RemoteSigned` e diretório
`C:\Projetos\integracao-bd-dominio`:

```powershell
& .\scripts\homologacao\sftp-windows\invoke-readonly-preflight.ps1
```

O script confere os cinco hashes fixados das dependências antes de carregar
qualquer uma delas; divergência, ausência ou reparse point bloqueia. Confere
caminho local do Docker, assinatura válida de Docker Inc., hash provisório
`17CBF2F5F5F7693BBEDA46E35DC930050B40AFF06F41F9F5A69E4E2DD7FC12AA`
e ausência de variáveis de processo `DOCKER_*` não vazias. Esse hash é somente
referência de integridade para leitura, não aprovação de operações mutáveis.

O provedor injetado consulta listeners com erro terminante e filtra localmente
a porta 2222. Consulta bem-sucedida sem correspondência é válida; falha real
propaga e bloqueia. O adaptador inspeciona contexto, contêiner e rede fixados,
exigindo o endpoint `npipe:////./pipe/dockerDesktopLinuxEngine`. Não grava
evidências nem exige área de custódia ou autorização operacional. A função
chamada é exclusivamente `Invoke-SftpDockerReadOnlyPreflight`.

PASS requer exatamente `docker-context` e `structural-exited`, nessa ordem,
ambas PASS, sem timeout, truncamento ou exposição crítica. Qualquer FAIL,
INCONCLUSIVE, ausência ou duplicidade encerra com erro. O resultado não autoriza
start, stop, exec, autenticação ou transferência. Não há retry automático.

Regressões preparadas em [test_mvp05b16_readonly_preflight.ps1](../../tests/test_mvp05b16_readonly_preflight.ps1):
16 casos offline com mocks. A execução funcional nesta preparação ficou
pendente porque a política da sessão é `Restricted`; não foi alterada nem
contornada. Análise sintática e conferência estática não equivalem a testes
aprovados. Executar a suíte em sessão legitimamente autorizada `RemoteSigned`:

```powershell
& .\tests\test_mvp05b16_readonly_preflight.ps1
```

Arquivo de regressão: `tests/test_mvp05b16_r413.ps1`. Comando proposto em uma sessão autorizada de Windows PowerShell 5.1:

```powershell
& .\tests\test_mvp05b16_r413.ps1
```

Nesta revisão, o parser PowerShell conseguiu analisar os arquivos sem erros de sintaxe. A tentativa de executar o conjunto foi bloqueada pela política de execução (`PSSecurityException`). Não foi usada opção de bypass, não houve alteração de política e nenhum teste funcional é declarado aprovado nesta revisão. A suíte foi ampliada para exigir diagnósticos específicos nas rejeições estruturais e para cobrir processos sintéticos, streams, código não zero, timeout, truncamento, logs históricos, divergências SSH, falha de persistência e IDs duplicados; esses casos ainda precisam de execução autorizada.

Nenhum comando Docker foi executado nesta revisão. Não houve start/stop/restart/create/run, conexão TCP/SSH/SFTP, transferência, alteração de rede/volume, sender ou importador.

## GO/NO-GO, interrupção e recuperação

**NO-GO para uma inicialização ou autenticação.** Bloqueios: execução funcional da suíte impedida pela política atual; relatórios/logs históricos não disponíveis como arquivos locais para comparação; diretório de evidências não acessível/aprovado; supervisor sem adaptador operacional concreto e sem validação ponta a ponta.

Próximo passo mínimo: disponibilizar uma área de evidências aprovada e acessível à identidade executora; permitir a execução da suíte por um ambiente/política aprovada sem bypass; implementar e revisar o adaptador somente depois dos testes sintéticos; então solicitar autorização específica para uma única validação supervisionada. Qualquer publicação externa, identidade inesperada, divergência SSH, timeout, saída truncada, evidência ausente ou falha de persistência deve encerrar a rodada, preservar os recursos e bloquear retries automáticos.

Rollback de futura rodada autorizada limita-se a parar somente o contêiner-alvo exato, caso a política aprovada e os validadores confirmem que ele foi iniciado por essa rodada. Não remover contêineres, imagens, redes, volumes, evidências ou recursos históricos automaticamente. Falha ou incerteza de stop exige interrupção e preservação para reconciliação manual.

Esta homologação permanece sintética. Ela não valida o banco Domínio, serviço do cliente nem produção.
