"""Sistema de tração (pré-carga), ADC isolado e nó CAN."""

import math

from types import SimpleNamespace

import pytest

from pcbsim import precarga
from pcbsim.board import Periferico
from pcbsim.netlist import Component, Netlist, Pin
from pcbsim.sim import CanModel


def _sistema(**kw):
    det = {"acumulador_v": 600, "c_uf": 200, "r_pre_ohm": 2000, "saida_pre": "J1.6", "aux_pre": "J1.13",
           "saida_air_mais": "J1.5", "aux_air_mais": "J1.12", "saida_air_menos": "J1.10", "aux_air_menos": "J1.7", **kw}
    return precarga.sistema_de(det)


def _correr(s, segundos, saidas, sdc_v=12.0, dt=0.001):
    for _ in range(int(segundos / dt)):
        s.passo(dt, saidas, sdc_v)


def test_pre_carga_segue_o_rc():
    s = _sistema()
    _correr(s, 0.05, {"J1.10": True, "J1.6": True})
    assert s.aux("air_menos") and s.aux("pre") and not s.aux("air_mais")
    v0 = s.v_veiculo()
    _correr(s, 0.4, {"J1.10": True, "J1.6": True})  # τ = 2 kΩ · 200 µF = 0,4 s
    assert s.v_veiculo() == pytest.approx(600 - (600 - v0) * math.exp(-1), rel=0.01)


def test_bobinas_so_com_o_sdc_fechado_e_falhas():
    s = _sistema()
    _correr(s, 0.1, {"J1.10": True, "J1.6": True}, sdc_v=3.0)
    assert not s.aux("air_menos")
    s = _sistema(f2_aberto=True)
    _correr(s, 1.0, {"J1.10": True, "J1.6": True})
    assert s.v_veiculo() < 1
    s = _sistema(colados=["pre"])
    _correr(s, 0.05, {"J1.10": True, "J1.6": True})
    _correr(s, 0.2, {"J1.10": True, "J1.6": False})
    assert s.aux("pre")  # colado: não abre


def test_divisor_resolvido_com_a_entrada_do_adc():
    comps = {}
    def r(ref, a, b, v):
        c = Component(ref, v, "Device:R")
        c.pins.update({"1": Pin("1", "", a), "2": Pin("2", "", b)})
        comps[ref] = c
    r("R1", "/HV", "N1", "330k")
    r("R2", "N1", "/AIN", "330k")
    r("R3", "/AIN", "/REF", "3.32k 0.1%")
    j = Component("J1", "Conn", "Connector:Conn_01x02", "Connector:X")
    j.pins["1"] = Pin("1", "", "/HV")
    comps["J1"] = j
    nl = Netlist(components=comps)
    assert precarga._fonte_do_divisor(nl, "/AIN", "/REF") == "/HV"
    rb = 3320 * 250e3 / (3320 + 250e3)
    assert precarga._resolve_divisor(nl, "/HV", "/REF", "/AIN", 250e3) == pytest.approx(rb / (660e3 + rb))


def test_no_can_muda_so_os_dados_da_mensagem():
    m = CanModel(Periferico("can", "CAN", -1, "", "", {"periodicos": ["100#00@50", "200#AA@100"]}))
    assert m.set("100#01") and m.periodicos == ["100#01@50", "200#AA@100"]
    assert not m.set("100#01")
    assert m.set("300#02") and m.periodicos[-1] == "300#02@100"
    assert m.recebidas([(100, "101", "0100")]) and not m.recebidas([(200, "101", "0100")])


def test_mensagens_can_mal_escritas():
    m = CanModel(Periferico("can", "CAN", -1, "", "", {"periodicos": ["100#00@50"]}))
    # Sem período, com período 0, um ID de 29 bits sem o x, dados a meio e texto: nada muda.
    for mau in (["100#01"], ["100#01@0"], ["1ABCDEF0#01@50"], ["100#1@50"], ["ola"], ["100#01@50"] * 65, "zz#01"):
        with pytest.raises(ValueError):
            m.set(mau)
        assert m.periodicos == ["100#00@50"]
    amb = SimpleNamespace(avisos=[])
    p = precarga.periferico_can("CAN", "J1", {"periodicos": ["100#01@50", "100#01", "x1ABCDEF0#0102@100"]}, {}, amb)
    assert p.detalhes["periodicos"] == ["100#01@50", "x1ABCDEF0#0102@100"]
    assert [a.gravidade for a in amb.avisos] == ["erro"] and "100#01" in amb.avisos[0].mensagem
