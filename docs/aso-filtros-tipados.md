# A2 — Tipos de ASO e filtros HTTP

Contrato de apresentação e filtragem; não mapeia códigos reais do Domínio,
não altera JSON/SQLite e não autoriza uso operacional ou conexões.

O adaptador preserva `tipo` como inteiro, texto ou `null`. Zero, texto vazio,
espaços, texto numérico e ausência são distintos. A elegibilidade A1 é aplicada
antes da obtenção das opções e da resolução dos filtros.

## Filtro preferencial

`type_key` contém JSON canônico, versão v1, codificado normalmente na URL:

| Valor | Chave antes da codificação URL | Apresentação |
|---|---|---|
| Inteiro 0 | `["v1","int","0"]` | Código numérico: 0 |
| Inteiro 7 | `["v1","int","7"]` | Código numérico: 7 |
| Texto 7 | `["v1","text","7"]` | Texto: "7" |
| Texto 07 | `["v1","text","07"]` | Texto: "07" |
| Texto vazio | `["v1","text",""]` | Texto vazio |
| Ausência | `["v1","missing"]` | Código não informado (ausente) |

Textos não são aparados, normalizados ou convertidos em números. O rótulo
nunca é usado como identidade. A ordenação é: inteiros por valor, textos por
sequência Unicode original, ausência por último. HTML e PDF usam o mesmo
formatador e seus escapes próprios.

Versão, forma e tipos são estritos. Inteiros não aceitam `+`, zeros iniciais
ou `-0`; a conversão segue o limite de dígitos do interpretador, também usado
pelo JSON existente. Antes do parsing, o teto da chave é o menor entre o limite
do snapshot e o maior dos orçamentos de texto escapado (6 × limite de texto + 64)
e inteiro (limite de dígitos + 64). Se o interpretador não limita dígitos,
vale o teto do snapshot. O texto decodificado respeita o limite por campo.

JSON com espaços externos, escapes alternativos ou outra grafia não canônica
é recusado. A chave é interpretada uma única vez por seleção.

- Filtro ausente ou vazio: todos os tipos elegíveis.
- Chave válida sem correspondência: 200 e conjunto vazio.
- Chave inválida, parâmetros repetidos ou `type` e `type_key` presentes juntos
  (mesmo vazios): 422, sem fallback ou divulgação da entrada na mensagem.

## URLs antigas

`type` vazio continua sem filtro. Texto inequívoco continua selecionando
exatamente o tipo textual. Um texto desconhecido retorna conjunto vazio.
Correspondência exclusivamente numérica, ambiguidade visual e o antigo rótulo
de ausência exigem migração pelo painel (422). Não há conversão numérica
automática ou redirecionamento. A ambiguidade é avaliada somente nos registros
elegíveis, na versão de dados da requisição, antes dos demais filtros.

O formulário e os novos links PDF usam somente `type_key`. Favoritos antigos
que recebam 422 devem ser refeitos pelo formulário. Isso não altera a exclusão
de desligados/desconhecidos, os avisos de pendência, os prazos ou as regras de
férias. A3 e a homologação funcional dos códigos reais permanecem pendentes.

Uma chave válida sem correspondência é preservada em campo oculto; o seletor
fica desabilitado e mostra a ausência de correspondência, sem oferecer tipos
inelegíveis. O link de limpeza explícita remove somente o filtro de tipo.
Alterar outros filtros não converte silenciosamente essa seleção em todos.
