"""Entradas (botões, interruptores) a chegar ao firmware pelo registo GPIO_IN."""

import os
import shutil
from pathlib import Path

import pytest

from pcbsim import kicad, qemu
from pcbsim.cli import build_environment
from pcbsim.sim import InputModel, Simulacao

EX = Path(__file__).resolve().parent.parent / "examples"
RELES = EX / "reles-4-canais" / "reles-4-canais.kicad_sch"


def _qemu_com_entradas() -> str | None:
    for c in (os.environ.get("PCBSIM_QEMU_ENTRADAS"), str(qemu.QEMU_PCBSIM_HOME / "bin" / "qemu-system-xtensa")):
        if c and Path(c).exists():
            return c
    return None


def test_botoes_da_placa_de_reles():
    """Na PCB, SW1 liga o EN à massa (reset) e SW2 liga o IO0 à massa."""
    amb, _, _ = build_environment(kicad.load(RELES, use_kicad_cli=False), RELES)
    b = {p.ref: p for p in amb.perifericos if p.tipo in ("botao", "reset")}
    assert b["SW1"].tipo == "reset" and b["SW1"].gpio == -1
    assert b["SW2"].tipo == "botao" and b["SW2"].gpio == 0 and b["SW2"].ativo == "baixo"
    assert b["SW2"].detalhes["pull"] == "interno"
    # O aviso de que o esquemático e a PCB não batem certo continua (e não duplica).
    assert sum("SW2" in a.mensagem for a in amb.avisos) == 1


class _RunnerFalso:
    def __init__(self):
        self.entradas, self.niveis, self.resets = True, [], 0
        self.tracker = qemu.GpioTracker()

    def running(self):
        return True

    def elapsed(self):
        return 0.0

    def set_inputs(self, n):
        self.niveis.append(dict(n))
        return True

    def reset(self):
        self.resets += 1

    def hold_reset(self):
        self.parado = True


def test_premir_muda_o_gpio_e_o_reset_reinicia():
    amb, _, _ = build_environment(kicad.load(RELES, use_kicad_cli=False), RELES)
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    sim.runner = _RunnerFalso()
    sim._marcar_entradas()
    sw2 = next(m for m in sim.models if m.p.ref == "SW2")
    assert isinstance(sw2, InputModel) and sw2.card()["firmware"]
    assert sim._niveis() == {0: 1}  # solto: o pull-up põe o IO0 a 1
    sim.entrada("SW2", True)
    assert sim.runner.niveis[-1] == {0: 0}
    sim.entrada("SW2", False)
    assert sim.runner.niveis[-1] == {0: 1}
    sim.entrada("SW1", True)
    assert sim.runner.resets == 0 and sim.runner.parado  # parado enquanto se carrega; arranca ao largar
    sim.entrada("SW1", False)
    assert sim.runner.resets == 1


@pytest.mark.skipif(_qemu_com_entradas() is None, reason="sem o QEMU com o patch das entradas")
def test_qemu_com_patch_le_o_nivel_no_gpio_in(tmp_path):
    flash = tmp_path / "vazia.bin"
    flash.write_bytes(b"\xff" * (4 * 1024 * 1024))
    r = qemu.QemuRunner(flash, qemu=_qemu_com_entradas())
    r.niveis_iniciais = {4: 1, 34: 1}
    r.start()
    try:
        assert r.entradas
        ler = lambda: r._qmp.cmd("human-monitor-command", **{"command-line": "xp /2wx 0x3ff4403c"})
        palavras = ler().split()
        assert palavras[1] == "0x00000010" and palavras[2] == "0x00000004"  # GPIO4 e GPIO34 (bit 2 do IN1)
        r.set_inputs({4: 0, 13: 1})
        assert ler().split()[1] == "0x00002000"
    finally:
        r.stop()


def _qemu_oficial() -> str | None:
    """O do `pcbsim instalar-qemu`, mesmo que haja também um com o patch (o find_qemu prefere esse)."""
    local = qemu.QEMU_HOME / "qemu" / "bin" / "qemu-system-xtensa"
    exe = str(local) if local.exists() else shutil.which(qemu.find_qemu() or "")
    return None if not exe or exe == _qemu_com_entradas() or qemu.tem_relogio(exe) else exe


@pytest.mark.skipif(_qemu_oficial() is None, reason="sem o QEMU oficial (sem o patch)")
@pytest.mark.parametrize("familia", ["esp32", "esp32s3"])
def test_qemu_oficial_arranca_sem_entradas(tmp_path, familia):
    """Com o QEMU oficial continua tudo a funcionar; só as entradas não chegam ao firmware."""
    exe = _qemu_oficial()
    flash = tmp_path / "vazia.bin"
    flash.write_bytes(b"\xff" * (4 * 1024 * 1024))
    r = qemu.QemuRunner(flash, qemu=exe, familia=familia)
    r.start()
    try:
        assert not r.entradas and r.set_inputs({4: 1}) is False
    finally:
        r.stop()


POT = EX / "potenciometro" / "potenciometro.pcb_sim"


def _amb_pot(alvo=POT):
    from pcbsim.cli import _build, carregar_projeto

    cfg, sch, pcb, _, usar = carregar_projeto(alvo)
    amb, _, _, _ = _build(kicad.load(sch, use_kicad_cli=False), sch, usar, cfg, pcb)
    return cfg, amb


class _RunnerAdc(_RunnerFalso):
    def __init__(self):
        super().__init__()
        self.adc, self.tensoes = True, []

    def set_adc(self, t):
        self.tensoes.append(dict(t))
        return True


def test_potenciometro_chega_ao_adc():
    _, amb = _amb_pot()
    pot = next(p for p in amb.perifericos if p.ref == "J3.1")
    assert pot.tipo == "analogico" and pot.gpio == 34
    assert not [a for a in amb.avisos if "J3.1" in a.mensagem]  # GPIO34 é do ADC1: sem avisos
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    sim.runner = _RunnerAdc()
    sim._marcar_entradas()
    m = next(m for m in sim.models if m.p.ref == "J3.1")
    assert isinstance(m, InputModel) and m.analogico and m.card()["firmware"]
    assert sim._tensoes() == {34: 1.65} and 34 not in sim._niveis()
    assert sim.entrada("J3.1", 2.5) and sim.runner.tensoes[-1] == {34: 2.5}
    assert m.card()["texto"] == "2,50 V" and m.card()["tensao_max"] == 3.3
    sim.entrada("J3.1", 9)  # acima do máximo do cursor
    assert m.tensao == 3.3
    n = len(sim.runner.tensoes)
    sim.entrada("J3.1", 3.3)  # sem mudança: não volta a mandar
    assert len(sim.runner.tensoes) == n


def test_analogico_num_pino_sem_adc(tmp_path):
    from pcbsim import projeto_sim

    d = tmp_path / "pot"
    shutil.copytree(POT.parent, d, ignore=shutil.ignore_patterns(".pcbsim"))
    cfg = projeto_sim.carregar(d / POT.name)
    for e in cfg.externos:
        if e["id"] == "J1.1":  # GPIO4: ADC2
            e.update(tipo="analogico", parametros={"tensao_v": 1.0})
    cfg.externos.append({"id": "A3", "tipo": "analogico", "conector": "J3.1", "gpio": 5, "origem": "manual"})
    projeto_sim.guardar(cfg)
    _, amb = _amb_pot(d / POT.name)
    av = lambda ref: [(a.gravidade, a.mensagem) for a in amb.avisos if a.mensagem.startswith(ref + ":")]
    assert any(g == "info" and "ADC2" in m for g, m in av("J1.1"))
    assert any(g == "erro" and "não tem ADC" in m for g, m in av("A3"))


ESTACAO = EX / "estacao" / "estacao.pcb_sim"


def test_ecra_e_sensor_no_i2c():
    from pcbsim.sim import I2cModel, ecra_texto

    _, amb = _amb_pot(ESTACAO)
    p = {x.ref: x for x in amb.perifericos}
    assert "J4.1" not in p and "J4.2" not in p  # SDA/SCL são o barramento, não sinais à parte
    for ref, tipo in (("OLED1", "ecra"), ("SHT1", "sensor")):
        d = p[ref].detalhes
        assert p[ref].tipo == tipo and not d["avaria"] and (d["sda_gpio"], d["scl_gpio"]) == (21, 22)
    assert p["OLED1"].detalhes["endereco"] == 0x3C and p["SHT1"].detalhes["temperatura_c"] == 24.5
    assert sum("não tem pull-up na placa" in a.mensagem for a in amb.avisos) == 2  # um por linha, não por módulo
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    r = _RunnerAdc()
    r.i2c, r.pedidos = True, []
    r.set_i2c = lambda tipo, **k: r.pedidos.append((tipo, k)) or True
    sim.runner = r
    sim._marcar_entradas()
    assert sim._i2c() == {"ecra": {"ativo": True, "endereco": 0x3C},
                          "sensor": {"ativo": True, "endereco": 0x44, "temperatura_c": 24.5, "humidade": 55.0}}
    sensor = next(m for m in sim.models if m.p.ref == "SHT1")
    assert isinstance(sensor, I2cModel) and sensor.card()["firmware"]
    assert sim.entrada("SHT1", {"temperatura_c": 31})
    assert r.pedidos[-1] == ("sensor", {"temperatura_c": 31.0, "humidade": 55.0})
    assert sensor.card()["texto"] == "31,0 °C · 55 %"
    ram = bytearray(1024)
    ram[0] = 0xFF
    assert ecra_texto(ram.hex(), {"ligado": 1}).splitlines()[0] == "█"
    assert ecra_texto(ram.hex(), {"ligado": 0}) == "(ecrã desligado)"


def test_ecra_num_conector_sem_i2c(tmp_path):
    from pcbsim import projeto_sim

    d = tmp_path / "e"
    shutil.copytree(ESTACAO.parent, d, ignore=shutil.ignore_patterns(".pcbsim"))
    cfg = projeto_sim.carregar(d / ESTACAO.name)
    for e in cfg.externos:
        if e["id"] == "OLED1":
            e["conector"] = "J3"  # só tem o POT e GND
    projeto_sim.guardar(cfg)
    _, amb = _amb_pot(d / ESTACAO.name)
    oled = next(x for x in amb.perifericos if x.ref == "OLED1")
    assert "SDA" in oled.detalhes["avaria"]
    assert any(a.gravidade == "erro" and a.mensagem.startswith("OLED1:") for a in amb.avisos)
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    assert sim._i2c()["ecra"] == {"ativo": False}  # o firmware não o encontra


@pytest.mark.skipif(_qemu_com_entradas() is None, reason="sem o QEMU com o patch das entradas")
def test_esp32s3_le_o_nivel_no_gpio_in(tmp_path):
    flash = tmp_path / "vazia.bin"
    flash.write_bytes(b"\xff" * (8 * 1024 * 1024))
    r = qemu.QemuRunner(flash, qemu=_qemu_com_entradas(), familia="esp32s3")
    r.niveis_iniciais = {7: 1, 47: 1}
    r.start()
    try:
        if not r.entradas:
            pytest.skip("o QEMU instalado não tem o patch do ESP32-S3 (pcbsim instalar-qemu --compilar)")
        ler = lambda: r._qmp.cmd("human-monitor-command", **{"command-line": "xp /2wx 0x6000403c"})
        palavras = ler().split()
        assert palavras[1] == "0x00000080" and palavras[2] == "0x00008000"  # GPIO7 e GPIO47 (bit 15 do IN1)
    finally:
        r.stop()


def test_efuse_do_s3_tem_a_calibracao_do_adc(tmp_path):
    """Os códigos a 850 mV que o ESP-IDF calcula a partir do eFuse (esp_efuse_rtc_calib.c)."""
    dados = qemu.efuse_s3(tmp_path / "efuse.bin").read_bytes()
    assert len(dados) == 84 * 4
    palavras = [int.from_bytes(dados[i:i + 4], "little") for i in range(0, len(dados), 4)]

    def campo(bloco, bit, n):
        base = {0: 0, 1: 6}.get(bloco, 12 + (bloco - 2) * 8)
        return sum(((palavras[base + (bit + i) // 32] >> ((bit + i) % 32)) & 1) << i for i in range(n))

    assert campo(2, 128, 2) == 1
    d = [campo(2, 201, 8), campo(2, 209, 8), campo(2, 217, 8), campo(2, 225, 8)]
    a1 = [0] * 4
    a1[3] = d[3] + 900
    a1[2] = d[2] + a1[3] + 800
    a1[1] = d[1] + a1[2] + 700
    a1[0] = d[0] + a1[1] + 800
    assert a1 == [3664, 2785, 1989, 1123]
    assert a1[3] - campo(1, 186, 6) + 15 == 1123 and a1[0] - campo(2, 233, 8) + 40 == 3664
