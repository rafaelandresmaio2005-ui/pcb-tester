"""Árvore de alimentação (alimentacao.py): reguladores com a massa e o EN, e interruptores, jumpers, MOSFET,
contactos de relé e 0 Ω em série na alimentação."""

import pytest
from placas import (BOTAO, D, ESP, J, LDO, LDO_EN, LED, NMOS, NPN, PMOS, R, RELE, SW, ambiente, mensagens, modelo, peca,
                    periferico, simulacao, spice_de)

from pcbsim import spice


def _mcu(v33="+3V3", en="EN", io=None, massa="GND"):
    """O ESP32 com o pull-up do EN e um LED no GPIO4."""
    return [ESP({4: "SINAL", **(io or {})}, v33=v33, en=en, massa=massa), R("R91", "10k", v33, "EN"),
            R("R92", "330", "SINAL", "LED_A"), LED("D91", "LED_A", "GND")]


def _buck(*divisor, fb="FB"):
    """Um TPS62933 (buck ajustável, FB a 0,8 V) de +12V para +3V3, com a bobine e o divisor."""
    return [peca("U2", "TPS62933DRLR", "Regulator_Switching:TPS62933", {
        "1": ("RT", "unconnected-(U2-RT-Pad1)"), "2": ("EN", "unconnected-(U2-EN-Pad2)"), "3": ("VIN", "+12V"), "4": ("GND", "GND"),
        "5": ("SW", "SW"), "6": ("BST", "Net-(U2-BST)"), "8": ("FB", fb)}),
        peca("L1", "4.7uH", "Device:L", {"1": ("1", "SW"), "2": ("2", "+3V3")}), *divisor]


def _erros(amb):
    return mensagens(amb, "erro")


# --- reguladores: massa e EN --------------------------------------------------------


@pytest.mark.parametrize("ldo", [LDO, LDO_EN])
@pytest.mark.parametrize("massa", ["unconnected-(U2-GND-Pad1)", "Ilha-1-GND"])
def test_regulador_sem_massa_nao_regula(tmp_path, ldo, massa):
    amb = ambiente(tmp_path, J("J1", "+5V"), ldo(massa=massa), *_mcu())
    assert amb.rails["+3V3"] == 0.0 and amb.alimentacao
    assert any("U2" in m and "massa" in m for m in _erros(amb))


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_regulador_sem_massa_no_ngspice(tmp_path):
    pecas = [J("J1", "+5V"), LDO(massa="unconnected-(U2-GND-Pad1)"), R("R1", "1k", "+3V3", "GND"), *_mcu()]
    ns = spice_de(ambiente(tmp_path, *pecas), *pecas)
    assert spice.Ngspice.carregar().correr(ns.texto, "op")[ns.no("+3V3").lower()][-1] == pytest.approx(0, abs=0.01)


def test_en_a_massa_desliga_o_regulador(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en="GND"), *_mcu())
    assert amb.rails["+3V3"] == 0.0 and amb.alimentacao
    assert any("U2" in m and "EN" in m for m in _erros(amb))


@pytest.mark.parametrize("extra, en", [
    ([], "+5V"), ([R("R1", "100k", "+5V", "EN_U2")], "EN_U2"),
    ([R("R1", "10k", "+5V", "EN_U2"), R("R2", "10k", "EN_U2", "GND")], "EN_U2"),
])
def test_en_ligado(tmp_path, extra, en):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en=en), *extra, *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not amb.alimentacao and not _erros(amb)


def test_en_com_um_divisor_baixo_demais(tmp_path):
    """5 V por 100k/5k6 dão 0,27 V no EN, abaixo dos 0,4 V que o AP2112 toma por desligado."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en="EN_U2"), R("R1", "100k", "+5V", "EN_U2"), R("R2", "5k6", "EN_U2", "GND"), *_mcu())
    assert amb.rails["+3V3"] == 0.0 and any("U2" in m and "0,27 V" in m for m in _erros(amb))


def test_en_solto_depende_da_peca(tmp_path):
    """O AP2112 tem um pull-down no EN (solto = desligado); o TPS62933 puxa-o para cima (solto = ligado)."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en="unconnected-(U2-EN-Pad3)"), *_mcu())
    assert amb.rails["+3V3"] == 0.0 and any("U2" in m and "solto" in m for m in _erros(amb))
    amb = ambiente(tmp_path, J("J1", "+12V"), *_buck(R("R1", "31.6k", "+3V3", "FB"), R("R2", "10k", "FB", "GND")), *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.328) and not _erros(amb)


def test_en_comandado_por_uma_peca_sem_ficha(tmp_path):
    """Quem comanda o EN não se simula: supõe-se ligado, com uma nota."""
    ci = peca("U7", "TPS3808", "Power_Supervisor:TPS3808", {"1": ("~{RESET}", "EN_U2"), "2": ("GND", "GND")})
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en="EN_U2"), R("R1", "100k", "EN_U2", "GND"), ci, *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not _erros(amb)
    assert any("U7" in m and "U2" in m for m in mensagens(amb, "info"))


def test_regulador_ligado_pelo_firmware(tmp_path):
    """O +3V3_S dos sensores só tem tensão depois de o firmware pôr o GPIO5 a 1."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), LDO_EN("U3", saida="+3V3_S", en="LIGA"), *_mcu(io={5: "LIGA"}),
                   R("R1", "100k", "LIGA", "GND"), R("R2", "1k", "+3V3_S", "LED_S"), LED("D2", "LED_S", "GND"))
    assert amb.rails["+3V3_S"] == pytest.approx(3.3) and not _erros(amb)
    assert any("U3" in m and "GPIO5" in m for m in mensagens(amb, "info"))
    s = simulacao(amb)
    s.start()
    try:
        assert s.energia.tensoes["+3V3_S"] == 0.0 and not modelo(s, "D2").ativo and not s._brownout
        s.entrada("U1.GPIO5", "1")
        s.wait(0.1)
        assert s.energia.tensoes["+3V3_S"] == pytest.approx(3.3) and modelo(s, "D2").ativo
        s.entrada("U1.GPIO5", "0")
        s.wait(0.2)
        assert s.energia.tensoes["+3V3_S"] == 0.0 and not modelo(s, "D2").ativo
    finally:
        s.stop()


def test_regulador_do_proprio_mcu_ligado_por_ele(tmp_path):
    """O GPIO5 liga o regulador que alimenta o MCU: na placa real nunca arranca."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en="LIGA"), *_mcu(io={5: "LIGA"}), R("R1", "100k", "LIGA", "GND"))
    assert amb.alimentacao and "GPIO5" in amb.alimentacao


# --- EN do MCU -----------------------------------------------------------------------


def test_en_do_mcu_a_massa(tmp_path):
    """O chip fica em reset, mas a placa tem energia: o LED de alimentação acende."""
    amb = ambiente(tmp_path, J("J1", "+3V3"), ESP({4: "SINAL"}, en="GND"), R("R1", "1k", "+3V3", "LED_P"), LED("D1", "LED_P", "GND"))
    assert not amb.alimentacao
    assert any("U1" in m and "reset" in m for m in _erros(amb))
    assert periferico(amb, "D1").ativo == "sempre"
    s = simulacao(amb)
    s.start()
    try:
        s.wait(0.05)
        assert s._brownout and modelo(s, "D1").ativo
    finally:
        s.stop()


def test_en_do_mcu_sem_pull_up(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+3V3"), ESP({4: "SINAL"}, en="Net-(U1-EN)"), BOTAO("SW1", "Net-(U1-EN)", "GND"))
    assert not amb.alimentacao and any("EN" in m and "pull-up" in m for m in mensagens(amb, "aviso"))
    com = ambiente(tmp_path, J("J1", "+3V3"), *_mcu(), BOTAO("SW1", "EN", "GND"))
    assert not mensagens(com, "aviso") and not _erros(com)
    kit = ambiente(tmp_path, J("J1", "+3V3"), ESP({4: "SINAL"}, en="unconnected-(U1-EN-Pad3)", valor="ESP32-DEVKIT-V1"))
    assert not any("pull-up" in m for m in mensagens(kit))  # o DevKit tem o dele


# --- interruptores, jumpers e 0 Ω ------------------------------------------------------


@pytest.mark.parametrize("meio", ["+5V_SW", "Net-(SW1-B)"])
def test_interruptor_na_alimentacao(tmp_path, meio):
    amb = ambiente(tmp_path, J("J1", "+5V"), SW("SW1", "+5V", meio), LDO(entrada=meio), *_mcu(),
                   R("R1", "1k", "+3V3", "LED_P"), LED("D1", "LED_P", "GND"))
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not amb.alimentacao and not _erros(amb)
    p = periferico(amb, "SW1")
    assert p.tipo == "interruptor" and p.detalhes["premido"]
    s = simulacao(amb)
    s.start()
    try:
        s.wait(0.05)
        assert modelo(s, "D1").ativo and not s._brownout
        s.entrada("SW1", False)
        s.wait(0.1)
        assert s.energia.tensoes["+3V3"] == 0.0 and s._brownout and not modelo(s, "D1").ativo
        assert s.energia.fontes["J1"]["corrente_ma"] == pytest.approx(0, abs=0.01)
        assert s.solucao_dc().nets["+3V3"] == 0.0
        s.entrada("SW1", True)
        s.wait(0.2)
        assert s.energia.tensoes["+3V3"] == pytest.approx(3.3) and not s._brownout and modelo(s, "D1").ativo
    finally:
        s.stop()


def test_interruptor_de_duas_posicoes(tmp_path):
    """Comutador deslizante com um lado solto: o comum é o pino do meio."""
    sw = peca("SW1", "SS12D00", "Switch:SW_SPDT", {"1": ("A", "+5V_SW"), "2": ("B", "+5V"), "3": ("C", "unconnected-(SW1-C-Pad3)")})
    amb = ambiente(tmp_path, J("J1", "+5V"), sw, LDO(entrada="+5V_SW"), *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not _erros(amb)


def test_seletor_entre_usb_e_bateria(tmp_path):
    sw = peca("SW1", "MSK12C02", "Switch:SW_SPDT", {"1": ("A", "VBUS"), "2": ("B", "VIN"), "3": ("C", "VBAT")})
    amb = ambiente(tmp_path, J("J1", "VBUS"), J("J2", "VBAT"), sw, LDO_EN(entrada="VIN", en="VIN"), *_mcu())
    assert amb.rails["VIN"] == 5.0 and not _erros(amb)
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("SW1", False)
        s.wait(0.1)
        assert s.energia.tensoes["VIN"] == pytest.approx(3.7, abs=0.6) and s.energia.fontes["J1"]["corrente_ma"] == 0
        assert s.energia.fontes["J2"]["corrente_ma"] > 40
    finally:
        s.stop()


@pytest.mark.parametrize("lib, valor", [("Jumper:Jumper_2_Open", "MCU"), ("Jumper:Jumper_2_Bridged", "Jumper"), ("Connector:Conn_01x02", "Medir I")])
def test_jumper_de_pinos_na_alimentacao(tmp_path, lib, valor):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(saida="+3V3_REG"), peca("JP1", valor, lib, {"1": ("A", "+3V3_REG"), "2": ("B", "+3V3")}), *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not _erros(amb)
    assert any("JP1" in m for m in mensagens(amb, "info"))


def test_jumper_de_solda_aberto_na_alimentacao(tmp_path):
    """Um jumper de solda sai aberto da fábrica: é um erro, e a mensagem diz qual é."""
    jp = peca("JP1", "Jumper", "Jumper:SolderJumper_2_Open", {"1": ("A", "+3V3_REG"), "2": ("B", "+3V3")})
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(saida="+3V3_REG"), jp, *_mcu())
    assert amb.alimentacao and any("JP1" in m and "+3V3" in m for m in _erros(amb))


@pytest.mark.parametrize("valor", ["0R", "0", "0 ohm", "0R1"])
def test_resistencia_de_zero_ohm_na_alimentacao(tmp_path, valor):
    amb = ambiente(tmp_path, J("J1", "+5V"), R("R1", valor, "+5V", "VIN"), LDO(entrada="VIN"), *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not _erros(amb)
    assert amb.energia.passo({}).fontes["J1"]["corrente_ma"] > 50


def test_filtro_rc_na_alimentacao_de_um_sensor(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+3V3"), *_mcu(), R("R1", "10", "+3V3", "+3V3A"), peca("C1", "1uF", "Device:C", {"1": ("", "+3V3A"), "2": ("", "GND")}))
    assert not _erros(amb)


def test_net_que_nada_alimenta_continua_a_ser_um_erro(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), *_mcu(), R("R1", "1k", "+12V", "LED_P"), LED("D1", "LED_P", "GND"))
    assert any("+12V não recebe tensão" in m for m in _erros(amb))


def test_quem_pode_alimentar_a_net_esta_na_mensagem(tmp_path):
    """BSPD: o +5V vem de um conversor sem ficha; o erro diz qual é a peça que falta."""
    dcdc = peca("U6", "TEN8-1223", "Converter_DCDC:TEN8", {"1": ("+VIN", "+12V"), "2": ("-VIN", "GND"), "3": ("+VOUT", "+5V"), "4": ("COM", "GND")})
    amb = ambiente(tmp_path, J("J1", "+12V"), dcdc, LDO(), *_mcu())
    assert any("+5V não recebe tensão" in m and "U6" in m and "TEN8-1223" in m for m in _erros(amb))


# --- MOSFET, PNP e contactos de relé em série ------------------------------------------


@pytest.mark.parametrize("porta", ["GND", "PORTA"])
def test_pmos_de_protecao_contra_inversao(tmp_path, porta):
    amb = ambiente(tmp_path, J("J1", "+12V"), PMOS("Q1", "AO3401", "+12V", porta, "+12V_P"), R("R1", "100k", "PORTA", "GND"),
                   LDO(entrada="+12V_P"), *_mcu())
    assert amb.rails["+12V_P"] == pytest.approx(12.0, abs=0.02) and amb.rails["+3V3"] == pytest.approx(3.3)
    assert not _erros(amb) and not mensagens(amb, "aviso")


@pytest.mark.parametrize("porta", ["+12V_P", "unconnected-(Q1-G-Pad1)"])
def test_pmos_de_protecao_que_nunca_conduz(tmp_path, porta):
    """Com a porta na fonte (ou solta) só passa o díodo interno: menos 0,7 V e o MOSFET a aquecer."""
    amb = ambiente(tmp_path, J("J1", "+12V"), PMOS("Q1", "AO3401", "+12V", porta, "+12V_P"), LDO(entrada="+12V_P"), *_mcu())
    assert amb.rails["+12V_P"] == pytest.approx(11.3) and amb.rails["+3V3"] == pytest.approx(3.3)
    assert any("Q1" in m and "díodo" in m for m in mensagens(amb, "aviso"))


def _load_switch(io=5, base=True):
    pecas = [J("J1", "+5V"), LDO(), *_mcu(io={io: "LIGA"}), PMOS("Q1", "AO3401", "+5V_S", "PORTA", "+5V"), R("R1", "100k", "+5V", "PORTA"),
             R("R4", "1k", "+5V_S", "LED_S"), LED("D2", "LED_S", "GND")]
    return pecas + ([NPN("Q2", "BC817", "PORTA", "BASE", "GND"), R("R2", "1k", "LIGA", "BASE"), R("R3", "100k", "BASE", "GND")] if base else [])


def test_pmos_comandado_pelo_firmware(tmp_path):
    amb = ambiente(tmp_path, *_load_switch())
    assert amb.rails["+5V_S"] == 5.0 and not _erros(amb)
    s = simulacao(amb)
    s.start()
    try:
        s.wait(0.05)
        assert s.energia.tensoes["+5V_S"] == 0.0 and not modelo(s, "D2").ativo
        s.entrada("U1.GPIO5", "1")
        s.wait(0.1)
        assert s.energia.tensoes["+5V_S"] == pytest.approx(5.0, abs=0.01) and modelo(s, "D2").ativo
        i_on = s.energia.fontes["J1"]["corrente_ma"]
        s.entrada("U1.GPIO5", "z")
        s.wait(0.2)
        assert s.energia.tensoes["+5V_S"] == 0.0 and s.energia.fontes["J1"]["corrente_ma"] < i_on - 2
    finally:
        s.stop()


def test_pmos_que_nada_liga(tmp_path):
    amb = ambiente(tmp_path, *_load_switch(base=False))
    assert any("+5V_S" in m and "Q1" in m for m in _erros(amb)) and not amb.alimentacao


def test_pmos_com_pouca_tensao_na_porta(tmp_path):
    """Um IRF9540 (Vgs(th) até −4 V) não conduz com 3,3 V na porta."""
    ficha = {"id": "IRF9540", "tipo": "pmos", "reconhecer": {"valor": ["IRF9540"]}, "pinos": {"d": ["D"], "g": ["G"], "s": ["S"]},
             "eletrico": {"vgs_th_v": -4.0, "vgs_on_v": -10.0, "rds_on_ohm": 0.117}}
    from pcbsim.projeto_sim import ConfigSim

    amb = ambiente(tmp_path, J("J1", "+3V3"), PMOS("Q1", "IRF9540", "+3V3_S", "GND", "+3V3"), *_mcu(v33="+3V3_S"),
                   cfg=ConfigSim(pecas=[ficha]))
    assert amb.alimentacao and any("Q1" in m for m in _erros(amb))


def test_pnp_em_serie_na_alimentacao(tmp_path):
    pnp = peca("Q1", "BC807", "Device:Q_PNP_BEC", {"1": ("B", "BASE"), "2": ("E", "+5V"), "3": ("C", "+5V_S")})
    amb = ambiente(tmp_path, J("J1", "+5V"), pnp, R("R1", "1k", "BASE", "GND"), LDO(entrada="+5V_S"), *_mcu())
    assert amb.rails["+5V_S"] == pytest.approx(4.8) and not _erros(amb)
    sol = amb.dc.resolver({}, amb.energia.passo({}).tensoes)
    assert sol.nets["BASE"] == pytest.approx(4.2, abs=0.15)  # a junção emissor-base conduz


def test_contacto_de_rele_que_alimenta_uma_net(tmp_path):
    pecas = [J("J1", "+5V"), LDO(), *_mcu(io={5: "LIGA"}), RELE("K1", "+5V", "BOB", "+5V", "+5V_S"), NPN("Q2", "BC817", "BOB", "BASE", "GND"),
             R("R2", "1k", "LIGA", "BASE"), D("D3", "BOB", "+5V"), R("R4", "1k", "+5V_S", "LED_S"), LED("D2", "LED_S", "GND")]
    amb = ambiente(tmp_path, *pecas)
    assert not _erros(amb)
    s = simulacao(amb)
    s.start()
    try:
        s.wait(0.05)
        assert s.energia.tensoes["+5V_S"] == 0.0 and not modelo(s, "D2").ativo
        s.entrada("U1.GPIO5", "1")
        s.wait(0.1)
        assert modelo(s, "K1").ativo and s.energia.tensoes["+5V_S"] == pytest.approx(5.0) and modelo(s, "D2").ativo
    finally:
        s.stop()


def test_botao_de_ligar_com_retencao(tmp_path):
    """Carrega-se no botão, a placa liga e o firmware segura o P-MOSFET; largar o botão não a desliga."""
    pecas = [J("J1", "VBAT"), PMOS("Q1", "AO3401", "VSYS", "PORTA", "VBAT"), R("R1", "100k", "VBAT", "PORTA"), BOTAO("SW1", "PORTA", "GND"),
             NMOS("Q2", "AO3400", "PORTA", "SEGURA", "GND"), R("R2", "100k", "SEGURA", "GND"),
             LDO_EN(entrada="VSYS", en="VSYS"), *_mcu(io={5: "SEGURA"})]
    amb = ambiente(tmp_path, *pecas)
    assert not amb.alimentacao and any("SW1" in m for m in mensagens(amb, "info"))
    s = simulacao(amb)
    s.start()
    try:
        s.wait(0.05)
        assert s._brownout and s.energia.tensoes["VSYS"] == 0.0
        s.entrada("SW1", True)
        s.wait(0.1)
        assert not s._brownout and s.energia.tensoes["+3V3"] == pytest.approx(3.3)
        s.entrada("U1.GPIO5", "1")
        s.entrada("SW1", False)
        s.wait(0.2)
        assert not s._brownout and s.energia.tensoes["+3V3"] == pytest.approx(3.3)
        s.entrada("U1.GPIO5", "0")
        s.wait(0.3)
        assert s._brownout and s.energia.tensoes["+3V3"] == 0.0
    finally:
        s.stop()


# --- placa sem MCU ----------------------------------------------------------------------


def test_placa_sem_mcu_com_interruptor_e_regulador(tmp_path):
    amb = ambiente(tmp_path, J("J1", "VBAT"), SW("SW1", "VBAT", "Net-(SW1-B)"), LDO_EN(entrada="Net-(SW1-B)", en="Net-(SW1-B)"),
                   R("R1", "330", "+3V3", "LED_A"), LED("D1", "LED_A", "GND"))
    assert not _erros(amb)
    s = simulacao(amb)
    s.start()
    try:
        s.wait(0.05)
        assert modelo(s, "D1").ativo
        s.entrada("SW1", False)
        s.wait(0.1)
        assert not modelo(s, "D1").ativo and s.energia.tensoes["+3V3"] == 0.0
    finally:
        s.stop()


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_interruptor_na_alimentacao_no_ngspice(tmp_path):
    pecas = [J("J1", "+5V"), SW("SW1", "+5V", "+5V_SW"), LDO(entrada="+5V_SW"), R("R1", "1k", "+3V3", "GND")]
    amb = ambiente(tmp_path, *pecas)
    for fechado, v in ((True, 3.3), (False, 0.0)):
        ns = spice_de(amb, *pecas, fechados={"SW1": fechado})
        assert spice.Ngspice.carregar().correr(ns.texto, "op")[ns.no("+3V3").lower()][-1] == pytest.approx(v, abs=0.02)


# --- fontes ----------------------------------------------------------------------------


def test_conector_com_duas_alimentacoes(tmp_path):
    """O +12V dos relés e o +5V da lógica entram pelo mesmo conector."""
    j1 = peca("J1", "Power", "Connector:Conn_01x03", {"1": ("", "+12V"), "2": ("", "+5V"), "3": ("", "GND")})
    amb = ambiente(tmp_path, j1, LDO(), *_mcu(), R("R1", "2k2", "+12V", "LED_P"), LED("D1", "LED_P", "GND"))
    assert amb.rails["+12V"] == 12.0 and amb.rails["+5V"] == 5.0 and not _erros(amb)
    assert {p.net for p in amb.perifericos if p.tipo == "fonte"} == {"+12V", "+5V"}


def test_saida_de_3v3_num_conector_nao_alimenta_a_placa(tmp_path):
    """Um conector com o 3V3 do regulador não esconde o regulador mal ligado."""
    j2 = J("J2", "+3V3", valor="Sensor")
    certo = ambiente(tmp_path, J("J1", "+5V"), LDO(), j2, *_mcu())
    assert not _erros(certo) and periferico(certo, "J2").detalhes.get("desligada")
    assert certo.energia.passo({}).fontes["J1"]["corrente_ma"] > 40  # é o J1 que alimenta tudo
    errado = ambiente(tmp_path, J("J1", "+5V"), LDO(massa="Ilha-1-GND"), j2, *_mcu())
    assert errado.alimentacao


def test_duas_fichas_na_mesma_alimentacao(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+12V", valor="IN"), J("J2", "+12V", valor="OUT"), LDO(entrada="+12V"), *_mcu())
    assert not periferico(amb, "J1").detalhes.get("desligada") and periferico(amb, "J2").detalhes.get("desligada")


def test_vtref_do_conector_de_programacao_nao_e_uma_fonte(tmp_path):
    swd = peca("J2", "SWD", "Connector:Conn_ARM_SWD", {"1": ("VTref", "+3V3"), "3": ("GND", "GND")})
    amb = ambiente(tmp_path, swd, *_mcu())
    assert not any(p.tipo == "fonte" for p in amb.perifericos) and amb.alimentacao


def test_alimentacao_sem_tensao_no_nome(tmp_path):
    """VIN não diz a tensão: supõe-se a mais baixa que chega ao regulador, com um aviso."""
    amb = ambiente(tmp_path, J("J1", "VIN"), LDO(entrada="VIN"), *_mcu())
    p = periferico(amb, "J1")
    assert p.detalhes["tensao_v"] == 5.0 and p.detalhes["tensao_suposta"] and not amb.alimentacao
    assert any("J1" in m and "VIN" in m and "5 V" in m for m in mensagens(amb, "aviso"))


def test_alimentacao_e_massa_em_conectores_diferentes(tmp_path):
    mais = peca("J1", "+", "Connector:Conn_01x01", {"1": ("", "+5V")})
    menos = peca("J2", "-", "Connector:Conn_01x01", {"1": ("", "GND")})
    amb = ambiente(tmp_path, mais, menos, LDO(), *_mcu())
    assert periferico(amb, "J1").tipo == "fonte" and amb.rails["+3V3"] == pytest.approx(3.3) and not _erros(amb)


def test_sem_nada_que_alimente_a_placa(tmp_path):
    """Sem conector, regulador nem peça que a possa alimentar, a placa não arranca só porque a net se chama +3V3."""
    amb = ambiente(tmp_path, *_mcu())
    assert amb.alimentacao and any("+3V3" in m for m in _erros(amb))


def test_alimentada_por_uma_peca_sem_ficha(tmp_path):
    modulo = peca("U7", "HLK-PM03", "Converter_ACDC:HLK-PM03", {"1": ("AC/L", "L"), "2": ("AC/N", "N"), "3": ("-Vo", "GND"), "4": ("+Vo", "+3V3")})
    amb = ambiente(tmp_path, modulo, *_mcu())
    assert not amb.alimentacao and amb.rails["+3V3"] == pytest.approx(3.3)
    assert any("U7" in m and "HLK-PM03" in m and "3,3 V" in m for m in mensagens(amb, "aviso"))


def test_devkit_tem_regulador_e_usb(tmp_path):
    """Um DevKit na placa alimenta-se pelo USB dele, ou pelo VIN quando a placa lho dá."""
    def kit(vin):
        k = ESP({4: "SINAL"}, valor="ESP32-DEVKIT-V1", v33="+3V3")
        k.pins["30"] = type(k.pins["1"])("30", "VIN", vin)
        return [k, R("R92", "330", "SINAL", "LED_A"), LED("D91", "LED_A", "GND")]

    so = ambiente(tmp_path, *kit("unconnected-(U1-VIN-Pad30)"))
    assert not so.alimentacao and so.rails["+3V3"] == pytest.approx(3.3) and not _erros(so)
    com = ambiente(tmp_path, J("J1", "+5V"), *kit("+5V"))
    assert com.rails["+3V3"] == pytest.approx(3.3) and not _erros(com)
    assert com.energia.passo({}).fontes["J1"]["corrente_ma"] > 40


# --- as fontes de um .pcb_sim novo -----------------------------------------------------


def _ligado_ao_criar(amb):
    from pcbsim import projeto_sim

    return {e["id"]: e["ligado"] for e in projeto_sim.externos_para_criar(amb) if e["tipo"] in ("fonte", "bateria")}


def test_criar_deixa_ligada_a_fonte_do_mcu_a_parte(tmp_path):
    """24 V para os relés e 5 V à parte para o MCU: nenhuma das duas faz a vez da outra."""
    pecas = [J("J2", "+24V"), NPN("Q1", "MMBT3904", "BOB", "BASE", "GND"), R("R1", "1k", "IO5", "BASE"),
             RELE("K1", "+24V", "BOB", "COM", "NO", valor="SRD-24VDC-SL-C"), D("D1", "BOB", "+24V")]
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), *_mcu(io={5: "IO5"}), *pecas)
    assert _ligado_ao_criar(amb) == {"J1": True, "J2": True}


def test_criar_desliga_o_que_a_principal_ja_alimenta(tmp_path):
    """12 V → buck → 5 V → 3,3 V, com o USB por um díodo e a ficha de programação com 3V3."""
    buck = peca("U3", "LM7805", "Regulator_Linear:LM7805", {"1": ("VI", "+12V"), "2": ("GND", "GND"), "3": ("VO", "+5V")})
    amb = ambiente(tmp_path, J("J1", "+12V"), buck, LDO(), D("D1", "VBUS", "+5V", valor="SS34"), J("J2", "VBUS"), *_mcu())
    assert _ligado_ao_criar(amb) == {"J1": True, "J2": False}


# --- nets sem tensão: uma causa, uma mensagem ---------------------------------------------


def _iso(ref="U7", valor="ISOW7821", net="+3V3_TS"):
    """Um conversor isolado sem ficha: a saída dele é o VISO."""
    return peca(ref, valor, "x:" + valor, {"1": ("VCC", "+5V"), "2": ("GND1", "GND"), "16": ("VISO", net), "15": ("GND2", "GND_TS")})


def test_pode_vir_da_peca_que_tem_ali_uma_saida(tmp_path):
    """O amplificador e o potenciómetro ligados à mesma net gastam: quem a pode dar é o VISO do conversor."""
    amp = peca("U9", "LM331N", "Analog:LM331N", {"8": ("VS", "+3V3_TS"), "4": ("GND", "GND_TS")})
    pot = peca("RV1", "10k", "Device:R_Potentiometer", {"1": ("1", "+3V3_TS"), "2": ("2", "N1"), "3": ("3", "GND_TS")})
    (m,) = [m for m in _erros(ambiente(tmp_path, J("J1", "+5V"), LDO(), _iso(), amp, pot, *_mcu())) if "+3V3_TS" in m]
    assert "U7 (ISOW7821)" in m and "U9" not in m and "RV1" not in m


@pytest.mark.parametrize("entre", [
    peca("FB1", "600R@100MHz", "Device:FerriteBead", {"1": ("", "+3V3_TS"), "2": ("", "+3V3A_TS")}),
    peca("FB1", "600R@100MHz", "Device:FerriteBead", {"1": ("", "+3V3A_TS"), "2": ("", "+3V3_TS")}),
    LDO("U8", "+3V3_TS", "+3V3A_TS", "GND_TS"),
], ids=["ferrite", "ferrite ao contrário", "regulador"])
def test_uma_net_sem_tensao_a_seguir_a_outra_e_a_mesma_causa(tmp_path, entre):
    erros = [m for m in _erros(ambiente(tmp_path, J("J1", "+5V"), LDO(), _iso(), entre, *_mcu())) if "_TS não recebe" in m]
    assert len(erros) == 1 and "+3V3_TS" in erros[0] and "U7" in erros[0]


def test_quem_so_gasta_nao_pode_ser_a_fonte(tmp_path):
    amp = peca("U9", "LM331N", "Analog:LM331N", {"8": ("VCC", "+12V"), "4": ("GND", "GND")})
    (m,) = [m for m in _erros(ambiente(tmp_path, J("J1", "+5V"), LDO(), amp, *_mcu())) if "+12V" in m]
    assert "pode vir" not in m


@pytest.mark.parametrize("pecas, ref, oque", [
    ([R("R1", "1k", "+12V", "LA"), LED("D1", "LA", "GND")], "D1", "não acende"),
    ([R("R1", "1k", "+12V", "LA"), LED("D1", "LA", "LK"), NMOS("Q1", "2N7002", "LK", "IO5", "GND")], "D1", "não acende"),
    ([RELE("K1", "+12V", "LK", "C", "NO", valor="SRD-12VDC-SL-C"), NMOS("Q1", "2N7002", "LK", "IO5", "GND")], "K1", "não fecha"),
    ([R("R1", "10k", "+12V", "PG"), NMOS("Q1", "2N7002", "PG", "IO5", "GND"), PMOS("Q2", "AO3401A", "OUT", "PG", "+12V"), J("J2", "OUT")],
     "J2.1", "não dá tensão à carga"),
], ids=["led", "led comandado", "rele", "saida high-side"])
def test_o_que_falha_por_falta_de_uma_alimentacao_e_uma_consequencia(tmp_path, pecas, ref, oque):
    """Um só erro, o da alimentação; o LED ou o relé que não liga por causa dela é uma nota."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), *_mcu(io={5: "IO5"}), *pecas)
    (erro,) = _erros(amb)
    assert "+12V não recebe tensão" in erro
    assert any(m.startswith(ref) and oque in m and "+12V" in m for m in mensagens(amb, "info"))


def test_um_erro_que_nao_vem_da_alimentacao_em_falta_continua_a_ser_um_erro(tmp_path):
    """1 MΩ em série com o LED: com ou sem os 12 V, nunca acende."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), *_mcu(io={5: "IO5"}), R("R1", "1M", "IO5", "LA"), LED("D1", "LA", "GND"), R("R2", "1k", "+12V", "GND"))
    assert [m for m in _erros(amb) if m.startswith("D1 nunca acende: passam no máximo 1,")]


# --- reguladores ajustáveis: a saída é a do divisor do FB ----------------------------------


@pytest.mark.parametrize("divisor, v", [
    ([R("R1", "31.6k", "+3V3", "FB"), R("R2", "10k", "FB", "GND")], 3.328),
    ([R("R1", "56k", "+3V3", "FB"), R("R2", "10k", "FB", "GND")], 5.28),
    ([R("R1", "22k", "+3V3", "N1"), R("R3", "9.6k", "N1", "FB"), R("R2", "10k", "FB", "GND")], 3.328),  # dois em série
    ([R("R1", "31.6k", "+3V3", "FB"), R("R2", "20k", "FB", "GND"), R("R3", "20k", "FB", "GND")], 3.328),  # dois em paralelo
    ([R("R1", "31.6k", "+3V3", "FB")], 0.8),  # sem a de baixo, a saída fica à tensão do FB
])
def test_saida_pelo_divisor_do_fb(tmp_path, divisor, v):
    amb = ambiente(tmp_path, J("J1", "+12V"), *_buck(*divisor), *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(v)


def test_divisor_errado_da_um_erro(tmp_path):
    """56 kΩ em vez de 31,6 kΩ: 5,28 V num ESP32 de 3,6 V no máximo."""
    amb = ambiente(tmp_path, J("J1", "+12V"), *_buck(R("R1", "56k", "+3V3", "FB"), R("R2", "10k", "FB", "GND")), *_mcu())
    assert any("U1" in m and "5,28 V" in m for m in _erros(amb))
    (m,) = [m for m in mensagens(amb, "aviso") if "o nome da net diz 3,3 V" in m]
    assert "U2 dá 5,28 V em +3V3" in m and "R1 (56k)" in m and "R2 (10k)" in m


@pytest.mark.parametrize("divisor, fb, porque", [
    ([R("R2", "10k", "FB", "GND")], "FB", "não recebe a tensão da saída"),
    ([R("R1", "31.6k", "+3V3", "FB"), R("R2", "10k", "FB", "GND")], "unconnected-(U2-FB-Pad8)", "não está ligado a nada"),
])
def test_sem_realimentacao_o_regulador_nao_regula(tmp_path, divisor, fb, porque):
    amb = ambiente(tmp_path, J("J1", "+12V"), *_buck(*divisor, fb=fb), *_mcu())
    assert amb.rails["+3V3"] == 0.0 and amb.alimentacao
    (m,) = [m for m in _erros(amb) if "U2" in m]
    assert porque in m and "+3V3" in m and "12 V" in m


def test_divisor_com_uma_peca_que_nao_se_simula(tmp_path):
    """Com um potenciómetro no divisor não se sabe a tensão: supõe-se a do nome da net, e diz-se."""
    pot = peca("RV1", "10k", "Device:R_Potentiometer", {"1": ("1", "+3V3"), "2": ("2", "FB"), "3": ("3", "GND")})
    amb = ambiente(tmp_path, J("J1", "+12V"), *_buck(pot), *_mcu())
    assert amb.rails["+3V3"] == pytest.approx(3.3) and not _erros(amb)
    assert any("RV1" in m and "suponho 3,3 V" in m for m in mensagens(amb, "aviso"))


def test_regulador_fixo_trocado(tmp_path):
    """Um AMS1117-5.0 onde devia estar o de 3,3 V."""
    u2 = peca("U2", "AMS1117-5.0", "Regulator_Linear:AMS1117-5.0", {"1": ("GND", "GND"), "2": ("VO", "+3V3"), "3": ("VI", "+12V")})
    amb = ambiente(tmp_path, J("J1", "+12V"), u2, *_mcu())
    assert any("U2 dá 5 V em +3V3" in m and "AMS1117-5.0" in m for m in mensagens(amb, "aviso")) and any("U1" in m for m in _erros(amb))


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
@pytest.mark.parametrize("divisor, v", [([R("R1", "56k", "+3V3", "FB"), R("R2", "10k", "FB", "GND")], 5.28), ([R("R2", "10k", "FB", "GND")], 0.0)])
def test_saida_pelo_divisor_no_ngspice(tmp_path, divisor, v):
    pecas = [J("J1", "+12V"), *_buck(*divisor), *_mcu()]
    ns = spice_de(ambiente(tmp_path, *pecas), *pecas)
    assert spice.Ngspice.carregar().correr(ns.texto, "op")[ns.no("+3V3").lower()][-1] == pytest.approx(v, abs=0.01)


# --- a tensão escrita no valor do conector -------------------------------------------------


@pytest.mark.parametrize("ref, valor, lib, net, v", [
    ("J1", "BATERIA 12V", "Connector_Generic:Conn_01x02", "VIN", 12.0),
    ("J1", "24V BAT", "Connector_Generic:Conn_01x02", "+BATT", 24.0),
    ("BT1", "LiPo 2S 7.4V", "Device:Battery", "VBAT", 7.4),
    ("BT1", "LiPo 2S", "Device:Battery", "VBAT", 7.4),
    ("BT1", "18650", "Device:Battery_Cell", "VIN", 3.7),
    ("BT1", "12V", "Device:Battery", "Net-(BT1-+)", 12.0),
    ("J1", "Terminal 250V 10A", "Connector:Screw_Terminal_01x02", "VIN", 5.0),  # a do isolamento não conta: supõe-se
    ("J1", "BATERIA 12V", "Connector_Generic:Conn_01x02", "+9V", 9.0),  # o nome da net manda
])
def test_a_tensao_escrita_no_valor_do_conector(tmp_path, ref, valor, lib, net, v):
    fonte = peca(ref, valor, lib, {"1": ("+", net), "2": ("-", "GND")})
    amb = ambiente(tmp_path, fonte, LDO(entrada=net), *_mcu())
    assert periferico(amb, ref).detalhes["tensao_v"] == pytest.approx(v)
    assert any("suponho" in m and ref in m for m in mensagens(amb, "aviso")) == (v == 5.0)


def test_valor_com_a_tensao_de_uma_saida(tmp_path):
    """Uma ficha «Ventoinha 12V» ligada a um transístor é uma saída, não uma fonte de 12 V."""
    j2 = peca("J2", "Ventoinha 12V", "Connector_Generic:Conn_01x02", {"1": ("Pin_1", "+12V"), "2": ("Pin_2", "Net-(J2-Pin_2)")})
    amb = ambiente(tmp_path, J("J1", "+12V"), LDO(entrada="+12V"), *_mcu(io={5: "IO5"}), j2, NMOS("Q1", "2N7002", "Net-(J2-Pin_2)", "IO5", "GND"))
    assert (periferico(amb, "J2.2").tipo, periferico(amb, "J2.2").gpio) == ("sinal", 5)
