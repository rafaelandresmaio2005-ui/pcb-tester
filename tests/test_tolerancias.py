"""Pior caso das resistências: níveis das entradas do MCU e saída dos reguladores ajustáveis."""

import pytest
from placas import ESP, LDO, J, R, ambiente, peca

from pcbsim import tolerancias


def avisos(tmp_path, ra, rb, *extra):
    """5 V por um divisor para o GPIO4: V = 5·rb/(ra+rb); VIH = 0,75·3,3 = 2,475 V (escreve-se 2,47)."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({4: "/SENTE"}), R("R1", ra, "+5V", "/SENTE"), R("R2", rb, "/SENTE", "GND"), *extra)
    return amb, tolerancias.avisos_entradas(amb.dc, amb, amb.bib)


def test_divisor_que_so_passa_com_os_valores_exatos(tmp_path):
    amb, av = avisos(tmp_path, "9.6k", "10k")  # 2,551 V: 3 % acima do VIH
    assert len(av) == 1 and av[0].gravidade == "aviso" and "R1, R2" in av[0].mensagem and "Supus 5 %" in av[0].mensagem
    # À mão: R1 +5 % -> 5·10/(10,08+10) = 2,490 V (-0,061); R2 -5 % -> 5·9,5/(9,6+9,5) = 2,487 V (-0,064); soma: 2,426 V
    assert "2,43 V" in av[0].mensagem and "2,47 V" in av[0].mensagem
    assert amb.dc.resolver({}).nets["/SENTE"] == pytest.approx(5 * 10 / 19.6, abs=0.01)  # ficou tudo como estava


def test_com_resistencias_de_1_por_cento_ja_nao_avisa(tmp_path):
    assert avisos(tmp_path, "9.6k 1%", "10k 1%")[1] == []  # 2,551 V ± 0,025 V


def test_um_divisor_com_folga_nao_avisa(tmp_path):
    assert avisos(tmp_path, "5.6k", "10k")[1] == []


def test_passa_do_maximo_do_pino(tmp_path):
    amb, av = avisos(tmp_path, "4.7k", "12k")  # 3,593 V, abaixo dos 3,6 V do pino
    assert amb.dc.drive["v_max"] == pytest.approx(3.6, abs=0.35)
    if amb.dc.resolver({}).nets["/SENTE"] <= amb.dc.drive["v_max"]:
        assert any("acima do máximo do pino" in a.mensagem for a in av)


def test_tolerancia_escrita_no_valor():
    c = R("R1", "10k 0,1%", "A", "B")
    assert tolerancias.tolerancia(c) == (pytest.approx(0.001), False)
    c.value = "10k"
    assert tolerancias.tolerancia(c) == (tolerancias.TOL_SUPOSTA, True)


def test_saida_do_regulador_com_o_divisor_nos_extremos(tmp_path):
    u = peca("U9", "TPS62933", "x:TPS62933", {"1": ("RT", "RT"), "2": ("EN", "+12V"), "3": ("VIN", "+12V"), "4": ("GND", "GND"), "5": ("SW", "/SW"),
                                             "6": ("BST", "/BST"), "7": ("SS", "/SS"), "8": ("FB", "/FB")})
    lig = [J("J1", "+12V"), u, peca("L1", "10uH", "Device:L", {"1": ("", "/SW"), "2": ("", "/SAIDA")})]
    def ver(tol):
        amb = ambiente(tmp_path, *lig, R("R1", "31.6k" + tol, "/SAIDA", "/FB"), R("R2", "10k" + tol, "/FB", "GND"))
        return tolerancias.avisos_reguladores(amb.dc, amb.bib)
    av = ver("")
    # 0,8·(1 + 31,6/10) = 3,328 V; ±5 % em cada: 3,20 a 3,46 (R1) e 3,46 a 3,21 (R2); somados 3,08 a 3,59 V
    assert len(av) == 1 and "3,33 V" in av[0].mensagem and "3,08 V" in av[0].mensagem and "3,59 V" in av[0].mensagem
    assert ver(" 1%") == []
