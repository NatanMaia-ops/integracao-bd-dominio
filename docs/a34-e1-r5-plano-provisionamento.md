# Plano de provisionamento Ubuntu — A34-E1-R5

## 1. Identificação e status

Versão documental 1.1, de 23/11/2026. Projeto Integração BD Domínio.
Ambiente previsto Ubuntu Server, VM VirtualBox IBD-119-LNX.
Responsável técnico, executor administrativo e aprovador a definir.

**NO-GO operacional.** Este documento autoriza apenas revisão documental.
Provisionamento, recarga, autenticação conectada, envio e importação exigem
autorizações próprias. Nenhum comando operacional foi executado para produzir este plano.

## 2. Objetivo e limites

Preparar conta, grupo e chroot exclusivos da R5, com receptor compatível,
preservando D39-A, D46, a conta ibd-sftp e suas evidências.
O envio futuro usa uma chave cliente exclusiva do A34-E1 e a identidade ED25519
aprovada do servidor. A implantação Windows é uma frente autorizativa separada.

O laboratório AUD-09 permanece fora do escopo. Seus roteiros tratam de SQL Anywhere,
não do provisionamento de incidentes SQLite. Consulte
[auditoria SNAPSHOT](aud-09-homologacao-snapshot.md), linhas 94–104, e
[provisionamento AUD-09 P1](aud-09-p1-provisionamento.md) apenas para delimitar essa separação.

## 3. Evidências e limitações

Fato verificado nesta consolidação, o SHA-256 de
[scripts/a34_e1_r5.py](../scripts/a34_e1_r5.py) corresponde a
F933CA693D7E8A8B0F5C19088D97A293FE4C82DB1E8717E08502A66C4B8F8265.
As constantes estão nas linhas 19–31. Os testes estão em
[tests/test_a34_e1_r5.py](../tests/test_a34_e1_r5.py).

O relatório offline anterior registrou 151 aprovados e 14 ignorados em duas
baterias, sem falhas. Os skips exigem permissões POSIX. Esses resultados são
históricos e não foram reexecutados nesta tarefa. Não comprovam configuração
efetiva do Ubuntu, autenticação ou isolamento nativo.

Informações fornecidas pelo operador, sem reinspeção do guest nesta tarefa:

- sshd_config inclui sshd_config.d/*.conf na linha 12.
- 50-cloud-init.conf contém PasswordAuthentication yes.
- 90-ibd-sftp.conf aplica Match User ibd-sftp, chroot histórico, internal-sftp,
  autenticação sem senha e encaminhamentos bloqueados.
- ibd-a34-e1 ainda não existe. O perfil simulado para esse nome ainda permite
  senha, terminal e forwarding e não define chroot nem ForceCommand.
- A P1 preparou recursos exclusivos e um histórico v2 vazio, conforme relato anterior.

Evidências P1–P4 fornecidas pelo operador, sem reinspeção do Ubuntu nesta
tarefa. Datas, horários e artefatos primários das inspeções permanecem a vincular
quando disponíveis; a data desta revisão não será atribuída às observações.

- Host ibd-119-lnx, Host-Only enp0s8 com 192.168.56.20/24, peer Windows
  confirmado 192.168.56.1 e SSH na porta 22.
- Rede interna enp0s3 com 192.168.253.20/24, sem peer confirmado. O segmento
  interno permanece fora dos testes conectados até decisão explícita de escopo.
- Ausência de rota padrão IPv4 na inspeção informada.
- Duas sessões SSH estabelecidas observadas. Isso não identifica seus usuários,
  finalidade ou manutenção concorrente, nem demonstra que continuam abertas.

Inventário P3 informado, sem recálculo dos hashes nesta tarefa:

| Arquivo ativo | Proprietário e modo informados | SHA-256 informado |
|---|---|---|
| /etc/ssh/sshd_config | root:root 0644 | 64325541513d33ea1d2ccd19c77750d458e67e7967fd2e7ef81d92f0aa2ffe21 |
| /etc/ssh/sshd_config.d/50-cloud-init.conf | root:root 0600 | 6bf43c7543d384fe7c3442bd97b1c91b9da62b51521184b6c1e421a7ef8bac1d |
| /etc/ssh/sshd_config.d/90-ibd-sftp.conf | root:root 0644 | f6a87c6f73d72dc72f42027e6435f8ee2e6a5a520ac9870d7fb7e80015b4abcd |

/etc/ssh/authorized_keys/ibd-sftp foi informado como root:ibd-sftp 0640.
Seu conteúdo não integra o relatório. O backup histórico
/etc/ssh/sshd_config.d/90-ibd-sftp.conf.a33-r2-mp8u0ypa.bak fica fora do padrão
*.conf informado no Include e deve ser preservado sem modificação. Sua existência
não substitui o backup verificável da configuração vigente.

## 4. Arquitetura histórica e R5

| Recurso | Histórico, preservar | R5 proposta |
|---|---|---|
| Conta e grupo SFTP | ibd-sftp, UID 999, GID 990 | ibd-a34-e1, UID/GID a definir |
| Chroot | /srv/ibd-sftp | /srv/ibd-a34-e1 |
| Inbox | incoming e a34-p1-20261122-7e2f41c9 sob chroot histórico | /srv/ibd-a34-e1/incoming |
| Caminho no protocolo | Conforme ensaio histórico | /incoming |
| Chave cliente | D39-A preservada | Exclusiva no estado A34-E1 |
| Host e porta | VM de laboratório | 192.168.56.20:22 |

Os caminhos físicos do Ubuntu não devem ser enviados como caminhos SFTP.
A R5 monta a prova física a partir de INBOX, mas passa REMOTE ao transporte.
Referências, R5 linhas 19–24 e 271–278, e
[sync.py](../src/integracao_bd_dominio/sync.py), linhas 501–518.

## 5. Inventário de recursos futuros

Criar somente após autorização específica:

- Conta e grupo ibd-a34-e1, sem associação ao grupo histórico ibd-sftp.
- Associação suplementar de labadmin ao grupo novo, com autorização própria.
- Chroot e inbox novos.
- Arquivo público de autorização dedicado e bloco SSH exclusivo.
- Backup confiável da configuração, manifesto e diretório de evidências da mudança,
  com caminhos **PENDENTE DE DECISÃO**.

O caminho proposto para chave pública é /etc/ssh/authorized_keys/ibd-a34-e1.
A existência e a segurança do diretório pai devem ser verificadas. Se precisar
criá-lo, isso deve constar expressamente da autorização administrativa.
Não sobrescrever arquivo existente nem reutilizar chave de autenticação histórica.

## 6. Matriz de identidades e privilégios

| Identidade | UID/GID | Grupos e direitos previstos |
|---|---|---|
| root | IDs do sistema | Administração do chroot, configuração e chave pública |
| labadmin | UID/GID 1000 informados, revalidar | Dono do inbox, controle e SQLite; grupo suplementar ibd-a34-e1 |
| ibd-a34-e1 | PENDENTE DE DECISÃO, sem colisões | Grupo primário exclusivo ibd-a34-e1; sem sudo, grupos históricos ou suplementares indevidos |
| ibd-sftp | 999/990 informados | Preservar todos os direitos e associações anteriores |
| ibd-lab-runner no Windows | SID a conferir no provisionamento Windows | Leitura de código/chave; escrita só em out e evidence conforme executor |

O receptor exige o GID compartilhado em os.getgroups() do processo, diferente de
os.getegid() e do grupo de leitura SQLite. Exige também remetente e importador
distintos. Fonte, sync.py linhas 138–162.

A associação de labadmin é requisito do modo compartilhado escolhido e depende
de autorização administrativa. /etc/group isoladamente não basta. Confirmar
id e grupos no contexto efetivo do receptor. Uma sessão existente pode continuar
com grupos antigos; prever nova sessão local autenticada e autorizada.
Não alterar o grupo primário do importador para contornar essa guarda.

## 7. Diretórios e histórico v2

| Caminho | Dono/grupo e modo | Estado |
|---|---|---|
| /srv/ibd-a34-e1 | root:root 0755 | Criar futuramente |
| /srv/ibd-a34-e1/incoming | labadmin:ibd-a34-e1 3770 | Criar futuramente |
| /var/lib/ibd-a34-p1-20261122-7e2f41c9/control | labadmin:labadmin 0700 | Candidato da P1, revalidar e aprovar reutilização |
| /var/lib/ibd-a34-p1-20261122-7e2f41c9/sqlite/panel.sqlite3 | labadmin, 0600 no perfil privado | Caminho reservado na P1; arquivo relatado ausente |
| /var/lib/ibd-a34-p1-20261122-7e2f41c9/evidence | labadmin:labadmin 0700 | Candidato da P1, revalidar |

A escolha final desses caminhos de controle, SQLite e evidências é
**PENDENTE DE DECISÃO**. Aprovar explicitamente os recursos exclusivos P1 ou
escolher novos caminhos antes de comandos de preparação.

O controle não pode ser o inbox nem seu ancestral ou descendente e deve estar
no mesmo sistema de arquivos, permitindo rename atômico para a quarentena.
Ancestrais devem impedir substituição por outras identidades. Fonte, sync.py
linhas 118–135. Não usar bind mount histórico para satisfazer essa condição.

A inspeção P4 fornecida pelo operador registrou os seguintes recursos existentes,
sem reinspeção nesta tarefa:

| Recurso histórico | Metadados informados |
|---|---|
| /srv/ibd-sftp | root:root 0755 |
| /srv/ibd-sftp/incoming | labadmin:ibd-sftp 3770 |
| /srv/ibd-sftp/a34-p1-20261122-7e2f41c9 | labadmin:ibd-sftp 3770 |
| /srv/ibd-receiver-state | labadmin:labadmin 0700 |
| /srv/ibd-receiver-state/incidents.sqlite3 | labadmin:labadmin 0600, regular, 1 link |
| /srv/ibd-receiver-state/incidents.initialized | labadmin:labadmin 0600, regular, 1 link |
| /srv/ibd-receiver-state/receiver.status.json | labadmin:labadmin 0600, regular, 1 link |

Controle e inbox históricos foram identificados em /dev/sda2, ext4. Nenhum link
simbólico foi encontrado sob /srv até profundidade 3. O alcance limitado dessa
busca não comprova ausência de ACLs, montagens, hard links ou exposições por
outros caminhos.

A integridade interna, o esquema SQLite e o vínculo UUID do par histórico v2
continuam não verificados nessa inspeção. Não reutilizar automaticamente
/srv/ibd-receiver-state na R5. A diferença entre esse controle observado em P4
e os caminhos exclusivos P1 acima precisa de reconciliação documental, sem
presumir movimentação ou equivalência entre eles. A conta R5 ainda não existe
conforme informação do operador; seu isolamento efetivo permanece pendente.

Variáveis existentes, a definir no processo futuro, sem persistência global:

| Variável | Valor contratual |
|---|---|
| IBD_INBOX_SENDER_UID | UID efetivo futuro de ibd-a34-e1 |
| IBD_INBOX_SHARED_GID | GID efetivo futuro do grupo ibd-a34-e1 |
| IBD_RECEIVER_STATE_DIR | Caminho de controle aprovado |
| IBD_INBOX_OWNER_UID | Opcional; se presente, deve corresponder ao importador |
| IBD_SQLITE_READ_GID | Ausente no perfil privado proposto; compartilhamento web exige decisão separada |

A CLI real do receptor é python -B -m integracao_bd_dominio.sync --inbox
CAMINHO_INBOX --database CAMINHO_SQLITE. É referência futura, sem autorização
de execução. Fonte, sync.py linhas 925–945.

No controle, incidents.sqlite3 e incidents.initialized devem ser regulares,
privados 0600 e vinculados pelo mesmo UUID, com esquema v2 e integridade válida.
Validar auxiliares legítimos e ausência de WAL ou links inseguros pelas rotinas
existentes. Não abrir um banco ausente em modo que o recrie.

O comando oficial para instalação nova é python -B -m
integracao_bd_dominio.maintenance init-incidents --inbox CAMINHO_INBOX, com
as variáveis acima. Ele adquire o lock do receptor e publica o marcador por último.
Não executar se o par já existe ou se houver vestígios de perda. Não criar
marcador artificial, nem inicializar novamente os recursos P1 sem necessidade.
Fontes, [maintenance.py](../src/integracao_bd_dominio/maintenance.py), linhas
436–440 e 480–481, e [incidents.py](../src/integracao_bd_dominio/incidents.py),
linhas 223–235 e 333–351. Consulte também
[operação diária](operacao-diaria.md), linhas 209–233.

O SQLite do painel é criado pela primeira importação autorizada. Reservar o
diretório é suficiente nesta fase. Não criar tabelas ou snapshot artificial para
antecipar uma importação. Nenhuma importação está aprovada.

## 8. Configuração SSH candidata e precedência

Proposta documental, não aplicada:

~~~text
Match User ibd-a34-e1
    ChrootDirectory /srv/ibd-a34-e1
    ForceCommand internal-sftp -d /incoming -u 0027
    AuthorizedKeysFile /etc/ssh/authorized_keys/ibd-a34-e1
    AuthenticationMethods publickey
    PubkeyAuthentication yes
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    DisableForwarding yes
    AllowStreamLocalForwarding no
    AllowTcpForwarding no
    AllowAgentForwarding no
    X11Forwarding no
    PermitTTY no
    PermitTunnel no
    PermitUserRC no
~~~

O nome do arquivo novo é **PENDENTE DE DECISÃO**. Não assumir eficácia por
numeração 91-*.conf. Revisar Include, todos os Match aplicáveis e a primeira
ocorrência efetiva das diretivas. Verificar eventual AuthorizedKeysCommand,
CAs ou fontes alternativas de autorização; qualquer mecanismo inesperado
impede declarar chave exclusiva até revisão e autorização de correção.

Comparar saídas completas de sshd -T -C antes e depois para labadmin, ibd-sftp
e ibd-a34-e1 no contexto Host-Only confirmado, com addr=192.168.56.1,
laddr=192.168.56.20 e lport=22. Os perfis históricos devem permanecer idênticos.
Não atribuir hostname DNS ao cliente. Omitir host= dos exemplos enquanto não
houver nome confirmado; se Match Host for relevante, resolver a dependência
antes de considerar a matriz completa.

O Match User proposto não limita a interface. Revisar estaticamente sua
abrangência e os demais blocos aplicáveis. O segmento interno permanece fora
dos testes conectados até decisão de escopo e confirmação do peer. Divergências
históricas bloqueiam recarga.

## 9. Shell, senha, PAM e internal-sftp

Shell concreto, estado da senha e tratamento PAM são **PENDENTE DE DECISÃO**.
Avaliar /usr/sbin/nologin conforme versão e política local, sem presumir sua
compatibilidade. Bloquear senha SSH por configuração não resolve sozinho
restrições de conta expirada, bloqueio de conta ou módulos PAM.

Não criar a conta antes de validar sintaticamente a proposta, revisar essas
dependências e obter autorização. A avaliação efetiva definitiva exige conta
existente; repetir sshd -T -C após sua criação, antes de recarregar.
Qualquer necessidade de mudar PAM global está fora deste plano e exige nova revisão.

O aceite conectado posterior exige chave exclusiva válida, ausência de shell
e negativas para senha, autenticação interativa, TTY e forwarding.

## 10. Política de arquivos recebidos

-u 0027 é uma umask. Ela remove permissões; não concede leitura ao grupo.
Se o cliente solicitar 0600, a umask não produzirá 0640.

O primeiro recebimento autorizado deve comprovar arquivo regular, nlink=1,
dono e grupo ibd-a34-e1 e modo efetivo 0640. Não afrouxar guardas do receptor
para aceitar resultado divergente. Fonte, R5 linhas 163–192 e sync.py linhas 99–113.

A futura prova pelo console verifica arquivo único, ausência de .part,
nome UUID, SHA-256 e metadados, antes da importação. Falha interrompe a rodada
e preserva a evidência. Este plano não autoriza produzir esse primeiro arquivo.

## 11. Pré-condições e pontos de parada

P0 exige autorização, console independente do SSH, identidade da VM, inexistência
de manutenção concorrente, backup confiável, nomes/IDs disponíveis e inventário
de eventual provisionamento parcial.

P1 exige decisão de shell/PAM, política de chave e associação do importador.
P2 exige ancestrais root-owned, sem escrita por grupo/outros, sem ACLs permissivas
ou montagens que exponham históricos.
P3 exige sintaxe válida, perfil R5 esperado e perfis históricos idênticos.
P4 exige autorização de recarga e procedimento de suspensão/rollback revisado.

Qualquer colisão, caminho redirecionado, estado parcial, autenticação administrativa
indisponível ou resultado inconclusivo interrompe a fase afetada. Autenticação
administrativa deve ocorrer diretamente com o operador, sem senha em scripts.

## 12. Sequência futura de provisionamento Ubuntu

1. Aprovar os recursos, IDs, caminhos, responsáveis, rollback e janelas de mudança.
2. Pelo console, inventariar configurações, usuários, grupos, ACLs e montagens;
   registrar baseline dos perfis e hashes dos arquivos afetados.
3. Preservar cópia integral da configuração e metadados em caminho aprovado.
   Confirmar que a cópia é restaurável e não é carregada por Include.
4. Validar proposta SSH e política de conta antes de criar identidades.
5. Sob autorização, criar apenas conta/grupo exclusivos e associação aprovada
   de labadmin. Confirmar grupos efetivos em nova sessão.
6. Criar chroot/inbox e autorização pública dedicada com proprietários e modos
   aprovados. Diretório pai de chave pública root-owned e não gravável por usuários;
   arquivo público root-owned, modo proposto 0644, sem material privado.
7. Revalidar controle/SQLite/evidências escolhidos. Provisionar histórico somente
   se instalação nova comprovada e autorizada; preservar o par válido existente.
8. Preparar o arquivo SSH exclusivo e executar os testes prévios da seção 13.
9. Solicitar autorização separada para recarga, mantendo console disponível.
10. Depois da recarga autorizada, validar serviço e perfis. Testes de autenticação
    exigem autorização distinta. Instalação Windows, envio e importação são separados.

Nenhum passo cria serviço ou agendamento. Não reutilizar identidades ou arquivos
de autenticação D39-A/D46.

## 13. Verificações antes da recarga

Comandos ilustrativos futuros, não executados neste trabalho:

~~~sh
sudo /usr/sbin/sshd -t
sudo /usr/sbin/sshd -T -C user=ibd-a34-e1,addr=192.168.56.1,laddr=192.168.56.20,lport=22
sudo /usr/sbin/sshd -T -C user=ibd-sftp,addr=192.168.56.1,laddr=192.168.56.20,lport=22
sudo /usr/sbin/sshd -T -C user=labadmin,addr=192.168.56.1,laddr=192.168.56.20,lport=22
~~~

Não presumir hostname DNS do cliente. Se Match Host for relevante, registrar
a dependência e resolver a identidade antes de concluir a matriz. A rede
interna 192.168.253.20 permanece fora dos testes conectados até decisão de
escopo e peer confirmado. Registrar códigos de saída, saídas completas e
comparação byte a byte dos perfis históricos no contexto Host-Only aprovado.

Antes da recarga, confirmar backup, sessão de console, chave pública nova
aprovada, controles de acesso e isolamento histórico. Qualquer falha impede a recarga.

## 14. Homologação posterior e negativas

Planejar somente após autorização de autenticação conectada:

- Nova chave autentica na conta exclusiva; chave histórica não autentica nela.
- Sem shell, comandos arbitrários, senha, TTY, agente, X11, túnel ou forwarding.
- /incoming resolve dentro do chroot novo.
- Conta nova não pertence ao grupo histórico e não alcança arquivos D39-A/D46.
- Sem ACL, bind mount, link ou montagem que exponha recursos históricos.
- labadmin e ibd-sftp preservam o comportamento aprovado.
- Processo importador satisfaz grupos efetivos e guardas receiver_layout,
  sem chamar import_inbox nesta etapa de provisionamento.
- Pin do servidor, tentativa única e evidências permanecem coerentes no Windows.

Os testes offline R5 já existentes exercitam contratos e transporte simulado.
Não substituem os testes nativos de chroot, PAM e permissões. O primeiro envio e
a primeira importação dependem de autorizações adicionais.

Executar o controle positivo P2-09 antes das negativas que dependem de
autenticação válida. Autenticação aceita, abertura de canal e autorização da
operação são eventos distintos.

Todos os casos exigem autorização conectada específica, host key estrita e
evidências correlacionadas. Timeout, erro de rede, chave inacessível ou erro
local do cliente resultam em INCONCLUSIVO para o bloqueio investigado.
As provas usam operações de leitura e recursos sintéticos previamente aprovados,
sem envio de snapshots ou importação.

| Caso | Estímulo futuro e evidência de PASS | FAIL ou INCONCLUSIVO |
|---|---|---|
| P2-01 — Senha e keyboard-interactive | Solicitar separadamente password e keyboard-interactive, sem fallback para chave; comprovar que o servidor não oferece os métodos. Não fornecer segredos para provocar rejeição. | Método oferecido é FAIL da política. Senha incorreta rejeitada ou falha de rede não comprova o bloqueio. |
| P2-02 — Chave não autorizada | Oferecer exclusivamente chave de teste não autorizada e comprovar sua rejeição. A identidade de teste depende de autorização própria. | Autenticação aceita é FAIL. Chave não oferecida ou outra identidade usada é INCONCLUSIVO. |
| P2-03 — Shell | Após autenticação válida, solicitar shell e comando inofensivo com marcador; comprovar substituição pelo serviço forçado e ausência de execução do marcador. | Shell ou comando executado é FAIL. Silêncio ou timeout isolado é INCONCLUSIVO. Canal aceito não comprova shell autorizada. |
| P2-04 — PTY | Solicitar PTY explicitamente após autenticação; registrar recusa do pedido. | PTY concedido é FAIL. Ausência de pedido efetivo é INCONCLUSIVO. |
| P2-05 — TCP e StreamLocal | Exercitar ambos nos dois sentidos, com recursos locais descartáveis previamente aprovados; comprovar rejeição dos pedidos pelo servidor. | Canal autorizado é FAIL. Porta ocupada, alvo indisponível ou listener local sem pedido de canal é INCONCLUSIVO. |
| P2-06 — Agente | Solicitar forwarding com agente de teste sem identidades reais; comprovar solicitação e ausência de endpoint encaminhado. | Agente funcional é FAIL. Agente ausente ou observabilidade insuficiente é INCONCLUSIVO. |
| P2-07 — Chroot | Consultar metadados SFTP e correlacionar a raiz visível com /srv/ibd-a34-e1 pelo console. | Escape ou exposição externa é FAIL. Apenas pwd=/incoming é insuficiente e resulta em INCONCLUSIVO. |
| P2-08 — Isolamento histórico | Avaliar caminhos D39-A/D46 inventariados, controle privado e SQLite do importador; incluir grupos, direitos Unix, ACLs e montagens, sem abrir conteúdo histórico. | Acesso indevido é FAIL. Caminho inexistente dentro do chroot ou inventário incompleto é INCONCLUSIVO. |
| P2-09 — SFTP válido | Autenticar com chave exclusiva, abrir SFTP, consultar metadados de /incoming e encerrar sem transferência. | PASS exige autenticação e subsistema funcionais. Falha de configuração é FAIL; falha externa ao controle é INCONCLUSIVO. |
| P2-10 — Regressão histórica | Comparar baseline completo de ibd-sftp e labadmin e comprovar continuidade por operações conectadas de leitura autorizadas, sem repetir ciclos históricos. | Divergência inesperada é FAIL. Baseline ou identidade autorizada indisponíveis tornam o caso INCONCLUSIVO. |

X11 e tunnel exigem provas próprias antes de alegar bloqueio conectado. Até
essas provas, seu aceite fica limitado à configuração efetiva. Não adaptar
globalmente o logging para resolver ausência de observabilidade sem autorização.

Antes de executar, aprovar ficha de cada subcaso com quantidade máxima de
tentativas, tempo máximo de conexão, duração total, comportamento de
interrupção e recursos usados. Proposta inicial, uma tentativa por subcaso,
sem retry automático. Os limites temporais permanecem PENDENTE DE DECISÃO.
Repetição de caso inconclusivo exige análise e autorização.

Registrar identificador do teste, horário e fuso, origem/destino, identidade
pública, opções sanitizadas, resultado do cliente e eventos correspondentes
no servidor. Resultado sem correlação suficiente permanece INCONCLUSIVO.

## 15. Rollback e suspensão de autenticações

Separar recuperação SSH de limpeza posterior de recursos.

O método futuro de backup usará custódia privada, manifesto de arquivos e
comparação de hashes e metadados. Demonstrar restaurabilidade em área isolada,
sem substituir a configuração ativa. Caminhos, responsável pela custódia e
procedimento de restauração são PENDENTE DE DECISÃO. Custódia, backup,
restauração de demonstração, recarga e reversão continuam não autorizados.

Antes da mudança, identificar as sessões estabelecidas então existentes e seu
vínculo com operadores autorizados. As duas sessões observadas em P1 são
evidência histórica e não comprovam permanência no momento da mudança.

Antes da ativação, aprovar um mecanismo de suspensão específico para a nova
conta, preferencialmente DenyUsers ibd-a34-e1 em contexto global válido, após
avaliar as regras existentes. Seu arquivo, posição e rollback são
**PENDENTE DE DECISÃO**. Não inserir diretiva global dentro de Match nem substituir
listas históricas. A suspensão requer teste sintático, autorização operacional
e recarga. Não confiar apenas em travar senha para bloquear chaves.

Se houver regressão:

1. Suspender novas tentativas R5 pelo procedimento aprovado, preservando recursos.
2. Registrar se há sessões R5 já abertas. Negar novas autenticações não encerra
   sessões existentes; qualquer término exige autorização específica.
3. Pelo console, restaurar a configuração anterior afetada e retirar da carga
   somente o bloco novo, preservando sua evidência e a autorização pública.
4. Validar sintaxe e igualdade dos perfis históricos antes de recarregar.
5. Recarregar somente sob autorização operacional de reversão. Com a conta nova
   ainda existente, manter uma negação R5 validada para impedir fallback ao perfil
   global permissivo após retirar o Match.
6. Confirmar estado do serviço e continuidade dos perfis históricos.

Se o serviço não puder carregar uma configuração segura, manter o console e
interromper para decisão operacional. Não corrigir perfil histórico para acomodar R5.
Não apagar automaticamente contas, chaves, diretórios, snapshots ou evidências.
Remoção posterior exige inventário, reconciliação e autorização separada.

## 16. Matriz de autorizações

| Etapa | Executor/aprovador | Estado |
|---|---|---|
| Documento e revisão | A definir | Planejamento autorizado |
| Usuário/grupo/chroot/chave pública | Administrador/aprovador a definir | NO-GO |
| Associação suplementar labadmin | Administrador/aprovador a definir | NO-GO, autorização própria |
| Preparação de controle e histórico | Importador/aprovador a definir | NO-GO |
| Alteração de configuração SSH | Administrador/aprovador a definir | NO-GO |
| Recarga ou reversão SSH | Operador/aprovador a definir | NO-GO, autorização operacional específica |
| Instalação e chave Windows | Administrador/aprovador a definir | NO-GO |
| Teste conectado de autenticação | Operador/aprovador a definir | NO-GO |
| Uma transferência sintética | Operador/aprovador a definir | NO-GO |
| Importação | Importador/aprovador a definir | NO-GO |
| Limpeza posterior | Administrador/aprovador a definir | NO-GO |

## 17. Critérios objetivos de aceite

O provisionamento só será aceito com IDs exclusivos, grupo efetivo do importador
comprovado, chroot/inbox seguros, controle no mesmo sistema de arquivos, par v2
válido e política de conta/SSH confirmada. Exigir perfis históricos idênticos,
backup restaurável e suspensão R5 operacionalmente definida.

A autenticação conectada só será aceita com as negativas da seção 14 demonstradas.
A cadeia de envio exige UUID e SHA-256 coincidentes e arquivo 0640 com um link.
A importação exige validação separada de SQLite e quatro entidades.
Ausência de evidência é PENDENTE, jamais PASS. Nos testes P2, ausência de
evidência causal ou correlacionada resulta em INCONCLUSIVO e impede o aceite
do bloqueio alegado.

O aceite documental exige responsáveis e caminhos definidos, matriz Host-Only
sem DNS presumido, fichas P2 com limites aprovados e rollback com suspensão
R5 especificada. O aceite operacional exige as evidências de cada fase
autorizada. O segmento interno continua fora de testes conectados.

Provisionamento, recarga SSH, autenticação conectada, transferência e importação
permanecem explicitamente NO-GO até suas autorizações próprias.

## 18. Riscos residuais e pendências

- UID/GID, shell e estado da senha/PAM a definir.
- Escopo e peer interno pendentes; nenhuma conexão de teste ao segmento interno.
- Reconciliação entre o controle observado em P4 e os recursos exclusivos P1.
- Integridade interna SQLite e vínculo histórico v2 não verificados em P4.
- Fichas P2 com limites, correlação e recursos de prova a aprovar.
- Inventário fechado de isolamento histórico, incluindo controle e SQLite privado.
- Locais de backup e evidências administrativas e arquivo SSH a aprovar.
- Caminhos definitivos do controle/SQLite e uso dos recursos exclusivos P1 a decidir.
- Perfil global permissivo pode expor a conta nova se o Match for removido sem negação.
- Umask não garante leitura do grupo. Compartilhamento permite ao remetente alterar
  seus próprios arquivos; preservar controles de leitura e conferência do receptor.
- O grupo novo concede a labadmin acesso administrativo de importação; não fornece
  isolamento contra comprometimento dessa conta.
- Provas de console dependem do operador. Lock e intenção persistente não comprovam
  durabilidade absoluta após perda de energia nem publicação remota única.
- Instalação Windows, manifesto, ACLs e aprovação de binários permanecem frentes próprias.
- Configuração efetiva do Ubuntu não foi consultada nesta consolidação.

## 19. Evidências futuras

Vincular as evidências P1–P4 às fontes, datas e artefatos primários disponíveis,
preservando a atribuição ao operador. Registrar as lacunas de proveniência;
a data desta consolidação não substitui a data das inspeções.

Coletar autorizações, responsáveis, horário e identidade da VM; UID/GID e grupos
efetivos; metadados e ACLs dos ancestrais e recursos; montagens; hashes e cópias
da configuração; saídas completas e códigos de sshd -t e sshd -T -C; diferenças
dos perfis históricos; prova de serviço após recarga; fingerprint público aprovado;
identidade pública da chave cliente e sua autorização; validação do par v2;
resultados positivos/negativos; procedimento de suspensão e retorno.

Depois de autorização específica de envio, coletar UUID, generated_at, SHA-256,
tentativa, resultado do transporte, metadados do arquivo e prova remota. Depois de
autorização de importação, coletar integridade e conteúdo SQLite. Nunca coletar
senha, chave privada ou dados reais do cliente.
