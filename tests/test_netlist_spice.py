"""Netlist SPICE pelo cobre (netlist_spice.py) e a mesma placa no ngspice e no dc.py."""

from pathlib import Path

import pytest

from pcbsim import biblioteca, cli, kicad, netlist_spice, spice

EX = Path(__file__).resolve().parent.parent / "examples"


def _ns(alvo, niveis=None, fechados=None):
    cfg, sch, pcb, _, usar = cli.carregar_projeto(alvo)
    amb, _, _, usada = cli._build(kicad.load(sch, use_kicad_cli=False), sch, usar, cfg, pcb)
    ns = netlist_spice.gerar(usada, biblioteca.Biblioteca.carregar(sch.parent), amb, amb.dc.rails, niveis, fechados)
    return amb, ns


def test_nomes_dos_nos():
    assert netlist_spice._no("GND") == "0" and netlist_spice._no("/LED_STATUS") == "LED_STATUS"
    assert netlist_spice._no("Net-(D1-A)") == "Net_D1_A" and netlist_spice._no("+5V") == "n5V"


def test_netlist_do_exemplo_sem_mcu():
    _, ns = _ns(EX / "sem-mcu" / "sem-mcu.pcb_sim", fechados={"SW2": True})
    t = ns.texto
    # Os contactos seguem o módulo da tensão na bobina (sem polaridade).
    assert "RK1_bob BOBINA 0 70" in t and "BK1_ctl ctl_K1 0 V=abs(V(BOBINA,0))" in t and "SK1_no n5V CARGA ctl_K1 0 SW_K1_no" in t
    assert ".param fechado_SW2=1" in t and ".param fechado_SW1=0" in t and "VJ1 n5V 0 DC 5" in t
    assert ns.controlos == {"SW1": "VCTL_SW1", "SW2": "VCTL_SW2"} and not ns.omitidos
    assert all(o == "ficha" for o in ns.origem.values())


def test_reles_omite_o_que_nao_tem_modelo_e_liga_os_gpios():
    _, ns = _ns(EX / "reles-4-canais", niveis={21: "0", 19: "1"})
    assert "U2" in ns.omitidos and ns.gpios == {19: "VGPIO19", 21: "VGPIO21"}
    assert "VGPIO19 gpio19 0 DC 3.3" in ns.texto and "FU5 " in ns.texto  # o opto: a luz como fonte de corrente
    _, ext = _ns(EX / "reles-4-canais")
    assert not ext.gpios


def test_campos_sim_do_kicad_e_modelo_do_fabricante(tmp_path):
    from pcbsim.board import Ambiente
    from pcbsim.netlist import Component, Netlist, Pin

    lib = tmp_path / "d.lib"
    lib.write_text(".subckt MEUDIODO A K\nD1 A K DX\n.model DX D(IS=1e-12)\n.ends\n")
    d = Component("D1", "MEU", "Device:D", fields={"Sim.Device": "SUBCKT", "Sim.Library": "d.lib", "Sim.Name": "MEUDIODO",
                                                  "Sim.Pins": "1=K 2=A"})
    d.pins = {"1": Pin("1", "K", "GND"), "2": Pin("2", "A", "/X")}
    r = Component("R1", "1k", "Device:R")
    r.pins = {"1": Pin("1", "", "+5V"), "2": Pin("2", "", "/X")}
    q = Component("Q1", "BC817", "Device:Q_NPN_BEC")
    q.pins = {"1": Pin("1", "B", "/X"), "2": Pin("2", "E", "GND"), "3": Pin("3", "C", "/X")}
    nl = Netlist(components={c.ref: c for c in (d, r, q)})
    ficha = {"id": "BC817-fab", "tipo": "npn", "prioridade": 500, "reconhecer": {"valor": ["BC817"]},
             "pinos": {"b": ["B", "1"], "e": ["E", "2"], "c": ["C", "3"]},
             "spice": {"modelo": "QFAB", "elemento": "Q", "pinos": ["c", "b", "e"]}}
    bib = biblioteca.Biblioteca.carregar(tmp_path, extras=[ficha])
    ns = netlist_spice.gerar(nl, bib, Ambiente(None, [], []), {"+5V": 5.0, "GND": 0.0}, pasta=tmp_path)
    assert f'.include "{lib}"' in ns.texto and "XD1 X 0 MEUDIODO" in ns.texto
    assert "QQ1 X X 0 QFAB" in ns.texto
    assert ns.origem == {"D1": "Sim.*", "Q1": "fabricante", "R1": "ficha"}


# Nets quase soltas (ex.: o reset automático do reles-4-canais, cujo CH340 fica de fora, ou a
# base de um transístor com o opto apagado e sem resistência para a massa) só têm junções sem
# corrente: cada modelo, e cada versão do ngspice, põe-nas onde calha (a base do Q3 dá 0,50 V no
# ngspice 42 e -0,04 V no 47). Encontram-se correndo a mesma netlist com I_SONDA a entrar em cada
# nó: numa net com quem a imponha, a tensão quase não mexe (10 kΩ · 10 nA = 0,1 mV); numa quase
# solta (R de Thévenin > MEXE_SOLTA_V / I_SONDA = 2 MΩ), mexe.
I_SONDA = "10n"
MEXE_SOLTA_V = 0.02


def _com_sondas(texto: str, nos) -> str:
    return texto + "\n" + "\n".join(f"ISONDA{i} 0 {no} DC {I_SONDA}" for i, no in enumerate(sorted(set(nos)))) + "\n"
needs_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem libngspice")


@needs_ngspice
@pytest.mark.parametrize("alvo,niveis,fechados", [
    (EX / "sem-mcu" / "sem-mcu.pcb_sim", {}, {"SW1": True, "SW2": True}),
    (EX / "blink" / "blink.pcb_sim", {2: "1"}, {}),
    (EX / "reles-4-canais", {21: "0", 19: "1", 18: "0", 5: "1"}, {}),
])
def test_ngspice_da_o_mesmo_que_o_dc(alvo, niveis, fechados):
    amb, ns = _ns(alvo, niveis, fechados)
    sp = spice.Ngspice.carregar()
    r = sp.correr(ns.texto, "op")
    r_sonda = sp.correr(_com_sondas(ns.texto, [no for no in ns.nos.values() if no != "0"]), "op")
    sol = amb.dc.resolver(niveis, None, None, fechados)
    comparadas = 0
    for net, no in ns.nos.items():
        vd = sol.tensao(net)
        if no == "0" or vd is None:
            continue
        vs = r[no][0]
        if abs(vs - r_sonda[no][0]) > MEXE_SOLTA_V:  # quase solta: não há valor certo para comparar
            continue
        # Os transístores têm modelos diferentes (Vbe fixo no dc.py, IS no SPICE): 0,1 V de folga.
        assert vs == pytest.approx(vd, abs=0.1), net
        comparadas += 1
    assert comparadas >= 3
    if "sem-mcu" in str(alvo):
        assert r["CARGA"][0] > 4.9  # o relé fechou pela bobina


def test_valores_si_do_kicad(tmp_path):
    """No KiCad "1M" é um mega e "4k7" são 4,7 kΩ; o SPICE lia 1 mΩ e 4 kΩ. Um condensador sem unidade fica de fora."""
    from pcbsim.board import Ambiente
    from pcbsim.netlist import Component, Netlist, Pin

    def comp(ref, valor, lib, a, b, **campos):
        return Component(ref, valor, lib, pins={"1": Pin("1", "", a), "2": Pin("2", "", b)}, fields=campos)

    nl = Netlist({c.ref: c for c in (
        comp("R1", "1M", "Device:R", "+5V", "/A", **{"Sim.Device": "R"}), comp("R2", "x", "Device:R", "/A", "GND", **{"Sim.Device": "R", "Sim.Params": "r=4k7"}),
        comp("C1", "2u2", "Device:C", "/A", "GND", **{"Sim.Device": "C"}), comp("C2", "2(CL-Cs)", "Device:C", "/A", "GND"), comp("C3", "10UF/16V", "Device:C", "/A", "GND"),
        comp("V1", "3V3", "Simulation_SPICE:VDC", "/B", "GND", **{"Sim.Device": "V", "Sim.Type": "DC"}))})
    ns = netlist_spice.gerar(nl, biblioteca.Biblioteca.carregar(), Ambiente(None, [], []), {"+5V": 5.0, "GND": 0.0})
    for linha in ("RR1 n5V A 1e+06", "RR2 A 0 4700", "CC1 A 0 2.2e-06", "CC3 A 0 1e-05", "VV1 B 0 DC 3.3"):
        assert linha in ns.texto
    assert "CC2" not in ns.texto and "não consigo ler o valor" in ns.omitidos["C2"]


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
@pytest.mark.parametrize("fechados", [{}, {"SW1.1": True}, {"SW1.2": True}, {"SW2": True}, {"SW3": True}])
def test_interruptores_de_varios_contactos_dao_o_mesmo(tmp_path, fechados):
    """Um DIP de duas posições, um comutador e um comutador duplo: o ngspice e a solução DC da placa."""
    from placas import J, R, ambiente, peca, spice_de

    nets = ("A", "B", "C1", "C3", "D1", "D3", "D4", "D6")
    pecas = [J("J1", "+5V"),
             peca("SW1", "SW_DIP_x02", "Switch:SW_DIP_x02", {"1": ("", "+5V"), "2": ("", "+5V"), "3": ("", "B"), "4": ("", "A")}),
             peca("SW2", "SW_SPDT", "Switch:SW_SPDT", {"1": ("A", "C1"), "2": ("B", "+5V"), "3": ("C", "C3")}),
             peca("SW3", "SW_DPDT", "Switch:SW_DPDT_x2", {"1": ("A", "D1"), "2": ("B", "+5V"), "3": ("C", "D3"),
                                                          "4": ("A", "D4"), "5": ("B", "+5V"), "6": ("C", "D6")}),
             *(R(f"R{i}", "10k", n, "GND") for i, n in enumerate(nets, 1))]
    amb = ambiente(tmp_path, *pecas)
    ns = spice_de(amb, *pecas, fechados=fechados)
    v, sol = spice.Ngspice.carregar().correr(ns.texto, "op"), amb.dc.resolver({}, fechados=fechados)
    assert [v[ns.no(n).lower()][-1] for n in nets] == pytest.approx([sol.nets[n] or 0.0 for n in nets], abs=0.02)
    assert sum((sol.nets[n] or 0.0) > 4.9 for n in nets) == 3 + ("SW1.1" in fechados or "SW1.2" in fechados)


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_recorte_so_com_uma_alimentacao():
    """A ponta do osciloscópio numa alimentação (+3V3): fica uma fonte com a tensão dela."""
    amb, ns = _ns(EX / "reles-4-canais", niveis={21: "0"})
    r = netlist_spice.recortar(ns, {"/+3.3V"} & set(ns.rigidas) or {sorted(ns.rigidas)[0]}, dict.fromkeys(ns.rigidas, 3.21))
    net = next(iter(r.recorte))
    assert spice.Ngspice.carregar().correr(r.texto, "op")[r.no(net).lower()][-1] == pytest.approx(3.21)
