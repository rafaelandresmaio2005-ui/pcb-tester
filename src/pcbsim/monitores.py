"""Monitores de corrente INA226 na placa (I2C): a morada pelos pinos A0/A1, a resistência de medida (shunt) e as nets
de onde vêm as tensões que o chip mede.

O chip corre no QEMU (`pcbsim_ina226.c`, registos e conversões); aqui só se lê a placa. Quem lhe dá as tensões é a
simulação (`Simulacao._passo_monitores`): a diferença entre IN+ e IN− e a do VBUS, do ngspice se a placa corre nele
(com a queda das pistas até aos pinos) ou, sem ele, a corrente da solução DC vezes a resistência de medida."""

from __future__ import annotations

from .biblioteca import so_montadas, valor_de
from .board import Aviso, Mcu, Periferico, _trace_to_gpio, _is_rail, _vizinhas
from .netlist import Netlist
from .nomes import e_massa
from .qemu import MAQUINAS

FICHA = "INA226"
MAX_MONITORES = 4  # os que o QEMU do pcbsim tem no I2C0 (PCBSIM_INA226_N)
SHUNT_LSB_V, SHUNT_MAX_V = 2.5e-6, 81.92e-3  # um bit e o fundo de escala entre IN+ e IN− (datasheet da TI, SBOS547)
BUS_LSB_V = 1.25e-3
V_ENTRADA_MAX = 40.0  # máximo absoluto de IN+, IN− e VBUS (tabela "Absolute Maximum Ratings")
VS_MIN_V, VS_POR_V = 2.7, 2.0  # VS mínimo de funcionamento e tensão em que o chip volta ao arranque (POR)
R_FILTRO_MAX = 100.0  # Ω: uma resistência até aqui entre o shunt e a entrada é o filtro dela
R_SHUNT_MAX = 10.0  # Ω: acima disto não é uma resistência de medida


def _resistencias(nl: Netlist, bib, net: str):
    """(peça, a outra net, Ω) de cada resistência ligada a `net`."""
    for comp, _ in nl.members(net):
        r = bib.identificar(comp)
        lados = r.terminais() if r is not None and r.tipo == "resistencia" else None
        v = valor_de(comp, "R") if lados else None
        if v is None or net not in (lados[0].net, lados[1].net):
            continue
        outra = lados[1].net if lados[0].net == net else lados[0].net
        if outra and outra != net:
            yield comp, outra, v


def _lados(nl: Netlist, bib, net: str, sem: str) -> set[str]:
    """A net de uma entrada e as que estão atrás da resistência de filtro dela."""
    out = {net}
    if not e_massa(net):
        out |= {o for c, o, v in _resistencias(nl, bib, net) if v <= R_FILTRO_MAX and o != sem}
    return out


def shunt(nl: Netlist, bib, mais: str, menos: str) -> tuple[list[str], str, str, float] | None:
    """A resistência de medida entre as duas entradas: (peças, net do lado de IN+, net do lado de IN−, Ω)."""
    achadas = []
    for a in _lados(nl, bib, mais, menos):
        for b in _lados(nl, bib, menos, mais):
            achadas += [(v, c.ref, a, b) for c, o, v in _resistencias(nl, bib, a) if a != b and o == b and v <= R_SHUNT_MAX]
    if not achadas:
        return None
    _, _, a, b = min(achadas)
    paralelo = {ref: v for v, ref, a2, b2 in achadas if (a2, b2) == (a, b)}
    v = 0.0 if 0.0 in paralelo.values() else 1 / sum(1 / x for x in paralelo.values())
    return sorted(paralelo), a, b, v


def _digito(nl: Netlist, bib, net: str, linhas: tuple[str, ...]) -> int | None:
    """A que linha está ligado um pino de morada (massa, VS, SDA, SCL), diretamente ou por uma resistência."""
    def qual(n: str) -> int | None:
        return 0 if e_massa(n) or n == linhas[0] else next((i for i, x in enumerate(linhas) if i and x == n), None)

    if not net:
        return None
    if (d := qual(net)) is not None:
        return d
    vistos = {qual(o) for _, o, _ in _resistencias(nl, bib, net)} - {None}
    return vistos.pop() if len(vistos) == 1 else None


def monitores(nl: Netlist, mcu: Mcu | None, bib) -> tuple[list[Periferico], list[Aviso]]:
    """Os INA226 da placa, com o que falta a cada um para responder ao firmware (`avaria`)."""
    nl = so_montadas(nl)
    out, avisos = [], []
    for comp in sorted(nl.components.values(), key=lambda c: c.ref):
        r = bib.identificar(comp)
        if r is None or r.peca.id != FICHA:
            continue
        net = {papel: (p.net if (p := r.pino(papel)) is not None else "") or "" for papel in r.peca.pinos}
        pad = {papel: p.number for papel in r.peca.pinos if (p := r.pino(papel)) is not None}
        falta, nome = [], f"{comp.ref} INA226"
        if mcu is None:
            continue  # sem firmware não há quem o leia
        if mcu.familia not in MAQUINAS:
            avisos.append(Aviso("aviso", f"{nome}: a NeoSim só o simula com um ESP32; o firmware não o vai encontrar no I2C.", [comp.ref], "firmware"))
            continue
        det = {"nome": f"{comp.ref} {comp.value} (monitor de corrente)", "indice": len(out)}
        for papel in ("in_mais", "in_menos", "vbus", "vcc", "gnd"):
            det[papel] = net[papel]
            det["pad_" + papel] = f"{comp.ref}.{pad[papel]}" if papel in pad else ""
        for linha in ("sda", "scl"):
            g = _trace_to_gpio(nl, mcu, net[linha], comp.ref)[0] if net[linha] else None
            det[linha + "_gpio"], det[linha + "_net"] = g if g is not None else -1, net[linha]
            if g is None:
                falta.append(f"o {linha.upper()} não chega a nenhum GPIO")
            elif not any(_resistencia_a_alimentacao(nl, net[linha], n) for n in _vizinhas(nl, net[linha], "")):
                avisos.append(Aviso("aviso", f"{nome}: o {linha.upper()} (GPIO{g}) não tem pull-up na placa. O I2C só funciona com os pull-ups internos do "
                                    "ESP32, que são fracos.", [comp.ref], "firmware"))
        digitos = []
        for papel in ("a1", "a0"):
            d = _digito(nl, bib, net[papel], (net["gnd"], net["vcc"], net["sda"], net["scl"]))
            digitos.append(d)
            if d is None:
                falta.append(f"o {papel.upper()} não está ligado à massa, ao VS, ao SDA nem ao SCL: não se sabe o endereço")
        det["endereco"] = 0x40 + 4 * digitos[0] + digitos[1] if None not in digitos else -1
        for papel, texto in (("in_mais", "IN+"), ("in_menos", "IN−"), ("vcc", "VS"), ("gnd", "GND")):
            if not net[papel]:
                falta.append(f"o {texto} não está ligado a nada")
        igual = next((p for p in out if p.detalhes["endereco"] == det["endereco"] >= 0), None)
        if igual is not None:
            falta.append(f"tem o mesmo endereço (0x{det['endereco']:02X}) do {igual.ref}")
        if len(out) >= MAX_MONITORES:
            falta.append(f"a NeoSim simula até {MAX_MONITORES} INA226")
        s = shunt(nl, bib, net["in_mais"], net["in_menos"]) if net["in_mais"] and net["in_menos"] else None
        if s is not None:
            det.update(shunts=s[0], shunt_ohm=s[3], shunt_mais=s[1], shunt_menos=s[2])
        elif net["in_mais"] and net["in_menos"]:
            avisos.append(Aviso("aviso", f"{nome}: não encontro a resistência de medida entre o IN+ e o IN−" +
                                (" (estão na mesma net: lê sempre 0 A)." if net["in_mais"] == net["in_menos"] else "."), [comp.ref], "firmware"))
        if net["alerta"] and (g := _trace_to_gpio(nl, mcu, net["alerta"], comp.ref)[0]) is not None:
            avisos.append(Aviso("aviso", f"{nome}: o ALERT vai ao GPIO{g}, mas a NeoSim não mexe nesse pino. O firmware vê os alertas só ao ler o "
                                "registo Mask/Enable.", [comp.ref], "firmware"))
        det["avaria"] = "; ".join(falta)
        if falta:
            avisos.append(Aviso("erro", f"{nome}: {'; '.join(falta)}. O firmware não o vai encontrar no I2C.", [comp.ref], "firmware"))
        out.append(Periferico("monitor_i2c", comp.ref, -1, "", "", det, local="placa"))
    return out, avisos


def _resistencia_a_alimentacao(nl: Netlist, net: str, outra: str) -> bool:
    return outra != net and _is_rail(outra) and not e_massa(outra)


def avisos_tensoes(perifericos: list[Periferico], rails: dict[str, float]) -> list[Aviso]:
    """As entradas de um INA226 num rail acima do máximo absoluto."""
    out = []
    for p in perifericos:
        if p.tipo != "monitor_i2c":
            continue
        for papel, nome in (("in_mais", "IN+"), ("in_menos", "IN−"), ("vbus", "VBUS")):
            v = rails.get(p.detalhes[papel])
            if v is not None and v > V_ENTRADA_MAX:
                out.append(Aviso("erro", f"Sobretensão: {p.ref} tem {v:g} V no {nome}, com máximo absoluto de {V_ENTRADA_MAX:g} V; na placa real fica destruído.", [p.ref], "sobretensao"))
    return out


def resumo(p: Periferico) -> str:
    """Uma linha para o terminal: "U3 INA226 em 0x40, mede em R1 (10 mΩ)"."""
    d = p.detalhes
    morada = f"0x{d['endereco']:02X}" if d["endereco"] >= 0 else "endereço desconhecido"
    mede = f", mede em {' + '.join(d['shunts'])} ({d['shunt_ohm'] * 1000:g} mΩ, até {SHUNT_MAX_V / d['shunt_ohm']:.3g} A)".replace(".", ",") if d.get("shunts") and d["shunt_ohm"] > 0 else ""
    return f"{p.ref} INA226 em {morada}{mede}"
