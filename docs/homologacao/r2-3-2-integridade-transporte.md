# R2.3.2 — Integridade do transporte

O manifesto JSON v1 de transporte acompanha o snapshot, sem alterar o JSON de
negócio v1/v2. Seus campos obrigatórios são `manifest_version`, `snapshot_id`,
`snapshot_version`, `filename` e `sha256`. O hash cobre os bytes finais do
arquivo. Um manifesto não autentica o emissor contra quem possa modificar ambos
os arquivos.

O sender prepara o manifesto local uma única vez e confere o par antes de cada
envio. Pendências legadas sem manifesto e divergências exigem reconciliação;
não se regenera automaticamente um manifesto para elas.

Cada tentativa usa um diretório temporário exclusivo. Publica-se primeiro o
snapshot e depois o manifesto por hard link SFTP, sem substituir o destino. O
receptor somente considera o par completo e confere o hash sobre o buffer
usado na importação. Uma colisão, ausência da extensão de hard link ou falha
parcial interrompe o envio; arquivos remotos existentes e temporários de falhas
ficam preservados para inspeção. Se o snapshot já foi publicado, uma repetição
automática pode encontrar colisão e exige reconciliação manual; ela não é
apresentada como envio bem-sucedido.

Implantação coordenada: primeiro preparar e homologar o receptor que exige o
manifesto, sem ativar o fluxo; em seguida preparar e homologar o sender e a
extensão de hard link no servidor autorizado; reconciliar pendências anteriores
e somente então autorizar a ativação conjunta. Snapshots históricos no SQLite
continuam legíveis, mas arquivos legados isolados na inbox não serão importados.
Nenhuma execução sintética demonstra que a extensão está disponível no servidor
real ou comprova a segurança de uma transferência real.

## R2.3.5 — Publicação isolada por tentativa e custódia do receptor

O protocolo por hard link acima foi substituído. Cada envio cria
`attempt-<32 hex>` (identificador próprio, separado do UUID do snapshot) e
publica, nessa ordem: snapshot, manifesto e `ready.part`, que só então é
renomeado para `ready`. Um diretório existente nunca é reutilizado; o `mkdir`
falha e o envio é interrompido. O marcador `ready` indica apenas que o
remetente terminou de publicar; não comprova integridade nem autenticidade.

O receptor considera somente tentativas com marcador e exatamente três
entradas. Copia snapshot e manifesto para `custody/<tentativa>` no diretório de
controle privado, por rename de um temporário próprio, sem substituir entradas
existentes, e valida tipo, nome, versão, UUID e SHA-256 sobre essa cópia. A
importação usa apenas os bytes custodiados; o UUID e o hash são gravados na
mesma transação SQLite. Cada tentativa recebe um registro terminal
(`imported`, `duplicate`, `superseded` ou `rejected`, com código de motivo) e
não é reprocessada. A entrada SFTP nunca é movida, alterada ou apagada.

Reenvios: falha antes do marcador deixa a tentativa pendente; o sender reenvia
em tentativa nova. Falha após a publicação mantém o status `failed` e gera nova
tentativa; o receptor a reconhece como `duplicate` pelo mesmo UUID e hash. O
mesmo UUID com hash diferente é rejeitado (`uuid_hash_conflict`). O status
`published_unconfirmed` conta como a carga do dia: não há reenvio nem nova
extração no mesmo dia UTC. Publicação no SFTP não equivale a importação.

Dependências operacionais ainda não homologadas:
- Em POSIX, a custódia exige o modo compartilhado (inbox do importador, UID
  SFTP distinto e diretório de controle privado). Sem isso o receptor recusa a
  importação. Esse caminho só pode ser exercitado com `chown` real (root ou
  contêiner autorizado); os testes POSIX sem root o ignoram explicitamente.
- O diretório de controle e o inbox devem ficar no mesmo volume para o rename
  da custódia, e a conta SFTP não pode ter escrita no diretório de controle.
- O SFTP real precisa aceitar `mkdir`, `put`, `chmod` e `rename` dentro do
  chroot; a semântica de `rename` sobre destino existente não foi verificada no
  servidor real.
- Não há retenção automática de tentativas na inbox nem da custódia; o volume
  acumulado precisa de política operacional.
- Não existe canal de confirmação de importação para o sender; o estado
  `published_unconfirmed` permanece até reconciliação manual.
