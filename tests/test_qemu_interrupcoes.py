"""Interrupções de GPIO e ADC no QEMU com o patch do pcbsim (lido por qtest, sem firmware)."""

import json
import socket
import subprocess
import shutil
import tempfile
import time
from pathlib import Path

import pytest

from pcbsim import qemu
from test_entradas import _qemu_com_entradas

G, S = 0x3ff44000, 0x3ff48800  # GPIO e SENS (ADC)
GPIO = "/machine/soc/gpio"

pytestmark = pytest.mark.skipif(_qemu_com_entradas() is None, reason="sem o QEMU com o patch das entradas")
em_dia = pytest.mark.skipif(bool(qemu.aviso_patch(_qemu_com_entradas())), reason="este QEMU tem outro patch (instalar-qemu --compilar)")


class _Qtest:
    def __init__(self, exe, pasta, rasto=None):
        flash = pasta / "vazia.bin"
        flash.write_bytes(b"\xff" * (4 * 1024 * 1024))
        # No macOS o tmp_path do pytest é longo demais para um socket unix (104 bytes).
        curta = Path(tempfile.mkdtemp(prefix="pcbqt", dir="/tmp"))
        self._curta = curta
        qt_sock, qmp_sock = curta / "qt.sock", curta / "qmp.sock"
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(qt_sock))
        srv.listen(1)
        srv.settimeout(20)
        self.proc = subprocess.Popen(
            [exe, "-machine", "esp32", "-accel", "qtest", "-qtest", f"unix:{qt_sock}", "-display", "none", "-nic", "none",
             "-drive", f"file={flash},if=mtd,format=raw", "-qmp", f"unix:{qmp_sock},server=on,wait=off",
             *(["-trace", "memory_region_ops_write", "-D", str(rasto)] if rasto else [])],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        c, _ = srv.accept()
        self._qt = c.makefile("rw")
        for _ in range(100):
            try:
                q = socket.socket(socket.AF_UNIX)
                q.connect(str(qmp_sock))
                break
            except OSError:
                time.sleep(0.05)
        self._qmp = q.makefile("rw")
        self._qmp.readline()
        self.qmp("qmp_capabilities")

    def _cmd(self, linha):
        self._qt.write(linha + "\n")
        self._qt.flush()
        while True:
            r = self._qt.readline().strip()
            if not r.startswith("IRQ"):
                return r

    def w(self, end, valor):
        assert self._cmd(f"writel {end:#x} {valor:#x}") == "OK"

    def r(self, end):
        return int(self._cmd(f"readl {end:#x}").split()[1], 16)

    def qmp(self, ex, **args):
        self._qmp.write(json.dumps({"execute": ex, "arguments": args} if args else {"execute": ex}) + "\n")
        self._qmp.flush()
        while True:
            r = json.loads(self._qmp.readline())
            if "event" not in r:
                assert "error" not in r, r
                return r.get("return")

    def pos(self, prop, valor):
        self.qmp("qom-set", path=GPIO, property=prop, value=valor)

    def fechar(self):
        self.proc.kill()
        self.proc.wait()
        shutil.rmtree(self._curta, ignore_errors=True)


@pytest.fixture
def qt(tmp_path):
    q = _Qtest(_qemu_com_entradas(), tmp_path)
    yield q
    q.fechar()


def test_interrupcao_flanco_descendente(qt):
    qt.w(G + 0x88 + 4 * 4, (2 << 7) | (1 << 13))  # GPIO4: flanco descendente, APP CPU
    qt.pos("pcbsim-mask", 1 << 4)
    qt.pos("pcbsim-in", 1 << 4)
    assert qt.r(G + 0x3C) & (1 << 4) and qt.r(G + 0x44) == 0  # subir não dispara
    qt.pos("pcbsim-in", 0)
    assert qt.r(G + 0x44) == 1 << 4  # GPIO_STATUS
    assert qt.r(G + 0x60) == 1 << 4 and qt.r(G + 0x68) == 0  # só a APP CPU
    qt.w(G + 0x4C, 1 << 4)  # W1TC limpa
    assert qt.r(G + 0x44) == 0


def test_interrupcao_por_nivel_volta_a_disparar(qt):
    qt.w(G + 0x88 + 34 * 4, (4 << 7) | (1 << 15))  # GPIO34: nível baixo, PRO CPU
    qt.pos("pcbsim-mask1", 1 << 2)
    qt.pos("pcbsim-in1", 0)
    assert qt.r(G + 0x50) == 1 << 2 and qt.r(G + 0x7C) == 1 << 2
    qt.w(G + 0x58, 1 << 2)
    assert qt.r(G + 0x50) == 1 << 2  # o nível continua baixo
    qt.pos("pcbsim-in1", 1 << 2)
    qt.w(G + 0x58, 1 << 2)
    assert qt.r(G + 0x50) == 0


def _ler_adc1(qt, canal):
    qt.w(S + 0x54, 1 << (19 + canal))
    qt.w(S + 0x54, (1 << (19 + canal)) | (1 << 17))
    v = qt.r(S + 0x54)
    assert v & (1 << 16)  # conversão feita
    return v & 0xFFFF


def test_adc1_com_11db_e_12_bits(qt):
    qt.pos("pcbsim-adc", "36=1650,34=3300")
    qt.w(S + 0x34, 3 | (3 << 12))  # ATTEN1: canais 0 e 6 a 11 dB
    qt.w(S + 0x00, 1 << 28)  # sem inversão
    qt.w(S + 0x2C, 3)  # 12 bits
    assert abs(_ler_adc1(qt, 0) - 1732) <= 2  # 1650/3900 * 4095
    assert abs(_ler_adc1(qt, 6) - 3465) <= 2  # GPIO34 é o canal 6
    qt.pos("pcbsim-adc", "36=0")
    assert _ler_adc1(qt, 0) == 0


def test_adc2(qt):
    qt.pos("pcbsim-adc", "4=3300")
    qt.w(S + 0x38, 3)  # ATTEN2 canal 0 (GPIO4) a 11 dB
    qt.w(S + 0x90, 1 << 29)
    qt.w(S + 0x2C, 3 << 2)  # SAR2 a 12 bits
    qt.w(S + 0x94, 1 << 19)
    qt.w(S + 0x94, (1 << 19) | (1 << 17))
    v = qt.r(S + 0x94)
    assert v & (1 << 16) and abs((v & 0xFFFF) - 3465) <= 2


@em_dia
def test_i2c_sem_nada_ligado_nao_responde(qt):
    """Só responde o que a placa tem: o QEMU da Espressif punha sempre um TMP105 no 0x48."""
    i2c, ack_err = 0x3FF53000, 1 << 10
    for endereco in (0x48, 0x3C, 0x44):
        qt.w(i2c + 0x24, 0x3FFF)  # INT_CLR
        qt.w(i2c + 0x1C, endereco << 1)
        qt.w(i2c + 0x58, 0)  # RSTART
        qt.w(i2c + 0x5C, (1 << 11) | (1 << 8) | 1)  # WRITE de 1 byte, com ACK verificado
        qt.w(i2c + 0x60, 3 << 11)  # STOP
        qt.w(i2c + 0x04, (1 << 4) | (1 << 5))  # mestre + TRANS_START
        assert qt.r(i2c + 0x20) & ack_err, hex(endereco)


@em_dia
def test_dreno_aberto_le_o_nivel_de_fora(qt):
    for pino, ler, saida, enable, prop, bit in ((4, 0x3C, 0x04, 0x20, "", 4), (33, 0x40, 0x10, 0x2C, "1", 1)):
        qt.w(G + saida, 1 << bit)
        qt.w(G + enable, 1 << bit)
        qt.pos(f"pcbsim-mask{prop}", 1 << bit)
        qt.pos(f"pcbsim-in{prop}", 0)
        assert qt.r(G + ler) == 1 << bit  # saída normal: lê-se o que o chip lá põe
        qt.w(G + 0x88 + 4 * pino, 1 << 2)  # PAD_DRIVER: a 1 solta o pino, e lá fora está a 0
        assert qt.r(G + ler) == 0
        qt.pos(f"pcbsim-in{prop}", 1 << bit)
        assert qt.r(G + ler) == 1 << bit
        qt.w(G + saida, 0)  # a 0 é o chip que manda
        assert qt.r(G + ler) == 0


@em_dia
def test_o_rasto_diz_quando_foi_cada_escrita(tmp_path):
    rasto, vistos = tmp_path / "rasto.txt", []
    q = _Qtest(_qemu_com_entradas(), tmp_path, rasto)
    try:
        q._cmd("clock_set 1000000")
        q.w(G + 0x20, 1 << 4)
        q._cmd("clock_step 250500")
        q.w(G + 0x04, 1 << 4)
        q.r(G + 0x04)
    finally:
        q.fechar()
    t = qemu.GpioTracker(por_passos=True)
    t.on_change = lambda st, g, n: vistos.append((g, n, t.hora()))
    for linha in rasto.read_text().splitlines():
        t.feed_line(linha)
    assert vistos == [(4, 0, 1e-3), (4, 1, 1.2505e-3)]
