"""Os bits da porta série e do CAN no ngspice, quando há uma ponta analógica por perto."""

import threading
import time
from pathlib import Path

import pytest
from placas import ESP, LDO, J, R, ambiente, peca
from test_placa_no_ngspice import Firmware

from pcbsim import osciloscopio, spice
from pcbsim.board import Periferico
from pcbsim.sim import CanModel, Simulacao

pytestmark = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")


def correr(amb, programa, pontas, fim=0.02, periodicos=None, tramas=()):
    r = Firmware(programa, fim)
    por_ler = list(tramas)
    if periodicos is not None:
        r.can = True
        r.can_recebidas = lambda: [por_ler.pop(0) for x in list(por_ler) if x[0] / 1000 <= r.t_virtual]
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true", passo_s=r.passo_s)
    sim.runner = r
    if periodicos is not None:
        m = CanModel(Periferico("can", "CAN", -1, "", "", {"periodicos": periodicos}, local="externo"))
        sim.models = [*sim.models, m]
        m.programar(0.005)
    r.tracker.on_change = sim._on_gpio
    sim._tempo_spice = sim._quer_tempo()
    assert sim._iniciar_tempo(0.0), sim._tempo_erro
    sim._cosim_quer, sim._cosim_pedido = set(pontas), time.monotonic() + 60
    r.sim, sim._iniciada, sim._ciclo_thread = sim, True, threading.current_thread()
    try:
        sim._ciclo()
        assert not sim.erro and sim._tempo_spice, sim._tempo_erro
    finally:
        sim._parar_cosim()
    return sim


def em(sim, net, t):
    c = sim.osc.analogicos[osciloscopio.canal_v(net)]
    ts, vs = list(c.t), list(c.v)
    k = next(i for i, x in enumerate(ts) if x >= t)
    return vs[k - 1] + (vs[k] - vs[k - 1]) * (t - ts[k - 1]) / (ts[k] - ts[k - 1])


def uart(tmp_path, pontas):
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({1: "/TX", 5: "/OUTRA"}), R("R1", "10k", "+3V3", "EN"),
                   R("R2", "1k", "/TX", "/SAIDA"), R("R3", "1k", "/SAIDA", "GND"), R("R4", "10k", "/OUTRA", "GND"))
    return correr(amb, lambda t, r: r.sim._on_serial("U5") if r.n == 6 else None, pontas)


def test_bytes_da_serie_chegam_ao_outro_lado_da_resistencia(tmp_path):
    sim = uart(tmp_path, {"/SAIDA"})
    bytes_ = list(sim.osc.canais[osciloscopio.UART].bytes_)
    assert bytes([b for _, _, b in bytes_]) == b"U5\n"
    bit = 1 / sim.osc.baud
    alto = 3.3 / 2
    for t0, _, b in bytes_:  # a meio de cada bit do canal lógico, a tensão é a desse bit (as horas são as mesmas)
        for k, x in enumerate([0] + [(b >> i) & 1 for i in range(8)] + [1]):
            assert em(sim, "/SAIDA", t0 + (k + 0.5) * bit) == pytest.approx(alto * x, abs=0.05), (b, k)


def test_sem_ponta_por_perto_os_bits_nao_custam_nada(tmp_path):
    sim = uart(tmp_path, {"/OUTRA"})
    assert not sim._bits and [b for *_, b in sim.osc.canais[osciloscopio.UART].bytes_] == list(b"U5\n")


def test_tramas_do_firmware_e_do_no_no_barramento_can(tmp_path):
    u4 = peca("U4", "TCAN334", "Interface_CAN_LIN:TCAN334", {
        "1": ("TXD", "CAN_TX"), "2": ("GND", "GND"), "3": ("VCC", "+3V3"), "4": ("RXD", "CAN_RX"),
        "5": ("SHDN", "GND"), "6": ("CANL", "CAN_L"), "7": ("CANH", "CAN_H"), "8": ("STB", "GND")})
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({5: "CAN_TX", 4: "CAN_RX"}), R("R1", "10k", "+3V3", "EN"), u4,
                   R("R2", "120", "CAN_H", "CAN_L"), R("R3", "120", "CAN_H", "CAN_L"), R("R4", "10k", "+3V3", "CAN_TX"))
    sim = correr(amb, None, {"CAN_H", "CAN_L", "CAN_RX", "CAN_TX"}, periodicos=["200#0F@100"], tramas=[(5, "123", "55")])
    tramas = list(sim.osc.canais[osciloscopio.CAN].tramas)
    assert len(tramas) == 2 and tramas[1][0] >= tramas[0][1]  # uma de cada vez no barramento
    bit = 1 / sim.bitrate_can()
    for (t0, _, _), quem in zip(tramas, ((0x123, b"\x55"), (0x200, b"\x0f"))):
        for k, x in enumerate(osciloscopio.bits_can(*quem)):
            t = t0 + (k + 0.6) * bit
            dif = em(sim, "CAN_H", t) - em(sim, "CAN_L", t)
            assert (dif < 0.2) if x else (dif > 1.4), (quem, k, x, dif)  # ISO 11898-2: dominante acima de 1,5 V nominais
            assert (em(sim, "CAN_RX", t) > 2.4) == bool(x)
    assert em(sim, "CAN_TX", tramas[0][0] + 0.5 * bit) < 0.3  # o SOF do firmware sai pelo TXD
    assert em(sim, "CAN_TX", tramas[1][0] + 0.5 * bit) > 3.0  # o do nó não


@pytest.mark.parametrize("terminacoes, fora", [(0, 60), (1, 120), (2, None)])
def test_o_resto_do_barramento_traz_a_terminacao_que_falta(tmp_path, terminacoes, fora):
    u4 = peca("U4", "TCAN334", "Interface_CAN_LIN:TCAN334", {
        "1": ("TXD", "CAN_TX"), "2": ("GND", "GND"), "3": ("VCC", "+3V3"), "4": ("RXD", "CAN_RX"),
        "5": ("SHDN", "GND"), "6": ("CANL", "CAN_L"), "7": ("CANH", "CAN_H"), "8": ("STB", "GND")})
    amb = ambiente(tmp_path, J("J1", "+5V"), LDO(), ESP({5: "CAN_TX", 4: "CAN_RX"}), R("R1", "10k", "+3V3", "EN"), u4,
                   *[R(f"R{2 + k}", "120", "CAN_H", "CAN_L") for k in range(terminacoes)], R("R4", "10k", "+3V3", "CAN_TX"))
    sim = correr(amb, None, {"CAN_H", "CAN_L"}, periodicos=[], tramas=[(5, "123", "55")])
    t = sim._terminacoes_can()
    assert [r for *_, r in t] == ([pytest.approx(fora, rel=0.02)] if fora else [])
    t0, bit = sim.osc.canais[osciloscopio.CAN].tramas[0][0], 1 / sim.bitrate_can()
    for k, x in enumerate(osciloscopio.bits_can(0x123, b"\x55")):  # logo no início do bit já lá está
        dif = em(sim, "CAN_H", t0 + (k + 0.3) * bit) - em(sim, "CAN_L", t0 + (k + 0.3) * bit)
        assert (dif < 0.2) if x else (1.4 < dif < 3.0), (k, x, dif)
