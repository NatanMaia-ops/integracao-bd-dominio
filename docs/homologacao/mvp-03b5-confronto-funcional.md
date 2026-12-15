# MVP-03B.5 — Confronto funcional de ASO e férias

## Escopo e evidências

Este roteiro prepara a comparação dos relatórios operacionais com o Sistema
Domínio. A MVP-03B.4 teve PASS técnico agregado segundo resultados manuais
informados pelo operador; não equivale à validação funcional por relatório.
Não foram executadas consultas nesta etapa.

A1 limita relatórios operacionais de ASO a empregados JSON `ativo` ou
`afastado`. Desligados são excluídos; ausentes, nulos e `desconhecida` também
ficam fora das linhas operacionais, embora a interface sinalize vínculos com
classificação pendente. O classificador local distingue trabalhando (código 1),
desligado (8), afastado (5, 6, 7, 18, 32, 59) e férias (9). A projeção JSON v1
converte férias em `desconhecida`; a regra A1 então as exclui dos ASOs.

A lista de férias não filtra pelo estado funcional: exibe os períodos presentes
na fonte, com filtros de empresa e situação do período. Classificação funcional
não altera elegibilidade de férias nessa implementação. Ambos os PDFs recebem
as mesmas linhas selecionadas por suas rotas correspondentes.

## Matriz para decisão funcional

| Caso | Comportamento implementado | Esperado a confirmar | Confronto necessário no relatório oficial |
|---|---|---|---|
| Trabalhando (1) | JSON `ativo`; ASO elegível; férias sem filtro funcional | Confirmar inclusão nos dois relatórios e critérios de situação | Totais de empregados trabalhando e ASOs por faixa de vencimento; férias por faixa de prazo |
| Desligado (8) | JSON `desligado`; excluído do ASO operacional; férias continuam visíveis se presentes na fonte | Confirmar exclusão de ASO e tratamento de períodos pendentes após desligamento | Contagem agregada de desligados, ASOs associados e períodos de férias por situação |
| Afastado (5, 6, 7, 18, 32, 59) | JSON `afastado`; elegível para ASO; férias sem filtro funcional | Confirmar quais afastamentos permanecem elegíveis e se todos os códigos observados significam afastamento temporário para este relatório | Totais por código/descrição e faixas de ASO; períodos de férias por estado funcional agregado |
| Férias (9) | Estado interno distinto; JSON v1 `desconhecida`; excluído do ASO pela A1; férias sem filtro funcional | Decidir se férias contam como elegível no relatório de ASO e como tratar período aquisitivo/concessivo | Totais agregados de empregados em férias, ASOs e prazos de férias; comparar critérios e data-base |
| Sem estado vigente | Classificador `desconhecida`; excluído do ASO e sinalizado como pendente; férias sem filtro | Definir se esse caso deve ser corrigido na origem antes do relatório | Total sem estado vigente e contagem de ASOs/períodos associados, sem identificadores |
| Múltiplos estados vigentes | `desconhecida`; excluído do ASO e sinalizado; férias sem filtro | Definir precedência funcional ou corrigir inconsistência; não escolher estado automaticamente | Total com múltiplos estados; distribuição agregada por combinações apenas se não permitir reidentificação |
| Código ou tipo desconhecido | `desconhecida`; excluído do ASO e sinalizado; férias sem filtro | Responsável funcional deve classificar antes de incluir | Contagem agregada por código desconhecido e impacto em ASOs/férias |
| Situação funcional nula/ausente | `desconhecida`; excluído do ASO e sinalizado; férias sem filtro | Confirmar qualidade esperada e processo de saneamento | Total sem situação e contagens operacionais associadas |

O painel e os PDFs compartilham as regras de seleção: os PDFs não ampliam a
população apresentada pela rota web. Essa coerência técnica não decide se a
população selecionada corresponde à política funcional desejada.

## Agregados a solicitar ao operador

Usar a mesma cópia, empresa/escopo autorizado e data de referência em ambos os
relatórios. Solicitar apenas totais, sem nomes, matrículas, documentos ou linhas:

1. Empregados por situação funcional atual: trabalhando, desligado, cada código
   de afastamento observado, férias, sem estado, estado múltiplo e código
   desconhecido. Registrar data-base e critério de vigência.
2. ASOs por situação funcional e categoria operacional: vencido, vence hoje,
   vence em 1–30 dias, posterior a 30 dias e vencimento ausente. Separar
   excluídos por situação funcional, mantendo apenas contagens agregadas.
3. Férias por situação/programação do período e faixa de prazo concessivo:
   vencido, até 40 dias, posterior a 40 dias e prazo ausente; separar por
   situação funcional somente se o relatório oficial oferecer essa dimensão.
4. Totais gerais de empregados, ASOs e períodos antes/depois dos filtros, para
   identificar diferenças de universo ou duplicação.
5. Se o Domínio não oferecer exatamente as mesmas faixas, registrar os filtros
   e limites usados em cada ferramenta. Não comparar totais de escopos distintos.

O código atual classifica ASOs vencidos como vencidos apenas para `ativo` e
`afastado`; vencidos associados a `desconhecida` aparecem somente na sinalização
de classificação pendente, não como linhas do PDF operacional. A janela de ASO
próximo é até 30 dias. A janela de férias próxima é até 40 dias. Confirmar com
a responsável funcional que os limites e a inclusão de cada população são os
esperados. Não inferir igualdade a partir de totais coincidentes.

## Procedimento mínimo de comparação

1. Responsável funcional aprova escopo de empresas, data-base, semântica de
   situações, elegibilidade de afastados/férias e faixas de alertas.
2. Operador gera no Domínio os agregados acima e registra filtros, data e
   versões dos relatórios; não exporta dados pessoais para esta validação.
3. Gerar os mesmos agregados no painel/local pela mesma data e escopo, sem
   compartilhar registros individuais.
4. Comparar cada célula: universo, códigos, ASO vencido/próximo/ausente e
   férias por prazo/programação. Toda diferença deve ser explicada; não ajustar
   regras apenas para forçar igualdade.
5. **PASS funcional:** responsável confirma semântica e escopo; agregados
   comparáveis coincidem ou diferenças documentadas são aprovadas; nenhum
   vínculo desconhecido é incluído silenciosamente.
6. **NO-GO:** inclusão/exclusão divergente, diferença inexplicada, data/escopo
   incompatível ou necessidade de ampliar JSON/A1 sem aprovação.
7. **INCONCLUSIVO:** Domínio não fornece dimensão equivalente, não há data-base
   comum, ou as evidências são insuficientes. Preservar os resultados e decidir
   a próxima evidência necessária.

## Bloqueios e decisões

**P0 para declarar PDFs funcionalmente corretos:** falta aprovação explícita da
política para empregados em férias, afastamentos elegíveis, estados desconhecidos,
datas de alerta e universo de empresas; falta comparação agregada com os relatórios
oficiais. A MVP-03B.4 não resolve esses pontos. Não há bloqueio técnico conhecido
que impeça gerar PDFs, mas a correção funcional ainda não está comprovada.

Não alterar nesta etapa regras, classificador, JSON v1 ou PDFs. Se a decisão exigir
representar férias como estado elegível em ASO, isso poderá exigir mudança do
contrato JSON ou regra A1 e deve ser autorizado separadamente.

## Evidências relacionadas

- [Situação funcional e evidências agregadas](mvp-03b-situacao-funcional-dominio.md)
- Implementação: `src/integracao_bd_dominio/employee_status.py`,
  `src/integracao_bd_dominio/report_rules.py`, `src/integracao_bd_dominio/web.py`
  e `src/integracao_bd_dominio/pdf_reports.py`.
