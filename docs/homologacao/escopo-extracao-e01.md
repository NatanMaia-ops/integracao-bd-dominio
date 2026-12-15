# Escopo administrativo de extração — E01.2

`IBD_EXTRACTION_SCOPE_MODE=list` exige `IBD_EXTRACTION_COMPANIES` como lista JSON
não vazia de até 1.000 identificadores inteiros distintos e não negativos.
Para compatibilidade, quando o modo não estiver definido a mesma lista continua
obrigatória; isso nunca seleciona todas as empresas automaticamente.

`IBD_EXTRACTION_SCOPE_MODE=all` é reservado para descoberta futura. Exige que
`IBD_EXTRACTION_COMPANIES` não esteja definida, inclusive como texto vazio.
O modo é reconhecido pela configuração, mas sua execução é bloqueada antes de
abrir conexão ou consultar dados. Valores desconhecidos e combinações ambíguas
são rejeitados. A política de extração é independente da autorização do painel.

A descoberta, o tratamento de reenvios e a homologação do SQL Anywhere ainda
exigem implementação e validação próprias. Nenhum acesso real é autorizado por
esta configuração.
