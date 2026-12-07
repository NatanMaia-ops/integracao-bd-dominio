# E01.4.4 — validação SFTP não executada

Resultado: **NO-GO para integração ao sender**. Não foi identificado um servidor
SFTP sintético acessível e autorizado para esta rodada. A consulta `netstat` não
mostrou entrada TCP na porta local 2222; `Get-NetTCPConnection` retornou acesso
negado. O executável Docker não estava no PATH nem no local habitual consultado,
portanto o estado dos contêineres não foi confirmado. Isso não comprova ausência
de servidores em outras portas ou ambientes.

O cliente local identificado foi `C:\Windows\System32\OpenSSH\sftp.exe`, versão
de arquivo `9.5.6.4`, produto `OpenSSH_9.5p2 for Windows`, assinatura válida
com editor `Microsoft Windows` e SHA-256
`D3F09304016366C57E5006056E6B231ADA469F556083DF9F7DF0A371B8CC4935`.
Esses metadados não demonstram compatibilidade com os handles de custódia.

Na sessão local, os testes de custódia independentes de SFTP resultaram em
8 PASS e 1 SKIP; o teste ignorado exigia permissão para criar symlink real.
Um subprocesso Python leu os dois arquivos protegidos, mas essa evidência não
representa envio pelo OpenSSH. Nenhum cliente SFTP foi executado e nenhum
servidor ou recurso de laboratório foi criado ou iniciado.

Para uma próxima rodada, identificar um laboratório sintético existente e
autorizado, confirmar seu endpoint e isolamento, a identidade efetiva e a host
key fixada em `known_hosts` por canal confiável, além de credenciais sintéticas
e uma área de destino exclusiva. Confirmar as permissões e a capacidade de
inspecionar os bytes recebidos sem tocar evidências ou serviços anteriores.
Se não existir ambiente apropriado, seu provisionamento requer autorização
específica e não deve ocorrer automaticamente.

Com o ambiente aprovado, testar leitura simultânea dos dois arquivos pelo
OpenSSH, inclusive as duas leituras do manifesto; comparar SHA-256 e bytes
recebidos com os bytes protegidos; exercitar alterações concorrentes e falhas
antes e depois de `ready`; preservar status e evidências. Interrupção, falha de
conexão ou resultado remoto incerto não são PASS e exigem reconciliação.
Testar também redirecionamentos reais quando a identidade autorizada permitir.
O modo `all` e a integração ao sender permanecem bloqueados.
