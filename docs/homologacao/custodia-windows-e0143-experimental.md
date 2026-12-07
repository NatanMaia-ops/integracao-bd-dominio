# Custódia Windows experimental — E01.4.3

O experimento abre diretórios ancestrais sem compartilhamento de exclusão e abre
snapshot e manifesto com leitura compartilhada, sem compartilhar escrita ou
exclusão. Os handles permanecem abertos durante o contexto; informações dos
objetos e caminhos são conferidas novamente, e os bytes lidos pelos handles são
comparados aos bytes esperados fornecidos por uma origem confiável. O contrato
do snapshot e do manifesto é validado após obter os handles.

O componente não verifica ACLs efetivas, não estabelece quem pode interferir no
processo, não valida a origem dos bytes esperados nem prova que o OpenSSH do
ambiente de destino consegue abrir os arquivos. O modelo não protege contra um
processo com privilégios suficientes para interferir no emissor ou no sistema.
A verificação de redirecionamento real depende das permissões locais de criação
de links; teste simulado não substitui teste real de junction/reparse point.

O mecanismo é experimental, não é invocado pelo sender e não libera o modo
`all`. Antes de qualquer integração, comprovar ACLs, identidade e estabilidade
dos caminhos no ambiente autorizado, compatibilidade do OpenSSH concreto e
tratamento de interrupção e reconciliação, incluindo falhas após `ready`.
