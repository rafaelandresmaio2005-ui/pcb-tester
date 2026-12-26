"""STM32 no Renode (renode.py): monitor, leitura dos GPIO, entradas e o MCU na placa.

Os testes com o Renode a sério só correm com PCBSIM_RENODE_ELF=<firmware.elf> (o blink do
scripts/teste-renode, PD12 a mudar a cada 250 ms) e o Renode instalado."""

import os
import socket
import threading
import time
from pathlib import Path

import pytest

from pcbsim import board, renode
from pcbsim.netlist import Component, Netlist, Pin


class _RenodeFalso:
    """Monitor do Renode a fingir: memória dos GPIO, RunFor, OnGPIO e UART."""

    def __init__(self, uarts=("usart2",)):
        self.mem: dict[int, int] = {}
        self.ongpio: list[tuple[str, int, bool]] = []
        self.cmds: list[str] = []
        self.runfor = 0
        self.uarts = uarts
        self.srv = socket.socket()
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(1)
        self.porto = self.srv.getsockname()[1]
        threading.Thread(target=self._servir, daemon=True).start()

    def _resp(self, c: str) -> str:
        self.cmds.append(c)
        p = c.split()
        if c.startswith("sysbus ReadDoubleWord"):
            return f"0x{self.mem.get(int(p[2], 16), 0):08X}"
        if c.startswith("emulation RunFor"):
            self.runfor += 1
            return ""
        if "OnGPIO" in c:
            self.ongpio.append((p[0].split(".")[1][-1], int(p[2]), p[3] == "true"))
            return ""
        if "CreateFileBackend" in c:
            nome = p[0].split(".")[1]
            return "" if nome in self.uarts else f"Could not find peripheral sysbus.{nome}"
        return ""

    def _servir(self):
        s, _ = self.srv.accept()
        s.sendall(b"Renode, version 1.17.1\n\x1b[1m(monitor) \x1b[0m")
        buf = b""
        while True:
            d = s.recv(4096)
            if not d:
                return
            buf += d
            while b"\n" in buf:
                linha, buf = buf.split(b"\n", 1)
                c = linha.decode().strip()
                if c == "quit":
                    return
                r = self._resp(c)
                s.sendall(c.encode() + b"\r\n" + (r.encode() + b"\r\n" if r else b"") + b"(machine-0) ")


class _Proc:
    def poll(self):
        return None

    def wait(self, timeout=None):
        return 0


def _runner(falso, gpios, familia="stm32f4", mudancas=None):
    r = renode.RenodeRunner("/x.elf", familia, gpios, renode=["renode"],
                            on_gpio=(lambda st, g, n: mudancas.append((g, n))) if mudancas is not None else None)
    r.proc = _Proc()
    r.mon = renode.Monitor(falso.porto)
    return r


def test_nomes_dos_pinos_e_familias():
    assert board.stm32_gpio("PA0") == 0 and board.stm32_gpio("PC13") == 45 and board.stm32_gpio("PB12/SPI2_NSS") == 28
    assert board.stm32_gpio("VDD") is None and board.stm32_gpio("PA16") is None
    assert board.nome_gpio("stm32f4", 45) == "PC13" and board.nome_gpio("esp32", 2) == "GPIO2"
    assert renode._ns(0.001) == "00:00:00.0010000" and renode._ns(3725.5) == "01:02:05.5000000"
    u = Component("U1", "STM32F407VGTx", "MCU_ST_STM32F4:STM32F407VGTx",
                  pins={"1": Pin("1", "PE2", "/A"), "2": Pin("2", "PC13", "/LED"), "3": Pin("3", "VDD", "+3V3")})
    nl = Netlist({"U1": u})
    mcu = board.find_mcu(nl)
    assert mcu.familia == "stm32f4" and mcu.gpio_por_pino == {"1": 66, "2": 45}
    dois = Netlist({"U1": Component("U1", "STM32WL55JC", "MCU_ST_STM32WL:STM32WL55JCIx")})
    assert board.find_mcu(dois) is None and "dois núcleos" in board._outro_mcu(dois)[1]
    h7 = Netlist({"U1": Component("U1", "STM32H747XIH6", "MCU_ST_STM32H7:STM32H747XIHx", pins={"1": Pin("1", "PB0", "/LD1")})})
    assert board.find_mcu(h7).familia == "stm32h745" and board.nome_familia("stm32h745") == "STM32H745/H747"
    assert board.find_mcu(Netlist({"U1": Component("U1", "STM32L476RGTx", "")})) is None


def test_saidas_pelos_registos_e_entradas_por_ongpio():
    falso = _RenodeFalso()
    mudancas = []
    r = _runner(falso, [45, 3, 5], mudancas=mudancas)  # PC13, PA3, PA5
    try:
        r.niveis_iniciais = {3: 1}
        r._configurar()
        assert r.uarts == ["usart2"]
        # O F4 leva o ADC: uma .repl gerada por cima do stm32f4.repl do Renode
        assert f"machine LoadPlatformDescription @{r._dir / 'com-adc.repl'}" in falso.cmds
        assert "sysbus.nvic Frequency 168000000" in falso.cmds
        assert ("A", 3, True) in falso.ongpio
        # O firmware põe o PC13 e o PA5 em saída (MODER = 01) e o PC13 a 1.
        falso.mem[0x40020800] = 1 << 26  # GPIOC MODER: pino 13
        falso.mem[0x40020814] = 1 << 13  # GPIOC ODR
        falso.mem[0x40020000] = (1 << 10) | (2 << 4)  # GPIOA: PA5 saída, PA2 alternativa (UART)
        falso.mem[0x4002000C] = 1 << 2  # GPIOA PUPDR: PA1 com pull-up
        assert r.avancar() and falso.runfor == 1 and r.t_virtual == pytest.approx(0.001)
        st = r.tracker.state
        assert st.is_output(45) and st.level(45) == 1 and st.is_output(5) and st.level(5) == 0 and not st.is_output(2)
        assert (45, 1) in mudancas and (5, 0) in mudancas
        assert ("A", 1, True) in falso.ongpio  # a entrada solta segue o pull-up do firmware
        mudancas.clear()
        falso.mem[0x40020814] = 0
        r.avancar()
        assert mudancas == [(45, 0)]
        r.set_inputs({3: 0, 1: 0})  # o circuito impõe-se ao pull-up
        assert ("A", 3, False) in falso.ongpio and ("A", 1, False) in falso.ongpio
        n = len(falso.ongpio)
        r.set_inputs({3: 0, 1: 0})
        assert len(falso.ongpio) == n  # sem mudanças, nada se manda
        r.hold_reset()
        assert r.em_reset and not st.is_output(45)
        r.reset()
        assert not r.em_reset and "machine Reset" in falso.cmds
    finally:
        r.stop()


def test_f1_tem_outros_registos():
    falso = _RenodeFalso(uarts=())
    r = _runner(falso, [13 + 32], familia="stm32f1")  # PC13 (Blue Pill)
    try:
        r._configurar()
        assert any("stm32f103.repl" in c for c in falso.cmds) and r.uarts == []
        base = 0x40010800 + 2 * 0x400
        falso.mem[base + 4] = 0b0010 << ((13 - 8) * 4)  # CRH: MODE = 10 (2 MHz), CNF = 00 (saída)
        falso.mem[base + 0xC] = 1 << 13
        r.avancar()
        assert r.tracker.state.is_output(45) and r.tracker.state.level(45) == 1
        falso.mem[base + 4] = 0b1010 << ((13 - 8) * 4)  # CNF1 = 1: função alternativa, não é GPIO
        r.avancar()
        assert not r.tracker.state.is_output(45)
    finally:
        r.stop()


def test_adc_do_f4(tmp_path):
    """F4: o STM32_ADC entra na plataforma e as tensões chegam aos canais do ADC1."""
    from pcbsim import qemu
    from pcbsim.sim import Simulacao

    assert renode.adc_gpio("stm32f4")[:3] == (0, 1, 2) and 17 in renode.adc_gpio("stm32f4") and 37 in renode.adc_gpio("stm32f4")
    assert qemu.adc_gpio("stm32f4") == (renode.adc_gpio("stm32f4"), ()) and qemu.adc_gpio("stm32f1") == ((), ())
    falso = _RenodeFalso()
    r = _runner(falso, [3, 33])  # PA3 (IN3) e PC1 (IN11)
    try:
        assert r.adc
        r.adc_inicial = {3: 1.65}
        r._configurar()
        repl = r._dir / "com-adc.repl"
        assert 'using "platforms/cpus/stm32f4.repl"' in repl.read_text() and "Analog.STM32_ADC @ sysbus 0x40012000" in repl.read_text()
        assert f"machine LoadPlatformDescription @{repl}" in falso.cmds
        assert "sysbus.adc1 FeedSample 2048 3 -1" in falso.cmds  # 1,65 V / 3,3 V · 4095
        n = len(falso.cmds)
        assert r.set_adc({3: 1.65, 33: 5.0, 20: 1.0})  # PB4 não tem ADC; 5 V satura em 4095
        assert falso.cmds[n:] == ["sysbus.adc1 FeedSample 4095 11 -1"]
    finally:
        r.stop()
    assert not _runner(_RenodeFalso(uarts=()), [45], familia="stm32f1").adc
    # Nomes dos pinos para a janela
    sim = type("S", (), {"ambiente": type("A", (), {"mcu": board.Mcu("U1", "stm32f4", "STM32F407", {"1": 45, "2": 3})})()})()
    assert Simulacao._nomes_gpio(sim) == {"3": "PA3", "45": "PC13"}


def test_dois_nucleos_carrega_o_m4(tmp_path):
    """H745/H747: com um cm4.elf ao lado do ELF do M7, a plataforma ganha o Cortex-M4."""
    m7, m4 = tmp_path / "cm7.elf", tmp_path / renode.ELF_M4
    m7.write_bytes(b"x")
    m4.write_bytes(b"y")
    falso = _RenodeFalso(uarts=("usart1",))
    r = renode.RenodeRunner(m7, "stm32h745", [16], renode=["renode"])  # PB0
    r.proc, r.mon = _Proc(), renode.Monitor(falso.porto)
    try:
        assert r.elf_m4 == m4
        r._configurar()
        repl = r._dir / "dois-nucleos.repl"
        texto = repl.read_text()
        assert 'using "platforms/cpus/stm32h747.repl"' in texto and 'cpuType: "cortex-m4"' in texto and "cpu: cpu2" in texto
        assert f"machine LoadPlatformDescription @{repl}" in falso.cmds
        i = falso.cmds.index(f"sysbus LoadELF @{m4} false cpu2")
        assert falso.cmds.index(f"sysbus LoadELF @{m7}") < i
        assert "cpu2 VectorTableOffset 0x8100000" in falso.cmds and "sysbus.nvic2 Frequency 240000000" in falso.cmds
        falso.mem[0x58020400] = 1  # GPIOB MODER: PB0 saída
        falso.mem[0x58020414] = 1
        r.avancar()
        assert r.tracker.state.level(16) == 1
    finally:
        r.stop()
    m4.unlink()
    so_m7 = renode.RenodeRunner(m7, "stm32h745", [16], renode=["renode"])
    assert so_m7.elf_m4 is None and so_m7.plataforma.endswith("stm32h747.repl")


def test_envs_por_nucleo(tmp_path):
    from pcbsim import firmware

    (tmp_path / "platformio.ini").write_text("[env:h745_CM7]\n[env:h745_CM4]\n")
    assert firmware.envs_por_nucleo(tmp_path) == ("h745_CM7", "h745_CM4")
    (tmp_path / "platformio.ini").write_text("[env:cm4]\n[env:principal]\n")
    assert firmware.envs_por_nucleo(tmp_path) == ("principal", "cm4")
    assert firmware.envs_por_nucleo(tmp_path, "outro") == ("outro", "cm4")
    (tmp_path / "platformio.ini").write_text("[env:nucleo_h745zi_q]\n")
    assert firmware.envs_por_nucleo(tmp_path) == ("nucleo_h745zi_q", None)


_ELF = os.environ.get("PCBSIM_RENODE_ELF")


@pytest.mark.skipif(not _ELF or renode.encontrar() is None, reason="sem PCBSIM_RENODE_ELF ou sem o Renode")
def test_blink_no_renode_a_serio():
    mud = []
    r = renode.RenodeRunner(_ELF, "stm32f4", [3 * 16 + 12], on_gpio=lambda st, g, n: mud.append((r.t_virtual, g, n)))
    r.start()
    try:
        for _ in range(1100):
            assert r.avancar()
        subidas = [t for t, g, n in mud if g == 60 and n == 1]
        assert len(subidas) >= 2 and subidas[1] - subidas[0] == pytest.approx(0.5, abs=0.01)
    finally:
        r.stop()


@pytest.mark.skipif(not _ELF or renode.encontrar() is None, reason="sem PCBSIM_RENODE_ELF ou sem o Renode")
def test_adc_do_stm32f4_no_renode_a_serio():
    """A tensão posta no PA3 sai no registo DR do ADC1, numa conversão feita pelos registos."""
    r = renode.RenodeRunner(_ELF, "stm32f4", [3])
    r.adc_inicial = {3: 1.65}
    r.start()
    try:
        def converter():
            for reg, valor in ((0x34, 3), (0x2C, 0), (0x08, 1), (0x08, 1 | 1 << 30)):  # SQR3, SQR1, ADON, SWSTART
                r.mon.cmd(f"sysbus WriteDoubleWord {0x40012000 + reg:#x} {valor:#x}")
            r.mon.cmd('emulation RunFor "0.001"')
            return renode._hex(r.mon.cmd("sysbus ReadDoubleWord 0x4001204C"))
        assert converter() == pytest.approx(2048, abs=1)
        r.set_adc({3: 3.3})
        converter()  # a amostra que já estava na fila
        assert converter() == 4095
    finally:
        r.stop()


_H745 = os.environ.get("PCBSIM_RENODE_H745")  # pasta com cm7/firmware.elf e cm4/firmware.elf (scripts/teste-renode-h745)


@pytest.mark.skipif(not _H745 or renode.encontrar() is None, reason="sem PCBSIM_RENODE_H745 ou sem o Renode")
def test_dois_nucleos_no_renode_a_serio():
    """Cada núcleo do H745 corre o seu firmware e pisca o seu LED (PB0 no M7, PE1 no M4)."""
    mud = []
    r = renode.RenodeRunner(f"{_H745}/cm7/firmware.elf", "stm32h745", [16, 4 * 16 + 1], elf_m4=f"{_H745}/cm4/firmware.elf",
                            on_gpio=lambda st, g, n: mud.append((r.t_virtual, g)))
    r.start()
    try:
        for _ in range(1100):
            assert r.avancar()
        for g in (16, 65):
            t = [x for x, gpio in mud if gpio == g and x > 0.1]
            assert len(t) >= 3 and t[1] - t[0] == pytest.approx(0.25, abs=0.01)
    finally:
        r.stop()
