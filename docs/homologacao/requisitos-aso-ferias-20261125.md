# Requisitos funcionais — ASO e férias

Registro das respostas do Departamento Pessoal de 25/11/2026, conforme informado pelo solicitante. São decisões funcionais relatadas; não constituem validação do banco Domínio, nem homologação operacional ou aceite já realizado. O aceite funcional será conjunto. Este documento não autoriza conexão ao banco ou mudanças no contrato existente.

## Requisitos e situação atual

| Tema | Requisito confirmado | Situação na cópia local e trabalho necessário |
|---|---|---|
| Universo | Somente empresas selecionadas pelo escritório; excluir MEI e empresas sem colaboradores admitidos; filtrar filial/estabelecimento. | Consultas aceitam empresa e filial, mas a seleção operacional, a identificação de MEI e o conceito de admitido dependem de dados e critérios a homologar. Não presumir que filtros da consulta garantem autorização no painel. |
| ASO — vínculo | Incluir trabalhando, todos os afastamentos temporários e férias. Desligados somente em consulta histórica separada; situações indeterminadas em seção separada. | `report_rules.py` aceita ativo e afastado; `employee_status.py` projeta férias como desconhecida no JSON v1. A inclusão exige mudança explícita e compatível, sem converter desconhecidos em ativos. Seção histórica e seção de indeterminados exigem desenho e testes. Os códigos de afastamento devem ser confrontados com a origem. |
| ASO — prazo | Sem data: “Sem data — revisar”; separar vencido, vence hoje e próximo; alerta até 30 dias. | A janela de 30 dias existe, mas hoje está incluído em “próximo” e a indicação de ausência difere. Preservar também a identificação dos registros posteriores à janela. |
| Férias — vínculo | Incluir vínculos ativos, inclusive afastados e em férias. | A seleção atual de períodos não filtra por vínculo. Identificar vínculo de forma confiável; não decidir implicitamente o tratamento de desligados ou indeterminados. |
| Férias — prazos | Apresentar os dois referenciais em colunas ou filtros separados; alerta até 40 dias para o prazo aplicável; datas indispensáveis ausentes: “Sem data — revisar”. | Existe classificação por um prazo com janela de 40 dias. Nomes, origem, cálculo e aplicabilidade dos dois referenciais não foram informados: manter distintos e pendentes de especificação, sem inventar fórmulas. |
| Férias — saldo | Mostrar dias gozados e restantes por período aquisitivo; representar coletivas e fracionadas. | A consulta preserva direito, gozados e abono; a interface mostra valores de origem. Composição do saldo, eventos e tratamento de coletivas/fracionadas precisam de validação funcional e de disponibilidade na origem. Não inventar cálculo. |
| Atualização | Diária; na falha, manter últimos dados disponíveis e mostrar aviso e horário do último sucesso. | Snapshot/SQLite e metadados de geração e importação existentes são pontos de partida. A recência atual usa janela de dois dias; geração, importação e sucesso de atualização não são necessariamente o mesmo evento. Agendamento, falhas e horário de sucesso precisam de implementação e prova integrada. |

### Decisões pendentes

1. Quais períodos aquisitivos entram no relatório principal, incluindo os quitados.
2. Tratamento dos períodos de férias de empregados desligados.
3. Disponibilidade de totais agregados equivalentes para confronto com o Domínio e relatórios oficiais.
4. Regras completas de quitação, coletivas, fracionamento e apuração do saldo, inclusive abono.
5. Definição, fonte e aplicabilidade de cada um dos dois referenciais de prazo; data-base e apresentação dos casos sem prazo confiável.
6. Critério verificável para MEI, empresa sem colaboradores admitidos, seleção do escritório e situação indeterminada; responsável por manter a seleção e alcance por usuário.

Até a decisão, dados indeterminados não devem ser promovidos silenciosamente a situação ativa; casos sem informação confiável devem permanecer identificados para revisão. Este registro não altera a regra A1 nem o formato JSON v1.

## Mapeamento e reaproveitamento

- Dados: [`employees.py`](../../src/integracao_bd_dominio/employees.py), [`aso.py`](../../src/integracao_bd_dominio/aso.py) e [`vacations.py`](../../src/integracao_bd_dominio/vacations.py) contêm consultas existentes; a consulta de ASO retorna registros de atestados e não representa, por si só, empregados sem ASO. A disponibilidade e a semântica das fontes ainda dependem de homologação.
- Extração e persistência: [`extractor.py`](../../src/integracao_bd_dominio/extractor.py), [`snapshots.py`](../../src/integracao_bd_dominio/snapshots.py), [`database.py`](../../src/integracao_bd_dominio/database.py) e [`stored_data.py`](../../src/integracao_bd_dominio/stored_data.py). O contrato JSON v1 valida campos e situações explicitamente; qualquer extensão requer decisão de versão, compatibilidade e migração deliberadas.
- Regras: [`employee_status.py`](../../src/integracao_bd_dominio/employee_status.py), [`report_rules.py`](../../src/integracao_bd_dominio/report_rules.py) e [`aso_types.py`](../../src/integracao_bd_dominio/aso_types.py). Códigos funcionais locais são provisórios e não comprovam interpretação completa de afastamentos no Domínio.
- Apresentação: [`web.py`](../../src/integracao_bd_dominio/web.py), modelos HTML de ASO/férias e [`pdf_reports.py`](../../src/integracao_bd_dominio/pdf_reports.py) fornecem rotas e PDFs reaproveitáveis. As rotas de PDF usam os mesmos seletores das páginas; manter equivalência de escopo e filtros.
- Recência e procedência: [`provenance.py`](../../src/integracao_bd_dominio/provenance.py) e `stored_data.py`; verificar separadamente último sucesso e erro da tentativa mais recente.
- Referência anterior: [confronto funcional MVP-03B.5](mvp-03b5-confronto-funcional.md); suas perguntas agora parcialmente respondidas devem ser lidas junto com este registro, sem apagar o histórico.

## Modelo intermediário proposto

Modelo conceitual, não esquema físico nem afirmação sobre tabelas do Domínio:

- **Empresa e estabelecimento:** identificadores estáveis de origem, nome, seleção autorizada, classificação MEI e evidência do critério de colaboradores admitidos; representar desconhecido sem assumir exclusão automática como fato.
- **Vínculo:** identidade composta pela empresa e identificador do empregado; estabelecimento, situação normalizada (`trabalhando`, `afastamento_temporário`, `férias`, `desligado`, `indeterminada`), código original e referência de vigência. Não converter código não homologado em estado conhecido.
- **ASO:** identidade do vínculo e do registro, tipo, data e vencimento opcional; classificação calculada por data-base: vencido, hoje, 1–30 dias, posterior ou sem data. Consulta histórica e indeterminados permanecem separadas do universo operacional.
- **Período de férias:** identidade do vínculo e do período, início/fim, dois referenciais de prazo separados e opcionais, valores informados de direito/gozados/abono e saldo somente quando sua regra estiver validada; eventos ou parcelas para representar fracionamento/coletivas sem presumir sua origem ou cálculo.
- **Atualização:** identificador e versão do snapshot, geração, última importação bem-sucedida, último sucesso de atualização e estado da última tentativa, cada qual com significado e fuso explícitos. Valores desconhecidos permanecem desconhecidos.

As identidades, a preservação do JSON v1 e eventual expansão do SQLite devem ser desenhadas e testadas antes de implantação; este modelo não promete compatibilidade automática com consumidores atuais.

## Sequência mínima proposta

1. Fechar com o DP as pendências funcionais e a definição dos dois prazos; registrar escopo e critérios de aceite conjunto.
2. Definir contrato de dados e compatibilidade JSON/SQLite, inclusive situação férias e representação dos estabelecimentos, sem acesso real nesta fase.
3. Implementar e testar regras puras de universo, elegibilidade e faixas; tratar estados desconhecidos separadamente.
4. Adaptar painel e os dois PDFs aos mesmos seletores e filtros; implementar saldo apenas após decisão sobre sua regra.
5. Implementar a indicação de atualização e retenção do último conjunto íntegro, com testes de falha; planejar agendamento somente com autorização própria.
6. Homologar separadamente o mapeamento da origem e confrontar resultados sintéticos e, mediante autorização específica, agregados oficiais e aceite conjunto.

## Testes unitários sintéticos propostos

- Empresas selecionadas/não selecionadas, MEI, sem admitidos, classificação ausente e isolamento entre empresas e filiais com identificadores repetidos.
- ASO por vínculo trabalhando, afastado, férias, desligado e indeterminado; impedir inclusão silenciosa de códigos desconhecidos. Exercitar ausência de ASO sem presumir a política não decidida.
- ASO com vencimento ontem, hoje, em 1, 30 e 31 dias e nulo; garantir faixas distintas e mesma seleção no PDF.
- Férias por vínculo, datas ausentes, prazo em 40 e 41 dias e vencido; dois referenciais independentes, sem determinar cálculo não aprovado. Testar períodos, saldos e parcelas somente com regras explicitamente aprovadas.
- Snapshot válido, campo ou estado adicional, compatibilidade de versão, vínculo órfão e isolamento entre empresas; manter regressões existentes de A1/A2 até decisão explícita de mudança.
- Falha da atualização após sucesso, preservação transacional do último snapshot, horário correto de sucesso e aviso; primeira falha sem dados anteriores e relógio inconsistente.
- Autenticação e autorização, filtros, HTML e PDFs com mesmos dados sintéticos e sem vazamento entre empresas.

São propostas de teste, não resultados executados nesta etapa.

## Homologação da origem e bloqueadores

Antes de uso real, confirmar com responsável autorizado: identidade e relacionamentos de empresa/filial/empregado; universo selecionado e detecção de MEI/admitidos; vigência e códigos de situação, inclusive todos os afastamentos e férias; completude e histórico de ASO; disponibilidade dos dois prazos, períodos, parcelas e saldo; semântica e qualidade das datas; e comparação com relatórios oficiais na mesma data-base e escopo. A existência de agregados comparáveis ainda é pendente; se indisponíveis, o confronto fica inconclusivo até outra evidência aprovada. Confirmar também privilégios e operação diária sob autorização própria. O aceite funcional é conjunto e não decorre de testes sintéticos.
