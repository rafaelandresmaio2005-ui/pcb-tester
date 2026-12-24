"""Resistência do cobre da placa: pistas, vias e planos, net a net, tirada do .kicad_pcb.

O `cobre.py` diz que pads estão ligados; aqui calcula-se quanto custa à corrente ir de uns aos
outros. Cada net passa a uma rede de resistências entre os pinos das peças:

- pista: R = ρ·L/(w·t), do bordo de um pad ao do seguinte, com um nó em cada derivação;
- via: o cilindro metalizado, R = ρ·L/(π·(d + t_v)·t_v), entre cada par de camadas que ela liga;
- zona ou polígono: uma malha por camada, com a condutância de folha t/ρ e a largura de cobre que
  há mesmo entre duas células vizinhas (uma fenda no plano corta a corrente);
- pad: um nó só, porque a solda e o terminal da peça o juntam; um pad furado junta as camadas todas.
  Os pads com o mesmo número são o mesmo pino.

Os nós de dentro eliminam-se (complemento de Schur) e fica a matriz de condutâncias entre os pinos,
que é exata para essa rede: dá a resistência entre dois pads (`RedeNet.resistencia`), a queda de
tensão com certas correntes nos pinos (`tensoes`) e a corrente em cada pista e via (`correntes`).

Supostos: cobre a 25 °C; espessuras do empilhamento da placa (1 oz sem ele); metalização dos furos de
20 µm, a média mínima da IPC-6012 classe 2; sem a resistência das soldas nem a dos terminais das peças.
Fontes: ρ do cobre 1,72 µΩ·cm (https://forum.digikey.com/t/resistance-values-of-pcbs/2082),
metalização (https://jlcpcb.com/blog/pcb-plating-thickness).
"""

from __future__ import annotations

import hashlib
import math
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import sexpr as sx
from .biblioteca import Biblioteca, Reconhecido, resolve_pin
from .cobre import Cap, Cobre, Poly, _seg_seg
from .grelha_termica import T_CU_MM, _formas, espessuras_cobre
from .netlist import Component, Netlist

RHO_CU = 1.724e-8  # Ω·m a 20 °C (cobre recozido, 100 % IACS)
ALFA_CU = 0.00393  # 1/K
T_COBRE_C = 25.0
T_FURO_MM = 0.020  # metalização do furo de uma via (suposto: média mínima da IPC-6012 classe 2)
T_PLACA_MM = 1.6
BROCA_MM = 0.3  # via sem `drill` no ficheiro
SUB = 4  # amostras do cobre por lado de cada célula da malha
CELULA_MIN_MM = 0.2
LINHAS_MAX = 400  # células de uma coluna da malha, somadas as camadas (o custo cresce com o cubo)
G_FUGA = 1e-9  # S: cobre solto dentro da malha não a deixa sem solução
R_ESTREITO = 5e-3  # Ω: um estrangulamento que a malha não vê, mas que o `cobre.py` diz que liga
CORTE_G = 1e-4  # num plano todos os pads se veem: um caminho com menos do que esta parte da condutância de um deles não conta


def rho(t_c: float = T_COBRE_C) -> float:
    """Resistividade do cobre (Ω·mm) a esta temperatura."""
    return RHO_CU * 1e3 * (1 + ALFA_CU * (t_c - 20.0))


@dataclass(frozen=True)
class Troco:
    """Cobre por onde passa uma só corrente: um pedaço de pista ou o cilindro de uma via."""

    tipo: str  # "pista" | "via"
    camada: str  # "F.Cu"; numa via, as duas que ela junta
    largura: float  # mm (numa via, o diâmetro do furo)
    compr: float  # mm
    seccao: float  # mm²
    p: tuple[float, float, float, float]  # x1, y1, x2, y2


def _pinv(g: np.ndarray) -> np.ndarray:
    """Pseudo-inversa de uma matriz de condutâncias (as linhas somam 0)."""
    n = len(g)
    um = np.full((n, n), 1.0 / n)
    k = max(float(np.trace(g)) / n, 1e-12)
    return np.linalg.inv(g + k * um) - um / k


def _resistencias(g: np.ndarray) -> np.ndarray:
    """Ω entre cada par de nós de uma rede de condutâncias (com os outros soltos)."""
    inv = _pinv(g)
    d = np.diag(inv)
    return np.maximum(d[:, None] + d[None, :] - 2 * inv, 0.0)


def _contrair(g: np.ndarray, grupo: np.ndarray, n: int) -> np.ndarray:
    """A mesma rede com os nós de cada grupo juntos num só."""
    m = np.zeros((len(grupo), n))
    m[np.arange(len(grupo)), grupo] = 1.0
    out = m.T @ g @ m
    out -= np.diag(np.diag(out))
    return out - np.diag(out.sum(axis=1))


@dataclass
class RedeNet:
    """A resistência do cobre de uma net entre os pinos dela."""

    net: str
    pinos: list[tuple[str, str]]  # (ref, pad); um por terminal (`pads`)
    g: np.ndarray  # S: matriz de condutâncias entre os pinos (cada linha soma 0)
    arestas: list[tuple[int, int, float, list[Troco]]] = field(default_factory=list)  # nós: primeiro os pinos, depois os de dentro
    interior: np.ndarray | None = None  # tensão dos nós de dentro = interior @ tensão dos pinos
    notas: list[str] = field(default_factory=list)
    pads: list[list[tuple[str, str]]] = field(default_factory=list)  # os pads de cada pino (o mesmo metal dentro da peça)
    pos: dict[tuple[str, str], tuple[float, float]] = field(default_factory=dict)  # pad -> onde está (mm)
    _r: np.ndarray | None = field(default=None, repr=False)
    _inv: np.ndarray | None = field(default=None, repr=False)

    def __post_init__(self):
        self.pads = self.pads or [[p] for p in self.pinos]
        self.indice = {p: i for i, ps in enumerate(self.pads) for p in ps}

    @property
    def r(self) -> np.ndarray:
        """Ω: resistência entre cada par de pinos (com os outros soltos)."""
        if self._r is None:
            self._r = _resistencias(self.g)
        return self._r

    def resistencia(self, a: tuple[str, str], b: tuple[str, str]) -> float:
        return float(self.r[self.indice[a], self.indice[b]])

    def juntar(self, chaves: list) -> RedeNet:
        """A mesma rede com os pinos da mesma chave num só: pads que são o mesmo metal dentro da peça."""
        ordem: dict = {}
        de = np.array([ordem.setdefault(k, len(ordem)) for k in chaves])
        n, nt = len(self.pinos), len(ordem)
        if nt == n:
            return self
        pads: list[list[tuple[str, str]]] = [[] for _ in ordem]
        for ps, k in zip(self.pads, de):
            pads[k] += ps
        m = np.zeros((n, nt))
        m[np.arange(n), de] = 1.0
        no = lambda a: int(de[a]) if a < n else nt + a - n  # noqa: E731
        return RedeNet(self.net, [ps[0] for ps in pads], _contrair(self.g, de, nt), [(no(a), no(b), r, ts) for a, b, r, ts in self.arestas],
                       self.interior @ m if self.interior is not None else None, self.notas, pads, self.pos)

    def partir(self, r_junta: float) -> tuple[list[list[tuple[str, str]]], list[tuple[int, int, float]]]:
        """Os pads repartidos por nós e as resistências entre eles: (grupos de pads, [(grupo, grupo, Ω)]).
        Num grupo ficam os que estão a menos de `r_junta` uns dos outros."""
        dentro: list[list[int]] = []
        for k in np.argsort(np.median(self.r, axis=1), kind="stable"):  # os do meio primeiro
            for gr in dentro:
                if all(self.r[k, j] <= r_junta for j in gr):
                    gr.append(int(k))
                    break
            else:
                dentro.append([int(k)])
        no_grupo = np.zeros(len(self.pinos), dtype=int)
        for n, gr in enumerate(dentro):
            no_grupo[gr] = n
        g = _contrair(self.g, no_grupo, len(dentro))
        corte = CORTE_G * np.diag(g)
        return [[p for k in gr for p in self.pads[k]] for gr in dentro], [
            (a, b, float(-1 / g[a, b])) for a in range(len(g)) for b in range(a + 1, len(g)) if -g[a, b] > min(corte[a], corte[b])]

    def potenciais(self, i: np.ndarray) -> np.ndarray:
        """V de cada pino (média zero) com a corrente que entra na net por cada um (A); o que não soma zero
        reparte-se por todos."""
        if self._inv is None:
            self._inv = _pinv(self.g)
        return self._inv @ (i - i.mean())

    def tensoes(self, i_pinos: dict[tuple[str, str], float]) -> np.ndarray:
        """O mesmo com a corrente de cada pad num dicionário."""
        i = np.zeros(len(self.pinos))
        for p, a in i_pinos.items():
            if p in self.indice:
                i[self.indice[p]] += a
        return self.potenciais(i)

    def correntes(self, v: np.ndarray) -> list[tuple[float, list[Troco]]]:
        """A corrente (A) de cada fio de pistas e vias em série, com estas tensões nos pinos."""
        todos = v if self.interior is None or not self.interior.size else np.concatenate([v, self.interior @ v])
        return [(float(abs(todos[a] - todos[b]) / r), ts) for a, b, r, ts in self.arestas if r > 0]


# --- empilhamento ------------------------------------------------------------------


@dataclass
class Empilhamento:
    cobre: dict[str, float]  # camada -> espessura do cobre (mm)
    z: dict[str, float]  # camada -> profundidade do meio do cobre (mm)
    suposto: bool = False  # sem empilhamento no ficheiro

    def folha(self, camada: str) -> float:
        """Ω por quadrado."""
        return rho() / self.cobre.get(camada, T_CU_MM)


def empilhamento(root, camadas: list[str]) -> Empilhamento:
    """Espessura e profundidade de cada camada de cobre; sem o empilhamento, 1 oz e camadas igualmente espaçadas."""
    esp = espessuras_cobre(root)
    setup = sx.child(root, "setup")
    st = sx.child(setup, "stackup") if setup is not None else None
    z, pos = {}, 0.0
    for lay in sx.children(st, "layer") if st is not None else []:
        tipo = sx.value(lay, "type", "") or ""
        t = 0.0
        for c in sx.children(lay, "thickness"):  # um dielétrico pode ter várias folhas
            try:
                t += float(c[1])
            except (IndexError, TypeError, ValueError):
                pass
        if tipo == "copper":
            t = esp.get(lay[1], T_CU_MM)
            z[lay[1]] = pos + t / 2
        elif "mask" in tipo.lower() or "silk" in tipo.lower() or "paste" in tipo.lower():
            continue
        pos += t
    if set(camadas) <= set(z):
        return Empilhamento({c: esp.get(c, T_CU_MM) for c in camadas}, {c: z[c] for c in camadas})
    try:
        total = float(sx.value(sx.child(root, "general") or [], "thickness", str(T_PLACA_MM)))
    except ValueError:
        total = T_PLACA_MM
    n = max(len(camadas) - 1, 1)
    return Empilhamento({c: esp.get(c, T_CU_MM) for c in camadas}, {c: total * k / n for k, c in enumerate(camadas)}, not esp)


# --- geometria de uma pista --------------------------------------------------------


def _ponto(seg, s: float, compr: float) -> tuple[float, float]:
    ax, ay, bx, by = seg
    t = s / compr if compr > 0 else 0.0
    return ax + t * (bx - ax), ay + t * (by - ay)


def _projetar(px: float, py: float, seg, compr: float) -> tuple[float, float]:
    """(distância do ponto ao segmento, posição do ponto mais perto, em mm desde o início)."""
    ax, ay, bx, by = seg
    if compr <= 0:
        return math.hypot(px - ax, py - ay), 0.0
    s = max(0.0, min(compr, ((px - ax) * (bx - ax) + (py - ay) * (by - ay)) / compr))
    x, y = _ponto(seg, s, compr)
    return math.hypot(px - x, py - y), s


def _compr(cap: Cap) -> float:
    ax, ay, bx, by = cap.seg
    return math.hypot(bx - ax, by - ay)


def _mais_perto(a: Cap, b: Cap) -> tuple[float, float, float]:
    """(distância entre os eixos, posição em `a`, posição em `b`) no sítio onde estão mais perto."""
    la, lb = _compr(a), _compr(b)
    if la > 0 and lb > 0 and _seg_seg(a.seg, b.seg) == 0.0:
        ax, ay, bx, by = a.seg
        cx, cy, dx, dy = b.seg
        den = (bx - ax) * (dy - cy) - (by - ay) * (dx - cx)
        if abs(den) > 1e-12:
            t = ((cx - ax) * (dy - cy) - (cy - ay) * (dx - cx)) / den
            u = ((cx - ax) * (by - ay) - (cy - ay) * (bx - ax)) / den
            return 0.0, max(0.0, min(1.0, t)) * la, max(0.0, min(1.0, u)) * lb
    ops = []
    for s, (x, y) in ((0.0, a.seg[:2]), (la, a.seg[2:])):
        d, t = _projetar(x, y, b.seg, lb)
        ops.append((d, s, t))
    for t, (x, y) in ((0.0, b.seg[:2]), (lb, b.seg[2:])):
        d, s = _projetar(x, y, a.seg, la)
        ops.append((d, s, t))
    return min(ops)


def _intervalos(cap: Cap, forma) -> list[tuple[float, float]]:
    """Os pedaços do eixo de `cap` (mm desde o início) que ficam dentro de `forma`."""
    compr = _compr(cap)
    if isinstance(forma, Cap):
        d, s0, _ = _mais_perto(cap, forma)
        if d > forma.r:
            return []
        lf = _compr(forma)

        def limite(fora: float) -> float:  # uma cápsula é convexa: a distância ao eixo dela só cresce
            if _projetar(*_ponto(cap.seg, fora, compr), forma.seg, lf)[0] <= forma.r:
                return fora
            dentro = s0
            for _ in range(40):
                meio = (dentro + fora) / 2
                if _projetar(*_ponto(cap.seg, meio, compr), forma.seg, lf)[0] <= forma.r:
                    dentro = meio
                else:
                    fora = meio
            return dentro

        return [(limite(0.0), limite(compr))]
    ax, ay, bx, by = cap.seg
    if compr <= 0:
        return [(0.0, 0.0)] if forma.contains(ax, ay) else []
    cortes = [0.0, compr]
    for x1, y1, x2, y2 in forma.edges_near(cap.bbox):
        den = (bx - ax) * (y2 - y1) - (by - ay) * (x2 - x1)
        if abs(den) < 1e-15:
            continue
        t = ((x1 - ax) * (y2 - y1) - (y1 - ay) * (x2 - x1)) / den
        u = ((x1 - ax) * (by - ay) - (y1 - ay) * (bx - ax)) / den
        if 0 < t < 1 and -1e-9 <= u <= 1 + 1e-9:
            cortes.append(t * compr)
    cortes.sort()
    out: list[tuple[float, float]] = []
    for s, e in zip(cortes, cortes[1:]):
        if e - s > 1e-7 and forma.contains(*_ponto(cap.seg, (s + e) / 2, compr)):
            if out and s - out[-1][1] <= 1e-6:
                out[-1] = (out[-1][0], e)
            else:
                out.append((s, e))
    return out


# --- grafo de resistências -----------------------------------------------------------


class _Grafo:
    def __init__(self):
        self.pai: list[int] = []
        self.arestas: list[tuple[int, int, float, list[Troco]]] = []

    def novo(self) -> int:
        self.pai.append(len(self.pai))
        return len(self.pai) - 1

    def raiz(self, n: int) -> int:
        while self.pai[n] != n:
            self.pai[n] = self.pai[self.pai[n]]
            n = self.pai[n]
        return n

    def juntar(self, a: int, b: int) -> None:
        self.pai[self.raiz(a)] = self.raiz(b)

    def simplificar(self, presos: set[int]) -> list[tuple[int, int, float, list[Troco]]]:
        """Junta em série o que está em série e tira as pontas soltas (por onde não passa corrente).
        `presos`: os nós que ficam (raízes)."""
        ar = {}
        viz: dict[int, set[int]] = defaultdict(set)
        for k, (a, b, r, ts) in enumerate(self.arestas):
            a, b = self.raiz(a), self.raiz(b)
            if a != b:
                ar[k] = (a, b, r, ts)
                viz[a].add(k)
                viz[b].add(k)
        prox = len(self.arestas)
        fila = [n for n in viz if n not in presos and len(viz[n]) <= 2]
        while fila:
            n = fila.pop()
            ks = list(viz[n])
            if n in presos or len(ks) > 2 or not ks:
                continue
            pontas = []
            for k in ks:
                a, b, r, ts = ar.pop(k)
                m = b if a == n else a
                viz[n].discard(k)
                viz[m].discard(k)
                pontas.append((m, r, ts))
            if len(pontas) == 2 and pontas[0][0] != pontas[1][0]:
                (a, r1, t1), (b, r2, t2) = pontas
                ar[prox] = (a, b, r1 + r2, [*t1, *t2])
                viz[a].add(prox)
                viz[b].add(prox)
                prox += 1
            fila += [m for m, _, _ in pontas if m not in presos and len(viz[m]) <= 2]
        return list(ar.values())


class _Malha:
    """As zonas de uma net numa malha de células quadradas, uma por camada."""

    def __init__(self, formas: dict[str, list], folha: dict[str, float]):
        self.camadas = list(formas)
        self.folha = folha
        bs = [f.bbox for fs in formas.values() for f in fs]
        self.x0, self.y0 = min(b[0] for b in bs), min(b[1] for b in bs)
        dx, dy = max(b[2] for b in bs) - self.x0, max(b[3] for b in bs) - self.y0
        self.h = max(CELULA_MIN_MM, min(dx, dy) * len(self.camadas) / LINHAS_MAX, math.sqrt(dx * dy) / 600)
        self.nx, self.ny = max(1, math.ceil(dx / self.h)), max(1, math.ceil(dy / self.h))
        self.s = self.h / SUB
        self.masc = {c: np.zeros((SUB * self.ny, SUB * self.nx), dtype=bool) for c in self.camadas}
        for c, fs in formas.items():
            self.pintar(c, fs)
        self.pontos: list[tuple[int, int, int, int, float]] = []  # (nó, camada, linha, coluna, S)
        self.verticais: list[tuple[int, int, int, int, int, float]] = []  # (camada, linha, camada, linha, coluna, S)

    def pintar(self, camada: str, formas: list) -> None:
        _formas(self.masc[camada], formas, self.x0, self.y0, self.s)

    def fechar(self) -> None:
        """Depois de tudo pintado: a condutância entre células vizinhas e as células com cobre."""
        ny, nx, m2 = self.ny, self.nx, SUB // 2
        self.gx, self.gy, self.ativa = [], [], []

        def entre(frac: np.ndarray, n: int) -> np.ndarray:
            """frac (linhas de células, SUB·n): cobre em cada tira; em série de um centro ao seguinte."""
            t = frac[:, m2 : SUB * n - (SUB - m2)].reshape(frac.shape[0], n - 1, SUB)
            with np.errstate(divide="ignore"):
                return np.where((t > 0).all(axis=2), 1.0 / np.mean(1.0 / np.maximum(t, 1e-12), axis=2), 0.0)

        for c in self.camadas:
            m = self.masc[c]
            sig = 1.0 / self.folha[c]
            tiras_x = m.reshape(ny, SUB, SUB * nx).mean(axis=1)
            tiras_y = m.reshape(SUB * ny, nx, SUB).mean(axis=2).T
            self.gx.append(sig * entre(tiras_x, nx) if nx > 1 else np.zeros((ny, 0)))
            self.gy.append(sig * entre(tiras_y, ny).T if ny > 1 else np.zeros((0, nx)))
            self.ativa.append(m.reshape(ny, SUB, nx, SUB).any(axis=(1, 3)))

    def celula(self, k: int, x: float, y: float, mesma_coluna: bool = False) -> tuple[int, int] | None:
        """(linha, coluna) da célula com cobre onde está este ponto, ou a mais perto ao lado."""
        j, i = int((y - self.y0) / self.h), int((x - self.x0) / self.h)
        melhor = None
        for dj in (0, -1, 1):
            for di in (0,) if mesma_coluna else (0, -1, 1):
                b, a = j + dj, i + di
                if 0 <= b < self.ny and 0 <= a < self.nx and self.ativa[k][b, a]:
                    d = math.hypot((a + 0.5) * self.h + self.x0 - x, (b + 0.5) * self.h + self.y0 - y)
                    if melhor is None or d < melhor[0]:
                        melhor = (d, b, a)
        return None if melhor is None else melhor[1:]

    def _r_ponto(self, k: int, raio: float) -> float:
        """Do contacto redondo ao centro da célula: a malha vê um ponto com o raio de 0,2·h."""
        rs = self.folha[self.camadas[k]]
        return rs * max(math.log(0.2 * self.h / max(raio, 1e-3)) / (2 * math.pi), 0.02)

    def ligar_ponto(self, no: int, camada: str, x: float, y: float, raio: float) -> bool:
        k = self.camadas.index(camada)
        cel = self.celula(k, x, y)
        if cel is None:
            return False
        self.pontos.append((no, k, *cel, 1.0 / self._r_ponto(k, raio)))
        return True

    def ligar_forma(self, no: int, camada: str, formas: list) -> bool:
        """Um pad: liga a todas as células que cobre, pela área de cada uma."""
        k = self.camadas.index(camada)
        m = np.zeros((SUB * self.ny, SUB * self.nx), dtype=bool)
        _formas(m, formas, self.x0, self.y0, self.s)
        f = m.reshape(self.ny, SUB, self.nx, SUB).mean(axis=(1, 3)) * self.ativa[k]
        js, is_ = np.nonzero(f)
        if not len(js):
            b = formas[0].bbox
            return self.ligar_ponto(no, camada, (b[0] + b[2]) / 2, (b[1] + b[3]) / 2, max(b[2] - b[0], b[3] - b[1]) / 2)
        g = 10.0 / self.folha[camada]
        self.pontos += [(no, k, int(j), int(i), g * float(f[j, i])) for j, i in zip(js, is_)]
        return True

    def ligar_camadas(self, a: str, b: str, x: float, y: float, r_ohm: float, raio: float) -> bool:
        """Uma via que só cose zonas: da célula de uma camada à da outra, na mesma coluna."""
        ka, kb = self.camadas.index(a), self.camadas.index(b)
        ca, cb = self.celula(ka, x, y, True), self.celula(kb, x, y, True)
        if ca is None or cb is None or ca[1] != cb[1]:
            return False
        g = 1.0 / (r_ohm + self._r_ponto(ka, raio) + self._r_ponto(kb, raio))
        self.verticais.append((ka, ca[0], kb, cb[0], ca[1], g))
        return True

    def eliminar(self, s: np.ndarray, indice) -> None:
        """Tira as células todas, coluna a coluna, e soma em `s` o que elas fazem entre os nós de fora.
        `indice`: nó -> linha de `s`."""
        gx, gy, at = np.stack(self.gx), np.stack(self.gy), np.stack(self.ativa)  # (camada, linha, coluna)
        pontos = [(k, j, i, indice(no), g) for no, k, j, i, g in self.pontos]
        vert = self.verticais
        nx, ny = self.nx, self.ny
        if ny > nx:  # colunas curtas: a mais barata das duas direções
            gx, gy, at = gy.transpose(0, 2, 1), gx.transpose(0, 2, 1), at.transpose(0, 2, 1)
            pontos = [(k, i, j, b, g) for k, j, i, b, g in pontos]
            nx, ny = ny, nx
            juntas = [((ka, i, ja), (kb, i, jb), g) for ka, ja, kb, jb, i, g in vert]
        else:
            juntas = [((ka, ja, i), (kb, jb, i), g) for ka, ja, kb, jb, i, g in vert]
        nk, nb = len(self.camadas), s.shape[0]
        diag = np.full((nk, ny, nx), G_FUGA)
        if nx > 1:
            diag[:, :, :-1] += gx
            diag[:, :, 1:] += gx
        if ny > 1:
            diag[:, :-1, :] += gy
            diag[:, 1:, :] += gy
        por_col_p, por_col_v = defaultdict(list), defaultdict(list)
        for k, j, i, b, g in pontos:
            diag[k, j, i] += g
            s[b, b] += g
            por_col_p[i].append((k, j, b, g))
        entre_colunas = defaultdict(list)
        for (ka, ja, ia), (kb, jb, ib), g in juntas:
            diag[ka, ja, ia] += g
            diag[kb, jb, ib] += g
            if ia == ib:
                por_col_v[ia].append((ka, ja, kb, jb, g))
            else:  # com a malha virada, uma via com as duas pontas em linhas vizinhas
                (ka, ja, ia), (kb, jb, ib) = sorted([(ka, ja, ia), (kb, jb, ib)], key=lambda c: c[2])
                entre_colunas[ia].append((ka, ja, kb, jb, g))
        a_extra = e_extra = None
        for i in range(nx):
            ativos = np.flatnonzero(at[:, :, i].reshape(-1))
            pos = np.full(nk * ny, -1)
            pos[ativos] = np.arange(len(ativos))
            a = np.diag(diag[:, :, i].reshape(-1)[ativos])
            if ny > 1:
                for k in range(nk):
                    js = np.flatnonzero(gy[k, :, i])
                    p, q = pos[k * ny + js], pos[k * ny + js + 1]
                    a[p, q] -= gy[k, js, i]
                    a[q, p] -= gy[k, js, i]
            for ka, ja, kb, jb, g in por_col_v.get(i, ()):
                p, q = pos[ka * ny + ja], pos[kb * ny + jb]
                a[p, q] -= g
                a[q, p] -= g
            e = np.zeros((len(ativos), nb))
            for k, j, b, g in por_col_p.get(i, ()):
                e[pos[k * ny + j], b] -= g
            if a_extra is not None:
                a -= a_extra
                e -= e_extra
            if i + 1 < nx:
                seg = np.flatnonzero(at[:, :, i + 1].reshape(-1))
                pos2 = np.full(nk * ny, -1)
                pos2[seg] = np.arange(len(seg))
                b_ = np.zeros((len(ativos), len(seg)))
                gxi = gx[:, :, i].reshape(-1)
                cs = np.flatnonzero(gxi)
                b_[pos[cs], pos2[cs]] -= gxi[cs]
                for ka, ja, kb, jb, g in entre_colunas.get(i, ()):
                    b_[pos[ka * ny + ja], pos2[kb * ny + jb]] -= g
            else:
                b_ = np.zeros((len(ativos), 0))
            if not len(ativos):
                a_extra = np.zeros((b_.shape[1], b_.shape[1]))
                e_extra = np.zeros((b_.shape[1], nb))
                continue
            x = np.linalg.solve(a, np.hstack([b_, e]))
            xb, xe = x[:, : b_.shape[1]], x[:, b_.shape[1] :]
            a_extra, e_extra = b_.T @ xb, b_.T @ xe
            s -= e.T @ xe


# --- uma net -------------------------------------------------------------------------


def _formas_de(it) -> str:
    """Como o item entra: "pad", "via", "pista" (só linhas) ou "zona" (com alguma área)."""
    if it.tipo in ("pad", "via"):
        return it.tipo
    return "zona" if it.tipo == "zona" or any(isinstance(f, Poly) for f in it.formas) else "pista"


def _rede(net: str, cobre: Cobre, idx: list[int], pinos: dict[int, tuple[str, str]], emp: Empilhamento) -> RedeNet | None:
    """A rede de uma net. `idx`: os itens de cobre dela; `pinos`: item -> (ref, pad) dos pads que são pinos."""
    itens, dentro = cobre.itens, set(idx)
    tipo = {i: _formas_de(itens[i]) for i in idx}
    nomes = sorted(set(pinos.values()))
    if len(nomes) < 2:
        return None
    g = _Grafo()
    no_pino = {p: g.novo() for p in nomes}
    no_pad = {i: no_pino[pinos[i]] if i in pinos else g.novo() for i in idx if tipo[i] == "pad"}
    no_via: dict[tuple[int, str], int] = {}
    zona_via: dict[int, set[str]] = defaultdict(set)  # via -> camadas onde toca numa zona
    zonas: dict[str, list] = defaultdict(list)
    for i in idx:
        if tipo[i] == "zona":
            for c in itens[i].camadas:
                zonas[c] += itens[i].formas
    zonas = {c: zonas[c] for c in sorted(zonas, key=lambda c: emp.z.get(c, 0.0))}
    malha = _Malha(zonas, {c: emp.folha(c) for c in zonas}) if zonas else None

    def via(i: int, c: str) -> int:
        if (i, c) not in no_via:
            no_via[(i, c)] = g.novo()
        return no_via[(i, c)]

    eventos: dict[tuple[int, int], list[tuple[float, int]]] = defaultdict(list)  # (pista, segmento) -> [(posição, nó)]
    curtos: dict[tuple[int, int], list[tuple[float, float, int]]] = defaultdict(list)  # dentro de um pad ou de uma via
    na_zona: dict[tuple[int, int], list[tuple[float, float]]] = defaultdict(list)
    pads_na_zona: list[tuple[int, str]] = []

    def pista_em(i: int, formas: list, no: int) -> None:
        """A pista `i` toca num pad ou numa via."""
        for k, cap in enumerate(itens[i].formas):
            for f in formas:
                dentro_dela = _intervalos(cap, f)
                curtos[(i, k)] += [(s, e, no) for s, e in dentro_dela]
                if dentro_dela:
                    continue
                if isinstance(f, Cap):
                    d, s, _ = _mais_perto(cap, f)
                    toca = d <= f.r + cap.r + 1e-3
                else:
                    ops = [_mais_perto(cap, Cap(*e, 0.0)) for e in f.edges_near(cap.bbox)]
                    d, s, _ = min(ops) if ops else (math.inf, 0.0, 0.0)
                    toca = d <= cap.r + 1e-3
                if toca:
                    eventos[(i, k)].append((s, no))

    def pistas_juntas(i: int, j: int) -> None:
        for ka, a in enumerate(itens[i].formas):
            for kb, b in enumerate(itens[j].formas):
                if _seg_seg(a.seg, b.seg) > a.r + b.r + 1e-3:
                    continue
                la, lb = _compr(a), _compr(b)
                pontos = []
                for s, (x, y) in ((0.0, a.seg[:2]), (la, a.seg[2:])):
                    d, t = _projetar(x, y, b.seg, lb)
                    if d <= b.r + 1e-6:
                        pontos.append((s, t))
                for t, (x, y) in ((0.0, b.seg[:2]), (lb, b.seg[2:])):
                    d, s = _projetar(x, y, a.seg, la)
                    if d <= a.r + 1e-6:
                        pontos.append((s, t))
                if not pontos:
                    pontos = [_mais_perto(a, b)[1:]]
                for s, t in pontos:
                    n = g.novo()
                    eventos[(i, ka)].append((s, n))
                    eventos[(j, kb)].append((t, n))

    for i in idx:
        for j in cobre.contactos.get(i, ()):
            if j <= i or j not in dentro:
                continue
            a, b = i, j
            if (tipo[b], tipo[a]) in (("pad", "via"), ("pad", "pista"), ("via", "pista"), ("pad", "zona"), ("via", "zona"), ("pista", "zona")):
                a, b = b, a
            comuns = itens[a].camadas & itens[b].camadas
            par = (tipo[a], tipo[b])
            if par == ("pad", "pad"):
                g.juntar(no_pad[a], no_pad[b])
            elif par == ("pad", "via"):
                for c in comuns:
                    g.juntar(via(b, c), no_pad[a])
            elif par == ("via", "via"):
                for c in comuns:
                    g.juntar(via(a, c), via(b, c))
            elif par == ("pad", "pista"):
                pista_em(b, itens[a].formas, no_pad[a])
            elif par == ("via", "pista"):
                for c in comuns:
                    pista_em(b, itens[a].formas, via(a, c))
            elif par == ("pista", "pista"):
                pistas_juntas(a, b)
            elif par == ("pad", "zona"):
                pads_na_zona += [(a, c) for c in comuns]
            elif par == ("via", "zona"):
                zona_via[a] |= comuns
            elif par == ("pista", "zona"):
                for k, cap in enumerate(itens[a].formas):
                    for f in itens[b].formas:
                        na_zona[(a, k)] += _intervalos(cap, f)

    # A malha: as zonas mais o que está por cima delas (o cobre é o mesmo, não se soma).
    pads_na_zona = sorted(set(pads_na_zona))
    if malha is not None:
        for i, c in pads_na_zona:
            malha.pintar(c, itens[i].formas)
        for i, cs in zona_via.items():
            for c in cs:
                malha.pintar(c, itens[i].formas)
        for (i, k), ints in na_zona.items():
            cap = itens[i].formas[k]
            compr = _compr(cap)
            for c in itens[i].camadas:
                malha.pintar(c, [Cap(*_ponto(cap.seg, s, compr), *_ponto(cap.seg, e, compr), cap.r) for s, e in ints])
        malha.fechar()

    fixos: set[int] = set()  # nós que ligam à malha
    por_ligar: list[tuple[int, str, float, float, float]] = []
    # Vias: o cilindro entre cada par de camadas que ela liga.
    t_v = T_FURO_MM
    for i in idx:
        if tipo[i] != "via":
            continue
        it = itens[i]
        duras = {c for (v, c) in no_via if v == i}
        usadas = sorted(duras | zona_via.get(i, set()), key=lambda c: emp.z[c])
        broca = it.broca or BROCA_MM
        seccao = math.pi * (broca + t_v) * t_v
        for a, b in zip(usadas, usadas[1:]):
            compr = abs(emp.z[b] - emp.z[a])
            r = rho() * compr / seccao
            if not duras and malha.ligar_camadas(a, b, it.x, it.y, r, it.formas[0].r):
                continue
            g.arestas.append((via(i, a), via(i, b), r, [Troco("via", f"{a}–{b}", broca, compr, seccao, (it.x, it.y, it.x, it.y))]))
        for c in zona_via.get(i, ()):
            if (i, c) in no_via:
                por_ligar.append((no_via[(i, c)], c, it.x, it.y, it.formas[0].r))
    # Pistas: um nó em cada sítio onde algo lhes toca, e cobre entre eles.
    for i in idx:
        if tipo[i] != "pista":
            continue
        caps = itens[i].formas
        for k in range(len(caps) - 1):  # um arco: os segmentos dele ligam-se nas pontas
            n = g.novo()
            eventos[(i, k)].append((_compr(caps[k]), n))
            eventos[(i, k + 1)].append((0.0, n))
        for c in itens[i].camadas:
            rs, t_cu = emp.folha(c), emp.cobre.get(c, T_CU_MM)
            for k, cap in enumerate(caps):
                ev, cu, nz = eventos.get((i, k), []), curtos.get((i, k), []), na_zona.get((i, k), [])
                marcas = [(s, n) for s, n in ev] + [(x, n) for s, e, n in cu for x in (s, e)] + [(x, None) for ab in nz for x in ab]
                if not marcas:
                    continue
                marcas.sort(key=lambda m: m[0])
                compr = _compr(cap)
                nos: list[tuple[float, int]] = []
                for s, n in marcas:
                    if nos and s - nos[-1][0] <= 1e-4:
                        if n is not None:
                            g.juntar(n, nos[-1][1])
                    else:
                        nos.append((s, n if n is not None else g.novo()))
                for s, e, n in cu:  # dentro de um pad ou de uma via é tudo o mesmo nó
                    for p, m in nos:
                        if s - 1e-4 <= p <= e + 1e-4:
                            g.juntar(m, n)
                zona = lambda p: any(s - 1e-4 <= p <= e + 1e-4 for s, e in nz)  # noqa: E731
                for p, m in nos:
                    if zona(p):
                        por_ligar.append((m, c, *_ponto(cap.seg, p, compr), cap.r))
                for (p, m), (q, n) in zip(nos, nos[1:]):
                    if zona((p + q) / 2) or g.raiz(m) == g.raiz(n):
                        continue
                    w = 2 * cap.r
                    g.arestas.append((m, n, rs * (q - p) / w, [Troco("pista", c, w, q - p, w * t_cu, (*_ponto(cap.seg, p, compr), *_ponto(cap.seg, q, compr)))]))
    if malha is not None:
        feitos = set()
        for no, c, x, y, raio in por_ligar:
            chave = (g.raiz(no), c, round(x / malha.h), round(y / malha.h))
            if chave not in feitos and malha.ligar_ponto(no, c, x, y, raio):
                feitos.add(chave)
                fixos.add(no)
        for i, c in pads_na_zona:
            if malha.ligar_forma(no_pad[i], c, itens[i].formas):
                fixos.add(no_pad[i])

    # Fica a rede entre os pinos: nós de dentro eliminados.
    dos_pinos: dict[int, int] = {}
    for p in nomes:
        dos_pinos.setdefault(g.raiz(no_pino[p]), len(dos_pinos))
    presos = set(dos_pinos) | {g.raiz(n) for n in fixos}
    arestas = g.simplificar(presos)
    ordem = dict(dos_pinos)
    for n in [*sorted(presos), *(x for a in arestas for x in a[:2])]:
        ordem.setdefault(n, len(ordem))
    s = np.zeros((len(ordem), len(ordem)))
    if malha is not None:
        malha.eliminar(s, lambda no: ordem[g.raiz(no)])
    finais = []
    for a, b, r, ts in arestas:
        a, b = ordem[a], ordem[b]
        c = 1.0 / max(r, 1e-9)
        s[a, a] += c
        s[b, b] += c
        s[a, b] -= c
        s[b, a] -= c
        finais.append((a, b, r, ts))
    nt = len(dos_pinos)
    sii = s[nt:, nt:] + G_FUGA * np.eye(len(ordem) - nt)
    interior = -np.linalg.solve(sii, s[nt:, :nt]) if len(ordem) > nt else np.zeros((0, nt))
    gt = s[:nt, :nt] + s[:nt, nt:] @ interior
    notas: list[str] = []
    gt = _fechar(gt, notas)
    # Dois pinos no mesmo nó (pads que se tocam): cada um com a sua linha, juntos por uma resistência nula.
    linhas = [dos_pinos[g.raiz(no_pino[p])] for p in nomes]
    if len(set(linhas)) < len(nomes):
        gt, interior, finais = _repartir(gt, interior, finais, linhas, nt)
    else:
        troca = np.array(linhas)
        gt = gt[np.ix_(troca, troca)]
        interior = interior[:, troca]
        inv = {v: k for k, v in enumerate(linhas)}
        finais = [(inv.get(a, a), inv.get(b, b), r, ts) for a, b, r, ts in finais]
    return RedeNet(net, nomes, gt, finais, interior, notas)


def _fechar(gt: np.ndarray, notas: list[str]) -> np.ndarray:
    """Limpa os restos numéricos (cada linha soma 0) e junta o que a malha separou por não ver um
    estrangulamento fino: que o cobre liga já o `cobre.py` o disse."""
    gt = (gt + gt.T) / 2
    fora = np.minimum(gt - np.diag(np.diag(gt)), 0.0)
    n = len(gt)
    corte = 1e-6
    comp = list(range(n))

    def raiz(a):
        while comp[a] != a:
            comp[a] = comp[comp[a]]
            a = comp[a]
        return a

    for a, b in zip(*np.nonzero(fora < -corte)):
        comp[raiz(int(a))] = raiz(int(b))
    grupos: dict[int, list[int]] = defaultdict(list)
    for a in range(n):
        grupos[raiz(a)].append(a)
    if len(grupos) > 1:
        principal = max(grupos.values(), key=len)
        for gr in grupos.values():
            if gr is not principal:
                fora[gr[0], principal[0]] -= 1 / R_ESTREITO
                fora[principal[0], gr[0]] -= 1 / R_ESTREITO
        notas.append(f"{len(grupos) - 1} pino(s) ligados por cobre mais fino do que a malha vê")
    return fora - np.diag(fora.sum(axis=1))


def _repartir(gt, interior, finais, linhas, nt):
    """Pinos que são o mesmo nó: o primeiro fica com as ligações e os outros juntam-se-lhe por 1 µΩ."""
    n = len(linhas)
    primeiro: dict[int, int] = {}
    for k, l_ in enumerate(linhas):
        primeiro.setdefault(l_, k)
    g2 = np.zeros((n, n))
    for a, ka in primeiro.items():
        for b, kb in primeiro.items():
            g2[ka, kb] = gt[a, b]
    for k, l_ in enumerate(linhas):
        k0 = primeiro[l_]
        if k != k0:
            g2[k, k] += 1e6
            g2[k0, k0] += 1e6
            g2[k, k0] -= 1e6
            g2[k0, k] -= 1e6
    i2 = np.zeros((interior.shape[0], n))
    for a, ka in primeiro.items():
        i2[:, ka] = interior[:, a]
    mapa = lambda x: primeiro[x] if x < nt else x - nt + n  # noqa: E731
    return g2, i2, [(mapa(a), mapa(b), r, ts) for a, b, r, ts in finais]


# --- a placa ---------------------------------------------------------------------------


def construir(cobre: Cobre, nl: Netlist, root) -> dict[str, RedeNet]:
    """A rede de cada net da netlist como fabricada (`cobre.Verificacao.netlist`) com dois ou mais pinos."""
    from .cobre import _copper_order

    emp = empilhamento(root, _copper_order(root))
    pads = cobre.pads()
    por_ilha: dict[int, list[int]] = defaultdict(list)
    for i, g in enumerate(cobre.ilha):
        por_ilha[g].append(i)
    out: dict[str, RedeNet] = {}
    for net, membros in nl.nets.items():
        pinos: dict[int, tuple[str, str]] = {}
        for ref, num in membros:
            for i in pads.get((ref, num), ()):
                pinos[i] = (ref, num)
        idx = sorted({i for g in {cobre.ilha[i] for i in pinos} for i in por_ilha[g]})
        rede = _rede(net, cobre, idx, pinos, emp)
        if rede is not None:
            rede.pos = {p: (cobre.itens[i].x, cobre.itens[i].y) for i, p in reversed(pinos.items())}
            out[net] = rede
    return out


def metal(comp: Component, r: Reconhecido | None, proprios: set[str] | None = None) -> dict[str, object]:
    """Pad -> chave: os pads de uma peça com a mesma chave são o mesmo metal por dentro (a aba e o pino de
    saída de um regulador, os pinos de massa do MCU). Os pinos de um conector ou de uma peça sem ficha são cada
    um o seu, tal como dois pinos com papéis diferentes na ficha. `proprios`: pads que são cada um o seu (os GPIO)."""
    if r is None or r.tipo in ("conector", "mecanico"):
        return {n: n for n in comp.pins}
    papeis = proprios
    if papeis is None:
        papeis = {p.number for u in r.unidades() for p in u.values() if p is not None}
        papeis |= {p.number for nomes in r.peca.pinos.values() if (p := resolve_pin(comp, nomes)) is not None}
    out: dict[str, object] = {}
    for net in {p.net for p in comp.pins.values() if p.net}:
        nums = [n for n, p in comp.pins.items() if p.net == net]
        com = [n for n in nums if n in papeis]
        out.update({n: n if len(com) > 1 and n in com else ("", net) for n in nums})
    return out


def da_placa(pcb: str | Path | None, nl: Netlist, bib: Biblioteca, mcu=None) -> dict[str, RedeNet]:
    """As redes da placa (`para`) com os pads que são o mesmo metal dentro de cada peça juntos num pino."""
    chaves = {ref: metal(c, bib.identificar(c), set(mcu.gpio_por_pino) if mcu is not None and mcu.ref == ref else None)
              for ref, c in nl.components.items()}
    out = {net: rede.juntar([(ref, chaves[ref].get(num, num)) for ref, num in rede.pinos]) for net, rede in para(pcb, nl).items()}
    return {net: rede for net, rede in out.items() if len(rede.pinos) > 1}


_cache: dict[str, dict[str, RedeNet]] = {}
_cache_lock = threading.Lock()


def para(pcb: str | Path | None, nl: Netlist) -> dict[str, RedeNet]:
    """As redes da placa, guardadas pelo conteúdo do ficheiro e pelas ligações (até 8 placas)."""
    from .cobre import load_copper

    if pcb is None:
        return {}
    h = hashlib.sha1(Path(pcb).read_bytes())
    for net, membros in nl.nets.items():
        h.update(repr((net, membros)).encode())
    chave = h.hexdigest()
    with _cache_lock:
        redes = _cache.pop(chave, None)
        if redes is None:
            redes = construir(load_copper(pcb), nl, sx.ler(pcb))
        _cache[chave] = redes
        while len(_cache) > 8:
            _cache.pop(next(iter(_cache)))
        return redes
