# MVP-05B.4 — Plano mínimo de provisionamento Windows 11 + WSL2

**Estado:** planejamento documental. Não provisionado, não conectado e não ensaiado.
**Referências:** `docs/ensaio-sincronizacao-sintetica.md` (variante WSL2 e roteiro de VMs preservado) e `docs/operacao-diaria.md` (contrato do receptor, grupos e permissões).

## 1. Escopo e evidências de partida

Este plano parte das informações fornecidas pelo operador na MVP-05B.2; elas não foram revalidadas nesta etapa. O laboratório Host-Only A→B e seus caminhos, contas, chaves, inbox, controles, histórico e banco permanecem congelados e fora do escopo.

| Informação fornecida | Consequência para o plano |
|---|---|
| Operador Windows `NATANZINHO\natan`; `C:\IBD-Lab` herda `Modify` para usuários autenticados | Não criar a nova rodada abaixo dessa raiz. A raiz exclusiva deverá receber DACL explícita, protegida contra herança ampla, antes de conter código ou estado. |
| `ssh.exe` e `sftp.exe` existem em `C:\Windows\System32\OpenSSH`, mas não há hashes aprovados | Presença não equivale a procedência. Obter referência confiável e aprovar hash/catálogo antes de execução. |
| `scripts/lab_sender.py` existe, mas a proteção da cópia executada não foi comprovada | Não executar do checkout gravável. Usar distribuição/cópia revisada, imutável para a identidade executora e com procedência registrada. |
| WSL Ubuntu 24.04.5, usuário atual `natan` UID/GID 1000, ext4 em `/`, DrvFs em `/mnt/c` | A conta atual não deve acumular as funções SFTP, importador e painel. Estado Linux ficará em ext4, após inspeção dos mounts e ancestrais. |
| WSL `eth0` `172.29.143.140/20`, gateway `172.29.128.1`, rota padrão | Existe caminho de saída; isso não é isolamento sem gateway. A exposição e o alcance Windows↔WSL precisam ser delimitados antes de iniciar SSH. |
| Contas `ibd-sftp-lab`, `ibd-import`, `ibd-web` não encontradas; sem listeners 22/2222 observados | Nenhuma identidade/serviço está provisionada. A disponibilidade dos IDs numéricos deve ser confirmada novamente antes de qualquer criação. |
| Listeners `127.0.0.1:5432` e `127.0.0.1:5433` existentes | Preservar integralmente. Não parar, reconfigurar, redirecionar ou reutilizar essas portas. |
| Destino atual do sender: `192.168.253.20:2222` | É o destino compilado para a VM da receita histórica; não foi demonstrado como SFTP WSL local. Não executar com esse destino nesta arquitetura. |

## 2. Área Windows exclusiva

### Raiz proposta, ainda inexistente

Usar `C:\IBD-MVP05B\<run-id>` — fora do repositório, fora de `C:\IBD-Lab` e fora dos laboratórios anteriores. `<run-id>` será criado somente após autorização e deverá ser novo e exclusivo. Antes de gravar qualquer conteúdo, a criação deverá estabelecer uma DACL protegida, sem herdar permissões amplas do pai. Não alterar ACLs de `C:\`, `C:\IBD-Lab` ou outros projetos.

Proposta de permissões mínimas:

| Área | Proprietário e direitos propostos |
|---|---|
| Raiz e `code` | `BUILTIN\Administradores` e `NT AUTHORITY\SYSTEM`: controle total. A identidade executora aprovada: leitura, execução e travessia, sem criar, alterar ou excluir código. Nenhuma permissão de escrita para `Usuários` ou `Usuários autenticados`. |
| `ssh` | Administradores/SYSTEM: controle total; identidade executora: somente leitura/travessia necessárias para chave dedicada e `known_hosts`. Sem herança ampla nem outras identidades de leitura. A chave privada deverá ser específica desta rodada e não será criada nesta etapa. |
| `out`, `evidence` e `logs` | Administradores/SYSTEM: controle total; identidade executora: modificar somente esses diretórios. `out` contém snapshot, status e lock do sender porque o executor passa essa pasta a `run_daily_sender`; separar o estado do sender sem mudar o contrato requer revisão/autorização de código. `evidence` é a trilha pré/pós-tentativa; `logs` recebe somente saída sanitizada. Nenhum deles deve conter chave, senha ou payload de dados pessoais. |
| Python e OpenSSH | Usar instalações cuja procedência, hash/catálogo e ACLs tenham sido aprovados. A identidade executora não pode substituir executáveis, módulos ou ancestrais. |

O proprietário/administrador responsável por instalar e proteger `code`, runtime e chave ainda precisa ser designado. Se a identidade executora também for dona/admin dos artefatos ou puder mudar suas ACLs, a separação não está comprovada. A identidade Windows informada para o operador não é automaticamente a identidade autorizada para executar o sender.

Layout proposto:

```text
C:\IBD-MVP05B\<run-id>\code\       cópia revisada e somente leitura do executor/pacote
C:\IBD-MVP05B\<run-id>\ssh\        identidade cliente e known_hosts exclusivos
C:\IBD-MVP05B\<run-id>\out\        snapshot sintético temporário e estado local necessário
C:\IBD-MVP05B\<run-id>\evidence\   UUID, generated_at, destino e SHA-256 pré-envio/pós-envio
C:\IBD-MVP05B\<run-id>\logs\       logs restritos e sanitizados
```

Antes de liberar execução, revisar a ACL efetiva da raiz e de cada ancestral, o proprietário, regras herdadas/negadas, hard links/reparse points e permissões efetivas da identidade executora. Confirmar que ela não consegue substituir código, Python, OpenSSH ou `known_hosts`; pode gravar apenas em `out`, `evidence` e `logs`; e lê a chave apenas no escopo necessário. O conteúdo executado não pode vir de uma instalação editável no checkout. A validação inclui origem/hash da distribuição e o caminho efetivo dos imports Python, não apenas o arquivo `lab_sender.py` isolado.

## 3. Identidades e filesystem Linux

### Identidades propostas

Reutilizar os IDs numéricos documentados em `docs/operacao-diaria.md` somente se estiverem livres e forem aprovados para esta distribuição. Os nomes abaixo são novos nomes de projeto; nenhuma conta ou grupo será criado agora.

| Função | Conta/UID | Grupo primário/GID | Grupos suplementares |
|---|---:|---|---|
| Painel, leitura do SQLite | `ibd-web`, 10001 | `ibd-mvp05b-web`, 10001 | nenhum |
| Importador, controle e SQLite | `ibd-import`, 10002 | `ibd-mvp05b-import`, 10002 | `ibd-mvp05b-web` (10001) e `ibd-mvp05b-inbox` (10003) |
| SFTP restrito ao inbox | `ibd-sftp-lab`, 10003 | `ibd-mvp05b-inbox`, 10003 | nenhum |

Usar `nologin` para as três contas, com `ForceCommand internal-sftp` somente para a conta SFTP. O grupo inbox deve ser novo e exclusivo, nunca o grupo histórico `ibd-sftp`. Confirmar previamente que UID/GID estão livres, não há associação herdada ou inesperada e o importador é membro dos grupos necessários. Se qualquer número estiver ocupado ou a semântica local divergir, parar e aprovar outra matriz; não deslocar IDs automaticamente.

### Layout Linux proposto em ext4

Todos os caminhos são propostas, não existem por confirmação nesta etapa. Inbox e controle precisam estar no mesmo filesystem (`st_dev`), embora sejam diretórios distintos. SQLite fica fora de ambos. Confirmar `findmnt`, ancestrais, travessia, ACLs, links e proprietários antes de aceitar a topologia.

| Caminho proposto | Dono:grupo / modo | Regra |
|---|---|---|
| `/srv/ibd-mvp05b/<run-id>` e ancestrais do chroot | `root:root`, `0755`; sem escrita por não privilegiados | Ancestrais do `ChrootDirectory` root-owned e não graváveis pelo SFTP/importador. Confirmar filesystem e ausência de mounts/ACLs inesperados. |
| `/srv/ibd-mvp05b/<run-id>/sftp/chroot` | `root:root`, `0755` | Raiz do chroot dedicada; o usuário SFTP não pode escrever nela. |
| `/srv/ibd-mvp05b/<run-id>/sftp/chroot/inbox` | `ibd-import:ibd-mvp05b-inbox`, preferencialmente `3730`; `3770` somente se necessário e aprovado | Escrita/travessia do grupo para publicação; sticky bit preserva arquivos de donos diferentes. SFTP não recebe acesso a controle ou SQLite. O importador valida dono/grupo/modo. |
| `/srv/ibd-mvp05b/<run-id>/control` | `ibd-import:ibd-mvp05b-import`, `0700` | Fora do chroot e inbox, no mesmo filesystem do inbox, inacessível ao SFTP e web. |
| `control/incidents.sqlite3` e `control/incidents.initialized` | `ibd-import:ibd-mvp05b-import`, `0600`, arquivo regular e link único | Par v2 exclusivo, marcador e banco com o mesmo UUID, esquema esperado e `integrity_check=ok`; sem WAL/auxiliares ou concorrência não reconciliada. |
| `/var/lib/ibd-mvp05b/<run-id>/panel` | `ibd-import:ibd-mvp05b-web`, `0750` (ou diretórios equivalentes com travessia mínima) | Importador grava como dono; painel somente atravessa/lê; nenhum direito de escrita do grupo web. Confirmar cada ancestral. |
| `panel/painel.sqlite3` | `ibd-import:ibd-mvp05b-web`, `0640` após política de grupo | `IBD_SQLITE_READ_GID=10001` somente no importador/CLI de manutenção quando aplicável. A leitura web é `mode=ro`; grupo web não grava no arquivo nem diretório. Sem configuração de grupo validada, permanecer `0600` e não habilitar o painel. |
| `/var/lib/ibd-mvp05b/<run-id>/evidence` | `ibd-import:ibd-mvp05b-import`, `0700` | Evidência operacional sem payload ou segredos; escrita somente por identidade autorizada. |

Variáveis futuras do receptor/importador, conforme o contrato existente:

```text
IBD_INBOX_SENDER_UID=10003
IBD_INBOX_SHARED_GID=10003
IBD_RECEIVER_STATE_DIR=/srv/ibd-mvp05b/<run-id>/control
IBD_SQLITE_READ_GID=10001    # somente quando o grupo e a política de leitura forem comprovados
# IBD_INBOX_OWNER_UID: ausente ou igual ao UID do importador; não apontar a outro usuário
```

Definir o inbox real como `/srv/ibd-mvp05b/<run-id>/sftp/chroot/inbox` e o banco como `/var/lib/ibd-mvp05b/<run-id>/panel/painel.sqlite3`. O grupo de inbox não pode ser o GID primário do importador nem o GID de leitura SQLite. A validação do receptor deve confirmar o modo aceito, UID/GID, `st_dev`, ausência de controle dentro do inbox e status do par v2. A tabela acima deve ser conferida contra o código vigente antes de emitir comandos de criação; qualquer divergência suspende a execução.

## 4. Rede e SFTP local

### Estratégia candidata, condicionada a prova

O destino `192.168.253.20:2222` é próprio da VM de laboratório histórica. O `lab_sender.py` expõe `--host`, mas mantém uma allowlist compilada que fixa porta, usuário e diretório remoto (`/inbox`) para cada host. Portanto, passar `127.0.0.1` atualmente é recusado: não se trata de uma configuração livre.

Alternativa mínima para avaliação futura: adicionar, em cópia/revisão isolada do executor e seus testes, uma entrada explícita e restrita para `127.0.0.1:2222`, mantendo usuário SFTP dedicado e `/inbox`; preservar sem alteração a entrada da VM para a receita histórica. O CLI aceita `--host`, mas não expõe `--port`; a allowlist escolhe porta, usuário e diretório remoto. Não adicionar fallback, DNS, wildcard, variável não validada ou substituição silenciosa. Esta alteração exige autorização de código independente e revisão dos testes. Só é aceitável se uma inspeção demonstrar que o `localhostForwarding` efetivo entrega a conexão exclusivamente à distribuição WSL pretendida e que o serviço escuta apenas no endereço/porta aprovados. Caso contrário, a conexão não é autorizada pelo plano; outra arquitetura e autorização serão necessárias.

Antes de qualquer conexão futura:

- Confirmar modo de rede WSL, interface, rota padrão, encaminhamento, proxy/portproxy, firewall Windows/Linux e listeners em ambos os sistemas. Provar que Windows alcança o SFTP e que outra interface/LAN/Internet não alcança esse listener. Um endereço NAT privado não prova isolamento.
- Preservar listeners PostgreSQL já existentes em `127.0.0.1:5432` e `5433`; verificar disponibilidade da porta candidata sem parar nem alterar esses serviços. Qualquer conflito bloqueia; não escolher outra porta automaticamente.
- Configurar, sob autorização própria, sshd dedicado/limitado à conta SFTP: `ChrootDirectory` root-owned, `ForceCommand internal-sftp`, autenticação por chave apenas, sem senha/keyboard-interactive, shell, TTY, forwarding TCP/agente/StreamLocal, X11 ou túnel. Aplicar `DisableForwarding yes` e `AllowStreamLocalForwarding no` conforme validação da versão OpenSSH. Não aplicar configuração global ou tocar em outros usuários.
- Validar sintaxe e configuração efetiva (`sshd -t`, `sshd -T -C`) antes de recarga; manter console local e rollback preparado. Comparar `ibd-sftp-lab` e conta administrativa de controle antes/depois. Nenhuma recarga é autorizada por este plano.
- Obter fingerprint da host key por fonte local confiável no console da distribuição; criar `known_hosts` privado com entrada exata `[127.0.0.1]:2222`. Não aceitar chave automaticamente nem substituir por `ssh-keyscan`.
- Obter hash/catálogo aprovado de `ssh.exe` e `sftp.exe` a partir de referência confiável independente; conferir versão, arquitetura, assinatura/procedência e ACLs. Hash recém-calculado localmente não aprova o binário. O executor precisa usar `StrictHostKeyChecking=yes`, arquivo `known_hosts` exclusivo, chave exclusiva e sem configuração SSH global/agente.

WSL2 continua compartilhando kernel/host e possui rota padrão. Mesmo que o forwarding de localhost seja comprovado, o resultado não equivale às VMs sem gateway e não demonstra isolamento contra o administrador/comprometimento do Windows nem contra redes do host.

## 5. Estado v2, exclusividade e evidências

Antes de inicializar o estado, confirmar que todos os caminhos são novos e que inbox está vazio, sem `.part`, quarentena, status ou sinais de uso anterior; controle e SQLite não contêm banco, marcador, journal, lock ou status órfão. Nenhuma evidência histórica será copiada. Estado não vazio/ambíguo significa parar, preservar e reconciliar; não apagar nem substituir.

Somente após autorização de provisionamento Linux, um responsável executaria o procedimento oficial `maintenance init-incidents` uma vez, como importador, para o novo inbox e controle. Não fabricar o marcador. Depois, uma inspeção autorizada deve conferir arquivo regular, dono/modo/link único, `st_dev` compartilhado inbox/controle, schema e UUID correspondentes do par, `PRAGMA integrity_check=ok`, journal mode permitido, ausência de WAL/auxiliares e ausência de processo concorrente. A inicialização e a verificação de integridade não provam ausência de importações; preservar evidência de que a instalação começou vazia.

Importador e manutenção devem compartilhar o lock do receptor e nunca operar em paralelo. Painel só abre SQLite em leitura; antes do primeiro uso, provar que acesso de leitura não cria journal/sidecar. Desabilitar timers e agendamento nesta fase.

Em qualquer falha ou resultado de commit incerto: interromper novas tentativas, suspender envio/importação, preservar eventos e arquivos (inclusive `.part`), reconciliar UUID/SHA-256 do emissor com inbox, estado/status do receptor, UUID e integridade do SQLite. O receptor pode confirmar a transação antes de falhar ao aplicar permissões finais; erro de processo não prova rollback. Não repetir automaticamente, não restaurar sobre arquivo em uso e não recriar o par para “limpar” o estado. Rollback de estado exige autorização própria, backup verificável e prova de ausência de leitores/escritores; sem certeza, manter o serviço parado e estado preservado.

Evidência mínima por etapa: identidade/versão do Windows e WSL; hash dos executáveis e pacote executor; DACL efetiva e permissões/ancestrais POSIX; configuração efetiva de rede/listeners/sshd; fingerprint aprovado; UUID, `generated_at`, destino e SHA-256 pré-envio; hash, modo, grupo e link count do arquivo recebido; saída/status sanitizados; UUID do snapshot aplicado; integridade SQLite e reconciliação dos eventos. Não registrar chaves, credenciais, conteúdo JSON nem dados pessoais.

## 6. Riscos e controles

| Risco | Controle mínimo | Situação/critério de parada |
|---|---|---|
| Permissão herdada ampla em `C:\IBD-Lab` | Raiz diferente com DACL protegida antes de gravar conteúdo; auditoria de ancestrais e acesso efetivo | Bloqueador confirmado pela evidência fornecida; não usar essa raiz. |
| Código/runtime modificável pela identidade executora | Cópia/release revisada com hash; proprietário administrativo separado; executor somente RX | Pendente; não executar do checkout atual. |
| Destino permite atingir a VM antiga ou host inesperado | Allowlist local explícita e estreita; conferir host/porta/usuário/diretório antes de transporte | Bloqueador: destino compilado aponta à VM histórica; mudança de código exige autorização separada. |
| Listener exposto via NAT/rota/firewall | Prova de bind, forwarding e firewall; listener apenas local aprovado; inspeção de Windows e WSL | Pendente; rota padrão WSL e ausência de listener observada não comprovam exposição futura segura. |
| Identidades/grupos colidirem com usuários locais | Conferir `getent`/IDs e memberships imediatamente antes; usar nomes/grupo próprios | Contas ausentes na inspeção fornecida; IDs livres não confirmados. Colisão = parar. |
| DrvFs não preservar contrato POSIX | Estado do receptor em ext4; comparar `stat`, ACL, `findmnt`, `namei`, links e `st_dev` | `/` ext4 e `/mnt/c` DrvFs foram informados; caminhos propostos e ancestrais ainda não verificados. |
| Chroot/control/histórico acessíveis por SFTP | Chroot root-owned; inbox como único diretório gravável; controle fora do chroot, modo 0700 | Não provisionado; validar conta efetiva e `sshd -T -C` antes de habilitar. |
| Importação parcial ou duplicada | Uma única carga; lock; UUID/SHA-256; sem retry; reconciliação humana | Não executado; qualquer resultado incerto bloqueia a rodada. |
| Comprometimento do host Windows ou mesma conta | Contas e ACLs minimizadas; credencial de laboratório restrita; estado sintético | Risco residual inerente ao uso host/WSL compartilhado; não é isolamento de produção. |
| Impacto aos serviços já ativos | Não parar/configurar `5432/5433`; escolher somente porta comprovadamente livre | Pendente de conferência Windows e pós-provisionamento; conflito implica NO-GO. |

## 7. Fases futuras e autorizações independentes

| Marco | Escopo e condição de entrada | Saída/stop |
|---|---|---|
| 0 — Resolver projeto de destino | Aprovar identidade executora, raiz Windows protegida, fonte/hash do runtime/OpenSSH, porta/forwarding exclusivamente local e allowlist candidata do sender | Se o destino não puder ser fixado sem ambiguidade ou a rede local não puder ser demonstrada, NO-GO. |
| 1 — Autorização de provisionamento Windows | Criar somente raiz desta rodada, DACL protegida, cópia revisada do executor e diretórios vazios; nenhuma chave nova sem escopo próprio | Auditoria de proprietário, ACL efetiva, hashes e separação de escrita. Não conecta. |
| 2 — Autorização de provisionamento WSL | Criar contas/grupos exclusivos, estrutura ext4, chroot/inbox/control/SQLite/evidence e configuração dedicada SSH mínima; sem transferência | `sshd -t`/`sshd -T -C`, donos/modos/GIDs, filesystem, UUID do histórico, serviços preservados; rollback documentado. |
| 3 — Inspeção pós-provisionamento | Somente leitura, sem conexão de aplicação: revisar ACLs, filesystem, listeners, rotas, host key, sshd efetivo, estado v2 e concorrência | PASS independente de todas as barreiras. Divergência interrompe e conserva estado. |
| 4 — Autorização de conexão SFTP | Teste autenticado e não transferidor ao endpoint exato, host key pinada, origem Windows local; limite de tempo/tentativas | Provar identidade/chroot/recusa de canais e que não há alcance externo. Não implica transferência. |
| 5 — Autorização de uma transferência | Uma única carga sintética aprovada, evidência prévia, sem retry e sem agendamento | Reconciliar UUID/SHA-256 e modo/link count. Resultado incerto bloqueia importação. |
| 6 — Autorização de importação | Arquivo recebido validado; estado v2 exclusivo e íntegro; nenhuma sessão concorrente | Importar uma vez e verificar UUID, integridade e painel; não implica outra rodada. |
| 7 — Homologação integrada | Reconciliar emissor, inbox, receptor, SQLite e painel/PDF com critérios sintéticos completos | PASS apenas para a configuração local observada; documentar falhas e limitações. |
| 8 — Agendamento diário | Revisão operacional e autorização independente, política de logs/backup/monitoramento/recuperação aprovada | Fora deste plano; não configurar automaticamente após PASS sintético. |

Cada marco requer autorização própria. A autorização para provisionar não autoriza inspeção conectada, conexão SFTP, transferência, importação, segunda carga, agendamento ou produção.

## 8. Pendências e parecer

Bloqueios antes de solicitar provisionamento:

1. Decidir e comprovar rede/forwarding local sem exposição externa; o WSL tem rota padrão.
2. Aprovar uma entrada local explícita e testável na allowlist do sender; o destino atual é a VM e não pode ser substituído silenciosamente.
3. Definir o responsável administrativo e a identidade que executará; `C:\IBD-Lab` e o checkout não são raízes protegidas demonstradas.
4. Obter hashes/procedência aprovados dos binários OpenSSH e runtime Windows.
5. Confirmar que UID/GID 10001/10002/10003 estão livres e aprovar nomes/grupos novos.
6. Confirmar paths/ancestrais em ext4, `st_dev` inbox/control, espaço, ACLs e exclusividade antes de criação.
7. Confirmar compatibilidade da política efetiva sshd/port forwarding sem prejudicar serviços existentes.

**Parecer desta etapa: NO-GO para provisionamento.** O plano define candidatos, mas rede exclusiva, destino do executor, identidade/ACL Windows, hashes, IDs livres e requisitos efetivos do WSL ainda carecem de prova/decisão. A próxima ação mínima é uma decisão técnica documentada do destino local e da identidade executora, seguida de autorização específica para inspeção e provisionamento por fases. Nenhuma fase operacional está iniciada ou autorizada por este documento.

## 9. MVP-05B.5 — Decisão técnica de destino e identidade

Esta seção consolida a revisão estática do executor. Não altera nem substitui a receita de VMs e não autoriza alterar ou executar o sender.

### Fatos do código

- `LAB_DESTINATIONS` contém somente `192.168.253.20`, mapeado para porta `2222`, usuário `ibd-sftp-lab` e diretório remoto `/inbox`.
- A CLI exige `--host`, `--lab-root` e `--cycle`, mas não expõe `--port`, `--user` ou diretório remoto. `run_lab()` rejeita qualquer host ausente da allowlist e obtém os demais valores exclusivamente do mapeamento.
- Logo, `--host 127.0.0.1` hoje falha fechado. Não há forma de selecionar `127.0.0.1:2222` apenas por argumento; o código não faz fallback nem resolve hostname.

### Destino candidato e alteração mínima futura

Decisão proposta, sujeita a aprovação: o único destino da variante WSL seria o literal `127.0.0.1`, porta `2222`, usuário `ibd-sftp-lab` e diretório `/inbox`. A alteração mínima de código, em versão/revisão isolada, é acrescentar explicitamente `"127.0.0.1": (2222, "ibd-sftp-lab", "/inbox")` à allowlist. Preservar sem alteração o mapeamento da VM histórica. Manter host como argumento obrigatório; não adicionar resolução DNS, wildcard, fallback, configuração ambiente ou inferência automática.

Essa alteração só poderá ser considerada após autorização específica de código e testes negativos que comprovem: os dois destinos exatos continuam vinculados aos seus próprios parâmetros; qualquer outro host é recusado antes do transporte; não é possível trocar porta/usuário/diretório via ambiente ou CLI; e uma invocação local não seleciona o destino histórico. A seleção explícita da opção local nunca pode redirecionar silenciosamente a chamada para `192.168.253.20`.

### Condições para localhost forwarding

`127.0.0.1:2222` é somente um endpoint candidato, não uma prova de que o servidor será a distribuição Ubuntu. Antes da autorização de conexão, comprovar em inspeção pós-provisionamento:

1. Distribuição WSL única e identificada; modo de rede e configuração efetiva de localhost forwarding registrados. Se o modo efetivo não oferecer encaminhamento local previsível, parar; não mudar para mirrored/NAT/portproxy nem alterar firewall dentro desta decisão.
2. O `sshd` dedicado da distribuição esperada escuta na porta escolhida dentro do WSL. O listener e o encaminhamento Windows não podem colidir com serviços existentes; preservar `127.0.0.1:5432` e `5433` e não alterar esses serviços.
3. Windows encaminha seu loopback ao listener daquela distribuição, e não a outro processo/distro. Não há `portproxy`, regra de firewall ou listener wildcard que exponha a porta à LAN/Internet. Revisar interfaces, rotas, regras efetivas e proprietário do listener; o gateway/rota padrão WSL impede presumir isolamento de rede.
4. Uma conexão de controle, em marco posterior e autorizado separadamente, confirma endpoint, host key e perfil SFTP restrito. Não usar timeout como prova de bloqueio nem `ssh-keyscan` como fonte de confiança.
5. A host key é lida por console local confiável da distro e comparada ao fingerprint aprovado; o `known_hosts` contém entrada exata `[127.0.0.1]:2222`. Chave divergente, forwarding ambíguo ou reachability externa = NO-GO.

Os listeners locais `5432/5433` observados pelo operador não devem ser encerrados ou reutilizados. A disponibilidade de `2222` precisa ser verificada de novo no Windows e no WSL imediatamente antes da fase de provisionamento; ausência anterior de listener não reserva a porta.

### Separação de identidades Windows

Proposta:

| Papel | Identidade proposta | Limites |
|---|---|---|
| Administração/instalação | Uma identidade administrativa local já autorizada, distinta do processo executor; nome individual ainda PENDENTE | Instala a distribuição aprovada e configura DACL/artefatos em uma futura fase autorizada. Não executa o sender nem mantém uma sessão SFTP aberta. |
| Execução | `NATANZINHO\natan`, se aprovada como conta de execução não elevada | Token não elevado; leitura/execução no código e runtime; leitura apenas da chave/`known_hosts`; escrita restrita a `out`, `evidence` e `logs`. Sem privilégios administrativos no processo. |

Não criar conta. Confirmar quem é o administrador responsável, se `NATANZINHO\natan` pode operar com token padrão, associação efetiva a grupos privilegiados e nível de integridade do processo. Se a conta executora puder elevar, alterar DACL do código ou substituir artefatos, a separação não protege contra ela; decidir se uma conta existente de execução mais restrita é necessária antes de provisionar. Não conceder permissões nesta etapa.

### Procedência de Python, módulos e OpenSSH

Antes de qualquer execução futura, exigir um manifesto de implantação aprovado por responsável independente, contendo versão/arquitetura, origem e hashes esperados; hash recém-calculado não prova procedência.

- **Python:** comparar executável, versão e arquitetura com a referência aprovada; manter runtime sem escrita pela conta executora. Usar ambiente não editável com dependências previamente fixadas/aprovadas. No preflight autorizado, registrar `sys.executable`, `sys.base_prefix`, os caminhos reais dos módulos importados (`scripts.lab_sender` e `integracao_bd_dominio.*`) e a resolução de `sys.path`; todos devem apontar para a distribuição protegida, nunca para checkout gravável, user-site, `.pth` editável ou `PYTHONPATH` inesperado. Conferir hashes dos arquivos contra o manifesto.
- **OpenSSH:** para `ssh.exe` e `sftp.exe`, conferir versão/arquitetura, hash contra fonte independente aprovada, assinatura/catálogo quando aplicável, hard links, ACLs do arquivo e ancestrais. A presença em `System32\\OpenSSH` não é aprovação. O sender deve continuar usando `StrictHostKeyChecking=yes`, chave dedicada, `known_hosts` dedicado, agente/configuração global desativados e destino allowlisted.
- Qualquer divergência, origem sem manifesto, import de módulo fora da raiz protegida, hash não aprovado, assinatura/catálogo inválido ou ACL que permita substituição = interrupção antes de iniciar o executor.

### Critérios de decisão

| Decisão/portão | GO somente se | Estado atual |
|---|---|---|
| Alteração isolada do sender | Revisão aprovar entrada local explícita e regressões negativas/positivas preservarem a allowlist da VM | PENDENTE; nenhuma alteração autorizada nesta tarefa |
| Identidade Windows | Administrador responsável distinto e conta executora não elevada com DACL efetiva aprovada | PENDENTE |
| Python/módulos/OpenSSH | Manifesto independente, hashes/procedência e caminhos efetivos aprovados; código não gravável pelo executor | PENDENTE |
| Endpoint WSL localhost | Forwarding unívoco à distro; bind restrito; sem exposição externa, conflito de porta ou mudança de firewall necessária | PENDENTE |
| Provisionamento | Todos os itens acima resolvidos, IDs Linux confirmados livres e autorização própria para cada recurso Windows/Linux | **NO-GO** |
| Conexão, transferência e importação | Autorizações independentes posteriores e pré-condições próprias satisfeitas | **NÃO AUTORIZADAS** |

**Conclusão MVP-05B.5:** proposta técnica do endpoint é `127.0.0.1:2222`, com entrada explícita futura na allowlist, sem fallback e com o alvo de VM preservado. A identidade executora candidata é `NATANZINHO\natan` em token não elevado; a identidade administrativa permanece por designação. Permanecem pendentes a prova de forwarding exclusivo, exposição externa, portabilidade do código e procedência de Python/OpenSSH. Não solicitar provisionamento até essas decisões e evidências receberem revisão humana. Nenhuma configuração, conta, permissão ou conexão foi alterada ou criada.

## MVP-05B.7 — Executor protegido e destino WSL2

Esta seção registra a preparação local do código; não autoriza instalação, provisionamento ou conexão. Os resultados e hashes de ambiente abaixo foram informados na inspeção MVP-05B.6 e não constituem aprovação de procedência.

### Destinos fechados

`scripts/lab_sender.py` mantém uma allowlist literal com exatamente dois destinos:

| Host selecionado explicitamente por `--host` | Porta fixa | Usuário fixo | Diretório remoto fixo |
|---|---:|---|---|
| `192.168.253.20` — VM histórica | 2222 | `ibd-sftp-lab` | `/inbox` |
| `127.0.0.1` — candidato WSL2 | 2222 | `ibd-sftp-lab` | `/inbox` |

Não há fallback entre entradas, resolução DNS, override de porta/usuário/diretório ou seleção implícita. `127.0.0.1` é apenas capacidade de código: forwarding unívoco à distribuição, host key aprovada, listener restrito e ausência de exposição externa ainda exigem prova e autorização próprias. As verificações existentes de identidade/host key, hashes OpenSSH, integridade do arquivo, publicação temporária e reconciliação permanecem necessárias.

### Layout de release e estado

O código calcula sua raiz de projeto a partir do próprio caminho e rejeita o diretório de dados quando ele fica sob essa raiz. Portanto, a distribuição protegida e o estado mutável devem ser irmãos, sem colocar `out`, `ssh` ou `evidence` dentro da raiz do release:

```text
C:\IBD-MVP05B\<run-id>\distribution\
  code\pyproject.toml
  code\uv.lock
  code\README.md
  code\scripts\lab_sender.py
  code\scripts\lab_sender_protected.py
  code\src\integracao_bd_dominio\
  python-base\              # instalação Python aprovada
  runtime\                  # venv não editável e dependências travadas
  runtime-manifest.json
  runtime-manifest.sha256
C:\IBD-MVP05B\<run-id>\state\
  out\
  ssh\
  evidence\
```

Esses caminhos são proposta, não foram criados. O release (`distribution`) e seus ancestrais devem ser protegidos contra escrita pela identidade executora; `state` recebe somente os direitos de gravação estritamente necessários. O operador que instala/aprova o release deve ser distinto da identidade executora. A inspeção MVP-05B.6 informou que `NATANZINHO\natan` pertence ao grupo local Administradores; logo, essa conta não demonstra separação forte de privilégio, mesmo que um processo use token não elevado. O responsável administrativo distinto e uma identidade executora sem privilégios administrativos continuam pendentes. Nenhuma conta nova está autorizada.

### Construção não editável e procedência

Para reproduzir a distribuição, `code/` inclui `pyproject.toml`, `uv.lock`, `README.md`, `scripts/` e `src/`; exclui testes, documentação não necessária e segredos. A sincronização futura selecionará a cópia com `uv sync --project <distribution>\code --locked --offline --no-dev --no-editable`, definirá `UV_PYTHON=<distribution>\python-base\python.exe` e `UV_PROJECT_ENVIRONMENT=<distribution>\runtime`. `uv.lock` fixa as versões resolvidas; falta de artefatos locais, backend de build ou Python aprovado interrompe a preparação sem fallback de rede.

Para uma futura release revisada, usar `uv.lock` como resolução exata e uma sincronização offline, bloqueada e não editável (`uv sync --locked --offline --no-dev --no-editable`) sobre uma cópia de build protegida. O Python base aprovado fica em `python-base`; o venv deve ser criado em `runtime` a partir desse executável, e a sincronização deve apontar explicitamente para esse venv. A disponibilidade dos artefatos no cache/wheelhouse precisa ser verificada antes; cache ausente ou hash divergente interrompe o processo. Não instalar no checkout de desenvolvimento e não depender de `PYTHONPATH`, user-site, diretório corrente ou `.pth` que aponte ao checkout.

O launcher `code/scripts/lab_sender_protected.py`, escrito apenas com biblioteca padrão, exige inicialização com `-S`, verifica o manifesto antes de adicionar manualmente apenas `runtime\Lib\site-packages` ao caminho de imports, exige um executável sob `distribution\runtime` e `sys.base_prefix` em `distribution\python-base`, e confirma que a origem de `integracao_bd_dominio` está nos `site-packages` do venv. Também recusa entradas iniciais vazias, relativas ou externas em `sys.path`. Antes de delegar ao sender, verifica o manifesto esperado e os hashes de todos os arquivos regulares de `code/`, `python-base/` e `runtime/`; arquivos não listados, alterados, links ou redirecionamentos são recusados. A invocação futura deve usar caminho absoluto e `python.exe -I -S -B`, com `--` seguido dos argumentos explícitos do sender. `-I` elimina dependência de variáveis Python/perfil, `-S` impede processamento automático de `site`/`.pth` e `-B` evita bytecode no release.

O manifesto determinístico tem `schema: 1` e lista ordenada de caminhos relativos e SHA-256 para cada arquivo de `code/`, `python-base/` e `runtime/`. Um responsável administrativo gera o manifesto apenas depois de revisar a release, calcula seu próprio SHA-256, grava o digest aprovado em `runtime-manifest.sha256`, registra-o também em referência independente e protege release, manifesto e pin contra escrita pela conta executora. O launcher compara o SHA-256 do manifesto com o pin protegido; calcular ou substituir o manifesto/pin sem a revisão independente não aprova procedência. `uv.lock` fornece versões resolvidas, mas não substitui a revisão da origem dos artefatos, do Python, das wheels e do manifesto.

Na inspeção MVP-05B.6, o ambiente informou Python 3.12.14 com hash observado `1A967738A234A3BD90E8FA8B925E20A994326E1EB8B74913026A9449A933E6DB`; `ssh.exe` e `sftp.exe` tiveram hashes observados iguais às referências históricas já conhecidas. Esses são valores observados, não hashes aprovados para a release WSL2. Também foi observada uma instalação editável `.pth` apontando ao checkout; ela não serve para a execução protegida. O launcher verifica a origem em tempo de execução, mas a proteção real ainda depende de ACLs, identidade não administrativa e aprovação externa do manifesto.

### Testes e estado de autorização

Os testes offline verificam os parâmetros exatos dos dois destinos, recusa de host não permitido e validação do manifesto/origem com arquivos sintéticos. A camada de transporte é mockada e não abre sockets ou processos OpenSSH. Eles não homologam forwarding WSL, host key, ACLs, executáveis, pacote instalado, importação ou serviços.

| Porta | Estado após esta preparação |
|---|---|
| Alteração local do código | Preparada e testável offline; não implica permissão de conexão |
| Release e identidade Windows protegidas | **NO-GO** — conta executora não administrativa, DACL efetiva e origem aprovada ainda não demonstradas |
| Provisionamento WSL2 | **NO-GO** — acesso ao estado efetivo da distribuição/rede foi negado na MVP-05B.6; IDs e recursos não provisionados |
| Conexão/transferência/importação | **NÃO AUTORIZADAS**; exigir decisão independente após revisar rede, identidade, host key, binários e estado exclusivo |
| Agendamento diário/produção | **NO-GO** e fora desta etapa |

Nenhum pacote foi instalado; nenhum serviço, identidade, diretório, ACL ou estado foi alterado; nenhum sender, SSH, SFTP ou teste conectado foi executado. A distribuição de execução e qualquer uso do destino local continuam bloqueados até a aprovação independente dessas pré-condições.

**Requisito adicional do runtime:** o launcher exige `sys.base_prefix` sob `distribution\python-base`, diferente do venv em `distribution\runtime`, para não depender de um Python base em perfil de usuário ou checkout. A release deve conter uma instalação base compatível e revisada, o venv e `site-packages`; o manifesto cobre `code/`, `python-base/` e `runtime/`. A portabilidade e a criação desse layout com a versão aprovada de uv ainda precisam ser demonstradas em staging descartável. A inspeção MVP-05B.6 observou o Python atual em caminho de perfil do usuário, portanto ele não atende esse requisito.

Invocação futura ilustrativa, ainda não executada: `<distribution>\runtime\Scripts\python.exe -I -S -B <distribution>\code\scripts\lab_sender_protected.py -- --lab-root <state> --host 127.0.0.1 --cycle A --windows-acls-reviewed --ssh-sha256 <hash-aprovado> --sftp-sha256 <hash-aprovado>`. O pin `runtime-manifest.sha256` deve ter sido aprovado independentemente e permanecer somente leitura para a identidade executora. A lista de hashes OpenSSH observados anteriormente não é aprovação para preencher esses argumentos.

Para produzir o manifesto em staging (comando apenas proposto, não executado), o administrador pode chamar a função padrão `write_manifest` da release já revisada pelo Python base isolado: `& <distribution>\python-base\python.exe -I -S -B -c "import runpy; m=runpy.run_path(r'<distribution>\code\scripts\lab_sender_protected.py'); write_manifest=m['write_manifest']; print(write_manifest(r'<distribution>'))"`. A função cria `runtime-manifest.json` em modo exclusivo e retorna seu SHA-256; se o arquivo já existir, recusa sobrescrever. O digest só é copiado ao pin protegido depois da aprovação independente. Se a geração for interrompida, preservar o resultado parcial e exigir reconciliação administrativa antes de recriar a release.

## MVP-05B.13B — Staging e distribuição offline da release Windows

Esta revisão substitui os comandos anteriores da seção MVP-05B.12. É planejamento;
nenhum artefato foi obtido, copiado, instalado ou aprovado. O modelo permanece:
release administrada por `NATANZINHO\natan`; execução futura por
`NATANZINHO\ibd-executor-lab`, SID `S-1-5-21-2201511079-841582343-1191620483-1009`.
Os valores de identidade foram fornecidos pelo operador e precisam de nova
confirmação antes de qualquer alteração. `ibd-lab-runner` e o laboratório A→B
congelado permanecem fora do escopo e intactos.

### Artefatos necessários e estado conhecido

| Artefato | Versão necessária | Origem candidata | Evidência exigida | Disponibilidade local conhecida | Aprovação |
|---|---|---|---|---|---|
| CPython Windows x64 | 3.12.14 | Instalador oficial Python para Windows x64 | Hash SHA-256 publicado em referência oficial e assinatura/cadeia do editor verificadas; aprovação do administrador da release | Nenhum instalador aprovado identificado. Na MVP-05B.13A, o comando `python.exe` encontrado era um gerenciador, não CPython 3.12.14 | Pendente |
| `uv.exe` | Versão exata ainda a aprovar | Release oficial Astral | Versão declarada, hash SHA-256 em referência oficial independente e aprovação do administrador; assinatura, quando disponível, é evidência adicional | Na MVP-05B.13A havia executável no perfil do usuário, assinado por OpenAI; SHA-256 observado `76DE4C65C174EC178119A58ED63BF350BD5D0E20D25B3130502D58DBB13FA8EA`. Procedência/versionamento não aprovados | Pendente |
| Backend de build `uv_build` (`uv-build`) | `pyproject.toml` exige `>=0.12.6,<0.13.0`; escolher e fixar uma versão exata nessa faixa | Artefato oficial do projeto uv, distribuído pelo índice oficial de pacotes | Lock separado de build com versão exata, dependências transitivas, hashes dos artefatos e manifesto aprovado; registrar versão de CPython/uv e hash do wheel resultante | Não há artefato identificado. `uv_build` não aparece como pacote em `uv.lock` | Pendente; `uv.lock` não cobre o backend de build |
| Dependências de execução | `uv.lock`: FastAPI 0.162.6, itsdangerous 2.2.0, Jinja2 3.1.6, pyodbc 5.5.0, python-multipart 0.0.33, ReportLab 5.1.0 e Uvicorn 0.54.0; mais transitivas. Selecionar somente dependências de produção para Python 3.12 x64 | Artefatos apontados pelo lock, originalmente do índice PyPI | Preservar `uv.lock`; manifesto do bundle offline; cada distribuição deve corresponder aos hashes registrados no lock. Cobrir wheels compatíveis, inclusive `pyodbc` para `win_amd64` | O lock lista 34 pacotes no total; não foi identificado cache/bundle offline aprovado | Pendente |
| Wheel do projeto | `integracao-bd-dominio` 0.1.0, conforme `pyproject.toml` | Build isolado da fonte revisada, com backend e dependências de build fixados separadamente | Hash do wheel, manifesto dos fontes de entrada, build lock e registro do comando/ferramentas; aprovação independente do administrador da release | Nenhum wheel aprovado identificado. A `.venv` editável e o checkout sujo não são artefatos de release | Pendente |
| Fontes necessários ao launcher | `scripts/lab_sender.py`, `scripts/lab_sender_protected.py` e pacote revisado `integracao_bd_dominio`, mais metadados de projeto/lock necessários ao sync | Bundle de fonte aprovado, fora do checkout mutável | Inventário fechado, sem extras, hashes por arquivo e hash aprovado do manifesto de entrada; sem `.venv`, `.pth`, segredos ou arquivos não aprovados | Há arquivos no checkout, mas nenhum bundle de release com manifesto aprovado foi identificado | Pendente |
| `ssh.exe` e `sftp.exe` | Versão do OpenSSH Windows presente e aprovada para a release | `C:\Windows\System32\OpenSSH` ou distribuição oficial Windows aprovada | Assinatura/cadeia Microsoft e hashes SHA-256 confrontados com referência independente aprovada. Hash observado não é aprovação | Na MVP-05B.13A estavam presentes, versão 9.5.6.4, assinatura Microsoft válida; hashes observados: SSH `98D447730047F5DF91373E852D057928A921C3D1E89938700AB656BA84B19DC8`; SFTP `D3F09304016366C57E5006056E6B231ADA469F556083DF9F7DF0A371B8CC4935` | Pendente; não copiar nem executar nesta fase |
| Manifesto e pin da release | `schema: 1`, conforme launcher | Gerados após montagem da distribuição revisada | Revisor independente aprova o digest do manifesto; pin protegido por DACL distinta da identidade executora; conferir que os arquivos do manifesto correspondem à distribuição | Ainda não existem para esta release | Pendente |

**Distinção de evidência:** hash calculado localmente é apenas observado. Procedência
verificada exige fonte de confiança identificável; aprovação é decisão do responsável;
instalação protegida só fica comprovada após provisionamento e auditoria efetiva.
Assinatura válida, versão de arquivo ou presença no disco não substituem a aprovação.

### `uv_build` e reprodutibilidade do pacote

`pyproject.toml:18-19` define o backend `uv_build` com intervalo, não versão exata.
O lock atual resolve 34 pacotes de projeto, mas não contém pacote `uv-build`; logo,
não fixa nem comprova os arquivos do backend ou seu fechamento transitivo. O fluxo
anterior que executava `uv sync --no-install-project` não era suficiente para
construir o pacote; o fluxo que instalava o projeto durante `uv sync` podia acionar
o backend sem versão/hash aprovado.

Antes de formar a release, uma etapa de build separada deverá:

1. Selecionar versão exata de `uv_build` dentro do intervalo declarado, sem alterar
a faixa do projeto nesta tarefa.
2. Produzir um lock de build separado, com backend e dependências transitivas em
versões exatas e hashes dos artefatos para o ambiente builder aprovado.
3. Obter wheels/sdists somente de origem aprovada, validar cada SHA-256 contra
referência independente e registrar o hash do próprio lock/manifesto de build.
4. Construir o wheel do projeto em ambiente limpo, isolado e sem rede, usando apenas
a fonte cujo inventário foi aprovado e o lock de build. Qualquer dependência ausente,
resolução adicional ou hash divergente interrompe o build.
5. Registrar CPython, `uv`, plataforma, comando de build, hashes de entrada e hash do
wheel produzido; submeter o wheel e o registro à aprovação independente.

A instalação protegida consumirá esse wheel local já aprovado; não resolverá nem
instalará `uv_build` no runtime de execução. Se for necessário construir novamente,
a autorização e o ambiente de build serão tratados como etapa própria. A
reprodutibilidade byte a byte do wheel só será considerada demonstrada após dois
builds comparáveis com os mesmos inputs; não é inferida do lock.

### Ordem corrigida: origem → inventário → cópia offline → conferência → instalação

A origem do bundle deve ser indicada pelo operador em um caminho offline já
existente, fora da futura raiz de release e com DACL de administrador/SYSTEM.
Não presumir que `C:\IBD-MVP05B\<run-id>\admin-staging` exista ou contenha artefatos.
Não pesquisar caches genéricos de outros projetos. O bundle aprovado deve conter:
instalador CPython, `uv.exe`, cache uv previamente preparado para Windows x64/Python
3.12, fontes e lock runtime, wheel do projeto, lock/artefatos de build e manifestos
aprovados. O manifesto de inventário/hashes deve ficar fora da raiz de artefatos
medida, para evitar autorreferência; seu SHA-256 é aprovado separadamente. OpenSSH
permanece um componente separado do Windows, sujeito a verificação própria;
credenciais e chaves não fazem parte do bundle.

**Gate 1 — antes de criar a raiz:** validar o caminho de origem e ancestrais, dono,
DACL, ausência de reparse points, inventário exato e hashes; validar versões e
assinaturas/hashes dos executáveis; conferir hashes dos wheels pelo lock runtime e
pelo lock de build; aprovar os digests de ambos os manifestos. Falha ou ausência
interrompe antes de qualquer diretório de release ser criado.

Comandos de inspeção propostos para o operador, com placeholders obrigatórios e
sem execução nesta etapa:

    $ArtifactSource = '<bundle-offline-aprovado-existente>'
    $ArtifactManifest = '<manifesto-aprovado-fora-da-raiz-do-bundle>'
    $ApprovedManifestSHA256 = '<sha256-aprovado-independentemente>'
    if (!(Test-Path -LiteralPath $ArtifactSource -PathType Container)) { throw 'Bundle aprovado ausente' }
    if (!(Test-Path -LiteralPath $ArtifactManifest -PathType Leaf)) { throw 'Manifesto aprovado ausente' }
    if ((Get-FileHash -LiteralPath $ArtifactManifest -Algorithm SHA256).Hash -ne $ApprovedManifestSHA256) { throw 'Hash do manifesto divergente' }
    $Rows = @(Import-Csv -LiteralPath $ArtifactManifest)
    if ($Rows.Count -eq 0 -or @($Rows.RelativePath | Sort-Object -Unique).Count -ne $Rows.Count) { throw 'Inventário vazio ou duplicado' }
    if (@($Rows | Where-Object { $_.SHA256 -notmatch '^[0-9a-fA-F]{64}$' }).Count) { throw 'Hash malformado' }
    $Root = (Resolve-Path -LiteralPath $ArtifactSource).Path.TrimEnd('\') + '\'
    if (@(Get-ChildItem -LiteralPath $ArtifactSource -Force -Recurse | Where-Object { $_.Attributes -band [IO.FileAttributes]::ReparsePoint }).Count) { throw 'Reparse point no bundle' }
    $Actual = @(Get-ChildItem -LiteralPath $ArtifactSource -File -Force -Recurse | ForEach-Object { $_.FullName.Substring($Root.Length).Replace('/', '\') } | Sort-Object)
    $Expected = @($Rows.RelativePath | ForEach-Object { $_.Replace('/', '\') } | Sort-Object)
    if (Compare-Object -ReferenceObject $Expected -DifferenceObject $Actual) { throw 'Inventário diferente do aprovado' }
    foreach ($Row in $Rows) {
        $Relative = $Row.RelativePath.Replace('/', '\')
        if ([IO.Path]::IsPathRooted($Relative) -or $Relative.Split('\') -contains '..') { throw 'Caminho inválido no manifesto' }
        $File = Join-Path $ArtifactSource $Relative
        if (!(Test-Path -LiteralPath $File -PathType Leaf) -or (Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash -ne $Row.SHA256) { throw 'Artefato divergente' }
    }

Essas consultas não provam procedência sozinhas: o hash do manifesto, os hashes
esperados dos artefatos, signatários e fontes oficiais precisam ser aprovados por
referência externa à própria pasta. Caso o bundle ainda não exista, parar; não
baixar, montar, copiar ou criar cache nesta etapa.

**Gate 2 — disponibilização offline autorizada:** após aprovação do Gate 1, o
responsável disponibiliza o bundle por mídia/canal offline autorizado em staging
administrativo existente. O staging da rodada só é criado depois da verificação da
origem. A cópia para `admin-staging\artifacts` é seguida da mesma comparação de
inventário, tamanho e SHA-256. Divergência interrompe; não substituir nem apagar a
cópia conflitante. Não executar `uv` durante os gates de inventário.

**Gate 3 — instalação protegida, somente sob autorização própria:** criar a nova
raiz `C:\IBD-MVP05B\<run-id>` apenas se ausente, com DACL protegida e ancestral
aprovado. O administrador cria `distribution\code`, `python-base`, `runtime` e
os diretórios `state`; o executor terá somente leitura/execução na release,
leitura da pasta `state\ssh` e escrita em `state\out`, `state\logs` e
`state\evidence`. A nova instalação deve ser não editável e fora do checkout.

Com o bundle já copiado e conferido, instalar CPython no `python-base`, sem PATH,
atalhos ou instalação global; usar o `uv.exe` cuja versão/hash foram aprovados.
A sincronização runtime deve apontar explicitamente para `python-base`, `runtime`
e cache privado do bundle, em modo offline, locked e sem instalar o projeto. Os
artefatos ausentes, builds de dependência inesperados, necessidade de rede ou
mudança no lock são NO-GO. Em seguida, instalar no runtime o wheel de projeto
aprovado a partir do caminho local, sem resolução de dependências. Não gerar wheel
nem resolver backend nesta etapa de instalação. As invocações exatas de CPython e
`uv` serão congeladas no checklist operacional depois de selecionar e validar as
versões aprovadas; os placeholders deste plano não são comandos prontos para
execução com valores inventados.

Após instalação, gerar uma única vez `runtime-manifest.json` pelo `write_manifest`
do launcher. A geração do digest é observação, não aprovação: revisão independente
compara código, `python-base` e `runtime`; somente depois o administrador grava
`runtime-manifest.sha256` por criação exclusiva. Pin existente, manifesto divergente
ou falha parcial exige parar e reconciliar; não sobrescrever nem repetir instalação.

### Verificações separadas por momento

**Antes da instalação:** revalidar sessão admin e SID/token executor; aprovar dono,
DACL e ancestrais; comprovar caminho e conteúdo do bundle offline; conferir hashes,
assinaturas e versões; verificar que o destino da rodada não existe; validar wheel
do projeto e locks runtime/build. Nenhuma etapa de transporte entra neste gate.

**Antes da primeira execução futura:** conferir DACL efetiva por SID executor em
cada ancestral e arquivo; proprietário; reparse points e estratégia aprovada para
hard links; correspondência entre manifesto, pin e release; caminho real de `sys.executable`,
`sys.base_prefix`, launcher e `integracao_bd_dominio`; ausência de imports do checkout,
perfil, CWD ou `.pth` externo; hash/assinatura e caminho exato de `ssh.exe` e `sftp.exe`;
permissões da chave/`known_hosts`; host key previamente aprovada; estado de saída/logs;
e autorização operacional específica para uma única tentativa. Esta fase não executa
sender nem SSH/SFTP. Sem aprovação separada de rede e transporte, não há conexão.

### Paradas, recuperação e decisão

Qualquer ausência, hash não aprovado, versão incompatível, lock de build ausente,
cache incompleto, ACL ambígua, identidade divergente ou caminho com redirecionamento
é parada antes da instalação. Se ocorrer falha depois de criar recursos, preservar
a árvore parcial e evidências; não remover, sobrescrever ou repetir automaticamente.
A retomada exige reconciliação humana e autorização própria.

**Estado atual: NO-GO para a primeira instalação.** A MVP-05B.13A não encontrou
bundle/cache ou Python aprovados; o `uv` observado não tem procedência de release
aprovada; OpenSSH está presente mas sem referência de aprovação registrada; o
manifesto/pin não existem; e o backend `uv_build` não está fixado por `uv.lock`.
O staging anterior era autocontraditório, pois criava `admin-staging` vazio e
procurava nele artefatos sem etapa de disponibilização. Esta revisão estabelece
a ordem e os gates, mas não obtém artefatos nem autoriza provisionamento.
