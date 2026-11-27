# Fusion Timeline Export

Script para o Autodesk Fusion que exporta a timeline paramétrica de um design para um JSON aberto e legível, junto com um STEP da geometria final. Serve para tirar do formato fechado `.f3d` o que nenhuma exportação padrão do Fusion leva: os parâmetros com as expressões, os sketches com restrições e cotas, e cada feature com as suas entradas, na ordem em que foram feitas.

Foi criado para preservar os modelos paramétricos do Probatio (doutorado de Filipe Calegario) e permitir reconstruí-los em ferramentas abertas, como o SolidCraft, o Replicad, o CadQuery ou o FreeCAD.

## Instalação

1. Coloque a pasta `FusionTimelineExport/` (com o `.py` e o `.manifest`) na pasta de scripts do Fusion. No macOS: `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/Scripts/`. Também funciona um link simbólico: `ln -s "<caminho>/FusionTimelineExport" "$HOME/Library/Application Support/Autodesk/Autodesk Fusion 360/API/Scripts/FusionTimelineExport"`.
2. Ou, no Fusion, abra Scripts and Add-Ins (Shift+S), clique no "+" da aba Scripts e aponte para a pasta.

## Uso

1. Abra o design no Fusion (workspace Design). Pode ser um arquivo somente leitura: o script não salva nada.
2. Shift+S, aba Scripts, FusionTimelineExport, Run.
3. O Fusion percorre a timeline passo a passo (o modelo "volta no tempo" e avança). No fim aparece uma mensagem com o número de passos e o caminho da saída.
4. Se o Fusion perguntar se quer salvar ao fechar o documento, pode recusar.

A saída fica em `~/fusion-timeline-export/<nome do design>/`:

- `timeline.json`: a timeline completa.
- `modelo.step`: a geometria final, para comparar com a reconstrução.

## O que o JSON contém

- `parametros_usuario`: os parâmetros criados pelo usuário, com nome, expressão e unidade.
- `parametros_todos`: todos os parâmetros do design, inclusive os de cotas e features, com a feature que criou cada um.
- `timeline`: um item por passo, na ordem, com nome, tipo, se está suprimido e o componente. Sketches trazem plano, transformação, pontos, curvas, restrições, cotas (com o parâmetro e a expressão) e perfis (com área, centroide e as curvas de cada laço). Features trazem as entradas (perfil, operação, extensões, arestas, faces, corpos, planos, quantidades e distâncias de padrões) e os corpos resultantes.
- `corpos_apos` em cada passo: volume, área, centro de massa e caixa envolvente de cada corpo depois daquele passo. É o gabarito para conferir a reconstrução passo a passo.
- `corpos_final`, `grupos_timeline` e `avisos`.

Convenções:

- Comprimentos em mm, áreas em mm², volumes em mm³, ângulos em graus. O campo `valor_interno` de cada parâmetro está na unidade da API do Fusion (cm ou radianos).
- Faces e arestas são descritas por geometria: o ponto médio, o início e o fim de uma aresta; um ponto, a normal e a área de uma face. É assim que a reconstrução reencontra a mesma aresta em outro CAD.
- Operações seguem o enum do Fusion: 0 junta, 1 corta, 2 intersecta, 3 corpo novo, 4 componente novo.
- O campo `lido_em` diz em que estado o passo foi lido. As entradas de uma feature só existem antes dela, então features são lidas com o marcador antes do passo, e sketches depois.
- Atributos que o Fusion não deixou ler ficam em `_erros`, sem derrubar o resto do passo.

## Limites conhecidos

- Recursos sem histórico (Direct Modeling), T-Splines (Form) e corpos importados não têm receita para extrair.
- A posição das ocorrências (`transform`) não é lida no estado anterior ao passo; aparece nos passos seguintes.
- O script foi testado num único design até agora: `Class_ Block (parametric generator) v9`, do projeto Probatio Backup (47 passos, Fusion 2706.1.17).

## Estrutura

```
FusionTimelineExport/
  FusionTimelineExport.py        o script
  FusionTimelineExport.manifest  o manifesto que o Fusion lê
README.md
```
