"""Osciloscópio lógico (osciloscopio.py): flancos, trigger, medições, UART e o pedido da janela."""

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from test_entradas import EX, _amb_pot, _RunnerFalso

from pcbsim import osciloscopio
from pcbsim.server import serve
from pcbsim.sim import Simulacao


def _pwm(reg, nome, periodo, alto, n, t0=0.0):
    for k in range(n):
        reg.registar(nome, 1, t0 + k * periodo)
        reg.registar(nome, 0, t0 + k * periodo + alto)


def test_medicoes_de_um_pwm():
    reg = osciloscopio.Registo()
    _pwm(reg, "GPIO2", 0.02, 0.005, 50)
    m = reg.medir("GPIO2", 0.1, 0.5)
    assert m["frequencia_hz"] == pytest.approx(50) and m["periodo_s"] == pytest.approx(0.02)
    assert m["duty"] == pytest.approx(0.25) and m["largura_alto_s"] == pytest.approx(0.005)
    assert m["largura_baixo_s"] == pytest.approx(0.015)
    f = reg.forma("GPIO2", 0.101, 0.13)
    assert f["inicial"] == 1 and [v for _, v in f["flancos"]] == [0, 1, 0]


def test_trigger_e_nivel_repetido():
    reg = osciloscopio.Registo()
    reg.registar("GPIO4", 0, 0.0)
    reg.registar("GPIO4", 0, 0.1)  # o mesmo nível não é flanco
    reg.registar("GPIO4", 1, 0.2)
    reg.registar("GPIO4", 0, 0.3)
    reg.registar("GPIO4", None, 0.4)  # passa a entrada (alta impedância)
    assert len(reg.canal("GPIO4").t) == 4
    assert reg.trigger("GPIO4", "subida") == 0.2
    assert reg.trigger("GPIO4", "descida") == 0.3
    assert reg.trigger("GPIO4", "subida", antes_de=0.15) is None
    assert reg.canal("GPIO4").nivel_em(0.45) is None


def test_uart_sintetizada():
    reg = osciloscopio.Registo(baud=9600)
    reg.uart(b"U", 1.0)  # 0x55: 0 1 0 1 0 1 0 1 0 1 (start, LSB primeiro, stop)
    c = reg.canal(osciloscopio.UART)
    assert c.inicial == 1 and list(c.v) == [0, 1, 0, 1, 0, 1, 0, 1, 0, 1]
    assert c.t[0] == pytest.approx(1.0 - 10 / 9600)
    f = reg.forma(osciloscopio.UART, 0.99, 1.0)
    assert f["bytes"][0][2] == 0x55
    assert reg.medir(osciloscopio.UART, 0.99, 1.0)["frequencia_hz"] == pytest.approx(4800, rel=0.01)


def test_simulacao_regista_e_a_janela_le():
    _, amb = _amb_pot(EX / "blink" / "blink.pcb_sim")
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    sim.runner = _RunnerFalso()
    agora = [0.0]
    sim.tempo = lambda: agora[0]
    st = sim.runner.tracker.state
    st.enable |= 1 << 2
    for k in range(20):  # o firmware pisca o GPIO2 a cada 0,5 s
        agora[0] = k * 0.5
        st.out ^= 1 << 2
        sim._on_gpio(st, 2, st.level(2))
    sim._on_serial("ola")
    httpd = serve(sim, port=0)
    try:
        corpo = {"canais": ["GPIO2", "uart"], "janela_s": 4.0, "trigger": {"canal": "GPIO2", "flanco": "subida"}}
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/osciloscopio", json.dumps(corpo).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            d = json.loads(r.read())
    finally:
        httpd.shutdown()
    assert d["disparo"] is not None and d["t1"] - d["t0"] == pytest.approx(4.0)
    assert d["canais"]["GPIO2"]["medidas"]["frequencia_hz"] == pytest.approx(1.0)
    assert d["canais"]["GPIO2"]["medidas"]["duty"] == pytest.approx(0.5)
    ids = [x["id"] for x in d["disponiveis"]]
    assert {"id": "GPIO2", "net": "LED_STATUS"} in d["disponiveis"] and "uart" in ids
    # Depois dos digitais, as nets para os canais analógicos (co-simulação com o ngspice).
    assert ids.index("uart") < ids.index("V:LED_STATUS")


def test_ponta_num_pad_como_no_multimetro():
    """A ponta do osciloscópio escolhe-se como a do multímetro: REF.pino de um pad."""
    _, amb = _amb_pot(EX / "blink" / "blink.pcb_sim")
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    sim.runner = _RunnerFalso()
    # Pad numa net de um GPIO: lógico (o GPIO2) e analógico na mesma net; começa no lógico.
    p = osciloscopio.ponta(sim, "R1.1")
    assert p["net"] == "LED_STATUS" and p["canais"]["logico"] == "GPIO2" and p["canais"]["uart"] is None
    assert p["canais"]["analogico"] == "V:LED_STATUS" and p["padrao"] == "GPIO2"
    # Do outro lado da resistência já não há GPIO: só o analógico.
    p = osciloscopio.ponta(sim, "R1.2")
    assert p["canais"]["logico"] is None and p["padrao"] == "V:Net-(D1-A)"
    # No pino do TX da UART0 (GPIO1 no ESP32), a UART descodificada.
    p = osciloscopio.ponta(sim, "U1.35")
    assert p["canais"]["logico"] == "GPIO1" and p["padrao"] == "uart"
    # A massa do MCU é a referência; a do LED, ao fundo da pista, já não está à mesma tensão.
    with pytest.raises(osciloscopio.ErroPonta, match="massa"):
        osciloscopio.ponta(sim, "U1.1")
    assert osciloscopio.ponta(sim, "D1.1")["canais"]["analogico"] == "V:GND@D1.1"
    with pytest.raises(osciloscopio.ErroPonta, match="Não encontro"):
        osciloscopio.ponta(sim, "X9.1")
    httpd = serve(sim, port=0)
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}/osciloscopio/ponta"
        req = urllib.request.Request(url, json.dumps({"ponta": "R1.1"}).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            assert json.loads(r.read())["canais"]["logico"] == "GPIO2"
        req = urllib.request.Request(url, json.dumps({"ponta": "U1.1"}).encode(), {"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 400 and "massa" in json.loads(e.value.read())["erro"]
    finally:
        httpd.shutdown()
