"""Biblioteca de peças e modelo elétrico."""

from pathlib import Path

import pytest
from placas import ESP, J, LDO, R, ambiente, mensagens, netlist, peca, spice_de

from pcbsim import biblioteca as B
from pcbsim import board, eletrico, kicad, spice
from pcbsim.netlist import Component, Pin

EX = Path(__file__).resolve().parent.parent / "examples"
RELES = EX / "reles-4-canais" / "reles-4-canais.kicad_sch"


@pytest.mark.parametrize(
    "texto, valor",
    [("10k/R0603", 1e4), ("2K2", 2200), ("4.7k", 4700), ("330R", 330), ("0R(board_mounted)", 0), ("49.9R/1%", 49.9), ("1K", 1000), ("22", 22), ("100nF/50V", 1e-7)],
)
def test_valor_si(texto, valor):
    assert B.valor_si(texto) == pytest.approx(valor)


@pytest.mark.parametrize("unidade, texto, valor", [
    ("R", "R47", 0.47), ("R", "R010", 0.01), ("R", "0R01", 0.01), ("R", "10mR", 0.01), ("R", "5 mΩ", 0.005), ("R", "500uR", 5e-4),
    ("R", "1M", 1e6), ("R", "1Meg", 1e6), ("R", "10 kOhm", 1e4), ("R", "10k ohm", 1e4), ("R", "4k7 Ω", 4700), ("R", "10,5k", 10500),
    ("R", "10k_0402", 1e4), ("R", "10k±1%", 1e4), ("R", "1/4W 4K7", 4700), ("R", "0603 10k", 1e4), ("R", "100 5V", 100),
    ("R", "R1206", None), ("R", "100n", None), ("R", "1N4148", None), ("R", "5%", None), ("R", "R", None), ("R", "1-776280-1", None),
    ("F", "2u2", 2.2e-6), ("F", "22 pF", 22e-12), ("F", "10UF/16V", 1e-5), ("F", "50V 100nF", 1e-7), ("F", "5.5V 1F", 1.0),
    ("F", "2(CL-Cs)", None), ("F", "100", None), ("F", "0.1", None), ("F", "10k", None), ("F", "1N4148", None),
    ("H", "4u7", 4.7e-6), ("H", "10uH", 1e-5), ("H", "600R@100MHz", None),
    ("V", "3V3", 3.3), ("V", "5V1", 5.1), ("V", "12", 12.0),
    ("", "3V3", 3.3), ("", "2N7002", None), ("", "16F84", None), ("", "74HC14", None), ("", "1393212-8", None),
])
def test_valor_com_a_unidade_da_peca(unidade, texto, valor):
    v = B.valor_si(texto, unidade)
    assert v is None if valor is None else v == pytest.approx(valor)


def test_reconhece_todas_as_pecas_dos_exemplos():
    bib = B.default()
    for sch in (RELES, EX / "blink" / "blink.kicad_sch"):
        ok, falta = bib.relatorio(kicad.load(sch, use_kicad_cli=False))
        assert falta == []
    nl = kicad.load(RELES, use_kicad_cli=False)
    ok, _ = bib.relatorio(nl)
    assert ok["K1"] == "SRD-05VDC-SL-C" and ok["U5"] == "PC817" and ok["Q2"] == "BC547" and ok["Q1"] == "MBT3904DW1"
    assert ok["U1"] == "AMS1117-3.3" and ok["D3"] == "1N4007" and ok["D2"] == "led" and ok["J1"] == "conector"
    r = bib.identificar(nl.components["U5"])
    assert r.pino("coletor").number == "4" and r.pino("anodo").number == "1"
    q1 = bib.identificar(nl.components["Q1"]).unidades()
    assert [u["b"].name for u in q1] == ["B1", "B2"]


def test_reconhece_l7805_com_ficha_propria():
    bib = B.default()
    comp = Component(
        "U9",
        "L7805",
        "Regulator_Linear:L7805",
        "Package_TO_SOT_THT:TO-220-3_Vertical",
        pins={"1": Pin("1", "IN"), "2": Pin("2", "GND"), "3": Pin("3", "OUT")},
    )
    r = bib.identificar(comp)
    assert r is not None and r.peca.id == "L7805"
    assert r.tipo == "regulador"
    assert r.pino("entrada").number == "1"
    assert r.peca.eletrico["i_max_a"] == 1.5
    assert r.limite("v_max_entrada_v") == 35.0


def test_biblioteca_do_projeto_ganha(tmp_path):
    d = tmp_path / B.PROJECT_DIR
    d.mkdir()
    (d / "meu.toml").write_text(
        '[[peca]]\nid = "meu-rele"\ntipo = "rele"\nprioridade = 100\nreconhecer.valor = ["SRD-05VDC"]\n'
        'pinos = { bobina_a = ["A1"], bobina_b = ["A2"], com = ["COM"], no = ["NO"], nc = ["NC"] }\n'
        "eletrico = { v_bobina_v = 5.0, r_bobina_ohm = 1000, operar = 0.75, libertar = 0.1 }\n",
        encoding="utf-8",
    )
    bib = B.Biblioteca.carregar(tmp_path)
    nl = kicad.load(RELES, use_kicad_cli=False)
    assert bib.identificar(nl.components["K1"]).peca.id == "meu-rele"


def _eletrico(mods: dict[str, str] | None = None):
    bib = B.default()
    nl = kicad.load(RELES, use_kicad_cli=False)
    for ref, v in (mods or {}).items():
        nl.components[ref].value = v
    amb = board.analyse(nl, bib)
    res = eletrico.analyse(nl, bib, amb)
    eletrico.apply(amb, nl, bib, res)
    return amb, res, {p.ref: p for p in amb.perifericos}


def test_reles_valores_tipicos():
    amb, res, p = _eletrico()
    assert res.rails["+5V"] == pytest.approx(5.0) and res.rails["+3.3V"] == pytest.approx(3.3)
    assert p["K1"].ativo == "baixo" and p["D2"].ativo == "baixo" and p["D1"].ativo == "sempre"
    e = p["K1"].detalhes["eletrico"]["0"]
    assert 4.7 < e["v_bobina"] < 5.0 and 65 < e["i_bobina_ma"] < 72
    assert 1.5 < p["D2"].detalhes["eletrico"]["0"]["i_ma"] < 2.5
    assert p["K1"].detalhes["eletrico"]["1"]["v_bobina"] < 0.1
    assert not [a for a in res.avisos if a.gravidade in ("erro", "aviso")]


def test_resistencia_de_base_alta_demais_o_rele_nunca_fecha():
    amb, res, p = _eletrico({"R10": "47K"})
    assert p["K1"].ativo == "nunca" and p["J1"].ativo == "nunca"
    assert any("K1 nunca fecha" in a.mensagem for a in res.avisos)
    assert p["K2"].ativo == "baixo"


def test_margem_pequena_avisa_no_pior_caso():
    amb, res, p = _eletrico({"R10": "10K"})
    assert p["K1"].ativo == "baixo"
    assert any("K1 funciona com valores típicos" in a.mensagem and "hFE mínimo do Q2" in a.mensagem for a in res.avisos)


def test_rele_de_12v_numa_placa_de_5v():
    amb, res, p = _eletrico({"K1": "SRD-12VDC-SL-C"})
    assert p["K1"].ativo == "nunca"
    assert any("precisa de 9,00 V" in a.mensagem for a in res.avisos)


def test_corrente_a_mais_no_led_e_no_gpio():
    amb, res, p = _eletrico({"R9": "47"})
    assert any(a.gravidade == "erro" and "D2: passam" in a.mensagem for a in res.avisos)
    assert any("GPIO21 a 0: o pino absorve" in a.mensagem for a in res.avisos)


def test_regulador_sem_entrada_deixa_o_mcu_sem_alimentacao():
    bib = B.default()
    nl = kicad.load(RELES, use_kicad_cli=False)
    nl.components["U1"].pins["3"].net = "Ilha-(U1-3)"  # entrada do regulador solta
    amb = board.analyse(nl, bib)
    res = eletrico.analyse(nl, bib, amb)
    assert "+3.3V" not in res.rails
    assert "U4 não recebe tensão em +3.3V" in amb.alimentacao


def test_blink():
    bib = B.default()
    nl = kicad.load(EX / "blink" / "blink.kicad_sch", use_kicad_cli=False)
    amb = board.analyse(nl, bib)
    res = eletrico.analyse(nl, bib, amb)
    eletrico.apply(amb, nl, bib, res)
    d1 = next(p for p in amb.perifericos if p.ref == "D1")
    assert d1.ativo == "alto" and 3 < d1.detalhes["eletrico"]["1"]["i_ma"] < 6


@pytest.mark.parametrize("texto, valor", [("330k 1%", 330e3), ("3.32k 0.1%", 3320), ("2k 100W TO-247", 2000), ("100nF 50V X7R", 1e-7), ("60.4 1%", 60.4)])
def test_valor_com_tolerancia_e_tensao(texto, valor):
    assert B.valor_si(texto) == pytest.approx(valor)


@pytest.mark.parametrize("ref, valor, lib, tipo", [
    ("J3", "Contactor", "Connector:Conn_01x02", "conector"),
    ("J4", "CONTACTOS AUX", "Connector:Conn_01x04", "conector"),
    ("SW1", "Tactile 6x6", "", "botao"),
    ("SW2", "TACT_SWITCH", "", "botao"),
    ("SW3", "SS12D00G4", "", "interruptor"),
    ("SW4", "SS-12F44", "", "interruptor"),
    ("D4", "SS14", "", "diodo"),
    ("D5", "SS34A", "", "diodo"),
    ("D6", "SS12", "", "diodo"),
])
def test_o_nome_nao_engana_o_tipo(ref, valor, lib, tipo):
    """«ConTACTor» não é um botão nem um interruptor SS12D00 um díodo Schottky (SS12)."""
    assert B.default().tipo(Component(ref, valor, lib)) == tipo


# --- reconhecer ------------------------------------------------------------------------------------

DOIS = ("", "")


def _comp(ref, valor, lib, nomes, **campos):
    return peca(ref, valor, lib, {str(i): (n, f"N{i}") for i, n in enumerate(nomes, 1)}, **campos)


@pytest.mark.parametrize("ref, valor, lib, nomes, ficha", [
    # Num conector, o valor diz o que lá se liga, e não o que a peça é.
    ("J6", "TS- ACUMULADOR", "Connector_Generic:Conn_01x02", DOIS, "conector"),
    ("J1", "SW_Push", "Connector_Generic:Conn_01x02", DOIS, "conector"),
    ("J1", "CLK 8MHz", "Connector_Generic:Conn_01x02", DOIS, "conector"),
    ("J4", "ESP32-DEVKIT-V1", "Connector_Generic:Conn_01x15", ("",) * 15, "conector"),
    ("J5", "BOOT", "FSPT_Slave:Conn_MNL_1x3", ("",) * 3, "conector"),
    ("TP1", "GND", "Connector:TestPoint", ("",), "mecanico"),
    ("S1", "TS-1187A", "x:TS-1187A", ("1", "2", "3", "4"), "botao"),
    # Mais pinos do que a peça da ficha, e com outros nomes: é outra peça.
    ("D1", "WS2812B", "LED:WS2812B", ("VDD", "DOUT", "VSS", "DIN"), None),
    ("D1", "LED_RGB", "Device:LED_RGB", ("RK", "GK", "BK", "BA", "GA", "RA"), None),
    ("D1", "LED", "Device:LED_Dual_AKA", ("A1", "K", "A2"), None),
    ("D1", "D", "Device:D_Dual_CommonCathode_AAK", ("A", "A", "K"), None),
    ("D1", "MB6S", "Diode_Bridge:MB6S", ("+", "-", "~", "~"), None),
    ("D1", "DB3", "Device:D_DIAC", ("A1", "A2"), None),
    ("Q1", "BC847BS", "Transistor_BJT:BC847BS", ("E1", "B1", "C2", "E2", "B2", "C1"), None),
    ("Q1", "2N7002DW", "Transistor_FET:2N7002DW", ("S1", "G1", "D2", "S2", "G2", "D1"), None),
    ("R1", "10k", "Device:R_Potentiometer", ("1", "2", "3"), None),
    ("RV1", "10k", "Device:R_Potentiometer", ("1", "2", "3"), None),
    ("RS1", "0R01", "Device:R_Shunt", ("",) * 4, None),
    ("C1", "100nF", "Device:C_Feedthrough", ("1", "2", "3"), None),
    # Mais pinos, mas os da ficha estão lá pelo nome: é ela.
    ("Q1", "BUK9M15-60EX", "Transistor_FET:BUK9M15-60EX", ("S", "S", "S", "G", "D"), "BUK9M15-60E"),
    ("Q1", "Si4850", "Device:Q_NMOS_SSSGDDDD", ("S", "S", "S", "G", "D", "D", "D", "D"), "nmos"),
    ("Q1", "MBT3904DW1", "local:MBT3904DW1", ("E1", "B1", "C2", "E2", "B2", "C1"), "MBT3904DW1"),
    ("Q1", "MMBT3906", "Transistor_BJT:MMBT3906", ("B", "E", "C"), "pnp"),
    # Pelo símbolo do KiCad, com outra referência.
    ("RSENSE1", "0.1", "Device:R", DOIS, "resistencia-simbolo"), ("RSH1", "0R01", "Device:R_Small", DOIS, "resistencia-simbolo"),
    ("RN1", "4x10k", "Device:R_Pack04", ("",) * 8, "rede-resistencias"),
    ("RV1", "10k", "Device:R_Variable", DOIS, None),
    ("J7", "TSW-109-10-G-S", "Samtec:TSW-109-10-G-S", DOIS, "conector-referencia"),
    ("CN2", "DT13-08PA", "Deutsch:DT13-08PA", DOIS, "conector-referencia"),
    ("FB1", "600R@100MHz", "Device:FerriteBead", DOIS, "bobine"),
    ("Y1", "16MHz", "Device:Crystal", DOIS, "cristal"), ("X1", "ABM8-16.000MHZ", "x:ABM8", DOIS, "cristal"),
    ("U9", "ESP32-DEVKIT-V1", "placas:ESP32-DEVKIT-V1", ("3V3", "GND", "D2"), "ESP32-DEVKIT"),
    ("U5", "LM1117MPX-5.0NOPB", "x:LM1117MPX-5.0NOPB", ("ADJ/GND", "VOUT", "VIN", "VOUT_2"), "AMS1117-5.0"),
])
def test_reconhecer(ref, valor, lib, nomes, ficha):
    r = B.Biblioteca.carregar().identificar(_comp(ref, valor, lib, nomes))
    assert (r.peca.id if r else None) == ficha


def test_as_fichas_do_utilizador_mandam():
    """As regras dos conectores e dos pinos a mais são das fichas do pcbsim: quem escreve uma ficha para a sua
    peça sabe o que ela é (um shunt de quatro terminais, um módulo num conector)."""
    bib = B.Biblioteca.carregar(extras=[
        {"id": "shunt", "tipo": "resistencia", "reconhecer": {"lib": ["R_Shunt"]}, "pinos": {"a": ["1"], "b": ["4"]}},
        {"id": "teclado", "tipo": "botao", "reconhecer": {"valor": ["^TECLA"]}},
    ])
    shunt = _comp("RS1", "0R01", "Device:R_Shunt", ("",) * 4)
    assert bib.identificar(shunt).peca.id == "shunt"
    assert bib.identificar(_comp("J1", "TECLA 1", "Connector_Generic:Conn_01x02", DOIS)).peca.id == "teclado"
    (el,) = eletrico._elements(shunt, bib.identificar(shunt), False)
    assert (el.a, el.b, el.r) == ("N1", "N4", 0.01)


def test_a_mesma_peca_com_outro_mpn():
    """A biblioteca fica na memória entre projetos: mudar só o MPN tem de mudar a ficha."""
    bib = B.Biblioteca.carregar()
    pinos = ("GND", "VO", "VI")
    assert bib.identificar(_comp("U1", "LDO", "x:SOT223", pinos, MPN="AMS1117-3.3")).peca.id == "AMS1117-3.3"
    assert bib.identificar(_comp("U1", "LDO", "x:SOT223", pinos, MPN="AMS1117-5.0")).peca.id == "AMS1117-5.0"


# --- pinos do MCU ------------------------------------------------------------------------------------


@pytest.mark.parametrize("nome, familia, gpio", [
    ("IO2", "esp32", 2), ("GPIO13", "esp32", 13), ("TXD0/IO1", "esp32", 1), ("SENSOR_VP", "esp32", 36), ("TXD0", "esp32s3", 43),
    ("VP", "esp32", 36), ("VN", "esp32", 39), ("RX2", "esp32", 16), ("TX2", "esp32", 17), ("RX0", "esp32", 3), ("TX0", "esp32s3", 43),
    ("IO1_TX", "esp32", 1), ("TXD0(IO1)", "esp32", 1), ("GPIO36 (VP)", "esp32", 36), ("GPIO_4", "esp32", 4), ("IO04", "esp32", 4),
    ("GPIO27/ADC2_CH7/TOUCH7/RTC_GPIO17", "esp32", 27), ("RTC_GPIO17_IO27", "esp32", 27),
    ("3V3", "esp32", None), ("GND", "esp32", None), ("EN", "esp32", None), ("VDD3P3_RTC", "esp32", None), ("ADC1_CH3", "esp32", None),
    ("RTC_GPIO17", "esp32", None), ("D2", "esp32", None),
])
def test_nomes_dos_pinos_do_esp32(nome, familia, gpio):
    assert board.esp32_gpio(nome, familia) == gpio


DEVKIT_V1 = ("3V3", "GND", "D15", "D2", "D4", "RX2", "TX2", "D5", "D18", "D19", "D21", "RX0", "TX0", "D22", "D23",
             "EN", "VP", "VN", "D34", "D35", "D32", "D33", "D25", "D26", "D27", "D14", "D12", "D13", "GND", "VIN")


def test_devkit_v1_com_os_nomes_da_serigrafia():
    """No DevKit V1 da DOIT, D2 é o GPIO2, RX2 o GPIO16 e VP o GPIO36."""
    mcu = board.find_mcu(netlist(_comp("U4", "ESP32-DEVKIT-V1", "ESP32-DEVKIT-V1:ESP32-DEVKIT-V1", DEVKIT_V1)))
    esperado = {n: int(n[1:]) for n in DEVKIT_V1 if n[0] == "D"} | {"RX2": 16, "TX2": 17, "RX0": 3, "TX0": 1, "VP": 36, "VN": 39}
    assert {DEVKIT_V1[int(num) - 1]: g for num, g in mcu.gpio_por_pino.items()} == esperado


def test_noutras_placas_o_d2_nao_e_o_gpio2(tmp_path):
    """Num D1 mini ou num Nano ESP32 os D0 a D13 são os do Arduino: não se adivinha, avisa-se."""
    u = _comp("U1", "ESP32 D1 mini", "x:ESP32_D1_mini", ("3V3", "GND", "D0", "D1", "D2", "D3", "D4", "D5"))
    assert board.find_mcu(netlist(u)).gpio_por_pino == {}
    (m,) = mensagens(ambiente(tmp_path, u), "erro", "não reconheço nenhum pino")
    assert "U1" in m and "D0" in m


def test_o_mcu_e_o_que_tem_gpio(tmp_path):
    """Um conector de programação chamado «ESP32_PROG», antes do módulo pela referência, não é o MCU."""
    prog = _comp("J1", "ESP32_PROG", "Connector_Generic:Conn_01x06", ("TX", "RX", "EN", "IO0", "3V3", "GND"))
    antena = _comp("A1", "ANT ESP32", "x:ANT", ("",))
    esp = ESP({4: "IO4"}, ref="U1")
    assert board.find_mcu(netlist(prog, antena, esp)).ref == "U1"
    assert board.find_mcu(netlist(prog)) is None


def test_dois_mcu_na_placa_avisa(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+3V3"), ESP({4: "IO4"}, ref="U1"), ESP({4: "IO4B"}, ref="U2"))
    assert amb.mcu.ref == "U1"
    (m,) = mensagens(amb, "aviso", "U2")
    assert "só" in m and "U1" in m


# --- pinos que não se encontram -----------------------------------------------------------------------


def test_bss138_sem_nomes_nos_pinos():
    """SOT-23: 1 porta, 2 fonte, 3 dreno (símbolo BSS138 do KiCad)."""
    c = peca("Q3", "BSS138", "BSS138:BSS138", {"1": ("", "PORTA"), "2": ("", "GND"), "3": ("", "RELE")})
    (m,) = eletrico._elements(c, B.Biblioteca.carregar().identificar(c), False)
    assert (m.d, m.g, m.s) == ("RELE", "PORTA", "GND")


def test_peca_com_ficha_mas_sem_os_pinos_dela_avisa(tmp_path):
    """Reconhecida pelo valor, mas com pinos que a ficha não conhece: ficava fora do circuito sem se saber."""
    q = peca("Q1", "2N2222", "x:2N2222", {"1": ("", "GND"), "2": ("", "N1"), "3": ("", "N2")})
    (m,) = mensagens(ambiente(tmp_path, J("J1", "+5V"), q, R("R1", "1k", "+5V", "N2")), "aviso", "Q1")
    assert "coletor" in m and "base" in m and "emissor" in m


# --- dois díodos no mesmo encapsulamento ---------------------------------------------------------------


def test_bat54c_junta_duas_alimentacoes(tmp_path):
    """Um BAT54C (1 e 2 ânodos, 3 cátodo) escolhe a maior de duas fontes: 0,35 V abaixo dela."""
    d1 = peca("D1", "BAT54C", "Diode:BAT54C", {"1": ("", "+5V"), "2": ("", "VBUS"), "3": ("", "VIN")})
    amb = ambiente(tmp_path, J("J1", "+5V"), J("J2", "VBUS"), d1, LDO(entrada="VIN"), ESP({4: "IO4"}))
    assert not mensagens(amb, "erro")
    assert amb.dc.rails["VIN"] == pytest.approx(4.65, abs=0.1) and amb.dc.rails["+3V3"] == pytest.approx(3.3)


def test_bat54s_prende_a_entrada_a_alimentacao(tmp_path):
    """BAT54S no pino: 5 V por 10 kΩ ficam em 3,3 V mais a queda do Schottky (e 0,16 mA por ele)."""
    d1 = peca("D1", "BAT54S", "Diode:BAT54S", {"1": ("A", "GND"), "2": ("K", "+3V3"), "3": ("COM", "IO4")})
    pecas = J("J1", "+5V"), LDO(), ESP({4: "IO4"}), R("R1", "10k", "+5V", "IO4"), d1
    sol = ambiente(tmp_path, *pecas).dc.resolver({})
    assert 3.45 < sol.nets["IO4"] < 3.65
    assert sol.componentes["R1"]["i_a"] == pytest.approx(0.14e-3, rel=0.1)


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_dois_diodos_no_ngspice_dao_o_mesmo(tmp_path):
    d1 = peca("D1", "BAV70", "Diode:BAV70", {"1": ("A", "A1"), "2": ("A", "A2"), "3": ("K", "K1")})
    d2 = peca("D2", "BAW56", "Diode:BAW56", {"1": ("K", "GND"), "2": ("K", "B2"), "3": ("A", "B1")})
    pecas = (J("J1", "+5V"), d1, d2, R("R1", "1k", "+5V", "A1"), R("R2", "10k", "+5V", "A2"), R("R3", "1k", "K1", "GND"),
             R("R4", "4k7", "+5V", "B1"), R("R5", "1k", "B2", "GND"))
    amb = ambiente(tmp_path, *pecas)
    dc = amb.dc.resolver({}).nets
    n = spice_de(amb, *pecas)
    v = spice.Ngspice.carregar().correr(n.texto, "op")
    for net in ("A1", "A2", "K1", "B1", "B2"):
        assert v[n.nos[net]][0] == pytest.approx(dc[net], abs=0.03), net


def test_resistencia_variavel_simula_se_com_o_maximo(tmp_path):
    """«R_Variable 5K» lê-se como 5 kΩ, com uma nota: não se sabe em que posição está."""
    from placas import J, R, ambiente, mensagens, peca

    amb = ambiente(tmp_path, J("J1", "+5V"), peca("R1", "R_Variable 5K", "Device:R_Variable", {"1": ("", "+5V"), "2": ("", "A")}), R("R2", "5k", "A", "GND"))
    assert amb.dc.resolver({}).nets["A"] == pytest.approx(2.5, abs=0.01)
    assert not mensagens(amb, "erro") and [m for m in mensagens(amb, "info") if m.startswith("R1") and "variável" in m]
