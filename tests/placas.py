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


def mensagens(amb, gravidade=None, texto=""):
    return [a.mensagem for a in amb.avisos if (gravidade is None or a.gravidade == gravidade) and texto in a.mensagem]


def LDO_EN(ref="U2", entrada="+5V", saida="+3V3", en="+5V", massa="GND", valor="AP2112K-3.3"):
    return peca(ref, valor, "Regulator_Linear:AP2112K-3.3",
                {"1": ("VIN", entrada), "2": ("GND", massa), "3": ("EN", en), "5": ("VOUT", saida)})


def SW(ref, a, b, valor="SS12D00", lib="Switch:SW_Slide_SPST"):
    return peca(ref, valor, lib, {"1": ("A", a), "2": ("B", b)})


def BOTAO(ref, a, b):
    return peca(ref, "SW_Push", "Switch:SW_Push", {"1": ("1", a), "2": ("2", b)})


def simulacao(amb, **k):
    """A simulação da placa sem firmware nem ngspice: os pinos do MCU ficam soltos ou como se puserem.
    O relógio só anda com o `wait` (senão corria muito à frente do teste)."""
    from pcbsim.sim import Simulacao

    s = Simulacao(amb, Path("x.bin"), sem_firmware=amb.mcu is not None, circuito_spice=False, **k)
    s.limitar(0.0)
    return s


def modelo(sim, ref):
    return next(m for m in sim.models if m.p.ref == ref)


CU_MM = 0.035  # espessura do cobre das placas de `com_pcb` (mm)


def com_pcb(tmp_path, pecas, onde, *corpo, cfg=None):
    """O ambiente de simulação de uma placa com PCB. `onde`: ref -> {pad: (x, y)}, pads de 1 x 1 mm no F.Cu.
    `corpo`: `pista(...)`. As ligações são as do cobre."""
    nets = sorted({p.net for c in pecas for p in c.pins.values() if p.net})
    fps = [f'(footprint "X" (layer "F.Cu") (at 0 0) (attr smd) (property "Reference" "{c.ref}") ' + "".join(
        f'(pad "{n}" smd rect (at {x} {y}) (size 1 1) (layers "F.Cu") (net "{c.pins[n].net}"))' for n, (x, y) in onde[c.ref].items()) + ")"
        for c in pecas]
    pcb = Path(tmp_path) / "p.kicad_pcb"
    pcb.write_text(f'(kicad_pcb (version 20260101) (general (thickness 1.6)) (layers (0 "F.Cu" signal) (2 "B.Cu" signal)) '
                   f'(setup (stackup (layer "F.Cu" (type "copper") (thickness {CU_MM})) (layer "dielectric 1" (type "core") (thickness 1.53)) '
                   f'(layer "B.Cu" (type "copper") (thickness {CU_MM})))) {" ".join(fps)} {" ".join(corpo)})', encoding="utf-8")
    assert nets
    return cli._build(netlist(*pecas), Path(tmp_path) / "p.kicad_sch", True, cfg, pcb)[0]


def pista(net, larg, *pontos, camada="F.Cu"):
    """Uma pista pelos pontos dados."""
    return " ".join(f'(segment (start {a[0]} {a[1]}) (end {b[0]} {b[1]}) (width {larg}) (layer "{camada}") (net "{net}"))'
                    for a, b in zip(pontos, pontos[1:]))


def r_pista(compr, larg):
    """Ω de uma pista das placas de `com_pcb`, de bordo a bordo dos pads."""
    from pcbsim import pistas

    return pistas.rho() * compr / (larg * CU_MM)


def op(tmp_path, *pecas, **k):
    """O ponto de funcionamento no ngspice da placa dada: net -> V (a massa é 0)."""
    from pcbsim.spice import Ngspice

    amb = ambiente(tmp_path, *pecas)
    ns = spice_de(amb, *pecas, **k)
    r = Ngspice.carregar().correr(ns.texto, "op")
    return amb, ns, lambda net: 0.0 if ns.nos[net] == "0" else r[ns.nos[net].lower()][-1]
