# IBD-5 — Fronteira de confiança do proxy HTTPS

## Parecer

**Não liberar dados reais com a cadeia de confiança descrita.** Uma correção
somente no FastAPI não consegue autenticar o TLS externo quando uma origem
confiável entrega tanto cabeçalhos legítimos quanto falsificados. É necessário
estabelecer uma origem confiável para o esquema e impedir caminhos alternativos
até o backend. Nenhuma configuração de infraestrutura foi alterada nesta tarefa.

O relato informa Traefik 3.7.13, `forwardedHeaders.insecure=true` nas duas
entradas e `FORWARDED_ALLOW_IPS=10.11.0.11,10.11.0.15`. O primeiro IP foi
identificado pelo operador como endpoint compartilhado de balanceamento e o
segundo como endereço observado do Traefik. Esses papéis foram usados como
premissas; não foram verificados na VPS. Não se pode deduzir SNAT, IPVS, redes,
rotas HTTP ou reachability real somente desses números.

## Processamento auditado

Foram lidos o código instalado e o lock: FastAPI 0.162.6, Starlette 1.10.0 e
Uvicorn 0.54.0. Isso caracteriza o repositório local; confirmar essas versões
na imagem efetivamente implantada em uma etapa autorizada.

| Camada | Comportamento e limite |
| --- | --- |
| Traefik 3.7.13 | Com `insecure=true`, não remove X-Forwarded-* por falta de confiança no cliente. Um X-Forwarded-Proto não vazio é preservado; na ausência dele, deriva o valor do estado TLS/conexão. |
| Uvicorn | `Config.load()` envolve a aplicação em ProxyHeadersMiddleware quando `--proxy-headers` está ativo. A lista confiável é comparada ao peer TCP do scope recebido. |
| X-Forwarded-Proto | De peer confiável, substitui `scope['scheme']` se o valor, após strip, é http/https/ws/wss. Não valida certificado, router, intenção ou procedência anterior ao peer. Cabeçalhos duplicados usam o último nessa versão; lista como `https,http` não é interpretada como esquema. |
| X-Forwarded-For | De peer confiável, reescreve `scope['client']`, percorrendo a cadeia da direita para a esquerda até encontrar um endereço não confiável. Não é prova criptográfica da identidade do usuário. |
| Outros cabeçalhos | Esse middleware não interpreta RFC Forwarded, X-Real-IP, X-Forwarded-Host ou X-Forwarded-Port como prova de esquema/IP. |
| Starlette/FastAPI | Request.url usa o esquema ASGI já modificado e o Host HTTP; Request.client usa o client ASGI já modificado. FastAPI herda esse comportamento e não verifica o handshake externo. |
| Painel | Em production, exige `request.url.scheme == 'https'`; o limitador usa `request.client.host`. Não há leitura direta dos X-Forwarded-*, mas ambos os valores podem resultar deles. |
| Sessão/CSRF | Cookie Secure/HttpOnly/SameSite e comparação de origem continuam ativos. Secure é uma instrução ao navegador, não prova do transporte na aplicação. CSRF e autenticação não reconstituem o TLS original. |

O comportamento de entrada foi verificado na
[fonte do Traefik 3.7.13](https://github.com/traefik/traefik/blob/v3.7.13/pkg/middlewares/forwardedheaders/forwarded_header.go).
A [documentação dos entrypoints](https://doc.traefik.io/traefik/v3.7/reference/install-configuration/entrypoints/#forwarded-headers)
define insecure como confiança irrestrita e recomenda seu uso somente em testes.
O modelo de confiança do backend consta na
[documentação do Uvicorn](https://uvicorn.dev/deployment/#proxies-and-forwarded-headers).

O middleware de proxy roda antes do painel. Um middleware novo dentro do
FastAPI que examine novamente `request.url.scheme` ou o mesmo X-Forwarded-Proto
não recupera informação perdida. Um segredo ou assinatura só ajudaria se fosse
gerado por um componente que já conhece o TLS verdadeiro, protegido contra
falsificação/replay conforme o protocolo e sem caminhos que o contornem. Isso
também exigiria infraestrutura confiável e gestão de segredos; não foi criado.

## Interpretação dos resultados informados

HTTPS normal → 200; HTTPS com proto=http → 403; HTTPS com proto=https → 200
são compatíveis com um cliente conseguindo influenciar o esquema visto pelo
painel. A fonte auditada explica esses resultados, mas não demonstra sozinha a
cadeia efetiva de todos os routers/middlewares implantados.

O segundo teste mostra rejeição/downgrade de uma conexão externa que era TLS.
O terceiro não comprova autenticidade do cabeçalho. Falta verificar, em etapa
autorizada, se HTTP externo com proto=https alcança o backend, quais routers
estão envolvidos e se há acesso lateral direto. Não foi confirmado um bypass
externo de HTTPS na VPS, nem acesso sem login. Os testes locais mostram que,
**se** tal requisição chegar ao backend pelo peer confiável, ela será considerada
HTTPS; requisições protegidas continuam exigindo sessão autenticada.

## Riscos do endpoint compartilhado

Um endereço de balanceamento compartilhado não identifica necessariamente o
emissor original. Se fluxos diferentes são apresentados ao backend pelo mesmo
peer confiável, a lista de IPs não os distingue. Confiar em um /32 evita incluir
outros endereços, mas não separa origens colapsadas nesse mesmo /32. Ampliar para
um CIDR compartilhado piora o limite; confiar somente no IP do Traefik também
não corrige cabeçalhos externos que esse Traefik preserva.

VIP de serviço é normalmente um destino lógico de balanceamento. Ele não deve
ser equiparado automaticamente a IP de origem observado; NAT e a topologia
efetiva precisam de confirmação. O Docker documenta VIP e DNSRR como opções
distintas de descoberta/encaminhamento em
[redes Swarm](https://docs.docker.com/engine/swarm/networking/#configure-service-discovery).

Consequências possíveis: classificação incorreta de HTTP como HTTPS, rejeição
de HTTPS legítimo, URLs com esquema incorreto e metadados de cliente falsos.
O impacto em rate limiting depende da cadeia XFF efetiva: quando o proxy anexa
um endereço remoto genuíno à direita, o Uvicorn pode selecionar esse endereço
e ignorar prefixos falsos. Se um hop confiável repassa XFF arbitrário, variar
o IP declarado permite contornar o limite por IP ou bloquear uma vítima.
Não foi comprovada a segunda situação no Traefik implantado. Registrar um IP
ASGI como se fosse identidade verificada também seria incorreto.

## Alternativas sem alterar a configuração global do Traefik

| Alternativa | Condições para segurança | Impactos/limites |
| --- | --- | --- |
| Apenas reduzir FORWARDED_ALLOW_IPS | Bloqueia peers removidos. | Mitigação parcial: o IP do Traefik ainda pode entregar valores falsos; remover o endpoint sem mudar o caminho pode causar 403/interrupção. |
| Encaminhar diretamente às tarefas do painel | Selecionar a rede correta e evitar o balanceador compartilhado; conferir o peer real antes do middleware Uvicorn. | Corrige ambiguidade de origem apenas se a rede impedir acesso lateral. Não sanitiza os headers recebidos pelo Traefik. IPs de tarefas podem mudar. |
| Router TLS exclusivo + normalização por serviço + isolamento | Somente o router TLS do hostname do painel encaminha ao backend; ele sobrescreve esquema com valor derivado desse router e normaliza/remonta os metadados de IP. HTTP nunca encaminha ao mesmo backend; sem caminho lateral. | Solução recomendada se essas propriedades puderem ser comprovadas. Configuração dinâmica restrita ao serviço; não muda insecure global. Precisa validar regras HTTP, ordem dos middlewares, headers duplicados e rede. |
| Entrada TLS dedicada, ou TCP TLS passthrough para terminador dedicado | O terminador do painel recebe TLS real, gera seus headers e é o único com acesso ao backend privado. | Fronteira mais independente; envolve certificados, renovação, recursos, rede e prioridade de rotas. Um proxy HTTP adicional atrás do Traefik inseguro não satisfaz essa condição. |
| TLS no próprio Uvicorn, sem proxy headers | O handshake relevante termina no Uvicorn; ingresso externo passa TLS sem terminar antes; proxy headers desativados. | Esquema deriva do transporte real. Exige certificados/renovação e novo encaminhamento. Recriptografar Traefik→Uvicorn só prova TLS nesse hop; não prova o TLS cliente→Traefik. |

No provider Swarm, `traefik.swarm.lbswarm` controla a delegação para o VIP;
avaliar `false` somente no serviço do painel e selecionar explicitamente
`traefik.swarm.network` quando houver múltiplas redes. Isso é uma hipótese de
encaminhamento a validar, não uma configuração aplicada ou garantia de remoção
de SNAT. Ver a
[referência de labels Swarm](https://doc.traefik.io/traefik/v3.7/reference/routing-configuration/other-providers/swarm/#specific-provider-options).
Não trocar globalmente endpoint_mode, redes ou opções de descoberta.

O [middleware Headers](https://doc.traefik.io/traefik/v3.7/reference/routing-configuration/http/middlewares/headers/)
permite sobrescrever/remover cabeçalhos por router. Fixar X-Forwarded-Proto=https
é válido somente quando esse middleware está exclusivamente no caminho TLS
comprovado; aplicar o mesmo valor em um router HTTP mascara o problema. A
normalização de XFF precisa ser testada considerando o que o forwarder anexa
depois dos middlewares. Apagá-lo sem reconstrução pode agrupar usuários no
mesmo IP e provocar bloqueios coletivos.

Não depender apenas de RedirectScheme para fechar HTTP: na
[fonte 3.7.13](https://github.com/traefik/traefik/blob/v3.7.13/pkg/middlewares/redirect/redirect_scheme.go),
ele consulta X-Forwarded-Proto para construir a URL. Com cabeçalhos preservados,
seu comportamento deve ser validado com entradas falsas. A exigência é que a
entrada HTTP jamais tenha um caminho até o painel, mesmo se o redirect não
for executado. Para a alternativa independente, o
[TLS passthrough](https://doc.traefik.io/traefik/v3.7/reference/routing-configuration/tcp/tls/)
mantém o fluxo criptografado até o terminador escolhido; não é um sidecar HTTP.

## Recomendação e procedimento futuro

Manter somente demo até comprovar o conjunto: router TLS exclusivo do painel,
normalização nesse limite, encaminhamento direto e backend isolado. Se a
instalação Easypanel não permitir esse conjunto sem impacto nos serviços
compartilhados, escolher terminação TLS independente/passthrough para o painel.
Se nenhuma mudança de infraestrutura puder ser autorizada, não há solução
definitiva exclusivamente no repositório para liberar dados reais.

Em uma etapa separada e autorizada:

1. Inventariar apenas as rotas e opções relevantes do painel; salvar uma cópia
   protegida da configuração anterior e verificar versões da imagem, peer TCP
   original, caminho de balanceamento e formação de XFF. Não registrar cookies,
   senhas, tokens ou cabeçalhos brutos de usuários.
2. Validar a alternativa escolhida com dados fictícios e hostname/rotas do
   próprio painel. Planejar impacto e janela: mudanças de labels podem ser
   dinâmicas, mas conectar o Traefik compartilhado a outra rede pode exigir
   atualização de seu serviço e afetar outras aplicações. Não presumir impacto
   zero nem aplicar essa mudança sem revisão específica.
3. Configurar backend privado sem porta publicada; eliminar acesso por redes
   compartilhadas ou comprovar controles equivalentes. Confiança apenas nos
   peers da cadeia normalizadora; não incluir o balanceador compartilhado ou
   todo um CIDR geral para recuperar disponibilidade.
4. Executar a matriz abaixo pela borda e de um container não confiável. Após
   restart/reagendamento do painel e do proxy, repetir a conferência de origem
   e comportamento. Não transformar observação pontual de IP em garantia.
5. Só então avaliar a liberação de dados reais. Um teste funcional 200 ou um
   healthcheck TCP não aprova essa fronteira.

Reversão: registrar antes o comando do serviço, labels dos routers/middlewares,
redes, encaminhamento e lista confiável, sem exportar segredos em logs. Se a
mudança falhar, retirar o acesso ao painel ou voltar à homologação demo privada;
restaurar somente os objetos/configuração desse serviço, removendo rotas novas
que possam ficar expostas. Reverter alterações de rede que afetem o serviço
Traefik compartilhado exige a mesma revisão/janela. Não voltar à confiança
antiga com dados reais, não desativar HTTPS e não usar wildcard de confiança.
Nenhuma reversão de infraestrutura foi executada nesta tarefa.

## Critérios de aceite para dados reais

- HTTPS normal permite login e relatórios com autenticação, CSRF e cookies
  Secure/HttpOnly/SameSite preservados.
- HTTPS com proto falso http/https, duplicados, listas, XFF, Forwarded e aliases
  tem headers normalizados a partir do transporte confiável ou é rejeitado.
  Um 200 após ignorar proto=http falso pode ser correto: precisa refletir o
  TLS verdadeiro, não obedecer ao valor externo.
- HTTP com proto=https nunca alcança health/login/relatórios do backend como
  HTTPS. É bloqueado ou redirecionado de forma segura, independentemente dos
  valores enviados.
- Um container não autorizado não alcança diretamente o backend nem consegue
  aproveitar um peer compartilhado para forjar esquema/IP. Porta 8000 não
  publicada e redes/rotas alternativas verificadas.
- XFF adulterado não contorna o limite por IP nem atribui requisições a uma
  vítima. Confirmar o IP real após cada hop e a política de limitação entre
  réplicas/processos; o limitador atual é local ao processo.
- A matriz continua válida após reinício, reschedule e alterações de endereço;
  não há efeito nos sistemas vizinhos. Reversão testada mantendo o acesso
  restrito se a fronteira deixar de ser demonstrável.

## Testes e alterações locais

`tests/test_proxy_security.py` acrescenta 31 casos com middleware real do
Uvicorn e o painel. São testes ASGI locais: não executam Traefik, Docker, TLS
real ou requisições à VPS. Confirmam os limites do backend, não a exploração
de caminhos externos da instalação.

Cobertura: peers confiáveis e não confiáveis; esquemas ausentes/inválidos;
dois contextos externos indistinguíveis ao chegar pelo mesmo peer; remoção
do endpoint compartilhado; CIDR amplo; duplicados; outros cabeçalhos; esquema
de transporte com proxy headers desativados; e limite de login com IP fixo,
IP falsificado variável e cadeia contendo um IP remoto genuíno à direita.
Casos que esperam 200 com declaração falsa registram o risco da configuração
atual; não representam uma solução ou um critério de aprovação de produção.

Nenhuma mudança funcional de segurança foi feita no app ou Dockerfile: não
há prova independente do TLS externo para implementar uma verificação correta
somente ali. Foram corrigidos os avisos/documentação para explicitar essa
dependência de confiança. Nenhuma credencial, DNS, Swarm, Traefik ou VPS foi
alterado; sem acesso SQL Anywhere, deploy, commit ou push.

Validação final: **663 testes aprovados, 5 ignorados**, com basetemp exclusivo
fora do repositório. Permanece um aviso de depreciação Starlette/httpx já
existente. Ruff check, Ruff format --check, git diff --check e whitespace dos
arquivos alterados/novos aprovados. Comandos de reprodução local:

```powershell
$ibdProxyTemp = Join-Path ([System.IO.Path]::GetTempPath()) ('ibd-proxy-tests-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider --basetemp $ibdProxyTemp
& .\.venv\Scripts\python.exe -B -m ruff check .
& .\.venv\Scripts\python.exe -B -m ruff format --check .
git diff --check
```
