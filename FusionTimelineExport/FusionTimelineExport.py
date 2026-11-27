"""FusionTimelineExport: exporta a timeline parametrica do design ativo para JSON aberto.

Percorre a timeline passo a passo (rolando o marcador ate cada item), registra parametros,
sketches (pontos, curvas, restricoes, cotas, perfis) e features (tipo, entradas, extensoes,
referencias a faces e arestas como pontos no espaco) e mede os corpos depois de cada passo.
No fim devolve o marcador para onde estava e exporta um STEP do estado final para conferencia.

Saida: ~/fusion-timeline-export/<nome do design>/timeline.json e modelo.step
Unidades no JSON: comprimentos em mm, areas em mm2, volumes em mm3, angulos em graus.
Expressoes de parametros ficam como o usuario escreveu (com as unidades dele).
O script nao salva o documento.
"""

import adsk.core
import adsk.fusion
import datetime
import json
import math
import os
import re
import traceback

SAIDA_BASE = os.path.expanduser("~/fusion-timeline-export")
FORMATO = "fusion-timeline-export/4"

# atributos tentados quando um objeto nao tem tratamento especifico
ATRIBUTOS_GENERICOS = [
    "profile", "operation", "extentOne", "extentTwo", "startExtent", "hasTwoExtents",
    "taperAngleOne", "taperAngleTwo", "isSolid", "axis", "angle", "extentDefinition",
    "edgeSets", "inputEntities", "faces", "insideThickness", "outsideThickness", "isTangentChain",
    "quantityOne", "quantityTwo", "distanceOne", "distanceTwo", "directionOneEntity",
    "directionTwoEntity", "isSymmetricInDirectionOne", "isSymmetricInDirectionTwo",
    "quantity", "totalAngle", "isSymmetric", "patternEntityType", "patternComputeOption",
    "mirrorPlane", "targetBody", "toolBodies", "isKeepToolBodies", "holeType", "diameter",
    "depth", "position", "direction", "tipAngle", "counterboreDiameter", "counterboreDepth",
    "countersinkAngle", "countersinkDiameter", "path", "sections", "rails", "distance",
    "offset", "planarEntity", "definition", "participantBodies", "radius", "edges",
    "isRollingBallCorner", "chamferType", "distanceTwoValue", "isFlipped", "isChained",
    "entity", "entityOne", "entityTwo", "orientation", "twistAngle", "taperAngle",
    "bodies", "splitTool", "splittingTool", "isSplittingToolExtended", "scaleFactor",
    "point", "isUniform", "xScale", "yScale", "zScale", "pathOrProfile", "guideRail",
    # juntas, ocorrencias, movimentos, copias
    "jointMotion", "jointType", "geometryOrOriginOne", "geometryOrOriginTwo", "occurrenceOne",
    "occurrenceTwo", "slideDirection", "slideDirectionVector", "rotationAxis", "rotationValue",
    "slideValue", "transform", "component", "isGrounded", "defineAsFreeMove", "sourceBody",
    "sourceBodies", "keyPoint", "originPoint", "geometry", "entityOne", "entityTwo",
    "primaryAxisVector", "secondaryAxisVector", "thirdAxisVector", "originOffset",
    "angleValue", "angle", "offsetX", "offsetY", "offsetZ", "isFlipped",
]

ATRIBUTOS_RESTRICAO = [
    "point", "entity", "line", "lineOne", "lineTwo", "curveOne", "curveTwo", "entityOne",
    "entityTwo", "symmetryLine", "midPointCurve", "pointOne", "pointTwo", "circle", "curve",
    "circleOne", "circleTwo", "polygonCenter",
]

ATRIBUTOS_COTA = [
    "entityOne", "entityTwo", "entity", "lineOne", "lineTwo", "orientation", "curve",
    "line", "point", "circle",
]


# propriedades que a introspeccao nao deve seguir: grandes, circulares ou sem valor para reconstruir
LISTA_NEGRA = {
    "objectType", "isValid", "attributes", "nativeObject", "assemblyContext", "parentComponent",
    "parentDesign", "parentSketch", "parentFeature", "timelineObject", "healthState",
    "errorOrWarningMessage", "entityToken", "thisown", "this", "baseFeature", "appearance",
    "material", "boundingBox", "physicalProperties", "revisionId", "sketchCurves", "sketchPoints",
    "sketchDimensions", "geometricConstraints", "profiles", "sketchTexts", "meshManager",
    "linkedFeatures", "dependentFeatures", "nextFeature", "previousFeature",
    "evaluator", "worldGeometry", "textureMapControl", "name",
}


def propriedades(obj):
    """Nomes das propriedades que a classe SWIG da API declara (property), na ordem da classe."""
    nomes = []
    for cls in type(obj).__mro__:
        for nome, valor in vars(cls).items():
            if isinstance(valor, property) and not nome.startswith("_") and nome not in LISTA_NEGRA:
                if nome not in nomes:
                    nomes.append(nome)
    return nomes


def L(v):
    """cm (unidade interna da API) para mm."""
    return None if v is None else round(v * 10.0, 6)


def ponto(p):
    return [L(p.x), L(p.y), L(p.z)] if p else None


def vetor(v):
    return [round(v.x, 9), round(v.y, 9), round(v.z, 9)] if v else None


def tipo(obj):
    try:
        return obj.objectType.split("::")[-1]
    except Exception:
        return type(obj).__name__


def tenta(f, padrao=None):
    try:
        return f()
    except Exception:
        return padrao


class Exportador:
    def __init__(self, app, design):
        self.app = app
        self.design = design
        self.ids_sketch = {}  # nome do sketch -> {entityToken: id}
        self.avisos = []

    # ------------------------------------------------------------------ referencias
    def parametro(self, p):
        if p is None:
            return None
        d = {
            "param": p.name,
            "expressao": tenta(lambda: p.expression),
            "unidade": tenta(lambda: p.unit),
            "valor_interno": tenta(lambda: p.value),
        }
        criado = tenta(lambda: p.createdBy)
        if criado is not None:
            d["criado_por"] = tenta(lambda: criado.name)
        papel = tenta(lambda: p.role)
        if papel:
            d["papel"] = papel
        return d

    def id_entidade_sketch(self, ent):
        sk = tenta(lambda: ent.parentSketch)
        if sk is None:
            return None
        nome = sk.name
        tabela = self.ids_sketch.get(nome)
        token = tenta(lambda: ent.entityToken)
        t = tipo(ent)
        d = {"sketch": nome, "id": tabela.get(token) if (tabela and token) else None, "tipo": t}
        # geometria no espaco do modelo: permite achar a entidade mesmo sem id
        # (linha de eixo projetada, entidade de outro estado da timeline)
        if t == "SketchPoint":
            d["xyz_mundo"] = tenta(lambda: ponto(ent.worldGeometry))
        elif t == "SketchLine":
            d["inicio_mundo"] = tenta(lambda: ponto(ent.startSketchPoint.worldGeometry))
            d["fim_mundo"] = tenta(lambda: ponto(ent.endSketchPoint.worldGeometry))
        elif t in ("SketchCircle", "SketchArc"):
            d["centro_mundo"] = tenta(lambda: ponto(ent.centerSketchPoint.worldGeometry))
            d["raio"] = tenta(lambda: L(ent.radius))
        return d

    def aresta(self, e):
        d = {"ref": "aresta", "corpo": tenta(lambda: e.body.name),
             "geometria": tenta(lambda: tipo(e.geometry))}
        ev = tenta(lambda: e.evaluator)
        if ev:
            r = tenta(lambda: ev.getParameterExtents())
            if r and r[0]:
                ok, pt = ev.getPointAtParameter((r[1] + r[2]) / 2.0)
                if ok:
                    d["ponto_medio"] = ponto(pt)
            ok_s = tenta(lambda: e.startVertex.geometry)
            ok_e = tenta(lambda: e.endVertex.geometry)
            if ok_s:
                d["inicio"] = ponto(ok_s)
            if ok_e:
                d["fim"] = ponto(ok_e)
        return d

    def face(self, f):
        d = {"ref": "face", "corpo": tenta(lambda: f.body.name),
             "geometria": tenta(lambda: tipo(f.geometry)),
             "area_mm2": tenta(lambda: round(f.area * 100.0, 6))}
        pt = tenta(lambda: f.pointOnFace)
        if pt:
            d["ponto"] = ponto(pt)
            r = tenta(lambda: f.evaluator.getNormalAtPoint(pt))
            if r and r[0]:
                d["normal"] = vetor(r[1])
        return d

    def perfil(self, p):
        sk = tenta(lambda: p.parentSketch)
        d = {"ref": "perfil", "sketch": tenta(lambda: sk.name)}
        if sk:
            for k in range(sk.profiles.count):
                if tenta(lambda: sk.profiles.item(k) == p, False):
                    d["indice"] = k
                    break
        ap = tenta(lambda: p.areaProperties(adsk.fusion.CalculationAccuracy.MediumCalculationAccuracy))
        if ap:
            d["area_mm2"] = round(ap.area * 100.0, 6)
            d["centroide"] = ponto(ap.centroid)
        return d

    def detalha(self, obj, prof=0):
        """Todos os atributos do objeto: a lista conhecida e, depois, toda propriedade que a
        classe da API declara (descoberta por introspeccao), menos as da lista negra."""
        d = {"tipo": tipo(obj)}
        erros = {}
        vistos = set()
        # a descoberta so vale perto do passo (prof <= 2); mais fundo fica a lista conhecida
        for a in ATRIBUTOS_GENERICOS + (propriedades(obj) if prof <= 2 else []):
            if a in vistos:
                continue
            vistos.add(a)
            try:
                v = getattr(obj, a)
            except AttributeError:
                continue
            except Exception as e:  # o Fusion levanta RuntimeError em propriedades indisponiveis
                erros[a] = str(e)
                continue
            if v is None or callable(v):
                continue
            try:
                d[a] = self.descreve(v, prof + 1)
            except Exception as e:
                erros[a] = str(e)
        if erros:
            d["_erros"] = erros
        return d

    def descreve(self, obj, prof=0):
        if obj is None or isinstance(obj, (bool, int, float, str)):
            return obj
        if prof == 0:
            return self.detalha(obj, 0)
        t = tipo(obj)
        if t in ("ModelParameter", "UserParameter", "Parameter"):
            return self.parametro(obj)
        if t == "BRepEdge":
            return self.aresta(obj)
        if t == "BRepFace":
            return self.face(obj)
        if t == "BRepBody":
            return {"ref": "corpo", "nome": tenta(lambda: obj.name),
                    "componente": tenta(lambda: obj.parentComponent.name)}
        if t == "BRepVertex":
            return {"ref": "vertice", "ponto": ponto(obj.geometry)}
        if t in ("ConstructionPlane", "ConstructionAxis", "ConstructionPoint"):
            return {"ref": t, "nome": tenta(lambda: obj.name)}
        if t == "Profile":
            return self.perfil(obj)
        if t == "Sketch":
            return {"ref": "sketch", "nome": obj.name}
        if t.startswith("Sketch") and tenta(lambda: obj.parentSketch) is not None:
            return self.id_entidade_sketch(obj)
        if t == "Point3D":
            return ponto(obj)
        if t == "Vector3D":
            return vetor(obj)
        if t == "Matrix3D":
            return list(obj.asArray())
        if t == "Occurrence":
            return {"ref": "ocorrencia", "nome": obj.name, "componente": obj.component.name}
        if t == "Component":
            return {"ref": "componente", "nome": obj.name}
        if tenta(lambda: obj.timelineObject) is not None and t.endswith("Feature"):
            return {"ref": "feature", "nome": tenta(lambda: obj.name), "tipo": t}
        # colecoes da API (count + item) e vetores (BRepBodyVector e semelhantes)
        n = tenta(lambda: obj.count)
        if isinstance(n, int) and hasattr(obj, "item"):
            return [self.descreve(obj.item(i), prof + 1) for i in range(n)]
        if t.endswith("Vector") or isinstance(obj, (list, tuple)):
            itens = tenta(lambda: list(obj))
            if itens is not None:
                return [self.descreve(x, prof + 1) for x in itens]
        if prof >= 4:
            return {"tipo": t}
        return self.detalha(obj, prof)

    def origem_ref(self, ent):
        """A geometria do modelo de onde veio uma entidade projetada no sketch."""
        ref = tenta(lambda: ent.referencedEntity)
        if ref is None:
            return None
        try:
            return self.descreve(ref, 1)
        except Exception as e:
            return {"erro": str(e)}

    # ------------------------------------------------------------------ sketches
    def sketch(self, sk):
        tabela = {}
        self.ids_sketch[sk.name] = tabela

        def registra(ent, prefixo):
            token = tenta(lambda: ent.entityToken)
            novo = "%s%d" % (prefixo, len([1 for v in tabela.values() if v.startswith(prefixo)]) + 1)
            if token is not None:
                tabela[token] = novo
            return novo

        pontos = []
        for i in range(sk.sketchPoints.count):
            p = sk.sketchPoints.item(i)
            pid = registra(p, "p")
            pontos.append({
                "id": pid,
                "xyz": ponto(p.geometry),
                "fixo": tenta(lambda: p.isFixed),
                "referencia": tenta(lambda: p.isReference),
            })
            if pontos[-1]["referencia"]:
                # de onde veio o ponto projetado (vertice do modelo, ponto de outro sketch...):
                # o conversor projeta a mesma origem no SolidCraft, com vinculo
                pontos[-1]["origem_ref"] = self.origem_ref(p)

        def pid(p):
            token = tenta(lambda: p.entityToken)
            return tabela.get(token) if token else None

        curvas = []
        for i in range(sk.sketchCurves.count):
            c = sk.sketchCurves.item(i)
            t = tipo(c)
            d = {"id": registra(c, "c"), "tipo": t,
                 "construcao": tenta(lambda: c.isConstruction),
                 "referencia": tenta(lambda: c.isReference),
                 "fixo": tenta(lambda: c.isFixed)}
            if d["referencia"]:
                d["origem_ref"] = self.origem_ref(c)
            try:
                if t == "SketchLine":
                    d["inicio"] = pid(c.startSketchPoint)
                    d["fim"] = pid(c.endSketchPoint)
                elif t == "SketchCircle":
                    d["centro"] = pid(c.centerSketchPoint)
                    d["raio"] = L(c.radius)
                elif t == "SketchArc":
                    d["centro"] = pid(c.centerSketchPoint)
                    d["inicio"] = pid(c.startSketchPoint)
                    d["fim"] = pid(c.endSketchPoint)
                    d["raio"] = L(c.radius)
                    g = c.geometry
                    d["angulo_inicial"] = round(math.degrees(g.startAngle), 9)
                    d["angulo_final"] = round(math.degrees(g.endAngle), 9)
                elif t == "SketchEllipse":
                    d["centro"] = pid(c.centerSketchPoint)
                    d["raio_maior"] = L(c.geometry.majorRadius)
                    d["raio_menor"] = L(c.geometry.minorRadius)
                    d["eixo_maior"] = vetor(c.geometry.majorAxis)
                elif t == "SketchFittedSpline":
                    d["pontos_de_passagem"] = [pid(c.fitPoints.item(k)) for k in range(c.fitPoints.count)]
                elif t in ("SketchFixedSpline", "SketchControlPointSpline"):
                    g = c.geometry
                    ok, pts, grau, nos, racional, pesos, periodica = g.getData()
                    d["grau"] = grau
                    d["pontos_de_controle"] = [ponto(p) for p in pts]
                    d["nos"] = list(nos)
                    d["pesos"] = list(pesos) if racional else None
                    d["periodica"] = periodica
                else:
                    d["geometria"] = self.descreve(c.geometry, 2)
            except Exception as e:
                d["erro"] = str(e)
            curvas.append(d)

        restricoes = []
        for i in range(sk.geometricConstraints.count):
            r = sk.geometricConstraints.item(i)
            d = self.detalha(r, 2)
            restricoes.append(d)

        cotas = []
        for i in range(sk.sketchDimensions.count):
            c = sk.sketchDimensions.item(i)
            d = self.detalha(c, 2)
            d["dirigente"] = tenta(lambda: c.isDriving)
            d["parametro"] = self.parametro(tenta(lambda: c.parameter))
            cotas.append(d)

        perfis = []
        for k in range(sk.profiles.count):
            p = sk.profiles.item(k)
            d = self.perfil(p)
            d["indice"] = k
            lacos = []
            for li in range(p.profileLoops.count):
                laco = p.profileLoops.item(li)
                lacos.append({
                    "externo": laco.isOuter,
                    "curvas": [self.descreve(laco.profileCurves.item(ci).sketchEntity, 3)
                               for ci in range(laco.profileCurves.count)],
                })
            d["lacos"] = lacos
            perfis.append(d)

        return {
            "plano": self.descreve(tenta(lambda: sk.referencePlane), 2),
            "transformacao": tenta(lambda: list(sk.transform.asArray())),
            "origem": tenta(lambda: ponto(sk.origin)),
            "eixo_x": tenta(lambda: vetor(sk.xDirection)),
            "eixo_y": tenta(lambda: vetor(sk.yDirection)),
            "pontos": pontos,
            "curvas": curvas,
            "restricoes": restricoes,
            "cotas": cotas,
            "perfis": perfis,
        }

    # ------------------------------------------------------------------ medicoes
    def corpos(self):
        out = []
        for ci in range(self.design.allComponents.count):
            comp = self.design.allComponents.item(ci)
            for bi in range(comp.bRepBodies.count):
                b = comp.bRepBodies.item(bi)
                d = {"componente": comp.name, "nome": b.name, "solido": b.isSolid,
                     "visivel": tenta(lambda: b.isVisible)}
                bb = tenta(lambda: b.boundingBox)
                if bb:
                    d["caixa_min"] = ponto(bb.minPoint)
                    d["caixa_max"] = ponto(bb.maxPoint)
                pp = tenta(lambda: b.physicalProperties)
                if pp and b.isSolid:
                    d["volume_mm3"] = round(pp.volume * 1000.0, 4)
                    d["area_mm2"] = round(pp.area * 100.0, 4)
                    d["centro_de_massa"] = ponto(pp.centerOfMass)
                out.append(d)
        return out

    # ------------------------------------------------------------------ montagem, aparencias, variantes
    @staticmethod
    def matriz_mm(m):
        """Matrix3D do Fusion (translacao em cm) como lista de 16 numeros, translacao em mm."""
        a = list(m.asArray())
        for k in (3, 7, 11):
            a[k] = round(a[k] * 10.0, 9)
        return [round(v, 12) for v in a]

    def montagem(self):
        raiz = self.design.rootComponent
        ocorrencias = []
        for i in range(raiz.allOccurrences.count):
            o = raiz.allOccurrences.item(i)
            ocorrencias.append({
                "nome": o.name,
                "caminho": tenta(lambda: o.fullPathName),
                "componente": tenta(lambda: o.component.name),
                "pai": tenta(lambda: o.assemblyContext.name) if tenta(lambda: o.assemblyContext) else None,
                "transform_mundo": tenta(lambda: self.matriz_mm(o.transform2)),
                "transform_no_pai": tenta(lambda: self.matriz_mm(o.transform)),
                "fixa": tenta(lambda: o.isGrounded),
                "referenciada": tenta(lambda: o.isReferencedComponent),
                "visivel": tenta(lambda: o.isLightBulbOn),
            })
        return {"raiz": raiz.name, "ocorrencias": ocorrencias}

    @staticmethod
    def cor(aparencia):
        """Primeira cor da aparencia (#rrggbb e opacidade), quando ela tem uma."""
        props = tenta(lambda: aparencia.appearanceProperties)
        if props is None:
            return None, None
        for i in range(props.count):
            p = props.item(i)
            if tipo(p) == "ColorProperty":
                c = tenta(lambda: p.value)
                if c is not None:
                    return "#%02x%02x%02x" % (c.red, c.green, c.blue), round(c.opacity / 255.0, 4)
        return None, None

    def aparencias(self):
        saida = []
        for ci in range(self.design.allComponents.count):
            comp = self.design.allComponents.item(ci)
            for bi in range(comp.bRepBodies.count):
                b = comp.bRepBodies.item(bi)
                ap = tenta(lambda: b.appearance)
                cor, opacidade = self.cor(ap) if ap else (None, None)
                saida.append({"componente": comp.name, "corpo": b.name,
                              "aparencia": tenta(lambda: ap.name), "cor": cor, "opacidade": opacidade,
                              "material": tenta(lambda: b.material.name)})
        return saida

    def variantes(self, pasta):
        """Mede os corpos com outros valores de parametro e restaura os originais (nao salva).
        As variantes vem de ~/fusion-timeline-export/variantes.json ({"<documento>" ou "*": [{nome: expressao}]});
        sem o arquivo, cada parametro inteiro sem unidade (1 a 20) e testado com o valor + 1 (no maximo 4)."""
        up = self.design.userParameters
        nome_doc = tenta(lambda: self.app.activeDocument.name)
        conjuntos = None
        arquivo = os.path.join(SAIDA_BASE, "variantes.json")
        if os.path.exists(arquivo):
            try:
                with open(arquivo, encoding="utf-8") as f:
                    cfg = json.load(f)
                conjuntos = cfg.get(nome_doc) or cfg.get("*")
            except Exception as e:
                self.avisos.append("variantes.json ilegivel: %s" % e)
        if conjuntos is None:
            conjuntos = []
            for i in range(up.count):
                p = up.item(i)
                if (p.unit or "") == "" and re.fullmatch(r"\s*\d+\s*", p.expression or "") and 1 <= int(p.expression) <= 20:
                    conjuntos.append({p.name: str(int(p.expression) + 1)})
                if len(conjuntos) >= 4:
                    break
        originais = {up.item(i).name: up.item(i).expression for i in range(up.count)}
        resultado = []
        for conjunto in conjuntos:
            r = {"parametros": conjunto, "erros": []}
            try:
                for nome, expr in conjunto.items():
                    p = up.itemByName(nome)
                    if p is None:
                        r["erros"].append("parametro %s nao existe" % nome)
                        continue
                    p.expression = str(expr)
                adsk.doEvents()
                r["corpos"] = self.corpos()
                r["erros_timeline"] = [
                    tenta(lambda: self.design.timeline.item(k).name)
                    for k in range(self.design.timeline.count)
                    if tenta(lambda: self.design.timeline.item(k).healthState, 0) == 2]
            except Exception as e:
                r["erros"].append(str(e))
            finally:
                for nome in conjunto:
                    p = up.itemByName(nome)
                    if p is not None and nome in originais:
                        tenta(lambda: setattr(p, "expression", originais[nome]))
                adsk.doEvents()
            resultado.append(r)
        return resultado

    # ------------------------------------------------------------------ timeline
    def item(self, obj):
        ent = tenta(lambda: obj.entity)
        t = tipo(ent) if ent is not None else None
        d = {
            "indice": obj.index,
            "nome": tenta(lambda: obj.name),
            "tipo": t,
            "suprimido": tenta(lambda: obj.isSuppressed),
            "componente": tenta(lambda: ent.parentComponent.name),
            "saude": tenta(lambda: obj.healthState),
            "mensagem_saude": tenta(lambda: obj.errorOrWarningMessage) or None,
        }
        if ent is None:
            return d
        try:
            if t == "Sketch":
                d["sketch"] = self.sketch(ent)
            else:
                d["dados"] = self.descreve(ent, 0)
                # parametros criados por este passo (cobre features sem tratamento especifico)
                params = []
                for i in range(self.design.allParameters.count):
                    p = self.design.allParameters.item(i)
                    criado = tenta(lambda: p.createdBy)
                    if criado is not None and tenta(lambda: criado == ent, False):
                        params.append(self.parametro(p))
                if params:
                    d["parametros"] = params
        except Exception:
            d["erro"] = traceback.format_exc()
        return d

    def executa(self, pasta):
        tl = self.design.timeline
        marcador_original = tl.markerPosition
        itens = {}
        grupos = []
        try:
            fila = [tl.item(i) for i in range(tl.count)]
            while fila:
                o = fila.pop(0)
                if tenta(lambda: o.isGroup, False):
                    g = adsk.fusion.TimelineGroup.cast(o)
                    filhos = [g.item(j) for j in range(g.count)]
                    grupos.append({"nome": g.name, "itens": [f.index for f in filhos]})
                    fila = filhos + fila
                    continue
                itens[o.index] = o
            passos = []
            for idx in sorted(itens):
                o = itens[idx]
                adsk.doEvents()
                ent = tenta(lambda: o.entity)
                if tipo(ent) == "Sketch":
                    # o sketch so existe depois do proprio passo
                    tenta(lambda: o.rollTo(False))
                    d = self.item(o)
                    d["lido_em"] = "depois"
                else:
                    # entradas (perfil, arestas, faces, corpos participantes) so existem antes do passo
                    tenta(lambda: o.rollTo(True))
                    d = self.item(o)
                    d["lido_em"] = "antes"
                    tenta(lambda: o.rollTo(False))
                    if ent is not None and hasattr(type(ent), "bodies"):
                        d["corpos_resultantes"] = tenta(lambda: self.descreve(ent.bodies, 1))
                    if d.get("erro"):
                        # nao deu para ler antes: tenta depois
                        d2 = self.item(o)
                        if not d2.get("erro"):
                            d2["lido_em"] = "depois"
                            d2["corpos_resultantes"] = d.get("corpos_resultantes")
                            d = d2
                d["corpos_apos"] = tenta(self.corpos, [])
                passos.append(d)
        finally:
            tl.markerPosition = marcador_original
        for d in passos:
            if d.get("mensagem_saude"):
                # o proprio Fusion acusa problema neste passo (referencia perdida, calculo falhou)
                self.avisos.append("item %d (%s): o Fusion acusa: %s" % (
                    d["indice"], d["nome"], re.sub(r"<[^>]+>", " ", d["mensagem_saude"])[:160]))
            if d.get("erro"):
                self.avisos.append("item %d (%s): erro ao ler" % (d["indice"], d["nome"]))
            elif (d.get("dados") or {}).get("_erros") and d.get("tipo") not in (
                    "Occurrence", "Joint", "AsBuiltJoint", "RigidGroup", "Snapshot"):
                # propriedades de componentes e juntas que o Fusion nao expoe fora do passo nao
                # fazem falta para reconstruir: ficam so em _erros, sem virar aviso
                self.avisos.append("item %d (%s): atributos nao lidos: %s" % (
                    d["indice"], d["nome"], ", ".join(sorted(d["dados"]["_erros"]))))

        usuario = [self.parametro(self.design.userParameters.item(i))
                   for i in range(self.design.userParameters.count)]
        modelo = [self.parametro(self.design.allParameters.item(i))
                  for i in range(self.design.allParameters.count)]

        resultado = {
            "formato": FORMATO,
            "exportado_em": datetime.datetime.now().isoformat(timespec="seconds"),
            "fusion_versao": tenta(lambda: self.app.version),
            "documento": tenta(lambda: self.app.activeDocument.name),
            "design_parametrico": self.design.designType == adsk.fusion.DesignTypes.ParametricDesignType,
            "unidades_usuario": tenta(lambda: self.design.unitsManager.defaultLengthUnits),
            "unidades_json": {"comprimento": "mm", "area": "mm2", "volume": "mm3", "angulo": "graus",
                              "valor_interno": "cm ou rad (unidade da API do Fusion)"},
            "parametros_usuario": usuario,
            "parametros_todos": modelo,
            "grupos_timeline": grupos,
            "timeline": passos,
            "corpos_final": self.corpos(),
            "montagem": tenta(self.montagem),
            "aparencias": tenta(self.aparencias, []),
            "variantes": tenta(lambda: self.variantes(pasta), []),
            "avisos": self.avisos,
        }
        caminho = os.path.join(pasta, "timeline.json")
        with open(caminho, "w", encoding="utf-8") as f:
            json.dump(resultado, f, ensure_ascii=False, indent=1)

        step = os.path.join(pasta, "modelo.step")
        try:
            em = self.design.exportManager
            em.execute(em.createSTEPExportOptions(step, self.design.rootComponent))
        except Exception:
            self.avisos.append("falhou ao exportar STEP")
            step = None
        return caminho, step, len(passos)


def nome_pasta(nome):
    return re.sub(r"[^\w\-. ]+", "_", nome or "design").strip() or "design"


def run(context):
    ui = None
    try:
        app = adsk.core.Application.get()
        ui = app.userInterface
        design = adsk.fusion.Design.cast(app.activeProduct)
        if not design:
            ui.messageBox("Abra um design (workspace Design) antes de rodar o FusionTimelineExport.")
            return
        if design.designType != adsk.fusion.DesignTypes.ParametricDesignType:
            ui.messageBox("Este design nao tem historico (Direct Modeling). Nada a exportar como timeline.")
            return
        pasta = os.path.join(SAIDA_BASE, nome_pasta(app.activeDocument.name))
        os.makedirs(pasta, exist_ok=True)
        ex = Exportador(app, design)
        caminho, step, n = ex.executa(pasta)
        msg = "Timeline exportada: %d passos.\n\n%s" % (n, caminho)
        if step:
            msg += "\n%s" % step
        if ex.avisos:
            msg += "\n\nAvisos: %d (veja 'avisos' no JSON)." % len(ex.avisos)
        msg += "\n\nO documento nao foi salvo; se o Fusion pedir para salvar ao fechar, pode recusar."
        ui.messageBox(msg)
    except Exception:
        if ui:
            ui.messageBox("Falhou:\n%s" % traceback.format_exc())
