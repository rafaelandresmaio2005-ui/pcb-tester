"""Osciloscópio: tramas CAN em bits, pino TX do TWAI pela matriz de GPIO e relógio de um oscilador."""

from types import SimpleNamespace

import pytest

from pcbsim import osciloscopio
from pcbsim.biblioteca import default
from pcbsim.netlist import Component, Netlist, Pin
from pcbsim.qemu import GpioState, GpioTracker
from pcbsim.sim import CanModel


def _destuff(bits):
    """Tira o bit stuffing (SOF até ao CRC) e devolve os campos."""
    out, igual, ant, k = [], 0, None, 0
    while k < len(bits) - 10:  # os 10 últimos: delimitadores, ACK e EOF (sem stuffing)
        b = bits[k]
        out.append(b)
        igual = igual + 1 if b == ant else 1
        ant = b
        k += 1
        if igual == 5:
            assert bits[k] == 1 - b, "falta um bit de stuffing"
            ant, igual = bits[k], 1
            k += 1
    return out


def test_trama_can_standard():
    bits = osciloscopio.bits_can(0x100, b"\x00")
    campos = _destuff(bits)
    # SOF, ID (11), RTR, IDE, r0, DLC (4), 1 byte, CRC (15)
    assert len(campos) == 1 + 11 + 3 + 4 + 8 + 15
    assert campos[0] == 0
    assert int("".join(map(str, campos[1:12])), 2) == 0x100
    assert int("".join(map(str, campos[15:19])), 2) == 1
    # O CRC-15 de tudo o que vem antes dele dá zero quando se junta o próprio CRC.
    assert osciloscopio._crc15(campos) == 0
    assert bits[-10:] == [1, 0, 1] + [1] * 7  # delimitador, ACK dominante, delimitador, EOF
    for k in range(len(bits) - 10 - 5):  # nunca seis bits iguais antes do fim
        assert len(set(bits[k:k + 6])) == 2


def test_trama_can_estendida_e_rtr():
    campos = _destuff(osciloscopio.bits_can(0x1ABCDEF, b"", ext=True, rtr=True))
    assert campos[12:14] == [1, 1]  # SRR e IDE
    assert osciloscopio._crc15(campos) == 0
    assert osciloscopio.rotulo_can(0x1ABCDEF, b"", True, True) == "01ABCDEF#R"
    assert osciloscopio.trama_de_texto("x1ABCDEF", "R") == (0x1ABCDEF, b"", True, True)
    assert osciloscopio.trama_de_texto("100", "0102") == (0x100, b"\x01\x02", False, False)


def test_registo_can_e_medidas():
    reg = osciloscopio.Registo()
    reg.can([(0.010, 0x100, b"\x00", False, False), (0.010, 0x200, b"\x01", False, False)], 500_000)
    f = reg.forma("can", 0.0, 0.02)
    assert f["inicial"] == 1 and f["flancos"][0] == [0.010, 0]  # SOF dominante
    (a0, b0, r0), (a1, b1, r1) = f["tramas"]
    assert r0 == "100#00" and r1 == "200#01"
    # A segunda espera pela primeira e pelo espaço entre tramas (3 bits).
    assert a1 == pytest.approx(b0 + 3 / 500_000)
    assert b0 - a0 == pytest.approx(len(osciloscopio.bits_can(0x100, b"\x00")) / 500_000)


def test_tx_do_twai_pela_matriz_fica_em_repouso_a_1():
    """O firmware liga o GPIO4 ao TWAI_TX (sinal 116 no S3): o GPIO_OUT fica a 0, mas o pino
    está em repouso a 1 (recessivo). Antes o pcbsim dava 0 e o barramento ficava dominante."""
    mudou = []
    tr = GpioTracker(state=GpioState(familia="esp32s3"), on_change=lambda s, g, n: mudou.append((g, n)))
    tr.write(0x24, 1 << 4)  # GPIO_ENABLE_W1TS
    assert tr.state.level(4) == 0
    tr.write(0x554 + 4 * 4, 116)  # GPIO_FUNC4_OUT_SEL_CFG = TWAI_TX
    assert tr.state.level(4) == 1 and tr.state.periferico(4) == "TWAI_TX"
    assert mudou[-1] == (4, 1)
    tr.write(0x554 + 4 * 4, 256)  # de volta a GPIO simples
    assert tr.state.level(4) == 0 and tr.state.periferico(4) is None
    # No ESP32 clássico os registos começam noutro sítio e o TWAI_TX é o 123.
    tc = GpioTracker(state=GpioState(familia="esp32"))
    tc.write(0x530 + 4 * 5, 123)
    assert tc.state.periferico(5) == "TWAI_TX"


def test_bitrate_pelos_registos_do_twai():
    tr = GpioTracker(state=GpioState(familia="esp32s3"))
    assert tr.bitrate_can() is None
    # TWAI_TIMING_CONFIG_500KBITS: brp 8 (registo 3), tseg1 15 (14), tseg2 4 (3)
    tr.feed_twai("memory_region_ops_write cpu 0 mr 0x0 addr 0x6002b018 value 0x3 size 4 name 'esp32.twai'")
    tr.feed_twai("memory_region_ops_write cpu 0 mr 0x0 addr 0x6002b01c value 0x3e size 4 name 'esp32.twai'")
    assert tr.bitrate_can() == pytest.approx(500_000)


def test_bitrate_com_um_campo_por_escrita():
    """O driver do IDF escreve os campos um a um e o QEMU lê 0 nestes registos (rasto real da ELP, a 500 kbit/s)."""
    tr = GpioTracker(state=GpioState(familia="esp32s3"))

    def escreve(*pares):
        for reg, v in pares:
            tr.feed_twai(f"memory_region_ops_write cpu 1 mr 0x0 addr 0x6002b0{reg} value {v:#x} size 4 name 'esp32.twai'")

    escreve(("18", 0x4), ("18", 0x4000), ("1c", 0xA), ("1c", 0x30), ("1c", 0x0))
    assert tr.bitrate_can() == pytest.approx(500_000)
    escreve(("18", 0x1), ("18", 0x8000), ("1c", 0xE), ("1c", 0x30), ("1c", 0x0))  # outra configuração: 80 MHz / (2·2·20)
    assert tr.bitrate_can() == pytest.approx(1_000_000)


def test_no_can_envia_com_a_fase_do_patch():
    m = CanModel(SimpleNamespace(detalhes={"periodicos": ["100#00@50"]}))
    m.programar(0.0)
    assert [t for t, _, _ in m.enviadas_ate(0.12)] == pytest.approx([0.0, 0.05, 0.10])
    m.p.detalhes["periodicos"] = ["100#01@50", "200#02@20"]
    m.programar(0.13)  # mudar os dados mantém a fase; o novo começa já
    t = m.enviadas_ate(0.20)
    assert (pytest.approx(0.15), "100", "01") in t and (pytest.approx(0.13), "200", "02") in t
    m.p.detalhes["desligado"] = True
    assert m.enviadas_ate(0.3) == []


def _placa():
    nl = Netlist()

    def comp(ref, valor, lib, pinos):
        nl.components[ref] = Component(ref, valor, lib, pins={n: Pin(n, nome, net) for n, (nome, net) in pinos.items()})

    comp("Y1", "8.192MHz", "Oscillator:SiT8924", {"1": ("EN", "+3V3"), "2": ("GND", "GND"), "3": ("OUT", "OSC_OUT"), "4": ("VDD", "+3V3")})
    comp("R34", "33", "Device:R", {"1": ("~", "OSC_OUT"), "2": ("~", "ADC_CLK")})
    comp("R16", "10k", "Device:R", {"1": ("~", "+3V3"), "2": ("~", "CAN_TX")})
    comp("U4", "TCAN334", "Interface_CAN_LIN:TCAN334", {"1": ("TXD", "CAN_TX"), "4": ("RXD", "CAN_RX"),
                                                        "6": ("CANL", "CAN_L"), "7": ("CANH", "CAN_H")})
    return SimpleNamespace(nl=nl)


def test_nets_do_transcetor_e_do_relogio():
    placa, bib = _placa(), default()
    barramento, tx = osciloscopio.nets_can(placa, bib)
    assert barramento == {"CAN_H", "CAN_L", "CAN_RX"} and tx == {"CAN_TX"}
    rel = osciloscopio.relogios(placa, bib)
    assert rel["OSC_OUT"] == ("Y1", pytest.approx(8.192e6))
    assert rel["ADC_CLK"] == ("Y1", pytest.approx(8.192e6))  # através dos 33 Ω
    assert "CAN_TX" not in rel  # 10 kΩ não é uma resistência em série de um relógio


def test_relogio_ativo_pela_solucao_dc():
    placa = _placa()
    sim = SimpleNamespace(ambiente=SimpleNamespace(dc=placa, bib=default()),
                          _ultima_sol=SimpleNamespace(nets={"+3V3": 3.3}))
    assert osciloscopio.relogio_ativo(sim, "Y1")
    sim._ultima_sol.nets["+3V3"] = 0.0
    assert not osciloscopio.relogio_ativo(sim, "Y1")


def test_forma_do_relogio():
    f = 8.192e6
    d = osciloscopio.forma_relogio("clk:Y1", f, True, 0.0, 10e-6)
    assert len(d["flancos"]) == pytest.approx(2 * 10e-6 * f, abs=2)
    sub = [t for t, v in d["flancos"] if v == 1]
    assert sub[1] - sub[0] == pytest.approx(1 / f)
    assert osciloscopio.forma_relogio("clk:Y1", f, True, 0.0, 0.1)["denso"]
    parado = osciloscopio.forma_relogio("clk:Y1", f, False, 0.0, 1e-6)
    assert parado["parado"] and parado["inicial"] == 0
    assert osciloscopio.medir_relogio(f, True, 0, 1e-3)["frequencia_hz"] == f
    assert osciloscopio.frequencia_hz("32.768kHz") == pytest.approx(32768)
    assert osciloscopio.frequencia_hz("8,192 MHz") == pytest.approx(8.192e6)
