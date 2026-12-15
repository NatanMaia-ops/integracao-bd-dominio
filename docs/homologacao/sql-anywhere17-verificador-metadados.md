# Verificador de metadados SQL Anywhere 17

O script `scripts/verify_sqlanywhere17_metadata.py` prepara a comparação das
seis tabelas do MVP com as colunas usadas nas consultas atuais. Ele não consulta
linhas de negócio. A saída é limitada a nomes fixos esperados, tipos reconhecidos,
nulidade e resultados de comparação de PKs e relacionamentos candidatos. Os
demais identificadores e valores informados não são impressos nem persistidos.

## Antes de autorizar uma execução conectada

- Obter autorização específica para o ambiente, objetos e acesso a metadados;
  confirmar que o perfil possui somente os privilégios necessários. O nome de
  uma função e o uso de rollback não provam acesso exclusivamente de leitura.
- Aprovar independentemente driver SQL Anywhere 17 64 bits, Python/pyodbc,
  destino, identidade do servidor, banco e arquivo, certificado de servidor e
  âncora TLS. A âncora deve ser um arquivo local protegido contra substituição;
  seu SHA-256 deve ser aprovado por canal independente. O script confere hash e
  rejeita redirecionamentos observáveis, mas não comprova ACLs ou elimina uma
  possível substituição concorrente após a leitura do certificado.
- Confirmar suporte do servidor ao TLS configurado e a semântica das propriedades
  de identidade e criptografia. Divergência bloqueia a consulta de metadados.
- Validar um prazo operacional de execução. O verificador solicita limite de
  login, TCP e instrução e limita cada conjunto a 512 linhas; sua eficácia depende
  do driver. O supervisor Windows usa Job Object para encerrar o worker e seus
  descendentes, sem depender da cooperação do driver. Não utilizar `cursor.timeout`.
- Validar previamente o Python, o ambiente e ambos os scripts protegidos contra
  alterações. O worker é criado suspenso; sua única thread inicial é retomada
  somente após associação ao Job. Se a criação, associação ou retomada falhar,
  nenhuma entrada é enviada e o processo é encerrado. Testar também restrições
  de Job Objects já impostas pelo ambiente. O supervisor é específico de Windows.
- Revisar a saída antes de compartilhá-la e armazená-la apenas em local autorizado.
  A execução não produz nem necessita consultar empregados, ASOs ou férias.

## Execução futura, somente após autorização

Em terminal interativo, a partir da raiz do projeto:

```powershell
.\.venv\Scripts\python.exe scripts\supervise_sqlanywhere17_metadata.py --execucao-autorizada --timeout 120
```

Antes de solicitar os valores, o supervisor exige stdin e stdout de console
Windows e impede o fallback inseguro de `getpass`. Os valores de destino, arquivo
do banco, âncora, hash, nome do certificado e autenticação são solicitados com entrada oculta; são enviados
somente por pipe anônimo ao worker, sem arquivos, variáveis de ambiente ou
argumentos. O verificador usa `UID` e `PWD` separados no `pyodbc.connect`. Não
coloque credenciais no histórico do terminal, em arquivos ou no repositório.
Sem a opção explícita não há conexão. A opção registra intenção operacional,
mas não substitui a autorização do responsável nem o pré-voo acima.

O prazo configurável vai de 1 a 600 segundos e começa antes da criação do worker,
após a coleta interativa. A criação do processo e chamadas do próprio Windows não
são preemptíveis pelo cronômetro Python; a terminação e confirmação de limpeza
podem acrescentar até alguns segundos. O supervisor nunca trata resultado parcial,
timeout, cancelamento, auxiliares ainda ativos ou limpeza não confirmada como
aprovação. Se a limpeza não for comprovada, interromper e verificar manualmente
os processos sob responsabilidade do operador; não encerrar processos por nome.
Somente JSON compatível com a lista fixa de campos e códigos é reproduzido; stderr
é descartado. Cada fluxo é limitado durante a leitura; excesso interrompe o Job
e resulta em estado inconclusivo. O runtime, o worker e o driver devem ser confiáveis.

## Interpretação

- `CONFIRMADO`: o metadado retornado coincide com a expectativa declarada.
- `DIVERGENTE`: tipo reconhecido ou PK observada difere do contrato candidato.
- `INCONCLUSIVO`: tabela ou coluna não observada, metadados indisponíveis,
  limite excedido, tipo desconhecido, nulidade desconhecida, chave candidata não
  definida ou relacionamento não confirmado. Falta de FK declarada não prova que
  uma relação de negócio inexiste; falta de coluna observada pode refletir ACLs.

As PKs de empregado, filial, ASO e férias são **candidatas do código**, não
conclusões sobre o banco. A PK de afastamentos não foi definida como expectativa;
por isso o resultado global pode permanecer inconclusivo mesmo com outras
verificações aprovadas. Os códigos de saída são 0 para todas as verificações
confirmadas, 1 se houver divergência e 2 se houver ponto inconclusivo ou falha.
O sucesso de metadados não comprova cardinalidade, semântica de códigos, qualidade
de dados, segurança efetiva ou homologação funcional. Essas verificações exigem
autorizações e critérios separados.

## Testes sem conexão

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$base = Join-Path $env:TEMP ('ibd-metadata-' + [guid]::NewGuid().ToString('N'))
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider --basetemp $base tests/test_verify_sqlanywhere17_metadata.py -q
.\.venv\Scripts\python.exe -m pytest -p no:cacheprovider --basetemp ($base + '-supervisor') tests/test_supervise_sqlanywhere17_metadata.py -q
```

Os testes usam exclusivamente conexões e metadados simulados; os testes do Job
iniciam apenas processos Python sintéticos descartáveis, sem conexão. Não aplicar
a configuração do teste como configuração de ambiente real.
