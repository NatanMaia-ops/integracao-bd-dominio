# AUD-09 — Diagnóstico e recuperação de DACLs NTFS

O diagnóstico tem autorização separada de aplicação e restauração. Use
um novo processo do Windows PowerShell 5.1 x64 no contexto aprovado, respeitando a política de
execução. Nenhum modo abre sessão SQL, lê a credencial DPAPI ou reinicia processos.

## Diagnóstico

Informe o caminho absoluto revisado do executável SAP e o PID de um processo
de uma segunda conta local comum. Um processo da própria conta executora ou
um administrador com token filtrado por UAC não é evidência negativa válida.
A verificação recusa tokens elevados, vinculados, filtrados ou com privilégios
de backup, restauração, tomada de posse ou depuração.

O diagnóstico vincula PID, instante de criação, imagem e SID do processo.
O Restart Manager deve observar a mesma identidade usando separadamente
o banco e o log. A API usa uma sessão temporária de inventário do Windows.
O script não chama os métodos de parada ou reinício da API. O resultado
associa arquivos ao processo. A identidade lógica do banco continua
pertencendo à inspeção P1 autorizada em separado. A ausência de observação
dos dois arquivos deixa o diagnóstico inconclusivo.
[Microsoft — Restart Manager](https://learn.microsoft.com/en-us/windows/win32/api/_rstmgr/)
· [Microsoft — tokens UAC](https://learn.microsoft.com/en-us/archive/msdn-magazine/2007/january/teach-your-apps-to-work-with-windows-vista-user-account-control)

## Custódia e restauração

1. Confira a origem do backup existente, o comando que o gerou e os quatro
   registros esperados. O leitor aceita somente UTF-16LE e pares formados
   pelo nome literal da raiz ou por um dos três filhos e uma DACL SDDL
   suportada. Recusa travessia, caminhos absolutos, UNC, ADS, aliases,
   duplicatas, registros adicionais, descritores nulos e seções de
   proprietário ou auditoria. O conteúdo do backup nunca determina o
   destino das escritas.
2. Sob autorização própria, crie uma custódia privada em
   `C:\ProgramData\IBD-AUD09-Private\acl`, protegida desde a criação
   e administrada por `SYSTEM` e `Administradores`. Verifique antes
   volume, ancestrais, possibilidade de substituição e ausência de links.
   Copie os bytes sem sobrescrever arquivo existente. Compare o SHA-256 do
   original e da cópia com o registro revisado. Proteja o registro do hash
   separadamente, de modo que quem conseguir trocar a cópia não consiga
   também alterar o hash de referência.
3. Antes de restaurar, reconcilie o estado parcial e confirme a janela
   exclusiva. Repita `Diagnose` com `-BackupPath` apontando para a
   custódia, e confira o hash do backup, do descritor do ancestral
   `C:\Projetos` e do executável SAP, além do início do processo. Uma
   mudança no descritor do ancestral exige nova revisão da herança.
4. Após autorização específica, chame `-Mode Restore -AcknowledgeRestore`
   com o caminho protegido e os parâmetros revisados
   `-ExpectedBackupSha256`, `-ExpectedParentDaclSha256`,
   `-ExpectedExecutablePath`, `-ExpectedExecutableSha256`,
   `-ExpectedProcessStartUtc` e `-UnauthorizedPid`. O modo restaura a raiz
   e depois os três filhos por handles fixos. O backup é verificado e lido
   pelo mesmo stream. A restauração confere cada DACL e para na primeira
   divergência. Não reexecute automaticamente após resultado parcial.
5. Repita `Diagnose` e exija `BackupMatchesCurrent=True` nos quatro
   objetos. Confira o acesso efetivo do SQL Anywhere. A restauração pode
   reintroduzir grants amplos presentes no backup. O backup contém DACLs.
   A recuperação não redefine proprietário, grupo ou SACL.
   [Microsoft — icacls](https://learn.microsoft.com/en-us/windows-server/administration/windows-commands/icacls)

## Laboratório atual ou raiz dedicada

| Opção | Benefício | Condição e limite |
|---|---|---|
| Restringir a raiz atual | Preserva caminhos, configuração e arquivos ativos. | Bloqueia a herança da raiz e dos três objetos atuais. Continua dependente dos ancestrais, em especial de remoção de filhos, tomada de posse e reconfiguração. O diagnóstico testa um token representativo. A revisão de ACL, proprietário e grupos dos ancestrais deve cobrir as demais identidades pertinentes. |
| Criar futuramente raiz dedicada | Permite DACL restrita desde a criação, antes de receber banco, log ou credencial. | Exige autorização, revisão de todo o caminho e novo provisionamento ou migração planejada com o servidor parado. O caminho físico aprovado em AUD-09 teria de ser revisto. |

Os handles de processo permitem consulta limitada e observação de término.
Os handles de arquivo acrescentam `WRITE_DAC` só durante mutação. O
handle da raiz usa `MAXIMUM_ALLOWED` durante mutação para impedir que
`SetSecurityInfo` propague ACEs a filhos existentes. O script não
habilita privilégios do token nem solicita acesso à SACL.
[Microsoft — SetSecurityInfo](https://learn.microsoft.com/en-us/windows/win32/api/aclapi/nf-aclapi-setsecurityinfo)

Processos da própria conta do SQL Anywhere conservam os privilégios dessa
conta. ACLs não isolam o banco de software malicioso executado sob a mesma
identidade. A mudança tampouco revoga acessos já concedidos a handles
abertos. A proteção de arquivos novos pressupõe criação com herança NTFS
normal. A operação nos quatro objetos não é atômica.

## Teste de réplica

`tests/aud09_acl_replica.ps1`, por padrão, cria arquivos vazios em uma raiz
temporária NTFS fora de `C:\Projetos`, testa caminhos e descritores e
simula aplicação e restauração em memória. A comparação com o disco
confirma que as DACLs da réplica continuam iguais. O parâmetro separado
`-ExerciseNativeAcl` grava DACLs exclusivamente na réplica descartável e
requer autorização própria. Ele não chama o modo `Apply` do laboratório.
