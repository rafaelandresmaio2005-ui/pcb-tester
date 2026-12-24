"""O pino do MCU solto (no arranque, em reset ou como entrada): o que o circuito faz sem o firmware."""

import pytest
from placas import D, ESP, J, LDO, LED, NMOS, NPN, R, RELE, ambiente, mensagens, periferico

from pcbsim.qemu import GPIO_ENABLE_W1TC, GPIO_ENABLE_W1TS, GPIO_OUT_W1TC, GPIO_OUT_W1TS, GpioTracker
from pcbsim.sim import OutputModel, make_model


def _rele(puxa_para):
    """Relé com um BC817 no GPIO4 e 10 kΩ do pino a `puxa_para`; uma carga nos contactos."""
    return (J("J1", "+5V"), LDO(), ESP({4: "CMD"}), RELE("K1", "+5V", "COL", "CARGA_COM", "CARGA_NO"), D("D1", "COL", "+5V"),
            NPN("Q1", "BC817", "COL", "BASE", "GND"), R("R1", "1k", "CMD", "BASE"), R("R2", "10k", "CMD", puxa_para),
            J("J2", "CARGA_COM", "CARGA_NO", valor="Carga"))


def _modelo(p):
    m = make_model(p)
    assert isinstance(m, OutputModel)
    return m


def test_rele_que_fecha_com_o_pino_solto(tmp_path):
    amb = ambiente(tmp_path, *_rele("+3V3"))
    k1 = periferico(amb, "K1")
    assert k1.ativo == "alto"
    assert k1.detalhes["eletrico"]["z"]["v_bobina"] > 4.5
    avisos = [a for a in amb.avisos if a.gravidade == "aviso" and "K1" in a.refs and "solto" in a.mensagem]
    assert len(avisos) == 1 and "GPIO4" in avisos[0].mensagem

    m, carga = _modelo(k1), _modelo(periferico(amb, "J2"))
    assert m.ativo and carga.ativo  # antes de o firmware mexer no pino, como na placa real
    t = GpioTracker(on_change=lambda s, g, n: (m.update(s), carga.update(s)))
    t.write(GPIO_ENABLE_W1TS, 1 << 4)  # pinMode(4, OUTPUT) com o pino a 0: abre
    assert not m.ativo and not carga.ativo
    t.write(GPIO_OUT_W1TS, 1 << 4)
    assert m.ativo and carga.ativo
    t.write(GPIO_OUT_W1TC, 1 << 4)
    assert not m.ativo
    t.write(GPIO_ENABLE_W1TC, 1 << 4)  # volta a entrada (ou o chip em reset): fecha outra vez
    assert m.ativo and carga.ativo


def test_com_pull_down_o_rele_fica_aberto_no_arranque(tmp_path):
    amb = ambiente(tmp_path, *_rele("GND"))
    k1 = periferico(amb, "K1")
    assert k1.detalhes["eletrico"]["z"]["v_bobina"] == 0.0
    assert not any("K1" in m and "solto" in m for m in mensagens(amb))
    assert not _modelo(k1).ativo and not _modelo(periferico(amb, "J2")).ativo


def test_led_aceso_com_o_pino_solto(tmp_path):
    """LED da alimentação ao GPIO com uma resistência à massa: o GPIO a 1 apaga-o, solto fica aceso."""
    pecas = (J("J1", "+5V"), LDO(), ESP({4: "CMD"}), LED("D1", "+3V3", "K"), R("R1", "100", "K", "CMD"), R("R2", "330", "CMD", "GND"))
    amb = ambiente(tmp_path, *pecas)
    d1 = periferico(amb, "D1")
    assert d1.ativo == "baixo" and d1.detalhes["eletrico"]["z"]["i_ma"] > 1
    assert _modelo(d1).ativo


def test_placa_sem_energia_nao_liga_nada_no_arranque(tmp_path):
    from pathlib import Path

    from pcbsim.sim import Simulacao

    amb = ambiente(tmp_path, *_rele("+3V3"))
    amb.alimentacao = "sem tensão"
    s = Simulacao(amb, Path("x.bin"), sem_firmware=True)
    assert not any(m.ativo for m in s.models if isinstance(m, OutputModel))


@pytest.mark.parametrize("solto,esperado", [(True, True), (False, False)])
def test_modelo_segue_o_estado_solto(solto, esperado):
    from pcbsim.board import Periferico

    p = Periferico("rele", "K1", 4, "alto", "", {"eletrico": {"solto": solto}})
    m = OutputModel(p)
    m.update(GpioTracker().state)
    assert m.ativo is esperado


def _low_side(fonte="GND", puxa_para="GND"):
    """Saída low-side para uma bobina fora da placa: NMOS no GPIO5, dreno no conector J3."""
    return (J("J1", "+5V"), LDO(), ESP({5: "CMD"}), R("R1", "100", "CMD", "PORTA"), R("R2", "100k", "PORTA", puxa_para),
            NMOS("Q1", "AO3400A", "CONTACTOR_LS", "PORTA", fonte), J("J3", "CONTACTOR_LS", valor="Contactor"))


def test_saida_low_side_segue_o_transistor(tmp_path):
    amb = ambiente(tmp_path, *_low_side())
    s = periferico(amb, "J3.1")
    assert s.detalhes["saida"] == "low-side" and s.ativo == "alto"
    m = _modelo(s)
    assert not m.ativo
    t = GpioTracker(on_change=lambda st, g, n: m.update(st))
    t.write(GPIO_OUT_W1TS, 1 << 5)
    assert not m.ativo  # ainda é uma entrada: o pull-down mantém o transístor cortado
    t.write(GPIO_ENABLE_W1TS, 1 << 5)
    assert m.ativo and "conduz" in m.card()["texto"]
    assert not mensagens(amb, "erro")


def test_saida_low_side_sem_a_massa_nunca_liga(tmp_path):
    """A pista da fonte do MOSFET à massa falta: o contactor nunca fecha, por mais que o firmware mande."""
    amb = ambiente(tmp_path, *_low_side(fonte="Net-(Q1-S)"))
    s = periferico(amb, "J3.1")
    assert s.ativo == "nunca"
    assert any("J3.1" in m and "Q1" in m for m in mensagens(amb, "erro"))
    m = _modelo(s)
    t = GpioTracker(on_change=lambda st, g, n: m.update(st))
    t.write(GPIO_ENABLE_W1TS, 1 << 5)
    t.write(GPIO_OUT_W1TS, 1 << 5)
    assert not m.ativo


def test_saida_low_side_que_conduz_com_o_pino_solto(tmp_path):
    amb = ambiente(tmp_path, *_low_side(puxa_para="+3V3"))
    s = periferico(amb, "J3.1")
    assert s.ativo == "alto" and _modelo(s).ativo
    assert any("J3.1" in m and "solto" in m for m in mensagens(amb, "aviso"))
