"""A placa inteira no ngspice a par do firmware: pinos, pull-ups, PWM, EN, quedas de tensão, reguladores e tração."""

import math
import threading
from pathlib import Path

import pytest
from placas import ESP, LDO, LED, NMOS, SW, J, R, ambiente, netlist, peca, spice_de

from pcbsim import biblioteca, netlist_spice, precarga, projeto_sim, qemu, spice
from pcbsim.netlist_spice import NetlistSpice
from pcbsim.pwm import Onda
from pcbsim.sim import Simulacao

sem_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")

GPIO_OUT, GPIO_ENABLE = 0x04, 0x20


def C(ref, valor, a, b="GND"):
    return peca(ref, valor, "Device:C", {"1": ("", a), "2": ("", b)})


def placa(*pecas, io=None):
    """ESP32 com LDO a partir de 5 V e o EN com 10 kΩ e 1 µF."""
    return (J("J1", "+5V"), LDO(), ESP(io or {}), R("R1", "10k", "+3V3", "EN"), C("C1", "1uF", "EN"), *pecas)


class Firmware:
    """Faz de QEMU: o relógio anda por passos e o `programa(t, runner)` escreve nos pinos."""

    def __init__(self, programa=None, fim=0.05, passo=0.001):
        self.passos, self.passo_s, self.icount = True, passo, False
        self.t_virtual, self.n, self.fim, self.programa = 0.0, 0, fim, programa
        self.entradas, self.adc, self.can, self.i2c = True, True, False, False
        self.em_reset, self.resets, self.paragens = False, 0, []
        self.lidos, self.mv = [], []
        self.tracker = qemu.GpioTracker()
        self.familia = "esp32"
        self.niveis_iniciais, self.tensoes_iniciais, self.vivo = {}, {}, True

    def start(self):
        pass

    def stop(self):
        self.vivo = False

    def running(self):
        return self.vivo and self.t_virtual < self.fim - 1e-9

    def avancar(self):
        self.n += 1
        self.t_virtual = round(self.n * self.passo_s, 9)
        if self.programa:
            self.programa(self.t_virtual, self)
        return True

    def saida(self, gpio, nivel):
        t = self.tracker
        t.write(GPIO_ENABLE, t.state.enable | 1 << gpio)
        t.write(GPIO_OUT, t.state.out | 1 << gpio if nivel else t.state.out & ~(1 << gpio))

    def set_inputs(self, n):
        self.lidos.append((self.t_virtual, dict(n)))
        return True

    def set_adc(self, n):
        self.mv.append((self.t_virtual, dict(n)))
        return True

    def hold_reset(self):
        self.em_reset = True
        self.paragens.append(self.t_virtual)
        self.tracker.write(GPIO_ENABLE, 0)

    def reset(self):
        self.em_reset = False
        self.resets += 1


def correr(amb, programa=None, fim=0.05, agenda=(), eventos=None, **k):
    r = Firmware(programa, fim)
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true", passo_s=r.passo_s, **k)
    sim.runner = r
    r.tracker.on_change = sim._on_gpio
    if eventos is not None:
        sim.listeners.append(lambda e: eventos.append((e.t, e.dados)))
    for a in agenda:
        sim.agendar(*a)
    sim._tempo_spice = sim._quer_tempo()
    assert sim._tempo_spice and sim._iniciar_tempo(0.0), sim._tempo_erro
    sim._iniciada = True
    sim._ciclo_thread = threading.current_thread()
    try:
        sim._ciclo()
        assert sim._tempo_spice and not sim.erro, sim._tempo_erro
    finally:
        sim._parar_cosim()
    return sim, r


# --- os pinos ----------------------------------------------------------------------------


@sem_ngspice
def test_pull_interno_e_nivel_que_segue_a_alimentacao(tmp_path):
    from pcbsim.cosim import CoSim

    amb = ambiente(tmp_path, *placa(R("R2", "45k", "/A", "GND"), R("R3", "10k", "/B", "GND"), io={4: "/A", 5: "/B"}))
    ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails, externo=True)
    cs = CoSim(ns, ["/A", "/B", "+3V3"])
    try:
        cs.pino(4, "z", pull=1)
        cs.pino(5, "1", 3.3)
        cs.iniciar()
        assert cs.avancar(0.005)
        vdd = cs.tensao("+3V3")
        assert vdd == pytest.approx(3.3, abs=0.05)
        assert cs.tensao("/A") == pytest.approx(vdd / 2, rel=0.01)  # 45 kΩ de dentro contra 45 kΩ à massa
        assert cs.tensao("/B") == pytest.approx(vdd * 10000 / 10025, rel=0.01)
        cs.pino(4, "z", pull=-1)
        assert cs.avancar(0.006) and abs(cs.tensao("/A")) < 1e-3
    finally:
        cs.parar()


@sem_ngspice
@pytest.mark.parametrize("ponte", [True, False])
def test_pwm_entra_com_os_flancos(ponte):
    from pcbsim.cosim import CoSim

    texto = """* RC com PWM
VGPIO2 gpio2 0 DC 0 EXTERNAL
BGPIO2 a 0 I=(V(gpio2) > -5000) ? (V(a)-V(gpio2))/25 : V(a)/1e+09
R1 a c 975
C1 c 0 1u
"""
    cs = CoSim(NetlistSpice(texto=texto, nos={"/A": "a", "/C": "c"}, gpios={2: "VGPIO2"}), ["/A", "/C"], usar_ponte=ponte)
    try:
        cs.pino(2, "0.25", 3.3, Onda(0.25, 1000.0, 0.0))
        cs.iniciar()
        for k in range(1, 13):
            assert cs.avancar(k * 1e-3)
        am = cs.ler_amostras()
    finally:
        cs.parar()
    a = [(t, v) for t, v in am["/A"] if 0.010 < t < 0.011]
    c = [v for t, v in am["/C"] if t >= 0.010]
    assert max(v for _, v in a) > 3.2 and min(v for _, v in a) < 0.1
    sobe_ate = max(t for t, v in a if v > 2.9)
    assert sobe_ate == pytest.approx(0.01025, abs=1.5e-5)
    # RC de 1 ms com 1 kHz a 25 %: ondulação entre V·(e^-0,75 - e^-1)/(1 - e^-1) e V·(1 - e^-0,25)/(1 - e^-1)
    k = 3.3 / (1 - math.exp(-1))
    assert min(c) == pytest.approx(k * (math.exp(-0.75) - math.exp(-1)), abs=0.03)
    assert max(c) == pytest.approx(k * (1 - math.exp(-0.25)), abs=0.03)


def _pulsos(ponte):
    """Dois pinos a carregar o mesmo RC, com flancos a meio dos passos de 1 ms."""
    from pcbsim.cosim import CoSim

    pino = lambda g, no: f"VGPIO{g} gpio{g} 0 DC 0 EXTERNAL\nBGPIO{g} {no} 0 I=(V(gpio{g}) > -5000) ? (V({no})-V(gpio{g}))/25 : V({no})/1e+09\n"  # noqa: E731
    texto = f"* RC\n{pino(2, 'a')}{pino(4, 'b')}R1 a c 975\nC1 c 0 1u\nR2 b 0 1k\n"
    cs = CoSim(NetlistSpice(texto=texto, nos={"/A": "a", "/B": "b", "/C": "c"}, gpios={2: "VGPIO2", 4: "VGPIO4"}), ["/A", "/B", "/C"], usar_ponte=ponte)
    am = {}
    try:
        cs.pino(2, "0")
        cs.pino(4, "z")
        cs.iniciar()
        for k in range(1, 6):
            t0 = (k - 1) * 1e-3
            if k == 3:  # um impulso de 100 µs no GPIO2; o GPIO4 vai a 1 a meio dele e fica
                cs.pino(2, "0", flancos=[(t0 + 3e-4, "1"), (t0 + 4e-4, "0")])
                cs.pino(4, "1", flancos=[(t0 + 3.5e-4, "1")])
            else:
                cs.pino(2, "0")
                cs.pino(4, "1" if k > 3 else "z")
            assert cs.avancar(k * 1e-3)
            for net, pts in cs.ler_amostras().items():
                am.setdefault(net, []).extend(pts)
    finally:
        cs.parar()
    return am


@sem_ngspice
def test_flancos_a_meio_do_passo():
    """Um impulso de 100 µs dentro de um passo de 1 ms chega ao circuito com os flancos no sítio, e o RC carrega o que devia."""
    from pcbsim.spice import Ngspice

    am = _pulsos(Ngspice.carregar().ponte is not None)
    a = [t for t, v in am["/A"] if v > 1.65]
    assert min(a) == pytest.approx(2.3e-3, abs=3e-6) and max(a) == pytest.approx(2.4e-3, abs=1e-9)
    assert min(t for t, v in am["/B"] if v > 1.65) == pytest.approx(2.35e-3, abs=3e-6)
    c = 3.3 * (1 - math.exp(-0.1))  # 100 µs num RC de 1 ms
    assert max(v for _, v in am["/C"]) == pytest.approx(c, rel=0.01)
    for t, v in am["/C"]:  # e descarrega como na fórmula, sem o ressalto da derivada de antes do flanco
        if 2.4e-3 <= t <= 2.5e-3:
            assert v == pytest.approx(c * math.exp(-(t - 2.4e-3) / 1e-3), abs=1e-4)
        elif t > 2.5e-3:
            assert v == pytest.approx(c * math.exp(-(t - 2.4e-3) / 1e-3), abs=0.01 * c)
    assert len(am["/C"]) < 100
    assert _pulsos(False) == am  # sem a ponte em C: os mesmos pontos


def test_pull_do_s3_pelo_rasto_do_io_mux():
    t = qemu.GpioTracker(state=qemu.GpioState(familia="esp32s3"))
    linha = "memory_region_ops_write cpu 0 mr 0x7b addr 0x{:x} value 0x{:x} size 4 name 'esp32s3.iomem'"
    assert t.feed_iomux(linha.format(0x60009004 + 4 * 7, 0x1100)) and t.state.pull == {7: 1}
    assert t.feed_iomux(linha.format(0x60009004 + 4 * 7, 0x1080)) and t.state.pull == {7: -1}
    assert t.feed_iomux(linha.format(0x60009004 + 4 * 7, 0x1000)) and t.state.pull == {7: 0}
    assert not t.feed_iomux(linha.format(0x60009000, 0x100))
    t.state.pull[3] = 1
    t.reiniciar()
    assert not t.state.pull


# --- o firmware e o circuito -------------------------------------------------------------


@sem_ngspice
def test_firmware_e_circuito_no_mesmo_tempo(tmp_path):
    """GPIO4 carrega um RC que o GPIO34 lê: o firmware vê o 1 quando a tensão passa 0,75·VDD, e o LED acende."""
    amb = ambiente(tmp_path, *placa(R("R2", "10k", "/A", "/B"), C("C2", "1uF", "/B"), R("R3", "330", "/A", "/L"),
                                    LED("D1", "/L", "GND"), io={4: "/A", 34: "/B"}))
    ev = []
    sim, r = correr(amb, lambda t, fw: fw.saida(4, t >= 0.01), 0.05, eventos=ev)
    um = next(t for t, n in r.lidos if n.get(34) == 1)
    assert um == pytest.approx(0.010 + 10e3 * 1e-6 * math.log(4), abs=0.002)
    assert next(t for t, d in ev if d.get("ref") == "D1" and "aceso" in str(d.get("texto"))) == pytest.approx(0.011, abs=0.0015)


@sem_ngspice
def test_arranque_espera_pelo_en_e_o_botao_de_reset_tambem(tmp_path):
    amb = ambiente(tmp_path, *placa(SW("SW1", "EN", "GND", "SW_Push", "Switch:SW_Push")))
    carga = 10e3 * 1e-6 * math.log(4)  # de 0 a 0,75·VDD
    sim, r = correr(amb, None, 0.05, agenda=[(0.010, "SW1", True), (0.015, "SW1", False)])
    assert -sim._cosim_t0 == pytest.approx(carga, abs=0.002)
    assert r.resets == 1 and r.paragens[0] == pytest.approx(0.0105, abs=0.0015)
    assert sim._t_extra == pytest.approx(0.005 + carga, abs=0.002)


@sem_ngspice
def test_queda_de_tensao_no_ngspice_para_o_mcu(tmp_path):
    """Uma carga que o firmware liga e puxa os 3,3 V abaixo do mínimo do MCU: brownout dentro do passo."""
    amb = ambiente(tmp_path, *placa(NMOS("Q1", "AO3400A", "/D", "/G", "GND"), R("R4", "0.5", "+3V3", "/D"), R("R5", "10k", "/G", "GND"),
                                    io={4: "/G"}))
    ev = []
    r = Firmware(None, 0.02)
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true", passo_s=0.001)
    sim.runner = r
    sim.listeners.append(lambda e: ev.append(e.dados))
    from types import SimpleNamespace

    cs = SimpleNamespace(ultimo={"+3V3": 3.32}, ns=SimpleNamespace(mcu_net="+3V3"))
    sim._ver_queda(cs, [(0.0, 3.32), (0.0005, 2.4), (0.001, 3.32)])
    assert sim._brownout and r.em_reset and "2,40 V" in next(d["motivo"] for d in ev if d.get("estado") == "brownout")


# --- as peças ----------------------------------------------------------------------------


def _op(amb, pecas, **k):
    ns = spice_de(amb, *pecas, **k)
    assert not ns.omitidos, ns.omitidos
    r = spice.Ngspice.carregar().correr(ns.texto, "op")
    return ns, lambda net: r[ns.no(net).lower()][0]


@sem_ngspice
def test_tvs_so_conduz_acima_da_rutura(tmp_path):
    pecas = (J("J1", "+40V"), R("R1", "100", "+40V", "/X"), peca("D1", "SMAJ18A", "Device:D_TVS", {"1": ("A1", "/X"), "2": ("A2", "GND")}))
    amb = ambiente(tmp_path, *pecas)
    _, v = _op(amb, pecas)
    assert v("/X") == pytest.approx(21.05 + 0.59 * 0.19, abs=0.3)  # VBR + r_din · I
    pecas = (J("J1", "+12V"), R("R1", "100", "+12V", "/X"), pecas[2])
    _, v = _op(ambiente(tmp_path, *pecas), pecas)
    assert v("/X") == pytest.approx(12.0, abs=0.01)


def test_fichas_com_modelo_novo():
    bib = biblioteca.Biblioteca.carregar()
    assert not bib.erros
    for valor in ("SMAJ33A", "NUP2105L", "USBLC6-2SC6", "TCAN334", "AMC131M03DFMR", "SiT8924", "74LVC1G17"):
        f = bib.identificar(peca("U9", valor, "x:y", {"1": ("", "A")}))
        assert f is not None and f.peca.id != "AMC131M02", valor


# --- o sistema de tração -----------------------------------------------------------------


def _placa_tracao():
    con = lambda ref, net: peca(ref, "HV", "Connector:Conn_01x01", {"1": ("", net)})  # noqa: E731
    return netlist(con("J5", "/TS_POS"), con("J6", "/TS_NEG"), con("J7", "/PRE_IN"), con("J8", "/HV_OUT"), con("J9", "/SDC"), con("J2", "/LS"),
                   R("R43", "2k", "/PRE_IN", "/HV_OUT"), R("R9", "1Meg", "/TS_NEG", "GND"))


def test_tracao_so_entra_com_o_negativo_conhecido():
    nl = _placa_tracao()
    det = {"acumulador": "J5.1", "entrada_pre": "J7.1", "veiculo": "J8.1", "sdc": "J9.1", "saida_pre": "J2.1"}
    s = precarga.sistema_de(det)
    assert precarga.no_circuito(det, s, nl, []) is None
    c = precarga.no_circuito({**det, "acumulador_menos": "J6.1"}, s, nl, [])
    assert (c["mais"], c["menos"], c["veiculo"], c["entrada"]) == ("/TS_POS", "/TS_NEG", "/HV_OUT", "/PRE_IN")
    assert c["bobinas"]["pre"][:2] == ("/SDC", "/LS")
    assert precarga.no_circuito(det, s, nl, [{"net": "/TS_POS", "ref": "/TS_NEG"}])["menos"] == "/TS_NEG"


@sem_ngspice
def test_pre_carga_pela_resistencia_da_placa(tmp_path):
    from pcbsim.cosim import CoSim

    nl = _placa_tracao()
    det = {"acumulador": "J5.1", "acumulador_menos": "J6.1", "entrada_pre": "J7.1", "veiculo": "J8.1", "sdc": "J9.1", "saida_pre": "J2.1",
           "acumulador_v": 400, "c_uf": 200}
    s = precarga.sistema_de(det)
    amb = ambiente(tmp_path, *nl.components.values())
    ns = netlist_spice.gerar(nl, amb.bib, amb, {}, externo=True, tracao=precarga.no_circuito(det, s, nl, []))
    cs = CoSim(ns, ["/HV_OUT", "/TS_NEG"], uic=True)
    t = ns.tracao
    try:
        cs.fonte(t["acumulador"], 400.0)
        for nome, ligado in {"pre": 1, "air_menos": 1, "air_mais": 0, "descarga": 0}.items():
            cs.fonte(t["contactos"][nome], ligado)
        cs.iniciar()
        for k in range(1, 41):
            assert cs.avancar(k * 0.01)
        v = cs.tensao("/HV_OUT") - cs.tensao("/TS_NEG")
    finally:
        cs.parar()
    assert v == pytest.approx(400 * (1 - math.exp(-1)), rel=0.01)  # τ = 2 kΩ · 200 µF = 0,4 s


# --- as entradas de fora -----------------------------------------------------------------


def test_entrada_com_divisor_para_a_tensao_da_placa(tmp_path):
    pecas = (J("J1", "+12V"), LDO(entrada="+12V"), ESP({17: "/IN"}), R("R1", "10k", "+3V3", "EN"),
             peca("J3", "Aux", "Connector:Conn_01x02", {"1": ("", "/AUX"), "2": ("", "GND")}),
             R("R2", "27k", "/AUX", "/IN"), R("R3", "10k", "/IN", "GND"))
    cfg = lambda **par: projeto_sim.de_dict({"externo": [
        {"id": "J1", "tipo": "fonte", "conector": "J1.1", "ligado": True, "parametros": {"tensao_v": 12.0}},
        {"id": "AUX", "tipo": "entrada", "conector": "J3.1", "ligado": True, "parametros": par}]})  # noqa: E731
    amb = ambiente(tmp_path, *pecas, cfg=cfg(nivel=0))
    p = next(p for p in amb.perifericos if p.ref == "AUX")
    assert p.detalhes["tensao_v"] == 12.0 and p.detalhes["tensao_suposta"]
    assert any("12 V" in a.mensagem and "tensao_v" in a.mensagem for a in amb.avisos)
    amb = ambiente(tmp_path, *pecas, cfg=cfg(nivel=0, tensao_v=24.0))
    p = next(p for p in amb.perifericos if p.ref == "AUX")
    assert p.detalhes["tensao_v"] == 24.0 and "tensao_suposta" not in p.detalhes


@sem_ngspice
@pytest.mark.parametrize("ponte", [True, False])
def test_duas_sondas_no_mesmo_no(ponte):
    """O osciloscópio e a simulação a lerem o mesmo nó: as amostras vão para os dois."""
    from pcbsim.cosim import CoSim

    cs = CoSim(NetlistSpice(texto="* t\nV1 a 0 DC 2\nR1 a 0 1k\n", nos={"/A": "a"}), ["/A"], usar_ponte=ponte)
    try:
        cs.sondar_no("bobina:K1:a", "a")
        cs.iniciar()
        assert cs.avancar(0.001)
        am = cs.ler_amostras()
        assert am["/A"] and am["/A"] == am["bobina:K1:a"] and cs.ultimo["/A"] == cs.ultimo["bobina:K1:a"] == pytest.approx(2.0)
        cs.sondar_no("outra", "a")
        assert cs.avancar(0.002) and cs.ler_amostras()["outra"] and cs.ultimo["outra"] == pytest.approx(2.0)
    finally:
        cs.parar()


# --- a hora das escritas (o rasto do QEMU do pcbsim) ----------------------------------------


def _escrita(t, reg, valor, bloco="esp32.gpio", base=0x3FF44000):
    return f"memory_region_ops_write t {round(t * 1e9)} cpu 0 mr 0x1 addr {base + reg:#x} value {valor:#x} size 4 name '{bloco}'\n"


def test_o_rasto_traz_a_hora_de_cada_escrita():
    vistos = []
    t = qemu.GpioTracker(por_passos=True)
    t.on_change = lambda st, g, n: vistos.append((g, st.nivel(g), t.hora()))
    assert t.feed_line(_escrita(1.25e-3, GPIO_ENABLE, 1 << 4)) and t.feed_line(_escrita(1.375e-3, GPIO_OUT, 1 << 4))
    assert t.feed_line(_escrita(0, GPIO_OUT, 0).replace(" t 0", ""))  # um QEMU que não a diz
    t.write(GPIO_ENABLE, 0)  # um reset não é uma escrita do firmware
    assert vistos == [(4, "0", 1.25e-3), (4, "1", 1.375e-3), (4, "0", None), (4, "z", None)]
    assert t.hora() is None
    t.por_passos = False  # em tempo real o relógio da simulação não é o do QEMU
    t.feed_line(_escrita(5e-3, GPIO_ENABLE, 1 << 4))
    assert vistos[-1] == (4, "0", None)


@pytest.mark.parametrize("familia,base", [("esp32", 0x88), ("esp32s3", 0x74)])
def test_dreno_aberto_solta_o_pino_a_1(familia, base):
    t = qemu.GpioTracker(state=qemu.GpioState(familia=familia))
    t.write(GPIO_ENABLE, 1 << 5)
    t.write(GPIO_OUT, 1 << 5)
    assert t.state.nivel(5) == "1" and not t.state.solto(5)
    t.write(base + 4 * 5, 1 << 2)  # PAD_DRIVER
    assert t.state.nivel(5) == "z" and t.state.solto(5)
    t.write(GPIO_OUT, 0)
    assert t.state.nivel(5) == "0" and not t.state.solto(5)
    t.reiniciar()
    t.write(GPIO_ENABLE, 1 << 5)
    t.write(GPIO_OUT, 1 << 5)
    assert t.state.nivel(5) == "1"


@sem_ngspice
def test_o_flanco_do_firmware_entra_no_circuito_a_hora_certa(tmp_path):
    """Um impulso de 200 µs dentro de um passo de 1 ms: o condensador carrega e descarrega como na fórmula, o
    osciloscópio lógico tem os dois flancos e o que foi escrito já depois da paragem fica para o passo seguinte."""
    amb = ambiente(tmp_path, *placa(R("R2", "1k", "/IO4", "/RC"), C("C2", "100nF", "/RC"), io={4: "/IO4"}))
    escritas = [(10.3e-3, 1), (10.5e-3, 0), (13.0e-3 + 2e-6, 1), (13.4e-3, 0)]

    def programa(t, r):
        if r.n == 1:
            r.tracker.por_passos = True
            r.saida(4, 0)
        margem = 5e-6  # o QEMU leva uns µs a parar: a terceira escrita chega no passo que acabou aos 13 ms
        for te, n in [x for x in escritas if x[0] <= t + margem]:
            escritas.remove((te, n))
            r.tracker.feed_line(_escrita(te, GPIO_OUT, n << 4))

    r = Firmware(programa, 0.016)
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true", passo_s=r.passo_s)
    sim.runner, r.tracker.on_change = r, sim._on_gpio
    sim.pedir_analogico(["/RC", "/IO4"])
    sim._tempo_spice = sim._quer_tempo()
    assert sim._tempo_spice and sim._iniciar_tempo(0.0), sim._tempo_erro
    sim._iniciada, sim._ciclo_thread = True, threading.current_thread()
    try:
        sim._ciclo()
        assert not sim.erro and not sim._cosim_erro
    finally:
        sim._parar_cosim()
    c = sim.osc.canal("GPIO4")
    assert [(round(t * 1e3, 4), v) for t, v in zip(c.t, c.v) if t > 5e-3] == [(10.3, 1), (10.5, 0), (13.002, 1), (13.4, 0)]
    a = sim.osc.analogicos["V:RC"]
    tau = (1000 + amb.dc.drive["r"]) * 100e-9  # a resistência do pino está em série
    vdd = max(sim.osc.analogicos["V:IO4"].v)
    pico = vdd * (1 - math.exp(-0.2e-3 / tau))
    em = lambda t: min(zip(a.t, a.v), key=lambda p: abs(p[0] - t))[1]  # noqa: E731
    assert em(10.3e-3) == pytest.approx(0, abs=0.01) and em(10.5e-3) == pytest.approx(pico, rel=0.01)
    assert em(13.0e-3) == pytest.approx(0, abs=0.01)  # a escrita aos 13,002 ms não entrou mais cedo
    assert em(13.4e-3) == pytest.approx(vdd * (1 - math.exp(-0.398e-3 / tau)), rel=0.01)


@sem_ngspice
def test_um_pino_so_com_um_pull_nao_pede_pontos_ao_ngspice(tmp_path):
    """O chip select de um CI sem modelo: o flanco não mexe com mais nada, e só entra na hora com uma ponta lá."""
    amb = ambiente(tmp_path, *placa(R("R2", "10k", "/CS", "+3V3"), R("R3", "10k", "/IO5", "/RC"), C("C2", "100nF", "/RC"),
                                    R("R4", "1k", "/IO6", "/A"), LED("D1", "/A", "GND"), io={4: "/CS", 5: "/IO5", 6: "/IO6"}))
    ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails, externo=True)
    assert set(ns.gpios) >= {4, 5, 6} and ns.so_pull == {4}
    flancos = []

    class CS:
        pass

    cs = CS()
    cs.ns = ns
    cs.pino = lambda g, n, v, onda, pull, fl: flancos.append((g, n, fl))
    cs.fonte = cs.interruptor = cs.alimentacao = cs.externa = lambda *a: None
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true", passo_s=0.001)
    r = sim.runner = Firmware(None, 1)
    r.tracker.on_change, r.tracker.por_passos, sim.cosim = sim._on_gpio, True, cs
    r.t_virtual = 1e-3
    for reg, t in ((GPIO_ENABLE, 0.1e-3), (GPIO_OUT, 0.4e-3)):
        r.tracker.feed_line(_escrita(t, reg, 0b11 << 4))
    sim._cosim_entradas(cs)
    assert {g: fl for g, _, fl in flancos} == {4: [], 5: [(0.1e-3, "0"), (0.4e-3, "1")], 6: []}
    assert {g: n for g, n, _ in flancos} == {4: "1", 5: "1", 6: "z"}
    flancos.clear()
    sim._cosim_quer = {"/CS"}
    r.t_virtual = 2e-3
    r.tracker.feed_line(_escrita(1.7e-3, GPIO_OUT, 0))
    sim._cosim_entradas(cs)
    assert {g: fl for g, _, fl in flancos} == {4: [(1.7e-3, "0")], 5: [(1.7e-3, "0")], 6: []}
