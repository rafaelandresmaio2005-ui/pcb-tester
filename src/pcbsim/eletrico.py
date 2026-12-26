"""Modelo elétrico DC da placa, com os valores da biblioteca de peças.

1. Árvore de alimentação (`alimentacao.py`): fontes nos conectores, reguladores, fusíveis,
   interruptores e transístores em série dão a tensão de cada rail. Um rail sem fonte não tem tensão.
2. Para cada GPIO que comanda periféricos, monta o circuito ligado a esse GPIO
   (resistências, LEDs, díodos, optoacopladores, transístores, bobinas de relé)
   e resolve-o com o GPIO a 0 e a 1 (análise nodal com Newton-Raphson).
3. Daí sai o estado real de cada periférico (o relé só fecha se a bobina tiver
   tensão para operar) e as verificações: corrente no LED e no GPIO, transístor
   que não satura, relé que não fecha com as peças no limite da datasheet.
4. Um LED ou relé com mais do que um comando (dois GPIO, um interruptor, uma alimentação
   que se liga) experimenta-se com a solução DC da placa inteira (`dc.py`) nas várias
   combinações e, na simulação, segue-a (`ativo = "circuito"`).

Corre uma vez ao preparar a simulação; durante a simulação usa-se a tabela.
"""

from __future__ import annotations

import itertools
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

from .biblioteca import Biblioteca, Reconhecido, _natural, nao_montado, so_montadas, textos_valor, valor_de
from .board import Ambiente, Aviso, Periferico, _supply_voltage, cor_do_led, nome_familia, nome_gpio
from .netlist import Netlist
from .nomes import e_massa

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
    vz: float = 0.0  # zener: tensão inversa em que conduz `iz` (0 = não conduz ao contrário)
    iz: float = 0.005

    def __post_init__(self):
        self.nvt = self.n * VT
        self.Is = self.i_ref / (math.exp(min(self.vf / self.nvt, 700)) - 1)

    def i_and_g(self, vd: float):
        e, de = _lexp(vd / self.nvt)
        i, g = self.Is * (e - 1), self.Is * de / self.nvt
        if self.vz:
            e, de = _lexp(-(vd + self.vz) / VT)
            i, g = i - self.iz * e, g + self.iz * de / VT
        return i, g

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
class FonteCorrente:
    """Regulador de corrente de dois terminais (AL5809): passa `i` de `a` para `b` com pelo menos `v_min` entre os dois;
    com menos passa menos, e ao contrário nada."""

    ref: str
    a: str
    b: str
    i: float
    v_min: float = 2.5

    def _i_e_g(self, v: float) -> tuple[float, float]:
        if v <= 0:
            return GMIN * v, GMIN
        t = math.tanh(3 * v / self.v_min)  # tanh(3) = 0,995
        return self.i * t, 3 * self.i / self.v_min * (1 - t * t) + GMIN

    def stamp(self, c: _Ctx, F, J):
        i, g = self._i_e_g(c.v(self.a) - c.v(self.b))
        _add(F, J, c.idx, self.a, i, [(self.a, g), (self.b, -g)])
        _add(F, J, c.idx, self.b, -i, [(self.a, -g), (self.b, g)])

    def corrente(self, c: _Ctx) -> float:
        return self._i_e_g(c.v(self.a) - c.v(self.b))[0]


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
    return {n: F[i] for n, i in idx.items() if not e_massa(n) and abs(F[i]) > 1e-9}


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


# --- sobretensões ----------------------------------------------------------------

_DESTRUIDO = " Na placa real fica destruído; a simulação continua como se aguentasse."


def _vg(v: float) -> str:
    """48 -> '48 V', 3.6 -> '3,6 V' (limites e tensões dos rails, sem casas a mais)."""
    return f"{round(v, 3):g} V".replace(".", ",")


def sobretensoes(nl: Netlist, bib: Biblioteca, amb: Ambiente, rails: dict[str, float]) -> list[Aviso]:
    """Peças acima do máximo absoluto da ficha (pior caso: os rails sem carga). São erros.

    - MCU: alimentação (`v_max_alim_v`) e GPIOs ligados diretamente a um rail (`v_max_pino_v`);
    - reguladores: entrada (`v_max_entrada_v`, por peça: `Reconhecido.limite`);
    - outros CIs com pino `vcc` (555, ampops, comparadores, lógica...): `v_max_alim_v`, contra o `gnd` ou o `vee`;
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
        elif (vmax := r.limite("v_max_alim_v")) and (pin := r.pino("vcc")) is not None and pin.net in rails:
            baixo = r.pino("gnd") or r.pino("vee")
            v = rails[pin.net] - (rails.get(baixo.net, 0.0) if baixo is not None else 0.0)
            if v > vmax + 1e-6:
                erro(comp.ref, f"Sobretensão: o {comp.ref} ({comp.value or r.peca.id}) recebe {_vg(v)} na alimentação "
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

_SIMULA = {"resistencia", "bobine", "fusivel", "led", "diodo", "npn", "pnp", "nmos", "pmos", "opto", "rele", "potenciometro", "fonte_corrente"}
CURSOR = 0.5  # onde está o cursor de um potenciómetro da placa, a contar do pino 3 (suposto: a meio)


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


# 1N4728 a 1N4764 (1 W), por ordem; a corrente de teste é a de 0,25 W (76 mA no 1N4728A, 49 mA no 1N4733A).
_VZ_1N47 = (3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1, 10, 11, 12, 13, 15, 16, 18, 20, 22, 24, 27, 30, 33, 36, 39, 43, 47, 51, 56,
            62, 68, 75, 82, 91, 100)


def zener(comp, r: Reconhecido | None = None) -> tuple[float, float] | None:
    """(tensão nominal, corrente a que se mede) de um zener, pelo valor ou MPN: BZX84C3V3, BZT52C12, 1N4733A, "5V1",
    "12V". Uma ficha pode dizê-las (`vz_v`, `iz_a`: uma referência LM4040). None se não se consegue ler."""
    if r is not None and (vz := r.limite("vz_v")):
        return vz, r.limite("iz_a") or 0.005
    for t in textos_valor(comp):
        if m := re.search(r"1N47([2-6]\d)", t, re.I):
            k = int(m[1]) - 28
            if 0 <= k < len(_VZ_1N47):
                return float(_VZ_1N47[k]), 0.25 / _VZ_1N47[k]
        m = re.search(r"(\d+)V(\d+)", t, re.I) or re.search(r"(?:BZ[XTVDG]\d+|MM\dZ|MMBZ|PDZ|PZU|UDZ[SV]?|TFZ|HZ)-?[A-D]?(\d+)()", t, re.I) \
            or re.search(r"(\d+(?:[.,]\d+)?)()\s*V\b", t, re.I)
        if m:
            vz = float(f"{m[1]}.{m[2]}" if m[2] else m[1].replace(",", "."))
            if vz > 0:
                return vz, 0.005
    return None


def _elements(comp, r: Reconhecido, pior: bool) -> list:
    e = r.peca.eletrico
    t = r.tipo
    pins = list(comp.pins.values())
    if t == "resistencia":
        v, lados = valor_de(comp, "R"), r.terminais()
        if v is None or lados is None or not lados[0].net or not lados[1].net:
            return []
        return [Resistor(comp.ref, lados[0].net, lados[1].net, v)]
    if t == "potenciometro":
        v, a, cursor, b = valor_de(comp, "R"), r.pino("a"), r.pino("cursor"), r.pino("b")
        if v is None or cursor is None or not cursor.net:
            return []
        lados = ((":a", a, 1 - CURSOR), (":b", b, CURSOR))
        return [Resistor(comp.ref + nome, p.net, cursor.net, max(v * parte, 1e-3)) for nome, p, parte in lados if p is not None and p.net]
    if t in ("bobine", "fusivel"):
        lados = r.terminais()
        if lados is None or not lados[0].net or not lados[1].net:
            return []
        return [Resistor(comp.ref, lados[0].net, lados[1].net, e.get("r_ohm", 0.1))]
    if t == "fonte_corrente":
        a, b, i = r.pino("entrada"), r.pino("saida"), r.limite("i_a")
        return [FonteCorrente(comp.ref, a.net, b.net, i, e.get("v_min_v", 2.5))] if i and a and b and a.net and b.net else []
    if t in ("led", "diodo"):
        vf = e.get("vf_por_cor", {}).get(cor_do_led(comp), 2.0) if t == "led" else e.get("vf_v", 0.7)
        # Num par (BAT54C, BAV99) o segundo díodo é o "D1:2".
        vz, iz = zener(comp, r) or (0.0, 0.005) if e.get("zener") else (0.0, 0.005)
        return [Diode(comp.ref if i == 0 else f"{comp.ref}:{i + 1}", u["anodo"].net, u["catodo"].net, vf, e.get("if_a", 0.01), e.get("n", 1.9), vz, iz)
                for i, u in enumerate(r.unidades()) if u.get("anodo") and u.get("catodo") and u["anodo"].net and u["catodo"].net]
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
        return [Mosfet(comp.ref if i == 0 else f"{comp.ref}:{i + 1}", u["d"].net, u["g"].net, u["s"].net, e.get("vgs_th_v", 2.0), e.get("vgs_on_v", 4.5),
                       e.get("rds_on_ohm", 0.5), pmos=t == "pmos")  # num duplo, o segundo é o "Q1:2"
                for i, u in enumerate(r.unidades()) if all(u.get(x) is not None and u[x].net for x in "dgs")]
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

# Carga de teste numa saída de um conector: a bobina está fora da placa e a tensão dela não se sabe; chega
# para ver se o transístor a puxa à massa (low-side) ou lhe dá a alimentação (high-side).
V_CARGA_EXT, R_CARGA_EXT = 12.0, 1000.0
V_HIGH_SIDE = 1.5  # V na carga à massa a partir dos quais uma saída high-side está ligada
COMANDOS_PERTO = 4  # comandos de que se experimentam todas as combinações; os outros, um de cada vez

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
    arvore: object = None  # alimentacao.Arvore
    comandos: dict[str, list] = field(default_factory=dict)  # periférico com mais do que um comando -> GPIO e interruptores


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


R_FONTE_SUPOSTA = 0.1  # Ω: a fonte de uma alimentação em falta, para ver o que ela explica
SAIDAS = {"low-side": V_CARGA_EXT, "high-side": 0.0}  # saída de um transístor num conector -> para onde vai a carga


def net_da_saida(nl: Netlist, p: Periferico) -> str:
    """A net do pino do conector de uma saída com transístor (low-side ou high-side); "" se não é uma."""
    if p.detalhes.get("saida") not in SAIDAS or p.detalhes.get("avaria"):
        return ""
    ref, _, num = p.conector.partition(".")
    pino = nl.components[ref].pins.get(num) if ref in nl.components else None
    return pino.net if pino is not None and pino.net else ""


def _saidas_com_carga(nl: Netlist, amb: Ambiente, g: int, rails: dict[str, float]) -> dict[str, tuple[str, float]]:
    """Saídas do GPIO `g` que ligam uma carga de fora da placa (ex.: a bobina de um contactor):
    ref do periférico -> (net do pino do conector, tensão do outro lado da carga)."""
    return {p.ref: (net, SAIDAS[p.detalhes["saida"]]) for p in amb.perifericos
            if p.gpio == g and (net := net_da_saida(nl, p)) and net not in rails}


def _conduz(v: float, v_carga: float) -> bool:
    """A saída liga a carga, com `v` no pino do conector? Low-side: puxa-o à massa; high-side: dá-lhe tensão."""
    return v < v_carga / 2 if v_carga > 0 else v > V_HIGH_SIDE


def saida_liga(p: Periferico, sol) -> bool:
    """Uma saída que segue o circuito (`detalhes["net_saida"]`), na solução com a carga de teste no pino."""
    return _conduz(sol.nets.get(p.detalhes["net_saida"]) or 0.0, SAIDAS[p.detalhes["saida"]])


def _comandos_das_saidas(nl: Netlist, amb: Ambiente, placa) -> dict[str, list]:
    """Quem manda em cada LED, relé e saída com transístor.

    Os que a análise da placa não ligou a um GPIO (`ativo = "circuito"`: um P-MOSFET ou um PNP do lado da
    alimentação, um interruptor) e em que só manda um GPIO passam a segui-lo. Devolve os que têm mais do que
    um comando: o `apply` vê se seguem o pino ou o circuito."""
    from .dc import _nets_de

    varios: dict[str, list] = {}
    for p in amb.perifericos:
        saida = net_da_saida(nl, p)
        if p.detalhes.get("avaria") or not (saida or p.local == "placa" and p.tipo in ("led", "rele")):
            continue
        cmd = placa.comandos([saida] if saida else [n for el in placa.elementos.get(p.ref, []) for n in _nets_de(el)], rails=True)
        outros = [c for c in cmd.lista if c != p.gpio]
        if p.gpio < 0 and p.ativo == "circuito" and len(outros) == 1 and isinstance(outros[0], int):
            p.gpio, p.ativo = outros[0], "alto"  # o nível certo vê-se no `apply`
        elif outros:
            varios[p.ref] = cmd.lista
    for p in amb.perifericos:  # a carga nos contactos segue o relé
        rele = next((q for q in amb.perifericos if q.tipo == "rele" and q.ref == p.detalhes.get("rele")), None) if p.tipo == "carga" else None
        if rele is not None and p.gpio == -1 and rele.gpio >= 0:
            p.gpio, p.ativo = rele.gpio, "alto"
    return varios


def _sem_os_pinos_da_ficha(nl: Netlist, bib: Biblioteca) -> list[Aviso]:
    """Peças que se reconhecem, mas com pinos que a ficha não conhece: ficam fora do circuito. E os relés de que
    só se pode supor a tensão da bobina."""
    out = []
    for comp in sorted(so_montadas(nl).components.values(), key=lambda c: _natural(c.ref)):
        r = bib.identificar(comp)
        falta = r.em_falta() if r is not None else []
        if not falta:
            if r is not None and r.peca.eletrico.get("bobina_suposta"):
                e = r.peca.eletrico
                out.append(Aviso("info", f"{comp.ref} ({comp.value}): o valor não diz a tensão da bobina. Suponho um relé de {e['v_bobina_v']:g} V, pela "
                                 f"alimentação dele, com uma bobina de {e['r_bobina_ohm']:.0f} Ω.", [comp.ref], "biblioteca"))
            continue
        pinos = ", ".join(f"{p.number} «{p.name}»" if p.name else str(p.number) for p in list(comp.pins.values())[:8])
        out.append(Aviso("aviso", f"{comp.ref} ({comp.value}): a ficha {r.peca.id} não diz qual é o pino de {_e(falta)} nesta peça, que tem "
                         f"{'só os pinos' if comp.pins else 'nenhum pino'} {pinos}".rstrip() + ". Fica fora da simulação: falta uma ficha com os números dos pinos.",
                         [comp.ref], "sem pinos"))
    return out


def _e(nomes: list[str]) -> str:
    """['base', 'coletor', 'emissor'] -> 'base, coletor e emissor'."""
    return " e ".join([", ".join(nomes[:-1]), nomes[-1]] if len(nomes) > 1 else nomes)


def analyse(nl: Netlist, bib: Biblioteca, amb: Ambiente) -> Resultado:
    from . import alimentacao, dc

    arv = alimentacao.arvore(nl, bib, amb)
    rails, avisos = arv.rails, arv.avisos
    avisos[:0] = sobretensoes(nl, bib, amb, rails)  # primeiro: explicam os outros erros (térmica, correntes)
    avisos += _sem_os_pinos_da_ficha(nl, bib)
    res = Resultado(rails, avisos, arvore=arv)
    amb.em_reset = arv.em_reset
    if amb.mcu is None:
        return res
    if arv.alimentacao and not amb.alimentacao:
        avisos.append(Aviso("erro", arv.alimentacao, [amb.mcu.ref], "alimentacao"))
        amb.alimentacao = arv.alimentacao
    mcu_ref = amb.mcu.ref
    drive = _gpio_drive(nl, bib, mcu_ref)
    mcu = nl.components[mcu_ref]
    gpio_net = {g: mcu.pins[num].net for num, g in amb.mcu.gpio_por_pino.items() if num in mcu.pins and mcu.pins[num].net}

    # Alimentação do MCU.
    if not amb.alimentacao:
        r = bib.identificar(mcu)
        vmin = (r.peca.eletrico.get("v_min_alim_v") if r else None) or 3.0
        sup = r.pino("alimentacao") if r else None
        if sup is not None and sup.net:
            v = rails.get(sup.net)
            if v is None or v < vmin:
                msg = (f"O {mcu_ref} recebe {_fmt_v(v)} em {sup.net.lstrip('/')} e precisa de pelo menos {_fmt_v(vmin)}." if v else
                       f"O {mcu_ref} não recebe tensão em {sup.net.lstrip('/')}: a placa não arranca.")
                avisos.append(Aviso("erro", msg, [mcu_ref], "alimentacao"))
                amb.alimentacao = msg

    res.comandos = _comandos_das_saidas(nl, amb, dc.PlacaDC.construir(nl, bib, amb, rails, arv.ligacoes))
    gpios = sorted({p.gpio for p in amb.perifericos if p.gpio >= 0})
    for g in gpios:
        net = gpio_net.get(g)
        if not net:
            continue
        est: dict[int | str, dict[str, dict]] = {}
        saidas = _saidas_com_carga(nl, amb, g, rails)
        for pior in (False, True):
            circ = _build(nl, bib, [net, *(n for n, _ in saidas.values())], rails, mcu_ref, pior)
            circ.gpio = g
            cargas = [Source(f"carga:{ref}", n, v, R_CARGA_EXT) for ref, (n, v) in saidas.items()]
            guess = None
            for nivel in (0, 1, "z"):  # "z": o pino solto (entrada, ou o chip em reset)
                src = Source(f"GPIO{g}", net, drive["v"] * nivel, drive["r"]) if nivel != "z" else None
                ctx, ok = solve(circ.elementos + cargas + ([src] if src else []), circ.nos, rails, guess)
                st = _state_of(circ, ctx)
                for c in cargas:  # saída com transístor: puxa a carga à massa, ou dá-lhe a alimentação?
                    st[c.ref.removeprefix("carga:")] = {"conduz": _conduz(ctx.v(c.net), c.v), "v_saida": ctx.v(c.net)}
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
        _check_gpio(g, est, drive, avisos, amb.mcu.familia)

    # LEDs sem GPIO (alimentação): circuito só com os rails.
    for p in amb.perifericos:
        if p.gpio == -1 and p.tipo == "led" and p.ativo != "circuito" and p.ref not in res.comandos:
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


def _fmt_v(v: float) -> str:
    return f"{v:.2f} V".replace(".", ",")


def _fmt_ma(i: float) -> str:
    if 5e-8 <= abs(i) < 1e-4:
        return f"{i * 1e6:.1f} µA".replace(".", ",")
    return f"{i * 1000:.1f} mA".replace(".", ",")


def _check_gpio(g: int, est, drive, avisos: list[Aviso], familia: str = "esp32"):
    nome, chip = nome_gpio(familia, g), nome_familia(familia)
    for nivel in (0, 1):
        i_s = est[nivel].get(f"GPIO{g}", {}).get("i_a", 0.0)
        i = abs(i_s)
        verbo = "fornece" if i_s > 0 else "absorve"
        if i > drive["i_max"]:
            avisos.append(Aviso("erro", f"{nome} a {nivel}: o pino {verbo} {_fmt_ma(i)}, acima do máximo do {chip} ({_fmt_ma(drive['i_max'])}).", [], "eletrico"))
        elif i > drive["i_rec"]:
            avisos.append(Aviso("aviso", f"{nome} a {nivel}: o pino {verbo} {_fmt_ma(i)}, acima do recomendado ({_fmt_ma(drive['i_rec'])}).", [], "eletrico"))


def apply(amb: Ambiente, nl: Netlist, bib: Biblioteca, res: Resultado) -> None:
    """Passa os resultados elétricos para os periféricos e gera os avisos. Precisa do `amb.energia` e do
    `amb.dc`, para os periféricos com mais do que um comando."""
    avisos = res.avisos
    if amb.mcu is not None:
        _seguem_o_circuito(amb, nl, bib, res)
    for p in amb.perifericos:
        if p.detalhes.get("avaria") or p.tipo in ("botao", "interruptor", "entrada", "reset") or p.ativo == "circuito":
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
                avisos.append(_falta_alimentacao(p, nl, bib, amb, res)
                              or Aviso("erro", f"{p.ref} (LED de alimentação) não acende: passam só {_fmt_ma(i)}.", [p.ref], "eletrico"))
            continue
        if p.gpio < 0 or p.gpio not in res.estados:
            continue
        est = res.estados[p.gpio]
        alvo = p.detalhes.get("rele") if p.tipo == "carga" else p.ref
        com_carga = p.detalhes.get("saida") in SAIDAS
        comp = nl.components.get(alvo)
        r = bib.identificar(comp) if comp is not None else None
        trans = nl.components.get(p.detalhes.get("driver") or p.detalhes.get("transistor") or "")
        if trans is not None and bib.tipo(trans) is None:
            # O transístor não se simula: fica o que o esquema diz (liga com o GPIO), por verificar.
            avisos.append(Aviso("aviso", f"{p.ref}: comandado pelo {trans.ref} ({trans.value}), que não tem ficha na biblioteca. Supõe-se que "
                                f"liga com o GPIO{p.gpio} a {'0' if p.ativo == 'baixo' else '1'}; não se verifica se a tensão e a corrente chegam.",
                                [p.ref.split(".")[0], trans.ref], "eletrico"))
            continue
        if alvo not in est[0] or (r is None and not com_carga):
            continue
        on, on_pior, info = {}, {}, {}
        for nivel in (0, 1, "z"):
            d = est[nivel][alvo]
            if com_carga:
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
        if com_carga:
            if novo == "nunca" and (falta := _falta_alimentacao(p, nl, bib, amb, res)):
                avisos.append(falta)
            else:
                _avisos_saida(p, novo, on["z"], avisos)
            p.ativo = novo
            continue
        if novo != p.ativo and p.tipo != "carga":
            if novo == "nunca":
                avisos.append(_falta_alimentacao(p, nl, bib, amb, res) or Aviso("erro", _never_msg(p, r, est, info), [p.ref], "eletrico"))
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


def _ligada(placa, p: Periferico, r: Reconhecido | None, saida: str, sol) -> tuple[bool, float]:
    """(ligado?, corrente no LED, tensão na bobina ou no pino da saída) de um periférico numa solução DC."""
    if saida:
        v = sol.nets.get(saida) or 0.0
        return _conduz(v, SAIDAS[p.detalhes["saida"]]), v
    i = sol.componentes.get(p.ref, {}).get("i_a") or 0.0
    if r.tipo == "rele":
        e = r.peca.eletrico
        v = abs(i) * placa._r_bobina(p.ref)
        return v >= e.get("operar", 0.75) * e.get("v_bobina_v", 5.0), v
    return i >= r.peca.eletrico.get("i_visivel_a", 5e-4), i


def _combinacoes(comandos: list):
    """Os estados a experimentar: todas as combinações dos comandos mais perto da peça, com os outros em
    repouso, e depois cada um dos outros. Um GPIO está solto, a 0 ou a 1; um interruptor, aberto ou fechado."""
    estados = lambda c: ("z", "0", "1") if isinstance(c, int) else (False, True)  # noqa: E731
    perto, longe = comandos[:COMANDOS_PERTO], comandos[COMANDOS_PERTO:]
    for valores in itertools.product(*map(estados, perto)):
        yield dict(zip(perto, valores))
    for c in longe:
        for valor in estados(c)[1:]:
            for valores in itertools.product(*(estados(p)[-2:] for p in perto)):
                yield {**dict(zip(perto, valores)), c: valor}


def nomes_comandos(comandos: list) -> str:
    """[4, "SW1"] -> 'o GPIO4 e o SW1'."""
    partes = [f"o GPIO{c}" if isinstance(c, int) else f"o {c}" for c in comandos]
    return " e ".join([", ".join(partes[:-1]), partes[-1]] if len(partes) > 1 else partes)


def _seguem_o_circuito(amb: Ambiente, nl: Netlist, bib: Biblioteca, res: Resultado) -> None:
    """LEDs, relés e saídas em que manda mais do que um GPIO: se o estado não depende só do GPIO deles, seguem
    a solução DC da placa. Dos que não têm GPIO, os que nada acende ou fecha saem do painel, com uma nota (o que
    os comanda não se simula) ou um erro (o circuito está todo na placa)."""
    from . import alimentacao, dc, energia

    en = amb.energia or energia.construir(nl, bib, amb, res)
    sem_fonte = alimentacao.alguma_desligada(amb)
    placa = amb.dc or dc.PlacaDC.construir(nl, bib, amb, res.rails, res.arvore.ligacoes)
    fora: list[Periferico] = []
    for p in amb.perifericos:
        saida = net_da_saida(nl, p)
        lista = res.comandos.get(p.ref, [])
        if p.detalhes.get("avaria") or p.tipo == "carga" or not (lista or p.ativo == "circuito" and p.gpio < 0):
            continue
        if not saida and not (p.local == "placa" and p.tipo in ("led", "rele")):
            continue
        comp = nl.components.get(p.ref)
        r = bib.identificar(comp) if comp is not None else None
        if not saida and (r is None or p.ref not in placa.elementos):
            if p.gpio < 0:
                fora.append(p)
                res.avisos.append(_sem_comando(p, nl, bib, amb, None))
            continue
        carga = {saida: (SAIDAS[p.detalhes["saida"]], R_CARGA_EXT)} if saida else None
        por_nivel: dict[str, set[bool]] = defaultdict(set)
        maior, invertido = 0.0, True
        for estado in _combinacoes(lista):
            sol = en.ensaiar(placa, {c: v for c, v in estado.items() if isinstance(c, int) and v != "z"},
                             {c: v for c, v in estado.items() if isinstance(c, str)}, carga)
            on, valor = _ligada(placa, p, r, saida, sol)
            maior = max(maior, valor)
            por_nivel[estado.get(p.gpio, "z")].add(on)
            if not saida and r.tipo == "led":
                a, k = r.pino("anodo"), r.pino("catodo")
                invertido &= (sol.nets.get(k.net) or 0.0) - (sol.nets.get(a.net) or 0.0) > 1.0
            if any(len(x) == 2 for x in por_nivel.values()):
                break
        vistos = set().union(*por_nivel.values())
        depende = any(len(x) == 2 for x in por_nivel.values())
        if p.gpio >= 0 and not depende:
            continue  # só o GPIO dele é que conta (ou nada): segue o nível do pino
        if vistos == {False} and not sem_fonte:
            fora.append(p)
            if not saida:
                res.avisos.append(_falta_alimentacao(p, nl, bib, amb, res, lista) or _sem_comando(p, nl, bib, amb, placa, maior, invertido))
            continue
        p.ativo = "circuito"
        if saida:
            p.detalhes["net_saida"] = saida
        if lista:
            p.detalhes["comandos"] = nomes_comandos(lista)
        if not saida and r.tipo == "led":
            p.detalhes["i_visivel_a"] = r.peca.eletrico.get("i_visivel_a", 5e-4)
    amb.perifericos = [p for p in amb.perifericos if not any(p is q for q in fora)
                       and not (p.tipo == "carga" and any(p.detalhes.get("rele") == q.ref for q in fora))]
    for p in amb.perifericos:  # a carga nos contactos segue o relé
        if p.tipo == "carga" and any(q.tipo == "rele" and q.ref == p.detalhes.get("rele") and q.ativo == "circuito" for q in amb.perifericos):
            p.ativo = "circuito"


def _falta_alimentacao(p: Periferico, nl: Netlist, bib: Biblioteca, amb: Ambiente, res: Resultado, comandos: list | None = None) -> Aviso | None:
    """`p` nunca liga só porque lhe falta uma alimentação que já tem o erro dela? Com ela ligada, ligava: é uma
    consequência, não outro erro da placa."""
    from . import dc, energia

    mortas = sorted(res.arvore.sem_tensao) if res.arvore is not None else []
    comp = nl.components.get(p.ref)
    r, saida = bib.identificar(comp) if comp is not None else None, net_da_saida(nl, p)
    if not mortas or r is None and not saida:
        return None
    en = amb.energia or energia.construir(nl, bib, amb, res)
    placa = amb.dc or dc.PlacaDC.construir(nl, bib, amb, res.rails, res.arvore.ligacoes)
    carga = {saida: (SAIDAS[p.detalhes["saida"]], R_CARGA_EXT)} if saida else {}
    if comandos is None:
        comandos = [p.gpio] if p.gpio >= 0 else []
    for nets in [[n] for n in mortas] + ([mortas] if len(mortas) > 1 else []):
        fontes = {n: (_supply_voltage(n) or 5.0, R_FONTE_SUPOSTA) for n in nets}
        for estado in _combinacoes(comandos):
            sol = en.ensaiar(placa, {c: v for c, v in estado.items() if isinstance(c, int) and v != "z"},
                             {c: v for c, v in estado.items() if isinstance(c, str)}, carga | fontes)
            if _ligada(placa, p, r, saida, sol)[0]:
                oque = ({"high-side": "dá tensão à carga", "low-side": "puxa a carga à massa"}[p.detalhes["saida"]] if saida
                        else "fecha" if p.tipo == "rele" else "acende")
                return Aviso("info", f"{p.ref} não {oque} enquanto faltar a tensão em {_e([n.lstrip('/') for n in nets])}.", [p.ref.split(".")[0]], "eletrico")
    return None


def _sem_comando(p: Periferico, nl: Netlist, bib: Biblioteca, amb: Ambiente, placa, maior: float = 0.0, invertido: bool = False) -> Aviso:
    """Um LED ou relé sem GPIO que não liga com nada do que se simula: porquê."""
    from .alimentacao import _comandantes
    from .dc import _nets_de

    oque, todas = "relé" if p.tipo == "rele" else "LED", nl
    nl = so_montadas(nl)
    mcu = amb.mcu.ref
    nets = {q.net for q in nl.components[p.ref].pins.values() if q.net} if p.ref in nl.components else {p.net}
    if placa is not None:
        nets |= placa.comandos([n for el in placa.elementos.get(p.ref, []) for n in _nets_de(el)]).nets
    quem = sorted({r for n in nets for r in _comandantes(nl, bib, n, p.ref)} - {mcu}, key=_natural)
    if quem or placa is None:
        lista = ", ".join(f"{r} ({nl.components[r].value})" if nl.components[r].value else r for r in quem[:4])
        return Aviso("info", f"{p.ref}: {oque} sem GPIO do {mcu} que o comande" + (f"; liga ao {lista}, que não se simula." if lista else "."), [p.ref])
    if p.tipo == "led" and invertido:
        return Aviso("erro", f"{p.ref} está ao contrário: o cátodo fica do lado da alimentação e o ânodo do lado da massa; nunca acende.", [p.ref], "eletrico")
    falta = sorted({c.ref for c in todas.components.values() if nao_montado(c) and any(q.net in nets for q in c.pins.values())}, key=_natural)
    if falta:  # de propósito, talvez (uma variante da placa): não é um erro
        return Aviso("aviso", f"{p.ref}: {oque} que nunca {'fecha' if p.tipo == 'rele' else 'acende'}: na ligação dele, {', '.join(falta)} não "
                     f"{'são montados' if len(falta) > 1 else 'é montado'} (DNP).", [p.ref, *falta], "eletrico")
    if p.tipo == "led":
        return Aviso("erro", f"{p.ref} nunca acende: nada na placa lhe dá corrente (passam no máximo {_fmt_ma(maior)}).", [p.ref], "eletrico")
    return Aviso("erro", f"{p.ref} nunca fecha: a bobina chega no máximo a {_fmt_v(maior)}.", [p.ref], "eletrico")


def _avisos_saida(p, novo: str, solto: bool, avisos: list[Aviso]) -> None:
    """Saída para uma carga de fora (contactor, bobina): o transístor puxa-a mesmo à massa, ou dá-lhe a alimentação?"""
    nome = f"{p.ref} ({p.detalhes.get('nome', '')}, {p.detalhes.get('driver', 'transístor')})"
    baixo = p.detalhes.get("saida") == "low-side"
    if novo == "nunca":
        avisos.append(Aviso("erro", f"{nome}: a saída nunca {'puxa a carga à massa' if baixo else 'dá tensão à carga'}, qualquer que seja o nível do "
                            f"GPIO{p.gpio}. Confirma a ligação do transístor à {'massa' if baixo else 'alimentação'} e à porta ou base.",
                            [p.ref.split(".")[0]], "eletrico"))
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
    i = max(est[0][p.ref]["i_a"], est[1][p.ref]["i_a"])
    return f"{p.ref} nunca acende: passam no máximo {_fmt_ma(i)}."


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
