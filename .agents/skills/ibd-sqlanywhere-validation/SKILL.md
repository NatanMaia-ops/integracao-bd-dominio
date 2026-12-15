---
name: ibd-sqlanywhere-validation
description: Investigar SQL Anywhere 17 e mapeamento de situação funcional do Integração BD Domínio, distinguindo documentação, cópia local, laboratório e produção, com fases autorizadas de metadados e agregados sem dados pessoais.
---

# Validação SQL Anywhere por evidências

1. Identificar o ambiente-alvo: documentação, cópia local, laboratório sintético ou servidor real. Resultados não são transferíveis automaticamente entre ambientes.
2. Definir se a autorização permite somente leitura de arquivos ou também conexão e execução. Em caso de dúvida, NÃO conectar.
3. Quando autorizado, conferir identidade do banco, arquivo e transporte antes de qualquer consulta; divergência implica interrupção.
4. Consultar metadados primeiro, agregados somente após revisão dos campos. Não coletar linhas individuais nem dados pessoais fora de autorização própria.
5. Nomes de campos, distribuição e presença de rescisão não provam significado dos códigos. Exigir confirmação funcional e amostra validada pelo cliente.
6. Valores desconhecidos continuam `desconhecida`. Em junções 1:N, evitar multiplicação de funcionários e conferir contagens no contexto autorizado.
7. Nunca habilitar SNAPSHOT, mudar configurações, credenciais, conexão remota, sender ou servidor sem aprovação específica.
8. Relatar ambiente, ação efetiva, resultados, limitações e próximo passo não executado.

## Último estado conhecido
A cópia `homologacao-m32` estava parada. A linha antiga não declarava `-x none`; a inclusão foi proposta, mas sua execução exige autorização específica. Scripts A0/A1/A2 preparados fora do repositório não foram executados.
