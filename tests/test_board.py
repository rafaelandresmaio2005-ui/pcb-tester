from pathlib import Path

import pytest

from placas import ESP, J, LDO, LED, R, ambiente, mensagens, periferico
from pcbsim import board, kicad
from pcbsim.netlist import Component, Netlist, Pin

EXAMPLE = Path(__file__).parent.parent / "examples" / "blink" / "blink.kicad_sch"


def test_gpio_por_nome():
    assert board.esp32_gpio("IO2") == 2
    assert board.esp32_gpio("GPIO13") == 13
    assert board.esp32_gpio("TXD0/IO1") == 1
    assert board.esp32_gpio("SENSOR_VP") == 36
    assert board.esp32_gpio("EN") is None


def test_exemplo_blink():
    amb = board.analyse(kicad.load(EXAMPLE, use_kicad_cli=False))
    assert amb.mcu.ref == "U1"
    placa = [p for p in amb.perifericos if p.local == "placa"]
    assert len(placa) == 1
    led = placa[0]
    assert (led.ref, led.gpio, led.ativo) == ("D1", 2, "alto")
    assert led.detalhes["resistencia"] == {"ref": "R1", "valor": "330"}
    assert led.detalhes["cor"] == "vermelho"
    assert not [a for a in amb.avisos if a.gravidade == "erro"]


def _nl(led_net_a, led_net_k, extra=()):
    u = Component("U1", "ESP32-WROOM-32", "x:ESP32-WROOM-32")
    u.pins["24"] = Pin("24", "IO2", "N1")
    u.pins["10"] = Pin("10", "IO34", "N34")
    d = Component("D1", "LED", "Device:LED")
    d.pins["1"] = Pin("1", "K", led_net_k)
    d.pins["2"] = Pin("2", "A", led_net_a)
    nl = Netlist(components={"U1": u, "D1": d})
    for c in extra:
        nl.components[c.ref] = c
    return nl


def test_led_sem_resistencia_e_erro():
    amb = board.analyse(_nl("N1", "GND"))
    assert amb.perifericos[0].gpio == 2
    assert any("sem resistência" in a.mensagem for a in amb.avisos)


def test_led_ativo_baixo():
    r = Component("R5", "1k", "Device:R", pins={"1": Pin("1", "", "+3V3"), "2": Pin("2", "", "NA")})
    amb = board.analyse(_nl("NA", "N1", [r]))
    p = amb.perifericos[0]
    assert (p.gpio, p.ativo) == (2, "baixo")


@pytest.mark.parametrize("pecas, ativo", [
    # A resistência em série tanto pode estar de um lado do LED como do outro.
    ([LED("D1", "K", "GND"), R("R1", "330", "SINAL", "K")], "alto"),
    ([LED("D1", "SINAL", "K"), R("R1", "330", "K", "GND")], "alto"),
    ([LED("D1", "K1", "K2"), R("R1", "330", "SINAL", "K1"), R("R2", "100", "K2", "GND")], "alto"),
    ([LED("D1", "K", "SINAL"), R("R1", "330", "+3V3", "K")], "baixo"),
    ([LED("D1", "+3V3", "K"), R("R1", "330", "K", "SINAL")], "baixo"),
])
def test_led_com_a_resistencia_de_qualquer_lado(tmp_path, pecas, ativo):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({4: "SINAL"}), *pecas)
    d1 = periferico(amb, "D1")
    assert (d1.gpio, d1.ativo, d1.detalhes["resistencia"]["ref"]) == (4, ativo, "R1")
    aceso, apagado = ("1", "0") if ativo == "alto" else ("0", "1")
    assert d1.detalhes["eletrico"][aceso]["i_ma"] > 1 and d1.detalhes["eletrico"][apagado]["i_ma"] < 0.1
    assert not mensagens(amb, "erro")


@pytest.mark.parametrize("valor, cor", [
    ("LED_Red", "vermelho"), ("LED verde", "verde"), ("IR333", "infravermelho"), ("LED_IR", "infravermelho"),
    ("Infrared 940nm", "infravermelho"), ("Infravermelho", "infravermelho"), ("LED_Circular_White", "branco"),
    ("LED_Circular", "vermelho"),  # sem cor no valor: vermelho, e não infravermelho pelo "ir" de circular
])
def test_cor_do_led(valor, cor):
    assert board._led_colour(valor) == cor


def test_gpio_so_entrada():
    amb = board.analyse(_nl("N34", "GND"))
    assert any("só funciona como entrada" in a.mensagem for a in amb.avisos)


def test_periferico_externo_no_conector():
    amb = board.analyse(kicad.load(EXAMPLE, use_kicad_cli=False))
    ext = [p for p in amb.perifericos if p.local == "externo" and p.tipo == "led"]
    assert len(ext) == 1
    assert (ext[0].conector, ext[0].gpio, ext[0].tipo) == ("J1.1", 4, "led")


def test_fonte_externa_no_conector():
    amb = board.analyse(kicad.load(EXAMPLE, use_kicad_cli=False))
    fontes = [p for p in amb.perifericos if p.tipo == "fonte"]
    assert len(fontes) == 1
    f = fontes[0]
    assert (f.ref, f.conector, f.detalhes["tensao_v"]) == ("J2", "J2.1", 3.3)


def test_tensao_pelo_nome():
    assert board._supply_voltage("+3V3") == 3.3
    assert board._supply_voltage("+5V") == 5.0
    assert board._supply_voltage("12V") == 12.0
    assert board._supply_voltage("VBAT") == 3.7
    assert board._supply_voltage("/LED_EXT") is None


def test_linhas_de_dados_usb_nao_sao_alimentacao():
    assert board._supply_voltage("/USB_DP") is None
    assert board._supply_voltage("/USB_DN") is None
    assert board._supply_voltage("USB_D+") is None
    assert board._supply_voltage("/VBUS") == 5.0


def test_esp32_s3_e_reconhecido():
    u = Component("U2", "ESP32-S3-WROOM-1-N8", "RF_Module:ESP32-S3-WROOM-1")
    u.pins["37"] = Pin("37", "TXD0", "TX")
    u.pins["31"] = Pin("31", "IO38", "LED")
    mcu = board.find_mcu(Netlist(components={"U2": u}))
    assert mcu.familia == "esp32s3" and mcu.gpio_por_pino == {"37": 43, "31": 38}


def test_esp32_de_outra_familia_e_dito_pelo_nome():
    u = Component("U2", "ESP32-C3-MINI-1", "RF_Module:ESP32-C3-MINI-1")
    amb = board.analyse(Netlist(components={"U2": u}))
    assert amb.mcu is None
    assert any("U2 é um ESP32-C3" in a.mensagem for a in amb.avisos)


def test_furo_de_fixacao_m3_nao_e_diodo():
    from pcbsim import biblioteca

    furo = Component("H1", "M3", "Mechanical:MountingHole", "MountingHole:MountingHole_3.2mm_M3")
    diodo = Component("D1", "M7", "Device:D", "Diode_SMD:D_SMA")
    bib = biblioteca.default()
    assert bib.tipo(furo) == "mecanico"
    assert bib.identificar(diodo).peca.id == "1N4007"


def test_conector_usb_c_com_mpn_usb4105_nao_e_schottky():
    from pcbsim import biblioteca

    j = Component("J3", "USB-C", "Connector:USB_C_Receptacle_USB2.0_16P", fields={"MPN": "USB4105-GF-A"})
    assert biblioteca.default().tipo(j) != "diodo"
    d = Component("D2", "SB560", "Device:D_Schottky")
    assert biblioteca.default().tipo(d) == "diodo"


def test_divisor_ate_ao_gpio():
    u = Component("U1", "ESP32-S3-WROOM-1", "RF_Module:ESP32-S3-WROOM-1")
    u.pins["12"] = Pin("12", "IO8", "SENSE")
    rt = Component("R18", "33k", "Device:R")
    rt.pins.update({"1": Pin("1", "", "SDC"), "2": Pin("2", "", "SENSE")})
    rb = Component("R19", "10k", "Device:R")
    rb.pins.update({"1": Pin("1", "", "SENSE"), "2": Pin("2", "", "/GND")})
    j = Component("J1", "Conn", "Connector:Conn_01x02")
    j.pins["1"] = Pin("1", "", "SDC")
    nl = Netlist(components={c.ref: c for c in (u, rt, rb, j)})
    mcu = board.find_mcu(nl)
    frac, texto = board.divisor(nl, mcu, "SDC", "J1")
    assert abs(frac - 10 / 43) < 1e-9 and "R18" in texto and "R19" in texto


def _conector(ref, pinos):
    return Component(ref, "Conn", "Connector_Generic:Conn_01x04",
                     pins={n: Pin(n, f"Pin_{n}", net) for n, net in pinos.items()})


def test_mesmo_sinal_em_varios_pinos_e_um_so_externo():
    u = Component("U1", "ESP32-WROOM-32", "x:ESP32-WROOM-32")
    u.pins["24"] = Pin("24", "IO2", "SDC")
    nl = Netlist(components={"U1": u, "J1": _conector("J1", {"1": "SDC", "11": "SDC"}), "J2": _conector("J2", {"2": "SDC"})})
    ext = [p for p in board.analyse(nl).perifericos if p.local == "externo"]
    assert [p.ref for p in ext] == ["J1.1"]
    assert ext[0].detalhes["outros_pinos"] == ["J1.11", "J2.2"]


def test_uart0_da_consola_nao_e_um_sinal():
    u = Component("U1", "ESP32-S3-WROOM-1", "x:ESP32-S3-WROOM-1")
    u.pins["37"] = Pin("37", "TXD0", "U0TX")
    u.pins["36"] = Pin("36", "RXD0", "U0RX")
    u.pins["4"] = Pin("4", "IO4", "OUT4")
    nl = Netlist(components={"U1": u, "J4": _conector("J4", {"1": "OUT4", "2": "U0TX", "3": "U0RX"})})
    amb = board.analyse(nl)
    assert amb.mcu.familia == "esp32s3"
    assert [p.ref for p in amb.perifericos if p.local == "externo"] == ["J4.1"]
