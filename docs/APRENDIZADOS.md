# Aprendizados: do Fusion para o SolidCraft

Registro do que foi descoberto em 27/11/2026 ao tirar o `Class_ Block (parametric generator) v9` (Probatio, projeto Probatio Backup no Fusion) do formato fechado `.f3d` e reconstruí-lo no SolidCraft 0.51.1, primeiro à mão pelo MCP e depois com o conversor automático. Serve de manual para os próximos designs (os outros geradores paramétricos do Probatio, os 56 `.f3d` do Dropbox) e para quem for mexer no script ou no conversor.

## Resultado de referência

| Corpo | Fusion (mm³) | SolidCraft (mm³) | Diferença |
|---|---|---|---|
| `top` | 11.173,2784 | 11.173,2784 | 0 |
| `bottom` | 17.843,8165 | 17.843,8433 | 0,027 mm³ (0,00015%), só na folga do OffsetFaces1 |

Os 47 passos da timeline conferem um a um (volume de cada corpo depois de cada passo, tolerância relativa de 1e-4). O conversor automático chega ao mesmo resultado que a tradução manual. O `roteiro.json` gerado reproduz a peça sozinho com `solidcraft-cli run`.

## O fluxo que funcionou

1. No Fusion, abrir o design (pode ser somente leitura) e rodar o script `FusionTimelineExport` (Shift+S). Ele grava `~/fusion-timeline-export/<design>/timeline.json` e `modelo.step`.
2. Rodar o conversor: `uv run --with mcp python conversor/fusion2solidcraft.py "<pasta da exportação>"`. Ele abre um SolidCraft sem janela, roda tudo, compara com o Fusion e grava em `<pasta>/solidcraft/` o roteiro, o relatório, o `.sc` e o STEP.
3. Ler `relatorio.md`: cada passo com o volume do Fusion e do SolidCraft, e os avisos de tradução. Quando um passo não confere, todos os seguintes costumam ficar deslocados do mesmo valor; o primeiro passo que difere é o que precisa de atenção.
4. Para assistir no app: abrir o SolidCraft, ligar Preferences > Assistant > Agents through MCP > "Let AI agents connect" e abrir o `modelo.sc`, ou reconstruir pelo MCP de uma sessão do Claude Code (o MCP encontra o app aberto sozinho).

## O script de extração (FusionTimelineExport)

### O que a API do Fusion exige

- As entradas de uma feature (perfil de uma extrusão, arestas de um fillet, faces de um shell, corpos participantes) só existem no estado anterior a ela. Lidas com o marcador depois do passo, o Fusion responde `RuntimeError: 3 : Didn't roll editing feature back`. O script rola o marcador para antes de cada feature (`rollTo(True)`), lê as entradas, rola para depois (`rollTo(False)`) e mede os corpos. Sketches são lidos depois do próprio passo, porque só existem a partir dele.
- O `hasattr` do Python repassa exceções que não sejam `AttributeError`; com propriedades da API que levantam `RuntimeError`, uma feature inteira caía. O script usa `getattr` dentro de `try` e anota o erro de cada atributo em `_erros`, sem derrubar o resto.
- A API trabalha em cm e radianos. O JSON converte para mm, mm², mm³ e graus, e guarda o valor original em `valor_interno`.
- Coleções da API têm `count` e `item(i)`; vetores como `BRepBodyVector` são iteráveis e precisam de `list()`.
- Um script do Fusion é recarregado a cada execução; basta editar o `.py` e rodar de novo. A pasta de scripts no macOS é `~/Library/Application Support/Autodesk/Autodesk Fusion 360/API/Scripts/` (o repositório está ligado lá por link simbólico).

### Versão 2 do formato (descoberta de propriedades)

A versão 1 lia uma lista fixa de atributos e perdeu três coisas: as faces do OffsetFaces, as linhas ligadas pelas cotas de ângulo e a linha do eixo das revoluções. A versão 2 (`fusion-timeline-export/2`) descobre por introspecção todas as propriedades que a classe SWIG da API declara (`isinstance(v, property)` no `__mro__`), menos uma lista negra de propriedades grandes ou circulares, até a profundidade 2. Também grava a geometria no espaço do modelo de toda entidade de sketch referenciada (`inicio_mundo`, `fim_mundo`, `centro_mundo`), o que permite achar uma linha mesmo quando o id não existe (geometria projetada, outro estado da timeline). A versão 2 ainda não foi rodada no Fusion; o conversor tem regras de reserva para os dados da versão 1.

### Lacunas conhecidas da extração

- Sentido dos padrões retangulares: o JSON traz a aresta ou o eixo de referência, não o sentido efetivo. Com 1 bloco isso não aparece. Conferir exportando o design com `width_blocks = 2` e `length_blocks = 2`.
- Componentes e juntas: são exportados, mas o conversor ainda põe todos os corpos numa peça só.
- Sketches com graus de liberdade abertos no Fusion (o `snap` tinha 2) não trazem as relações que faltam; a geometria exata resolve.

## Regras de tradução para o SolidCraft

### Sketches

- **Plano com a mesma origem e os mesmos eixos do Fusion.** `sketch.create` aceita `plane: {origin, x_dir, y_dir}`. Assim as coordenadas do sketch passam sem conversão, e o problema de uma linha "horizontal" do Fusion virar "vertical" no SolidCraft desaparece. Quando o plano coincide com XY, XZ ou YZ (mesmos eixos), usa-se o nome. Convenções do SolidCraft: XY tem x = +X e y = +Y; XZ tem x = +X e **y = -Z**; YZ tem x = +Y e y = +Z.
- **Geometria primeiro, com as coordenadas exatas; relações depois.** Assim a forma sai certa mesmo quando o sketch do Fusion não estava totalmente definido, e as restrições e cotas só confirmam o que já está desenhado. Restrição ou cota recusada fica registrada e o resto segue.
- **O SolidCraft cria restrições sozinho ao desenhar.** Um ponto que cai exatamente na origem ou em outro ponto fica preso a ele (`connect`, padrão true). Na tradução manual isso prendeu o centro de um quadrado na origem, quando no Fusion ele era amarrado a um furo de pino; com 2 blocos as duas versões dariam peças diferentes. Desenhar fora dos pontos notáveis e amarrar depois, quando a intenção for outra.
- **A primeira cota de comprimento pode escalar o sketch inteiro** (`scale_sketch`, ligado pela preferência do app). O conversor manda `scale_sketch: false`.
- **Arcos:** `sketch.arc.center_point` com centro, início e fim, no sentido anti-horário, que é o sentido dos arcos do Fusion vistos pela normal do sketch.
- **Curvas projetadas (referência) do Fusion:** entram como curvas normais quando algum perfil usado as tem no laço (elas cortam regiões, como no `skirt`), e como construção nas outras vezes. Curvas duplicadas (o Fusion às vezes projeta a mesma aresta duas vezes) entram uma vez só.
- **Elementos que nenhuma feature usa ainda podem ser usados depois** (o quadrado de 6 mm do sketch `holes` só é usado no passo 22). Traduzir o sketch inteiro.
- **Cotas:** `SketchLinearDimension` com orientação 1 é horizontal e 2 é vertical; 0 é alinhada. `SketchOffsetDimension` vira uma cota entre a linha e a outra entidade. Cotas de ângulo precisam das duas linhas (versão 2). Uma cota que o sketch já determina é recusada; no MCP há `if_redundant: "driven"`.
- **Expressões com parâmetros de modelo do Fusion** (por exemplo `d104`) não existem no SolidCraft: o conversor troca o nome pela expressão do parâmetro, recursivamente.

### Escolha de perfis

- Escolher por índice não é estável entre os dois programas. O conversor chama `sketch.inspect` depois de cada sketch, que devolve área e centroide de cada perfil (`profiles[].area_mm2`, `centroid_sketch`), e casa com área e centroide do perfil do Fusion. Como os planos têm os mesmos eixos, os centroides são comparáveis direto. Escolhe por índice com `exact_regions: true`.
- Reservas, nesta ordem: as curvas do laço externo (`profiles: [{curves: [...]}]`) e o centroide como ponto. Atenção: **o centroide de um anel cai fora dele**. No sketch `handle`, o centroide do meio-anel caiu dentro do meio-disco já cortado, e a Revolve2 "funcionou" sem remover nada. Por isso a escolha por área e centroide vem primeiro.
- Dois perfis com o mesmo contorno (os meios-discos acima e abaixo de uma linha) tornam a escolha por curvas ambígua; o SolidCraft avisa ("add a curve that tells them apart").

### Features

| Fusion | SolidCraft | Observações |
|---|---|---|
| ExtrudeFeature, distância | `solid.extrude` `distance` | Distância negativa funciona como no Fusion (`-height / 2 + 10 mm`). Operações: 0 join, 1 cut, 2 intersect, 3 new. |
| Extrude simétrica | `direction: "symmetric"` | No SolidCraft a distância é o total; no Class Block o Fusion também usava o total. Se `isFullLength` vier falso, usar `convention: "legacy_per_side"`. |
| Extrude até face | `to: [ponto na face]` | Usado na Extrude4 suprimida. |
| RevolveFeature | `solid.revolve` | O sentido do ângulo é o mesmo do Fusion (`-90 deg` traduz direto). Eixo: geometria da linha (v2) ou, na v1, a única linha reta do laço do perfil. |
| FilletFeature | `solid.fillet` | Arestas pelo ponto médio. Passar `body` evita pegar a aresta de outro corpo no mesmo lugar. |
| ChamferFeature | `solid.chamfer` | Distância e ângulo de 45° viram distância igual. |
| ShellFeature | `solid.shell` | Face pelo ponto; `insideThickness` vira `thickness`. |
| MirrorFeature | `solid.mirror` | Espelhar features de corte aplica o corte espelhado (não cria corpo). Espelhar features que criam corpo, ou corpos, cria corpo novo com nome automático (`Body3`, `snap3 (2)`): renomear. |
| RectangularPatternFeature | `solid.pattern.rectangular` | Contagem aceita parâmetro (`length_blocks`). Padrão 1 × 1 é aceito e não muda nada. Sentido: ver lacunas. |
| CombineFeature | `solid.combine` | `isKeepToolBodies` vira `keep_tools`. |
| MoveFeature | `solid.move` `matrix` | Matriz 4 × 4 do Fusion, linha a linha, translação em cm: multiplicar por 10. |
| CopyPasteBody | `solid.move` `copy: true` | Renomear a cópia. |
| OffsetFacesFeature | `solid.offset_face` | Precisa das faces (v2). Reserva da v1: se o passo anterior é um Combine que corta mantendo as ferramentas, repetir o corte com `offset` (folga); diferença de 0,027 mm³ nos cantos. |
| ConstructionPlane deslocado | `construct.plane.offset` | Face pelo ponto (`{face: [x,y,z]}`, sem `body`). |
| Occurrence, Joint | (nada ainda) | Os corpos ficam numa peça só; a junta Slider 1 tinha deslocamento 0. |
| Feature suprimida | criar e depois `timeline.suppress` | Fica na timeline como no Fusion. |

### Nomes

- Corpos criados recebem o nome do Fusion, casados pela caixa envolvente (vários corpos novos num passo só, como no espelho).
- O Fusion repete nomes em componentes diferentes (`Extrude1`, `Extrude4`, `Extrude5`); o SolidCraft exige nomes únicos. O conversor acrescenta o componente: `Extrude4 (bottom)`.
- **Nomes reservados no SolidCraft:** XY, XZ, YZ, Top, Front, Right (o plano de construção `top` do Fusion vira `top (raiz)`).

## O SolidCraft pelo MCP

- O MCP vem dentro do app (`/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli mcp`). Sem o app aberto ele trabalha sem janela; com o app aberto e a opção de agentes ligada, os comandos aparecem na tela. Se o app mostrar a tela inicial (menu File/Start), o design está atrás: Esc ou "Back to Untitled".
- Por segurança, só salva em pastas autorizadas (`--allow-path`) ou na pasta de um design aberto ou salvo na sessão. Com o design salvo pelo app no Dropbox, `save` sem caminho grava no mesmo arquivo.
- `batch` é tudo ou nada e aceita `expect` (volume, número de corpos, caixa) para conferir no mesmo comando. Um corte que erra o alvo "dá certo" sem remover nada: só o volume medido prova.
- `body_topology` com `faces: "cylinders"` mostra onde ficou cada furo (volume não prova posição).
- As skills oficiais (`skill_reference`: `solidcraft-modeling`, `solidcraft-editing`, `solidcraft-checking`, `solidcraft-mechanisms`) trazem as armadilhas conhecidas; vale ler antes de modelar.
- `sketch.inspect` devolve perfis com área e centroide, ids de curvas e pontos, restrições e graus de liberdade.
- Cor: `appearance.assign {bodies, color: "#rrggbb", name, pbr: {metallic, roughness, dielectric_ior}}`. A tampa `top` do `converted.sc` usa o vermelho do Probatio, `#c43527`.

## Rodada com outros designs (27/11/2026, script v2)

Filipe exportou mais seis designs com o script v2: `block-four-fingerjoysticks`, `Button_Hall_2.0_Parametric v7`, `Class_ Base (parametric generator) v6`, `Class_ Base (parametric generator) v2026`, `Instance_ Base 3x3 3mm v22` e `4 DoF Joystick`. Nenhum passo deu erro de leitura. O que a rodada ensinou:

- **O script v2 cumpriu o que prometia.** O eixo das revoluções veio com geometria, as cotas de ângulo com as duas linhas, as faces do OffsetFaces num campo que a lista fixa não conhecia (`inputFaces`), e os padrões com o vetor de direção efetivo (`directionOne`, `directionTwo`). Os vetores confirmaram os sentidos escolhidos à mão no Class Block.
- **Avisos de "atributos não lidos" em Occurrence e Joint são ruído:** são propriedades de componentes que o Fusion não expõe no estado anterior ao passo. O script agora deixa esses casos só em `_erros` e, em compensação, põe nos avisos as mensagens de saúde que o próprio Fusion dá para um passo (referência perdida, cálculo que falhou).
- **Problemas no próprio design do Fusion aparecem na exportação.** O `Class_ Base v2026` tem sketches com o plano perdido ("The sketch plane is lost, Cache is used"), padrões sem a feature de origem e um Combine com as ferramentas perdidas ("Compute Failed"); os atributos que não puderam ser lidos (`profile` da Extrude9, Extrude12 e Extrude5, `targetBody` do Combine1) são consequência disso. O `Button_Hall v7` tem um plano (Plane2) com referência perdida, mas converte inteiro.
- **Parâmetros do usuário fora de ordem:** o Fusion aceita um parâmetro citar outro definido depois (`length = outerLength`); o SolidCraft não. O conversor cria os parâmetros em ordem de dependência.
- **Separador de argumentos:** o Fusion escreve `max(3; x)`; o conversor troca `;` por `,`.
- **Nomes de corpo repetidos entre componentes** (três `Body1` no Button_Hall): quando um nome aparece em mais de um componente, o corpo vira `Body1 (Ring)`.
- **Padrão por extensão:** `patternDistanceType` 0 quer dizer que a distância é o comprimento total ocupado pelas cópias; 1 é o espaçamento entre cópias. O SolidCraft quer o espaçamento: `distância / (quantidade - 1)`.
- **Atravessar tudo para o lado negativo:** `ThroughAllExtentDefinition` com `isPositiveDirection: false` vira `direction: "negative"`.
- **Corpos participantes:** quando o Fusion restringe uma extrusão a alguns corpos (`participantBodies`), o corte vale só para eles; sem isso o conversor cortava todos os corpos do componente.
- **Extrusão a partir de face:** o perfil pode ser uma face plana do modelo (`profile` com `ref: face`); vira `face` e `face_body`. Início deslocado (`OffsetStartDefinition`) vira `start_offset`.
- **Kernel do SolidCraft recusa deslocar faces com vizinhas curvas** ("no certified bound"). Quando isso acontece no OffsetFaces depois de um Combine que corta mantendo as ferramentas, o conversor usa a alternativa do corte com folga.
- **Nomes de sketch repetidos entre componentes** (dois `Sketch8` no Class_ Base): o conversor guarda curvas, pontos e perfis pelo nome único do SolidCraft, e uma referência do Fusion (que só traz o nome) aponta para o sketch mais recente com aquele nome. As curvas que contam como usadas por perfis são procuradas só até o próximo sketch com o mesmo nome.
- **A mesma linha duas vezes no sketch**, uma projetada (desenhada como construção) e outra desenhada de verdade fechando um perfil: entre duplicatas, se qualquer uma for curva de verdade, a desenhada é de verdade. Antes, a primeira (a de construção) vencia e o perfil sumia; foi isso que travou a Extrude2 do Class_ Base.
- **Componentes inseridos de fora** (`Component Insert`, como o joystick R400B-M4 e as placas Arduino no `4 DoF Joystick`) não têm histórico para reconstruir; precisariam vir como STEP.

Situação depois da rodada:

| Design | Passos que conferem | Primeiro problema |
|---|---|---|
| Class_ Block v9 | 47 de 47 | nenhum |
| block-four-fingerjoysticks | 55 de 55 | nenhum |
| Button_Hall_2.0_Parametric v7 | 34 de 34 | nenhum |
| Class_ Base v6 | 50 de 50 | nenhum |
| Instance_ Base 3x3 3mm v22 | 50 de 88 | Combine1: o corpo `Bottom` do Fusion não aparece |
| Class_ Base v2026 | 20 de 83 | Extrude9: perfil ilegível por referência perdida no próprio Fusion |
| 4 DoF Joystick | 47 de 79 | componente inserido de fora (R400B-M4) |

## Conversão completa: componentes, juntas, aparências e variantes (formato 3)

O script v3 acrescenta ao JSON, depois da timeline:

- `montagem`: cada ocorrência no estado final, com componente, caminho, pai, posição no mundo e no pai (`transform_mundo`, `transform_no_pai`, matriz 4 × 4 linha a linha, translação em mm), se está fixa (`fixa`), se é um componente inserido de fora (`referenciada`) e se está visível.
- `aparencias`: para cada corpo, o nome da aparência, a primeira cor dela (`#rrggbb`), a opacidade e o material.
- `variantes`: o script troca parâmetros do usuário, mede todos os corpos no próprio Fusion, anota os passos que ficaram com erro e restaura os valores originais, sem salvar. As variantes vêm de `~/fusion-timeline-export/variantes.json` (chave com o nome do documento, ou `"*"` para todos; cada variante é um objeto `{"parâmetro": "expressão"}`). Sem o arquivo, cada parâmetro inteiro sem unidade entre 1 e 20 é testado com o valor + 1, no máximo quatro.

Exemplo de `variantes.json`:

```json
{
  "Class_ Block (parametric generator) v9": [
    {"width_blocks": "2", "length_blocks": "2"},
    {"height": "70 mm"}
  ]
}
```

O conversor ganhou três fases depois da geometria:

1. **Montagem.** Cria cada componente do Fusion (`component.create`) e leva para dentro dele as features e os corpos (`component.move_features`, que mantém o histórico). Depois fixa e posiciona as ocorrências como no Fusion (`occurrence.ground`, `occurrence.move` com `to_matrix`), recria as juntas mantendo as peças onde estão (`joint.as_built`, com o referencial da junta do Fusion: origem, eixo primário como z e secundário como x; limites de deslizamento em mm e de rotação em graus) e os grupos rígidos (`joint.rigid_group`). Tipos de junta do Fusion: 0 rígida, 1 revoluta, 2 deslizante, 3 cilíndrica, 4 pino e rasgo, 5 planar, 6 esférica.
2. **Aparências.** `appearance.assign` com a cor e o nome da aparência de cada corpo.
3. **Variantes.** Aplica os mesmos valores que o Fusion mediu (`parameters.change` num `batch` com `coalesce_parameters`), compara os volumes e restaura.

O que se aprendeu nesta etapa:

- **O SolidCraft não deixa uma feature de um componente operar sobre corpos de outro** ("Combine1 works on bodies that would be split between components"); o Fusion deixa. No Class Block e no block-four-fingerjoysticks, o Combine1 da base corta com os ganchos da tampa. Nesses casos o conversor move só os corpos para os componentes (`component.move_bodies`, com os corpos que existem no fim da timeline) e o histórico fica na raiz. Nos designs sem esse cruzamento (Button_Hall, Class_ Base), cada componente leva o próprio histórico.
- A junta Slider 1 do Class Block (origem no vértice da tampa, eixo z para cima, limite mínimo 0) é recriada como `slider` entre `top:1` e `bottom:1`.
- A montagem não muda nenhum volume (conferido em todos os designs).

## Variantes da conversão manual e formato 4 (27/11/2026)

O formato 4 grava em `origem_ref` de qual face, aresta ou plano veio cada ponto ou curva projetada. No Class Block ele mostrou que o gancho (`snap`) se prende à aresta inferior da parede interna da tampa e que a pega (`handle`) tem o centro no ponto médio da aresta superior da face lateral, com o eixo das revoluções sobre essa aresta.

Testando a conversão manual (`converted.sc`) com as variantes que o Fusion mediu, apareceram dois defeitos que o valor original não mostra:

- **Perfil escolhido por ponto fixo não acompanha a geometria.** As revoluções da pega escolhiam o perfil por `{"point": [0, 52]}`. Com `height = 70 mm` o perfil sobe, o ponto cai fora dele e o corte some sem erro nenhum (a tampa ficou 860 mm³ maior). A correção é escolher o perfil pelas curvas e pelo lado de cada uma: `{"type": "sided_curves", "loops": [[{"curve": "l1", "side": "right"}, {"curve": "c1", "side": "inside"}]]}` (`timeline.edit` aceita isso em `profiles`). Regra: perfil de feature que pode se mover com parâmetro vai por curvas, nunca por ponto.
- **Sketch subrestrito muda de forma quando outro parâmetro muda.** O `snap` tinha 2 graus de liberdade (o arco `a2` e o arco `a4` livres em z). O Fusion também deixa esses graus livres, mas o solver dele só translada o desenho; o do SolidCraft acomoda os arcos de outro jeito e o gancho muda 0,01 mm. A correção é cotar o que sobrou com o valor que o Fusion resolveu (`a1.start` a `a2.center` = 2,640513 mm e `a1.start` a `a4.center` = 4,420796 mm, ambos em `distance_y`), até `dof 0`. Regra: todo sketch convertido termina com `dof 0`, completando com cotas nos valores do Fusion.

Com as duas correções, a tampa bate exatamente com o Fusion nas duas variantes (13.837,243 e 32.573,278 mm³). O fundo bate com altura 70 (diferença de 0,02 mm³), mas no 2 × 2 fica 70 mm³ abaixo. Pela diferença de centro de massa, o que falta fica em z ≈ 2,4, na moldura `skirt` em volta do encaixe do ímã: esse sketch só se prende ao resto por uma coincidência de canto, e os perfis que o Fusion escolhe com 2 blocos não dá para deduzir só da exportação 1 × 1. O caminho é exportar a timeline inteira com o Fusion já em 2 × 2 e comparar passo a passo.

**Exportação em 2 × 2 (formato 4, rodada no Fusion com `width_blocks = length_blocks = 2`).** Comparando passo a passo, a versão manual e o Fusion coincidem em todos os passos menos o Extrude9. A causa é um defeito do próprio modelo: as molduras `skirt` (piso) e `skirt_side` (parede) cercam o encaixe do ímã e os furinhos, mas estão presas a eles por um único canto (coincidência com o canto projetado do quadrado). Em 2 × 2, o encaixe vai para o primeiro bloco, em (25, −25), o canto é arrastado e o resto do desenho fica; o Fusion estica o retângulo e duas linhas viram diagonais (a moldura do piso passa de 92 para 174 mm²). Decisão de Filipe: corrigir a intenção. As duas molduras agora têm `dof 0`, com tamanhos nos valores do Fusion e posição a partir do centro do encaixe (`( width_blocks * 50 ) * 1 mm / 2 - 25 mm` em x; o mesmo com `length_blocks` em y, para baixo). Em 1 × 1 nada muda; em 2 × 2 o fundo fica 70 mm³ abaixo do Fusion, de propósito. Lição: exportar com outro valor de parâmetro revela sketches subrestritos que o valor original esconde; um sketch preso por um só ponto é sinal de alerta.

**Componentes e junta na versão manual.** `component.move_features` recusa mover o histórico enquanto o `Combine1` cortar o fundo com os ganchos da tampa (corpos de dois componentes), mesmo deixando os Combine na raiz. Os corpos foram com `component.move_bodies`; o histórico fica na raiz, e as variantes continuam iguais. A junta `Slider 1` foi recriada com `joint.as_built` (slider, `a = top:1`, `b = bottom:1`, origem (23, 23, 38), limite [0, ∞)). Armadilha: com o eixo z = (0, 0, 1) o sentido positivo desceu a tampa; `joint.edit` com `flip` vira a tampa de cabeça para baixo. O certo foi recriar a junta com z = (0, 0, −1): +30 mm abre a tampa e −5 mm fica preso em 0, como no Fusion. Sempre testar a junta com `joint.drive` e medir as caixas.

Os scripts usados na conversão manual (clientes MCP em Python que abrem o `.sc` sem janela, editam e medem) ficaram fora deste repositório, numa cópia de segurança pessoal.

Para medir passo a passo uma variante no SolidCraft: abrir o `.sc` sem janela, aplicar os parâmetros com `coalesce_parameters`, e para cada posição `timeline.roll_to {"position": i}` seguido de `measure {"summary": true}`. Foi assim que a pega apareceu: Revolve1, Revolve2 e Mirror9 não mudavam o volume com altura 70.

## Do JSON para código: Replicad (27/11/2026)

O Class Block também foi reescrito em Replicad (OpenCascade no navegador), no editor paramétrico do Probatio, a partir da mesma timeline. Os testes comparam o volume de cada peça com os `corpos_apos` do Fusion em pontos intermediários da timeline, com tolerância relativa de 5 × 10⁻⁵, nas variantes 1 × 1, altura 70 e 2 × 2. O que valeu registrar:

- **Fillet + Shell** de uma caixa com cantos de raio 2 e parede 2 é uma caixa arredondada menos uma caixa interna de cantos vivos (raio `2 - thickness`). Dá o volume exato do Fusion.
- **Revolve de meio disco 90° em torno do diâmetro** é um quarto de esfera: a pega inteira (Revolve1, Revolve2 e Mirror9) vira o corte de uma esfera de raio 9 centrada na aresta superior.
- **Arcos de sketch:** no SolidCraft, cada arco vai de início a fim no sentido anti-horário. Para traduzir, calcular o ponto médio do arco nesse sentido e usar `threePointsArcTo`. Conferir pela área do perfil (o gancho tem 23,7651 mm²; o sentido errado dá 2,78).
- **`Drawing.offset` do Replicad não é confiável para perfis com segmentos muito curtos:** o mesmo perfil do gancho deu 26,50 mm² numa posição e 13,30 em outra, inclusive na origem. `sketchFaceOffset(face, d)`, que usa o offset de face do OpenCascade, deu o mesmo valor em todas as posições.
- **Rodar o OpenCascade no vitest (Node):** importar `replicad-opencascadejs/src/replicad_single.js` e passar `locateFile` com o caminho do `.wasm` resolvido por `createRequire`; o arquivo de teste leva `// @vitest-environment node`.
- **Um `trace(step, part, shape)` no construtor** permite medir o modelo depois de cada grupo de features e comparar com o Fusion; foi assim que o erro do offset apareceu (o fundo perdia 15 mil mm³ num passo só).
- **Conferir `suprimido` antes de traduzir.** O furo `customisable` (`Extrude4` da tampa) está suprimido no Fusion; no Replicad ele foi construído por engano e tirava 0,02 mm³, a única diferença que sobrou na tampa. Saiu do Replicad e foi suprimido também no `.sc`. Uma diferença pequena e constante entre os volumes é pista de feature que existe de um lado e não do outro.

Na mesma rodada, a moldura da parede (`skirt_side`) no SolidCraft passou a subir com `height`: a cota que fixava o retângulo em z = 8 mm virou `height / 2 - thickness - 18 mm`, porque o encaixe lateral do ímã fica em `height / 2 - 6 mm`.

## O que o Class Block é (para ler a timeline)

- `bottom` (base) e `top` (tampa): blocos de `width_blocks × 50` por `length_blocks × 50` mm, cortados na altura `height / 2 + 10 mm`, com quinas arredondadas de 2 mm e paredes de `thickness`.
- `holes`: no fundo da base, 4 rebaixos de 12,5 mm (padrão por bloco), 4 furos de pino `pinhole` e um rebaixo quadrado de 6 mm.
- `handle`: pegadas esféricas no meio das arestas superiores da tampa, dos dois lados.
- `customisable`: furinho de `customisable_rectangle` no topo, suprimido.
- `snap`: gancho de encaixe, copiado para os quatro lados; os encaixes são cortados na base com folga de 0,1 mm e os ganchos juntados à tampa.
- `holesWithMagnets`: o padrão do fundo repetido na parede frontal interna (ímãs laterais).
- `skirt` e `skirt_side`: molduras de `elevation_bottom_height` e `elevation_side_height` em volta dos furos de pino, com um chanfro de 1 mm.
- `sideHoles` e `Sketch4`: sketches que nenhuma feature usa.

## Estado e próximos passos (27/11/2026)

Feito:

- Script no formato 4, rodado no Class Block em 1 × 1 e em 2 × 2; os outros seis designs estão no formato 2 (`~/fusion-timeline-export/`).
- Class Block convertido à mão no SolidCraft, com componentes, junta, cor e as correções de vínculo; confere com o Fusion em 1 × 1, altura 70 e 2 × 2 (exceto a correção intencional das molduras).
- Class Block reescrito em Replicad no editor paramétrico do Probatio (repositório `probatio-parametric-editor`, pull request #1), com testes de volume contra as timelines do Fusion.
- Conversor automático: quatro designs com todos os passos conferidos no valor original (ver README).

Próximos passos:

- Levar para o conversor automático as regras desta rodada: perfis escolhidos por curvas e lados (`sided_curves`) em vez de pontos, sketches completados até `dof 0` com os valores do Fusion, e as projeções com vínculo do formato 4. Depois, conferir as variantes do Class Block com o conversor.
- Reexportar os outros designs no formato 4, cada um também com outro valor de parâmetro, para achar sketches subrestritos.
- Converter os outros geradores do Probatio (Class_ Base v6, Button_Hall, block-four-fingerjoysticks), à mão ou pelo conversor, e levá-los ao editor em Replicad do mesmo jeito.
- Resolver os três designs que param no meio: `Instance_ Base 3x3 3mm v22` (corpo que muda de componente no Combine1), `Class_ Base v2026` (referências perdidas no próprio Fusion) e `4 DoF Joystick` (componentes inseridos de fora).
