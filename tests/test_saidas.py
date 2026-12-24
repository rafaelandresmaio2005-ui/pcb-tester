"""LEDs, relés, saídas e botões em que manda mais do que um GPIO ao nível da massa: P-MOSFET e PNP do lado da
alimentação, dois comandos em série, saídas high-side, comutadores e DIP."""

import pytest
from placas import (BOTAO, D, ESP, J, LDO, LED, NMOS, NPN, PMOS, R, RELE, SW, ambiente, mensagens, modelo, peca,
                    periferico, simulacao)


def _placa(tmp_path, *pecas, io=None, v5="+5V", cfg=None, **esp):
    return ambiente(tmp_path, J("J1", v5), LDO(entrada=v5), ESP(io or {4: "IO4"}, en="EN", **esp), R("R90", "10k", "+3V3", "EN"),
                    *pecas, cfg=cfg)


def _erros(amb):
    return mensagens(amb, "erro")


def _anda(s, seg=0.05):
    """O tempo da simulação anda mais `seg` segundos (o `wait` é até um instante)."""
    s.wait(s.tempo() + seg)


def _segue(amb, ref, tabela):
    """O estado do periférico com cada combinação de pinos e interruptores: {"IO4=0 SW1=1": aceso?}."""
    s = simulacao(amb)
    s.start()
    try:
        for texto, on in tabela.items():
            for par in texto.split():
                quem, _, v = par.partition("=")
                assert s.entrada(f"U1.GPIO{quem[2:]}" if quem.startswith("IO") else quem, v if quem.startswith("IO") else v == "1"), par
            _anda(s)
            assert modelo(s, ref).ativo is on, (texto, modelo(s, ref).card()["texto"])
    finally:
        s.stop()


# --- transístor do lado da alimentação ------------------------------------------------


def test_led_com_pmos_do_lado_da_alimentacao(tmp_path):
    amb = _placa(tmp_path, PMOS("Q1", "AO3401A", "NO", "IO4", "+3V3"), R("R1", "330", "NO", "LED_A"), LED("D1", "LED_A", "GND"))
    d1 = periferico(amb, "D1")
    assert (d1.gpio, d1.ativo) == (4, "baixo") and not _erros(amb)
    assert d1.detalhes["eletrico"]["0"]["i_ma"] > 1 and d1.detalhes["eletrico"]["1"]["i_ma"] < 0.01
    _segue(amb, "D1", {"IO4=0": True, "IO4=1": False})


def test_led_com_pnp_do_lado_da_alimentacao(tmp_path):
    q1 = peca("Q1", "BC807", "Transistor_BJT:BC807", {"1": ("B", "BASE"), "2": ("E", "+3V3"), "3": ("C", "NO")})
    amb = _placa(tmp_path, q1, R("R2", "4k7", "IO4", "BASE"), R("R1", "330", "NO", "LED_A"), LED("D1", "LED_A", "GND"))
    assert (periferico(amb, "D1").gpio, periferico(amb, "D1").ativo) == (4, "baixo") and not _erros(amb)


def test_pmos_a_5v_comandado_por_3v3_nunca_desliga(tmp_path):
    """Vgs = 3,3 − 5 = −1,7 V com o pino a 1: um P-MOSFET de Vgs(th) baixo continua ligado."""
    amb = _placa(tmp_path, PMOS("Q1", "AO3401A", "NO", "IO4", "+5V"), R("R1", "470", "NO", "LED_A"), LED("D1", "LED_A", "GND"))
    assert periferico(amb, "D1").ativo == "sempre"
    assert any("D1 fica sempre ligado" in m for m in _erros(amb)), _erros(amb)


def test_rele_de_12v_com_nmos_e_pmos(tmp_path):
    pecas = [J("J2", "+12V"), NMOS("Q2", "2N7002", "PORTA", "IO4", "GND"), R("R1", "10k", "PORTA", "+12V"),
             PMOS("Q1", "AO3401A", "BOB", "PORTA", "+12V"), RELE("K1", "BOB", "GND", "+12V", "SAI", valor="SRD-12VDC-SL-C"), D("D2", "GND", "BOB")]
    amb = _placa(tmp_path, *pecas)
    assert (periferico(amb, "K1").gpio, periferico(amb, "K1").ativo) == (4, "alto"), mensagens(amb)
    _segue(amb, "K1", {"IO4=1": True, "IO4=0": False})


def test_saida_high_side_para_um_conector(tmp_path):
    saida = peca("J3", "BOMBA", "Connector:Conn_01x02", {"1": ("", "BOMBA"), "2": ("", "GND")})
    pecas = [J("J2", "+12V"), saida, NMOS("Q2", "2N7002", "PORTA", "IO4", "GND"), R("R1", "10k", "PORTA", "+12V"),
             PMOS("Q1", "AO3401A", "BOMBA", "PORTA", "+12V")]
    amb = _placa(tmp_path, *pecas)
    p = periferico(amb, "J3.1")
    assert (p.tipo, p.gpio, p.ativo, p.detalhes["saida"]) == ("sinal", 4, "alto", "high-side"), mensagens(amb)
    s = simulacao(amb)
    assert modelo(s, "J3.1").card()["texto"].startswith("aberta")
    _segue(amb, "J3.1", {"IO4=1": True, "IO4=0": False})


def test_saida_high_side_que_nunca_liga(tmp_path):
    """Sem o cobre entre o Q2 e a porta do Q1, a bomba nunca liga."""
    saida = peca("J3", "BOMBA", "Connector:Conn_01x02", {"1": ("", "BOMBA"), "2": ("", "GND")})
    amb = _placa(tmp_path, J("J2", "+12V"), saida, NMOS("Q2", "2N7002", "SOLTA", "IO4", "GND"), R("R1", "10k", "PORTA", "+12V"),
                 PMOS("Q1", "AO3401A", "BOMBA", "PORTA", "+12V"))
    assert not any(p.ref == "J3.1" and p.gpio >= 0 for p in amb.perifericos)


# --- mais do que um comando ------------------------------------------------------------


def test_led_entre_dois_gpio(tmp_path):
    amb = _placa(tmp_path, R("R1", "330", "IO4", "LED_A"), LED("D1", "LED_A", "IO5"), io={4: "IO4", 5: "IO5"})
    p = periferico(amb, "D1")
    assert p.ativo == "circuito" and set(p.detalhes["comandos"].split(" e ")) == {"o GPIO4", "o GPIO5"} and not _erros(amb)
    _segue(amb, "D1", {"IO4=1 IO5=0": True, "IO4=1 IO5=1": False, "IO4=0 IO5=1": False, "IO4=0 IO5=0": False})


def test_led_com_gpio_e_interruptor_em_serie(tmp_path):
    amb = _placa(tmp_path, R("R1", "330", "IO4", "MEIO"), SW("SW1", "MEIO", "LED_A"), LED("D1", "LED_A", "GND"))
    assert periferico(amb, "D1").ativo == "circuito" and not _erros(amb)
    _segue(amb, "D1", {"IO4=1 SW1=1": True, "SW1=0": False, "IO4=0 SW1=1": False})


def test_led_que_so_um_interruptor_acende(tmp_path):
    amb = _placa(tmp_path, SW("SW1", "+5V", "MEIO"), R("R1", "1k", "MEIO", "LED_A"), LED("D1", "LED_A", "GND"))
    assert periferico(amb, "D1").ativo == "circuito" and periferico(amb, "SW1").ativo == "circuito" and not _erros(amb)
    _segue(amb, "D1", {"SW1=1": True, "SW1=0": False})


def test_carga_nos_contactos_de_um_rele_do_circuito(tmp_path):
    pecas = [NPN("Q1", "MMBT3904", "BOB", "BASE", "GND"), R("R1", "1k", "IO4", "BASE"), SW("SW1", "+5V", "BOB_A"),
             RELE("K1", "BOB_A", "BOB", "+5V", "SAI"), D("D2", "BOB", "BOB_A")]
    amb = _placa(tmp_path, *pecas)
    assert periferico(amb, "K1").ativo == "circuito" and not _erros(amb)
    _segue(amb, "K1", {"IO4=1 SW1=1": True, "IO4=0": False, "IO4=1": True, "SW1=0": False})


# --- os que nada liga ------------------------------------------------------------------


def test_led_ao_contrario(tmp_path):
    amb = _placa(tmp_path, R("R1", "1k", "+5V", "LED_K"), LED("D1", "GND", "LED_K"))
    assert _erros(amb) == ["D1 está ao contrário: o cátodo fica do lado da alimentação e o ânodo do lado da massa; nunca acende."]


def test_led_sem_a_pista_da_massa(tmp_path):
    amb = _placa(tmp_path, R("R1", "1k", "+5V", "LED_A"), LED("D1", "LED_A", "unconnected-(D1-K-Pad1)"))
    assert any(m.startswith("D1 nunca acende: nada na placa lhe dá corrente") for m in _erros(amb)), mensagens(amb)


def test_led_comandado_por_uma_peca_que_nao_se_simula(tmp_path):
    ci = peca("U7", "TLC5940", "Driver_LED:TLC5940", {"1": ("OUT0", "LED_K"), "2": ("GND", "GND"), "3": ("VCC", "+5V")})
    amb = _placa(tmp_path, ci, R("R1", "1k", "+5V", "LED_A"), LED("D1", "LED_A", "LED_K"))
    assert not _erros(amb)
    assert any("D1: LED sem GPIO do U1 que o comande; liga ao U7 (TLC5940), que não se simula." in m for m in mensagens(amb, "info")), mensagens(amb)


# --- botões e interruptores --------------------------------------------------------------


def _nivel(s, gpio):
    _anda(s)
    return s._niveis().get(gpio)


def test_comutador_entre_a_alimentacao_e_a_massa(tmp_path):
    """SW_SPDT com o comum no GPIO: 1 de um lado, 0 do outro, sem pull-up."""
    sw = peca("SW1", "SW_SPDT", "Switch:SW_SPDT", {"1": ("A", "+3V3"), "2": ("B", "IO4"), "3": ("C", "GND")})
    amb = _placa(tmp_path, sw)
    assert periferico(amb, "SW1").tipo == "interruptor" and not _erros(amb)
    s = simulacao(amb)
    s.start()
    try:
        assert _nivel(s, 4) == 0
        s.entrada("SW1", True)
        assert _nivel(s, 4) == 1
    finally:
        s.stop()


def test_dip_de_quatro_posicoes(tmp_path):
    """Cada posição de um SW_DIP_x04 é um interruptor: SW1.1 (1–8), SW1.2 (2–7), SW1.3 (3–6) e SW1.4 (4–5)."""
    pinos = {str(k): ("", f"IO{g}") for k, g in zip((1, 2, 3, 4), (4, 5, 18, 19))} | {str(k): ("", "GND") for k in (5, 6, 7, 8)}
    amb = _placa(tmp_path, peca("SW1", "SW_DIP_x04", "Switch:SW_DIP_x04", pinos), *[R(f"R{k}", "10k", "+3V3", f"IO{g}") for k, g in enumerate((4, 5, 18, 19), 1)],
                 io={g: f"IO{g}" for g in (4, 5, 18, 19)})
    assert {p.ref: (p.gpio, p.ativo) for p in amb.perifericos if p.tipo == "interruptor"} == {
        "SW1.1": (4, "baixo"), "SW1.2": (5, "baixo"), "SW1.3": (18, "baixo"), "SW1.4": (19, "baixo")}
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("SW1.3", True)
        _anda(s)
        assert {g: s._niveis().get(g) for g in (4, 5, 18, 19)} == {4: 1, 5: 1, 18: 0, 19: 1}
    finally:
        s.stop()


def test_botao_num_gpio_so_de_entrada_sem_pull(tmp_path):
    """Os GPIO34 a 39 do ESP32 não têm pull-up interno: sem resistência na placa, o botão não se lê."""
    amb = _placa(tmp_path, BOTAO("SW1", "IO34", "GND"), io={34: "IO34"})
    assert any("o GPIO34 não tem resistência de pull-up na placa, nem pull-up interno" in m for m in _erros(amb)), mensagens(amb)
    com_pull = _placa(tmp_path, BOTAO("SW1", "IO34", "GND"), R("R1", "10k", "+3V3", "IO34"), io={34: "IO34"})
    assert periferico(com_pull, "SW1").detalhes["pull"] == "externo" and not _erros(com_pull)


def test_teclado_em_matriz(tmp_path):
    """Um botão entre dois GPIO (linha e coluna) é do circuito: com a linha a 0, premido põe a coluna a 0."""
    amb = _placa(tmp_path, BOTAO("SW1", "IO4", "IO5"), R("R1", "10k", "+3V3", "IO5"), io={4: "IO4", 5: "IO5"})
    assert periferico(amb, "SW1").ativo == "circuito" and not _erros(amb)
    s = simulacao(amb)
    s.start()
    try:
        s.entrada("U1.GPIO4", "0")
        assert _nivel(s, 5) == 1
        s.entrada("SW1", True)
        assert _nivel(s, 5) == 0
    finally:
        s.stop()


# --- consumo -----------------------------------------------------------------------------


def test_resistencia_entre_a_alimentacao_e_a_massa(tmp_path):
    """10 kΩ entre +5V e GND gastam 0,5 mA e 2,5 mW, e não a corrente da placa inteira."""
    amb = _placa(tmp_path, R("R1", "10k", "+5V", "GND"))
    s = simulacao(amb)
    s._ligar_placa()
    r1 = s.solucao_dc().componentes["R1"]
    assert r1["i_a"] == pytest.approx(0.5e-3, rel=1e-3) and r1["p_w"] == pytest.approx(2.5e-3, rel=1e-3)


def test_consumo_das_pecas_que_nenhum_gpio_comanda(tmp_path):
    """50 Ω entre +3V3 e GND: 66 mA a mais na fonte de 5 V."""
    sem, com = (_placa(tmp_path, *extra).energia.passo({}).fontes["J1"]["corrente_ma"] for extra in ((), (R("R1", "50", "+3V3", "GND"),)))
    assert com - sem == pytest.approx(66, abs=0.5)


def test_pino_de_referencia_de_um_programador_nao_e_uma_fonte(tmp_path):
    """O VTref de um conector SWD/JTAG mede a tensão da placa: não a alimenta."""
    swd = peca("J5", "SWD", "Connector:Conn_ARM_JTAG_SWD_10", {"1": ("VTref", "+3V3"), "2": ("SWDIO", "IO4"), "3": ("GND", "GND")})
    amb = _placa(tmp_path, swd)
    assert [p.ref for p in amb.perifericos if p.tipo == "fonte"] == ["J1"]


# --- transístores sem ficha ---------------------------------------------------------------


def test_transistor_sem_ficha_nao_e_um_erro_da_placa(tmp_path):
    """Um XQ9999N que a biblioteca não conhece: supõe-se que comuta, e diz-se que não se verifica."""
    q = peca("Q1", "XQ9999N", "Transistor_FET:XQ9999N", {"1": ("G", "IO4"), "2": ("D", "N1"), "3": ("S", "GND")})
    q2 = peca("Q2", "XQ9999N", "Transistor_FET:XQ9999N", {"1": ("G", "IO5"), "2": ("D", "SAIDA"), "3": ("S", "GND")})
    amb = _placa(tmp_path, q, RELE("K1", "+5V", "N1", "C", "NO"), q2, J("J2", "SAIDA"), io={4: "IO4", 5: "IO5"})
    assert not _erros(amb)
    assert (periferico(amb, "K1").gpio, periferico(amb, "K1").ativo) == (4, "alto")
    assert (periferico(amb, "J2.1").gpio, periferico(amb, "J2.1").ativo) == (5, "alto")
    for ref, trans in (("K1", "Q1"), ("J2.1", "Q2")):
        (m,) = [m for m in mensagens(amb, "aviso") if m.startswith(f"{ref}:")]
        assert trans in m and "ficha" in m
