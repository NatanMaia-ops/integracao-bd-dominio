# AUTH-01 — Diagnóstico do HTTP 429 no login

**Estado:** correção de infraestrutura implantada em produção em 14/12/2026; validação técnica concluída; validação funcional independente com tráfego real ainda pendente. Este documento não autoriza novas alterações, deploy, commit ou push.

**Escopo:** investigar o HTTP 429 no login de produção do Integração BD Domínio, separando evidências confirmadas de hipóteses e registrando alternativas, pendências e critérios de aceitação.

## Evidências confirmadas

### Aplicação

1. O `LoginLimiter` do FastAPI usa `request.client.host` como identificador de origem.
2. O limite é de **5 falhas em 900 segundos** (15 minutos) por origem.
3. O HTTP 429 é produzido pela própria aplicação.

### Cadeia de proxy

4. O Nginx público remove atualmente os cabeçalhos:
   - `X-Forwarded-For`;
   - `X-Real-IP`;
   - `Forwarded`.
5. O Uvicorn utiliza proxy headers e confia no Nginx público em `172.30.78.20`.
6. O Nginx público está conectado a duas redes:
   - `easypanel`, com IP `10.11.0.107`;
   - `ibd-prod-web-net`, rede privada, com IP `172.30.78.20`.
7. O Traefik está conectado à rede `easypanel`.
8. Uma conexão TCP real observada dentro do namespace do Nginx público mostrou:
   - origem: `10.11.0.88` (tarefa do Traefik);
   - destino: `10.11.0.107:8080` (Nginx público).
9. O VIP do serviço Traefik é `10.11.0.14`, mas a origem observada foi o IP da tarefa Traefik `10.11.0.88`.
10. A rede `easypanel` é overlay compartilhada por outros serviços.
11. A rede `ibd-prod-web-net` é bridge interna e, nas evidências disponíveis, contém apenas o Nginx público e o FastAPI.

### Outras evidências de infraestrutura já registradas

12. O Traefik 3.7.13 tem `forwardedHeaders.insecure=false` nas entradas HTTP e HTTPS, sem `trustedIPs` ou `proxyProtocol` identificados. `notAppendXForwardedFor` não foi configurado e o comportamento padrão esperado é `false`, mas a preservação efetiva de `X-Forwarded-For` ainda precisa ser comprovada em homologação.
13. O caminho VPN usa um gateway próprio em `172.30.77.10`, recebendo em `10.203.77.1:8443` pela interface `wg-ibd`, com firewall restrito ao peer WireGuard autorizado; o gateway define `X-Forwarded-For $remote_addr`.
14. A allowlist efetiva do Uvicorn observada foi `127.0.0.1,172.30.77.10,172.30.78.20`.
15. Nenhuma correção foi aplicada em produção.

## Hipóteses e leituras em investigação

Estes pontos são compatíveis com as evidências, mas ainda não foram demonstrados por teste runtime controlado:

1. **Hipótese principal do 429 coletivo:** como o Nginx público remove `X-Forwarded-For`, `X-Real-IP` e `Forwarded`, requisições de clientes externos distintos chegam ao FastAPI com `request.client.host` igual ao peer confiável `172.30.78.20`. Assim, cinco falhas de um cliente podem bloquear outros clientes na mesma janela de 15 minutos. Falta reproduzir o efeito com dois clientes distintos em ambiente isolado.
2. **Instabilidade do IP de origem do Traefik:** o VIP `10.11.0.14` divergir da origem observada `10.11.0.88` indica que a origem TCP vista pelo Nginx é o IP da tarefa Traefik, não o VIP do serviço. **Confiar somente em `10.11.0.88` não é uma solução persistente comprovada**, pois tarefas Swarm podem ser recriadas, atualizadas ou reagendadas com outro IP.
3. **Risco da rede compartilhada:** como o Nginx público está na rede `easypanel`, outros containers dessa overlay podem, em princípio, alcançar `10.11.0.107:8080`. O alcance efetivo por outro container e as consequências para falsificação de cabeçalhos ainda precisam ser comprovados em teste isolado; a ausência de publicação de porta no host não comprova isolamento.
4. **Efeito de aceitar `X-Forwarded-For` sem isolamento:** preservar a cadeia do Traefik no Nginx público sem restringir a origem permitiria que um emissor capaz de alcançar diretamente o Nginx público influenciasse o IP usado pelo `LoginLimiter`, pois o Uvicorn confia no peer `172.30.78.20`.
5. **Caminho VPN:** o gateway `172.30.77.10` e o tráfego pela interface `wg-ibd` formam um caminho distinto do Nginx público; qualquer alteração deve preservá-lo. A granularidade do `$remote_addr` no gateway VPN (por peer WireGuard) precisa ser confirmada na homologação.

## Alternativas avaliadas até o momento

Nenhuma alternativa foi implementada.

| Alternativa | Avaliação documental |
| --- | --- |
| Restringir apenas ao IP atual `10.11.0.88` | **Não é solução persistente comprovada.** É o IP atual da tarefa Traefik, diferente do VIP `10.11.0.14`; pode mudar em recriação, atualização ou reagendamento do serviço Swarm. |
| Restringir a toda a rede `10.11.0.0/16` | **Inadequado.** A rede `easypanel` é compartilhada por outros serviços; permitir toda a malha não restringe o acesso ao Traefik. |
| Rede exclusiva Traefik ↔ Nginx | **Alternativa preferencial a investigar.** Isolamento por topologia, sem depender de IP efêmero de tarefa, preservando a rede privada atual `ibd-prod-web-net` entre Nginx e FastAPI. A viabilidade com o Traefik compartilhado gerenciado pelo Easypanel/Swarm ainda precisa ser validada em laboratório, sem alterar produção. |
| Outras soluções (ex.: autenticação mútua/segredo entre Traefik e Nginx, terminador dedicado) | Podem ser avaliadas futuramente como defesa em profundidade ou contingência; não substituem a definição da fronteira de rede e exigem escopo próprio. |

**Direção preferencial registrada:** investigar uma **rede exclusiva entre Traefik e Nginx público**, mantendo o Nginx público fora da rede compartilhada `easypanel` e preservando a rede privada atual `ibd-prod-web-net` entre Nginx e FastAPI. A proposta de fragmento de cabeçalhos já existente na branch (`deploy/prod/nginx/ibd-proxy-headers.conf`) não deve ser considerada correção completa enquanto essa fronteira não estiver comprovada.

## Pendências técnicas

1. Reproduzir em ambiente isolado o HTTP 429 com dois clientes externos distintos e confirmar se o contador compartilhado usa `172.30.78.20`.
2. Confirmar a configuração efetiva completa do Nginx público: `listen`, `allow`/`deny`, `proxy_set_header`, contexto do `proxy_pass`, remoção de duplicidades e preservação de `Host`/`X-Forwarded-Proto`.
3. Comprovar se outros containers da rede `easypanel` alcançam `10.11.0.107:8080` e se alcançam diretamente o FastAPI na porta 8000.
4. Validar a viabilidade de rede exclusiva Traefik ↔ Nginx com o Traefik gerenciado pelo Easypanel/Swarm, incluindo persistência após recriação e impacto nos demais serviços.
5. Definir como a allowlist do Uvicorn será mantida caso o IP do Nginx na rede `ibd-prod-web-net` mude após recriação, sem presumir estabilidade de IP de container.
6. Confirmar o comportamento de rejeição de cabeçalhos falsificados no Nginx público, no Traefik e no Uvicorn, incluindo `X-Forwarded-For`, `X-Real-IP`, `Forwarded` e `X-Forwarded-Proto`.
7. Revalidar o caminho VPN (`172.30.77.10`, `wg-ibd`, firewall e `X-Forwarded-For $remote_addr`) para garantir que a alteração do caminho público não o afete.
8. Validar a estratégia de recriação/reagendamento do Traefik e do Nginx sem depender de `10.11.0.88` ou de qualquer IP fixo de tarefa.
9. Registrar evidências de homologação em laboratório isolado; os testes locais já existentes são simulados e não substituem a integração real.

## Critérios de aceitação para uma futura correção

- A identificação de origem do `LoginLimiter` é feita pelo endereço de origem validado na fronteira de confiança; dois clientes externos distintos possuem contadores independentes e cinco falhas de um não bloqueiam o outro.
- O mesmo cliente continua sujeito ao limite de cinco falhas em 900 segundos e o HTTP 429 permanece emitido pela aplicação.
- Cabeçalhos encaminhados falsificados não permitem contornar o limite nem bloquear outro cliente.
- Requisições sem IP encaminhado mantêm comportamento seguro, sem bypass.
- O Nginx público não é alcançável diretamente por outros containers da rede compartilhada; o acesso fica restrito ao caminho Traefik comprovado.
- O FastAPI permanece isolado na rede privada `ibd-prod-web-net`, sem exposição direta a containers não autorizados.
- O caminho VPN e a allowlist do Uvicorn continuam funcionando, com evidência de que nenhum deles foi ampliado indevidamente.
- A solução não depende de `10.11.0.88` como IP persistente nem de autorizar `10.11.0.0/16`.
- Recriar/atualizar Traefik e Nginx preserva o roteamento e a fronteira de confiança, com procedimento documentado caso algum IP de rede privada mude.
- HTTP público continua redirecionando para HTTPS e o caminho HTTPS preserva esquema, cookies e HSTS.
- Nenhuma alteração é aplicada em produção sem autorização específica, backup/rollback documentados e homologação aprovada.

## Próxima ação recomendada

- Observar o comportamento em produção após a implantação da correção de infraestrutura, sem provocar bloqueios de usuários reais.
- Planejar uma validação controlada com duas origens independentes, preferencialmente em ambiente isolado ou com janela e escopo autorizados, para confirmar a identificação de origem validada na fronteira de confiança e o comportamento do `LoginLimiter`.
- Revisar posteriormente as pendências de isolamento de rede e o comportamento após recriação/reagendamento dos serviços.

## Atualização em 14/12/2026 — correção implantada e validações

Esta seção registra a correção de infraestrutura já aplicada em produção e as validações técnicas realizadas em 14/12/2026. O diagnóstico histórico, as hipóteses anteriores e os critérios de aceitação originais são preservados como registro; os critérios não foram marcados indiscriminadamente como aprovados.

### Configuração e comportamento comprovados

1. A cadeia de produção utiliza **Traefik HTTPS → Nginx mTLS na porta 8443 → FastAPI**.
2. O roteador `ibd-mtls@file` está habilitado, com prioridade 100, direcionando para o serviço mTLS.
3. O serviço Traefik está **UP**.
4. O Nginx na porta 8443 exige certificado de cliente (`ssl_verify_client on`).
5. Um certificado válido foi aceito; uma requisição sem certificado foi rejeitada com HTTP 400.
6. A validação da identidade TLS foi aprovada com **TLS 1.3**.
7. O Nginx preserva o `X-Forwarded-For` recebido do Traefik usando `$http_x_forwarded_for`.
8. O `X-Forwarded-Proto` é definido como `https`.
9. `X-Real-IP` e `Forwarded` são descartados.
10. O Uvicorn mantém sua lista de proxies confiáveis, sem ampliação indevida.
11. A configuração efetiva do Nginx foi validada com `nginx -T`, sem erro de sintaxe.
12. O fragmento versionado `deploy/prod/nginx/ibd-proxy-headers.conf` corresponde às diretivas da rota mTLS ativa.
13. Uma requisição HTTPS pública retornou HTTP 303 com redirecionamento para `/login`. Isso comprova disponibilidade e redirecionamento, **não** autenticação bem-sucedida.
14. A rota legada na porta 8080 permanece como fallback e continua descartando `X-Forwarded-For`.

### Testes sintéticos locais

Em 14/12/2026 foram executados os testes locais abaixo:

- `tests/test_auth01_client_ip_proxy.py`
- `tests/test_proxy_security.py`
- `tests/test_web_security.py`

Resultado: **54 aprovados, 0 falhas, 1 aviso de depreciação relacionado à integração Starlette/httpx**. São testes sintéticos locais; não constituem validação funcional com tráfego real de produção.

### Limitações e pendências

- A validação funcional independente com tráfego real ainda está pendente. O HTTP 303 observado comprova disponibilidade e redirecionamento, não autenticação bem-sucedida.
- Falta validar de forma controlada o comportamento do `LoginLimiter` com duas origens independentes, sem provocar bloqueios de usuários reais.
- Permanecem pendentes a revisão das pendências de isolamento de rede e o comportamento após recriação/reagendamento dos serviços, incluindo a rota legada de fallback na porta 8080.
- Os critérios de aceitação originais deste documento permanecem como histórico e não são considerados todos aprovados por esta atualização.

### Pendências preexistentes de CI (fora do escopo do AUTH-01)

O PR #5 permanece aberto. Os dois checks abaixo constam como falhos, mas são preexistentes ao commit do AUTH-01 (`d2c78f2`) e não serão tratados neste incremento para evitar ampliação de escopo e mudanças de segurança desnecessárias:

- **Lint (Ruff — informativo):** o job `CI / Lint (Ruff - informativo)` reportou **650 achados** ao executar `ruff check --isolated src/ tests/ scripts/` e terminou com código 1. `tests/test_auth01_client_ip_proxy.py` passa isoladamente sem erros. O job está configurado como informativo (`continue-on-error`); o débito técnico deve ser planejado em tarefa independente.
- **Secret Scan (Gitleaks):** o job `CI / Secret Scan (Gitleaks)` reportou **9 achados** da regra `generic-api-key` no intervalo histórico do PR (27 commits escaneados). Os achados apontam para arquivos preexistentes nos commits `e11854f` e `7cea6d6`: `tests/test_d216b_a1_synthetic_poc.py:63`, `tests/test_branch_filter.py:39`, `tests/test_snapshot_v2.py:86`, `tests/test_company_access.py:27`, `tests/test_sender_functional_readiness.py:57`, `tests/test_update_state.py:103` e `:151`, `tests/test_individual_auth.py:111`, e `tests/test_verify_incidents_v2_offline.py:696`. O log não aponta achados no commit `d2c78f2` nem nos arquivos adicionados por AUTH-01. Isso registra os achados do scanner, não os classifica como credenciais reais nem como falsos positivos; a investigação e qualquer decisão sobre allowlist de segurança ficam para tarefa própria, separada do AUTH-01.

Os testes automatizados, mesmo aprovados nas plataformas Ubuntu e Windows, não substituem a **validação funcional independente em produção com duas origens de tráfego real**, que continua pendente e é condição para encerrar o AUTH-01.

## Referências relacionadas

- [Estado atual](../ESTADO-ATUAL.md)
- [Decisões técnicas](../DECISOES.md)
- [Fronteira de confiança do proxy HTTPS](../../seguranca-proxy-https.md)
- [Inventário F0 da VPS](D2.16-F0-ficha-inventario.md)
