# MVP-03B.3 — Situação funcional do Domínio

Referência: 23/11/2026. Evidências fornecidas pelo operador, que executou as
consultas no Interactive SQL. Não foram repetidas nesta implementação.

## Ambiente e alcance

SQL Anywhere 17, servidor `IBD_M32_LAB`, banco `contabil_atual`, cópia local
`homologacao-m32`. A0 confirmado pelo operador por `PROPERTY('Name')`,
`DB_PROPERTY('Name')` e `DB_PROPERTY('File')`. Esta evidência não comprova
identidade, privilégios ou disponibilidade de produção. Nenhuma credencial,
linha individual ou dado pessoal é reproduzido aqui.

## Objetos e relacionamentos observados

| Objeto bethadba | Campos | Uso |
|---|---|---|
| foempregados | codi_emp, i_empregados, admissao, DATA_REINTEGRACAO | Identidade composta, admissão e reintegração |
| FOAFASTAMENTOS | codi_emp, i_empregados, I_AFASTAMENTOS, DATA_REAL, DATA_FIM, COMPANY_ID | Histórico ligado ao empregado pela identidade composta |
| FOAFASTAMENTOS_TIPOS | I_AFASTAMENTOS, DESCRICAO, COMPANY_ID | Catálogo; unicidade e relação por COMPANY_ID ainda precisam de confirmação |
| forescisoes | codi_emp, i_empregados, demissao, motivo, tipo | Rescisão vinculada ao empregado; semântica completa de motivo/tipo pendente |

## Resultados agregados declarados

| Código | Descrição | Total | Vigentes em 23/11/2026 |
|---|---|---:|---:|
| 1 | Trabalhando | 481 | 140 |
| 8 | Demitido | 134 | 134 |
| 5 | Licença maternidade | 17 | 1 |
| 9 | Férias | 188 | 0 |
| 6 | Doença período superior a 15 dias | 3 | 0 |
| 18 | Doença período igual ou inferior a 15 dias | 2 | 0 |
| 7 | Licença sem vencimento | 1 | 0 |
| 32 | Licença paternidade | 1 | 0 |
| 59 | Suspensão do Contrato sem ajuda compensatória | 1 | 0 |

275 empregados cadastrados; 134 registros de rescisão, todos com
`demissao <= CURRENT DATE`; 134 empregados com rescisão vinculada;
zero empregados com `DATA_REINTEGRACAO` preenchida.

828 registros de situações; 275 empregados com histórico; 275 registros
vigentes, zero empregados sem situação vigente, 275 com exatamente uma e
zero com múltiplas. A soma dos códigos vigentes é 275. A coincidência das
contagens apoia a consistência desta amostra, mas não substitui os relatórios
oficiais nem prova a semântica em outros bancos ou datas.

## SQL reconstituível (não é transcrição literal da execução)

Os exemplos abaixo documentam a investigação; não autorizam execução.
`CURRENT DATE` reproduz a referência somente no dia da coleta. Para retomada,
usar a data explicitamente aprovada. A identidade deve preceder qualquer consulta.

```sql
SELECT PROPERTY('Name'), DB_PROPERTY('Name'), DB_PROPERTY('File');

SELECT I_AFASTAMENTOS, COUNT(*) AS total,
       SUM(CASE WHEN DATA_REAL <= '2026-11-23'
                 AND (DATA_FIM IS NULL OR DATA_FIM >= '2026-11-23')
                THEN 1 ELSE 0 END) AS vigentes
FROM bethadba.FOAFASTAMENTOS GROUP BY I_AFASTAMENTOS;

SELECT I_AFASTAMENTOS, DESCRICAO, COMPANY_ID
FROM bethadba.FOAFASTAMENTOS_TIPOS;

SELECT COUNT(*) FROM bethadba.foempregados; -- 275
SELECT COUNT(*) FROM bethadba.forescisoes; -- 134
SELECT COUNT(*) FROM bethadba.forescisoes WHERE demissao <= CURRENT DATE; -- 134
SELECT COUNT(*) FROM bethadba.foempregados e WHERE EXISTS
 (SELECT 1 FROM bethadba.forescisoes r
  WHERE r.codi_emp=e.codi_emp AND r.i_empregados=e.i_empregados); -- 134
SELECT COUNT(*) FROM bethadba.foempregados WHERE DATA_REINTEGRACAO IS NOT NULL; -- 0
SELECT COUNT(*) FROM bethadba.FOAFASTAMENTOS; -- 828
SELECT COUNT(*) FROM bethadba.foempregados e WHERE EXISTS
 (SELECT 1 FROM bethadba.FOAFASTAMENTOS a
  WHERE a.codi_emp=e.codi_emp AND a.i_empregados=e.i_empregados); -- 275

SELECT vigentes, COUNT(*) AS empregados
FROM (SELECT e.codi_emp, e.i_empregados,
      (SELECT COUNT(*) FROM bethadba.FOAFASTAMENTOS a
       WHERE a.codi_emp=e.codi_emp AND a.i_empregados=e.i_empregados
         AND a.DATA_REAL <= '2026-11-23'
         AND (a.DATA_FIM IS NULL OR a.DATA_FIM >= '2026-11-23')) AS vigentes
      FROM bethadba.foempregados e) v
GROUP BY vigentes; -- 1:275; nenhum vínculo com 0 ou >1
```

As descrições foram fornecidas pelo operador. Não se presume JOIN do catálogo
apenas pelo código, pois COMPANY_ID e suas cardinalidades não foram homologados.

## Implementação e compatibilidade

`list_employees(reference_date=date(...))` acrescenta contagem e código de
situações vigentes por subconsultas correlacionadas. As duas fronteiras são
inclusivas: `DATA_REAL <= referência AND (DATA_FIM IS NULL OR DATA_FIM >= referência)`.
O COUNT impede aceitar ambiguidades mesmo quando os códigos repetidos são iguais.
O MIN somente é interpretado quando COUNT=1. Nenhum JOIN 1:N é acrescentado.

`classify_state()` distingue trabalhando (1), desligado (8), férias (9) e
afastado (5,6,7,18,32,59). Código ausente, desconhecido, tipo inesperado ou
contagem diferente de 1 resultam em desconhecida. Trata-se de interpretação
provisória das evidências locais, ainda pendente de confronto funcional.

`extract_snapshot(reference_date=...)` opta explicitamente pela nova consulta
e classificação; sem esse argumento preserva o contrato anterior e a injeção
de classificador. Data junto com classificador externo é rejeitada antes de SQL.
Para usar sob SNAPSHOT, o chamador pode fornecer a `extract_consistently` uma
função que invoque `extract_snapshot` com a data aprovada. Isso não ativa sender.

O JSON v1 permanece inalterado: trabalhando vira ativo, desligado permanece
desligado e afastado permanece afastado. Férias são distintas no classificador,
mas projetadas conservadoramente como desconhecida no JSON v1. Não se introduz
novo estado nem se amplia silenciosamente a elegibilidade A1. A inclusão de
férias em ASOs exige decisão funcional e autorização de contrato próprias.
A data da avaliação não é persistida como novo campo; deve acompanhar a evidência
da execução. `generated_at` continua sendo o instante de geração, não a data de referência.

## Limitações e próximos aceites

- Confrontar códigos, rescisões, reintegrações, férias e afastamentos com relatórios
  oficiais e responsável funcional; não deduzir situação apenas de datas de rescisão.
- Confirmar tipos nativos de COUNT/código, limites de datas, COMPANY_ID e escopo
  de empresas. Não aceitar novas combinações por conveniência.
- Validar a nova consulta e plano de execução em sessão autorizada: nenhum ensaio
  conectado foi executado nesta etapa. Custos das subconsultas dependem dos índices.
- Validar privilégio de leitura sobre FOAFASTAMENTOS e consistência SNAPSHOT.
- A ausência de reintegração nesta amostra não homologa cenários de reintegração.
- Reutilizar estas evidências só com ambiente, versão, objetos e referência
  identificados; alterações ou divergências requerem nova autorização e revisão.

Parecer: documentação e implementação offline disponíveis para revisão;
homologação funcional definitiva e uso operacional permanecem NO-GO.

## MVP-03B.4 — Resultado agregado informado pelo operador

Em 23/11/2026, o operador informou ter executado manualmente, no Interactive
SQL da cópia local autorizada SQL Anywhere 17 (`IBD_M32_LAB / contabil_atual`),
as três consultas do roteiro `mvp-03b4-validacao-agregada.sql`. Estes resultados
são evidências fornecidas pelo operador; não foram executados nem reproduzidos
pelo agente.

| Consulta | Resultado informado | Avaliação técnica agregada |
|---|---|---|
| 1 — Classificação, referência fixa 2026-11-23 | total=275; trabalhando=140; desligados=134; afastados=1; licença-maternidade=1; férias=0; sem vigência=0; múltiplas=0; código desconhecido=0 | PASS: coincide com os agregados esperados do roteiro |
| 2 — Cardinalidade | empregados=275; vínculos duplicados=0; sem correspondência=0; múltiplas correspondências=0 | PASS: nenhuma duplicidade ou perda foi reportada nessa verificação |
| 3 — COMPANY_ID | vínculos com histórico=275; COMPANY_ID ambíguo=0 | PASS somente para ausência de variantes no agregado consultado; não determina a semântica nem a chave de tenant |

**Status MVP-03B.4: PASS na homologação técnica agregada informada.** O resultado
confirma a correspondência dos agregados observados com as expectativas técnicas
para essa cópia, data e escopo. Não é validação independente do agente nem
homologação funcional definitiva.

Continuam pendentes: confirmar o relacionamento completo e a função de
`COMPANY_ID`; confrontar a classificação e os códigos com relatórios oficiais
do Domínio e com o responsável funcional; validar o escopo de empresas e a
semântica em outros períodos. A consulta não comprova produção, privilégios,
SNAPSHOT ou comportamento em condições concorrentes. O roteiro SQL permanece
inalterado como referência reexecutável.
