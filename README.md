# Fusion Timeline Export

Ferramentas para tirar um design paramétrico do Autodesk Fusion do formato fechado `.f3d` e reconstruí-lo numa ferramenta aberta. São duas partes:

1. **FusionTimelineExport**, um script para o Fusion que exporta a timeline paramétrica para um JSON aberto e legível, junto com um STEP da geometria final: os parâmetros com as expressões, os sketches com restrições e cotas, e cada feature com as suas entradas, na ordem em que foram feitas. Nenhuma exportação padrão do Fusion leva isso.
2. **fusion2solidcraft**, um conversor que lê esse JSON e reconstrói o design no [SolidCraft](https://github.com/tangency-labs/solidcraft) (CAD paramétrico open source, MIT ou Apache 2.0), conferindo o volume de cada corpo, passo a passo, contra o que o Fusion registrou.

Foi criado para preservar os modelos paramétricos do Probatio (doutorado de Filipe Calegario). O primeiro design convertido, o `Class_ Block (parametric generator) v9`, tem os 47 passos conferidos e o resultado final igual ao do Fusion (diferença de 0,00015%, só numa folga de 0,1 mm). Tudo o que foi aprendido na conversão está em [docs/APRENDIZADOS.md](docs/APRENDIZADOS.md).

## Estrutura

```
FusionTimelineExport/
  FusionTimelineExport.py        o script do Fusion
  FusionTimelineExport.manifest  o manifesto que o Fusion lê
conversor/
  fusion2solidcraft.py           o conversor e banco de prova
docs/
  APRENDIZADOS.md                regras de tradução, armadilhas e lacunas
LICENSE                          MIT
README.md
```

## 1. Exportar do Fusion

### Instalação

Coloque a pasta `FusionTimelineExport/` (com o `.py` e o `.manifest`) na pasta de scripts do Fusion. No macOS: `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/Scripts/`. Um link simbólico também funciona: `ln -s "<caminho>/FusionTimelineExport" "$HOME/Library/Application Support/Autodesk/Autodesk Fusion 360/API/Scripts/FusionTimelineExport"`. Ou, no Fusion, abra Scripts and Add-Ins (Shift+S), clique no "+" da aba Scripts e aponte para a pasta.

### Uso

1. Abra o design no Fusion (workspace Design). Pode ser um arquivo somente leitura: o script não salva nada.
2. Shift+S, aba Scripts, FusionTimelineExport, Run.
3. O Fusion percorre a timeline passo a passo (o modelo "volta no tempo" e avança duas vezes por feature). No fim aparece uma mensagem com o número de passos e o caminho da saída.
4. Se o Fusion perguntar se quer salvar ao fechar o documento, pode recusar.

A saída fica em `~/fusion-timeline-export/<nome do design>/`, com `timeline.json` (a timeline completa) e `modelo.step` (a geometria final).

### O que o JSON contém

- `formato`: `fusion-timeline-export/4` na versão atual (a 1 lia uma lista fixa de atributos; a 2 descobre todas as propriedades de cada objeto da API; a 3 acrescenta montagem, aparências e variantes de parâmetros; a 4 grava de qual face, aresta ou plano veio cada geometria projetada).
- `montagem`, `aparencias` e `variantes`: as ocorrências com posição e fixação, a cor e o material de cada corpo, e os volumes medidos no Fusion com outros valores de parâmetro (ver docs/APRENDIZADOS.md).
- `parametros_usuario` e `parametros_todos`: os parâmetros com nome, expressão e unidade, e a feature que criou cada um.
- `timeline`: um item por passo, na ordem, com nome, tipo, se está suprimido e o componente. Sketches trazem plano, origem, eixos, pontos, curvas, restrições, cotas (com o parâmetro e a expressão) e perfis (área, centroide e as curvas de cada laço). Features trazem as entradas (perfil, operação, extensões, arestas, faces, corpos, planos, quantidades e distâncias de padrões) e os corpos resultantes.
- `corpos_apos` em cada passo: volume, área, centro de massa e caixa envolvente de cada corpo depois daquele passo. É o gabarito da conversão.
- `corpos_final`, `grupos_timeline` e `avisos`.

Convenções: comprimentos em mm, áreas em mm², volumes em mm³, ângulos em graus (`valor_interno` fica na unidade da API, cm ou radianos). Faces e arestas são descritas por geometria (ponto médio, início e fim de uma aresta; ponto, normal e área de uma face) e entidades de sketch referenciadas levam a sua geometria no espaço do modelo. Operações seguem o enum do Fusion: 0 junta, 1 corta, 2 intersecta, 3 corpo novo, 4 componente novo. O campo `lido_em` diz se o passo foi lido antes ou depois dele (as entradas de uma feature só existem antes dela). Atributos que o Fusion não deixou ler ficam em `_erros`.

## 2. Converter para o SolidCraft

Precisa do SolidCraft instalado (o conversor usa `/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli`; outro caminho vai em `SOLIDCRAFT_CLI`) e do [uv](https://docs.astral.sh/uv/).

```sh
uv run --with mcp python conversor/fusion2solidcraft.py "$HOME/fusion-timeline-export/<design>"
```

O conversor abre um SolidCraft sem janela (não mexe no app aberto), roda os comandos um a um, mede os corpos depois de cada passo e compara com o Fusion. Depois monta os componentes e as juntas, aplica as cores e testa as variantes de parâmetros que o Fusion mediu. Saída em `<design>/solidcraft/`:

- `roteiro.json`: os comandos que deram certo, na ordem. Reproduz a peça sozinho: `solidcraft-cli run roteiro.json --out peca.step`.
- `relatorio.md` e `relatorio.json`: cada passo com o volume do Fusion e do SolidCraft, se confere, e os avisos de tradução.
- `modelo.sc` (abre no SolidCraft) e `modelo.step`.

`--sem-restricoes` pula as restrições e cotas dos sketches (a geometria continua exata, mas os sketches deixam de acompanhar os parâmetros).

## Limites conhecidos

- Quando uma feature de um componente opera sobre corpos de outro (permitido no Fusion, recusado no SolidCraft), os corpos vão para os componentes certos, mas o histórico fica na raiz.
- Componentes inseridos de fora (sem histórico) ainda não são trazidos.
- Recursos sem histórico (Direct Modeling), T-Splines (Form), splines de pontos de controle editáveis e corpos importados não têm tradução.
- Testado em sete designs do Probatio (Fusion 2706.1.17, SolidCraft 0.51.1). Conferem todos os passos: `Class_ Block (parametric generator) v9` (47/47), `block-four-fingerjoysticks` (55/55), `Button_Hall_2.0_Parametric v7` (34/34) e `Class_ Base (parametric generator) v6` (50/50). Param antes do fim: `Instance_ Base 3x3 3mm v22` (50/88), `Class_ Base (parametric generator) v2026` (20/83, referências perdidas no próprio Fusion) e `4 DoF Joystick` (47/79, componentes inseridos de fora).
- Conferir só o valor original dos parâmetros não basta: exportar de novo com outros valores (por exemplo 2 × 2 blocos) revela sketches subrestritos que o Fusion resolve de um jeito e o SolidCraft de outro. Ver docs/APRENDIZADOS.md.

## Licença

MIT. Ver [LICENSE](LICENSE).
