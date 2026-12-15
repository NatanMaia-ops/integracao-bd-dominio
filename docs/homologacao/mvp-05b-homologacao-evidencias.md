# MVP-05B — Evidências da homologação offline do wheel

Marco documental MVP-05B.13G.9, registrado em 24/11/2026.
**PASS para homologação offline; NO-GO para implantação em produção.**

## Natureza da evidência e escopo

O operador executou builds e homologações; o agente não os repetiu no encerramento.
No registro original MVP-05B.13G.9, o agente leu os arquivos locais preservados e recalculou os hashes
abaixo. Logs e inspeções são evidências de uma execução anterior, não uma nova
consulta ao daemon. As confirmações do operador são distinguidas das verificações
locais nas seções seguintes. O
[runbook](mvp-05b-build-offline-runbook.md) descreve os controles de reprodução.

| Etapa | Escopo e resultado registrado |
| --- | --- |
| 13G.4 | Preparação Windows Sandbox, correções de preparação/recuperação e validadores. Alternativa não usada no resultado final. |
| 13G.5 | Backend Linux oficial e integridade do artefato; build offline Linux posteriormente confirmado pelo operador. |
| 13G.6 | Correção dos diretórios ZIP; validação dos 38 arquivos contra manifesto e metadados/RECORD; 32 casos sintéticos declarados no relatório anterior, não repetidos aqui. |
| 13G.7 | Instalação sem dependências externas, cinco módulos importados e 11 testes PASS, confirmados em logs locais. |
| 13G.8 | Instalação do recorte de dependências, ASGI, autenticação, filtros, SQLite sintético e PDFs: 271 PASS, confirmado em resultado, log e inspeção final. |

## Identificação criptográfica congelada

| Artefato | SHA-256 ou identidade |
| --- | --- |
| Wheel `integracao_bd_dominio-0.1.0-py3-none-any.whl` (118.722 bytes) | `E870DB5C030073436A67FAB5B649E9A8A39A3F28600D5571F70BB1CA6C4C71ED` |
| Imagem Python 3.12.14, Linux AMD64 | `python@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e` |
| Backend `uv_build-0.12.10-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl` | `AAF1AF03B94E56DD40A343280CF80AAB4B7FA3135FD7EDC3553F75746D6CA86C` |
| [Manifesto das fontes](mvp-05b13g1-source-manifest.json), 43 arquivos | `22AA42E9D3D73D2CFB31C1F4688FAFE255C14740446B22B8ED81D59B33F0B01A` |
| Inventário final das 28 dependências | `33CAE7CA2AC86B4828B6B997015F9CA72BC995CC2C67B0E287CEB5BE566CD897` |
| `DejaVuSans.ttf`, 2.37, 757.076 bytes | `7DA195A74C55BEF988D0D48F9508BD5D849425C1770DBA5D7BFC6CE9ED848954` |
| ZIP oficial `dejavu-sans-ttf-2.37.zip`, 417.746 bytes | `5C6E497A2F36552CB5FFB112C413A6AF39C0F3C47653662B90B4FA6499822FD7` |
| Licença da fonte preservada | `7A083B136E64D064794C3419751E5C7DD10D2F64C108FE5BA161EAE5E5958A93` |
| [Executor limitado](../../scripts/mvp05b13g7-functional.ps1) | `8D2C040265F8F3562510E8EDBBD21A116A271CF116BAF8510EEBA9FEDD542166` |
| [Executor integrado estabilizado](../../scripts/mvp05b13g8-integrated.ps1) | `A73717C9E34344F93BAD0D80843028B722C3821BD6CE5D067A403D2533C4BD44` |

Wheel, backend Linux, manifesto de fontes, inventário de dependências, fonte e
scripts foram relidos para cálculo dos hashes neste encerramento. O hash do ZIP
e da licença consta no inventário previamente verificado. O snapshot identifica
uma árvore com alterações locais na branch `fix/aud09-sap-odbc-attribute`, HEAD
`cd0483765d98dc5084e44622d448760d98b082fa`; esse HEAD sozinho não identifica os
bytes do wheel. O manifesto preserva status por arquivo e não aprova a release.

## Dependências e recursos

O bundle foi conferido na 13G.8.1 contra `uv.lock` e metadados oficiais do PyPI:
versão, nome, plataforma CPython 3.12/Linux AMD64, SHA-256, RECORD e fechamento das
dependências aplicáveis. Inclui wheels universais e wheels nativos compatíveis
com glibc. O lock não é uma autorização automática de procedência.

| Pacote | Versão | SHA-256 do wheel Linux/universal selecionado |
| --- | --- | --- |
| annotated-doc | 0.0.6 | `361CA0950CC7082F53FA69E9328409F40A62C61E57E0A47E1825A08078A58A53` |
| annotated-types | 0.8.0 | `F072F4D804EA359E4EAF198B1AF7A8B0943881A87F31BB764F8BF219BB9419E0` |
| anyio | 4.16.0 | `C66AE634E0B8228396B801741BEB3294326D4B6102F7BBA4041C0DFB58C29026` |
| certifi | 2026.10.23 | `E9B54DE76E530BB6CF0CCD036787103ACB58FD42BA930EA8BF948DDBAA2F61D1` |
| charset-normalizer | 3.5.2 | `3D31298449090AB8D47B7B1B2A555FF73CAC7ED438A08B7AC160980C7EBED649` |
| fastapi | 0.162.6 | `DF12575573C26A49083F690C43496B6DAFA483DCA72CA66DE4B50D1DB5940787` |
| h11 | 0.16.0 | `63CF8BBE7522DE3BF65932FDA1D9C2772064FFB3DAE62D55932DA54B31CB6C86` |
| httpcore | 1.0.9 | `2D400746A40668FC9DEC9810239072B40B4484B640A8C38FD654A024C7A1BF55` |
| httpx | 0.28.1 | `D909FCCCC110F8C7FAF814CA82A9A4D816BC5A6DBFEA25D6591D6985B8BA59AD` |
| idna | 3.20 | `AB7AE7122974553370F0BDB919E1A960B2CD1BC1EF0276416D896DB81C14582C` |
| iniconfig | 2.3.1 | `9121E2C1FDB355232495BE3194C8DFE87CCC2D5DEE45947B78E68F499790D7A7` |
| itsdangerous | 2.2.0 | `C6242FC49E35958C8B15141343AA660DB5FC54D4F13A1DB01A3F5891B98700EF` |
| jinja2 | 3.1.6 | `85ECE4451F492D0C13C5DD7C13A64681A86AFAE63A5F347908DAF103CE6D2F67` |
| markupsafe | 3.0.4 | `8E124F974786F831D6043728E38296969D3579DB8896FE004682F5758E613581` |
| opentelemetry-api | 1.45.2 | `2CBD737377E710EE740D261C94E93FA0F08E6D037C18F17513CC0A2D94479A34` |
| packaging | 26.3 | `D7193F7C8E4E93F444FDE0262BF90AF30E16FA0AD0AD44CB553C87339B23CD1C` |
| pillow | 13.0.0 | `42D63BE3AF4F9B951B199B0A9D23365D37AB14687E6D77B74940432C8515C4CA` |
| pluggy | 1.7.0 | `7DD7B0D8832BA3CB632C306926DED123429211B83641B35DC5C41AD2D34F9BEC` |
| pydantic | 2.14.3 | `3F7B347782AB7E4CF4C798496AE3A82787D9F21EC12676A9C564355EEEF8DAA8` |
| pydantic-core | 2.50.4 | `C81D98E27D9D9261909DCCCAB1BA5D6EA1C98B0BB9470E368604614FD1D36DDD` |
| pygments | 2.21.0 | `2363C69B61C4A97C838DA3B130DCD6468F4848992B21A82F2A63EC34377137D9` |
| pypdf | 7.1.0 | `47CCA6B24BDCF4C4D65B5F7B8B972535C61710A061261E737688777CFD9A7BFB` |
| pytest | 9.2.0 | `07ACDCF88EC174F907DC01AF70BF52D49B014BBAB03FAEEADE31C96B18C2E588` |
| python-multipart | 0.0.33 | `8F16C07B36ADD9DA6B2EE87D3EFCAF0A45A6DE9C3D0A5DD94E9CCF7675A7BC45` |
| reportlab | 5.1.0 | `59FDBAEC5EFE437095AD1D7292EC9A271C8CA2D3EC75E889C6E61400929B90DF` |
| starlette | 1.10.0 | `478C0AB3B4CED6E82719849C118FA406F0278A3499C1A898CD15CD31BDC38CE4` |
| typing-extensions | 4.16.0 | `481CAA481374E813C1B176ADA14E97F1F67A4539CE9CFEB3F350D78D6370C2E8` |
| typing-inspection | 0.4.5 | `BC210535442B39E1BF2805E0C7A17DFD6A4ACE760C84C7F7D16245D23A6B1C39` |

O recorte não instala pyodbc nem Uvicorn e não faz build: `uv_build` não é uma
dependência da execução do wheel. O projeto declara dependências operacionais
além deste recorte; não se afirma que uma verificação global `pip check` passou.

A fonte foi obtida da [release oficial DejaVu 2.37](https://github.com/dejavu-fonts/dejavu-fonts/releases/tag/version_2_37),
com referência de hash na [página oficial de downloads](https://dejavu-fonts.github.io/Download.html).
O bundle preserva a licença Bitstream Vera e os avisos relativos a Arev e às
alterações DejaVu. A fonte não foi modificada. Sua estrutura, checksum e glifos
portugueses foram inspecionados na preparação; os testes PDF finais passaram.

## Homologação funcional limitada — 13G.7

Contêiner final identificado pelos logs locais:
`ibd-g7-functional-f3aacfe5b8e8412c82f960dd4a8d7da5`.

Base histórica local:
`C:\Users\natan\AppData\Local\Temp\ibd-g7-functional-f3aacfe5b8e8412c82f960dd4a8d7da5`.

Verificação por leitura: `execution.stdout.log` confirma instalação,
`PASS_WITHOUT_RUNTIME_DEPENDENCIES`, importações PASS e
`PASS_LIMITED_NOT_PRODUCTION_APPROVAL`; `execution.stderr.log` confirma 11 testes
e `OK`; `inspect-final.json` confirma `exited`, ExitCode 0, OOMKilled false.
Módulos: `employee_status`, `report_rules`, `aso_types`, `limits`, `provenance`.

| Arquivo na base histórica | SHA-256 observado |
| --- | --- |
| `execution.stdout.log` | `70F9B8AEDE5C3A43BC9BA6018792306AAAF02E1DAD76251A0528C50E8B395FA8` |
| `execution.stderr.log` | `76FEB6C2F0C2E75C610F0B6FB448A42F136269913067EC4A558015F25F96CC36` |
| `inspect-final.json` | `0AB67095E13F43E39A92F5BE932428D38495DA88B49A85FA81D302EC2B8AB23F` |

Não há `result.json` recuperado nessa base: `collection-error.txt` registra a
falha de coleta. Isso não foi apagado nem convertido em sucesso da coleta.
O resultado funcional é sustentado conjuntamente pelos logs e pela inspeção.

## Homologação integrada — 13G.8

Contêiner: `ibd-g8-integrated-7aa63acedfd547afbcc35c3b3e716c06`.
ID: `a62787da5882137f04d01f4d5908c65875a00081736f937814c46a5914c914d6`.

Base histórica local:
`C:\Users\natan\AppData\Local\Temp\ibd-g8-integrated-7aa63acedfd547afbcc35c3b3e716c06`.

Resultados efetivamente conferidos em `result.json`, marcador de `execution.log`
e inspeção final:

- Instalação: `PASS_SUBSET_DEPENDENCIES`.
- Coletados/aprovados: **271/271**; falhas 0, erros 0, skips 0.
- pytest ExitCode 0; log: `271 passed, 1 warning in 7.80s`.
- Resultado: `PASS_OFFLINE_NOT_PRODUCTION`.
- Contêiner `exited`, ExitCode 0, OOMKilled false, RestartCount 0.
- Início UTC: `2026-11-24T19:15:13.328651623Z`.
- Fim UTC: `2026-11-24T19:15:30.359604189Z`.

Inspeção preservada confirma usuário `1000:1000`, rede `none`, filesystem RO,
Privileged false, CapDrop ALL, `no-new-privileges:true`, memória 512 MiB sem swap
adicional, CPU 1 e 64 PIDs. Tmpfs:
`/work:rw,exec,nosuid,nodev,size=256m,uid=1000,gid=1000,mode=0700`.
Os sete bind mounts têm RW=false: `/tests`, `/wheels`, wheel em `/artifact`,
inventário e requirements em `/pins`, `/probe/runner.py` e fonte em
`/usr/share/fonts/truetype/dejavu`. Não se montou o checkout inteiro.

| Arquivo na base histórica | SHA-256 observado |
| --- | --- |
| `execution.log` | `C7080804DD95B86F7EC4C7958C9B57CA005DBC6A5CF2E89B5AF15DD59298B154` |
| `inspect-created.json` | `00D159ADE7F653303F785B48357B1C61F00C59D6BE714F2F17AC2631A361F68D` |
| `inspect-final.json` | `F22CFBF55AB799CCBADDC0A5E5EEE8E07269AEB6F13A7CBD663AF2824F1D46E0` |
| `requirements.txt` | `F9F87D2E84198E14ECE7C908FF51E14FACF2C0FB7C4A43A905E37D8694AC88AD` |
| `result.json` | `5CF6D776CB2855D3D2D05FC5D3116473F713931DA76735739D94210E63BB6F6B` |
| `runner.py` | `808C3BA4380C85CFAAC56D82B0BF51EDC23E6A503BAA5F14CBF8D88378FDD00A` |

## Fluxos cobertos e falhas históricas

Os cinco testes originais foram copiados byte a byte para a rodada, sem ajuste
de expectativas: [web](../../tests/test_web.py),
[filtros](../../tests/test_web_filters.py), [PDF](../../tests/test_pdf.py),
[elegibilidade ASO](../../tests/test_aso_eligibility.py) e
[tipos ASO](../../tests/test_aso_types.py).

O conjunto cobre configuração obrigatória, login/logout, CSRF, senha inválida,
proteção de páginas/PDFs, dashboard, recursos estáticos, filtros individuais e
combinados, parâmetros inválidos, elegibilidade A1 e identidade tipada A2.
Confere PDFs contra seleções HTML, caracteres especiais e resultados vazios.
O caso persistente usa snapshot e SQLite temporários exclusivamente sintéticos,
incluindo dados desatualizados. O transporte HTTP é ASGI interno; não houve
Uvicorn ou porta publicada. Isso não equivale a um teste de navegador ou de rede.

As tentativas anteriores permanecem evidência de falha, não foram reclassificadas:

- `ibd-g7-functional-2a8c5cd31b174b72a799447adc835ab5`: falha de expectativa
  Unicode em um teste ASO; corrigida na geração/codificação do executor.
- `ibd-g8-integrated-948eac3ad9bc4b2faf66d7c9968d16e2`: pin de inventário em caixa
  hexadecimal diferente; sem instalação. A comparação passou a normalizar caixa
  após validar o formato, sem aceitar outro hash.
- `ibd-g8-integrated-ce798e331ee3495996bb134f489adb9c`: 167 PASS, uma falha e 103
  erros pela recusa de URI SQLite sintético; o marcador pytest também estava
  concatenado ao progresso. Ambos corrigidos no executor, preservando os testes.

Outros problemas e ressalvas estão no
[diagnóstico do runbook](mvp-05b-build-offline-runbook.md#codificação-diagnóstico-e-interrupção).
Há um aviso não fatal no resultado final: Starlette deprecia seu caminho atual de
uso de HTTPX e recomenda `httpx2`. Este marco não altera as versões fixadas.

## Custódia durável — atualização MVP-05B.13G.11

Conforme resultados finais fornecidos pelo operador em 24/11/2026, as evidências
aprovadas estão preservadas em
`C:\ProgramData\IBD\homologacao\mvp-05b\custody-20261124-final`.

| Item | Resultado informado pelo operador |
| --- | --- |
| Manifesto | `custody-manifest.json` |
| SHA-256 do manifesto | `0C420A9CC0277DF5C5DCAA424D848AB99E964EDC4C6FDFA2709095E0FB757D2E` |
| Pin | `custody-manifest.sha256` |
| Integridade do manifesto | `ManifestoIntegro: True` |
| Correspondência do pin | `PinConfere: True` |
| Contagem total | `TotalArquivos: 56` |
| Evidências | 53 arquivos de evidências |
| Controle | Três arquivos de controle, separados das 53 evidências |
| Permissões da raiz | SYSTEM e Administradores: controle total; `NATANZINHO\natan`: leitura e execução |
| Herança na raiz | Sem permissões herdadas |
| Origens | Preservadas |

Esta confirmação de custódia abrange a conferência do manifesto, do pin e da
contagem, conforme relato do operador. Não representa uma nova verificação
independente dos hashes individuais nesta tarefa. Os hashes individuais
registrados nas seções anteriores conservam a natureza e a data da evidência
original. Nenhum arquivo da custódia foi acessado ou alterado nesta atualização.
As cópias documentais já custodiadas preservam o marco anterior; as revisões
MVP-05B.13G.11 no repositório não substituem essas cópias.

## Caminhos históricos, lacunas e limites

As bases Windows acima são referências locais históricas, não links portáveis
ou garantia de retenção para outros desenvolvedores. Não foram copiados logs,
ambientes ou arquivos temporários integralmente para o repositório.

Outros locais históricos relidos para os hashes dos artefatos:

- Wheel: `C:\Users\natan\AppData\Local\Temp\ibd-wheel-08692030252b4ec99ab4b0f427bf053b`.
- Backend: `C:\Users\natan\AppData\Local\Temp\ibd-mvp05b13g5-e3a59eb74d7743df8f7a561e247c2dde\artifacts`.
- Dependências, `inventory-final.json` e diretório `font`:
  `C:\Users\natan\AppData\Local\Temp\ibd-g8-dependencies-579f075785ab4fa0b3bb5547c375f49b`.

O build Linux foi confirmado pelo operador e seu produto foi conferido. Não se
localizou um log integral ou a linha de comando literal do build junto ao wheel;
não se atribui a ele uma configuração de execução não demonstrada. A configuração
detalhada acima é comprovada para a homologação integrada final. Tampouco se
comprovou identidade bit a bit entre reconstruções independentes do wheel.

A custódia durável foi confirmada pelo operador nos termos acima. Os caminhos
temporários são históricos; esta tarefa não autoriza cópia administrativa,
limpeza ou instalação. Alterar
qualquer byte dos artefatos exige nova identificação e decisão de homologação.
O estado documental anterior contém pendências históricas; não foi reescrito.

Não foram homologados neste marco: origem real ou completude cadastral, regras
funcionais contra relatórios oficiais, SQL Anywhere/ODBC, credenciais, privilégios
do cliente, SFTP, sincronização diária, instalação protegida, backup operacional,
VPS, TLS de publicação ou produção. O teste persistente sintético não autoriza o
importador operacional nem comprova isolamento entre clientes em produção.

**Parecer congelado: PASS — construção/validação e homologação offline do wheel
identificado; NO-GO — implantação ou uso operacional em produção.**
