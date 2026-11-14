# Identidade visual Continus no painel

Fonte: `Logotipos e Versões - Continus.pdf`, fornecido pelo cliente. SHA-256 do arquivo usado na extração: `7896DF6B875986C941D7E3DAB6CC886C3CB0F4EBA0248034D1B7E4E6C1CE63EE`.

| Ativo | Página do PDF (1-based) | Uso |
| --- | ---: | --- |
| `continus-horizontal-light.svg` | 2 | Marca escura para fundo claro, cabeçalho móvel |
| `continus-horizontal-dark.svg` | 3 | Marca clara para fundo escuro, sidebar |
| `continus-stacked-light.svg` | 7 | Versão empilhada oficial para fundo claro, disponível para espaço compacto |
| `continus-stacked-dark.svg` | 8 | Versão empilhada oficial para fundo escuro, login |
| `continus-symbol.svg` | 22 | Símbolo oficial para espaço muito estreito |

Os ativos SVG foram extraídos dos caminhos vetoriais preenchidos do PDF, por `scripts/extract_continus_brand.py`. A transformação preserva coordenadas, ordem, curvas de Bézier e valores RGB do arquivo. Apenas o retângulo de fundo da página foi removido; a marca não foi redesenhada nem recolorida. O `viewBox` usa os pontos originais, inclusive controles das curvas, para manter as proporções. Nenhum PDF original ou artefato temporário foi adicionado ao repositório.

Para reproduzir a extração, execute com o interpretador do projeto:

```text
python scripts/extract_continus_brand.py <caminho-absoluto-do-PDF-oficial> <diretório-de-saída>
```

Os SVGs não contêm scripts, fontes externas ou imagens remotas. As cores do painel estão em `static/app.css`, com as 14 cores oficiais declaradas em `:root`; tons derivados são variáveis semânticas. A logo não recebe filtros, máscaras ou cores via CSS. Os testes verificam o XML dos ativos, as cores, as proporções e a presença das versões nas rotas autenticadas e no login.

Limite da validação local: a inspeção de todas as versões foi feita pelas miniaturas incorporadas no PDF e pela comparação programática dos caminhos vetoriais. O ambiente não dispõe de renderizador PDF/SVG em alta resolução para uma comparação visual pixel a pixel entre a página e o SVG. Essa conferência deve integrar a revisão de homologação em desktop e mobile.
