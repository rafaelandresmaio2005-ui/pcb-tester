"""Ligações reais da placa, calculadas a partir do cobre do .kicad_pcb.

Não confia nas nets escritas no ficheiro da PCB. Junta, camada a camada, tudo o
que fisicamente se toca: pads, pistas, vias, zonas preenchidas e desenhos em
cobre. Cada grupo de cobre ligado é uma "ilha".

Depois compara as ilhas com o esquemático:

- pista em falta (aberto): uma net do esquemático ficou partida em várias ilhas;
- curto-circuito: uma ilha junta pinos de nets diferentes;
- componente ou pino do esquemático que não existe na PCB.

E gera a netlist "como fabricada", que é a que a simulação usa. Assim, se faltar
uma pista na placa, o circuito simulado também fica sem essa ligação.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import sexpr as sx
from .biblioteca import e_conector, nao_montado, so_montadas
from .kicad_pcb import _arc_points, _f, _layer, _net_name, _rot, _shape_polylines, _xy
from .netlist import Component, Netlist
from .nomes import e_massa

EPS = 1e-4  # mm: cobre a esta distância conta como a tocar


# --- geometria -----------------------------------------------------------------


def _pt_seg(px, py, ax, ay, bx, by) -> float:
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _orient(ax, ay, bx, by, cx, cy) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _seg_seg(a, b) -> float:
    """Distância mínima entre dois segmentos (x1, y1, x2, y2)."""
    ax, ay, bx, by = a
    cx, cy, dx, dy = b
    d1, d2 = _orient(ax, ay, bx, by, cx, cy), _orient(ax, ay, bx, by, dx, dy)
    d3, d4 = _orient(cx, cy, dx, dy, ax, ay), _orient(cx, cy, dx, dy, bx, by)
    if ((d1 > 0 > d2) or (d1 < 0 < d2)) and ((d3 > 0 > d4) or (d3 < 0 < d4)):
        return 0.0
    return min(
        _pt_seg(ax, ay, cx, cy, dx, dy),
        _pt_seg(bx, by, cx, cy, dx, dy),
        _pt_seg(cx, cy, ax, ay, bx, by),
        _pt_seg(dx, dy, ax, ay, bx, by),
    )


class Cap:
    """Segmento com espessura (pista, linha em cobre, pad oval ou redondo)."""

    __slots__ = ("seg", "r", "bbox")

    def __init__(self, ax, ay, bx, by, r):
        self.seg = (ax, ay, bx, by)
        self.r = r
        self.bbox = (min(ax, bx) - r, min(ay, by) - r, max(ax, bx) + r, max(ay, by) + r)


class Poly:
    """Polígono preenchido (pad retangular, zona, polígono em cobre)."""

    __slots__ = ("pts", "edges", "bbox", "cell", "grid", "rows")

    def __init__(self, pts):
        pts = [tuple(p) for p in pts]
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts = pts[:-1]
        self.pts = pts
        n = len(pts)
        self.edges = [(*pts[i], *pts[(i + 1) % n]) for i in range(n)]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        self.bbox = (min(xs), min(ys), max(xs), max(ys))
        self.grid = self.rows = None
        if n > 40:  # zonas: índice das arestas por célula e por faixa horizontal
            self.cell = 1.0
            self.grid = defaultdict(list)
            self.rows = defaultdict(list)
            for i, (x1, y1, x2, y2) in enumerate(self.edges):
                for cx in range(int(min(x1, x2) // 1), int(max(x1, x2) // 1) + 1):
                    for cy in range(int(min(y1, y2) // 1), int(max(y1, y2) // 1) + 1):
                        self.grid[(cx, cy)].append(i)
                for cy in range(int(min(y1, y2) // 1), int(max(y1, y2) // 1) + 1):
                    self.rows[cy].append(i)

    def edges_near(self, bbox):
        if self.grid is None:
            return self.edges
        x1, y1, x2, y2 = bbox
        idx = set()
        for cx in range(int(x1 // 1), int(x2 // 1) + 1):
            for cy in range(int(y1 // 1), int(y2 // 1) + 1):
                idx.update(self.grid.get((cx, cy), ()))
        return [self.edges[i] for i in idx]

    def contains(self, x, y) -> bool:
        b = self.bbox
        if not (b[0] <= x <= b[2] and b[1] <= y <= b[3]):
            return False
        edges = self.edges if self.rows is None else [self.edges[i] for i in self.rows.get(int(y // 1), ())]
        inside = False
        for x1, y1, x2, y2 in edges:
            if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
        return inside


def _bbox_hit(a, b, m=0.0) -> bool:
    return a[0] - m <= b[2] and b[0] - m <= a[2] and a[1] - m <= b[3] and b[1] - m <= a[3]


def _touch(s, t) -> bool:
    if not _bbox_hit(s.bbox, t.bbox, EPS):
        return False
    if isinstance(s, Cap) and isinstance(t, Cap):
        return _seg_seg(s.seg, t.seg) <= s.r + t.r + EPS
    if isinstance(s, Poly) and isinstance(t, Cap):
        s, t = t, s
    if isinstance(s, Cap):  # cápsula contra polígono
        ax, ay, bx, by = s.seg
        if t.contains(ax, ay) or t.contains(bx, by):
            return True
        return any(_seg_seg(s.seg, e) <= s.r + EPS for e in t.edges_near(s.bbox))
    # polígono contra polígono: o pequeno contra o grande
    if len(s.pts) > len(t.pts):
        s, t = t, s
    if any(t.contains(x, y) for x, y in s.pts):
        return True
    near = t.edges_near(s.bbox)
    if any(s.contains(e[0], e[1]) for e in near):
        return True
    return any(_seg_seg(e, f) <= EPS for e in s.edges for f in near)


def _rect(cx, cy, w, h, rot):
    return Poly([(cx + x, cy + y) for x, y in (_rot(px, py, rot) for px, py in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)))])


def _roundrect(cx, cy, w, h, rot, r):
    if r <= 0:
        return _rect(cx, cy, w, h, rot)
    r = min(r, w / 2, h / 2)
    pts = []
    for (qx, qy), a0 in (((w / 2 - r, -h / 2 + r), -90), ((w / 2 - r, h / 2 - r), 0), ((-w / 2 + r, h / 2 - r), 90), ((-w / 2 + r, -h / 2 + r), 180)):
        for i in range(4):
            a = math.radians(a0 + 90 * i / 3)
            pts.append((qx + r * math.cos(a), qy + r * math.sin(a)))
    return Poly([(cx + x, cy + y) for x, y in (_rot(px, py, rot) for px, py in pts)])


def _oval(cx, cy, w, h, rot):
    if abs(w - h) < 1e-9:
        return Cap(cx, cy, cx, cy, w / 2)
    if w > h:
        d, r = (w - h) / 2, h / 2
        (ax, ay), (bx, by) = _rot(-d, 0, rot), _rot(d, 0, rot)
    else:
        d, r = (h - w) / 2, w / 2
        (ax, ay), (bx, by) = _rot(0, -d, rot), _rot(0, d, rot)
    return Cap(cx + ax, cy + ay, cx + bx, cy + by, r)


def _width(node) -> float:
    st = sx.child(node, "stroke")
    w = sx.value(st, "width") if st is not None else None
    if w is None:
        w = sx.value(node, "width", "0")
    return _f(w)


def _filled(node, omissao: bool = False) -> bool:
    fill = sx.child(node, "fill")
    if fill is None:
        return omissao
    v = fill[1] if len(fill) > 1 and isinstance(fill[1], str) else sx.value(fill, "type", "")
    return v in ("yes", "solid")


def _drawing_shapes(node, kind, tf) -> list:
    """Desenho em cobre (gr_*/fp_* ou primitiva de um pad) em formas, já em coordenadas absolutas."""
    w = _width(node)
    k = kind[3:]
    polys = [[tf(*p) for p in poly] for poly in _shape_polylines(node, kind)]
    out: list = []
    for poly in polys:
        if len(poly) > 2 and _filled(node, k in ("poly", "polygon")):
            out.append(Poly(poly))
        if w > 0 or not out:
            r = max(w / 2, 1e-3)
            out += [Cap(*a, *b, r) for a, b in zip(poly, poly[1:])]
    return out


# --- leitura do cobre ------------------------------------------------------------


@dataclass
class Item:
    tipo: str  # "pad" | "pista" | "via" | "zona" | "desenho"
    camadas: frozenset[str]
    formas: list
    net_ficheiro: str = ""  # net escrita no .kicad_pcb (só para mensagens)
    ref: str = ""
    pad: str = ""
    x: float = 0.0
    y: float = 0.0
    so_net: str | None = None  # zona por preencher: só liga ao que é da mesma net
    so_placa: bool = False  # pad de uma peça que se pôs só na PCB ("not in schematic")
    # Pads e vias com "remove unused layers": nestas camadas o anel só existe se algo da mesma net lá tocar;
    # para o resto só lá está o furo.
    sem_anel: frozenset = frozenset()
    furo: object = None
    broca: float = 0.0  # vias: diâmetro do furo acabado (mm)
    # O elemento do ficheiro de onde vem: ("segment", 12) é o 12.º `segment` da raiz (para o `avarias.py` o tirar).
    origem: tuple[str, int] | None = None
    bbox: tuple = (0, 0, 0, 0)

    def __post_init__(self):
        bs = [f.bbox for f in self.formas]
        self.bbox = (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def _contacto(a: Item, b: Item) -> bool:
    """As formas de dois itens tocam-se nalguma camada em comum?"""
    comuns = a.camadas & b.camadas
    if not comuns:
        return False
    fa = [a.furo] if a.furo is not None and comuns <= a.sem_anel and a.net_ficheiro != b.net_ficheiro else a.formas
    fb = [b.furo] if b.furo is not None and comuns <= b.sem_anel and a.net_ficheiro != b.net_ficheiro else b.formas
    return any(_touch(s, t) for s in fa for t in fb)


def _anel(node, camadas: frozenset, order, x, y, rot=0.0) -> dict:
    """`sem_anel` e `furo` de um pad ou via com as camadas não usadas removidas."""
    broca = sx.child(node, "drill")
    if broca is None or not (sx.has_flag(node, "remove_unused_layers") or sx.has_flag(node, "remove_unused_layer")):
        return {}
    medidas = [_f(v) for v in broca[1:] if isinstance(v, str) and re.fullmatch(r"[\d.]+", v)]
    if not medidas:
        return {}
    pontas = sorted((order.index(c) for c in camadas)) if sx.has_flag(node, "keep_end_layers") else []
    fora = {order[pontas[0]], order[pontas[-1]]} if pontas else set()
    return {"sem_anel": camadas - fora, "furo": _oval(x, y, medidas[0], medidas[-1], rot)}


def _caixa_texto(t, tf) -> Poly | None:
    """A caixa que um texto ocupa, aproximada pelo tamanho da letra (None se está escondido ou vazio)."""
    texto = next((v for v in t[1:] if isinstance(v, str) and v not in ("reference", "value", "user", "locked")), "")
    efeitos, at = sx.child(t, "effects"), sx.child(t, "at")
    if not texto.strip() or at is None or sx.has_flag(t, "hide") or sx.value(t, "hide") == "yes" or efeitos is not None and (
            sx.has_flag(efeitos, "hide") or sx.value(efeitos, "hide") == "yes"):
        return None
    fonte = sx.child(efeitos, "font") if efeitos is not None else None
    tam = sx.child(fonte, "size") if fonte is not None else None
    alt, larg = (_f(tam[1]), _f(tam[2])) if tam is not None and len(tam) > 2 else (1.0, 1.0)
    just = sx.child(efeitos, "justify") if efeitos is not None else None
    linhas = texto.replace("\\n", "\n").split("\n")
    w, h = 0.9 * larg * max(map(len, linhas)), alt * (1.6 * len(linhas) - 0.6)
    x, y = _xy(at)
    lado = 1 if just is not None and "left" in just else -1 if just is not None and "right" in just else 0
    if just is not None and "mirror" in just:
        lado = -lado
    rot = _f(at[3]) if len(at) > 3 else 0.0
    cantos = ((lado * w / 2 + dx * w / 2, dy * h / 2) for dx, dy in ((-1, -1), (1, -1), (1, 1), (-1, 1)))
    cx, cy = tf(x, y)
    return Poly([(cx + rx, cy + ry) for rx, ry in (_rot(a, b, rot) for a, b in cantos)])


def _copper_order(root) -> list[str]:
    names = []
    layers = sx.child(root, "layers")
    for entry in layers[1:] if layers else []:
        if isinstance(entry, list) and len(entry) > 1 and str(entry[1]).endswith(".Cu"):
            names.append(entry[1])
    inner = sorted((n for n in names if n.startswith("In")), key=lambda n: int(re.sub(r"\D", "", n) or 0))
    return ["F.Cu", *inner, "B.Cu"]


def _expand(names, order) -> frozenset[str]:
    out = set()
    for n in names:
        if n == "*.Cu":
            out.update(order)
        elif n == "F&B.Cu":
            out.update(("F.Cu", "B.Cu"))
        elif n in order:
            out.add(n)
    return frozenset(out)


def _pad_shapes(p, ax, ay, prot) -> list:
    forma = p[3] if len(p) > 3 else "rect"
    size = sx.child(p, "size")
    w, h = (_f(size[1]), _f(size[2])) if size else (0.0, 0.0)
    if forma == "circle":
        return [Cap(ax, ay, ax, ay, w / 2)]
    if forma == "oval":
        return [_oval(ax, ay, w, h, prot)]
    if forma == "roundrect":
        return [_roundrect(ax, ay, w, h, prot, _f(sx.value(p, "roundrect_rratio", "0.25")) * min(w, h))]
    if forma == "custom":
        opts = sx.child(p, "options")
        anchor = sx.value(opts, "anchor", "rect") if opts is not None else "rect"
        shapes = [Cap(ax, ay, ax, ay, w / 2)] if anchor == "circle" else [_rect(ax, ay, w, h, prot)]

        def tf(x, y):
            rx, ry = _rot(x, y, prot)
            return ax + rx, ay + ry

        prims = sx.child(p, "primitives")
        for g in prims[1:] if prims else []:
            if isinstance(g, list) and str(g[0]).startswith("gr_"):
                kind = "gr_poly" if g[0] == "gr_poly" else g[0]
                shapes += _drawing_shapes(g, kind, tf)
        return shapes
    return [_rect(ax, ay, w, h, prot)]  # rect, trapezoid (aprox.), chamfered


def read_copper(path: str | Path) -> tuple[list[Item], list[str]]:
    """Lê todo o cobre da placa. Devolve os itens e avisos sobre o ficheiro."""
    root = sx.ler(path)
    order = _copper_order(root)
    cu = set(order)
    nets = {n[1]: n[2] for n in sx.children(root, "net") if len(n) > 2}
    items: list[Item] = []
    notas: list[str] = []
    textos: list[tuple[str, str, Poly]] = []  # texto em cobre: camada, texto e caixa

    for fp in sx.children(root, "footprint") + sx.children(root, "module"):
        at = sx.child(fp, "at")
        fx, fy = _xy(at)
        frot = _f(at[3]) if len(at) > 3 else 0.0
        ref = sx.properties(fp).get("Reference", "")
        so_placa = sx.has_flag(sx.child(fp, "attr") or [], "board_only")
        for t in sx.children(fp, "fp_text"):
            if len(t) > 2 and t[1] == "reference":
                ref = t[2]

        def to_abs(x, y, fx=fx, fy=fy, frot=frot):
            rx, ry = _rot(x, y, frot)
            return fx + rx, fy + ry

        for p in sx.children(fp, "pad"):
            tipo = p[2] if len(p) > 2 else ""
            if tipo == "np_thru_hole":
                continue
            layers = sx.child(p, "layers")
            cams = _expand([v for v in (layers[1:] if layers else []) if isinstance(v, str)], order)
            if not cams:
                continue
            pat = sx.child(p, "at")
            px, py = _xy(pat)
            prot = _f(pat[3]) if len(pat) > 3 else 0.0  # já inclui a rotação do componente
            ax, ay = to_abs(px, py)
            items.append(Item("pad", cams, _pad_shapes(p, ax, ay, prot), _net_name(p, nets), ref, p[1] if len(p) > 1 else "", ax, ay,
                              so_placa=so_placa, **_anel(p, cams, order, ax, ay, prot)))

        for t in sx.children(fp, "fp_text") + sx.children(fp, "property"):
            if _layer(t) in cu and (caixa := _caixa_texto(t if t[0] != "property" else [t[0], *t[2:]], to_abs)):
                textos.append((_layer(t), str(t[2]), caixa))

        for kind in ("fp_line", "fp_rect", "fp_circle", "fp_arc", "fp_poly", "fp_curve"):
            for g in sx.children(fp, kind):
                lay = _layer(g)
                if lay in cu:
                    shapes = _drawing_shapes(g, kind, to_abs)
                    if shapes:
                        b = shapes[0].bbox
                        items.append(Item("desenho", frozenset([lay]), shapes, "", ref, "", (b[0] + b[2]) / 2, (b[1] + b[3]) / 2))

    for kind in ("gr_line", "gr_rect", "gr_circle", "gr_arc", "gr_poly", "gr_curve"):
        for g in sx.children(root, kind):
            lay = _layer(g)
            if lay in cu:
                shapes = _drawing_shapes(g, kind, lambda x, y: (x, y))
                if shapes:
                    b = shapes[0].bbox
                    items.append(Item("desenho", frozenset([lay]), shapes, "", "", "", (b[0] + b[2]) / 2, (b[1] + b[3]) / 2))

    for t in sx.children(root, "gr_text"):
        if _layer(t) in cu and (caixa := _caixa_texto(t, lambda x, y: (x, y))):
            textos.append((_layer(t), str(t[1]), caixa))

    for n, s in enumerate(sx.children(root, "segment")):
        lay = _layer(s)
        if lay not in cu:
            continue
        (x1, y1), (x2, y2) = _xy(sx.child(s, "start")), _xy(sx.child(s, "end"))
        w = _f(sx.value(s, "width", "0.2"))
        items.append(Item("pista", frozenset([lay]), [Cap(x1, y1, x2, y2, w / 2)], _net_name(s, nets), x=(x1 + x2) / 2, y=(y1 + y2) / 2,
                          origem=("segment", n)))
    for n, s in enumerate(sx.children(root, "arc")):
        lay = _layer(s)
        if lay not in cu:
            continue
        pts = _arc_points(_xy(sx.child(s, "start")), _xy(sx.child(s, "mid")), _xy(sx.child(s, "end")), 8)
        w = _f(sx.value(s, "width", "0.2"))
        caps = [Cap(*a, *b, w / 2) for a, b in zip(pts, pts[1:])]
        mx, my = pts[len(pts) // 2]
        items.append(Item("pista", frozenset([lay]), caps, _net_name(s, nets), x=mx, y=my, origem=("arc", n)))

    for n, v in enumerate(sx.children(root, "via")):
        x, y = _xy(sx.child(v, "at"))
        d = _f(sx.value(v, "size", "0.8"))
        layers = sx.child(v, "layers")
        ends = [n for n in (layers[1:] if layers else []) if n in cu] or ["F.Cu", "B.Cu"]
        i1, i2 = sorted(order.index(n) for n in (ends[0], ends[-1]))
        cams = frozenset(order[i1 : i2 + 1])
        items.append(Item("via", cams, [Cap(x, y, x, y, d / 2)], _net_name(v, nets), x=x, y=y, broca=_f(sx.value(v, "drill", "0") or 0),
                          origem=("via", n), **_anel(v, cams, order, x, y)))

    for n, z in enumerate(sx.children(root, "zone")):
        if sx.child(z, "keepout") is not None:
            continue
        net = _net_name(z, nets) or sx.value(z, "net_name", "") or ""
        fills = sx.children(z, "filled_polygon")
        if fills:
            for fpoly in fills:
                lay = _layer(fpoly) or _layer(z)
                pts = sx.child(fpoly, "pts")
                poly = [_xy(p) for p in sx.children(pts, "xy")] if pts else []
                if lay in cu and len(poly) > 2:
                    P = Poly(poly)
                    items.append(Item("zona", frozenset([lay]), [P], net, x=P.pts[0][0], y=P.pts[0][1], origem=("zone", n)))
            continue
        if not net:
            continue
        if sx.value(z, "fill") == "yes":  # preenchida, mas o KiCad não lá pôs cobre nenhum
            notas.append(f"A zona da net {net} está preenchida mas não tem cobre nenhum: não liga nada.")
            continue
        # Zona guardada sem preenchimento: usa o contorno, mas só liga ao que é da mesma net.
        outline = sx.child(z, "polygon")
        pts = sx.child(outline, "pts") if outline is not None else None
        poly = [_xy(p) for p in sx.children(pts, "xy")] if pts else []
        lays = sx.child(z, "layers")
        cams = _expand([v for v in lays[1:] if isinstance(v, str)], order) if lays else frozenset([_layer(z)]) & cu
        if len(poly) > 2 and cams:
            P = Poly(poly)
            items.append(Item("zona", cams, [P], net, x=P.pts[0][0], y=P.pts[0][1], so_net=net, origem=("zone", n)))
            notas.append(f"A zona da net {net} não está preenchida no ficheiro: a simulação supõe que ela liga tudo o que é da "
                         "net dentro do contorno, e um corte no cobre não se vê. Preenche as zonas no KiCad (tecla B) e guarda.")
    for lay, texto, caixa in textos:
        tocados = [i for i in items if lay in i.camadas and _bbox_hit(caixa.bbox, i.bbox) and i.so_net is None and any(_touch(caixa, f) for f in i.formas)]
        nomes = sorted({i.net_ficheiro for i in tocados})
        if len(nomes) > 1:
            notas.append(f"O texto \"{texto}\" está em cobre ({lay}) por cima de cobre de {' e '.join(_short_name(n) or 'sem net' for n in nomes)}: "
                         "pode fazer um curto, e a simulação não o tem em conta.")
    return items, sorted(set(notas))


# --- ligação ---------------------------------------------------------------------


class _UF:
    def __init__(self, n):
        self.p = list(range(n))

    def find(self, a):
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


@dataclass
class Cobre:
    itens: list[Item]
    ilha: list[int]  # ilha de cada item
    contactos: dict[int, list[int]]  # grafo de contactos entre itens
    notas: list[str] = field(default_factory=list)

    def pads(self) -> dict[tuple[str, str], list[int]]:
        out: dict[tuple[str, str], list[int]] = defaultdict(list)
        for i, it in enumerate(self.itens):
            if it.tipo == "pad" and it.ref:
                out[(it.ref, it.pad)].append(i)
        return out


def connect(items: list[Item], notas: list[str] | None = None, cell: float = 2.5) -> Cobre:
    uf = _UF(len(items))
    adj: dict[int, list[int]] = defaultdict(list)
    by_layer: dict[str, dict[tuple[int, int], list[int]]] = defaultdict(lambda: defaultdict(list))
    for i, it in enumerate(items):
        x1, y1, x2, y2 = it.bbox
        cells = [(cx, cy) for cx in range(int(x1 // cell), int(x2 // cell) + 1) for cy in range(int(y1 // cell), int(y2 // cell) + 1)]
        for lay in it.camadas:
            for c in cells:
                by_layer[lay][c].append(i)
    seen: set[tuple[int, int]] = set()
    for grid in by_layer.values():
        for bucket in grid.values():
            for a_i, i in enumerate(bucket):
                for j in bucket[a_i + 1 :]:
                    key = (i, j) if i < j else (j, i)
                    if key in seen:
                        continue
                    seen.add(key)
                    a, b = items[i], items[j]
                    if not (a.camadas & b.camadas) or not _bbox_hit(a.bbox, b.bbox, EPS):
                        continue
                    if a.so_net is not None and b.net_ficheiro != a.so_net:
                        continue
                    if b.so_net is not None and a.net_ficheiro != b.so_net:
                        continue
                    if _contacto(a, b):
                        uf.union(i, j)
                        adj[i].append(j)
                        adj[j].append(i)
    return Cobre(items, [uf.find(i) for i in range(len(items))], adj, list(notas or []))


def load_copper(path: str | Path) -> Cobre:
    items, notas = read_copper(path)
    return connect(items, notas)


# --- comparação com o esquemático ------------------------------------------------


@dataclass
class Erro:
    tipo: str  # "aberto" | "curto" | "falta" | "solto" | "ponte"
    gravidade: str  # "erro" | "aviso" | "info"
    mensagem: str
    refs: list[str] = field(default_factory=list)
    nets: list[str] = field(default_factory=list)
    pontos: list[list[float]] = field(default_factory=list)  # [x, y]
    linhas: list[list[float]] = field(default_factory=list)  # [x1, y1, x2, y2] (ligações em falta)

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Verificacao:
    netlist: Netlist  # como fabricada
    erros: list[Erro]
    ilhas: int
    notas: list[str] = field(default_factory=list)  # sobre o ficheiro (ex.: zonas por preencher)


def _nc(net: str | None) -> bool:
    return not net or net.startswith("unconnected-")


def _short_name(net: str) -> str:
    return net.lstrip("/").replace("{slash}", "/")


def _net_rank(net: str) -> tuple:
    from .board import _is_rail

    return (0 if e_massa(net) else 1 if _is_rail(net) else 2, net)


def verify(nl: Netlist, cobre: Cobre) -> Verificacao:
    """Compara o cobre com o esquemático e devolve a netlist como fabricada."""
    items = cobre.itens
    pads = cobre.pads()
    erros: list[Erro] = []

    # Grupos: ilhas de cobre, juntando os pads com o mesmo número do mesmo componente
    # (são o mesmo pino, ligado por dentro da peça).
    uf = _UF(len(items))
    pin_items: dict[tuple[str, str], list[int]] = {}
    pcb_refs = {it.ref for it in items if it.tipo == "pad"}
    for comp in nl.components.values():
        on_nets = [p for p in comp.pins.values() if not _nc(p.net)]
        if comp.ref not in pcb_refs:
            if on_nets:
                # Sem a peça por não se montar ou por não ir para a placa, é de propósito.
                de_proposito = nao_montado(comp) or comp.fields.get("exclude_from_board") == "yes"
                motivo = " (no esquemático está marcada para não ir para a placa)" if comp.fields.get("exclude_from_board") == "yes" else (
                    " (não se monta)" if de_proposito else "")
                erros.append(Erro("falta", "aviso" if de_proposito else "erro", f"{comp.ref} está no esquemático mas não na PCB{motivo}.", [comp.ref]))
            continue
        for p in comp.pins.values():
            idx = pads.get((comp.ref, p.number), [])
            if not idx:
                if not _nc(p.net):
                    erros.append(Erro("falta", "erro", f"O pino {p.number} de {comp.ref} ({_short_name(p.net)}) não tem pad na PCB.", [comp.ref], [p.net]))
                continue
            pin_items[(comp.ref, p.number)] = idx
            for i in idx[1:]:
                uf.union(cobre.ilha[idx[0]], cobre.ilha[i])
    group = lambda i: uf.find(cobre.ilha[i])  # noqa: E731

    # Peças que só existem na PCB: o cobre delas conta, mas a peça não entra na simulação.
    a_mais: dict[str, dict[str, Item]] = defaultdict(dict)
    for it in items:
        if it.tipo == "pad" and it.ref and it.ref not in nl.components and not it.so_placa and not _nc(it.net_ficheiro):
            a_mais[it.ref].setdefault(it.net_ficheiro, it)
    for ref, nets_ref in sorted(a_mais.items()):
        if len(nets_ref) > 1:  # com uma net só é um furo ou um ponto de teste
            um = next(iter(nets_ref.values()))
            erros.append(Erro("falta", "aviso", f"{ref} está na PCB mas não no esquemático (liga a {', '.join(map(_short_name, sorted(nets_ref)))}): "
                              "a peça não entra na simulação.", [ref], sorted(nets_ref), [[um.x, um.y]]))

    pin_group = {k: group(v[0]) for k, v in pin_items.items()}
    nets_in_group: dict[int, Counter] = defaultdict(Counter)
    nc_in_group: dict[int, list[tuple[str, str]]] = defaultdict(list)
    groups_of_net: dict[str, dict[int, list[tuple[str, str]]]] = defaultdict(lambda: defaultdict(list))
    for comp in nl.components.values():
        for p in comp.pins.values():
            k = (comp.ref, p.number)
            if k not in pin_group:
                continue
            g = pin_group[k]
            if _nc(p.net):
                nc_in_group[g].append(k)
            else:
                nets_in_group[g][p.net] += 1
                groups_of_net[p.net][g].append(k)

    def pad_xy(k):
        it = items[pin_items[k][0]]
        return it.x, it.y

    # Pistas em falta: a net ficou em várias ilhas. Liga as ilhas pelo par de pads mais próximo.
    main_group: dict[str, int] = {}
    for net, gs in groups_of_net.items():
        main_group[net] = max(gs, key=lambda g: (len(gs[g]), -g))
        if len(gs) < 2:
            continue
        parts = sorted(gs.values(), key=len, reverse=True)
        joined, rest, linhas = list(parts[0]), parts[1:], []
        while rest:
            best = None
            for ri, part in enumerate(rest):
                for a in joined:
                    for b in part:
                        d = math.dist(pad_xy(a), pad_xy(b))
                        if best is None or d < best[0]:
                            best = (d, ri, a, b)
            _, ri, a, b = best
            linhas.append([*pad_xy(a), *pad_xy(b)])
            joined += rest.pop(ri)
        stray = [k for part in parts[1:] for k in part]
        soltos = sorted({r for r, _ in stray})
        desc = ", ".join(f"{r}.{n}" for r, n in stray)
        plural = "m" if len(stray) > 1 else ""
        # Um pino solto que tem um gémeo (mesmo nome, mesmo componente) já ligado à net
        # funciona na mesma, porque a peça liga-os por dentro (ex.: os GND de um módulo).
        main_pins = set(parts[0])
        # Num conector não: cada contacto só chega ao outro lado pela sua pista (menos no USB, que os junta).
        gemeo = all(
            (not _contactos_separados(nl.components[r])) and any(
                (r, q.number) in main_pins and q.name and q.name == nl.components[r].pins[n].name
                for q in nl.components[r].pins.values()
            )
            for r, n in stray
        )
        if gemeo:
            msg = f"{desc} ({_short_name(net)}) não {'estão ligados' if plural else 'está ligado'} por cobre; só funciona{plural} porque a peça liga estes pinos por dentro."
            erros.append(Erro("aberto", "aviso", msg, soltos, [net], [[l[2], l[3]] for l in linhas], linhas))
        else:
            msg = f"Falta cobre na net {_short_name(net)}: {desc} não chega{plural} ao resto da net."
            erros.append(Erro("aberto", "erro", msg, soltos, [net], [[l[2], l[3]] for l in linhas], linhas))

    # Curto-circuitos: uma ilha com pinos de nets diferentes. Cobre do próprio componente
    # a ligar os seus pads (jumper de solda fechado, resistência de 0 Ω desenhada em cobre)
    # é intencional: fica como informação.
    for g, cnt in nets_in_group.items():
        if len(cnt) < 2:
            continue
        nets = sorted(cnt, key=_net_rank)
        refs = sorted({r for net in nets for r, _ in groups_of_net[net][g]})
        nomes = " e ".join(_short_name(n) for n in nets)
        reais = _meets(cobre, uf, g, pin_items, nl, skip_bridges=True)
        if reais:
            pontos = [_where(cobre, i, j) for i, j in reais.values()]
            erros.append(Erro("curto", "erro", f"Curto-circuito entre {nomes}.", refs, nets, pontos))
        else:
            pontes = _meets(cobre, uf, g, pin_items, nl, skip_bridges=False)
            quem = sorted({it.ref for i, j in pontes.values() for it in (cobre.itens[i], cobre.itens[j]) if it.ref})
            pontos = [_where(cobre, i, j) for i, j in pontes.values()]
            erros.append(
                Erro("ponte", "info", f"{', '.join(quem)}: ponte de cobre no próprio componente (jumper fechado) liga {nomes}.", quem, nets, pontos)
            )
    # Pinos sem ligação no esquemático que, na PCB, estão ligados a uma net.
    soltos_por_ref: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for g, pins in nc_in_group.items():
        if nets_in_group.get(g):
            net = nets_in_group[g].most_common(1)[0][0]
            for r, n in pins:
                soltos_por_ref[r].append((n, net))
    for r, lst in sorted(soltos_por_ref.items()):
        lst.sort()
        pinos = " e ".join(n for n, _ in lst)
        nets = sorted({net for _, net in lst}, key=_net_rank)
        msg = (
            f"{r}: no esquemático {'os pinos' if len(lst) > 1 else 'o pino'} {pinos} {'estão' if len(lst) > 1 else 'está'} sem ligação, "
            f"mas na PCB {'ligam' if len(lst) > 1 else 'liga'} a {' e '.join(_short_name(x) for x in nets)}. O esquemático e a PCB não batem certo."
        )
        erros.append(Erro("solto", "aviso", msg, [r], nets, [list(pad_xy((r, n))) for n, _ in lst]))

    # Netlist como fabricada.
    names: dict[int, str] = {}
    for g, cnt in nets_in_group.items():
        own = sorted((n for n in cnt if main_group.get(n) == g), key=_net_rank)
        if own:
            names[g] = own[0]
    fis = Netlist(source=f"{nl.source} + cobre da PCB")
    for comp in nl.components.values():
        c = replace(comp, fields=dict(comp.fields), pins={})
        for p in comp.pins.values():
            k = (comp.ref, p.number)
            if k in pin_group:
                g = pin_group[k]
                if g not in names:
                    first = min(pk for pk, pg in pin_group.items() if pg == g)
                    names[g] = f"Ilha-({first[0]}-{first[1]})"
                net = names[g]
            elif _nc(p.net):
                net = p.net
            else:
                net = f"Sem-pad-({comp.ref}-{p.number})"
            c.pins[p.number] = replace(p, net=net)
        fis.components[c.ref] = c
    erros.sort(key=lambda e: ({"curto": 0, "aberto": 1, "falta": 2, "solto": 3, "ponte": 4}[e.tipo], e.mensagem))
    return Verificacao(fis, erros, len({group(i) for i in range(len(items))}), list(cobre.notas))


def _contactos_separados(comp: Component) -> bool:
    return e_conector(comp) and not re.search("usb", f"{comp.lib_id} {comp.footprint} {comp.value}", re.I)


_JUMPER = re.compile(r"jumper|net_?-?tie|solder_?bridge|\b0R\b|shunt|antenna|antena", re.I)


def _ponte_de_proposito(comp: Component | None, desenho: bool) -> bool:
    """Uma peça cujos pads se podem tocar: um jumper de solda ou um net tie; e, com cobre desenhado no footprint,
    também uma peça de dois pads (resistência de 0 Ω ou bobina feita em cobre). Noutra, é um curto."""
    if comp is None:
        return False
    if re.match(r"(JP|SJ|NT|SB)\d", comp.ref) or _JUMPER.search(f"{comp.lib_id} {comp.footprint} {comp.value}"):
        return True
    return desenho and len(comp.pins) <= 2


def _bridge(a: Item, b: Item, nl: Netlist) -> bool:
    """Contacto de propósito entre pads diferentes do mesmo componente (ou cobre desenhado dentro dele)."""
    if not a.ref or a.ref != b.ref or a.tipo not in ("pad", "desenho") or b.tipo not in ("pad", "desenho"):
        return False
    if not _ponte_de_proposito(nl.components.get(a.ref), "desenho" in (a.tipo, b.tipo)):
        return False
    return not (a.tipo == b.tipo == "pad" and a.pad == b.pad)


def _bridge_copper(cobre: Cobre, nl: Netlist) -> set[int]:
    """Cobre desenhado num componente que toca em pads com números diferentes desse componente."""
    out = set()
    for i, it in enumerate(cobre.itens):
        if it.tipo == "desenho" and it.ref and _ponte_de_proposito(nl.components.get(it.ref), True):
            nums = {cobre.itens[j].pad for j in cobre.contactos.get(i, ()) if cobre.itens[j].tipo == "pad" and cobre.itens[j].ref == it.ref}
            if len(nums) > 1:
                out.add(i)
    return out


def _meets(cobre: Cobre, uf: _UF, g: int, pin_items, nl: Netlist, skip_bridges: bool) -> dict[frozenset, tuple[int, int]]:
    """Onde é que duas nets se tocam: espalha as nets a partir dos pads e vê onde se encontram."""
    skip = _bridge_copper(cobre, nl) if skip_bridges else set()
    label: dict[int, str] = {}
    dq: deque[int] = deque()
    for (ref, num), idx in pin_items.items():
        p = nl.components[ref].pins[num]
        if _nc(p.net) or uf.find(cobre.ilha[idx[0]]) != g:
            continue
        for i in idx:
            if i not in label:
                label[i] = p.net
                dq.append(i)
    meets: dict[frozenset, tuple[int, int]] = {}
    while dq:
        i = dq.popleft()
        for j in cobre.contactos.get(i, ()):
            if skip_bridges and (j in skip or _bridge(cobre.itens[i], cobre.itens[j], nl)):
                continue
            if j not in label:
                label[j] = label[i]
                dq.append(j)
            elif label[j] != label[i]:
                meets.setdefault(frozenset((label[i], label[j])), (i, j))
    return meets


def _where(cobre: Cobre, i: int, j: int) -> list[float]:
    a, b = cobre.itens[i], cobre.itens[j]
    area = lambda it: (it.bbox[2] - it.bbox[0]) * (it.bbox[3] - it.bbox[1])  # noqa: E731
    it = a if area(a) <= area(b) else b
    return [round(it.x, 3), round(it.y, 3)]


# --- ambiente de simulação a partir do cobre --------------------------------------

_SUPPLY_PIN = re.compile(r"^(3V3|3\.3V|\+3V3|VDD|VDD3P3.*|VDDA|VCC|VIN|5V)$", re.I)
_GROUND_PIN = re.compile(r"^(GND|VSS|EP|PAD)$", re.I)


def _real(net: str | None) -> bool:
    return bool(net) and not net.startswith(("Ilha-", "Sem-pad-", "unconnected-"))


def _mcu_power(fis: Netlist, ref: str, erros: list[Erro]) -> str:
    from .board import _is_rail

    comp = fis.components.get(ref)
    if comp is None:
        return f"O {ref} não está na PCB."
    gnd = [p for p in comp.pins.values() if _GROUND_PIN.match(p.name)]
    sup = [p for p in comp.pins.values() if _SUPPLY_PIN.match(p.name)]
    if gnd and not any(_real(p.net) for p in gnd):
        return f"O {ref} não está ligado à massa na PCB (pinos {', '.join(p.number for p in gnd)})."
    if sup and not any(_real(p.net) for p in sup):
        return f"O {ref} não recebe alimentação na PCB (pinos {', '.join(p.number for p in sup)})."
    for e in erros:
        if e.tipo == "curto":
            g = [n for n in e.nets if e_massa(n)]
            v = [n for n in e.nets if _is_rail(n) and n not in g]
            if g and v:
                msg = f"Curto-circuito entre {_short_name(v[0])} e {_short_name(g[0])}: a alimentação vai abaixo e o {ref} não arranca."
                e.mensagem = msg  # a mesma mensagem no aviso do curto, com o sítio na placa
                return msg
    return ""


def environment(nl: Netlist, pcb: str | Path, bib=None):
    """Ambiente de simulação da placa como fabricada.

    Analisa o esquemático (o que devia acontecer) e o cobre (o que acontece). Os
    periféricos vêm do cobre; os que só existem no esquemático ficam marcados com
    avaria e nunca respondem. Devolve (ambiente, verificação).
    """
    from . import alimentacao
    from .board import Aviso, _bib, analise_de, analyse

    esperado = analyse(nl, bib)
    ver = verify(nl, load_copper(pcb))
    montada = so_montadas(nl)
    with analise_de(montada, bib):
        da_placa = alimentacao.geradas(montada, _bib())
    real = analyse(ver.netlist, bib, da_placa)
    real.origem = "cobre da PCB"
    if real.mcu is None:
        real.mcu = esperado.mcu

    if real.mcu is not None:
        real.alimentacao = _mcu_power(ver.netlist, real.mcu.ref, ver.erros)
    avisos = [
        Aviso(e.gravidade, e.mensagem, e.refs, e.tipo, e.pontos, e.linhas)
        for e in ver.erros
    ]
    avisos += [Aviso("aviso", n, tipo="zona") for n in ver.notas]

    por_chave = {(p.tipo, p.ref): p for p in real.perifericos}
    perifericos = []
    avariados: dict[str, list[str]] = defaultdict(list)
    diferentes: dict[tuple[int, int], list[str]] = defaultdict(list)
    gpio_net: dict[int, set[str]] = defaultdict(set)
    if esperado.mcu is not None:
        mcu_comp = nl.components[esperado.mcu.ref]
        for num, g in esperado.mcu.gpio_por_pino.items():
            if num in mcu_comp.pins and mcu_comp.pins[num].net:
                gpio_net[g].add(mcu_comp.pins[num].net)
    for p in esperado.perifericos:
        q = por_chave.pop((p.tipo, p.ref), None)
        if q is None or q.ativo == "circuito" and p.ativo != "circuito":  # na PCB não chega ao GPIO (ou à alimentação)
            por_chave = {c: x for c, x in por_chave.items() if x.ref != p.ref or x.ativo != "circuito"}
            nets = {p.net} | gpio_net.get(p.gpio, set())
            causa = next((e for e in ver.erros if e.gravidade == "erro" and (p.ref in e.refs or nets & set(e.nets))), None)
            motivo = causa.mensagem if causa else "o circuito na PCB não é o do esquemático"
            p.detalhes = {**p.detalhes, "avaria": motivo, "gpio_esquema": p.gpio}
            p.gpio = -2
            avariados[motivo].append(p.ref)
            perifericos.append(p)
            continue
        if p.gpio >= 0 and (q.gpio, q.ativo) != (p.gpio, p.ativo):
            em_curto = any(e.tipo == "curto" and gpio_net.get(p.gpio, set()) & set(e.nets) for e in ver.erros)
            if em_curto and q.gpio >= 0 and q.gpio != p.gpio:
                diferentes[(p.gpio, q.gpio)].append(p.ref)
            else:
                avisos.append(
                    Aviso(
                        "erro",
                        f"{p.ref}: no esquemático é o GPIO{p.gpio} (nível {p.ativo}), mas na PCB ficou GPIO{q.gpio} (nível {q.ativo}).",
                        [p.ref],
                        "diferente",
                    )
                )
        perifericos.append(q)
    soltos = {r for e in ver.erros if e.tipo == "solto" for r in e.refs}
    for q in por_chave.values():
        if q.ref in soltos:  # já há o aviso de que o esquemático e a PCB não batem certo
            perifericos.append(q)
            continue
        avisos.append(Aviso("aviso", f"{q.ref}: na PCB aparece como {q.tipo} no GPIO{q.gpio}, o que não acontece no esquemático.", [q.ref], "diferente"))
        perifericos.append(q)

    for (g_esq, g_pcb), refs in diferentes.items():
        avisos.append(
            Aviso(
                "erro",
                f"{', '.join(refs)}: o GPIO{g_esq} está em curto com o GPIO{g_pcb}. Os dois pinos ficam sempre ao mesmo nível "
                f"e podem estragar-se se o firmware os puser em níveis diferentes. A simulação segue o GPIO{g_pcb}.",
                refs,
                "diferente",
            )
        )
    for motivo, refs in avariados.items():
        quem = ", ".join(refs)
        avisos.append(Aviso("erro", f"Não {'vão' if len(refs) > 1 else 'vai'} funcionar na placa: {quem}. Causa: {motivo}", refs, "avaria"))
    # Avisos de projeto (strapping, etc.) continuam a ser os do esquemático; um botão que só está ligado na
    # PCB entra na simulação por ela.
    avisos += [a for a in esperado.avisos if a.tipo != "sem duas ligações" or not soltos & set(a.refs)]
    real.perifericos = perifericos
    real.avisos = avisos
    if real.alimentacao and not any(a.mensagem == real.alimentacao for a in avisos):
        avisos.insert(0, Aviso("erro", real.alimentacao, [real.mcu.ref], "alimentacao"))
    return real, ver
