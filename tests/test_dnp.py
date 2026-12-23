"""Peças não montadas (DNP): estão no esquemático e na PCB, mas não existem no circuito."""

import pytest

from placas import ESP, J, LDO, LED, NMOS, NPN, R, RELE, ambiente, mensagens, peca, periferico
from pcbsim import kicad, kicad_pcb
from pcbsim.biblioteca import nao_montado

# Como o `kicad-cli sch export netlist` escreve o DNP (KiCad 7 a 10): uma propriedade sem valor.
NETLIST = """(export (version "E")
  (design (source "a.kicad_sch") (tool "Eeschema 9.0.2"))
  (components
    (comp (ref "J1") (value "Power") (libsource (lib "Connector") (part "Conn_01x02"))
      (property (name "Sheetname") (value "Raiz")))
    (comp (ref "R1") (value "1k") (footprint "Resistor_SMD:R_0603_1608Metric")
      (fields (field (name "Footprint") "Resistor_SMD:R_0603_1608Metric") (field (name "Datasheet") "~"))
      (libsource (lib "Device") (part "R") (description "Resistor"))
      (property (name "Sheetname") (value "Raiz")) (property (name "Sheetfile") (value "a.kicad_sch"))
      (property (name "dnp"))
      (property (name "ki_keywords") (value "R res resistor")))
    (comp (ref "D1") (value "LED_Red") (libsource (lib "Device") (part "LED")))
    (comp (ref "TP1") (value "Painel") (libsource (lib "Connector") (part "TestPoint"))
      (property (name "exclude_from_board")) (property (name "exclude_from_bom"))))
  (libparts
    (libpart (lib "Connector") (part "Conn_01x02") (pins (pin (num "1") (name "Pin_1")) (pin (num "2") (name "Pin_2"))))
    (libpart (lib "Connector") (part "TestPoint") (pins (pin (num "1") (name "1"))))
    (libpart (lib "Device") (part "R") (pins (pin (num "1") (name "~")) (pin (num "2") (name "~"))))
    (libpart (lib "Device") (part "LED") (pins (pin (num "1") (name "K")) (pin (num "2") (name "A")))))
  (nets
    (net (code "1") (name "+5V") (node (ref "J1") (pin "1")) (node (ref "R1") (pin "1")) (node (ref "TP1") (pin "1")))
    (net (code "2") (name "GND") (node (ref "J1") (pin "2")) (node (ref "D1") (pin "1")))
    (net (code "3") (name "Net-(D1-A)") (node (ref "R1") (pin "2")) (node (ref "D1") (pin "2")))))
"""


@pytest.mark.parametrize("dnp", [True, False])
def test_dnp_da_netlist_do_kicad_cli(tmp_path, dnp):
    f = tmp_path / "a.net"
    f.write_text(NETLIST if dnp else NETLIST.replace('(property (name "dnp"))', ""))
    nl = kicad.load(f)
    assert nao_montado(nl.components["R1"]) == dnp and not nao_montado(nl.components["D1"])
    assert nl.components["TP1"].fields.get("exclude_from_board") == "yes" and "exclude_from_board" not in nl.components["R1"].fields
    amb = ambiente(tmp_path, *nl.components.values())
    i = amb.dc.resolver().componentes["D1"]["i_a"] or 0.0
    assert (i > 2e-3) == (not dnp), i  # sem a R1 montada, o LED não acende


def test_resistencia_nao_montada_corta_o_caminho_ate_ao_gpio(tmp_path):
    """Jumper de 0 Ω por montar entre o GPIO e o LED; a base de um transístor pela mesma razão."""
    pecas = [J("J1", "+5V"), LDO(), ESP({2: "A", 4: "B"}), LED("D1", "LEDA", "K1"), R("R2", "330", "K1", "GND"),
             NPN("Q1", "MMBT3904", "BOB", "BASE", "GND"), RELE("K1", "+5V", "BOB", "+5V", "SAI")]
    montado = ambiente(tmp_path, *pecas, R("R1", "0", "A", "LEDA"), R("R3", "1k", "B", "BASE"))
    assert periferico(montado, "D1").gpio == 2 and periferico(montado, "K1").gpio == 4
    amb = ambiente(tmp_path, *pecas, R("R1", "0", "A", "LEDA", dnp="yes"), R("R3", "1k", "B", "BASE", dnp="yes"))
    assert not [p.ref for p in amb.perifericos if p.gpio in (2, 4)]
    assert mensagens(amb, "aviso", "D1: LED que nunca acende") == ["D1: LED que nunca acende: na ligação dele, R1 não é montado (DNP)."]
    assert mensagens(amb, "aviso", "K1: relé que nunca fecha") == ["K1: relé que nunca fecha: na ligação dele, R3 não é montado (DNP)."]
    assert not mensagens(amb, "erro")


def test_pecas_nao_montadas_nao_sao_perifericos_nem_fontes(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({4: "B", 5: "SAIDA"}),
                   NPN("Q1", "MMBT3904", "BOB", "BASE", "GND"), R("R3", "1k", "B", "BASE"),
                   peca("K1", "SRD-05VDC-SL-C", "Relay:SRD", {"1": ("A1", "+5V"), "2": ("A2", "BOB"), "3": ("COM", "+5V"),
                                                             "4": ("NO", "SAI"), "5": ("NC", "")}, dnp="yes"),
                   peca("J2", "Alimentação 12 V", "Connector:Conn_01x02", {"1": ("", "+12V"), "2": ("", "GND")}, dnp="yes"),
                   peca("J3", "Saídas", "Connector:Conn_01x02", {"1": ("", "SAIDA"), "2": ("", "GND")}, dnp="yes"))
    assert {p.ref for p in amb.perifericos} == {"J1"}
    assert not [m for m in mensagens(amb) if "+12V" in m or "K1" in m]


def test_transistor_nao_montado_nao_comanda(tmp_path):
    q = NMOS("Q1", "AO3400A", "SAI", "A", "GND")
    q.fields["dnp"] = "yes"
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({2: "A"}), q, LED("D1", "LA", "SAI"), R("R1", "330", "+5V", "LA"),
                   peca("J2", "Contactor", "Connector:Conn_01x02", {"1": ("", "SAI"), "2": ("", "+5V")}))
    assert not [p.ref for p in amb.perifericos if p.gpio == 2]


def test_mcu_nao_montado_nao_e_o_da_placa(tmp_path):
    """Placa preparada para dois módulos, só com um montado."""
    u1 = ESP({2: "A"}, ref="U1")
    u1.fields["dnp"] = "yes"
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO("U5"), u1, ESP({4: "A"}, ref="U2"), LED("D1", "A", "K"), R("R1", "330", "K", "GND"))
    assert amb.mcu.ref == "U2" and periferico(amb, "D1").gpio == 4


# --- a placa física: o DNP e as nets dos pads na vista 3D ----------------------------

PCB = """(kicad_pcb (version 20260206) (generator "pcbnew") (generator_version "10.0") (general (thickness 1.6))
  (layers (0 "F.Cu" signal) (2 "B.Cu" signal))
  (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts") (stroke (width 0.1) (type solid)) (fill no))
  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (at 10 10)
    (property "Reference" "R1" (at 0 0 0) (layer "F.SilkS")) (property "Value" "1k" (at 0 0 0) (layer "F.Fab"))
    (attr smd exclude_from_bom dnp)
    (pad "1" smd roundrect (at -0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25) (net "/A"))
    (pad "2" smd roundrect (at 0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25) (net "GND")))
  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (at 10 15)
    (property "Reference" "R2" (at 0 0 0) (layer "F.SilkS")) (property "Value" "1k" (at 0 0 0) (layer "F.Fab"))
    (attr smd)
    (pad "1" smd roundrect (at -0.8 0) (size 0.8 0.95) (layers "F.Cu" "F.Mask" "F.Paste") (roundrect_rratio 0.25) (net "/A")))
)
"""
NUMEROS = {'(net "/A")': '(net 1 "/A")', '(net "GND")': '(net 2 "GND")'}


@pytest.mark.parametrize("com_numeros", [False, True])
def test_vista_3d_dnp_e_net_dos_pads(tmp_path, com_numeros):
    """O DNP vem no meio dos atributos da footprint; as nets do KiCad 10 não têm número."""
    texto = PCB
    for novo, velho in NUMEROS.items() if com_numeros else ():
        texto = texto.replace(novo, velho)
    f = tmp_path / "p.kicad_pcb"
    f.write_text(texto)
    comp = {c["ref"]: c for c in kicad_pcb.parse_pcb(f)["componentes"]}
    assert comp["R1"]["dnp"] and not comp["R2"]["dnp"]
    assert [p["net"] for p in comp["R1"]["pads"]] == ["/A", "GND"] and comp["R2"]["pads"][0]["net"] == "/A"
