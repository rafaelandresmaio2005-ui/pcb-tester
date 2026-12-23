"""PWM (LEDC) do ESP32 e do ESP32-S3: dos registos ao LED, ao relé, ao circuito e ao osciloscópio.

As escritas de `RASTO` são as que um firmware real do Arduino faz (analogWrite de 25 % num canal), tiradas do QEMU."""

import pytest
from placas import ESP, J, LED, NMOS, R, RELE, ambiente, modelo, peca, simulacao

from pcbsim import osciloscopio, pwm
from pcbsim.qemu import FUNC_OUT_SEL, GPIO_ENABLE_W1TS, GPIO_OUT_W1TS, GpioState, GpioTracker

RASTO = {  # analogWrite(4, 64): 8 bits, 1 kHz, canal 15 do clássico (LS7) e 7 do S3
    "esp32": [(0x190, 1), (0x178, 0x4007D08), (0x130, 0), (0x134, 0x400), (0x138, 0x40000000), (0x12C, 0x17), (0x138, 0x80000000)],
    "esp32s3": [(0xD0, 3), (0xB8, 0x9C408), (0x90, 0), (0x94, 0x400), (0x98, 0x40000000), (0x8C, 0x17), (0x98, 0xC0000000)],
}
SINAL = {"esp32": 86, "esp32s3": 80}
DUTY = {"esp32": (0x134, 0x138), "esp32s3": (0x94, 0x98)}


def _tracker(familia="esp32", por_passos=False):
    t = GpioTracker(GpioState(familia=familia), por_passos=por_passos)
    t.mudancas = []
    t.on_change = lambda s, g, n: t.mudancas.append((g, s.valor(g)))
    return t


def _ledc(tr, off, valor, t=0.0):
    base = pwm.BASE[tr.state.familia]
    assert tr.feed_ledc(f"memory_region_ops_write cpu 0 mr 0x1 addr 0x{base + off:x} value 0x{valor:x} size 4 name 'pcbsim-ledc'\n", t)


def _liga(tr, gpio=4, sinal=None, inv=False):
    s = tr.state
    tr.write(GPIO_ENABLE_W1TS, 1 << gpio)
    for off, v in RASTO[s.familia]:
        _ledc(tr, off, v)
    tr.write(FUNC_OUT_SEL[s.familia][0] + 4 * gpio, (sinal or SINAL[s.familia]) | (0x200 if inv else 0))


def _duty(tr, d, t=0.0):
    r_duty, r_conf1 = DUTY[tr.state.familia]
    _ledc(tr, r_duty, d << 4, t)
    _ledc(tr, r_conf1, 0x80000000, t)


@pytest.mark.parametrize("familia", ["esp32", "esp32s3"])
def test_analogwrite(familia):
    tr = _tracker(familia)
    _liga(tr)
    o = tr.state.onda(4)
    assert o.alto == 0.25 and o.hz == pytest.approx(1000) and tr.state.nivel(4) == "0.2500"
    assert o.texto() == "PWM 25 % a 1 kHz"
    _duty(tr, 256)  # 100 %: um nível parado
    assert tr.state.onda(4) is None and tr.state.nivel(4) == "1"
    _duty(tr, 0)
    assert tr.state.nivel(4) == "0"
    assert tr.mudancas[-3:] == [(4, o), (4, 1), (4, 0)]


def test_saida_invertida_e_pino_solto_do_canal():
    tr = _tracker()
    _liga(tr, inv=True)
    assert tr.state.onda(4).alto == 0.75
    tr.write(GPIO_OUT_W1TS, 1 << 4)
    tr.write(FUNC_OUT_SEL["esp32"][0] + 16, 256)  # ledcDetachPin: volta a seguir o GPIO_OUT
    assert tr.state.valor(4) == 1
    tr.write(FUNC_OUT_SEL["esp32"][0] + 16, 256 | 0x200)
    assert tr.state.level(4) == 0


def test_por_passos_so_conta_o_fim_do_passo():
    """O analogWrite põe o duty a 0 e volta a ligar o pino em cada chamada: não é o LED a piscar."""
    tr = _tracker(por_passos=True)
    _liga(tr)
    assert not [m for m in tr.mudancas if isinstance(m[1], pwm.Onda)]
    tr.tempo(0.001)
    antes = len(tr.mudancas)
    _liga(tr)
    tr.tempo(0.002)
    assert len(tr.mudancas) == antes and tr.state.nivel(4) == "0.2500"


def test_fade_segue_o_tempo():
    tr = _tracker(por_passos=True)
    _liga(tr)
    _ledc(tr, 0x134, 0)
    _ledc(tr, 0x138, 1 << 31 | 1 << 30 | 200 << 20 | 5 << 10 | 1)  # 200 passos de +1, um em cada 5 períodos: 1 s
    vistos = []
    for k in range(0, 1101):
        tr.tempo(k / 1000)
        vistos.append(float(tr.state.nivel(4)))
    assert vistos[500] == pytest.approx(100 / 256, abs=0.01) and vistos[-1] == pytest.approx(200 / 256, abs=1e-3)
    assert vistos == sorted(vistos)
    assert len([m for m in tr.mudancas if m[0] == 4]) < 200  # uma mudança por cada 0,5 %, não uma por passo


def test_situacoes_de_um_periodo():
    s = pwm.situacoes({1: "0.2500", 2: "0.7500", 3: "z", 4: "1"})
    assert [(w, n[1], n[2], n[3], n[4]) for w, n in s] == [(0.25, "1", "1", "z", "1"), (0.5, "0", "1", "z", "1"), (0.25, "0", "0", "z", "1")]
    assert pwm.situacoes({1: "1"}) == [(1.0, {1: "1"})]


def test_circuito_com_pwm_e_a_media(tmp_path):
    amb = ambiente(tmp_path, ESP({4: "SAIDA"}), J("J1", "+3V3"), R("R1", "330", "SAIDA", "MEIO"), LED("D1", "MEIO", "GND"))
    um, zero, quarto = (amb.dc.resolver({4: n}) for n in ("1", "0", "0.2500"))
    assert um.componentes["D1"]["i_a"] > 1e-3
    for x in (lambda s: s.componentes["D1"]["i_a"], lambda s: s.componentes["R1"]["p_w"], lambda s: s.nets["SAIDA"]):
        assert x(quarto) == pytest.approx(0.25 * x(um) + 0.75 * x(zero), abs=1e-9)
    en = amb.energia
    a, b, c = (sum(en.correntes({4: n}).values()) for n in ("1", "0", "0.2500"))
    assert a > b and c == pytest.approx(0.25 * a + 0.75 * b)


def test_led_e_rele_com_pwm(tmp_path):
    amb = ambiente(
        tmp_path, ESP({4: "SAIDA", 5: "PORTA"}), J("J1", "+3V3"), J("J2", "+5V"),
        R("R1", "330", "SAIDA", "MEIO"), LED("D1", "MEIO", "GND"),
        NMOS("Q1", "AO3400A", "BOBINA", "PORTA", "GND"), RELE("K1", "+5V", "BOBINA", "COM", "NO"),
        peca("D2", "1N4148", "Device:D", {"1": ("K", "+5V"), "2": ("A", "BOBINA")}))
    s = simulacao(amb)
    led, rele = modelo(s, "D1"), modelo(s, "K1")
    st = GpioState()
    st.enable = 1 << 4 | 1 << 5
    st.onda = lambda g: pwm.Onda(duty, 1000.0)
    duty = 0.25
    assert led.update(st) and led.ativo and led.brilho == 0.25 and "PWM 25 % a 1 kHz" in led.card()["texto"]
    assert not led.update(st)  # nada mudou
    estados = []
    for duty in (0.5, 0.8, 0.5, 0.05):  # liga a 75 % da tensão na bobina e só larga a 10 %
        rele.update(st)
        estados.append(rele.ativo)
    assert estados == [False, True, True, False]
    st.onda = lambda g: None
    assert led.update(st) and not led.ativo and led.card()["texto"] == "apagado"


def test_osciloscopio_mostra_os_flancos():
    r = osciloscopio.Registo()
    r.registar("GPIO4", 0, 0.0)
    r.registar("GPIO4", pwm.Onda(0.25, 1000.0, 0.010), 0.010)
    r.registar("GPIO4", 1, 0.050)
    f = r.forma("GPIO4", 0.0095, 0.0125)
    assert f["inicial"] == 0
    assert [(round(t, 6), v) for t, v in f["flancos"]] == [(0.010, 1), (0.01025, 0), (0.011, 1), (0.01125, 0), (0.012, 1), (0.01225, 0)]
    m = r.medir("GPIO4", 0.012, 0.045)
    assert m["frequencia_hz"] == pytest.approx(1000) and m["duty"] == pytest.approx(0.25) and m["largura_alto_s"] == pytest.approx(250e-6)
    assert r.trigger("GPIO4", "descida", antes_de=0.0301) == pytest.approx(0.02925)
    assert r.trigger("GPIO4", "subida", antes_de=0.0301) == pytest.approx(0.030)
    assert r.forma("GPIO4", 0.049, 0.06)["flancos"][-1][1] == 1
    # Uma janela grande de uma onda rápida: menos flancos desenhados, as mesmas medidas.
    r.registar("GPIO5", pwm.Onda(0.5, 20000.0), 0.0)
    assert len(r.forma("GPIO5", 0.0, 1.0)["flancos"]) <= 4100
    m = r.medir("GPIO5", 0.0, 1.0)
    assert m["frequencia_hz"] == pytest.approx(20000, rel=0.01) and m["duty"] == pytest.approx(0.5, rel=0.01)


def test_periferico_sem_modelo_avisa_uma_vez(tmp_path):
    amb = ambiente(tmp_path, ESP({4: "SAIDA"}), J("J1", "+3V3"), R("R1", "330", "SAIDA", "MEIO"), LED("D1", "MEIO", "GND"))
    s = simulacao(amb)
    eventos = []
    s.listeners.append(eventos.append)
    tr = GpioTracker(on_change=s._on_gpio)
    tr.write(GPIO_ENABLE_W1TS, 1 << 4)
    for _ in range(3):
        tr.write(FUNC_OUT_SEL["esp32"][0] + 16, 87)  # RMT
    avisos = [e.dados for e in eventos if e.tipo == "sistema" and e.dados.get("aviso")]
    assert len(avisos) == 1 and "RMT" in avisos[0]["motivo"] and "GPIO4" in avisos[0]["motivo"]


def test_reset_do_chip_solta_os_pinos():
    """Com o botão de reset, os pinos ficam em entrada e o PWM para, até o firmware os voltar a pôr."""
    tr = _tracker("esp32s3")
    _liga(tr)
    tr.write(GPIO_ENABLE_W1TS, 1 << 5)
    tr.write(GPIO_OUT_W1TS, 1 << 5)
    tr.mudancas.clear()
    tr.reiniciar()
    assert not tr.state.is_output(4) and not tr.state.is_output(5) and tr.state.onda(4) is None
    assert sorted(tr.mudancas) == [(4, 0), (5, 0)]
    tr.write(GPIO_ENABLE_W1TS, 1 << 5)
    assert tr.state.nivel(5) == "0"  # o nível antigo não volta
