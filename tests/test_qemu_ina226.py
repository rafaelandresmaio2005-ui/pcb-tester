"""INA226 no I2C0 do ESP32 e do ESP32-S3 (QEMU com o patch do pcbsim, por qtest)."""

import pytest

import test_qemu_i2c as classico
import test_qemu_s3 as s3
from test_entradas import _qemu_com_entradas
from test_qemu_interrupcoes import _Qtest

INA = "/machine/soc/pcbsim-ina226-0"
CONFIG, SHUNT, BUS, POTENCIA, CORRENTE, CAL, MASK, LIMITE = range(8)

pytestmark = pytest.mark.skipif(_qemu_com_entradas() is None, reason="sem o QEMU com o patch do pcbsim")


class _Ina:
    def __init__(self, q, helpers):
        self.q, self.h = q, helpers

    def passo(self, us):
        self.q._cmd(f"clock_step {round(us * 1000)}")

    def pos(self, prop, valor):
        self.q.qmp("qom-set", path=INA, property=prop, value=valor)

    def escrever(self, reg, v):
        return self.h._escrever(self.q, 0x40, [reg, v >> 8, v & 0xFF])

    def ler(self, reg):
        if not self.h._escrever(self.q, 0x40, [reg]):
            return None
        ok, d = self.h._ler(self.q, 0x40, 2)
        return (d[0] << 8) | d[1] if ok else None


@pytest.fixture(params=["esp32", "esp32s3"])
def ina(request, tmp_path):
    q = _Qtest(_qemu_com_entradas(), tmp_path) if request.param == "esp32" else s3._QtestS3(_qemu_com_entradas(), tmp_path)
    try:
        if not any(x["name"] == "pcbsim-ina226-0" for x in q.qmp("qom-list", path="/machine/soc")):
            pytest.skip("este QEMU ainda não tem o INA226 (instalar-qemu --compilar)")
        yield _Ina(q, classico if request.param == "esp32" else s3)
    finally:
        q.fechar()


def test_so_responde_com_alimentacao(ina):
    assert ina.ler(CONFIG) is None
    ina.pos("pcbsim-ativo", True)
    assert (ina.ler(CONFIG), ina.ler(0xFE), ina.ler(0xFF)) == (0x4127, 0x5449, 0x2260)
    ina.escrever(CAL, 0x0A00)
    ina.pos("pcbsim-ativo", False)
    assert ina.ler(CAL) is None
    ina.pos("pcbsim-ativo", True)
    assert ina.ler(CAL) == 0  # sem alimentação, os registos perdem-se


def test_mede_a_corrente_e_a_potencia(ina):
    """10 A em 2 mΩ com o VBUS a 11,98 V: 20 mV, e com CAL = 2560 a corrente em mA."""
    ina.pos("pcbsim-ativo", True)
    ina.pos("pcbsim-shunt-nv", 20_000_000)
    ina.pos("pcbsim-bus-uv", 11_980_000)
    ina.escrever(CAL, 2560)
    ina.passo(4500)  # duas conversões de 2,2 ms, para a segunda já ter as tensões todas
    assert [ina.ler(r) for r in (SHUNT, BUS, CORRENTE, POTENCIA)] == [8000, 9584, 10000, 4792]
    assert ina.ler(MASK) & 8 and not ina.ler(MASK) & 8  # CVRF limpa-se ao ler
    ina.pos("pcbsim-shunt-nv", -80_000_000)
    ina.passo(4500)
    assert ina.ler(SHUNT) == 0x8300 and ina.ler(MASK) & 4  # e a corrente já não cabe no registo


def test_media_e_disparo(ina):
    ina.pos("pcbsim-ativo", True)
    ina.escrever(CONFIG, 2 << 9 | 4 << 6 | 4 << 3 | 7)  # 16 médias de 1,1 + 1,1 ms
    ina.passo(17600)
    ina.pos("pcbsim-shunt-nv", 10_000_000)
    ina.passo(17601)
    assert ina.ler(SHUNT) == pytest.approx(2000, abs=2)  # metade do tempo a 0
    ina.escrever(CONFIG, 4 << 3 | 1)  # um disparo
    ina.passo(1101)
    assert ina.ler(SHUNT) == 4000
    ina.pos("pcbsim-shunt-nv", 0)
    ina.passo(9000)
    assert ina.ler(SHUNT) == 4000  # não volta a medir sem outro disparo
