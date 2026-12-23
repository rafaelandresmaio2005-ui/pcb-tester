"""Placas pequenas montadas à mão (netlists em memória) para os testes do modelo elétrico."""

from pathlib import Path

from pcbsim import biblioteca, cli, netlist_spice
from pcbsim.netlist import Component, Netlist, Pin


def peca(ref, valor, lib, pinos, footprint="", **campos):
    """`pinos`: número -> (nome, net)."""
    c = Component(ref, valor, lib, footprint, dict(campos))
    for n, (nome, net) in pinos.items():
        c.pins[n] = Pin(n, nome, net)
    return c


def R(ref, valor, a, b, **campos):
    return peca(ref, valor, "Device:R", {"1": ("", a), "2": ("", b)}, **campos)


def LED(ref, anodo, catodo, valor="LED_Red", **campos):
    return peca(ref, valor, "Device:LED", {"1": ("K", catodo), "2": ("A", anodo)}, **campos)


def D(ref, anodo, catodo, valor="1N4148"):
    return peca(ref, valor, "Device:D", {"1": ("K", catodo), "2": ("A", anodo)})


def J(ref, net, massa="GND", valor="Power"):
    return peca(ref, valor, "Connector:Conn_01x02", {"1": ("", net), "2": ("", massa)})


def ESP(io, v33="+3V3", ref="U1", massa="GND", en="EN", valor="ESP32-WROOM-32"):
    """ESP32-WROOM-32 com `io` = {GPIO: net}."""
    p = {"1": ("GND", massa), "2": ("3V3", v33), "3": ("EN", en)}
    for i, (g, net) in enumerate(io.items()):
        p[str(10 + i)] = (f"IO{g}", net)
    return peca(ref, valor, "RF_Module:ESP32-WROOM-32", p)


def LDO(ref="U2", entrada="+5V", saida="+3V3", massa="GND"):
    return peca(ref, "AMS1117-3.3", "Regulator_Linear:AMS1117-3.3",
                {"1": ("GND", massa), "2": ("VO", saida), "3": ("VI", entrada)})


def NMOS(ref, valor, d, g, s):
    return peca(ref, valor, "Transistor_FET:" + valor, {"1": ("G", g), "2": ("S", s), "3": ("D", d)})


def PMOS(ref, valor, d, g, s):
    return peca(ref, valor, "Device:Q_PMOS_GSD", {"1": ("G", g), "2": ("S", s), "3": ("D", d)})


def NPN(ref, valor, c, b, e):
    return peca(ref, valor, "Transistor_BJT:" + valor, {"1": ("B", b), "2": ("E", e), "3": ("C", c)})


def RELE(ref, a, b, com, no, nc="", valor="SRD-05VDC-SL-C"):
    return peca(ref, valor, "Relay:SRD", {"1": ("A1", a), "2": ("A2", b), "3": ("COM", com), "4": ("NO", no), "5": ("NC", nc)})


def netlist(*pecas):
    return Netlist({c.ref: c for c in pecas}, "teste")


def ambiente(tmp_path, *pecas, cfg=None):
    """O ambiente de simulação (como no `pcbsim validar`), pelas ligações dadas."""
    return cli._build(netlist(*pecas), Path(tmp_path) / "p.kicad_sch", False, cfg)[0]


def spice_de(amb, *pecas, niveis=None, fechados=None, **k):
    return netlist_spice.gerar(netlist(*pecas), biblioteca.Biblioteca.carregar(), amb, amb.dc.rails, niveis, fechados, **k)


def periferico(amb, ref):
    return next(p for p in amb.perifericos if p.ref == ref)


def mensagens(amb, gravidade=None):
    return [a.mensagem for a in amb.avisos if gravidade is None or a.gravidade == gravidade]
