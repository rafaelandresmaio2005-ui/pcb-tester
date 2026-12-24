"""O estado da placa que não pode mudar sozinho: ao editar um externo na janela, no multímetro (com a placa sem
energia) e na bateria do ngspice."""

import pytest
from placas import (BOTAO, D, ESP, J, LDO, LDO_EN, LED, NMOS, NPN, PMOS, R, RELE, SW, ambiente, modelo,
                    simulacao)

from pcbsim import multimetro, projeto_sim, spice
from pcbsim.sim import Preparacao, Simulacao

sem_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")


def _anda(s, seg=0.05):
    s.wait(s.tempo() + seg)


def _editado(tmp_path, pecas, amb, **parametros):
    """O ambiente depois de a janela mudar parâmetros de um externo: ref=dict(...)."""
    cfg = projeto_sim.ConfigSim(nome="teste", externos=projeto_sim.externos_atuais(amb))
    for ref, novos in parametros.items():
        ext = next(e for e in cfg.externos if e["id"] == ref)
        ext.setdefault("parametros", {}).update(novos)
    return ambiente(tmp_path, *pecas, cfg=cfg)


# --- editar um externo na janela --------------------------------------------------------


def test_editar_um_externo_nao_mexe_nos_interruptores_da_placa(tmp_path):
    pecas = [J("J1", "VIN"), SW("SW1", "VIN", "+5V"), LDO(), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"),
             BOTAO("SW2", "IO4", "GND"), J("J2", "+12V"), R("R9", "10k", "+12V", "GND")]
    amb = ambiente(tmp_path, *pecas)
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("SW1", False)  # começa ligado: está em série na alimentação
        s.entrada("SW2", True)
        _anda(s)
        assert s.energia.tensoes["+3V3"] == 0.0
        s.reconfigurar(_editado(tmp_path, pecas, amb, J2={"tensao_v": 9.0}))
        _anda(s)
        assert modelo(s, "J2").p.detalhes["tensao_v"] == 9.0
        assert not modelo(s, "SW1").ativo and modelo(s, "SW2").ativo
        assert s.energia.tensoes["+3V3"] == 0.0
    finally:
        s.stop()


def test_editar_um_externo_nao_desliga_uma_placa_com_retencao(tmp_path):
    """O botão liga o P-MOSFET e o GPIO4 mantém-no ligado: mudar outro externo não corta a alimentação."""
    pecas = [J("J1", "+5V"), PMOS("Q1", "AO3401A", "+5V_SW", "PORTA", "+5V"), R("R1", "100k", "+5V", "PORTA"), BOTAO("SW1", "PORTA", "GND"),
             NMOS("Q2", "2N7002", "PORTA", "IO4", "GND"), LDO(entrada="+5V_SW"), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"),
             J("J2", "+12V"), R("R9", "10k", "+12V", "GND")]
    amb = ambiente(tmp_path, *pecas)
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("SW1", True)
        _anda(s)
        s.entrada("U1.GPIO4", "1")
        s.entrada("SW1", False)
        _anda(s, 0.3)
        assert s.energia.tensoes["+3V3"] == pytest.approx(3.3)
        s.reconfigurar(_editado(tmp_path, pecas, amb, J2={"tensao_v": 9.0}))
        _anda(s, 0.3)
        assert s.energia.tensoes["+3V3"] == pytest.approx(3.3)
    finally:
        s.stop()


def test_editar_um_externo_nao_solta_um_rele_com_autorretencao(tmp_path):
    """O botão fecha o relé e um contacto dele mantém-lhe a bobina ligada."""
    pecas = [J("J1", "+5V"), LDO(), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"), BOTAO("SW1", "+5V", "BOB"),
             RELE("K1", "BOB", "GND", "+5V", "BOB"), D("D1", "GND", "BOB"), J("J2", "+12V"), R("R9", "10k", "+12V", "GND")]
    amb = ambiente(tmp_path, *pecas)
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("SW1", True)
        _anda(s)
        s.entrada("SW1", False)
        _anda(s)
        assert modelo(s, "K1").ativo
        s.reconfigurar(_editado(tmp_path, pecas, amb, J2={"tensao_v": 9.0}))
        _anda(s)
        assert modelo(s, "K1").ativo
    finally:
        s.stop()


def _com_bateria(tmp_path, **parametros):
    pecas = [J("J1", "VBAT", valor="Bateria"), LDO(entrada="VBAT"), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"),
             J("J2", "+12V"), R("R9", "10k", "+12V", "GND")]
    cfg = projeto_sim.ConfigSim(nome="teste", externos=[
        {"id": "J1", "tipo": "bateria", "conector": "J1.1", "parametros": {"tensao_v": 7.4, "capacidade_mah": 100, **parametros}},
        {"id": "J2", "tipo": "fonte", "conector": "J2.1", "parametros": {"tensao_v": 12.0}}])
    return pecas, ambiente(tmp_path, *pecas, cfg=cfg)


def test_editar_um_externo_nao_carrega_a_bateria(tmp_path):
    pecas, amb = _com_bateria(tmp_path, carga_pct=80)
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("J1", {"acelerar": 1000})
        _anda(s, 1.0)
        carga = s.ambiente.energia.fontes[0].carga_pct
        assert carga < 75
        s.reconfigurar(_editado(tmp_path, pecas, amb, J2={"tensao_v": 9.0}))
        _anda(s, 0.01)
        assert s.ambiente.energia.fontes[0].carga_pct == pytest.approx(carga, abs=3)
        s.reconfigurar(_editado(tmp_path, pecas, amb, J1={"carga_pct": 100}))  # esta foi pedida
        _anda(s, 0.01)
        assert s.ambiente.energia.fontes[0].carga_pct > 95
    finally:
        s.stop()


def test_editar_no_preparar_fica_como_ao_ligar(tmp_path):
    pecas = [J("J1", "VIN"), SW("SW1", "VIN", "+5V"), LDO(), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"),
             J("J2", "+12V"), R("R9", "10k", "+12V", "GND")]
    amb = ambiente(tmp_path, *pecas)
    s = Preparacao(amb, None)
    assert s.energia.tensoes["+3V3"] == pytest.approx(3.3)
    s.entrada("SW1", False)
    assert s.energia.tensoes["+3V3"] == 0.0
    s.reconfigurar(_editado(tmp_path, pecas, amb, J2={"tensao_v": 9.0}))
    assert s.energia.tensoes["+3V3"] == 0.0 and not modelo(s, "SW1").ativo


# --- multímetro com a placa sem energia ------------------------------------------------


def _bip(amb, a, b, **fechados):
    return multimetro.medir(amb.dc, None, "continuidade", a, b, fechados=fechados).bip


def _placa(tmp_path, *pecas):
    return ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"), *pecas)


def test_contacto_nc_de_um_rele_em_repouso(tmp_path):
    amb = _placa(tmp_path, NPN("Q1", "MMBT3904", "BOB", "BASE", "GND"), R("R1", "1k", "IO4", "BASE"), D("D1", "BOB", "+5V"),
                 RELE("K1", "+5V", "BOB", "COM", "NO", "NC"), J("J3", "COM"), J("J4", "NO"), J("J5", "NC"))
    assert _bip(amb, "COM", "NC") and not _bip(amb, "COM", "NO")


def test_contacto_nc_que_alimenta_uma_net(tmp_path):
    """O contacto está em série na alimentação, e continua a ver-se com o multímetro."""
    amb = _placa(tmp_path, NPN("Q1", "MMBT3904", "BOB", "BASE", "GND"), R("R1", "1k", "IO4", "BASE"), D("D1", "BOB", "+5V"),
                 RELE("K1", "+5V", "BOB", "+5V", "V_NO", "V_NC"), R("R2", "10k", "V_NC", "GND"), R("R3", "10k", "V_NO", "GND"))
    assert _bip(amb, "+5V", "V_NC") and not _bip(amb, "+5V", "V_NO")


def test_botao_e_interruptor_como_estiverem(tmp_path):
    amb = ambiente(tmp_path, J("J1", "VIN"), SW("SW1", "VIN", "+5V"), LDO(), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"),
                   BOTAO("SW2", "IO4", "GND"))
    assert _bip(amb, "VIN", "+5V") and not _bip(amb, "VIN", "+5V", SW1=False)  # em série na alimentação: começa ligado
    assert not _bip(amb, "IO4", "GND") and _bip(amb, "IO4", "GND", SW2=True)


def test_diodo_interno_do_mosfet_de_protecao(tmp_path):
    amb = ambiente(tmp_path, J("J1", "VIN"), PMOS("Q1", "AO3401A", "VIN", "PORTA", "+5V"), R("R1", "10k", "PORTA", "+5V"), LDO(),
                   ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"))
    assert 0.3 < multimetro.medir(amb.dc, None, "diodo", "Q1.3", "Q1.2").valor < 1.0
    assert multimetro.medir(amb.dc, None, "diodo", "Q1.2", "Q1.3").texto == "OL"


def test_medir_nao_muda_os_reles_da_simulacao(tmp_path):
    amb = _placa(tmp_path, RELE("K1", "+5V", "GND", "COM", "NO", "NC"), J("J3", "COM"), J("J4", "NO"), J("J5", "NC"))
    s = simulacao(amb)
    s._ligar_placa()
    s.passo_circuito()
    assert s.ambiente.dc.reles["K1"]
    assert _bip(amb, "COM", "NC") and s.ambiente.dc.reles["K1"]


def test_a_ponta_preta_vai_para_a_massa_da_placa(tmp_path):
    """Uma net a 0 V por estar desligada não é a massa."""
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO_EN(en="GND"), ESP({4: "IO4"}, en="EN"), R("R90", "10k", "+3V3", "EN"))
    assert amb.dc.rails["+3V3"] == 0.0 and multimetro.massa(amb.dc) == "GND"
    assert multimetro.medir(amb.dc, None, "ohm", "+3V3").preta == "GND"


# --- a bateria no ngspice ----------------------------------------------------------------


@sem_ngspice
def test_bateria_no_ngspice_segue_a_carga(tmp_path):
    """LED com 1 kΩ numa bateria de 7,4 V: a corrente do ngspice é a da solução DC, cheia e quase vazia."""
    pecas = [J("J1", "VBAT", valor="Bateria"), R("R1", "1k", "VBAT", "LED_A"), LED("D1", "LED_A", "GND")]
    i_ma = {}
    for carga in (100, 2):
        cfg = projeto_sim.ConfigSim(nome="teste", externos=[{"id": "J1", "tipo": "bateria", "conector": "J1.1",
                                                              "parametros": {"tensao_v": 7.4, "capacidade_mah": 1000, "carga_pct": carga}}])
        amb = ambiente(tmp_path, *pecas, cfg=cfg)
        for spice_ in (True, False):
            s = Simulacao(amb, None, passo_s=0.005, circuito_spice=spice_)
            s.limitar(0.0)
            s.start()
            try:
                _anda(s, 0.1)
                i_ma[carga, spice_] = next(c for c in s.snapshot()["perifericos"] if c["ref"] == "D1")["eletrico"]["i_ma"]
            finally:
                s.stop()
        assert i_ma[carga, True] == pytest.approx(i_ma[carga, False], rel=0.02), i_ma
    assert i_ma[100, True] > i_ma[2, True] + 0.5


@sem_ngspice
def test_bateria_que_descarrega_com_o_ngspice_a_correr(tmp_path):
    pecas = [J("J1", "VBAT", valor="Bateria"), R("R1", "1k", "VBAT", "LED_A"), LED("D1", "LED_A", "GND")]
    cfg = projeto_sim.ConfigSim(nome="teste", externos=[{"id": "J1", "tipo": "bateria", "conector": "J1.1",
                                                          "parametros": {"tensao_v": 7.4, "capacidade_mah": 1000, "carga_pct": 100}}])
    s = Simulacao(ambiente(tmp_path, *pecas, cfg=cfg), None, passo_s=0.005)
    s.limitar(0.0)
    s.start()
    led = lambda: next(c for c in s.snapshot()["perifericos"] if c["ref"] == "D1")["eletrico"]["i_ma"]  # noqa: E731
    try:
        _anda(s, 0.3)
        cheia, cs = led(), s.cosim
        s.entrada("J1", {"carga_pct": 5})
        _anda(s, 0.6)
        assert led() < cheia - 0.3 and s.cosim is cs is not None
    finally:
        s.stop()


@sem_ngspice
def test_corrente_da_fonte_com_um_regulador_no_ngspice(tmp_path):
    """Placa sem MCU: a fonte dá a corrente do regulador (a carga de 3,3 V e o que ele gasta)."""
    pecas = [J("J1", "+5V"), LDO_EN(), R("R1", "330", "+3V3", "GND")]
    correntes = []
    for spice_ in (True, False):
        s = Simulacao(ambiente(tmp_path, *pecas), None, passo_s=0.005, circuito_spice=spice_)
        s.limitar(0.0)
        s.start()
        try:
            _anda(s, 0.4)
            correntes.append(s.energia.fontes["J1"]["corrente_ma"])
        finally:
            s.stop()
    assert correntes[0] == pytest.approx(correntes[1], rel=0.02) and correntes[1] == pytest.approx(10, abs=0.3)
