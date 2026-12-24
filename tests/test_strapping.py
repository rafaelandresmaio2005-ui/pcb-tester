"""Pinos de strapping que o circuito põe no nível errado no arranque."""

import pytest
from placas import ESP, J, LED, R, ambiente, mensagens


def _avisos(tmp_path, io, *pecas, **k):
    return ambiente(tmp_path, ESP(io, **k), J("J1", "+3V3"), *pecas)


@pytest.mark.parametrize("r, erro", [("4k7", True), ("10k", True), ("470k", False)])  # contra o pull-down interno de 45 kΩ
def test_gpio12_com_pull_up(tmp_path, r, erro):
    amb = _avisos(tmp_path, {12: "X"}, R("R1", r, "+3V3", "X"))
    m = mensagens(amb, "erro", "Pino de strapping: o GPIO12")
    assert bool(m) is erro and (not erro or "(R1)" in m[0] and "1,8 V à flash" in m[0])


def test_gpio12_direto_a_alimentacao(tmp_path):
    assert mensagens(_avisos(tmp_path, {12: "+3V3"}), "erro", "Pino de strapping: o GPIO12")


def test_gpio0_puxado_a_massa(tmp_path):
    assert mensagens(_avisos(tmp_path, {0: "X"}, R("R1", "1k", "X", "GND")), "erro", "modo de programação")
    # Um LED ao GPIO0 com 1 kΩ deixa-o a meio (o pull-up interno não chega).
    assert mensagens(_avisos(tmp_path, {0: "X"}, R("R1", "1k", "X", "M"), LED("D1", "M", "GND")), "aviso", "ao acaso")
    assert not mensagens(_avisos(tmp_path, {0: "X"}, R("R1", "10k", "+3V3", "X")), texto="Pino de strapping")


def test_pinos_soltos_nao_avisam(tmp_path):
    assert not mensagens(_avisos(tmp_path, {0: "A", 12: "B", 15: "C", 2: "D"}, R("R1", "1M", "A", "E")), texto="Pino de strapping")
