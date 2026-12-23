"""MOSFETs na solução DC: desligados não conduzem, ligados dão o mesmo que o ngspice."""

import pytest
from placas import D, ESP, J, LDO, LED, NMOS, PMOS, R, RELE, ambiente, periferico, spice_de

from pcbsim import spice
from pcbsim.eletrico import Mosfet, Resistor, solve

BASE = (J("J1", "+5V"), LDO())
needs_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem libngspice")


def _led_com_nmos(valor):
    return (*BASE, ESP({4: "PORTA"}), LED("D1", "ANODO", "DRENO"), R("R1", "330", "+3V3", "ANODO"),
            NMOS("Q1", valor, "DRENO", "PORTA", "GND"), R("R2", "100k", "PORTA", "GND"))


@pytest.mark.parametrize("valor", ["AO3400A", "BSS138", "Q_NMOS"])
def test_nmos_com_o_gpio_a_zero_nao_acende_o_led(tmp_path, valor):
    amb = ambiente(tmp_path, *_led_com_nmos(valor))
    d1 = periferico(amb, "D1")
    assert d1.gpio == 4 and d1.ativo == "alto"
    assert d1.detalhes["eletrico"]["0"]["i_ma"] == 0.0
    assert d1.detalhes["eletrico"]["1"]["i_ma"] > 1.0
    assert amb.dc.resolver({4: "0"}).componentes["D1"]["i_a"] == pytest.approx(0, abs=1e-7)


@pytest.mark.parametrize("valor", ["AO3400A", "BSS138"])
def test_rele_com_nmos_abre_com_o_gpio_a_zero(tmp_path, valor):
    pecas = (*BASE, ESP({4: "PORTA"}), RELE("K1", "+5V", "DRENO", "SAIDA_COM", "SAIDA_NO"), D("D2", "DRENO", "+5V"),
             NMOS("Q1", valor, "DRENO", "PORTA", "GND"), R("R2", "100k", "PORTA", "GND"))
    amb = ambiente(tmp_path, *pecas)
    k1 = periferico(amb, "K1")
    assert k1.ativo == "alto"
    assert k1.detalhes["eletrico"]["0"]["v_bobina"] == 0.0 and k1.detalhes["eletrico"]["1"]["v_bobina"] > 4.5
    # Depois de fechar, volta a abrir: o relé só liberta abaixo de 10 % da tensão nominal.
    assert amb.dc.resolver({4: "1"}).reles["K1"] is True
    assert amb.dc.resolver({4: "0"}).reles["K1"] is False


def test_pmos_do_lado_da_alimentacao(tmp_path):
    pecas = (*BASE, ESP({4: "PORTA"}), PMOS("Q1", "AO3401A", "SAIDA", "PORTA", "+3V3"), R("R2", "100k", "PORTA", "+3V3"),
             R("R1", "330", "SAIDA", "ANODO"), LED("D1", "ANODO", "GND"))
    amb = ambiente(tmp_path, *pecas)
    desligado, ligado = amb.dc.resolver({4: "1"}), amb.dc.resolver({4: "0"})
    assert desligado.componentes["D1"]["i_a"] == pytest.approx(0, abs=1e-7)
    assert ligado.componentes["D1"]["i_a"] > 3e-3


def test_diodo_de_corpo_conduz_ao_contrario():
    """Com a porta à fonte, um NMOS só conduz da fonte para o dreno, pelo díodo de corpo."""
    q = Mosfet("Q1", "D", "S", "S", 1.0, 2.5, 0.05)
    carga = Resistor("R1", "D", "GND", 1000.0)
    ctx, ok = solve([q, carga], ["D"], {"S": 5.0, "GND": 0.0})
    assert ok and 4.2 < ctx.v("D") < 4.6  # 5 V menos a queda do díodo
    assert q.corrente(ctx) == pytest.approx(-ctx.v("D") / 1000.0, rel=1e-6)
    ctx, ok = solve([q, carga], ["D"], {"S": 0.0, "GND": 5.0})  # ao contrário: cortado
    assert ok and ctx.v("D") == pytest.approx(5.0, abs=1e-3)


@needs_ngspice
@pytest.mark.parametrize("nivel", ["0", "1"])
@pytest.mark.parametrize("pecas", [
    _led_com_nmos("AO3400A"), _led_com_nmos("BSS138"),
    (*BASE, ESP({4: "PORTA"}), PMOS("Q1", "AO3401A", "SAIDA", "PORTA", "+3V3"), R("R2", "100k", "PORTA", "+3V3"),
     R("R1", "330", "SAIDA", "ANODO"), LED("D1", "ANODO", "GND")),
], ids=["AO3400A", "BSS138", "AO3401A"])
def test_mosfet_da_o_mesmo_que_o_ngspice(tmp_path, pecas, nivel):
    amb = ambiente(tmp_path, *pecas)
    ns = spice_de(amb, *pecas, niveis={4: nivel}, amperimetros={"D1"})
    r = spice.Ngspice.carregar().correr(ns.texto, "op")
    i_spice = r[ns.amperimetros["D1"]][0]
    i_dc = amb.dc.resolver({4: nivel}).componentes["D1"]["i_a"]
    assert i_dc == pytest.approx(i_spice, abs=2e-5, rel=0.02)
    assert (i_dc > 1e-3) == (nivel == ("0" if "AO3401A" in {c.value for c in pecas} else "1"))
