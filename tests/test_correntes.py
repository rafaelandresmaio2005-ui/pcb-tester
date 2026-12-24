"""Corrente máxima de LEDs, díodos e transístores, e o zener."""

import pytest
from placas import D, ESP, J, LED, NMOS, NPN, R, SW, ambiente, mensagens, peca, spice_de

from pcbsim import eletrico, spice


def _z(ref, valor, a, k, lib="Device:D_Zener"):
    return peca(ref, valor, lib, {"1": ("K", k), "2": ("A", a)})


def _erros(amb):
    return mensagens(amb, "erro", "acima do máximo")


def test_led_de_alimentacao(tmp_path):
    amb = ambiente(tmp_path, ESP({}), J("J1", "+3V3"), R("R1", "47", "+3V3", "MEIO"), LED("D1", "MEIO", "GND"))
    (m,) = _erros(amb)
    assert m.startswith("D1: passam ") and "no LED, acima do máximo (25,0 mA)" in m
    amb = ambiente(tmp_path, ESP({}), J("J1", "+3V3"), R("R1", "330", "+3V3", "MEIO"), LED("D1", "MEIO", "GND"))
    assert not _erros(amb)


def test_transistor_so_com_a_saida_ligada(tmp_path):
    amb = ambiente(tmp_path, ESP({4: "SAIDA"}), J("J1", "+3V3"), J("J2", "+5V"), R("R1", "15", "+5V", "CARGA"), R("R2", "220", "SAIDA", "BASE"),
                   NPN("Q1", "MMBT3904", "CARGA", "BASE", "GND"), R("R3", "1k", "SAIDA", "LED"), LED("D1", "LED", "GND"))
    (m,) = _erros(amb)
    assert m.startswith("Q1: passam ") and "no coletor com o GPIO4 a 1, acima do máximo (200,0 mA)" in m


def test_mosfet_com_o_interruptor_fechado(tmp_path):
    pecas = lambda q: (ESP({}), J("J1", "+3V3"), J("J2", "+5V"), R("R1", "15", "+5V", "CARGA"), SW("SW1", "+5V", "PORTA"),  # noqa: E731
                       R("R2", "10k", "PORTA", "GND"), NMOS("Q1", q, "CARGA", "PORTA", "GND"))
    (m,) = _erros(ambiente(tmp_path, *pecas("BSS138")))
    assert m.startswith("Q1: passam ") and "no dreno com o SW1 fechado, acima do máximo (200,0 mA)" in m
    assert not _erros(ambiente(tmp_path, *pecas("AO3400A")))
    assert not _erros(ambiente(tmp_path, *pecas("QUALQUER")))  # sem datasheet, sem máximo


def test_diodo_com_o_interruptor_fechado(tmp_path):
    amb = ambiente(tmp_path, ESP({}), J("J1", "+3V3"), J("J2", "+5V"), SW("SW1", "+5V", "X"), D("D1", "Y", "GND"), R("R1", "10", "X", "Y"))
    (m,) = _erros(amb)
    assert "D1: passam " in m and "no díodo com o SW1 fechado" in m


@pytest.mark.parametrize("valor, vz", [("BZX84C3V3", 3.3), ("BZT52C12", 12), ("BZX84-C5V1", 5.1), ("1N4733A", 5.1), ("1N4742A", 12), ("5V1", 5.1),
                                       ("MM3Z3V3", 3.3), ("12V", 12), ("Zener 4.7V", 4.7)])
def test_tensao_do_zener(valor, vz):
    assert eletrico.zener(_z("D1", valor, "GND", "A"))[0] == vz


def test_zener_segura_a_tensao(tmp_path):
    pecas = (ESP({}), J("J1", "+3V3"), J("J2", "+5V"), R("R1", "1k", "+5V", "REF"), _z("D1", "BZX84C3V3", "GND", "REF"), R("R2", "100k", "REF", "GND"))
    amb = ambiente(tmp_path, *pecas)
    sol = amb.dc.resolver({})
    assert sol.nets["REF"] == pytest.approx(3.3, abs=0.05) and sol.componentes["D1"]["p_w"] == pytest.approx(3.3 * 1.7e-3, rel=0.1)
    assert not mensagens(amb, "aviso", "zener")
    # Direto, é um díodo.
    amb2 = ambiente(tmp_path, *pecas[:4], _z("D1", "BZX84C3V3", "REF", "GND"))
    assert amb2.dc.resolver({}).nets["REF"] == pytest.approx(0.65, abs=0.1)


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_zener_no_ngspice(tmp_path):
    pecas = (ESP({}), J("J1", "+3V3"), J("J2", "+5V"), R("R1", "1k", "+5V", "REF"), _z("D1", "BZX84C3V3", "GND", "REF"), R("R2", "100k", "REF", "GND"))
    amb = ambiente(tmp_path, *pecas)
    ns = spice_de(amb, *pecas)
    assert spice.Ngspice.carregar().correr(ns.texto, "op")[ns.nos["REF"]][0] == pytest.approx(amb.dc.resolver({}).nets["REF"], abs=0.03)


def test_tvs_com_o_simbolo_de_zener(tmp_path):
    amb = ambiente(tmp_path, ESP({}), J("J1", "+3V3"), R("R1", "1k", "+3V3", "REF"), _z("D1", "SMAJ33A", "GND", "REF"))
    assert not mensagens(amb, "aviso", "zener")


def test_zener_sem_tensao_avisa(tmp_path):
    amb = ambiente(tmp_path, ESP({}), J("J1", "+3V3"), R("R1", "1k", "+3V3", "REF"), _z("D1", "D_Zener", "GND", "REF"))
    assert mensagens(amb, "aviso", "não sei a tensão deste zener")
