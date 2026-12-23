"""GPIO que o circuito da placa leva acima do máximo do pino (3,6 V no ESP32), com o pino em entrada."""

import pytest

from placas import ESP, J, LDO, LED, NMOS, PMOS, R, ambiente, peca
from pcbsim import dc, projeto_sim

BASE = (J("J1", "+5V"), LDO())


def _botao(ref, a, b):
    return peca(ref, "SW_Push", "Switch:SW_Push", {"1": ("1", a), "2": ("2", b)})


def _con(ref, *nets, valor="Sinais"):
    return peca(ref, valor, "Connector:Conn_01x0" + str(len(nets)), {str(i + 1): ("", n) for i, n in enumerate(nets)})


def _cfg(tmp_path, v_max):
    f = tmp_path / "p.pcb_sim"
    f.write_text(f'''[projeto]
nome = "p"
[placa]
esquematico = "p.kicad_sch"
ligacoes = "esquema"
[[externo]]
id = "sensor"
tipo = "analogico"
conector = "J2.1"
[externo.parametros]
tensao_max_v = {v_max}
''')
    return projeto_sim.carregar(f)


def _avisos(tmp_path, *pecas, gpio=4, net="PINO"):
    amb = ambiente(tmp_path, *BASE, ESP({gpio: net}), *pecas)
    return [a for a in amb.avisos if a.tipo == "sobretensao"]


@pytest.mark.parametrize("pecas, corrente", [
    # Pull-up a 5 V em vez de 3,3 V: (5 V - 3,6 V) / R.
    ((R("R1", "1k", "+5V", "PINO"), _botao("SW1", "PINO", "GND")), "1,4 mA"),
    ((R("R1", "10k", "+5V", "PINO"), _con("J2", "PINO", "GND")), "0,14 mA"),
    # Porta de um P-MOSFET alimentado a 5 V, com o pull-up à fonte.
    ((PMOS("Q1", "AO3401A", "SAI", "PINO", "+5V"), R("R1", "4k7", "PINO", "+5V"), R("R2", "100", "SAI", "GND")), "0,3 mA"),
    # Divisor com a resistência de baixo por ligar (10 kΩ do +5V ao pino, 20 kΩ a uma ilha).
    ((R("R1", "10k", "+5V", "PINO"), R("R2", "20k", "PINO", "Ilha")), "0,14 mA"),
])
def test_pull_up_a_5v(tmp_path, pecas, corrente):
    av = _avisos(tmp_path, *pecas)
    assert len(av) == 1 and av[0].gravidade == "erro", av
    m = av[0].mensagem
    assert "GPIO4 do U1" in m and "5 V" in m and "3,6 V" in m and corrente in m and "R1" in m
    assert "U1" in av[0].refs


def test_botao_ao_5v_so_com_o_botao_premido(tmp_path):
    av = _avisos(tmp_path, R("R1", "10k", "PINO", "GND"), _botao("SW1", "+5V", "PINO"))
    assert len(av) == 1 and av[0].gravidade == "erro"
    assert "com o SW1 fechado" in av[0].mensagem and "GPIO4" in av[0].mensagem and "destruído" in av[0].mensagem


def test_corrente_muito_pequena_e_so_um_aviso(tmp_path):
    av = _avisos(tmp_path, R("R1", "100k", "+5V", "PINO"), _con("J2", "PINO", "GND"))
    assert [a.gravidade for a in av] == ["aviso"] and "14 µA" in av[0].mensagem


@pytest.mark.parametrize("pecas", [
    (R("R1", "10k", "+3V3", "PINO"), _botao("SW1", "PINO", "GND")),  # pull-up certo
    (R("R1", "10k", "+5V", "PINO"), R("R2", "20k", "PINO", "GND")),  # divisor de 5 V: 3,33 V
    (R("R1", "330", "+5V", "K"), LED("D1", "K", "PINO")),  # LED a 5 V comandado a zero: ~3 µA com o pino solto
    (R("R1", "10k", "PINO", "GND"), NMOS("Q1", "AO3400A", "SAI", "PINO", "GND"), R("R2", "1k", "+5V", "SAI")),
])
def test_circuitos_certos_nao_dao_aviso(tmp_path, pecas):
    assert _avisos(tmp_path, *pecas) == []


def test_ligado_diretamente_ao_5v_so_um_erro(tmp_path):
    av = _avisos(tmp_path, net="+5V")
    assert len(av) == 1 and "está ligado a +5V" in av[0].mensagem


def test_entrada_analogica_no_maximo(tmp_path):
    """Um externo analógico até 5 V ligado diretamente ao pino (o divisor certo não dá aviso)."""
    cfg = _cfg(tmp_path, 5.0)
    amb = ambiente(tmp_path, *BASE, ESP({34: "PINO"}), _con("J2", "PINO", "GND"), cfg=cfg)
    av = [a for a in amb.avisos if a.tipo == "sobretensao"]
    assert len(av) == 1 and "com 5 V no J2.1" in av[0].mensagem and "14 mA" in av[0].mensagem
    amb = ambiente(tmp_path, *BASE, ESP({34: "PINO"}), _con("J2", "FORA", "GND"), R("R1", "10k", "FORA", "PINO"),
                   R("R2", "20k", "PINO", "GND"), cfg=cfg)
    assert not [a for a in amb.avisos if a.tipo == "sobretensao"]


def test_a_verificacao_nao_mexe_no_estado_da_placa(tmp_path):
    amb = ambiente(tmp_path, *BASE, ESP({4: "PINO", 5: "B"}), R("R1", "10k", "+5V", "PINO"),
                   peca("K1", "SRD-05VDC-SL-C", "Relay:SRD", {"1": ("A1", "+5V"), "2": ("A2", "BOB"), "3": ("COM", "+5V"),
                                                             "4": ("NO", "SAI"), "5": ("NC", "")}), _botao("SW1", "BOB", "GND"))
    antes = dict(amb.dc.reles), dict(amb.dc._palpite)
    assert antes[0] == {"K1": False}
    assert dc.avisos_pinos(amb.dc, amb) and (amb.dc.reles, amb.dc._palpite) == antes
