"""Nomes das nets: o que é massa, alimentação ou sinal (`nomes.py`), e o que isso muda na placa."""

import threading

import pytest
from placas import ESP, J, LDO, LED, R, ambiente, mensagens, peca, periferico, spice_de

from pcbsim import board, cobre, nomes

MASSAS = ["GND", "/GND", "/saidas/PGND", "PGND", "SGND", "AGND", "DGND", "GNDA", "GNDD", "GNDPWR", "GNDREF", "GND1", "GND_TS",
          "/GND_LV", "LV_GND", "USB_GND", "VSS", "VSSA", "AVSS", "0", "0V", "0V_LV", "Earth", "Earth_Protective", "MASSA",
          "BAT-", "BATT-", "VBAT-", "-BATT", "BAT_NEG", "24V_RTN"]
NAO_MASSAS = ["GND_SENSE", "GND_SW", "GND_DET", "TS-", "TS_NEG", "VIN-", "V-", "PE", "SHIELD", "Net-(J1-GND)", "0V9",
              "unconnected-(U1-GND-Pad1)", "Ilha-1-GND", "Sem-pad-U1-1", "", None, "+3V3", "BACKGROUND"]


@pytest.mark.parametrize("net", MASSAS)
def test_massa(net):
    assert nomes.e_massa(net) and board._is_rail(net)
    assert board._supply_voltage(net) is None


@pytest.mark.parametrize("net", NAO_MASSAS)
def test_nao_e_massa(net):
    assert not nomes.e_massa(net)


@pytest.mark.parametrize("net, volts", [
    ("+3V3", 3.3), ("/+3V3A_TS", 3.3), ("+3.3V", 3.3), ("3V3_MCU", 3.3), ("/reg/3V3", 3.3), ("VDD_3V3", 3.3), ("VCC3V3", 3.3),
    ("P3V3", 3.3), ("+5V", 5.0), ("5VA", 5.0), ("VCC_5V", 5.0), ("+5V_LED", 5.0), ("+12VA", 12.0), ("/+12V_IN", 12.0),
    ("/12V_F", 12.0), ("12V+", 12.0), ("24VDC", 24.0), ("1V8", 1.8), ("VBUS", 5.0), ("USB_VBUS", 5.0), ("VUSB", 5.0),
    ("USB_5V", 5.0), ("USB_PWR", 5.0), ("USB", 5.0), ("VBAT", 3.7), ("+BATT", 3.7), ("BAT+", 3.7), ("BAT_IN", 3.7), ("BAT_12V", 12.0),
])
def test_tensao_pelo_nome(net, volts):
    assert board._supply_voltage(net) == pytest.approx(volts) and board._is_rail(net)


@pytest.mark.parametrize("net", ["VCC", "VDD", "VDDA", "VIN", "/VIN_BUCK", "V+", "+VSW", "VSYS", "VDD_SDIO", "-12V"])
def test_alimentacao_sem_tensao_no_nome(net):
    assert board._supply_voltage(net) is None and board._is_rail(net)


@pytest.mark.parametrize("net", [
    "3V3_EN", "EN_3V3", "/3V3_EN", "VBAT_SENSE", "VBAT_ADC", "VBAT_DIV", "BAT_LOW", "BAT_STAT", "VBUS_DET", "12V_PG", "5V_OK",
    "3V3_FB", "VCC_EN", "VIN_SENSE", "+5V_EN", "USB_CC1", "USB_CC2", "USB_ID", "USB_SHIELD", "USB_DP", "USB_D+", "D-", "5V_DATA",
    "SDA_3V3", "3V3_TX", "LED_5V", "12V-", "VIN-", "230VAC", "/AIR_G", "Net-(U1-3V3)", "Ilha-2-+3V3",
])
def test_sinal_com_nome_de_alimentacao(net):
    assert board._supply_voltage(net) is None and not board._is_rail(net)


def test_enable_e_medida_nao_sao_rails_sem_tensao(tmp_path):
    """O EN do regulador, a medida da bateria e o CC do USB não recebem tensão de uma fonte: são sinais."""
    amb = ambiente(
        tmp_path, J("J1", "+5V"), LDO(), ESP({4: "3V3_EN", 34: "VBAT_SENSE"}),
        R("R1", "10k", "3V3_EN", "+3V3"), R("R2", "100k", "+5V", "VBAT_SENSE"), R("R3", "100k", "VBAT_SENSE", "GND"),
        peca("J2", "USB-C", "Connector:USB_C_Receptacle", {"A5": ("CC1", "USB_CC1"), "A1": ("GND", "GND")}),
        R("R4", "5k1", "USB_CC1", "GND"))
    assert not [m for m in mensagens(amb) if "não recebe tensão" in m]
    assert not mensagens(amb, "erro")


def test_led_num_gpio_com_nome_de_alimentacao(tmp_path):
    """Um LED no GPIO que liga o regulador: a net chama-se 3V3_EN, mas é o GPIO que o comanda."""
    amb = ambiente(tmp_path, J("J1", "+3V3"), ESP({4: "3V3_EN"}), R("R1", "1k", "3V3_EN", "LED_A"), LED("D1", "LED_A", "GND"))
    p = periferico(amb, "D1")
    assert (p.gpio, p.ativo) == (4, "alto")


@pytest.mark.parametrize("massa", ["PGND", "GND_TS", "/BAT-"])
def test_massa_com_outro_nome(tmp_path, massa):
    """Com a massa chamada PGND, a fonte do conector é reconhecida e as tensões vêm do regulador, não dos nomes."""
    pecas = [J("J1", "+5V", massa), LDO(massa=massa), ESP({4: "SINAL"}, massa=massa),
             R("R1", "330", "SINAL", "LED_A"), LED("D1", "LED_A", massa)]
    amb = ambiente(tmp_path, *pecas)
    assert periferico(amb, "J1").tipo == "fonte"
    assert amb.rails["+5V"] == 5.0 and amb.rails["+3V3"] == pytest.approx(3.3) and amb.rails[massa] == 0.0
    assert periferico(amb, "D1").ativo == "alto"
    assert not any("pelos nomes" in m for m in mensagens(amb))
    ns = spice_de(amb, *pecas)
    assert ns.no(massa) == "0"  # no ngspice é a mesma massa


def test_curto_com_a_massa_de_outro_nome():
    assert cobre._net_rank("/PGND")[0] == 0 and cobre._net_rank("+3V3")[0] == 1 and cobre._net_rank("3V3_EN")[0] == 2


def _usb(net):
    """Ficha USB com o VBUS numa net sem nome (antes do díodo de proteção)."""
    return peca("J1", "USB_C", "Connector:USB_C_Receptacle", {"A4": ("VBUS", net), "A1": ("GND", "GND")})


def test_vbus_de_uma_placa_nao_passa_para_a_seguinte(tmp_path):
    """O VBUS da primeira placa é a net Net-(D1-A); na segunda placa, uma net com esse nome é outra coisa."""
    amb = ambiente(tmp_path, _usb("Net-(D1-A)"), peca("D1", "SS14", "Device:D_Schottky", {"1": ("K", "+5V"), "2": ("A", "Net-(D1-A)")}),
                   LDO(), ESP({}))
    assert periferico(amb, "J1").detalhes["tensao_v"] == 5.0 and amb.rails["+3V3"] == pytest.approx(3.3)
    assert board._supply_voltage("Net-(D1-A)") is None and not board._is_rail("Net-(D1-A)")
    outra = ambiente(tmp_path, J("J1", "+3V3"), ESP({4: "SINAL"}), R("R1", "330", "SINAL", "Net-(D1-A)"), LED("D1", "Net-(D1-A)", "GND"))
    assert "Net-(D1-A)" not in outra.rails and periferico(outra, "D1").gpio == 4


def test_duas_placas_ao_mesmo_tempo(tmp_path):
    """O Início e o projeto aberto analisam placas em fios diferentes: o VBUS de uma não aparece na outra."""
    com_usb = [_usb("Net-(D1-A)"), peca("D1", "SS14", "Device:D_Schottky", {"1": ("K", "+5V"), "2": ("A", "Net-(D1-A)")}), LDO(), ESP({})]
    sem_usb = [J("J1", "+3V3"), ESP({4: "SINAL"}), R("R1", "330", "SINAL", "Net-(D1-A)"), LED("D1", "Net-(D1-A)", "GND")]
    maus = []

    def correr(pecas, certo, k):
        d = tmp_path / str(k)
        d.mkdir()
        for _ in range(8):
            if not certo(ambiente(d, *pecas)):
                maus.append(k)

    fios = [threading.Thread(target=correr, args=(com_usb, lambda a: any(p.tipo == "fonte" for p in a.perifericos), "usb")),
            threading.Thread(target=correr, args=(sem_usb, lambda a: periferico(a, "D1").gpio == 4, "led"))]
    for f in fios:
        f.start()
    for f in fios:
        f.join()
    assert not maus
