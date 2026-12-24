"""Relés: a tensão da bobina de uma ficha genérica, os símbolos do KiCad sem nomes nos pinos e o segundo polo."""

import pytest
from placas import ESP, J, LDO, LED, NMOS, R, ambiente, mensagens, peca, periferico, spice_de

from pcbsim import biblioteca, spice


def _base(io=None):
    return [J("J1", "+5V"), LDO(), ESP(io or {}), R("R91", "10k", "+3V3", "EN")]


def _spdt(ref="K1", valor="G2RL-1", a="+5V", b="K", com="COM", no="NO", nc="NC", lib="Relay:Relay_SPDT"):
    return peca(ref, valor, lib, {"A1": ("", a), "A2": ("", b), "11": ("", com), "14": ("", no), "12": ("", nc)})


def _dpdt(ref="K1", valor="G2RL-2-DC5", a="+5V", b="K", polos=(("C1", "NO1", "NC1"), ("C2", "NO2", "NC2"))):
    pinos = {"A1": ("", a), "A2": ("", b)}
    for k, (com, no, nc) in enumerate(polos, 1):
        pinos |= {f"{k}1": ("", com), f"{k}4": ("", no), f"{k}2": ("", nc)}
    return peca(ref, valor, "Relay:Relay_DPDT", pinos)


@pytest.mark.parametrize("valor, v", [
    ("G5LE-1-DC12", 12), ("G5LE-1 DC5V", 5), ("SRD-24VDC-SL-C", 24), ("JQC-3FF-S-Z 12VDC", 12), ("HF115F/024-1ZS3", 24), ("RT314012", 12),
    ("FINDER-40.52.9.024.0000", 24), ("10A 250VAC 30VDC 9V", 9), ("G2R-1 DC48", 48),
    ("G5LE-1", None), ("Relay_SPDT", None), ("1393212-8", None), ("10A 250VAC", None),
])
def test_tensao_da_bobina_pelo_valor(valor, v):
    assert biblioteca.tensao_da_bobina(peca("K1", valor, "Relay:Relay_SPDT", {})) == v


def test_rele_de_12_v_nao_e_um_de_5_v(tmp_path):
    """Um relé de 12 V ligado aos 5 V nunca fecha: tomado por um de 5 V, a placa parecia boa."""
    amb = ambiente(tmp_path, *_base({4: "IO4"}), _spdt(valor="G2RL-1-DC12"), NMOS("Q1", "2N7002", "K", "IO4", "GND"))
    (m,) = [m for m in mensagens(amb, "erro") if m.startswith("K1")]
    assert "nunca fecha" in m and "12 V" in m


@pytest.mark.parametrize("alim, v, ohm", [("+12V", 12, 400), ("+24V", 24, 1600), ("+5V", 5, 69.4)])
def test_sem_a_tensao_no_valor_conta_a_da_alimentacao(tmp_path, alim, v, ohm):
    pecas = [*_base({4: "IO4"}), *([J("J2", alim)] if alim != "+5V" else []), _spdt(a=alim), NMOS("Q1", "2N7002", "K", "IO4", "GND")]
    amb = ambiente(tmp_path, *pecas)
    e = biblioteca.default().identificar(pecas[-2]).peca.eletrico
    assert (e["v_bobina_v"], e["r_bobina_ohm"]) == (v, pytest.approx(ohm, abs=0.1))
    assert not mensagens(amb, "erro") and periferico(amb, "K1").ativo == "alto"
    assert any("K1" in m and f"{v} V" in m and "não diz a tensão da bobina" in m for m in mensagens(amb, "info"))


@pytest.mark.parametrize("lib", ["Relay:SANYOU_SRD_Form_C", "Relay:G5LE-1"])
def test_simbolos_do_kicad_sem_nomes_nos_pinos(tmp_path, lib):
    """A bobina são os pinos 2 e 5; com o 1 e o 2, o relé ficava ligado entre o comum e a bobina."""
    k = peca("K1", "SRD-05VDC-SL-C", lib, {"5": ("~", "+5V"), "2": ("~", "K"), "1": ("~", "+5V"), "3": ("~", "NO"), "4": ("~", "NC")})
    amb = ambiente(tmp_path, *_base({4: "IO4"}), k, NMOS("Q1", "2N7002", "K", "IO4", "GND"), R("R1", "1k", "NO", "LA"), LED("D1", "LA", "GND"),
                   R("R2", "10k", "NC", "GND"))
    assert not mensagens(amb, "erro") and (periferico(amb, "K1").gpio, periferico(amb, "K1").ativo) == (4, "alto")
    for nivel, no, nc in (("0", 0.0, 5.0), ("1", 5.0, 0.0)):
        sol = amb.dc.resolver({4: nivel})
        assert (sol.nets["NO"] or 0.0) == pytest.approx(no, abs=0.05) and (sol.nets["NC"] or 0.0) == pytest.approx(nc, abs=0.05)


def test_rele_sem_os_pinos_da_bobina_avisa(tmp_path):
    """Um símbolo próprio com os pinos só numerados: não se adivinha qual é a bobina."""
    k = peca("K1", "SRD-05VDC-SL-C", "minhas:RELE", {str(n): ("", x) for n, x in enumerate(("COM", "K", "NO", "NC", "+5V"), 1)})
    amb = ambiente(tmp_path, *_base({4: "IO4"}), k, NMOS("Q1", "2N7002", "K", "IO4", "GND"))
    assert any(m.startswith("K1") and "bobina" in m for m in mensagens(amb, "aviso"))


def test_o_segundo_polo_tambem_fecha(tmp_path):
    pecas = [*_base({4: "IO4"}), _dpdt(polos=(("+5V", "NO1", "NC1"), ("+3V3", "NO2", "NC2"))), NMOS("Q1", "2N7002", "K", "IO4", "GND"),
             *(R(f"R{i}", "10k", n, "GND") for i, n in enumerate(("NO1", "NC1", "NO2", "NC2"), 1))]
    amb = ambiente(tmp_path, *pecas)
    for nivel, esperado in (("0", (0.0, 5.0, 0.0, 3.3)), ("1", (5.0, 0.0, 3.3, 0.0))):
        sol = amb.dc.resolver({4: nivel})
        assert [sol.nets[n] or 0.0 for n in ("NO1", "NC1", "NO2", "NC2")] == pytest.approx(esperado, abs=0.05)


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_o_segundo_polo_no_ngspice(tmp_path):
    pecas = [*_base({4: "IO4"}), _dpdt(polos=(("+5V", "NO1", "NC1"), ("+3V3", "NO2", "NC2"))), NMOS("Q1", "2N7002", "K", "IO4", "GND"),
             *(R(f"R{i}", "10k", n, "GND") for i, n in enumerate(("NO1", "NC1", "NO2", "NC2"), 1))]
    amb = ambiente(tmp_path, *pecas)
    for nivel, esperado in (("0", (0.0, 5.0, 0.0, 3.3)), ("1", (5.0, 0.0, 3.3, 0.0))):
        ns = spice_de(amb, *pecas, niveis={4: nivel})
        v = spice.Ngspice.carregar().correr(ns.texto, "op")
        assert [v[ns.no(n).lower()][-1] for n in ("NO1", "NC1", "NO2", "NC2")] == pytest.approx(esperado, abs=0.05)


def test_segundo_polo_em_serie_na_alimentacao(tmp_path):
    """O segundo contacto a dar os 5 V ao regulador do MCU: fecha com a bobina, que um botão liga."""
    k = _dpdt(a="+12V", b="B", valor="G2RL-2-DC12", polos=(("C1", "NO1", "NC1"), ("+5V", "+5V_SW", "NC2")))
    sw = peca("SW1", "SS12D00", "Switch:SW_SPST", {"1": ("A", "B"), "2": ("B", "GND")})
    amb = ambiente(tmp_path, J("J1", "+5V"), J("J2", "+12V"), k, sw, LDO(entrada="+5V_SW"), ESP({}), R("R91", "10k", "+3V3", "EN"))
    assert amb.rails["+5V_SW"] == pytest.approx(5.0) and amb.rails["+3V3"] == pytest.approx(3.3)
