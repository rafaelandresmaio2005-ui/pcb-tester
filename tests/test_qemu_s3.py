"""Testes de regressão do patch do QEMU no ESP32-S3, por qtest (registos, sem firmware).

Cobrem os modelos do pcbsim no S3: GP-SPI2 com o AMC131M03, o nó CAN no barramento
do TWAI, a porta série do USB-Serial-JTAG, o ADC (bloco SENS) e o PWM (LEDC, também o
do ESP32 clássico).
"""

import json
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from pcbsim import qemu
from test_entradas import _qemu_com_entradas

_QEMU = _qemu_com_entradas()
pytestmark = pytest.mark.skipif(
    not (_QEMU and qemu.tem_relogio(_QEMU)), reason="sem o QEMU com o patch atual do pcbsim (S3)"
)

GPIO, SENS, SPI2, TWAI, USB = 0x60004000, 0x60008800, 0x60024000, 0x6002B000, 0x60038000
AMC, CAN = "/machine/soc/pcbsim-amc", "/machine/soc/pcbsim-can"


class _QtestS3:
    def __init__(self, exe, pasta, maquina="esp32s3"):
        flash = pasta / "vazia.bin"
        flash.write_bytes(b"\xff" * (8 * 1024 * 1024))
        # No macOS o tmp_path do pytest é longo demais para um socket unix (104 bytes).
        self._curta = curta = Path(tempfile.mkdtemp(prefix="pcbs3", dir="/tmp"))
        qt_sock, qmp_sock, usb_sock = curta / "qt.sock", curta / "qmp.sock", curta / "usb.sock"
        efuse = qemu.efuse_s3(str(curta / "efuse.bin"))
        srv = socket.socket(socket.AF_UNIX)
        srv.bind(str(qt_sock))
        srv.listen(1)
        srv.settimeout(20)
        self.proc = subprocess.Popen(
            [exe, "-machine", maquina, "-accel", "qtest", "-qtest", f"unix:{qt_sock}", "-display", "none",
             "-nic", "none", "-drive", f"file={flash},if=mtd,format=raw",
             "-drive", f"file={efuse},if=none,format=raw,id=efuse",
             *(["-global", "driver=nvram.esp32s3.efuse,property=drive,value=efuse"] if maquina == "esp32s3" else []),
             "-chardev", f"socket,id=pcbsim-usb,path={usb_sock},server=on,wait=off",
             "-qmp", f"unix:{qmp_sock},server=on,wait=off"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        c, _ = srv.accept()
        self._qt = c.makefile("rw")
        self._qmp = self._liga(qmp_sock).makefile("rw")
        self._qmp.readline()
        self.qmp("qmp_capabilities")
        self.usb = self._liga(usb_sock)
        self.usb.settimeout(5)

    @staticmethod
    def _liga(caminho):
        for _ in range(100):
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(str(caminho))
                return s
            except OSError:
                time.sleep(0.05)
        raise AssertionError(f"não liguei a {caminho}")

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

    def passo(self, ns):
        assert self._cmd(f"clock_step {ns}").startswith("OK")

    def qmp(self, ex, **args):
        self._qmp.write(json.dumps({"execute": ex, "arguments": args} if args else {"execute": ex}) + "\n")
        self._qmp.flush()
        while True:
            r = json.loads(self._qmp.readline())
            if "event" not in r:
                assert "error" not in r, r
                return r.get("return")

    def pos(self, caminho, prop, valor):
        self.qmp("qom-set", path=caminho, property=prop, value=valor)

    def le(self, caminho, prop):
        return self.qmp("qom-get", path=caminho, property=prop)

    def fechar(self):
        self.proc.kill()
        self.proc.wait()
        self.usb.close()
        shutil.rmtree(self._curta, ignore_errors=True)


@pytest.fixture
def s3(tmp_path):
    q = _QtestS3(_QEMU, tmp_path)
    yield q
    q.fechar()


# --- GP-SPI2 + AMC131M03 --------------------------------------------------------------------

def _crc(dados):
    crc = 0xFFFF
    for b in dados:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def _frame(q, cmd=0x0000, dado=0x0000):
    """Uma frame de 5 palavras de 24 bits (15 bytes) pelo GP-SPI2; devolve os bytes recebidos."""
    tx = [cmd >> 8, cmd & 0xFF, 0, dado >> 8, dado & 0xFF] + [0] * 10
    for i in range(4):
        q.w(SPI2 + 0x98 + 4 * i, int.from_bytes(bytes(tx[4 * i:4 * i + 4] + [0] * (4 - len(tx[4 * i:4 * i + 4]))), "little"))
    q.w(SPI2 + 0x1C, 15 * 8 - 1)
    q.w(SPI2 + 0x00, 1 << 24)  # USR
    assert q.r(SPI2 + 0x00) & (1 << 24) == 0  # a transferência acabou
    rx = b"".join(q.r(SPI2 + 0x98 + 4 * i).to_bytes(4, "little") for i in range(4))
    return rx[:15]


def _palavra(rx, i):
    return int.from_bytes(rx[3 * i:3 * i + 3], "big")


def test_amc_desligado_responde_ff(s3):
    assert _frame(s3) == b"\xff" * 15  # sem "pcbsim-ativo" o MISO fica em pull-up


def test_amc_registos_conversao_e_crc(s3):
    s3.pos(AMC, "pcbsim-ativo", True)
    s3.pos(AMC, "pcbsim-ain0-uv", 600000)  # 0,6 V = meia escala de ±1,2 V
    s3.pos(AMC, "pcbsim-ain1-uv", -300000)
    s3.pos(AMC, "pcbsim-drdy", 5)
    assert _palavra(_frame(s3), 0) >> 8 == 0xFF20  # resposta típica logo após o reset
    _frame(s3, 0xA000)  # RREG ID
    rx = _frame(s3)
    assert _palavra(rx, 0) >> 8 == 0x2310  # ID do AMC131M03 (3 canais)
    # STATUS ainda com SEC_FAIL: o lado isolado só arranca com DCDC_EN
    _frame(s3, 0xA000 | (0x01 << 7))
    assert (_palavra(_frame(s3), 0) >> 8) & (1 << 6)
    _frame(s3, 0x6000 | (0x31 << 7), 0x0001)  # WREG DCDC_CTRL = 1
    s3.passo(300_000)  # OSR 1024 a 4,096 MHz: uma amostra a cada 250 µs
    assert s3.r(GPIO + 0x3C) >> 5 & 1 == 0  # /DRDY a 0: há amostra nova
    rx = _frame(s3)
    assert _palavra(rx, 1) == 0x400000  # 0,6 V × 2^23 / 1,2 V
    assert _palavra(rx, 2) == (-0x200000) & 0xFFFFFF
    assert _palavra(rx, 4) >> 8 == _crc(rx[:12])
    assert s3.r(GPIO + 0x3C) >> 5 & 1 == 1  # ler a frame larga o /DRDY
    assert "dcdc=1" in s3.le(AMC, "pcbsim-estado")


# --- CAN (TWAI = SJA1000 em modo PeliCAN, registos de 4 em 4 bytes) ---------------------------

def _twai(q, reg, valor=None):
    if valor is None:
        return q.r(TWAI + 4 * reg)
    q.w(TWAI + 4 * reg, valor)


def test_can_recebe_e_envia(s3):
    _twai(s3, 0x1F, 0x80)  # PeliCAN
    _twai(s3, 0x00, 0x01)  # modo de reset: filtros
    for i in range(4):
        _twai(s3, 0x10 + i, 0x00)  # código de aceitação
        _twai(s3, 0x14 + i, 0xFF)  # máscara: aceita tudo
    _twai(s3, 0x00, 0x00)  # modo normal
    s3.pos(CAN, "pcbsim-ativo", True)
    s3.pos(CAN, "pcbsim-enviar", "123#0A0B")
    assert _twai(s3, 0x02) & 1  # RBS: há uma mensagem no buffer
    assert [_twai(s3, r) for r in range(0x10, 0x15)] == [0x02, 0x24, 0x60, 0x0A, 0x0B]
    _twai(s3, 0x01, 0x04)  # RRB: liberta o buffer
    assert _twai(s3, 0x02) & 1 == 0
    # O firmware envia 0x321 com 2 bytes: chega ao nó do pcbsim
    for r, v in zip(range(0x10, 0x15), [0x02, 0x321 >> 3, (0x321 & 7) << 5, 0x55, 0xAA]):
        _twai(s3, r, v)
    _twai(s3, 0x01, 0x01)  # TR
    recebidas = s3.le(CAN, "pcbsim-recebidas")
    assert recebidas.endswith(":321#55AA"), recebidas
    assert s3.le(CAN, "pcbsim-recebidas") == ""  # ler esvazia a lista


def test_can_periodicos_seguem_o_tempo_virtual(s3):
    _twai(s3, 0x1F, 0x80)
    _twai(s3, 0x00, 0x01)
    for i in range(4):
        _twai(s3, 0x14 + i, 0xFF)
    _twai(s3, 0x00, 0x00)
    s3.pos(CAN, "pcbsim-ativo", True)
    s3.pos(CAN, "pcbsim-periodicos", "100#01@50")
    assert s3.le(CAN, "pcbsim-periodicos") == "100#01@50"
    s3.passo(1)  # a primeira sai logo
    for _ in range(4):  # 0, 50, 100 e 150 ms
        assert _twai(s3, 0x02) & 1 and _twai(s3, 0x13) == 0x01
        _twai(s3, 0x01, 0x04)
        assert _twai(s3, 0x02) & 1 == 0  # e mais nenhuma até ao próximo período
        s3.passo(50_000_000)
    with pytest.raises(AssertionError):
        s3.pos(CAN, "pcbsim-periodicos", "100#01")  # falta o período


# --- USB-Serial-JTAG (porta série) ------------------------------------------------------------

def test_usb_serie_nos_dois_sentidos(s3):
    for b in b"ola\n":
        s3.w(USB + 0x00, b)
    assert s3.r(USB + 0x04) & 0b10  # ainda há espaço na FIFO IN
    s3.w(USB + 0x04, 1)  # WR_DONE: manda ao "host"
    assert s3.usb.recv(64) == b"ola\n"
    assert s3.r(USB + 0x08) & (1 << 3)  # SERIAL_IN_EMPTY
    s3.passo(1_000_000)
    assert s3.r(USB + 0x08) & (1 << 1) and s3.r(USB + 0x24) >= 1  # SOF a cada ms
    s3.usb.sendall(b"ok")
    for _ in range(100):
        if s3.r(USB + 0x04) & 0b100:  # SERIAL_OUT_EP_DATA_AVAIL
            break
        time.sleep(0.02)
    assert bytes([s3.r(USB + 0x00), s3.r(USB + 0x00)]) == b"ok"
    assert s3.r(USB + 0x04) & 0b100 == 0


# --- ADC (bloco SENS, modo RTC) ---------------------------------------------------------------

def _adc1(q, gpio):
    ch = gpio - 1  # ADC1: GPIO1..10
    q.w(SENS + 0x14, 3 << (2 * ch))  # 12 dB: até ~3,1 V
    q.w(SENS + 0x0C, 1 << (19 + ch))  # EN_PAD, START a 0
    q.w(SENS + 0x0C, 1 << (19 + ch) | 1 << 17)  # START
    v = q.r(SENS + 0x0C)
    assert v & (1 << 16)  # DONE
    return v & 0xFFFF


def test_adc_do_s3(s3):
    gpio = "/machine/soc/gpio"
    codigos = []
    for mv in (0, 500, 1000, 2000, 2800, 3500):  # com 12 dB satura perto de 3 V
        s3.pos(gpio, "pcbsim-adc", f"4={mv}")
        codigos.append(_adc1(s3, 4))
    assert codigos[0] == 0 and codigos[-1] == 4095
    assert codigos == sorted(codigos) and len(set(codigos)) == len(codigos)
    # Com a calibração do eFuse (1123 a 850 mV) 1 V dá perto de 1123 × 1000 / 850
    assert abs(codigos[2] - 1321) < 60
    s3.w(SENS + 0x00, 1 << 28)  # DATA_INV
    s3.pos(gpio, "pcbsim-adc", "4=1000")
    assert _adc1(s3, 4) == 4095 - codigos[2]


# --- interrupções de GPIO (fonte 16 da intmatrix) ----------------------------------------------

INTMATRIX_ST = 0x600C2000 + 0x18C  # INTR_STATUS do núcleo 0: palavra 0 (fontes 0-31), 1 (32-63)
GPIO_PATH = "/machine/soc/gpio"


def test_interrupcao_de_gpio_no_s3(s3):
    s3.w(GPIO + 0x74 + 4 * 4, (2 << 7) | (1 << 13))  # GPIO4: flanco descendente, CPU
    s3.pos(GPIO_PATH, "pcbsim-mask", 1 << 4)
    s3.pos(GPIO_PATH, "pcbsim-in", 1 << 4)
    assert s3.r(GPIO + 0x44) == 0 and not s3.r(INTMATRIX_ST) & (1 << 16)
    s3.pos(GPIO_PATH, "pcbsim-in", 0)
    assert s3.r(GPIO + 0x44) == 1 << 4  # GPIO_STATUS
    assert s3.r(GPIO + 0x5C) == 1 << 4 and s3.r(GPIO + 0x60) == 0  # GPIO_PCPU_INT, sem NMI
    assert s3.r(INTMATRIX_ST) & (1 << 16)  # chega à intmatrix
    s3.w(GPIO + 0x4C, 1 << 4)  # W1TC
    assert s3.r(GPIO + 0x44) == 0 and not s3.r(INTMATRIX_ST) & (1 << 16)


def test_interrupcao_por_nivel_no_gpio40(s3):
    s3.w(GPIO + 0x74 + 4 * 40, (4 << 7) | (1 << 13))  # GPIO40: nível baixo
    s3.pos(GPIO_PATH, "pcbsim-mask1", 1 << 8)
    s3.pos(GPIO_PATH, "pcbsim-in1", 0)
    assert s3.r(GPIO + 0x50) == 1 << 8 and s3.r(GPIO + 0x68) == 1 << 8
    s3.w(GPIO + 0x58, 1 << 8)
    assert s3.r(GPIO + 0x50) == 1 << 8  # o nível continua baixo
    s3.pos(GPIO_PATH, "pcbsim-in1", 1 << 8)
    s3.w(GPIO + 0x58, 1 << 8)
    assert s3.r(GPIO + 0x50) == 0 and not s3.r(INTMATRIX_ST) & (1 << 16)


def test_saida_do_gpio38_le_se_de_volta(s3):
    s3.w(GPIO + 0x2C, 1 << 6)  # GPIO_ENABLE1: GPIO38 saída
    s3.w(GPIO + 0x14, 1 << 6)  # GPIO_OUT1_W1TS
    assert s3.r(GPIO + 0x40) & (1 << 6)
    s3.w(GPIO + 0x18, 1 << 6)
    assert not s3.r(GPIO + 0x40) & (1 << 6)


# --- I2C0 (controlador do pcbsim) com o ecrã e o sensor --------------------------------------

I2C0 = 0x60013000
ECRA, SENSOR = "/machine/soc/pcbsim-ecra", "/machine/soc/pcbsim-sensor"
RSTART, WRITE, STOP, READ, END = 6, 1, 2, 3, 4  # op_code do ESP32-S3 (hal/esp32s3/i2c_ll.h)
NACK, COMPLETO, FIM = 1 << 10, 1 << 7, 1 << 3


def _c(op, n=0, ack=True, nack_no_fim=False):
    return (op << 11) | (int(nack_no_fim) << 10) | (int(ack) << 8) | n


def _i2c(q, cmds, enviar=(), limpar=True):
    if limpar:
        q.w(I2C0 + 0x18, (1 << 12) | (1 << 13))  # limpa as FIFOs
        q.w(I2C0 + 0x18, 0)
    q.w(I2C0 + 0x24, 0x3FFFF)
    for b in enviar:
        q.w(I2C0 + 0x1C, b)
    for i, c in enumerate(cmds):
        q.w(I2C0 + 0x58 + 4 * i, c)
    q.w(I2C0 + 0x04, (1 << 4) | (1 << 5))  # mestre + TRANS_START
    return q.r(I2C0 + 0x20)


def _escrever(q, end, dados):
    dados = [end << 1, *dados]
    return not _i2c(q, [_c(RSTART), _c(WRITE, len(dados)), _c(STOP)], dados) & NACK


def _ler(q, end, n):
    st = _i2c(q, [_c(RSTART), _c(WRITE, 1), _c(READ, n - 1), _c(READ, 1, ack=False, nack_no_fim=True), _c(STOP)],
              [(end << 1) | 1])
    assert (q.r(I2C0 + 0x08) >> 8) & 0x3F == n  # RXFIFO_CNT
    return not st & NACK, [q.r(I2C0 + 0x1C) for _ in range(n)]


def test_i2c_do_s3_ecra_so_responde_quando_esta_na_placa(s3):
    st = _i2c(s3, [_c(RSTART), _c(WRITE, 3), _c(STOP)], [0x3C << 1, 0x00, 0xAF])
    assert st & NACK and not st & COMPLETO and not s3.r(I2C0 + 0x08) & (1 << 4)  # livre
    assert s3.r(I2C0 + 0x58 + 4) >> 31  # o WRITE ficou feito
    s3.pos(ECRA, "pcbsim-ativo", True)
    assert _escrever(s3, 0x3C, [0x00, 0xAF])
    assert s3.r(I2C0 + 0x20) & COMPLETO
    estado = dict(x.split("=") for x in s3.le(ECRA, "pcbsim-estado").split(","))
    assert estado["ligado"] == "1"


def test_i2c_do_s3_imagem_maior_do_que_a_fifo(s3):
    """Como o ESP-IDF: WRITE de 32 bytes + END, e o resto noutro TRANS_START."""
    s3.pos(ECRA, "pcbsim-ativo", True)
    assert _escrever(s3, 0x3C, [0x00, 0x20, 0x00, 0x21, 0, 127, 0x22, 0, 7])  # modo horizontal
    dados = [0x40] + [0xAA] * 63  # 1 + 63 bytes de imagem, em duas vezes
    st = _i2c(s3, [_c(RSTART), _c(WRITE, 32), _c(END)], [0x3C << 1, *dados[:31]])
    assert st & FIM and not st & COMPLETO and s3.r(I2C0 + 0x08) & (1 << 4)  # ocupado
    st = _i2c(s3, [_c(WRITE, 32), _c(END)], dados[31:63], limpar=False)
    assert st & FIM
    st = _i2c(s3, [_c(WRITE, 1), _c(STOP)], dados[63:], limpar=False)
    assert st & COMPLETO and not st & NACK
    img = bytes.fromhex(s3.le(ECRA, "pcbsim-imagem"))
    assert img[:63] == b"\xaa" * 63 and img[63] == 0


def test_i2c_do_s3_sensor_e_interrupcao(s3):
    s3.pos(SENSOR, "pcbsim-ativo", True)
    s3.pos(SENSOR, "pcbsim-temperatura", 25000)
    s3.pos(SENSOR, "pcbsim-humidade", 50000)
    s3.w(I2C0 + 0x28, NACK | COMPLETO | FIM)  # INT_ENA como o ESP-IDF
    assert _escrever(s3, 0x44, [0x24, 0x00])
    assert s3.r(I2C0 + 0x2C) & COMPLETO and s3.r(INTMATRIX_ST + 4) & (1 << 10)  # fonte 42
    s3.w(I2C0 + 0x24, 0x3FFFF)
    assert not s3.r(INTMATRIX_ST + 4) & (1 << 10)
    ok, d = _ler(s3, 0x44, 6)
    t = -45 + 175 * ((d[0] << 8) | d[1]) / 65535
    rh = 100 * ((d[3] << 8) | d[4]) / 65535
    assert ok and abs(t - 25) < 0.01 and abs(rh - 50) < 0.01


def test_runner_do_s3_liga_o_i2c(tmp_path):
    flash = tmp_path / "vazia.bin"
    flash.write_bytes(b"\xff" * (8 * 1024 * 1024))
    r = qemu.QemuRunner(flash, qemu=_QEMU, familia="esp32s3")
    r.i2c_inicial = {"ecra": {"ativo": True}, "sensor": {"ativo": False}}
    r.start()
    try:
        assert r.i2c and r._i2c_paths["ecra"] == ECRA
        assert r._qmp.cmd("qom-get", path=ECRA, property="pcbsim-ativo") is True
    finally:
        r.stop()


# --- PWM (LEDC): canal, temporizador, INT_* e CONF em cada chip ------------------------------------

LEDC = {  # base, canal usado, CONF do temporizador 0 dele, INT_RAW, bits da resolução, bit do fim do fade
    "esp32": (0x3FF59000, 8, 0x160, 0x180, 5, 8 + 8),
    "esp32s3": (0x60019000, 2, 0xA0, 0xC0, 4, 4 + 2),
}


@pytest.fixture(params=list(LEDC))
def ledc(request, tmp_path):
    if not qemu.tem_ledc(_QEMU):
        pytest.skip("este QEMU ainda não tem o PWM do pcbsim (instalar-qemu --compilar)")
    q = _QtestS3(_QEMU, tmp_path, request.param)
    yield q, *LEDC[request.param]
    q.fechar()


def _ledc_1khz(q, base, canal, temp, geral, bits):
    q.w(base + geral + 0x10, 1)  # APB, 80 MHz
    conf = 8 | int(312.5 * 256) << bits | (1 << 25 if bits == 5 else 0)  # 8 bits, divisor 312,5: 1 kHz
    q.w(base + temp, conf)
    q.w(base + canal * 0x14, 0b100)  # temporizador 0, saída ligada
    return conf


def test_ledc_guarda_os_registos(ledc):
    """O ESP-IDF lê o divisor que escreveu: com 0, o firmware reiniciava com uma divisão por zero."""
    q, base, canal, temp, geral, bits, _ = ledc
    conf = _ledc_1khz(q, base, canal, temp, geral, bits)
    assert q.r(base + temp) == conf
    c = base + canal * 0x14
    q.w(c, 0b10100)  # PARA_UP limpa-se sozinho
    assert q.r(c) == 0b100
    q.w(c + 8, 64 << 4)
    assert q.r(c + 0x10) == 0  # DUTY_R: só depois do DUTY_START
    q.w(c + 0xC, 1 << 31)
    assert q.r(c + 0x10) == 64 << 4 and q.r(c + 0xC) == 0


def test_ledc_fade_demora_e_interrompe(ledc):
    q, base, canal, temp, geral, bits, bit = ledc
    _ledc_1khz(q, base, canal, temp, geral, bits)
    c = base + canal * 0x14
    q.w(base + geral + 8, 1 << bit)
    q.w(c + 8, 0)
    q.w(c + 0xC, 1 << 31 | 1 << 30 | 100 << 20 | 1 << 10 | 2)  # 100 passos de +2, um por período: 100 ms
    q.passo(50_000_000)
    assert abs(q.r(c + 0x10) - (100 << 4)) <= 32 and q.r(base + geral + 4) == 0
    q.passo(51_000_000)
    assert q.r(c + 0x10) == 200 << 4 and q.r(base + geral + 4) == 1 << bit
    q.w(base + geral + 0xC, 1 << bit)
    assert q.r(base + geral) == 0
