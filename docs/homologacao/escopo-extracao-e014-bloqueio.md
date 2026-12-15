# E01.4 — bloqueio de envio e reenvio no modo all

O snapshot v1/v2 e seu manifesto atual associam UUID, versão, nome e SHA-256
aos bytes, mas não comprovam qual catálogo foi descoberto nem que a descoberta
e a extração ocorreram na mesma visão transacional. Um par íntegro, isoladamente,
não comprova escopo completo; uma comparação com o catálogo atual tampouco prova
o catálogo da rodada anterior.

Por isso o modo `all` continua bloqueado no sender e nas entradas de publicação
e reenvio. A função privada de laboratório não produz nem persiste evidência de
completude e não autoriza transportar seus resultados. O bloqueio remoto ODBC
permanece inalterado.

A menor alternativa a revisar é uma evidência protegida, persistida e vinculada
ao UUID e SHA-256 exato, produzida somente após descoberta e extração completas
em visão consistente. O projeto de custódia deve definir criação atômica,
autenticidade, recuperação após falha, troca de catálogo, validade e migração;
acrescentar apenas um campo de contagem ou hash sem essa proteção não comprova
procedência. A alteração do contrato persistido e sua implantação exigem revisão
própria. Enquanto isso, pendentes `all` devem ser rejeitados e preservados, sem
reescrever o manifesto nem assumir que o catálogo ainda é igual.
