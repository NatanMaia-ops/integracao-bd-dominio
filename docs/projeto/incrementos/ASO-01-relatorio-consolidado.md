# ASO-01 — Relatório consolidado por empresa

**Estado:** implementação local autorizada; testes sintéticos pendentes.
**Escopo:** relatório HTML e PDF de ASOs de todas as empresas autorizadas à identidade autenticada.

## 1. Requisito funcional

Disponibilizar uma opção de relatório consolidado de ASOs, permitindo consultar em um único relatório os funcionários das empresas autorizadas ao usuário.

O relatório deve agrupar visualmente os registros por empresa e ordenar os vencimentos do mais próximo para o mais distante.

## 2. Regras aprovadas

1. A consulta individual por empresa deve preservar seu comportamento atual.
2. O consolidado será solicitado explicitamente por `scope=all`.
3. O universo será exclusivamente o conjunto de empresas retornado pela fonte autorizada.
4. Empresas serão ordenadas por `company_sort_key`.
5. Dentro de cada empresa, ASOs serão ordenados por vencimento crescente.
6. Registros sem vencimento aparecerão no final do grupo da respectiva empresa.
7. Empates terão ordenação determinística.
8. Serão preservados os filtros existentes de filial, tipo, situação, período e visualização.
9. O filtro de filial será aplicado por código dentro de cada empresa, sem misturar a identidade das empresas.
10. As opções e a resolução do tipo ASO considerarão o conjunto consolidado de registros elegíveis.
11. O HTML apresentará uma tabela consolidada identificando a empresa em cada registro.
12. O PDF apresentará seções separadas por empresa, mantendo a mesma seleção e ordenação do HTML.
13. O limite global de registros do PDF continuará sendo respeitado. Não haverá geração parcial silenciosa.
14. Não será introduzida dependência de JavaScript.
15. Não haverá alteração do contrato JSON v1, SQLite ou da política de autorização.

## 3. Segurança

- Utilizar exclusivamente `report_source(request)`.
- Não acessar diretamente a fonte subjacente para contornar `AuthorizedSource`.
- Não aceitar identificadores de empresas fornecidos pelo cliente como substitutos da autorização.
- Não expor registros de empresas não autorizadas.
- Preservar autenticação, permissões do módulo ASO e proteções atuais das rotas.

## 4. Critérios de aceite técnico

- [ ] Consulta individual continua compatível.
- [ ] Consolidado inclui todas e somente as empresas autorizadas.
- [ ] Empresa não autorizada nunca aparece no HTML ou PDF.
- [ ] Empresas e vencimentos seguem a ordenação definida.
- [ ] Registros sem vencimento ficam no final de cada grupo.
- [ ] Filtros existentes funcionam no consolidado.
- [ ] Filiais com códigos repetidos entre empresas não causam mistura de registros.
- [ ] Filtro de tipo considera o conjunto consolidado.
- [ ] HTML e PDF apresentam o mesmo universo de registros.
- [ ] PDF respeita o limite global existente.
- [ ] CSP continua sem necessidade de JavaScript.
- [ ] Regressão dos testes existentes aprovada.

## 5. Escopo excluído

Este incremento não altera:
- Regras de elegibilidade funcional dos ASOs.
- Mapeamento de códigos reais do Domínio.
- Critérios de homologação funcional.
- Extração, persistência ou atualização dos dados.
- Contrato JSON, esquema SQLite ou infraestrutura.
- Produção, deploy, commit ou push.

## 6. Estratégia de validação

Implementação e testes exclusivamente locais, utilizando dados sintéticos.

O aceite funcional do Departamento Pessoal permanece independente da aprovação técnica.
