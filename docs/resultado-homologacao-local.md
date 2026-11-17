# Resultado da homologação local — Integração BD Domínio

Data: 17/11/2026
Ambiente: Windows + Docker Desktop
Modo de dados: DEMO
Situação: Homologação funcional local aprovada

## 1. Objetivo

Validar a execução do painel administrativo em contêiner Linux,
utilizando Traefik como proxy reverso HTTPS em laboratório isolado.

Não foram utilizadas credenciais nem informações reais do Sistema Domínio.

## 2. Infraestrutura validada

- Imagem Docker da aplicação construída localmente.
- Processo da aplicação executado como usuário não privilegiado.
- Sistema de arquivos do contêiner configurado como somente leitura.
- Traefik com entradas HTTP e HTTPS restritas a 127.0.0.1.
- Painel sem porta publicada diretamente no host.
- Rede privada dedicada entre Traefik e painel.
- Contêiner do painel com healthcheck saudável.

## 3. Segurança validada

- Rejeição de acesso HTTP direto ao painel.
- Confiança restrita no proxy autorizado.
- Redirecionamento HTTP para HTTPS.
- Cookie de sessão com Secure, HttpOnly e SameSite=Strict.
- Redirecionamento de páginas protegidas sem autenticação.
- Rejeição de token CSRF inválido.
- Login com credenciais sintéticas.
- Persistência da sessão autenticada.

## 4. Funcionalidades validadas

- Dashboard: HTTP 200.
- Relatório de férias: HTTP 200.
- Relatório de ASOs: HTTP 200.
- Exportação dos dois relatórios: HTTP 200 e application/pdf.
- PDFs interpretados com pypdf em modo estrito.
- Documentos com texto extraível e identificação DEMO.
- Inspeção visual dos PDFs de ASOs aprovados.

## 5. Testes dos filtros

- 10 verificações HTTP de filtros e validação de parâmetros.
- 8 verificações de conteúdo por empresa, HTML/PDF.
- 6 verificações de filtros por tipo e data, HTML/PDF.
- 4 verificações de situação e intervalo, HTML/PDF.

Total: 28 verificações nesta sequência, todas aprovadas.

Os testes utilizaram exclusivamente registros sintéticos.

## 6. Limitações

Esta homologação não comprova:

- Conectividade ou compatibilidade com o SQL Anywhere real.
- Correção de consultas sobre dados reais do cliente.
- Autorização ou segregação de acesso por empresa em produção.
- Validade de certificado TLS público.
- Desempenho e disponibilidade na VPS real.
- Funcionamento em cenários de carga e falha prolongada.
- Aprovação funcional do cliente.

## 7. Próximas etapas

1. Preservar evidências e revisar as configurações do laboratório.
2. Limpar os arquivos temporários de autenticação.
3. Preparar o plano de implantação no Easypanel.
4. Definir backup, rollback, variáveis e critérios de aceite.
5. Obter autorização antes de qualquer alteração na VPS.
6. Homologar a conexão real ao Sistema Domínio separadamente.

## 8. Conclusão

A homologação funcional e de infraestrutura local, em modo DEMO,
foi aprovada nos cenários executados.

Não constitui autorização para implantação em produção.

## 9. Verificação automatizada final

Data: 17/11/2026

### Resultado da suíte automatizada

- 663 testes aprovados.
- 5 testes ignorados.
- 0 falhas ou erros.
- 1 aviso de depreciação Starlette/HTTPX.
- Duração: 10,76 segundos.

### Observação sobre o ambiente Windows

A primeira execução apresentou PermissionError no
diretório temporário padrão do Pytest no Windows.

A segunda execução utilizou um diretório temporário
exclusivo por meio do parâmetro --basetemp.

Resultado: execução concluída sem erros.

Não foram necessárias alterações no código da aplicação.
Os testes ignorados não foram executados.
