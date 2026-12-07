# Recência da atualização — U01

O painel usa `imported_at` do snapshot ativo como evidência de importação local
bem-sucedida. Esse instante é gravado na mesma transação SQLite que substitui o
snapshot. Tentativas locais malsucedidas não renovam esse instante. Uma falha
conhecida é apresentada separadamente e, se o prazo também estiver excedido, o
aviso informa as duas condições.

O padrão é sinalizar atraso após **mais de 48 horas** desde a última importação
local bem-sucedida; exatamente 48 horas ainda está dentro da janela. A variável
administrativa `IBD_UPDATE_MAX_AGE_HOURS` permite outro valor inteiro de 1 a
720 horas. Essa configuração não define nem ativa um horário de execução.

`generated_at` é a data informada de geração do snapshot, não a data da
importação. Se a geração estiver fora da janela, o painel e o PDF apresentam
um aviso próprio, mesmo quando a importação local for recente. Relógios e
metadados inconsistentes não são considerados prova de atualização normal.

Uma importação local não comprova que a extração no Domínio, o transporte e a
cadeia completa foram executados com sucesso na mesma rodada. Falhas remotas sem
comunicação ao receptor não são identificadas imediatamente. Para demonstrar o
último sucesso da cadeia completa seria necessário um comprovante confiável,
correlacionado à rodada e disponibilizado ao receptor; ele não foi criado na
U01. A integração real continua sujeita a homologação e autorização específicas.
