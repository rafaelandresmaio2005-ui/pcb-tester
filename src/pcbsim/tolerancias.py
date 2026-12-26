"""Pior caso das resistências: a placa fabricada não leva os valores exatos do esquemático.

Duas perguntas, no `pcbsim validar` e ao abrir a placa:
- uma entrada do MCU que com os valores nominais se lê bem (acima de VIH ou abaixo de VIL) continua a ler-se
  com as resistências nos extremos da tolerância? E continua abaixo do máximo do pino?
- que tensão dá um regulador ajustável com o divisor do FB nos extremos?

Cada resistência varia sozinha para cima e para baixo e somam-se os desvios que puxam para o mesmo lado (pior
caso linear, pessimista: numa placa raramente estão todas no extremo ao mesmo tempo). A tolerância lê-se do valor
("10k 1%") ou de um campo Tolerance; sem ela supõe-se TOL_SUPOSTA. Ficam de fora a tolerância da referência
dos reguladores, da alimentação e dos condensadores (tempos RC) e a deriva com a temperatura.
"""

from __future__ import annotations

import re

from .board import Ambiente, Aviso, nome_gpio
from .biblioteca import Biblioteca, _natural
from .netlist import Component

TOL_SUPOSTA = 0.05
VIL_FRACAO, VIH_FRACAO = 0.25, 0.75
MARGEM = 0.25  # um desvio maior do que isto da tensão nominal não sai de meia dúzia de resistências de 5 %
VOUT_DESVIO_INFO = 0.03  # abaixo disto a variação da saída de um regulador não se diz


def tolerancia(comp: Component) -> tuple[float, bool]:
    """(tolerância da resistência em fração, se é suposta)."""
    campos = getattr(comp, "fields", None) or {}
    textos = [comp.value, *(str(v) for k, v in campos.items() if k.strip().lower() in ("tolerance", "tolerancia", "tolerância", "tol"))]
    for t in textos:
        if m := re.search(r"(\d+(?:[.,]\d+)?)\s*%", t or ""):
            x = float(m[1].replace(",", ".")) / 100
            if 0 < x < 0.5:
                return x, False
    return TOL_SUPOSTA, True


def _estados(placa, amb: Ambiente) -> list[tuple[str, dict, dict]]:
    """A placa em repouso, com cada botão fechado e com cada entrada de fora a 0 e a 1."""
    out: list[tuple[str, dict, dict]] = [("", {}, {})]
    out += [(f" com o {ref} fechado", {ref: True}, {}) for ref in placa.refs_interruptores()]
    for p in amb.perifericos:
        ref, _, num = (p.conector or "").partition(".")
        pino = placa.nl.components[ref].pins.get(num) if ref in placa.nl.components else None
        if p.tipo == "entrada" and p.local == "externo" and pino is not None and pino.net and pino.net not in placa.rails:
            v = float(p.detalhes.get("tensao_v") or placa.drive.get("v", 3.3))
            out += [(f" com {_v(x)} no {p.conector}", {}, {pino.net: (x, 50.0)}) for x in (v, 0.0)]
    return out


def _perto(placa, net: str) -> list[tuple[str, int]]:
    """As resistências (ref, posição nos elementos) que chegam à net sem passar por uma alimentação."""
    from .eletrico import Resistor

    todas = [(ref, k, e) for ref, es in placa.elementos.items() for k, e in enumerate(es) if isinstance(e, Resistor)]
    nets, out = {net}, {}
    while True:
        novas = [(ref, k, e) for ref, k, e in todas if (ref, k) not in out and {e.a, e.b} & nets]
        if not novas:
            return sorted(out, key=lambda x: (_natural(x[0]), x[1]))
        for ref, k, e in novas:
            out[ref, k] = None
            nets |= {n for n in (e.a, e.b) if n not in placa.rails and n != "0"}


def avisos_entradas(placa, amb: Ambiente, bib: Biblioteca) -> list[Aviso]:
    """GPIOs que se leem bem com os valores nominais e podem falhar com as resistências nos extremos."""
    if amb.mcu is None:
        return []
    vio, v_max = placa.drive.get("v", 3.3), placa.drive.get("v_max")
    baixo, alto = VIL_FRACAO * vio, VIH_FRACAO * vio
    out: dict[int, Aviso] = {}
    guardado = dict(placa.reles), dict(placa._palpite)
    try:
        for quando, fechados, externas in _estados(placa, amb):
            sol = placa.resolver({}, fechados=fechados, externas=externas)
            for g, net in sorted(placa.gpio_net.items()):
                v = sol.nets.get(net)
                if g in out or net in placa.rails or net in externas or v is None or baixo < v < alto:
                    continue
                limite = baixo if v <= baixo else alto
                folga = [abs(v - limite)] + ([v_max - v] if v_max and v <= v_max else [])
                if min(folga) > MARGEM * max(v, limite):
                    continue
                lo, hi, refs, suposta = _extremos(placa, net, v, fechados, externas)
                onde = f"{nome_gpio(amb.mcu.familia, g)} do {placa.mcu_ref} ({net.lstrip('/')})"
                nota = " Supus 5 % nas que não dizem a tolerância." if suposta else ""
                pecas = [placa.mcu_ref, *refs]
                if (v <= baixo < hi) or (v >= alto > lo):
                    out[g] = Aviso("aviso", f"Tolerâncias: o {onde} fica a {_v(v)}{quando}, mas com {', '.join(refs[:5])} nos extremos vai de {_v(lo)} a "
                                   f"{_v(hi)} e passa o limite do nível {'0' if v <= baixo else '1'} ({_v(limite)}): numas placas pode ler-se mal.{nota}", pecas, "tolerancias")
                elif v_max and v <= v_max < hi:
                    out[g] = Aviso("aviso", f"Tolerâncias: o {onde} fica a {_v(v)}{quando}, mas com {', '.join(refs[:5])} nos extremos chega a "
                                   f"{_v(hi)}, acima do máximo do pino ({_v(v_max)}).{nota}", pecas, "tolerancias")
    finally:
        placa.reles, placa._palpite = guardado
    return [out[g] for g in sorted(out)]


def _extremos(placa, net: str, v: float, fechados: dict, externas: dict) -> tuple[float, float, list[str], bool]:
    """(mínimo, máximo, resistências que contam, se alguma tolerância é suposta)."""
    from dataclasses import replace

    lo = hi = v
    refs, suposta = [], False
    for ref, k in _perto(placa, net):
        es, tol = placa.elementos[ref], tolerancia(placa.nl.components[ref])
        original, dvs = es[k], []
        try:
            for s in (1 - tol[0], 1 + tol[0]):
                es[k] = replace(original, r=original.r * s)
                placa._cache.clear()  # as peças mudaram: as soluções guardadas não servem
                x = placa.resolver({}, fechados=fechados, externas=externas).nets.get(net)
                dvs.append((x if x is not None else v) - v)
        finally:
            es[k] = original
            placa._cache.clear()
        if max(map(abs, dvs)) > 1e-3 * max(v, 0.1):
            lo, hi = lo + min(0.0, *dvs), hi + max(0.0, *dvs)
            if ref not in refs:
                refs.append(ref)
            suposta |= tol[1]
    return lo, hi, refs, suposta


def avisos_reguladores(placa, bib: Biblioteca) -> list[Aviso]:
    """A saída dos reguladores ajustáveis com as resistências do divisor do FB nos extremos."""
    from . import alimentacao

    out = []
    for ref in sorted(placa.reguladores, key=_natural):
        comp = placa.nl.components[ref]
        r = bib.identificar(comp)
        if r is None or not r.peca.eletrico.get("vref_v") or r.pino("fb") is None or r.pino("saida") is None:
            continue
        calc = lambda: alimentacao._pelo_divisor(comp, r, placa.nl, bib, 0.0)  # noqa: B023, E731
        v, motivo, divisor, por_simular = calc()
        if motivo or por_simular or not divisor or not v:
            continue
        lo = hi = v
        suposta = False
        for x in divisor:
            c, (tol, sup) = placa.nl.components[x], tolerancia(placa.nl.components[x])
            valor, dvs = c.value, []
            ohm = alimentacao.valor_de(c, "R")
            try:
                for s in (1 - tol, 1 + tol):
                    c.value = f"{ohm * s:.6g}"
                    dvs.append(calc()[0] - v)
            finally:
                c.value = valor
            lo, hi, suposta = lo + min(0.0, *dvs), hi + max(0.0, *dvs), suposta or sup
        if max(hi - v, v - lo) > VOUT_DESVIO_INFO * v:
            out.append(Aviso("info", f"Tolerâncias: o {ref} dá {_v(v)}; com {', '.join(divisor)} nos extremos vai de {_v(lo)} a {_v(hi)} "
                             f"(fora a tolerância do próprio regulador).{' Supus 5 % nas que não dizem a tolerância.' if suposta else ''}",
                             [ref, *divisor], "tolerancias"))
    return out


def _v(x: float) -> str:
    return f"{x:.2f} V".replace(".", ",")
