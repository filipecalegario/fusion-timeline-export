"""fusion2solidcraft: reconstroi no SolidCraft a timeline exportada pelo FusionTimelineExport.

Uso:
    uv run --with mcp python fusion2solidcraft.py <pasta da exportacao> [--sem-restricoes]

A pasta da exportacao e a que o FusionTimelineExport criou (com timeline.json). O conversor
abre um SolidCraft sem janela (solidcraft-cli mcp --headless), roda os comandos um a um,
mede os corpos depois de cada passo da timeline e compara com os volumes que o Fusion
registrou. Saida em <pasta>/solidcraft/:

    roteiro.json     os comandos que deram certo, na ordem (reproduz com: solidcraft-cli run roteiro.json)
    relatorio.md     passo a passo: o que foi traduzido, avisos, volume Fusion x SolidCraft
    relatorio.json   o mesmo, para maquina
    modelo.sc        o design reconstruido
    modelo.step      a geometria final

Regras de traducao (aprendidas reconstruindo o Class_ Block do Probatio a mao, em 27/11/2026):
- cada sketch e criado num plano com a mesma origem e os mesmos eixos do sketch do Fusion, entao
  as coordenadas passam sem conversao (XY, XZ ou YZ nomeados quando os eixos coincidem);
- a geometria entra primeiro, com as coordenadas exatas; restricoes e cotas vem depois, como
  extras: a que o SolidCraft recusar e registrada e o resto segue;
- curvas projetadas (referencia) entram como curvas normais quando algum perfil usado as tem no
  laco (elas cortam regioes), e como construcao nas outras vezes;
- perfis sao escolhidos pelas curvas do laco externo, nao por indice;
- expressoes que citam parametros de modelo do Fusion (d104...) tem o nome trocado pela expressao;
- movimentos: matriz do Fusion em cm, convertida para mm;
- corpos criados recebem o nome do Fusion (casados pela caixa envolvente); nomes repetidos de
  features e sketches ganham sufixo com o componente.
"""

import asyncio
import json
import math
import os
import re
import sys

CLI = os.environ.get("SOLIDCRAFT_CLI", "/Applications/SolidCraft.app/Contents/MacOS/solidcraft-cli")
OPERACOES = {0: "join", 1: "cut", 2: "intersect", 3: "new", 4: "new"}
TOL_VOLUME = 1e-4  # relativa; abaixo disso o passo bate com o Fusion


# ---------------------------------------------------------------------------- utilidades
def sub(a, b):
    return [a[i] - b[i] for i in range(3)]


def norma(v):
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v] if n > 1e-12 else v


def quase(a, b, tol=1e-6):
    return a is not None and b is not None and all(abs(a[i] - b[i]) < tol for i in range(len(a)))


def centro_caixa(c):
    return [(c["caixa_min"][i] + c["caixa_max"][i]) / 2 for i in range(3)]


def lista(x):
    if x is None:
        return []
    return x if isinstance(x, list) else [x]


def ordena_parametros(params):
    """Parametros do usuario em ordem de dependencia (o Fusion aceita citar um definido depois)."""
    nomes = {p["param"] for p in params}
    deps = {p["param"]: {n for n in re.findall(r"\b[A-Za-z_]\w*\b", p["expressao"] or "") if n in nomes and n != p["param"]}
            for p in params}
    feitos, saida = set(), []
    restantes = list(params)
    while restantes:
        prontos = [p for p in restantes if deps[p["param"]] <= feitos]
        if not prontos:  # ciclo: segue na ordem original
            prontos = restantes[:1]
        for p in prontos:
            saida.append(p)
            feitos.add(p["param"])
            restantes.remove(p)
    return saida


class Traducao:
    """Transforma o timeline.json num plano de passos; cada passo e uma lista de comandos."""

    def __init__(self, dados, com_restricoes=True):
        self.d = dados
        self.com_restricoes = com_restricoes
        self.parametros_usuario = {p["param"] for p in dados["parametros_usuario"]}
        self.parametros_modelo = {p["param"]: p["expressao"] for p in dados["parametros_todos"]
                                  if p["param"] not in self.parametros_usuario}
        self.nomes_usados = set()
        self.nome_sc = {}          # indice do passo do Fusion -> nome no SolidCraft
        # o Fusion repete nomes de sketch em componentes diferentes (dois "Sketch8" no Class_ Base):
        # tudo fica guardado pelo nome unico do SolidCraft, e a referencia do Fusion (so o nome)
        # aponta para o sketch mais recente com aquele nome
        self.sketches = {}         # nome do sketch no SolidCraft -> dados do sketch
        self.sketch_atual = {}     # nome do sketch no Fusion -> nome no SolidCraft (o mais recente)
        self.sketch_sc = {}        # nome no SolidCraft -> nome no SolidCraft (compatibilidade)
        self.mapa_curvas = {}      # (sketch SolidCraft, id Fusion) -> id SolidCraft (preenchido ao rodar)
        self.mapa_pontos = {}      # (sketch SolidCraft, ponto Fusion) -> ref SolidCraft
        self.feature_por_nome = {}  # nome Fusion -> nome SC (a mais recente)
        self.perfis_sc = {}        # nome do sketch no Fusion -> perfis do SolidCraft (sketch.inspect)
        self.planos_def = {}       # plano de construcao do Fusion -> (base, expressao, valor em mm)
        self.transf = {}           # sketch SolidCraft -> transformacao das coordenadas do Fusion
        self.planos_criados = set()  # planos de construcao do Fusion que existem no SolidCraft
        comps = {}
        for passo in dados["timeline"]:
            for b in passo.get("corpos_apos") or []:
                comps.setdefault(b["nome"], set()).add(b.get("componente"))
        self.nomes_repetidos = {n for n, c in comps.items() if len(c) > 1}

    def corpo(self, nome, componente):
        """Nome do corpo no SolidCraft: o do Fusion, com o componente quando o nome se repete."""
        if nome in self.nomes_repetidos and componente:
            return "%s (%s)" % (nome, componente)
        return nome

    def corpo_ref(self, ref, componente_padrao=None):
        return self.corpo(ref.get("nome") or ref.get("corpo"), ref.get("componente") or componente_padrao)

    # ---------------------------------------------------------------- expressoes e nomes
    def expr(self, p):
        """Expressao de um parametro exportado, com os parametros de modelo resolvidos."""
        if p is None:
            return None
        e = p["expressao"] if isinstance(p, dict) else str(p)
        e = e.replace(";", ",")  # o Fusion separa argumentos de funcao com ';' (max(3; x))
        for _ in range(10):
            novo = re.sub(r"\b([A-Za-z_]\w*)\b",
                          lambda m: "(" + self.parametros_modelo[m.group(1)] + ")"
                          if m.group(1) in self.parametros_modelo else m.group(1), e)
            if novo == e:
                break
            e = novo
        return e

    RESERVADOS = {"xy", "xz", "yz", "top", "front", "right", "origin", "x", "y", "z"}

    def nome_unico(self, nome, componente):
        n = nome or "passo"
        if n.strip().lower() in self.RESERVADOS:
            n = "%s (%s)" % (n, componente or "raiz")
        if n in self.nomes_usados:
            n = "%s (%s)" % (nome, componente or "raiz")
            k = 2
            while n in self.nomes_usados:
                n = "%s (%s %d)" % (nome, componente or "raiz", k)
                k += 1
        self.nomes_usados.add(n)
        return n

    # ---------------------------------------------------------------- sketches
    NOMEADOS = {"XY": ([1, 0, 0], [0, 1, 0]), "XZ": ([1, 0, 0], [0, 0, -1]), "YZ": ([0, 1, 0], [0, 0, 1])}
    NORMAL_EIXO = {"XY": 2, "XZ": 1, "YZ": 0}

    def plano_sketch(self, sk):
        """Plano do sketch no SolidCraft, preso ao que o move no Fusion sempre que possivel:
        plano de origem pelo nome; plano de construcao deslocado de um plano de origem como plano
        explicito com a origem em expressao (o sketch acompanha o parametro); plano de construcao
        apoiado em face pelo nome do plano criado no SolidCraft; sketch em face (o Fusion nao
        descreve a face) achado por raios na hora de rodar."""
        o, x, y = sk.get("origem"), sk.get("eixo_x"), sk.get("eixo_y")
        if o is None or x is None or y is None:
            return None
        ref = sk.get("plano") or {}
        for nome, (ex, ey) in self.NOMEADOS.items():
            if quase(o, [0, 0, 0]) and quase(x, ex) and quase(y, ey):
                return nome
        if ref.get("ref") == "ConstructionPlane":
            dfn = self.planos_def.get(ref.get("nome"))
            if dfn and dfn[0] in self.NORMAL_EIXO and dfn[1] and ref.get("nome") in self.planos_criados:
                k = self.NORMAL_EIXO[dfn[0]]
                origem = list(o)
                if abs(o[k] - dfn[2]) < 1e-6:
                    origem[k] = dfn[1]
                elif abs(o[k] + dfn[2]) < 1e-6:
                    origem[k] = "-(%s)" % dfn[1]
                return {"origin": origem, "x_dir": x, "y_dir": y}
            if dfn and ref.get("nome") in self.planos_criados:
                return {"_nomeado": self.feature_por_nome.get(ref.get("nome"), ref.get("nome"))}
            return {"origin": o, "x_dir": x, "y_dir": y}
        if not ref:
            return {"_face": True, "origin": o, "x_dir": x, "y_dir": y}
        return {"origin": o, "x_dir": x, "y_dir": y}

    def curvas_em_perfis_usados(self, nome_sketch, sk, inicio):
        """Ids das curvas que aparecem em lacos de perfis usados por features seguintes, ate o
        proximo sketch com o mesmo nome no Fusion."""
        usadas = set()
        for passo in self.d["timeline"][inicio + 1:]:
            if passo["tipo"] == "Sketch" and passo["nome"] == nome_sketch:
                break
            for pr in self.perfis_de(passo.get("dados") or {}):
                if pr.get("sketch") != nome_sketch:
                    continue
                for perfil in sk["perfis"]:
                    if perfil["indice"] == pr.get("indice"):
                        for laco in perfil["lacos"]:
                            for c in laco["curvas"]:
                                if c and c.get("id"):
                                    usadas.add(c["id"])
        return usadas

    @staticmethod
    def perfis_de(dados):
        return [p for p in lista(dados.get("profile")) if isinstance(p, dict) and p.get("ref") == "perfil"]

    def comandos_sketch(self, passo, nome):
        """Geometria do sketch. Devolve (comandos, extras): extras sao restricoes e cotas."""
        sk = passo["sketch"]
        nf = passo["nome"]
        self.sketches[nome] = sk
        self.sketch_atual[nf] = nome
        self.sketch_sc[nome] = nome
        pontos = {p["id"]: p for p in sk["pontos"]}
        usadas = self.curvas_em_perfis_usados(nf, sk, passo["indice"])
        cmds = []
        plano = self.plano_sketch(sk)
        if plano is None:
            return [], [], ["sketch sem origem ou eixos: nao traduzido"]
        cmds.append({"command": "sketch.create", "params": {"plane": plano, "name": nome}})
        avisos = []
        vistas = {}
        for c in sk["curvas"]:
            t = c["tipo"]
            construcao = bool(c.get("construcao")) or (bool(c.get("referencia")) and c["id"] not in usadas)
            xy = lambda pid: pontos[pid]["xyz"][:2] if pid in pontos else None
            assinatura = None
            if t == "SketchLine":
                a, b = xy(c["inicio"]), xy(c["fim"])
                assinatura = ("L",) + tuple(sorted([tuple(round(v, 6) for v in a), tuple(round(v, 6) for v in b)]))
                cmd = {"command": "sketch.line", "params": {"points": [a, b], "construction": construcao}}
            elif t == "SketchCircle":
                cmd = {"command": "sketch.circle.center",
                       "params": {"center": xy(c["centro"]), "radius": c["raio"], "construction": construcao}}
                assinatura = ("C", tuple(round(v, 6) for v in xy(c["centro"])), round(c["raio"], 6))
            elif t == "SketchArc":
                cmd = {"command": "sketch.arc.center_point",
                       "params": {"center": xy(c["centro"]), "start": xy(c["inicio"]), "end": xy(c["fim"]),
                                  "construction": construcao}}
                assinatura = ("A", tuple(round(v, 6) for v in xy(c["centro"])),
                              tuple(round(v, 6) for v in xy(c["inicio"])), tuple(round(v, 6) for v in xy(c["fim"])))
            else:
                avisos.append("curva %s (%s) nao traduzida" % (c["id"], t))
                continue
            origem = c.get("origem_ref") if c.get("referencia") else None
            proj = self.ref_projecao(origem)
            if proj is not None:
                # projecao de verdade, com vinculo: acompanha a aresta quando o modelo muda
                cmd = {"command": "sketch.project", "params": {"refs": [proj], "construction": construcao},
                       "_reserva": cmd}
            if assinatura in vistas:  # curva duplicada (projecao repetida): desenha uma vez so
                primeira = vistas[assinatura]
                if not construcao and primeira["params"].get("construction"):
                    # a mesma linha existe como projecao (construcao) e como curva desenhada que fecha
                    # um perfil: a desenhada vence, senao o perfil some (Sketch8 do Class_ Base)
                    primeira["params"]["construction"] = False
                    if primeira.get("_reserva"):
                        primeira["_reserva"]["params"]["construction"] = False
                cmd = {"_alias": primeira["_curva"]["id"]}
            else:
                vistas[assinatura] = cmd
            cmd["_curva"] = c
            cmds.append(cmd)
        nas_curvas = {c.get(k) for c in sk["curvas"] for k in ("inicio", "fim", "centro")}
        for pt in sk["pontos"]:
            if pt.get("referencia") and pt["id"] not in nas_curvas:
                proj = self.ref_projecao(pt.get("origem_ref"))
                if proj is not None:
                    cmds.append({"command": "sketch.project", "params": {"refs": [proj]}, "_ponto": pt})
        extras = self.extras_sketch(sk) if self.com_restricoes else []
        return cmds, extras, avisos

    def ref_projecao(self, origem):
        """Referencia do sketch.project para a origem exportada de uma entidade projetada."""
        if not isinstance(origem, dict):
            return None
        if origem.get("ref") == "aresta" and origem.get("ponto_medio"):
            return {"edge": origem["ponto_medio"]}
        if origem.get("ref") == "vertice" and origem.get("ponto"):
            return {"vertex": origem["ponto"]}
        if origem.get("sketch") and origem.get("id"):
            outro = self.sketch_atual.get(origem["sketch"])
            if outro:
                return {"_sketch_fusion": outro, "_id_fusion": origem["id"]}
        return None

    def extras_sketch(self, sk):
        """Restricoes e cotas do Fusion como comandos do SolidCraft (refs resolvidas ao rodar)."""
        extras = []
        mapa_r = {
            "HorizontalConstraint": ("sketch.constraint.horizontal", ["line"], "line"),
            "VerticalConstraint": ("sketch.constraint.vertical", ["line"], "line"),
            "HorizontalPointsConstraint": ("sketch.constraint.horizontal", ["pointOne", "pointTwo"], "points"),
            "VerticalPointsConstraint": ("sketch.constraint.vertical", ["pointOne", "pointTwo"], "points"),
            "ParallelConstraint": ("sketch.constraint.parallel", ["lineOne", "lineTwo"], "ab"),
            "PerpendicularConstraint": ("sketch.constraint.perpendicular", ["lineOne", "lineTwo"], "ab"),
            "TangentConstraint": ("sketch.constraint.tangent", ["curveOne", "curveTwo"], "ab"),
            "CoincidentConstraint": ("sketch.constraint.coincident", ["point", "entity"], "ab"),
            "EqualConstraint": ("sketch.constraint.equal", ["curveOne", "curveTwo"], "ab"),
            "ConcentricConstraint": ("sketch.constraint.concentric", ["entityOne", "entityTwo"], "ab"),
            "CollinearConstraint": ("sketch.constraint.collinear", ["lineOne", "lineTwo"], "ab"),
            "MidPointConstraint": ("sketch.constraint.midpoint", ["point", "midPointCurve"], "midpoint"),
            "SymmetryConstraint": ("sketch.constraint.symmetry", ["entityOne", "entityTwo", "symmetryLine"], "sym"),
        }
        for r in sk["restricoes"]:
            regra = mapa_r.get(r["tipo"])
            if not regra:
                extras.append({"_pula": "restricao %s sem traducao" % r["tipo"]})
                continue
            cmd, campos, forma = regra
            refs = [r.get(k) for k in campos]
            extras.append({"command": cmd, "_refs": refs, "_forma": forma, "_origem": r["tipo"]})
        for c in sk["cotas"]:
            if c.get("dirigente") is False:
                continue
            t = c["tipo"]
            valor = self.expr(c.get("parametro"))
            if t in ("SketchDiameterDimension", "SketchRadialDimension"):
                refs, tipo = [c.get("entity")], ("diameter" if t == "SketchDiameterDimension" else "radius")
            elif t == "SketchLinearDimension":
                o = c.get("orientation")
                tipo = {1: "horizontal", 2: "vertical"}.get(o)
                refs = [c.get("entityOne"), c.get("entityTwo")]
            elif t == "SketchOffsetDimension":
                refs, tipo = [c.get("line"), c.get("entityTwo")], None
            elif t == "SketchAngularDimension":
                refs, tipo = [c.get("lineOne"), c.get("lineTwo")], "angle"
            elif t == "SketchConcentricCircleDimension":
                refs, tipo = [c.get("circleOne"), c.get("circleTwo")], None
            else:
                extras.append({"_pula": "cota %s sem traducao" % t})
                continue
            extras.append({"command": "sketch.dimension", "_refs": refs, "_forma": "dim",
                           "_tipo": tipo, "_valor": valor, "_origem": t})
        return extras

    # ---------------------------------------------------------------- features
    def alvo_perfis(self, dados):
        """Perfis do Fusion -> selecao do SolidCraft pelas curvas do laco externo."""
        sel, sketch = [], None
        for pr in self.perfis_de(dados):
            sketch = self.sketch_atual.get(pr["sketch"], pr["sketch"])
            sk = self.sketches.get(sketch)
            perfil = None
            if sk is not None and pr.get("indice") is not None:
                perfil = next((p for p in sk["perfis"] if p["indice"] == pr["indice"]), None)
            if perfil is None:
                sel.append({"_ponto": pr.get("centroide")})
                continue
            externo = next((l for l in perfil["lacos"] if l.get("externo")), perfil["lacos"][0])
            ids = []
            for c in externo["curvas"]:
                if c and c.get("id") and c["id"] not in ids:
                    ids.append(c["id"])
            sel.append({"_curvas_fusion": ids, "_centroide": perfil.get("centroide") or pr.get("centroide"),
                        "_area": perfil.get("area_mm2") or pr.get("area_mm2")})
        return sketch, sel

    def comandos_feature(self, passo, i, nome, contexto):
        t, dd = passo["tipo"], passo.get("dados") or {}
        avisos = []
        alvo = contexto["corpos_componente"]

        def extrude_ou_revolve(cmd, params):
            op = OPERACOES.get(dd.get("operation"), "new")
            faces = [f for f in lista(dd.get("profile")) if isinstance(f, dict) and f.get("ref") == "face"]
            if faces:
                # o perfil e uma face plana do modelo, nao um sketch
                params.update({"operation": op, "name": nome})
                if len(faces) == 1:
                    params["face"] = faces[0]["ponto"]
                else:
                    params["faces"] = [f["ponto"] for f in faces]
                if faces[0].get("corpo"):
                    params["face_body"] = self.corpo(faces[0]["corpo"], passo.get("componente"))
            else:
                sketch, sel = self.alvo_perfis(dd)
                params.update({"sketch": "_SK:" + (sketch or ""), "profiles": sel, "operation": op, "name": nome})
            participantes = [self.corpo_ref(b, passo.get("componente")) for b in lista(dd.get("participantBodies"))
                             if isinstance(b, dict) and b.get("ref") == "corpo"]
            if op in ("join", "cut", "intersect") and (participantes or alvo):
                # o Fusion pode restringir a operacao a alguns corpos (participantBodies)
                params["targets"] = participantes or alvo
            return [{"command": cmd, "params": params}]

        if t == "ExtrudeFeature":
            p = {}
            ext = dd.get("extentOne") or dd.get("extentDefinition") or {}
            te = ext.get("tipo")
            if te in ("DistanceExtentDefinition", "SymmetricExtentDefinition"):
                p["distance"] = self.expr(ext.get("distance"))
                if ext.get("isSymmetric") or te == "SymmetricExtentDefinition":
                    p["direction"] = "symmetric"
                    if ext.get("isFullLength") is False:
                        p["convention"] = "legacy_per_side"
            elif te == "ToEntityExtentDefinition":
                ent = ext.get("entity") or {}
                p["to"] = ent.get("ponto") or ent.get("ponto_medio")
                off = self.expr(ext.get("offset"))
                if off and off not in ("0.00 mm", "0 mm", "0.0 mm"):
                    p["to_offset"] = off
            elif te == "ThroughAllExtentDefinition":
                p["through_all"] = True
                if ext.get("isPositiveDirection") is False:
                    p["direction"] = "negative"
            else:
                avisos.append("extensao %s sem traducao" % te)
            if dd.get("hasTwoExtents"):
                avisos.append("extrusao com dois lados: so o primeiro foi traduzido")
            taper = dd.get("taperAngleOne") or dd.get("taperAngle")
            te_expr = self.expr(taper)
            if te_expr and not re.fullmatch(r"\s*0(\.0+)?\s*deg\s*", te_expr):
                p["taper"] = te_expr
            st = (dd.get("startExtent") or {}).get("tipo")
            if st == "OffsetStartDefinition":
                p["start_offset"] = self.expr((dd.get("startExtent") or {}).get("offset"))
            elif st and st != "ProfilePlaneStartDefinition":
                avisos.append("inicio %s sem traducao" % st)
            return extrude_ou_revolve("solid.extrude", p), avisos

        if t == "RevolveFeature":
            ext = dd.get("extentDefinition") or {}
            eixo = self.eixo(dd.get("axis"), [])
            if eixo is None:
                # reserva (exportacao v1): o eixo e a unica linha reta do laco do perfil,
                # o caso do meio-disco fechado pelo proprio eixo
                for pr in self.perfis_de(dd):
                    sk = self.sketches.get(self.sketch_atual.get(pr["sketch"])) or {}
                    perfil = next((x for x in sk.get("perfis", []) if x["indice"] == pr.get("indice")), None)
                    curvas = {c["id"]: c for c in sk.get("curvas", [])}
                    linhas = []
                    for laco in (perfil or {}).get("lacos", []):
                        for c in laco["curvas"]:
                            if c and curvas.get(c.get("id"), {}).get("tipo") == "SketchLine" and c["id"] not in linhas:
                                linhas.append(c["id"])
                    if len(linhas) == 1:
                        eixo = "_CURVA:" + linhas[0]
                        avisos.append("eixo deduzido: a unica linha do laco do perfil (%s)" % linhas[0])
                        break
                if eixo is None:
                    avisos.append("eixo sem geometria exportada: reexporte com o script v2")
            p = {"axis": eixo}
            if ext.get("tipo") == "AngleExtentDefinition":
                p["angle"] = self.expr(ext.get("angle"))
                if ext.get("isSymmetric"):
                    p["direction"] = "symmetric"
            return extrude_ou_revolve("solid.revolve", p), avisos

        if t == "FilletFeature":
            cmds = []
            for k, es in enumerate(lista(dd.get("edgeSets"))):
                if es.get("tipo") != "ConstantRadiusFilletEdgeSet":
                    avisos.append("fillet %s sem traducao" % es.get("tipo"))
                    continue
                arestas = [a["ponto_medio"] for a in lista(es.get("edges")) if a.get("ponto_medio")]
                p = {"edges": arestas, "radius": self.expr(es.get("radius")),
                     "name": nome if k == 0 else "%s #%d" % (nome, k + 1)}
                corpo = next((a.get("corpo") for a in lista(es.get("edges")) if a.get("corpo")), None)
                if corpo:
                    p["body"] = self.corpo(corpo, passo.get("componente"))
                cmds.append({"command": "solid.fillet", "params": p})
            return cmds, avisos

        if t == "ChamferFeature":
            cmds = []
            for k, es in enumerate(lista(dd.get("edgeSets"))):
                arestas = [a["ponto_medio"] for a in lista(es.get("edges")) if a.get("ponto_medio")]
                dist = self.expr(es.get("distance"))
                ang = self.expr(es.get("angle"))
                if es.get("tipo") == "DistanceAndAngleChamferEdgeSet" and ang and not ang.strip().startswith("45"):
                    avisos.append("chanfro distancia e angulo %s traduzido como distancia igual" % ang)
                if es.get("tipo") not in ("EqualDistanceChamferEdgeSet", "DistanceAndAngleChamferEdgeSet"):
                    avisos.append("chanfro %s traduzido como distancia igual" % es.get("tipo"))
                p = {"edges": arestas, "distance": dist, "name": nome if k == 0 else "%s #%d" % (nome, k + 1)}
                corpo = next((a.get("corpo") for a in lista(es.get("edges")) if a.get("corpo")), None)
                if corpo:
                    p["body"] = self.corpo(corpo, passo.get("componente"))
                cmds.append({"command": "solid.chamfer", "params": p})
            return cmds, avisos

        if t == "ShellFeature":
            faces = [f["ponto"] for f in lista(dd.get("inputEntities")) if f.get("ref") == "face"]
            if dd.get("outsideThickness"):
                avisos.append("espessura externa do shell nao traduzida")
            return [{"command": "solid.shell", "params": {"faces": faces,
                     "thickness": self.expr(dd.get("insideThickness")), "name": nome}}], avisos

        if t == "MirrorFeature":
            p = {"plane": self.plano_ref(dd.get("mirrorPlane"), avisos), "name": nome}
            ents = lista(dd.get("inputEntities"))
            feats = [self.feature_por_nome.get(e["nome"], e["nome"]) for e in ents if e.get("ref") == "feature"]
            corpos = [self.corpo_ref(e) for e in ents if e.get("ref") == "corpo"]
            if feats:
                p["features"] = feats
            if corpos:
                p["bodies"] = corpos
            return [{"command": "solid.mirror", "params": p}], avisos

        if t == "RectangularPatternFeature":
            ents = lista(dd.get("inputEntities"))
            p = {"name": nome}
            feats = [self.feature_por_nome.get(e["nome"], e["nome"]) for e in ents if e.get("ref") == "feature"]
            if feats:
                p["features"] = feats
            else:
                p["bodies"] = [self.corpo_ref(e) for e in ents if e.get("ref") == "corpo"]
            v1, v2 = dd.get("directionOne"), dd.get("directionTwo")
            d1 = v1 if isinstance(v1, list) and len(v1) == 3 else self.direcao(dd.get("directionOneEntity"), avisos)
            # patternDistanceType: 0 = extensao (a distancia e o comprimento total ocupado pelas
            # copias), 1 = espacamento entre copias; o SolidCraft quer o espacamento
            extensao = dd.get("patternDistanceType") == 0

            def passo_entre(dist, qtd):
                if extensao and dist and qtd:
                    return "( %s ) / max(1, ( %s ) - 1)" % (dist, qtd)
                return dist
            q1 = self.expr(dd.get("quantityOne"))
            p.update({"dir1": d1, "count1": q1, "spacing1": passo_entre(self.expr(dd.get("distanceOne")), q1)})
            q2 = self.expr(dd.get("quantityTwo"))
            if q2 and q2.strip() != "1":
                d2 = v2 if isinstance(v2, list) and len(v2) == 3 else (
                    self.direcao(dd.get("directionTwoEntity"), avisos) if dd.get("directionTwoEntity") else None)
                if d2 is None:
                    d2 = norma([-d1[1], d1[0], 0]) if abs(d1[2]) < 0.9 else [1, 0, 0]
                    avisos.append("segunda direcao do padrao deduzida (perpendicular a primeira)")
                p.update({"dir2": d2, "count2": q2, "spacing2": passo_entre(self.expr(dd.get("distanceTwo")), q2)})
            if not isinstance(v1, list):
                avisos.append("sentido do padrao tirado da entidade de direcao (exportacao v1): confira com mais de 1 bloco")
            return [{"command": "solid.pattern.rectangular", "params": p}], avisos

        if t == "CircularPatternFeature":
            ents = lista(dd.get("inputEntities"))
            p = {"name": nome, "axis": self.eixo(dd.get("axis"), avisos), "count": self.expr(dd.get("quantity"))}
            feats = [self.feature_por_nome.get(e["nome"], e["nome"]) for e in ents if e.get("ref") == "feature"]
            if feats:
                p["features"] = feats
            else:
                p["bodies"] = [self.corpo_ref(e) for e in ents if e.get("ref") == "corpo"]
            if dd.get("totalAngle"):
                p["angle"] = self.expr(dd.get("totalAngle"))
            return [{"command": "solid.pattern.circular", "params": p}], avisos

        if t == "CombineFeature":
            p = {"target": self.corpo_ref(dd.get("targetBody") or {}),
                 "tools": [self.corpo_ref(b) for b in lista(dd.get("toolBodies"))],
                 "operation": OPERACOES.get(dd.get("operation"), "join"),
                 "keep_tools": bool(dd.get("isKeepToolBodies")), "name": nome}
            return [{"command": "solid.combine", "params": p}], avisos

        if t == "MoveFeature":
            m = dd.get("transform") or (dd.get("definition") or {}).get("transform")
            corpos = [self.corpo_ref(b) for b in lista(dd.get("inputEntities")) if b.get("ref") == "corpo"]
            if not m:
                return [], ["movimento sem matriz exportada"]
            mat = [[round(m[4 * r + c], 12) if c < 3 else round(m[4 * r + 3] * 10.0, 9) for c in range(4)]
                   for r in range(3)]
            return [{"command": "solid.move", "params": {"bodies": corpos, "matrix": mat, "name": nome}}], avisos

        if t == "CopyPasteBody":
            corpos = [self.corpo_ref(b) for b in lista(dd.get("sourceBody")) if b.get("ref") == "corpo"]
            return [{"command": "solid.move", "params": {"bodies": corpos, "copy": True, "name": nome}}], avisos

        if t == "OffsetFacesFeature":
            faces = [f["ponto"] for f in lista(dd.get("inputFaces") or dd.get("faces") or dd.get("inputEntities")) if isinstance(f, dict) and f.get("ref") == "face"]
            ant = (contexto.get("anterior") or {})
            da = ant.get("dados") or {}
            alternativa = None
            if ant.get("tipo") == "CombineFeature" and da.get("operation") == 1 and da.get("isKeepToolBodies"):
                dist0 = self.expr(dd.get("distance")).strip()
                folga0 = dist0[1:].strip() if dist0.startswith("-") else "-(" + dist0 + ")"
                alternativa = {"command": "solid.combine", "params": {
                    "target": self.corpo_ref(da.get("targetBody") or {}),
                    "tools": [self.corpo_ref(b) for b in lista(da.get("toolBodies"))], "operation": "cut",
                    "keep_tools": True, "offset": folga0, "name": nome}}
            if not faces:
                if alternativa:
                    # reserva (exportacao v1): a folga de um encaixe feito por Combine cortando com os
                    # ganchos vira o mesmo corte com os ganchos engordados (diferenca nos cantos)
                    dist = self.expr(dd.get("distance")).strip()
                    folga = dist[1:].strip() if dist.startswith("-") else "-(" + dist + ")"
                    return [{"command": "solid.combine", "params": {
                        "target": (da.get("targetBody") or {}).get("nome"),
                        "tools": [b["nome"] for b in lista(da.get("toolBodies"))], "operation": "cut",
                        "keep_tools": True, "offset": folga, "name": nome}}], [
                        "faces do OffsetFaces nao exportadas: traduzido como corte com folga %s (aproximado nos cantos)" % folga]
                return [], ["faces do OffsetFaces nao exportadas: reexporte com o script v2"]
            p = {"faces": faces, "distance": self.expr(dd.get("distance")), "name": nome}
            corpo = next((f.get("corpo") for f in lista(dd.get("inputFaces") or dd.get("faces") or dd.get("inputEntities")) if isinstance(f, dict)), None)
            if corpo:
                p["body"] = self.corpo(corpo, passo.get("componente"))
            return [{"command": "solid.offset_face", "params": p, "_alternativa": alternativa}], avisos

        if t == "ConstructionPlane":
            df = dd.get("definition") or {}
            if df.get("tipo") == "ConstructionPlaneOffsetDefinition":
                base = df.get("planarEntity") or {}
                valor = ((df.get("offset") or {}).get("valor_interno") or 0) * 10.0
                self.planos_def[passo["nome"]] = (base.get("nome") if base.get("ref") == "ConstructionPlane" else "face",
                                                 self.expr(df.get("offset")), valor)
                b = base.get("nome") if base.get("ref") == "ConstructionPlane" else {"face": base.get("ponto")}
                return [{"command": "construct.plane.offset",
                         "params": {"base": b, "offset": self.expr(df.get("offset")), "name": nome}}], avisos
            return [], ["plano de construcao %s sem traducao" % df.get("tipo")]

        if t in ("Occurrence", "Joint", "AsBuiltJoint", "RigidGroup"):
            return [], ["%s: traduzido na fase de montagem, depois da geometria" % t]

        return [], ["feature %s sem traducao" % t]

    def eixo(self, ref, avisos):
        ref = ref or {}
        if ref.get("inicio_mundo") and ref.get("fim_mundo"):
            return {"origin": ref["inicio_mundo"], "dir": norma(sub(ref["fim_mundo"], ref["inicio_mundo"]))}
        if ref.get("ref") == "ConstructionAxis" and ref.get("nome") in ("X", "Y", "Z"):
            return ref["nome"]
        if ref.get("ref") == "aresta" and ref.get("inicio") and ref.get("fim"):
            return {"origin": ref["inicio"], "dir": norma(sub(ref["fim"], ref["inicio"]))}
        if ref.get("id"):
            return "_CURVA:" + ref["id"]
        avisos.append("eixo sem geometria exportada: reexporte com o script v2")
        return None

    def direcao(self, ref, avisos):
        ref = ref or {}
        if ref.get("ref") == "aresta" and ref.get("inicio") and ref.get("fim"):
            return norma(sub(ref["fim"], ref["inicio"]))
        if ref.get("ref") == "ConstructionAxis":
            return {"X": [1, 0, 0], "Y": [0, 1, 0], "Z": [0, 0, 1]}.get(ref.get("nome"), [1, 0, 0])
        if ref.get("inicio_mundo") and ref.get("fim_mundo"):
            return norma(sub(ref["fim_mundo"], ref["inicio_mundo"]))
        avisos.append("direcao do padrao desconhecida: usando X")
        return [1, 0, 0]

    def plano_ref(self, ref, avisos):
        ref = ref or {}
        if ref.get("ref") == "ConstructionPlane":
            return self.feature_por_nome.get(ref.get("nome"), ref.get("nome"))
        if ref.get("ref") == "face":
            return {"origin": ref["ponto"], "normal": ref["normal"]}
        avisos.append("plano de espelho desconhecido")
        return "YZ"


# ---------------------------------------------------------------------------- execucao
class Banco:
    """Roda os comandos num SolidCraft sem janela, passo a passo, e compara com o Fusion."""

    def __init__(self, sessao, tr, saida):
        self.s, self.tr, self.saida = sessao, tr, saida
        self.roteiro, self.relatorio = [], []

    async def chama(self, ferramenta, args):
        r = await self.s.call_tool(ferramenta, args)
        texto = "".join(getattr(c, "text", "") for c in r.content)
        try:
            corpo = json.loads(texto)
        except Exception:
            corpo = {"texto": texto}
        erro = getattr(r, "is_error", None)
        if erro is None:
            erro = getattr(r, "isError", False)
        return (not erro), corpo

    async def executa(self, cmd, params, registro, opcional=False):
        ok, res = await self.chama("execute", {"command": cmd, "params": params, "verbose": False})
        if ok:
            self.roteiro.append({"command": cmd, "params": params})
        else:
            erro = res.get("error") or res.get("texto") or json.dumps(res)[:300]
            registro["avisos" if opcional else "erros"].append("%s: %s" % (cmd, str(erro)[:300]))
        return ok, res

    async def medir(self):
        ok, res = await self.chama("measure", {"summary": True})
        return {b["name"]: b for b in res.get("bodies", [])} if ok else {}

    def refs(self, sk_nome, refs):
        out = []
        for r in refs:
            if not isinstance(r, dict) or not r.get("id"):
                return None
            rid = r["id"]
            if rid.startswith("p"):
                ref = self.tr.mapa_pontos.get((sk_nome, rid))
                if ref is None:
                    xyz = next((p["xyz"] for p in self.tr.sketches[sk_nome]["pontos"] if p["id"] == rid), None)
                    if xyz and abs(xyz[0]) < 1e-9 and abs(xyz[1]) < 1e-9:
                        ref = "origin"
            else:
                ref = self.tr.mapa_curvas.get((sk_nome, rid))
            if ref is None:
                return None
            out.append(ref)
        return out

    async def acha_face(self, sk, corpos_ok=None):
        """Uma face plana do modelo exatamente no plano do sketch: raios saindo de meio milimetro
        de cada lado do plano, a partir de pontos do sketch e centroides dos perfis."""
        o, x, y = sk["origem"], sk["eixo_x"], sk["eixo_y"]
        n = [x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0]]
        mundo = lambda u, v: [o[k] + u * x[k] + v * y[k] for k in range(3)]
        cand = [p["xyz"][:2] for p in sk["pontos"] if not p.get("referencia")]
        cand += [p["centroide"][:2] for p in sk["perfis"] if p.get("centroide")]
        cand += [p["xyz"][:2] for p in sk["pontos"] if p.get("referencia")]
        raios = []
        for u, v in cand[:40]:
            w = mundo(u, v)
            for sg in (1, -1):
                raios.append({"origin": [w[k] + sg * 0.5 * n[k] for k in range(3)], "dir": [-sg * n[k] for k in range(3)]})
        if not raios:
            return None
        ok, res = await self.chama("execute", {"command": "view.pick", "params": {"rays": raios}})
        for h in (res.get("hits") or []) if ok else []:
            if h and abs(h.get("depth", 9) - 0.5) < 1e-4 and abs(sum(h["normal"][k] * n[k] for k in range(3))) > 0.9999:
                # so faces de corpos do componente do sketch (faces de outro componente podem estar
                # no mesmo plano, como as laterais da base e da tampa do Class Block)
                if corpos_ok and h["body"] not in corpos_ok:
                    continue
                return {"face": h["point"], "body": h["body"], "index": h["face"]}
        return None

    def prepara_transformacao(self, nf, sk, plano_sc):
        """Fusion (coordenadas do sketch) -> SolidCraft (coordenadas do sketch), pelos eixos dos dois."""
        o, x, y = sk["origem"], sk["eixo_x"], sk["eixo_y"]
        so, sx, sy = plano_sc["origin"], plano_sc["x_dir"], plano_sc["y_dir"]
        dot = lambda a, b: sum(a[k] * b[k] for k in range(3))
        R = [[dot(x, sx), dot(y, sx)], [dot(x, sy), dot(y, sy)]]
        d = [o[k] - so[k] for k in range(3)]
        t = [dot(d, sx), dot(d, sy)]
        if abs(R[0][0]) > 0.9999 and abs(R[1][1]) > 0.9999:
            eixos = "mesmos"
        elif abs(R[0][1]) > 0.9999 and abs(R[1][0]) > 0.9999:
            eixos = "trocados"
        else:
            eixos = "girados"
        self.tr.transf[nf] = (R, t, eixos)

    def xy(self, nf, p):
        R, t, _ = self.tr.transf.get(nf, ([[1, 0], [0, 1]], [0, 0], "mesmos"))
        return [round(R[0][0] * p[0] + R[0][1] * p[1] + t[0], 9), round(R[1][0] * p[0] + R[1][1] * p[1] + t[1], 9)]

    async def roda_sketch(self, passo, nome, registro):
        cmds, extras, avisos = self.tr.comandos_sketch(passo, nome)
        registro["avisos"] += avisos
        nf = nome  # chave: o nome unico do sketch no SolidCraft
        sk = passo["sketch"]
        if cmds and cmds[0]["command"] == "sketch.create":
            criar = cmds.pop(0)
            plano = criar["params"]["plane"]
            if isinstance(plano, dict) and plano.get("_face"):
                comp = passo.get("componente")
                anteriores = self.tr.d["timeline"][passo["indice"] - 1].get("corpos_apos") or [] if passo["indice"] > 0 else []
                corpos_ok = {self.tr.corpo(b["nome"], b.get("componente")) for b in anteriores if b.get("componente") == comp}
                face = await self.acha_face(sk, corpos_ok or None)
                if face:
                    criar["params"]["plane"] = face
                    registro["avisos"].append("sketch preso a face do corpo %s" % face["body"])
                else:
                    criar["params"]["plane"] = {k: plano[k] for k in ("origin", "x_dir", "y_dir")}
                    registro["avisos"].append("face do sketch nao encontrada: plano fixo")
            elif isinstance(plano, dict) and plano.get("_nomeado"):
                criar["params"]["plane"] = plano["_nomeado"]
            ok, _ = await self.executa("sketch.create", criar["params"], registro)
            if ok:
                ok2, ins = await self.chama("execute", {"command": "sketch.inspect", "params": {"sketch": nome}})
                if ok2 and ins.get("plane"):
                    self.prepara_transformacao(nf, sk, ins["plane"])
                    if self.tr.transf[nf][2] == "girados":
                        registro["avisos"].append("eixos do sketch girados em relacao ao Fusion: restricoes horizontal e vertical puladas")
        def converte(prm):
            for chave in ("center", "start", "end"):
                if isinstance(prm.get(chave), list):
                    prm[chave] = self.xy(nf, prm[chave])
            if isinstance(prm.get("points"), list):
                prm["points"] = [self.xy(nf, q) if isinstance(q, list) else q for q in prm["points"]]
        projetadas = 0
        for cmd in cmds:
            converte(cmd.get("params") or {})
            if cmd.get("_reserva"):
                converte(cmd["_reserva"].get("params") or {})
            if cmd.get("command") == "sketch.project":
                ref = cmd["params"]["refs"][0]
                if "_sketch_fusion" in ref:
                    sc_id = self.tr.mapa_curvas.get((ref["_sketch_fusion"], ref["_id_fusion"])) or                         self.tr.mapa_pontos.get((ref["_sketch_fusion"], ref["_id_fusion"]))
                    cmd["params"]["refs"] = [{"sketch": ref["_sketch_fusion"], ("point" if "." in str(sc_id) or str(sc_id).startswith("p") else "curve"): sc_id}] if sc_id else []
                if "_ponto" in cmd:
                    if cmd["params"]["refs"]:
                        ok, _ = await self.executa("sketch.project", cmd["params"], registro, opcional=True)
                        projetadas += ok
                    continue
                c = cmd.get("_curva")
                ok, res = (False, {})
                if cmd["params"]["refs"]:
                    ok, res = await self.executa("sketch.project", cmd["params"], registro, opcional=True)
                criadas = (res.get("created") or {}).get("curves") or [] if ok else []
                if criadas:
                    projetadas += 1
                    self.tr.mapa_curvas[(nf, c["id"])] = criadas[0]
                    continue  # pontas casadas por posicao no fim (a projecao pode vir invertida)
                cmd.update(cmd.pop("_reserva"))  # nao projetou: desenha a curva fixa, como antes
            cmd.pop("_reserva", None)
            c = cmd.pop("_curva", None)
            if "_alias" in cmd:
                self.tr.mapa_curvas[(nf, c["id"])] = self.tr.mapa_curvas.get((nf, cmd["_alias"]))
                continue
            ok, res = await self.executa(cmd["command"], cmd["params"], registro)
            if not ok or c is None:
                continue
            criadas = (res.get("created") or {}).get("curves") or []
            if not criadas:
                continue
            sc = criadas[0]
            self.tr.mapa_curvas[(nf, c["id"])] = sc
            if c["tipo"] == "SketchLine":
                pares = [(c["inicio"], sc + ".start"), (c["fim"], sc + ".end")]
            elif c["tipo"] == "SketchArc":
                pares = [(c["inicio"], sc + ".start"), (c["fim"], sc + ".end"), (c["centro"], sc + ".center")]
            else:
                pares = [(c["centro"], sc + ".center")]
            for pf, ps in pares:
                self.tr.mapa_pontos.setdefault((nf, pf), ps)
        if projetadas:
            registro["avisos"].append("%d geometrias projetadas com vinculo ao modelo" % projetadas)
        # pontos do Fusion ainda sem par (pontas de projecoes, pontos projetados): casados pela posicao
        ok, ins = await self.chama("execute", {"command": "sketch.inspect", "params": {"sketch": nome}})
        if ok:
            pts_sc = [(p_["id"], p_["at"]) for p_ in ins.get("points", []) if p_.get("at")]
            for pt in sk["pontos"]:
                chave = (nf, pt["id"])
                if chave in self.tr.mapa_pontos:
                    continue
                alvo = self.xy(nf, pt["xyz"][:2])
                perto = [pid for pid, at in pts_sc if abs(at[0] - alvo[0]) < 1e-5 and abs(at[1] - alvo[1]) < 1e-5]
                if perto:
                    self.tr.mapa_pontos[chave] = perto[0]
        for ex in extras:
            if "_pula" in ex:
                registro["avisos"].append(ex["_pula"])
                continue
            refs = self.refs(nf, ex["_refs"])
            if refs is None or len(set(map(str, refs))) < len(refs):
                continue  # entidade nao desenhada, ou os dois lados ja sao o mesmo ponto
            forma = ex["_forma"]
            eixos = self.tr.transf.get(nf, (None, None, "mesmos"))[2]
            comando = ex["command"]
            troca = {"sketch.constraint.horizontal": "sketch.constraint.vertical",
                     "sketch.constraint.vertical": "sketch.constraint.horizontal"}
            if comando in troca:
                if eixos == "girados":
                    continue
                if eixos == "trocados":
                    comando = troca[comando]
            if forma == "line":
                params = {"line": refs[0]}
            elif forma == "points":
                params = {"points": refs}
            elif forma == "ab":
                params = {"a": refs[0], "b": refs[1]}
            elif forma == "midpoint":
                params = {"point": refs[0], "line": refs[1]}
            elif forma == "sym":
                params = {"a": refs[0], "b": refs[1], "line": refs[2]}
            else:
                params = {"entities": refs, "value": ex["_valor"], "scale_sketch": False}
                tipo = ex["_tipo"]
                if tipo in ("horizontal", "vertical"):
                    if eixos == "girados":
                        tipo = None
                    elif eixos == "trocados":
                        tipo = "vertical" if tipo == "horizontal" else "horizontal"
                if tipo:
                    params["type"] = tipo
            await self.executa(comando, params, registro, opcional=True)
        await self.executa("sketch.finish", {}, registro)
        # perfis que o SolidCraft encontrou, com area e centroide: casados com os do Fusion depois
        ok, res = await self.chama("execute", {"command": "sketch.inspect", "params": {"sketch": nome}})
        self.tr.perfis_sc[nf] = res.get("profiles", []) if ok else []

    def casa_perfil(self, sk, area, centroide):
        """Indice do perfil do SolidCraft com a mesma area e o mesmo centroide do perfil do Fusion."""
        if area is None or centroide is None:
            return None
        centroide = self.xy(sk, centroide[:2])
        for pr in self.tr.perfis_sc.get(sk, []):
            c = pr.get("centroid_sketch") or [1e9, 1e9]
            if abs(pr["area_mm2"] - area) <= 1e-4 * max(area, 1) and math.hypot(c[0] - centroide[0], c[1] - centroide[1]) < 1e-3:
                return pr["index"]
        return None

    async def roda(self):
        tr, d = self.tr, self.tr.d
        tr.sketches_todos = {p["nome"]: p["sketch"] for p in d["timeline"] if p.get("sketch")}
        for p in ordena_parametros(d["parametros_usuario"]):
            un = p.get("unidade") or ""
            params = {"name": p["param"], "expression": tr.expr(p)}
            if not un:
                params["unit"] = ""
            await self.executa("parameters.add", params, {"erros": [], "avisos": []})
        anteriores = []
        for i, passo in enumerate(d["timeline"]):
            nome = tr.nome_unico(passo["nome"], passo.get("componente"))
            tr.nome_sc[i] = nome
            registro = {"indice": i, "fusion": passo["nome"], "solidcraft": nome, "tipo": passo["tipo"],
                        "suprimido": passo.get("suprimido"), "erros": [], "avisos": [], "comandos": 0}
            n0 = len(self.roteiro)
            if passo["tipo"] == "Sketch":
                await self.roda_sketch(passo, nome, registro)
            else:
                comp = passo.get("componente")
                ctx = {"corpos_componente": [tr.corpo(b["nome"], b.get("componente")) for b in anteriores
                                             if b.get("componente") == comp and b.get("solido")],
                       "anterior": d["timeline"][i - 1] if i > 0 else None}
                cmds, avisos = tr.comandos_feature(passo, i, nome, ctx)
                registro["avisos"] += avisos
                for cmd in cmds:
                    params = self.resolve(cmd["params"], registro)
                    if params is None:
                        continue
                    ok, res = await self.executa(cmd["command"], params, registro)
                    if not ok and "profiles" in params and "tells them apart" in (registro["erros"][-1] if registro["erros"] else ""):
                        pontos = [s.get("_centroide") for s in cmd["params"]["profiles"]]
                        if all(pontos):
                            registro["erros"].pop()
                            registro["avisos"].append("perfis com o mesmo contorno: escolhidos pelo centroide do Fusion")
                            params = dict(params, profiles=[{"point": self.xy(params.get("sketch"), c[:2])} for c in pontos])
                            ok, res = await self.executa(cmd["command"], params, registro)
                    if not ok and cmd.get("_alternativa"):
                        # o kernel recusou: tenta a traducao alternativa e registra a troca
                        erro = registro["erros"].pop()
                        registro["avisos"].append("recusado (%s); usada a alternativa %s" % (erro[:160], cmd["_alternativa"]["command"]))
                        alt = cmd["_alternativa"]
                        ok, res = await self.executa(alt["command"], self.resolve(alt["params"], registro), registro)
                    if ok:
                        tr.feature_por_nome[passo["nome"]] = nome
                        if passo["tipo"] == "ConstructionPlane":
                            tr.planos_criados.add(passo["nome"])
                        await self.renomeia(res.get("created_bodies") or [], anteriores, passo, registro)
                if passo.get("suprimido") and len(self.roteiro) > n0:
                    await self.executa("timeline.suppress", {"feature": nome, "suppressed": True}, registro)
            registro["comandos"] = len(self.roteiro) - n0
            await self.compara(passo, registro)
            anteriores = passo.get("corpos_apos") or anteriores
            self.relatorio.append(registro)
            estado = "ok" if registro.get("confere") else ("ERRO" if registro["erros"] else "difere")
            print("%3d %-28s %-26s %s" % (i, nome[:28], passo["tipo"][:26], estado), flush=True)

    def resolve(self, params, registro):
        """Troca marcadores (_SK:, _CURVA:, selecoes de perfil) por nomes e ids do SolidCraft."""
        p = dict(params)
        sk = None
        if isinstance(p.get("sketch"), str) and p["sketch"].startswith("_SK:"):
            sk = p["sketch"][4:]
            p["sketch"] = self.tr.sketch_sc.get(sk, sk)
        if "profiles" in p:
            indices = [self.casa_perfil(sk, s.get("_area"), s.get("_centroide")) for s in p["profiles"]]
            if indices and None not in indices:
                p["profiles"] = indices
                p["exact_regions"] = True
                return self.resolve_eixo(p, sk, registro)
            sel = []
            for s in p["profiles"]:
                if "_curvas_fusion" in s:
                    ids = [self.tr.mapa_curvas.get((sk, c)) for c in s["_curvas_fusion"]]
                    if None in ids or not ids:
                        registro["erros"].append("perfil com curvas nao desenhadas")
                        return None
                    sel.append({"curves": ids})
                elif s.get("_ponto"):
                    sel.append({"point": self.xy(sk, s["_ponto"][:2])})
                    registro["avisos"].append("perfil escolhido pelo centroide (indice nao exportado)")
            p["profiles"] = sel
        return self.resolve_eixo(p, sk, registro)

    def resolve_eixo(self, p, sk, registro):
        if isinstance(p.get("axis"), str) and p["axis"].startswith("_CURVA:"):
            p["axis"] = self.tr.mapa_curvas.get((sk, p["axis"][7:]))
        if p.get("axis", 0) is None:
            registro["erros"].append("eixo nao resolvido")
            return None
        return p

    async def renomeia(self, criados, anteriores, passo, registro):
        if not criados:
            return
        antes = {(b.get("componente"), b["nome"]) for b in anteriores}
        novos_fusion = [b for b in passo.get("corpos_apos") or [] if (b.get("componente"), b["nome"]) not in antes]
        if not novos_fusion:
            return
        medidas = await self.medir()
        livres = list(novos_fusion)
        for nome_sc in criados:
            m = medidas.get(nome_sc)
            if not m or not livres:
                continue
            c = [(m["bbox"]["min"][k] + m["bbox"]["max"][k]) / 2 for k in range(3)]
            melhor = min(livres, key=lambda b: sum((centro_caixa(b)[k] - c[k]) ** 2 for k in range(3)))
            livres.remove(melhor)
            alvo = self.tr.corpo(melhor["nome"], melhor.get("componente"))
            if alvo != nome_sc:
                await self.executa("body.rename", {"body": nome_sc, "name": alvo}, registro, opcional=True)

    async def compara(self, passo, registro):
        medidas = await self.medir()
        fusion = {self.tr.corpo(b["nome"], b.get("componente")): b.get("volume_mm3")
                  for b in passo.get("corpos_apos") or [] if b.get("solido")}
        sc = {n: b.get("volume_mm3") for n, b in medidas.items()}
        vf, vs = sum(v or 0 for v in fusion.values()), sum(v or 0 for v in sc.values())
        registro["volume_fusion"], registro["volume_solidcraft"] = round(vf, 4), round(vs, 4)
        dif = abs(vf - vs) / vf if vf else abs(vs)
        registro["diferenca_relativa"] = dif
        registro["confere"] = dif < TOL_VOLUME and set(fusion) == set(sc)
        if set(fusion) != set(sc):
            registro["avisos"].append("corpos diferentes: Fusion %s, SolidCraft %s" % (sorted(fusion), sorted(sc)))


TIPOS_JUNTA = {0: "rigid", 1: "revolute", 2: "slider", 3: "cylindrical", 4: "pin_slot", 5: "planar", 6: "ball"}


async def fase_montagem(banco):
    """Depois da geometria: componentes, fixacao, posicoes, juntas e grupos rigidos."""
    tr, d = banco.tr, banco.tr.d
    reg = {"etapa": "montagem", "erros": [], "avisos": [], "feito": []}
    raiz = d.get("documento")
    montagem = d.get("montagem") or {}
    ocorrencias = {o["nome"]: o for o in montagem.get("ocorrencias") or []}
    # 1. componentes: cria cada um e leva para dentro as features e os corpos que o Fusion pos nele
    ordem = []
    for r in banco.relatorio:
        comp = d["timeline"][r["indice"]].get("componente")
        if comp and comp != raiz and comp not in ordem and r["comandos"] > 0:
            ordem.append(comp)
    for comp in ordem:
        referenciado = any(o.get("componente") == comp and o.get("referenciada") for o in ocorrencias.values())
        ok, _ = await banco.executa("component.create", {"name": comp, "parent": "root", "activate": False}, reg)
        if not ok:
            continue
        feats = [r["solidcraft"] for r in banco.relatorio
                 if d["timeline"][r["indice"]].get("componente") == comp and r["comandos"] > 0
                 and d["timeline"][r["indice"]]["tipo"] not in ("Occurrence", "Joint", "RigidGroup")]
        ok, _ = await banco.executa("component.move_features", {"features": feats, "component": comp}, reg, opcional=True)
        if ok:
            reg["feito"].append("componente %s: %d features e seus corpos" % (comp, len(feats)))
        else:
            # o SolidCraft recusa mover features que quebrariam (referencia a corpo de outro componente):
            # leva so os corpos, o historico fica na raiz
            ultimos = next((p_["corpos_apos"] for p_ in reversed(d["timeline"]) if p_.get("corpos_apos")), [])
            corpos = sorted({tr.corpo(b["nome"], comp) for b in ultimos if b.get("componente") == comp})
            ok, _ = await banco.executa("component.move_bodies", {"bodies": corpos, "component": comp}, reg, opcional=True)
            if ok:
                reg["avisos"].append("componente %s: so os corpos foram movidos; o historico ficou na raiz" % comp)
        if referenciado:
            reg["avisos"].append("componente %s foi inserido de fora no Fusion (sem historico)" % comp)
    # 2. fixacao e posicao das ocorrencias (dados da exportacao v3)
    for nome, o in ocorrencias.items():
        if o.get("componente") not in ordem:
            continue
        m = o.get("transform_mundo")
        identidade = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]
        if m and any(abs(m[k] - identidade[k]) > 1e-9 for k in range(16)):
            await banco.executa("occurrence.move", {"occurrence": nome, "to_matrix": m, "move_grounded": True}, reg)
        if o.get("fixa") is not None:
            await banco.executa("occurrence.ground", {"occurrence": nome, "grounded": bool(o["fixa"])}, reg, opcional=True)
    # 3. juntas e grupos rigidos, na ordem da timeline
    for i, passo in enumerate(d["timeline"]):
        dd = passo.get("dados") or {}
        if passo["tipo"] == "RigidGroup" and not passo.get("suprimido"):
            occs = [o["nome"] for o in lista(dd.get("occurrences")) if isinstance(o, dict)]
            ok, _ = await banco.executa("joint.rigid_group", {"occurrences": occs}, reg, opcional=True)
            if ok:
                reg["feito"].append("grupo rigido %s (%d ocorrencias)" % (passo["nome"], len(occs)))
        if passo["tipo"] != "Joint" or passo.get("suprimido"):
            continue
        jm = dd.get("jointMotion") or {}
        tipo = TIPOS_JUNTA.get(jm.get("jointType"))
        g1 = dd.get("geometryOrOriginOne") or {}
        a = (dd.get("occurrenceOne") or {}).get("nome")
        b = (dd.get("occurrenceTwo") or {}).get("nome")
        if not tipo or not a or not b or not g1.get("origin"):
            reg["avisos"].append("junta %s sem dados suficientes" % passo["nome"])
            continue
        frame = {"origin": g1["origin"], "z": g1.get("primaryAxisVector") or [0, 0, 1]}
        if g1.get("secondaryAxisVector"):
            frame["x"] = g1["secondaryAxisVector"]
        params = {"type": tipo, "a": a, "b": b, "at": {"frame": frame}, "name": passo["nome"]}
        limites = []
        for chave, escala in (("slideLimits", 10.0), ("rotationLimits", 180.0 / math.pi)):
            lim = jm.get(chave)
            if isinstance(lim, dict) and (lim.get("isMinimumValueEnabled") or lim.get("isMaximumValueEnabled")):
                lo = lim["minimumValue"] * escala if lim.get("isMinimumValueEnabled") else -1e6
                hi = lim["maximumValue"] * escala if lim.get("isMaximumValueEnabled") else 1e6
                limites.append([round(lo, 9), round(hi, 9)])
        if limites and tipo in ("slider", "revolute"):
            params["limits"] = limites[:1]
        ok, res = await banco.executa("joint.as_built", params, reg, opcional=True)
        if ok:
            reg["feito"].append("junta %s (%s) entre %s e %s" % (passo["nome"], tipo, a, b))
            for c in res.get("conflicts") or []:
                reg["avisos"].append("junta %s em conflito: %s" % (c.get("name"), c.get("why")))
    return reg


async def fase_aparencias(banco):
    tr, d = banco.tr, banco.tr.d
    reg = {"etapa": "aparencias", "erros": [], "avisos": [], "feito": []}
    for ap in d.get("aparencias") or []:
        if not ap.get("cor"):
            continue
        params = {"bodies": [tr.corpo(ap["corpo"], ap["componente"])], "color": ap["cor"]}
        if ap.get("aparencia"):
            params["name"] = ap["aparencia"]
        if ap.get("opacidade") is not None and ap["opacidade"] < 1:
            params["opacity"] = ap["opacidade"]
        ok, _ = await banco.executa("appearance.assign", params, reg, opcional=True)
        if ok:
            reg["feito"].append("%s: %s %s" % (params["bodies"][0], ap.get("aparencia"), ap["cor"]))
    return reg


async def fase_variantes(banco):
    """Os mesmos valores de parametro que o Fusion mediu: muda, mede, compara e restaura."""
    tr, d = banco.tr, banco.tr.d
    reg = {"etapa": "variantes", "erros": [], "avisos": [], "feito": [], "resultados": []}
    originais = {p["param"]: tr.expr(p) for p in d["parametros_usuario"]}
    for v in d.get("variantes") or []:
        conjunto = v.get("parametros") or {}
        if not v.get("corpos") or not conjunto:
            continue
        passos = [{"command": "parameters.change", "params": {"name": n, "expression": str(e).replace(";", ",")}}
                  for n, e in conjunto.items()]
        ok, _ = await banco.chama("batch", {"commands": passos, "coalesce_parameters": True, "verbose": False})
        medidas = await banco.medir()
        fusion = {tr.corpo(b["nome"], b.get("componente")): b.get("volume_mm3") for b in v["corpos"] if b.get("solido")}
        sc = {n: b.get("volume_mm3") for n, b in medidas.items()}
        vf, vs = sum(x or 0 for x in fusion.values()), sum(x or 0 for x in sc.values())
        dif = abs(vf - vs) / vf if vf else abs(vs)
        confere = ok and dif < TOL_VOLUME and set(fusion) <= set(sc) | set(fusion)
        reg["resultados"].append({"parametros": conjunto, "volume_fusion": round(vf, 4), "volume_solidcraft": round(vs, 4),
                                  "diferenca_relativa": dif, "confere": bool(confere and dif < TOL_VOLUME),
                                  "erros_timeline_fusion": v.get("erros_timeline")})
        volta = [{"command": "parameters.change", "params": {"name": n, "expression": originais[n]}}
                 for n in conjunto if n in originais]
        await banco.chama("batch", {"commands": volta, "coalesce_parameters": True, "verbose": False})
    return reg


EXTRAS = []


def relatorio_md(rel, nome, saida):
    linhas = ["# %s no SolidCraft" % nome, "",
              "Gerado por fusion2solidcraft a partir do timeline.json. Tolerancia de volume: %g (relativa)." % TOL_VOLUME, "",
              "| # | Fusion | SolidCraft | Tipo | Volume Fusion | Volume SolidCraft | Confere |",
              "|---|---|---|---|---|---|---|"]
    for r in rel:
        linhas.append("| %d | %s | %s | %s | %.4f | %.4f | %s |" % (
            r["indice"], r["fusion"], r["solidcraft"], r["tipo"], r["volume_fusion"], r["volume_solidcraft"],
            "sim" if r["confere"] else "**nao**"))
    linhas += ["", "## Avisos e erros", ""]
    for r in rel:
        for e in r["erros"]:
            linhas.append("- passo %d (%s), erro: %s" % (r["indice"], r["fusion"], e))
        for a in r["avisos"]:
            linhas.append("- passo %d (%s): %s" % (r["indice"], r["fusion"], a))
    for etapa in EXTRAS:
        linhas += ["", "## %s" % etapa["etapa"].capitalize(), ""]
        for x in etapa.get("feito", []):
            linhas.append("- feito: %s" % x)
        for x in etapa.get("resultados", []):
            linhas.append("- %s: Fusion %.4f, SolidCraft %.4f, %s" % (
                ", ".join("%s = %s" % kv for kv in x["parametros"].items()), x["volume_fusion"],
                x["volume_solidcraft"], "confere" if x["confere"] else "**nao confere**"))
        for x in etapa.get("erros", []):
            linhas.append("- erro: %s" % x)
        for x in etapa.get("avisos", []):
            linhas.append("- aviso: %s" % x)
    with open(os.path.join(saida, "relatorio.md"), "w", encoding="utf-8") as f:
        f.write("\n".join(linhas) + "\n")


async def principal(pasta, com_restricoes):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    with open(os.path.join(pasta, "timeline.json"), encoding="utf-8") as f:
        dados = json.load(f)
    saida = os.path.join(pasta, "solidcraft")
    os.makedirs(saida, exist_ok=True)
    servidor = StdioServerParameters(command=CLI, args=["mcp", "--headless", "--allow-path", os.path.abspath(saida)])
    async with stdio_client(servidor) as (r, w):
        async with ClientSession(r, w) as sessao:
            await sessao.initialize()
            await sessao.call_tool("new_design", {"name": dados.get("documento") or "design"})
            banco = Banco(sessao, Traducao(dados, com_restricoes), saida)
            await banco.roda()
            for fase in (fase_montagem, fase_aparencias, fase_variantes):
                EXTRAS.append(await fase(banco))
            # depois da montagem, os volumes tem que continuar os mesmos do fim da timeline
            final = await banco.medir()
            EXTRAS[0]["volume_final_solidcraft"] = round(sum(b.get("volume_mm3") or 0 for b in final.values()), 4)
            await sessao.call_tool("save", {"path": os.path.join(os.path.abspath(saida), "modelo.sc")})
            await sessao.call_tool("export", {"path": os.path.join(os.path.abspath(saida), "modelo.step")})
    with open(os.path.join(saida, "roteiro.json"), "w", encoding="utf-8") as f:
        json.dump({"commands": banco.roteiro}, f, ensure_ascii=False, indent=1)
    with open(os.path.join(saida, "relatorio.json"), "w", encoding="utf-8") as f:
        json.dump({"passos": banco.relatorio, "extras": EXTRAS}, f, ensure_ascii=False, indent=1)
    relatorio_md(banco.relatorio, dados.get("documento"), saida)
    conferem = sum(1 for r in banco.relatorio if r["confere"])
    print("\n%d de %d passos conferem com o Fusion. Saida: %s" % (conferem, len(banco.relatorio), saida))
    for etapa in EXTRAS:
        print("%s: %d feitos, %d avisos, %d erros%s" % (
            etapa["etapa"], len(etapa.get("feito", [])), len(etapa.get("avisos", [])), len(etapa.get("erros", [])),
            "" if not etapa.get("resultados") else "; variantes que conferem: %d de %d" % (
                sum(1 for x in etapa["resultados"] if x["confere"]), len(etapa["resultados"]))))


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if not args:
        sys.exit(__doc__)
    asyncio.run(principal(args[0], "--sem-restricoes" not in sys.argv))
