"""Modelo elétrico DC da placa, com os valores da biblioteca de peças.

1. Árvore de alimentação: fontes nos conectores, reguladores, fusíveis e bobines
   dão a tensão de cada rail. Um rail sem fonte não tem tensão.
2. Para cada GPIO que comanda periféricos, monta o circuito ligado a esse GPIO
   (resistências, LEDs, díodos, optoacopladores, transístores, bobinas de relé)
   e resolve-o com o GPIO a 0 e a 1 (análise nodal com Newton-Raphson).
3. Daí sai o estado real de cada periférico (o relé só fecha se a bobina tiver
   tensão para operar) e as verificações: corrente no LED e no GPIO, transístor
   que não satura, relé que não fecha com as peças no limite da datasheet.

Corre uma vez ao preparar a simulação; durante a simulação usa-se a tabela.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .biblioteca import Biblioteca, Reconhecido, _natural, nao_montado, so_montadas, valor_si
from .board import GROUND_NETS, Ambiente, Aviso, _is_rail, _led_colour, _supply_voltage
from .netlist import Netlist

VT = 0.025852  # tensão térmica a 27 °C
GMIN = 1e-12
EXP_MAX = 40.0


def _lexp(x: float) -> tuple[float, float]:
    """exp(x) e a derivada, continuada em linha reta acima de EXP_MAX (evita overflow)."""
    if x > EXP_MAX:
        e = math.exp(EXP_MAX)
        return e * (1 + x - EXP_MAX), e
    e = math.exp(x)
    return e, e


# --- elementos ---------------------------------------------------------------------
# Cada elemento soma em F (corrente que sai de cada nó) e em J (derivadas).
# Os nós são índices >= 0; os nós com tensão fixa (rails, massa) são strings.


class _Ctx:
    def __init__(self, idx: dict[str, int], fixed: dict[str, float], V: list[float]):
        self.idx, self.fixed, self.V = idx, fixed, V

    def v(self, net: str) -> float:
        i = self.idx.get(net)
        return self.V[i] if i is not None else self.fixed.get(net, 0.0)


def _add(F, J, idx, net, current, derivs):
    """KCL: `current` sai de `net`; derivs = [(net, dI/dV)]."""
    i = idx.get(net)
    if i is None:
        return
    F[i] += current
    for n2, d in derivs:
        j = idx.get(n2)
        if j is not None:
            J[i][j] += d


@dataclass
class Resistor:
    ref: str
    a: str
    b: str
    r: float

    def stamp(self, c: _Ctx, F, J):
        g = 1.0 / max(self.r, 1e-3)
        i = (c.v(self.a) - c.v(self.b)) * g
        _add(F, J, c.idx, self.a, i, [(self.a, g), (self.b, -g)])
        _add(F, J, c.idx, self.b, -i, [(self.a, -g), (self.b, g)])

    def corrente(self, c: _Ctx) -> float:
        return (c.v(self.a) - c.v(self.b)) / max(self.r, 1e-3)


@dataclass
class Diode:
    ref: str
    a: str
    k: str
    vf: float
    i_ref: float
    n: float = 1.9

    def __post_init__(self):
        self.nvt = self.n * VT
        self.Is = self.i_ref / (math.exp(min(self.vf / self.nvt, 700)) - 1)

    def i_and_g(self, vd: float):
        e, de = _lexp(vd / self.nvt)
        return self.Is * (e - 1), self.Is * de / self.nvt

    def stamp(self, c: _Ctx, F, J):
        i, g = self.i_and_g(c.v(self.a) - c.v(self.k))
        _add(F, J, c.idx, self.a, i, [(self.a, g), (self.k, -g)])
        _add(F, J, c.idx, self.k, -i, [(self.a, -g), (self.k, g)])

    def corrente(self, c: _Ctx) -> float:
        return self.i_and_g(c.v(self.a) - c.v(self.k))[0]


@dataclass
class BJT:
    """Ebers-Moll (transporte). Num PNP as tensões e correntes trocam de sinal."""

    ref: str
    c: str
    b: str
    e: str
    beta: float
    vbe: float
    pnp: bool = False
    beta_r: float = 1.0
    inj: tuple | None = None  # (díodo, ctr): corrente de luz do opto injetada na base

    def __post_init__(self):
        self.Is = 0.01 / math.exp(self.vbe / VT)  # Vbe = vbe a 10 mA

    def _currents(self, vbe, vbc):
        s = -1.0 if self.pnp else 1.0
        ef, def_ = _lexp(s * vbe / VT)
        er, der = _lexp(s * vbc / VT)
        Is, bf, br = self.Is, self.beta, self.beta_r
        ic = s * (Is * (ef - er) - Is / br * (er - 1))
        ib = s * (Is / bf * (ef - 1) + Is / br * (er - 1))
        # derivadas em ordem a vbe e vbc (o s² = 1 cancela)
        dic_dvbe = Is * def_ / VT
        dic_dvbc = -Is * der / VT - Is / br * der / VT
        dib_dvbe = Is / bf * def_ / VT
        dib_dvbc = Is / br * der / VT
        return ic, ib, dic_dvbe, dic_dvbc, dib_dvbe, dib_dvbc

    def stamp(self, c: _Ctx, F, J):
        vb, vc, ve = c.v(self.b), c.v(self.c), c.v(self.e)
        ic, ib, a1, a2, b1, b2 = self._currents(vb - ve, vb - vc)
        # d/dVb = d/dvbe + d/dvbc ; d/dVe = -d/dvbe ; d/dVc = -d/dvbc
        dic = [(self.b, a1 + a2), (self.e, -a1), (self.c, -a2)]
        dib = [(self.b, b1 + b2), (self.e, -b1), (self.c, -b2)]
        die = [(n, x + y) for (n, x), (_, y) in zip(dic, dib)]
        _add(F, J, c.idx, self.c, ic, dic)
        _add(F, J, c.idx, self.b, ib, dib)
        _add(F, J, c.idx, self.e, -(ic + ib), [(n, -d) for n, d in die])
        if self.inj is not None:
            # A luz do LED do opto gera corrente de base: Ib = CTR·If/β (entra na base, sai do coletor).
            d, ctr = self.inj
            i_led, g_led = d.i_and_g(c.v(d.a) - c.v(d.k))
            k = ctr / self.beta
            ii, gg = k * max(i_led, 0.0), (k * g_led if i_led > 0 else 0.0)
            _add(F, J, c.idx, self.c, ii, [(d.a, gg), (d.k, -gg)])
            _add(F, J, c.idx, self.b, -ii, [(d.a, -gg), (d.k, gg)])

    def correntes(self, c: _Ctx) -> tuple[float, float]:
        ic, ib, *_ = self._currents(c.v(self.b) - c.v(self.e), c.v(self.b) - c.v(self.c))
        if self.inj is not None:
            d, ctr = self.inj
            ib += -ctr / self.beta * max(d.corrente(c), 0.0)
        return ic, ib


@dataclass
class Mosfet:
    """MOSFET com as equações do nível 1 do ngspice (região linear e saturação, com o ganho
    tirado do Rds(on) da datasheet, dado a Von) e o díodo de corpo entre a fonte e o dreno.
    Num PMOS as tensões e correntes trocam de sinal.

    A passagem para o corte é a exponencial da inversão fraca (modelo EKV): 0,5 V abaixo de
    Vgs(th) passa menos de 1 nA, e o Newton-Raphson nunca encontra um bico nem um patamar. A
    corrente é a diferença de duas parcelas iguais, uma do lado da fonte e outra do lado do
    dreno, por isso vale para os dois sentidos."""

    ref: str
    d: str
    g: str
    s: str
    vth: float
    von: float
    ron: float
    pmos: bool = False

    IS_CORPO = 1e-14  # A: a corrente de saturação por omissão do modelo do ngspice (IS)

    def __post_init__(self):
        self.vt = abs(self.vth)  # as fichas dos PMOS dão as tensões negativas
        self.kp = 1 / (self.ron * max(abs(self.von) - self.vt, 0.1))

    @staticmethod
    def _acima(v: float) -> tuple[float, float]:
        """Tensão acima do limiar (nunca negativa) e a derivada."""
        x = v / (2 * VT)
        if x > EXP_MAX:
            return v, 1.0
        e = math.exp(max(x, -300.0))
        return 2 * VT * math.log1p(e), e / (1 + e)

    def i_e_derivadas(self, vgs: float, vds: float) -> tuple[float, float, float]:
        """(corrente do dreno para a fonte, d/dVgs, d/dVds), com o díodo de corpo."""
        sgn = -1.0 if self.pmos else 1.0
        vgs, vds = sgn * vgs, sgn * vds
        fs, ds = self._acima(vgs - self.vt)
        fd, dd = self._acima(vgs - vds - self.vt)
        e, de = _lexp(-vds / VT)
        i = self.kp / 2 * (fs - fd) * (fs + fd) - self.IS_CORPO * (e - 1)
        return sgn * i, self.kp * (fs * ds - fd * dd), self.kp * fd * dd + self.IS_CORPO * de / VT

    def stamp(self, c: _Ctx, F, J):
        i, gm, gds = self.i_e_derivadas(c.v(self.g) - c.v(self.s), c.v(self.d) - c.v(self.s))
        dd = [(self.d, gds), (self.g, gm), (self.s, -gm - gds)]
        _add(F, J, c.idx, self.d, i, dd)
        _add(F, J, c.idx, self.s, -i, [(n, -x) for n, x in dd])

    def corrente(self, c: _Ctx) -> float:
        """Corrente do dreno para a fonte."""
        return self.i_e_derivadas(c.v(self.g) - c.v(self.s), c.v(self.d) - c.v(self.s))[0]


@dataclass
class Source:
    """Pino de saída do MCU: fonte de tensão com resistência de saída."""

    ref: str
    net: str
    v: float
    r: float

    def stamp(self, c: _Ctx, F, J):
        g = 1 / self.r
        _add(F, J, c.idx, self.net, (c.v(self.net) - self.v) * g, [(self.net, g)])

    def corrente(self, c: _Ctx) -> float:
        """Corrente que sai do pino para o circuito."""
        return (self.v - c.v(self.net)) / self.r


PASSO_MAX_V = 0.25  # cada nó anda no máximo isto por iteração do Newton-Raphson
TOL_V, TOL_A = 1e-7, 1e-9  # convergiu: o último passo e a corrente que sobra em cada nó


def _sistema(elements, ctx: _Ctx) -> tuple[list[float], list[list[float]]]:
    """(corrente que sai de cada nó, derivadas) no ponto `ctx.V`."""
    n = len(ctx.V)
    F = [GMIN * v for v in ctx.V]
    J = [[0.0] * n for _ in range(n)]
    for i in range(n):
        J[i][i] = GMIN
    for el in elements:
        el.stamp(ctx, F, J)
    return F, J


def _newton(elements, ctx: _Ctx, iters: int) -> bool:
    """Newton-Raphson a partir de `ctx.V` (que muda no sítio). True se convergiu.

    Cada nó é limitado à parte: com um passo só para todos, um nó quase solto (o dreno de um
    MOSFET na saturação) pedia passos enormes e deixava os outros parados. O limite de um nó
    que anda para trás e para a frente (a saltar por cima de uma zona linear muito estreita)
    vai encolhendo até ele assentar."""
    V = ctx.V
    limite, antes = [PASSO_MAX_V] * len(V), [0.0] * len(V)
    for _ in range(iters):
        F, J = _sistema(elements, ctx)
        dx = _gauss(J, [-f for f in F])
        if dx is None:
            return False
        for i, d in enumerate(dx):
            limite[i] = limite[i] * 0.5 if d * antes[i] < 0 else min(limite[i] * 1.5, PASSO_MAX_V)
            antes[i] = d
            V[i] += max(-limite[i], min(limite[i], d))
        if max((abs(d) for d in dx), default=0.0) < TOL_V and max((abs(f) for f in F), default=0.0) < TOL_A:
            return True
    return False


def _pseudo_transitorio(elements, ctx: _Ctx, iters: int) -> bool:
    """Como ligar a placa: cada nó tem um condensador e anda para onde a corrente que sobra o
    leva, com passos de tempo que crescem à medida que assenta (no fim é o Newton-Raphson).
    Mais lento, mas chega a um estado estável onde o Newton anda às voltas (básculas,
    transístores com realimentação). O condensador não muda a solução."""
    V, g = ctx.V, 1.0  # g = C/Δt
    F, J = _sistema(elements, ctx)
    for _ in range(iters):
        for i in range(len(V)):
            J[i][i] += g
        dx = _gauss(J, [-f for f in F])
        if dx is None:
            return False
        for i, d in enumerate(dx):
            V[i] += max(-PASSO_MAX_V, min(PASSO_MAX_V, d))
        antes = max((abs(f) for f in F), default=0.0)
        F, J = _sistema(elements, ctx)
        agora = max((abs(f) for f in F), default=0.0)
        if agora < TOL_A and max((abs(d) for d in dx), default=0.0) < TOL_V and g <= GMIN:
            return True
        g = max(g * min(max(agora / antes, 0.1), 2.0) if antes > 0 else 0.0, GMIN)
        if agora < TOL_A:
            g = max(g * 0.1, GMIN)
    return False


def solve(elements, nodes: list[str], fixed: dict[str, float], guess: dict[str, float] | None = None, iters: int = 600):
    """Resolve o circuito: (contexto com as tensões, convergiu)."""
    idx = {n: i for i, n in enumerate(nodes)}
    ctx = _Ctx(idx, fixed, [(guess or {}).get(x, 0.0) for x in nodes])
    if _newton(elements, ctx, iters):
        return ctx, True
    outro = _Ctx(idx, fixed, [0.0] * len(nodes))
    if _pseudo_transitorio(elements, outro, 2 * iters):
        return outro, True
    return ctx, False


def correntes_rails(elementos, ctx: _Ctx) -> dict[str, float]:
    """Corrente que cada rail (net de tensão fixa) dá ao circuito resolvido, em A."""
    nets = sorted({n for el in elementos for at in ("a", "b", "k", "c", "e", "d", "g", "s")
                   if isinstance(n := getattr(el, at, None), str) and n and n not in ctx.idx})
    if not nets:
        return {}
    idx = {n: i for i, n in enumerate(nets)}
    fixos = {**ctx.fixed, **{n: ctx.v(n) for n in ctx.idx}}
    c2 = _Ctx(idx, fixos, [ctx.v(n) for n in nets])
    F = [0.0] * len(nets)
    J = [[0.0] * len(nets) for _ in nets]
    for el in elementos:
        if not isinstance(el, Source):
            el.stamp(c2, F, J)
    return {n: F[i] for n, i in idx.items() if not _is_ground(n) and abs(F[i]) > 1e-9}


def _gauss(A, b):
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(M[r][col]))
        if abs(M[piv][col]) < 1e-300:
            return None
        M[col], M[piv] = M[piv], M[col]
        p = M[col][col]
        for r in range(col + 1, n):
            f = M[r][col] / p
            if f:
                row, top = M[r], M[col]
                for k in range(col, n + 1):
                    row[k] -= f * top[k]
    x = [0.0] * n
    for i in range(n - 1, -1, -1):
        s = M[i][n] - sum(M[i][k] * x[k] for k in range(i + 1, n))
        x[i] = s / M[i][i]
    return x


# --- árvore de alimentação ---------------------------------------------------------


def dropout_min(e: dict) -> float:
    """Queda mínima do regulador (corrente quase nula). `dropout_v` é à corrente máxima."""
    return e.get("dropout_min_v", 0.3 * e.get("dropout_v", 0.0))


def _is_ground(net: str | None) -> bool:
    return bool(net) and bool(GROUND_NETS.match(net.lstrip("/")))


def power_tree(nl: Netlist, bib: Biblioteca, amb: Ambiente) -> tuple[dict[str, float], list[Aviso], bool]:
    """Tensão de cada rail. Devolve (rails, avisos, encontrou_fontes)."""
    rails: dict[str, float] = {}
    avisos: list[Aviso] = []
    for p in amb.perifericos:
        if p.tipo in ("fonte", "bateria") and p.detalhes.get("tensao_v") and p.net:
            rails[p.net] = max(rails.get(p.net, 0.0), float(p.detalhes["tensao_v"]))
    for comp in nl.components.values():
        for p in comp.pins.values():
            if _is_ground(p.net):
                rails[p.net] = 0.0
    fontes = any(v > 0 for v in rails.values())
    if not fontes:
        # Sem fonte reconhecida: tensões pelos nomes das nets.
        for comp in nl.components.values():
            for p in comp.pins.values():
                if p.net and p.net not in rails and _is_rail(p.net):
                    v = _supply_voltage(p.net)
                    if v is not None:
                        rails[p.net] = v
        if any(v > 0 for v in rails.values()):
            avisos.append(Aviso("info", "Não encontrei a entrada de alimentação; uso as tensões pelos nomes das nets (ex.: +3V3)."))
        return rails, avisos, False

    changed = True
    while changed:
        changed = False
        for comp in nl.components.values():
            if nao_montado(comp):
                continue
            r = bib.identificar(comp)
            if r is None:
                continue
            new: list[tuple[str, float]] = []
            if r.tipo == "regulador":
                pin_in, pin_out = r.pino("entrada"), r.pino("saida")
                if pin_in and pin_out and pin_in.net in rails and pin_out.net:
                    e = r.peca.eletrico
                    vin = rails[pin_in.net]
                    # Sem carga (a queda com a corrente é do modelo de energia, em energia.py).
                    vout = max(0.0, min(e.get("vout_v", 0.0), vin - dropout_min(e)))
                    new.append((pin_out.net, vout))
            elif r.tipo in ("fusivel", "bobine") or (r.tipo == "resistencia" and (valor_si(comp.value) or 1) < 1):
                a, b = list(comp.pins.values())[:2] if len(comp.pins) >= 2 else (None, None)
                if a and b and a.net and b.net:
                    if a.net in rails and b.net not in rails:
                        new.append((b.net, rails[a.net]))
                    elif b.net in rails and a.net not in rails:
                        new.append((a.net, rails[b.net]))
            elif r.tipo == "diodo":
                an, ka = r.pino("anodo"), r.pino("catodo")
                # Díodo em série numa alimentação (ex.: Schottky de proteção contra a inversão):
                # passa a tensão menos a queda. Só com o ânodo numa alimentação positiva.
                if an and ka and an.net in rails and rails[an.net] > 0 and ka.net and not _is_ground(ka.net):
                    new.append((ka.net, rails[an.net] - r.peca.eletrico.get("vf_v", 0.7)))
            for net, v in new:
                if v > rails.get(net, -1.0) + 1e-6 and not _is_ground(net):
                    rails[net] = v
                    changed = True
    # Rails com nome de alimentação mas sem fonte.
    sem = sorted({p.net for c in so_montadas(nl).components.values() for p in c.pins.values() if p.net and _is_rail(p.net) and p.net not in rails and _supply_voltage(p.net)} - amb.sem_fonte_ok)
    for net in sem:
        avisos.append(Aviso("erro", f"A net {net.lstrip('/')} não recebe tensão de nenhuma fonte nem regulador.", [], "alimentacao"))
    return rails, avisos, True


# --- sobretensões ----------------------------------------------------------------

_DESTRUIDO = " Na placa real fica destruído; a simulação continua como se aguentasse."


def _vg(v: float) -> str:
    """48 -> '48 V', 3.6 -> '3,6 V' (limites e tensões dos rails, sem casas a mais)."""
    return f"{round(v, 3):g} V".replace(".", ",")


def sobretensoes(nl: Netlist, bib: Biblioteca, amb: Ambiente, rails: dict[str, float]) -> list[Aviso]:
    """Peças acima do máximo absoluto da ficha (pior caso: os rails sem carga). São erros.

    - MCU: alimentação (`v_max_alim_v`) e GPIOs ligados diretamente a um rail (`v_max_pino_v`);
    - reguladores: entrada (`v_max_entrada_v`, por peça: `Reconhecido.limite`);
    - relés: bobina (`v_max_bobina` × `v_bobina_v`), com o lado que não está num rail
      ligado à massa (o transístor que a comanda a conduzir);
    - fontes com tensão negativa: polaridade invertida (o modelo DC só trata tensões positivas).

    Uma ficha sem o máximo não é verificada: os valores vêm da datasheet, não se inventam.
    """
    avisos: list[Aviso] = []

    def erro(ref: str, msg: str) -> None:
        avisos.append(Aviso("erro", msg + _DESTRUIDO, [ref], "sobretensao"))

    for p in amb.perifericos:
        v = p.detalhes.get("tensao_v") if p.tipo in ("fonte", "bateria") else None
        if not p.net or not isinstance(v, (int, float)) or v >= 0:
            continue
        nome = p.net.lstrip("/")
        if nome.startswith("-") or re.search(r"VEE|NEG", nome, re.I):  # alimentação negativa de propósito
            avisos.append(Aviso("aviso", f"{p.ref}: fonte de {_vg(v)} na net {nome}; o pcbsim só simula tensões positivas e não a usa.", [p.ref], "sobretensao"))
            continue
        pecas = sorted({c.ref for c, _ in nl.members(p.net) if bib.tipo(c) not in (None, "conector")})
        lista = f" (ligada a {', '.join(pecas[:6])}{'...' if len(pecas) > 6 else ''})" if pecas else ""
        avisos.append(Aviso("erro", f"{p.ref} dá {_vg(v)} na net {nome}{lista}: polaridade invertida. As peças ligadas ficam com "
                            "tensão inversa; a simulação trata a net como se estivesse a 0 V.", [p.ref, *pecas], "sobretensao"))

    if amb.mcu is not None and amb.mcu.ref in nl.components:
        comp = nl.components[amb.mcu.ref]
        r = bib.identificar(comp)
        if r is not None:
            vmax, sup = r.limite("v_max_alim_v"), r.pino("alimentacao")
            if vmax and sup is not None and rails.get(sup.net, 0.0) > vmax + 1e-6:
                erro(comp.ref, f"Sobretensão: o {comp.ref} recebe {_vg(rails[sup.net])} em {sup.net.lstrip('/')}, acima do máximo "
                               f"absoluto da alimentação ({_vg(vmax)}, ficha {r.peca.id}).")
            vpino = r.limite("v_max_pino_v")
            for num, g in sorted(amb.mcu.gpio_por_pino.items(), key=lambda x: x[1]):
                pin = comp.pins.get(num)
                if vpino and pin is not None and pin.net and rails.get(pin.net, 0.0) > vpino + 1e-6:
                    erro(comp.ref, f"Sobretensão: o GPIO{g} do {comp.ref} está ligado a {pin.net.lstrip('/')} ({_vg(rails[pin.net])}), "
                                   f"acima do máximo de um pino ({_vg(vpino)}, ficha {r.peca.id}).")

    for comp in sorted(nl.components.values(), key=lambda c: _natural(c.ref)):
        if nao_montado(comp) or (amb.mcu is not None and comp.ref == amb.mcu.ref):
            continue
        r = bib.identificar(comp)
        if r is None:
            continue
        if r.tipo == "regulador":
            vmax, pin = r.limite("v_max_entrada_v"), r.pino("entrada")
            if vmax and pin is not None and rails.get(pin.net, 0.0) > vmax + 1e-6:
                erro(comp.ref, f"Sobretensão: o {comp.ref} ({comp.value or r.peca.id}) recebe {_vg(rails[pin.net])} na entrada "
                               f"({pin.net.lstrip('/')}), acima do máximo absoluto ({_vg(vmax)}).")
        elif r.tipo == "rele":
            frac, vnom = r.limite("v_max_bobina"), r.peca.eletrico.get("v_bobina_v")
            a, b = r.pino("bobina_a"), r.pino("bobina_b")
            if not (frac and vnom and a is not None and b is not None) or (a.net not in rails and b.net not in rails):
                continue
            v = abs(rails.get(a.net, 0.0) - rails.get(b.net, 0.0))
            if v > frac * vnom + 1e-6:
                rail = a.net if rails.get(a.net) else b.net
                erro(comp.ref, f"Sobretensão: a bobina de {_vg(vnom)} do {comp.ref} fica com {_vg(v)} ({rail.lstrip('/')}) quando liga, "
                               f"acima do máximo admissível ({_vg(frac * vnom)}, {frac * 100:.0f} % da nominal).")
    return avisos


# --- circuito de cada GPIO --------------------------------------------------------

_SIMULA = {"resistencia", "bobine", "fusivel", "led", "diodo", "npn", "pnp", "nmos", "pmos", "opto", "rele"}


@dataclass
class Circuito:
    gpio: int
    net: str
    elementos: list = field(default_factory=list)
    nos: list[str] = field(default_factory=list)
    leds: dict[str, Diode] = field(default_factory=dict)
    bobinas: dict[str, tuple[Resistor, Reconhecido]] = field(default_factory=dict)
    transistores: dict[str, tuple[BJT, Reconhecido]] = field(default_factory=dict)
    nao_reconhecidos: set[str] = field(default_factory=set)


def _build(nl: Netlist, bib: Biblioteca, start: list[str], rails: dict[str, float], mcu_ref: str, pior: bool) -> Circuito:
    """Junta tudo o que está ligado às nets de `start`, parando nos rails e no MCU."""
    circ = Circuito(-1, start[0] if start else "")
    nets, seen_comp = set(), set()
    queue = [n for n in start if n and n not in rails]
    nets.update(queue)
    while queue:
        net = queue.pop()
        for comp, _pin in nl.members(net):
            if comp.ref in seen_comp or comp.ref == mcu_ref:
                continue
            r = bib.identificar(comp)
            if r is None:
                circ.nao_reconhecidos.add(comp.ref)
                continue
            if r.tipo not in _SIMULA or nao_montado(comp):
                continue
            seen_comp.add(comp.ref)
            els = _elements(comp, r, pior)
            for el in els:
                circ.elementos.append(el)
                for attr in ("a", "b", "k", "c", "e", "d", "g", "s"):
                    nn = getattr(el, attr, None)
                    if isinstance(nn, str) and nn and nn not in rails and nn not in nets:
                        nets.add(nn)
                        queue.append(nn)
            if r.tipo == "led":
                circ.leds[comp.ref] = els[0]
            elif r.tipo == "rele" and els:
                circ.bobinas[comp.ref] = (els[0], r)
            elif r.tipo in ("npn", "pnp"):
                for el in els:
                    circ.transistores[el.ref] = (el, r)
            elif r.tipo == "opto":
                circ.transistores[comp.ref + ":saida"] = (els[1], r)
    circ.nos = sorted(nets)
    return circ


def _elements(comp, r: Reconhecido, pior: bool) -> list:
    e = r.peca.eletrico
    t = r.tipo
    pins = list(comp.pins.values())
    if t == "resistencia":
        v = valor_si(comp.value)
        if v is None or len(pins) != 2 or not pins[0].net or not pins[1].net:
            return []
        return [Resistor(comp.ref, pins[0].net, pins[1].net, v)]
    if t in ("bobine", "fusivel"):
        if len(pins) != 2 or not pins[0].net or not pins[1].net:
            return []
        return [Resistor(comp.ref, pins[0].net, pins[1].net, e.get("r_ohm", 0.1))]
    if t in ("led", "diodo"):
        a, k = r.pino("anodo"), r.pino("catodo")
        if not a or not k or not a.net or not k.net:
            return []
        if t == "led":
            cor = _led_colour(comp.value)
            vf = e.get("vf_por_cor", {}).get(cor, 2.0)
        else:
            vf = e.get("vf_v", 0.7)
        return [Diode(comp.ref, a.net, k.net, vf, e.get("if_a", 0.01), e.get("n", 1.9))]
    if t in ("npn", "pnp"):
        out = []
        units = r.unidades()
        for i, u in enumerate(units):
            c, b, em = u.get("c"), u.get("b"), u.get("e")
            if c and b and em and c.net and b.net and em.net:
                name = comp.ref if len(units) == 1 else f"{comp.ref}.{i + 1}"
                beta = e.get("hfe_min" if pior else "hfe", 100)
                out.append(BJT(name, c.net, b.net, em.net, beta, e.get("vbe_v", 0.65), pnp=t == "pnp"))
        return out
    if t in ("nmos", "pmos"):
        d, g, s = r.pino("d"), r.pino("g"), r.pino("s")
        if d and g and s and d.net and g.net and s.net:
            return [Mosfet(comp.ref, d.net, g.net, s.net, e.get("vgs_th_v", 2.0), e.get("vgs_on_v", 4.5), e.get("rds_on_ohm", 0.5), pmos=t == "pmos")]
        return []
    if t == "opto":
        a, k, c, em = r.pino("anodo"), r.pino("catodo"), r.pino("coletor"), r.pino("emissor")
        if not all(p is not None and p.net for p in (a, k, c, em)):
            return []
        led = Diode(comp.ref + ":led", a.net, k.net, e.get("vf_v", 1.2), e.get("if_a", 0.02), e.get("n", 1.8))
        ctr = e.get("ctr_min" if pior else "ctr", 1.0)
        # Fototransístor: base interna, só alimentada pela luz do LED.
        q = BJT(comp.ref + ":q", c.net, f"{comp.ref}:base", em.net, 300.0, 0.6, inj=(led, ctr))
        return [led, q]
    if t == "rele":
        a, b = r.pino("bobina_a"), r.pino("bobina_b")
        if a and b and a.net and b.net:
            return [Resistor(comp.ref, a.net, b.net, e.get("r_bobina_ohm", 70))]
    return []


# --- análise ---------------------------------------------------------------------

# Carga de teste numa saída low-side: a bobina está fora da placa e a tensão dela não se sabe;
# chega para ver se o transístor a puxa à massa.
V_CARGA_EXT, R_CARGA_EXT = 12.0, 1000.0

@dataclass
class Resultado:
    rails: dict[str, float]
    avisos: list[Aviso]
    # estado por GPIO e nível: {gpio: {0: {ref: {...}}, 1: {...}, "z": {...}}} ("z" = pino solto)
    estados: dict[int, dict[int | str, dict[str, dict]]] = field(default_factory=dict)
    sempre: dict[str, dict] = field(default_factory=dict)  # periféricos sem GPIO (LED de alimentação)
    # consumo por GPIO e nível ("0", "1", "z" = entrada/solto): {rail: A}, e "_gpio" = A que o pino dá
    consumo: dict[int, dict[str, dict[str, float]]] = field(default_factory=dict)
    consumo_fixo: dict[str, float] = field(default_factory=dict)  # LEDs de alimentação e afins


def _gpio_drive(nl: Netlist, bib: Biblioteca, mcu_ref: str) -> dict:
    comp = nl.components.get(mcu_ref)
    r = bib.identificar(comp) if comp else None
    e = r.peca.eletrico if r else {}
    return {"v": e.get("v_io_v", 3.3), "r": e.get("r_saida_ohm", 25.0), "i_rec": e.get("i_rec_a", 0.02), "i_max": e.get("i_max_a", 0.04),
            "v_max": e.get("v_max_pino_v")}


def _state_of(circ: Circuito, ctx: _Ctx) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for ref, d in circ.leds.items():
        out[ref] = {"i_a": d.corrente(ctx)}
    for ref, (res, r) in circ.bobinas.items():
        v = abs(ctx.v(res.a) - ctx.v(res.b))
        out[ref] = {"v_bobina": v, "i_a": v / res.r}
    for ref, (q, r) in circ.transistores.items():
        ic, ib = q.correntes(ctx)
        vce = abs(ctx.v(q.c) - ctx.v(q.e))
        out[ref] = {"ic_a": abs(ic), "ib_a": abs(ib), "vce": vce}
    return out


def _saidas_low_side(nl: Netlist, amb: Ambiente, g: int, rails: dict[str, float]) -> dict[str, str]:
    """Saídas do GPIO `g` que puxam à massa uma carga de fora da placa (ex.: a bobina de um
    contactor): ref do periférico -> net do pino do conector."""
    out = {}
    for p in amb.perifericos:
        if p.gpio != g or p.detalhes.get("saida") != "low-side" or p.detalhes.get("avaria"):
            continue
        ref, _, num = p.conector.partition(".")
        pino = nl.components[ref].pins.get(num) if ref in nl.components else None
        if pino is not None and pino.net and pino.net not in rails:
            out[p.ref] = pino.net
    return out


def analyse(nl: Netlist, bib: Biblioteca, amb: Ambiente) -> Resultado:
    rails, avisos, _ = power_tree(nl, bib, amb)
    avisos[:0] = sobretensoes(nl, bib, amb, rails)  # primeiro: explicam os outros erros (térmica, correntes)
    res = Resultado(rails, avisos)
    if amb.mcu is None:
        return res
    mcu_ref = amb.mcu.ref
    drive = _gpio_drive(nl, bib, mcu_ref)
    mcu = nl.components[mcu_ref]
    gpio_net = {g: mcu.pins[num].net for num, g in amb.mcu.gpio_por_pino.items() if num in mcu.pins and mcu.pins[num].net}

    # Alimentação do MCU.
    if not amb.alimentacao and _supply_known(rails):
        r = bib.identificar(mcu)
        vmin = (r.peca.eletrico.get("v_min_alim_v") if r else None) or 3.0
        sup = r.pino("alimentacao") if r else None
        if sup is not None and sup.net:
            v = rails.get(sup.net)
            if v is None or v < vmin:
                msg = f"O {mcu_ref} recebe {_fmt_v(v or 0)} em {sup.net.lstrip('/')} e precisa de pelo menos {_fmt_v(vmin)}."
                avisos.append(Aviso("erro", msg, [mcu_ref], "alimentacao"))
                amb.alimentacao = msg

    gpios = sorted({p.gpio for p in amb.perifericos if p.gpio >= 0})
    for g in gpios:
        net = gpio_net.get(g)
        if not net:
            continue
        est: dict[int | str, dict[str, dict]] = {}
        saidas = _saidas_low_side(nl, amb, g, rails)
        for pior in (False, True):
            circ = _build(nl, bib, [net, *saidas.values()], rails, mcu_ref, pior)
            circ.gpio = g
            cargas = [Source(f"carga:{ref}", n, V_CARGA_EXT, R_CARGA_EXT) for ref, n in saidas.items()]
            guess = None
            for nivel in (0, 1, "z"):  # "z": o pino solto (entrada, ou o chip em reset)
                src = Source(f"GPIO{g}", net, drive["v"] * nivel, drive["r"]) if nivel != "z" else None
                ctx, ok = solve(circ.elementos + cargas + ([src] if src else []), circ.nos, rails, guess)
                st = _state_of(circ, ctx)
                for c in cargas:  # saída low-side: o transístor puxa a carga à massa?
                    st[c.ref.removeprefix("carga:")] = {"conduz": ctx.v(c.net) < V_CARGA_EXT / 2, "v_saida": ctx.v(c.net)}
                i_pino = src.corrente(ctx) if src else 0.0
                st[f"GPIO{g}"] = {"i_a": i_pino, "convergiu": ok}
                if not pior:
                    res.consumo.setdefault(g, {})[str(nivel)] = {**correntes_rails(circ.elementos, ctx), "_gpio": i_pino}
                    est[nivel] = st
                else:
                    for ref, d in st.items():
                        est[nivel].setdefault(ref, {})["pior"] = d
                guess = {n: ctx.v(n) for n in circ.nos}
        res.estados[g] = est
        _check_gpio(g, est, drive, avisos)

    # LEDs sem GPIO (alimentação): circuito só com os rails.
    for p in amb.perifericos:
        if p.gpio == -1 and p.tipo == "led":
            comp = nl.components.get(p.ref)
            if comp is None:
                continue
            circ = _build(nl, bib, [q.net for q in comp.pins.values() if q.net], rails, mcu_ref, False)
            ctx, ok = solve(circ.elementos, circ.nos, rails)
            st = _state_of(circ, ctx)
            if p.ref in st:
                res.sempre[p.ref] = st[p.ref]
                por_rail = correntes_rails(circ.elementos, ctx)
                for rail, i in por_rail.items():
                    res.consumo_fixo[rail] = res.consumo_fixo.get(rail, 0.0) + i
                if por_rail:
                    rail = max(por_rail, key=por_rail.get)
                    res.sempre[p.ref]["rail"] = rail
                    res.sempre[p.ref]["v_min"] = _v_min_led(circ, p.ref, rails, rail, _i_visivel(bib, comp))
    return res


def _i_visivel(bib: Biblioteca, comp) -> float:
    r = bib.identificar(comp)
    return (r.peca.eletrico.get("i_visivel_a") if r else None) or 5e-4


def _v_min_led(circ: Circuito, ref: str, rails: dict[str, float], rail: str, vis: float) -> float | None:
    """Tensão mais baixa do `rail` com que o LED de alimentação ainda se vê aceso.

    Os outros rails descem na mesma proporção (sem fonte, a placa toda fica sem tensão).
    None se nem com a tensão nominal acende.
    """
    v_nom = rails.get(rail)
    if not v_nom or v_nom <= 0:
        return None
    def corrente(k: float) -> float:
        ctx, _ = solve(circ.elementos, circ.nos, {n: v * k for n, v in rails.items()})
        return _state_of(circ, ctx)[ref]["i_a"]

    if corrente(1.0) < vis:
        return None
    baixo, alto = 0.0, 1.0
    for _ in range(20):
        meio = (baixo + alto) / 2
        if corrente(meio) >= vis:
            alto = meio
        else:
            baixo = meio
    return round(alto * v_nom, 3)


def _supply_known(rails: dict[str, float]) -> bool:
    return any(v > 0 for v in rails.values())


def _fmt_v(v: float) -> str:
    return f"{v:.2f} V".replace(".", ",")


def _fmt_ma(i: float) -> str:
    return f"{i * 1000:.1f} mA".replace(".", ",")


def _check_gpio(g: int, est, drive, avisos: list[Aviso]):
    for nivel in (0, 1):
        i_s = est[nivel].get(f"GPIO{g}", {}).get("i_a", 0.0)
        i = abs(i_s)
        verbo = "fornece" if i_s > 0 else "absorve"
        if i > drive["i_max"]:
            avisos.append(Aviso("erro", f"GPIO{g} a {nivel}: o pino {verbo} {_fmt_ma(i)}, acima do máximo do ESP32 ({_fmt_ma(drive['i_max'])}).", [], "eletrico"))
        elif i > drive["i_rec"]:
            avisos.append(Aviso("aviso", f"GPIO{g} a {nivel}: o pino {verbo} {_fmt_ma(i)}, acima do recomendado ({_fmt_ma(drive['i_rec'])}).", [], "eletrico"))


def apply(amb: Ambiente, nl: Netlist, bib: Biblioteca, res: Resultado) -> None:
    """Passa os resultados elétricos para os periféricos e gera os avisos."""
    avisos = res.avisos
    for p in amb.perifericos:
        if p.detalhes.get("avaria") or p.tipo in ("botao", "interruptor", "entrada", "reset"):
            continue
        if p.gpio == -1 and p.tipo == "led" and p.ref in res.sempre:
            d = res.sempre[p.ref]
            i = d["i_a"]
            p.detalhes["eletrico"] = {"i_ma": round(i * 1000, 2)}
            if d.get("rail"):  # a simulação apaga-o quando este rail desce abaixo de v_min
                p.detalhes["eletrico"].update(rail=d["rail"], v_min=d.get("v_min"))
            vis = _i_visivel(bib, nl.components[p.ref])
            if i < vis:
                p.ativo = "nunca"
                avisos.append(Aviso("erro", f"{p.ref} (LED de alimentação) não acende: passam só {_fmt_ma(i)}.", [p.ref], "eletrico"))
            continue
        if p.gpio < 0 or p.gpio not in res.estados:
            continue
        est = res.estados[p.gpio]
        alvo = p.detalhes.get("rele") if p.tipo == "carga" else p.ref
        low_side = p.detalhes.get("saida") == "low-side"
        comp = nl.components.get(alvo)
        r = bib.identificar(comp) if comp is not None else None
        if alvo not in est[0] or (r is None and not low_side):
            continue
        on, on_pior, info = {}, {}, {}
        for nivel in (0, 1, "z"):
            d = est[nivel][alvo]
            if low_side:
                on[nivel], on_pior[nivel] = d["conduz"], d.get("pior", d)["conduz"]
                info[nivel] = {"v_saida": round(d["v_saida"], 2)}
            elif r.tipo == "rele":
                e = r.peca.eletrico
                vnom = e.get("v_bobina_v", 5.0)
                on[nivel] = d["v_bobina"] >= e.get("operar", 0.75) * vnom
                on_pior[nivel] = d.get("pior", d)["v_bobina"] >= e.get("operar", 0.75) * vnom
                info[nivel] = {"v_bobina": round(d["v_bobina"], 2), "i_bobina_ma": round(d["i_a"] * 1000, 1)}
            else:  # LED
                vis = r.peca.eletrico.get("i_visivel_a", 5e-4)
                on[nivel] = d["i_a"] >= vis
                on_pior[nivel] = d.get("pior", d)["i_a"] >= vis
                info[nivel] = {"i_ma": round(d["i_a"] * 1000, 2)}
        if on[0] == on[1]:
            novo = "sempre" if on[0] else "nunca"
        else:
            novo = "alto" if on[1] else "baixo"
        # "solto": ligado com o pino solto. É o que se vê até o firmware o pôr como saída.
        p.detalhes["eletrico"] = {str(n): info[n] for n in info} | {"solto": on["z"]}
        if low_side:
            _avisos_low_side(p, novo, on["z"], avisos)
            p.ativo = novo
            continue
        if novo != p.ativo and p.tipo != "carga":
            if novo == "nunca":
                msg = _never_msg(p, r, est, info)
                avisos.append(Aviso("erro", msg, [p.ref], "eletrico"))
            elif novo == "sempre":
                avisos.append(Aviso("erro", f"{p.ref} fica sempre ligado, qualquer que seja o nível do GPIO{p.gpio}.", [p.ref], "eletrico"))
        if on["z"] and novo in ("alto", "baixo") and p.tipo != "carga":
            rele = r.tipo == "rele"
            avisos.append(Aviso("aviso" if rele else "info",
                                f"{p.ref} {'fecha' if rele else 'acende'} com o GPIO{p.gpio} solto: está ligado desde que a placa "
                                "arranca até o firmware pôr o pino como saída, e com o chip em reset."
                                + (" Se não é de propósito, falta uma resistência que o mantenha desligado." if rele else ""),
                                [p.ref], "eletrico"))
        p.ativo = novo
        # Pior caso (peças no limite da datasheet): continua a comutar?
        if novo in ("alto", "baixo") and p.tipo != "carga":
            n_on = 1 if novo == "alto" else 0
            if not on_pior[n_on]:
                limites = _limits_text(nl, bib, est, n_on)
                avisos.append(
                    Aviso(
                        "aviso",
                        f"{p.ref} funciona com valores típicos, mas pode não {'fechar' if r.tipo == 'rele' else 'acender'} com peças no limite da datasheet ({limites}).",
                        [p.ref],
                        "eletrico",
                    )
                )
        if r.tipo == "led" and novo in ("alto", "baixo"):
            n_on = 1 if novo == "alto" else 0
            i = est[n_on][alvo]["i_a"]
            imax = r.peca.eletrico.get("if_max_a", 0.025)
            if i > imax:
                avisos.append(Aviso("erro", f"{p.ref}: passam {_fmt_ma(i)} no LED, acima do máximo ({_fmt_ma(imax)}).", [p.ref], "eletrico"))
    # Transístores acima da corrente máxima.
    vistos = set()
    for g, est in res.estados.items():
        for nivel in (0, 1):
            for ref, d in est[nivel].items():
                if "ic_a" not in d or ref in vistos:
                    continue
                comp = nl.components.get(ref.split(".")[0].split(":")[0])
                r = bib.identificar(comp) if comp is not None else None
                if r is None:
                    continue
                imax = r.peca.eletrico.get("ic_max_a")
                if imax and d["ic_a"] > imax:
                    vistos.add(ref)
                    avisos.append(Aviso("erro", f"{ref}: corrente de coletor {_fmt_ma(d['ic_a'])}, acima do máximo ({_fmt_ma(imax)}).", [comp.ref], "eletrico"))


def _avisos_low_side(p, novo: str, solto: bool, avisos: list[Aviso]) -> None:
    """Saída para uma carga de fora (contactor, bobina): o transístor puxa-a mesmo à massa?"""
    nome = f"{p.ref} ({p.detalhes.get('nome', '')}, {p.detalhes.get('driver', 'transístor')})"
    if novo == "nunca":
        avisos.append(Aviso("erro", f"{nome}: a saída nunca puxa a carga à massa, qualquer que seja o nível do GPIO{p.gpio}. "
                            "Confirma a ligação do transístor à massa e à porta ou base.", [p.ref.split(".")[0]], "eletrico"))
    elif novo == "sempre":
        avisos.append(Aviso("erro", f"{nome}: a saída fica sempre a conduzir, qualquer que seja o nível do GPIO{p.gpio}.",
                            [p.ref.split(".")[0]], "eletrico"))
    elif solto:
        avisos.append(Aviso("aviso", f"{nome}: a saída conduz com o GPIO{p.gpio} solto; a carga liga-se logo que a placa arranca, antes "
                            "do firmware, e com o chip em reset. Se não é de propósito, falta uma resistência que mantenha o "
                            "transístor cortado.", [p.ref.split(".")[0]], "eletrico"))


def _never_msg(p, r, est, info) -> str:
    if r.tipo == "rele":
        v = max(info[0]["v_bobina"], info[1]["v_bobina"])
        vnom = r.peca.eletrico.get("v_bobina_v", 5.0)
        return (
            f"{p.ref} nunca fecha: a bobina chega no máximo a {_fmt_v(v)} e precisa de {_fmt_v(r.peca.eletrico.get('operar', 0.75) * vnom)} "
            f"({int(r.peca.eletrico.get('operar', 0.75) * 100)} % de {vnom:g} V)."
        )
    i = max(info[0]["i_ma"], info[1]["i_ma"])
    return f"{p.ref} nunca acende: passam no máximo {str(i).replace('.', ',')} mA."


def _limits_text(nl, bib, est, nivel) -> str:
    partes = []
    for ref, d in est[nivel].items():
        if "ic_a" in d and "pior" in d:
            comp = nl.components.get(ref.split(".")[0].split(":")[0])
            r = bib.identificar(comp) if comp is not None else None
            if r is None:
                continue
            e = r.peca.eletrico
            if r.tipo == "opto":
                partes.append(f"CTR mínimo do {comp.ref} {int(e.get('ctr_min', 0.5) * 100)} %")
            elif "hfe_min" in e:
                partes.append(f"hFE mínimo do {comp.ref} {e['hfe_min']}")
    return ", ".join(dict.fromkeys(partes)) or "valores mínimos"


def resumo_texto(p) -> str:
    """Linha curta com os números elétricos de um periférico (para o terminal)."""
    e = p.detalhes.get("eletrico") or {}
    if not e:
        return ""
    if "i_ma" in e:
        return f"{e['i_ma']:.1f} mA".replace(".", ",")
    on = "1" if p.ativo == "alto" else "0"
    d = e.get(on, {})
    if "v_bobina" in d:
        return f"bobina {d['v_bobina']:.2f} V, {d['i_bobina_ma']:.0f} mA".replace(".", ",")
    if "i_ma" in d:
        return f"{d['i_ma']:.1f} mA".replace(".", ",")
    return ""
