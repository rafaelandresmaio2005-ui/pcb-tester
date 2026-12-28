"""Execução do firmware ESP32 no QEMU da Espressif e leitura dos GPIO.

O modelo de GPIO do ESP32 clássico no QEMU da Espressif não guarda o estado
das saídas (no ESP32 clássico os registos OUT/ENABLE não estão ligados). Por
isso, na fase 0, o estado é reconstruído a partir do rasto (trace) de escritas
MMIO que o próprio QEMU emite: cada escrita no bloco `esp32.gpio` passa por
aqui. Funciona com o binário oficial, sem compilar o QEMU.

Entradas (botões, sensores digitais): o QEMU oficial não tem maneira de receber o
nível de um pino. O pcbsim aplica um pequeno patch ao QEMU da Espressif
(`qemu_patches/entradas-gpio.patch`, instalado com `pcbsim instalar-qemu
--compilar`) que acrescenta ao bloco esp32.gpio as propriedades `pcbsim-in` e
`pcbsim-mask`; mudam-se em execução pelo QMP (`qom-set`) e o firmware lê-as no
registo GPIO_IN. Com o QEMU oficial, as entradas ficam só na janela.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import pwm

QEMU_TAG = "esp-develop-9.2.2-20261109"
QEMU_HOME = Path(os.environ.get("PCBSIM_HOME", Path.home() / ".pcbsim")) / "qemu"
QEMU_PCBSIM_HOME = QEMU_HOME.parent / "qemu-pcbsim"  # QEMU com o patch das entradas

# Pinos com ADC no ESP32 clássico (ADC1 e ADC2)
ADC1_GPIO = (36, 37, 38, 39, 32, 33, 34, 35)
ADC2_GPIO = (4, 0, 2, 15, 13, 12, 14, 27, 25, 26)
# No ESP32-S3: ADC1 no GPIO1-10 e ADC2 no GPIO11-20
ADC_GPIO = {"esp32": (ADC1_GPIO, ADC2_GPIO), "esp32s3": (tuple(range(1, 11)), tuple(range(11, 21)))}


def adc_gpio(familia: str = "esp32") -> tuple[tuple[int, ...], tuple[int, ...]]:
    """(GPIO do ADC1, GPIO do ADC2) da família (num STM32: os do ADC que o Renode lê, e nada)."""
    if familia.startswith("stm32"):
        from . import renode

        return renode.adc_gpio(familia), ()
    return ADC_GPIO.get(familia, ADC_GPIO["esp32"])

# Registos GPIO do ESP32 (offset dentro do bloco esp32.gpio, base 0x3FF44000)
GPIO_OUT, GPIO_OUT_W1TS, GPIO_OUT_W1TC = 0x04, 0x08, 0x0C
GPIO_OUT1, GPIO_OUT1_W1TS, GPIO_OUT1_W1TC = 0x10, 0x14, 0x18
GPIO_ENABLE, GPIO_ENABLE_W1TS, GPIO_ENABLE_W1TC = 0x20, 0x24, 0x28
GPIO_ENABLE1, GPIO_ENABLE1_W1TS, GPIO_ENABLE1_W1TC = 0x2C, 0x30, 0x34

OUT1_MASK = 0x3FFFFF  # GPIO32-53: o ESP32 usa 8 bits, o ESP32-S3 até ao GPIO48

# Matriz de GPIO: GPIO_FUNCn_OUT_SEL_CFG_REG (base, número de GPIOs). Um pino ligado a um
# periférico (OUT_SEL != 256) não segue o GPIO_OUT: o nível é o do periférico.
FUNC_OUT_SEL = {"esp32": (0x530, 40), "esp32s3": (0x554, 49)}
SINAL_GPIO = 256  # SIG_GPIO_OUT_IDX: o pino segue o GPIO_OUT
# GPIO_PINn_REG (base): com o PAD_DRIVER a 1 a saída é de dreno aberto, e com o pino a 1 solta-o (gpio_reg.h do ESP-IDF).
PIN_REG = {"esp32": 0x88, "esp32s3": 0x74}
PAD_DRIVER = 1 << 2
# Sinais de saída em repouso a 1 (gpio_sig_map.h do ESP-IDF): TX das UART e do TWAI. O QEMU
# passa as tramas/bytes inteiros, por isso o pino fica no nível de repouso.
SINAIS_REPOUSO_1 = {"esp32": {14: "U0TXD", 17: "U1TXD", 198: "U2TXD", 123: "TWAI_TX"},
                    "esp32s3": {12: "U0TXD", 15: "U1TXD", 18: "U2TXD", 116: "TWAI_TX"}}
TWAI_TX = "TWAI_TX"
APB_HZ = 80e6
# Sinais de saída de periféricos que não se simulam: (primeiro, último, nome). O pino fica parado.
SINAIS_SEM_MODELO = {
    "esp32": ((8, 13, "SPI (HSPI)"), (61, 62, "SPI (HSPI)"), (63, 70, "SPI (VSPI)"), (23, 28, "I2S"), (140, 189, "I2S"),
              (32, 37, "MCPWM"), (108, 113, "MCPWM"), (87, 94, "RMT"), (100, 107, "sigma-delta")),
    "esp32s3": ((66, 72, "SPI3"), (127, 127, "SPI3"), (21, 32, "I2S"), (128, 128, "I2S"), (133, 148, "LCD"),
                (160, 171, "MCPWM"), (81, 84, "RMT"), (93, 100, "sigma-delta")),
}

# Máquina do QEMU e tipo do bloco GPIO para cada família
# IO_MUX do ESP32-S3 (0x6000_9000 + 4 + 4·GPIO): bits do pull-down e do pull-up (io_mux_reg.h do ESP-IDF).
IO_MUX_FUN_WPD, IO_MUX_FUN_WPU = 1 << 7, 1 << 8
MAQUINAS = {"esp32": ("esp32", "esp32.gpio", "timer.esp32.timg"), "esp32s3": ("esp32s3", "esp32s3.gpio", "timer.esp.timg")}

# Uma escrita do firmware num registo. O QEMU do pcbsim põe a hora dela no início ("t <ns>", tempo virtual).
_TRACE_RE = re.compile(
    r"memory_region_ops_write (?:t (\d+) )?.*?addr (0x[0-9a-f]+) value (0x[0-9a-f]+) size \d+ name '([^']+)'"
)


class QemuError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Encontrar / instalar o QEMU


def _asset_name() -> str:
    system, machine = platform.system(), platform.machine().lower()
    arch = "aarch64" if machine in ("arm64", "aarch64") else "x86_64"
    if system == "Darwin":
        triple = f"{arch}-apple-darwin"
    elif system == "Linux":
        triple = f"{arch}-linux-gnu"
    else:
        raise QemuError(f"sistema não suportado: {system}")
    version = QEMU_TAG.removeprefix("esp-develop-").replace("-", "_")
    return f"qemu-xtensa-softmmu-esp_develop_{version}-{triple}.tar.xz"


def qemu_url() -> str:
    return f"https://github.com/espressif/qemu/releases/download/{QEMU_TAG}/{_asset_name()}"


def find_qemu() -> str | None:
    env = os.environ.get("PCBSIM_QEMU")
    if env and Path(env).exists():
        return env
    patched = QEMU_PCBSIM_HOME / "bin" / "qemu-system-xtensa"
    if patched.exists():
        return str(patched)
    local = QEMU_HOME / "qemu" / "bin" / "qemu-system-xtensa"
    if local.exists():
        return str(local)
    found = shutil.which("qemu-system-xtensa")
    return found


def install_qemu(log=print) -> str:
    """Descarrega o QEMU da Espressif para ~/.pcbsim/qemu."""
    url = qemu_url()
    QEMU_HOME.mkdir(parents=True, exist_ok=True)
    log(f"A descarregar {url}")
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / "qemu.tar.xz"
        urllib.request.urlretrieve(url, archive)
        with tarfile.open(archive, "r:xz") as tf:
            try:
                tf.extractall(QEMU_HOME, filter="data")
            except TypeError:  # Python < 3.12
                tf.extractall(QEMU_HOME)
    exe = QEMU_HOME / "qemu" / "bin" / "qemu-system-xtensa"
    if not exe.exists():
        raise QemuError("o arquivo descarregado não tem qemu-system-xtensa")
    exe.chmod(0o755)
    log(f"QEMU instalado em {exe}")
    return str(exe)


QEMU_GIT = "https://github.com/espressif/qemu"
RELOGIO = "/machine/pcbsim-relogio"  # relógio do patch (hw/xtensa/pcbsim_relogio.c)

# Marca do patch com que o QEMU foi compilado, ao lado do binário (<prefixo>/share/).
# Serve para avisar quando o repositório tem um patch mais novo do que o QEMU instalado.
MARCA_PATCH = "pcbsim-patch.sha256"


def hash_patch() -> str:
    """SHA-256 do patch do QEMU que vem com esta versão do pcbsim."""
    import hashlib
    from importlib import resources

    return hashlib.sha256(resources.files("pcbsim").joinpath("qemu_patches/entradas-gpio.patch").read_bytes()).hexdigest()


def marca_patch(exe: str | os.PathLike) -> Path:
    """Onde fica a marca do patch para este binário do QEMU."""
    return Path(exe).parent.parent / "share" / MARCA_PATCH


def aviso_patch(exe: str | None) -> str | None:
    """Mensagem a mostrar se o QEMU do pcbsim foi compilado com outro patch; None se está em dia.

    Sem marca: só avisa se é o QEMU em ~/.pcbsim/qemu-pcbsim (compilado antes de haver
    marca). O QEMU oficial e outros binários sem marca não são do pcbsim: ficam calados.
    """
    if not exe:
        return None
    marca = marca_patch(exe)
    try:
        gravado = marca.read_text(encoding="utf-8").strip()
    except OSError:
        gravado = None
    if gravado is None:
        try:
            nosso = Path(exe).resolve() == (QEMU_PCBSIM_HOME / "bin" / "qemu-system-xtensa").resolve()
        except OSError:
            nosso = False
        if not nosso:
            return None
        return ("o QEMU do pcbsim foi compilado antes de haver marca de versão do patch; "
                "pode não ter os modelos mais recentes. Corre `pcbsim instalar-qemu --compilar`.")
    if gravado != hash_patch():
        return ("o QEMU do pcbsim foi compilado com um patch diferente do desta versão do pcbsim; "
                "recompila com `pcbsim instalar-qemu --compilar`.")
    return None


def compile_qemu(log=print, jobs: int | None = None) -> str:
    """Compila o QEMU da Espressif com o patch das entradas para ~/.pcbsim/qemu-pcbsim.

    Precisa de git, ninja, pkg-config e das bibliotecas do QEMU (no macOS:
    brew install ninja pkg-config glib pixman libgcrypt libslirp). Demora uns minutos.
    """
    from importlib import resources

    for tool in ("git", "ninja", "pkg-config"):
        if not shutil.which(tool):
            dica = " (brew install ninja pkg-config glib pixman libgcrypt libslirp)" if platform.system() == "Darwin" else ""
            raise QemuError(f"falta o {tool} para compilar o QEMU{dica}")
    src = QEMU_PCBSIM_HOME.parent / "qemu-src"
    patch = resources.files("pcbsim").joinpath("qemu_patches/entradas-gpio.patch").read_bytes()
    if not (src / ".git").exists():
        log(f"A descarregar o código do QEMU da Espressif ({QEMU_TAG})...")
        subprocess.run(["git", "clone", "--depth", "1", "--branch", QEMU_TAG, QEMU_GIT, str(src)], check=True)
    else:
        subprocess.run(["git", "-C", str(src), "checkout", "--", "."], check=True)
        # Ficheiros novos de um patch anterior (o build/ fica, para recompilar mais depressa).
        subprocess.run(["git", "-C", str(src), "clean", "-fdq", "--", "hw", "include"], check=True)
    log("A aplicar o patch do pcbsim (entradas, ADC, I2C, SPI2, CAN, USB, PWM, relógio por passos)...")
    subprocess.run(["git", "-C", str(src), "apply", "-"], input=patch, check=True)
    build = src / "build"
    build.mkdir(exist_ok=True)
    opts = [
        "--target-list=xtensa-softmmu", f"--prefix={QEMU_PCBSIM_HOME}", "--enable-gcrypt", "--disable-gnutls", "--enable-slirp",
        "--disable-werror", "--disable-docs", "--disable-gtk", "--disable-sdl", "--disable-vnc", "--disable-capstone",
        "--disable-user", "--disable-tools", "--disable-guest-agent",
    ]
    log("A configurar...")
    subprocess.run(["../configure", *opts], cwd=build, check=True)
    log("A compilar (uns minutos)...")
    subprocess.run(["ninja", f"-j{jobs or os.cpu_count() or 4}"], cwd=build, check=True)
    subprocess.run(["ninja", "install"], cwd=build, check=True)
    exe = QEMU_PCBSIM_HOME / "bin" / "qemu-system-xtensa"
    if not exe.exists():
        raise QemuError("a compilação terminou, mas não encontrei o qemu-system-xtensa")
    marca = marca_patch(exe)
    marca.parent.mkdir(parents=True, exist_ok=True)
    marca.write_text(hash_patch() + "\n", encoding="utf-8")
    log(f"QEMU com entradas instalado em {exe}")
    return str(exe)


_USBJTAG: dict[str, bool] = {}


def tem_usbjtag(exe: str | None) -> bool:
    """Este QEMU tem a porta série do USB-Serial-JTAG do S3 (patch do pcbsim)?"""
    if not exe:
        return False
    if exe not in _USBJTAG:
        try:
            r = subprocess.run([exe, "-machine", "esp32s3", "-device", "pcbsim-usbjtag,help"], capture_output=True, text=True, timeout=10)
            _USBJTAG[exe] = r.returncode == 0 and "chardev" in r.stdout
        except (OSError, subprocess.TimeoutExpired):
            _USBJTAG[exe] = False
    return _USBJTAG[exe]


_LEDC: dict[str, bool] = {}


def tem_ledc(exe: str | None) -> bool:
    """Este QEMU tem o PWM do pcbsim (LEDC)? Sem ele, no ESP32-S3 o firmware reinicia no primeiro analogWrite."""
    if not exe:
        return False
    if exe not in _LEDC:
        try:
            r = subprocess.run([exe, "-machine", "esp32s3", "-device", "pcbsim-ledc,help"], capture_output=True, text=True, timeout=10)
            _LEDC[exe] = r.returncode == 0 and "s3=" in r.stdout
        except (OSError, subprocess.TimeoutExpired):
            _LEDC[exe] = False
    return _LEDC[exe]


_RELOGIO: dict[str, bool] = {}


def tem_relogio(exe: str | None) -> bool:
    """Este QEMU tem o relógio do pcbsim (para correr em passos de tempo virtual)?"""
    if not exe:
        return False
    if exe not in _RELOGIO:
        try:
            with open(exe, "rb") as f:
                _RELOGIO[exe] = b"pcbsim-relogio\x00" in f.read()
        except OSError:
            _RELOGIO[exe] = False
    return _RELOGIO[exe]


def check_qemu(exe: str) -> str:
    """Devolve a versão, ou levanta erro com uma dica (bibliotecas em falta no macOS)."""
    r = subprocess.run([exe, "--version"], capture_output=True, text=True)
    if r.returncode != 0:
        hint = ""
        if platform.system() == "Darwin":
            hint = "\nNo macOS instala as dependências com: brew install libgcrypt glib pixman sdl2 libslirp"
        raise QemuError(f"o QEMU não arranca: {(r.stderr or r.stdout).strip()}{hint}")
    return r.stdout.splitlines()[0] if r.stdout else "?"


# ---------------------------------------------------------------------------
# eFuse do ESP32-S3 com a calibração do ADC


def efuse_s3(caminho: str | os.PathLike) -> Path:
    """Escreve o ficheiro de eFuse do ESP32-S3 para o QEMU (84 palavras, a partir do
    RD_WR_DIS) com a calibração "V1" do ADC: sem ela, o analogReadMilliVolts do
    ESP-IDF 5 recusa-se a calibrar e dá 0. Os valores dão o código de 850 mV que o
    modelo do ADC usa (ver hw/gpio/esp32_gpio.c no patch)."""
    palavras = [0] * 84

    def pôr(bloco: int, bit: int, n: int, valor: int) -> None:
        base = {0: 0, 1: 6}.get(bloco, 12 + (bloco - 2) * 8)
        for i in range(n):
            if valor >> i & 1:
                b = bit + i
                palavras[base + b // 32] |= 1 << (b % 32)

    pôr(2, 128, 2, 1)  # BLK_VERSION_MAJOR = 1: "ADC calib V1"
    # ADC1_CAL_VOL_ATTEN0..3 e ADC2_CAL_VOL_ATTEN0..3 (diferenças da esp_efuse_rtc_calib.c)
    for bit, n, v in ((201, 8, 79), (209, 8, 96), (217, 8, 66), (225, 8, 223), (233, 8, 40), (241, 7, 10), (248, 7, 20)):
        pôr(2, bit, n, v)
    pôr(1, 186, 6, 15)  # ADC2_CAL_VOL_ATTEN3 está no BLOCK1
    p = Path(caminho)
    p.write_bytes(b"".join(w.to_bytes(4, "little") for w in palavras))
    return p


# ---------------------------------------------------------------------------
# Estado dos GPIO


@dataclass
class GpioState:
    out: int = 0  # GPIO 0-31
    out1: int = 0  # GPIO 32-39 no ESP32 (bits 0-7), 32-48 no ESP32-S3 (bits 0-16)
    enable: int = 0
    enable1: int = 0
    familia: str = "esp32"
    sinal: dict = field(default_factory=dict)  # GPIO -> sinal do periférico na matriz (sem os de GPIO simples)
    invertidos: set = field(default_factory=set)  # GPIO com a saída invertida na matriz (OUT_INV_SEL)
    dreno_aberto: set = field(default_factory=set)  # GPIO com a saída de dreno aberto (PAD_DRIVER)
    ledc: pwm.Ledc | None = None
    t: float = 0.0  # tempo virtual da última atualização, para os fades do PWM
    pull: dict = field(default_factory=dict)  # GPIO -> 1 (pull-up interno), -1 (pull-down); sem entrada = nenhum

    def __post_init__(self):
        if self.ledc is None and self.familia in pwm.CHIPS:
            self.ledc = pwm.Ledc(self.familia)

    def onda(self, gpio: int) -> pwm.Onda | None:
        """O PWM no pino, se tem um a correr (com o duty a 0 ou a 100 % é um nível parado)."""
        x = self._pwm(gpio)
        return x if isinstance(x, pwm.Onda) else None

    def _pwm(self, gpio: int) -> pwm.Onda | int | None:
        canal = self.ledc.canal_do_sinal(self.sinal.get(gpio)) if self.ledc is not None else None
        if canal is None:
            return None
        x = self.ledc.saida(canal, self.t)
        return pwm.inverter(x) if gpio in self.invertidos else x

    def valor(self, gpio: int) -> pwm.Onda | int:
        """O que está no pino de saída: 0, 1 ou a onda do PWM."""
        x = self._pwm(gpio)
        return self.level(gpio) if x is None else x

    def nivel(self, gpio: int) -> str:
        """O mesmo, como o circuito o quer: "0", "1", "z" (entrada, ou dreno aberto a 1) ou a fração do tempo
        a 1 ("0.25")."""
        if not self.is_output(gpio):
            return "z"
        x = self.valor(gpio)
        if isinstance(x, pwm.Onda):
            return f"{min(max(x.alto, 1e-4), 0.9999):.4f}"
        return "z" if x and gpio in self.dreno_aberto else str(x)

    def solto(self, gpio: int) -> bool:
        """O chip não manda no pino: uma entrada, ou uma saída de dreno aberto a 1. Quem manda é a placa."""
        return not self.is_output(gpio) or gpio in self.dreno_aberto and self.level(gpio) == 1

    def sem_modelo(self, gpio: int) -> str | None:
        """O periférico que comanda o pino, se é um dos que não se simulam ("RMT", "MCPWM"...)."""
        s = self.sinal.get(gpio)
        return next((nome for a, b, nome in SINAIS_SEM_MODELO.get(self.familia, ()) if s is not None and a <= s <= b), None)

    def periferico(self, gpio: int) -> str | None:
        """Nome do sinal de periférico no pino (ex.: "TWAI_TX"), se é um dos conhecidos."""
        s = self.sinal.get(gpio)
        return SINAIS_REPOUSO_1.get(self.familia, {}).get(s) if s is not None else None

    def level(self, gpio: int) -> int:
        x = self._pwm(gpio)
        if x is not None:
            return int(x.alto >= 0.5) if isinstance(x, pwm.Onda) else x
        n = 1 if self.periferico(gpio) else (  # TX da UART/TWAI em repouso (os bits não estão no rasto)
            ((self.out >> gpio) & 1) if gpio < 32 else ((self.out1 >> (gpio - 32)) & 1))
        return 1 - n if gpio in self.invertidos else n

    def is_output(self, gpio: int) -> bool:
        return bool((self.enable >> gpio) & 1) if gpio < 32 else bool((self.enable1 >> (gpio - 32)) & 1)


@dataclass
class GpioTracker:
    """Reconstrói o estado das saídas a partir das escritas nos registos GPIO."""

    state: GpioState = field(default_factory=GpioState)
    on_change: Callable[[GpioState, int, int], None] | None = None  # (estado, gpio, nível)
    btr: list = field(default_factory=lambda: [None, None])  # BUS_TIMING_0/1 do TWAI
    por_passos: bool = False  # o relógio anda por passos: `tempo` chama-se no fim de cada um
    _vistos: dict = field(default_factory=dict)  # GPIO -> (é saída, valor) da última mudança avisada
    _pwm_por_ver: set = field(default_factory=set)  # pinos em que o PWM mexeu neste passo
    _fio: threading.local = field(default_factory=threading.local, repr=False)  # a hora é de quem está a ler o rasto

    def hora(self) -> float | None:
        """Quando foi a escrita que se está a ler (s de tempo virtual). None sem o relógio por passos, com um QEMU
        que não a diz ou numa mudança que não vem de uma escrita (um reset, o fim de um passo)."""
        return getattr(self._fio, "t", None)

    def _escrita(self, line: str) -> tuple[int, int, str] | None:
        """(endereço, valor, bloco) de uma linha do rasto; a hora dela fica em `hora()` até `_lida`."""
        m = _TRACE_RE.search(line)
        if m is None:
            return None
        self._fio.t = int(m[1]) / 1e9 if m[1] and self.por_passos else None
        return int(m[2], 16), int(m[3], 16), m[4]

    def _lida(self) -> None:
        self._fio.t = None

    def feed_twai(self, line: str) -> bool:
        """Escritas nos registos do TWAI: só interessam os do bitrate."""
        e = self._escrita(line)
        self._lida()
        if e is None:
            return False
        off = e[0] & 0xFF
        if off in (0x18, 0x1C):
            # O driver do IDF escreve um campo de cada vez (lê, muda e escreve), mas o QEMU lê sempre 0 nestes
            # registos: cada escrita só traz o seu campo, e o registo real é a junção delas. O BUS_TIMING_0
            # escreve-se primeiro: depois do BUS_TIMING_1, é uma configuração nova.
            i = (off - 0x18) // 4
            if i == 0 and self.btr[1] is not None:
                self.btr[:] = [None, None]
            self.btr[i] = (self.btr[i] or 0) | e[1]
            return True
        return False

    def feed_iomux(self, line: str) -> bool:
        """Escritas no IO_MUX do ESP32-S3 (um registo por GPIO): os pull-ups e pull-downs internos. O QEMU
        não o tem (cai no `esp32s3.iomem`), mas a escrita vem no rasto."""
        e = self._escrita(line)
        self._lida()
        if e is None or self.state.familia != "esp32s3":
            return False
        g, v = ((e[0] & 0xFFF) - 4) // 4, e[1]
        if not 0 <= g <= 48:
            return False
        pull = (1 if v & IO_MUX_FUN_WPU else 0) - (1 if v & IO_MUX_FUN_WPD else 0)
        if pull == self.state.pull.get(g, 0):
            return False
        self.state.pull[g] = pull
        return True

    def feed_ledc(self, line: str, t: float = 0.0) -> bool:
        """Escritas nos registos do PWM (LEDC). `t`: o tempo delas, se a linha não o traz."""
        e, hora = self._escrita(line), self.hora()
        self._lida()
        s = self.state
        if e is None or s.ledc is None:
            return False
        off = e[0] & 0xFFF
        if off >= pwm.TAMANHO:
            return False
        s.t = max(s.t, t if hora is None else hora)
        if s.ledc.escrever(off, e[1], s.t, self.por_passos):
            self._mexeu_pwm(self._pinos_pwm())
        return True

    def reiniciar(self) -> None:
        """Reset do chip inteiro (EN): os pinos ficam em entrada, com os registos do GPIO e do PWM a zero."""
        s = self.state
        eram = [g for g in range(54) if s.is_output(g)]
        s.enable = s.enable1 = s.out = s.out1 = 0
        s.sinal.clear()
        s.pull.clear()
        s.invertidos.clear()
        s.dreno_aberto.clear()
        if s.ledc is not None:
            s.ledc = pwm.Ledc(s.familia)
        self._pwm_por_ver.clear()
        for g in eram:
            self._avisar(g)

    def tempo(self, t: float) -> None:
        """Fim de um passo do relógio: o que o PWM mudou nele (e os fades, que seguem o tempo)."""
        s = self.state
        s.t = t
        if s.ledc is not None and s.ledc.fades(t):
            self._pwm_por_ver |= self._pinos_pwm()
        for g in sorted(self._pwm_por_ver):
            if (s.is_output(g), s.valor(g)) != self._vistos.get(g):
                self._avisar(g)
        self._pwm_por_ver.clear()

    def _pinos_pwm(self) -> set[int]:
        s = self.state
        return {g for g, sinal in s.sinal.items() if s.ledc is not None and s.ledc.canal_do_sinal(sinal) is not None}

    def _mexeu_pwm(self, pinos: set[int]) -> None:
        """O analogWrite do Arduino refaz o canal em cada chamada (duty a 0, pino desligado e ligado): com o
        relógio por passos só conta como fica no fim do passo, e não esses microssegundos."""
        self._pwm_por_ver |= pinos
        if not self.por_passos:
            self.tempo(self.state.t)

    def _avisar(self, g: int) -> None:
        s = self.state
        self._vistos[g] = (s.is_output(g), s.valor(g))
        if self.on_change:
            self.on_change(s, g, s.level(g))

    def bitrate_can(self) -> float | None:
        """bit/s pelos registos do TWAI (modo SJA1000): tq = 2·(BRP+1)/APB, bit = (3 + TSEG1 + TSEG2)·tq."""
        b0, b1 = self.btr
        if b0 is None or b1 is None:
            return None
        brp = b0 & (0x3FFF if self.state.familia == "esp32s3" else 0x3F)
        tseg1, tseg2 = b1 & 0xF, (b1 >> 4) & 0x7
        return APB_HZ / (2 * (brp + 1) * (3 + tseg1 + tseg2))

    def feed_line(self, line: str) -> bool:
        e = self._escrita(line)
        try:
            if e is None or e[2] != "esp32.gpio":
                return False
            self.write(e[0] & 0xFFF, e[1])
            return True
        finally:
            self._lida()

    def write(self, offset: int, value: int) -> None:
        s = self.state
        base, n = FUNC_OUT_SEL.get(s.familia, FUNC_OUT_SEL["esp32"])
        if base <= offset < base + 4 * n and offset % 4 == 0:
            g = (offset - base) // 4
            antes, tinha = s.valor(g), g in self._pinos_pwm()
            sel = value & 0x1FF
            (s.invertidos.add if value & 0x200 else s.invertidos.discard)(g)
            if sel == SINAL_GPIO:
                s.sinal.pop(g, None)
            else:
                s.sinal[g] = sel
            if tinha or g in self._pinos_pwm():
                self._mexeu_pwm({g})
            elif s.valor(g) != antes and s.is_output(g) or s.sem_modelo(g):
                self._avisar(g)
            return
        pinos = PIN_REG.get(s.familia, PIN_REG["esp32"])
        if pinos <= offset < pinos + 4 * n and offset % 4 == 0:
            g, antes = (offset - pinos) // 4, s.solto((offset - pinos) // 4)
            (s.dreno_aberto.add if value & PAD_DRIVER else s.dreno_aberto.discard)(g)
            if s.solto(g) != antes:
                self._avisar(g)
            return
        before = (s.out, s.out1, s.enable, s.enable1)
        if offset == GPIO_OUT:
            s.out = value
        elif offset == GPIO_OUT_W1TS:
            s.out |= value
        elif offset == GPIO_OUT_W1TC:
            s.out &= ~value & 0xFFFFFFFF
        elif offset == GPIO_OUT1:
            s.out1 = value & OUT1_MASK
        elif offset == GPIO_OUT1_W1TS:
            s.out1 |= value & OUT1_MASK
        elif offset == GPIO_OUT1_W1TC:
            s.out1 &= ~value & OUT1_MASK
        elif offset == GPIO_ENABLE:
            s.enable = value
        elif offset == GPIO_ENABLE_W1TS:
            s.enable |= value
        elif offset == GPIO_ENABLE_W1TC:
            s.enable &= ~value & 0xFFFFFFFF
        elif offset == GPIO_ENABLE1:
            s.enable1 = value & OUT1_MASK
        elif offset == GPIO_ENABLE1_W1TS:
            s.enable1 |= value & OUT1_MASK
        elif offset == GPIO_ENABLE1_W1TC:
            s.enable1 &= ~value & OUT1_MASK
        else:
            return
        after = (s.out, s.out1, s.enable, s.enable1)
        if after != before and self.on_change:
            changed = (before[0] ^ s.out) | (before[2] ^ s.enable)
            changed1 = (before[1] ^ s.out1) | (before[3] ^ s.enable1)
            for g in range(32):
                if changed >> g & 1:
                    self._avisar(g)
            for g in range(22):
                if changed1 >> g & 1:
                    self._avisar(32 + g)


# ---------------------------------------------------------------------------
# Processo QEMU


class Qmp:
    """Cliente mínimo do QMP (JSON por um socket unix).

    Os eventos que chegam pelo meio (STOP, RESUME, RESET...) ficam numa fila, para
    o modo por passos poder esperar pelo STOP de cada paragem do relógio.
    """

    def __init__(self, path: str, timeout: float = 10.0):
        import json

        self._json = json
        self._timeout = timeout
        deadline = time.monotonic() + timeout
        while True:
            try:
                self._s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                self._s.connect(path)
                break
            except OSError:
                self._s.close()
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.02)
        self._buf = b""
        self._lock = threading.Lock()
        self.eventos: list[str] = []
        self._read()  # saudação
        self.cmd("qmp_capabilities")

    def _linha(self, timeout: float | None = None) -> bytes | None:
        """Uma linha do socket; None se não chegar nada em `timeout` segundos."""
        import select

        fim = time.monotonic() + (self._timeout if timeout is None else timeout)
        while b"\n" not in self._buf:
            resto = fim - time.monotonic()
            if resto <= 0 or not select.select([self._s], [], [], resto)[0]:
                if timeout is None:
                    raise QemuError("o QMP não respondeu a tempo")
                return None
            chunk = self._s.recv(65536)
            if not chunk:
                raise QemuError("o QMP fechou a ligação")
            self._buf += chunk
        linha, self._buf = self._buf.split(b"\n", 1)
        return linha

    def _read(self) -> dict:
        while True:
            msg = self._json.loads(self._linha())
            if "event" in msg:
                self.eventos = (self.eventos + [msg["event"]])[-100:]
                continue
            return msg

    def cmd(self, execute: str, **args):
        with self._lock:
            self._s.sendall(self._json.dumps({"execute": execute, "arguments": args} if args else {"execute": execute}).encode() + b"\n")
            r = self._read()
        if "error" in r:
            raise QemuError(f"{execute}: {r['error'].get('desc', r['error'])}")
        return r.get("return")

    def esquecer_evento(self, nome: str) -> None:
        with self._lock:
            self.eventos = [e for e in self.eventos if e != nome]

    def esperar_evento(self, nome: str, timeout: float = 10.0) -> bool:
        """Espera pelo evento `nome` (e tira-o da fila). False se não chegar a tempo."""
        fim = time.monotonic() + timeout
        with self._lock:
            while nome not in self.eventos:
                resto = fim - time.monotonic()
                linha = self._linha(resto) if resto > 0 else None
                if linha is None:
                    return False
                msg = self._json.loads(linha)
                if "event" in msg:
                    self.eventos = (self.eventos + [msg["event"]])[-100:]
            self.eventos.remove(nome)
            return True

    def find_type(self, tipo: str, raiz: str = "/machine", fundo: int = 4) -> str | None:
        for item in self.cmd("qom-list", path=raiz) or []:
            t = item.get("type", "")
            if t == f"child<{tipo}>":
                return f"{raiz}/{item['name']}"
        if fundo:
            for item in self.cmd("qom-list", path=raiz) or []:
                if item.get("type", "").startswith("child<"):
                    r = self.find_type(tipo, f"{raiz}/{item['name']}", fundo - 1)
                    if r:
                        return r
        return None

    def has_property(self, path: str, nome: str) -> bool:
        return any(i.get("name") == nome for i in self.cmd("qom-list", path=path) or [])

    def close(self) -> None:
        try:
            self._s.close()
        except OSError:
            pass


class QemuRunner:
    def __init__(
        self,
        flash_image: str | os.PathLike,
        qemu: str | None = None,
        on_serial: Callable[[str], None] | None = None,
        on_gpio: Callable[[GpioState, int, int], None] | None = None,
        familia: str = "esp32",
    ):
        if familia not in MAQUINAS:
            raise QemuError(f"o pcbsim ainda não simula a família {familia}")
        self.familia = familia
        self.flash_image = Path(flash_image)
        self.qemu = qemu or find_qemu()
        if not self.qemu:
            raise QemuError("QEMU da Espressif não encontrado. Corre `pcbsim instalar-qemu`.")
        self.on_serial = on_serial or (lambda line: None)
        self.tracker = GpioTracker(state=GpioState(familia=familia), on_change=on_gpio)
        self.proc: subprocess.Popen | None = None
        self.started_at = 0.0
        self._threads: list[threading.Thread] = []
        self.stderr_tail: list[str] = []
        self._tmp = tempfile.mkdtemp(prefix="pcbsim-", dir="/tmp" if os.path.isdir("/tmp") else None)
        self.serial_socket = os.path.join(self._tmp, "uart0.sock")
        # ESP32-S3: o Serial com "USB CDC On Boot" sai pelo USB-Serial-JTAG (patch do pcbsim)
        self.usb = familia == "esp32s3" and tem_usbjtag(self.qemu)
        self.usb_socket = os.path.join(self._tmp, "usb.sock")
        self._usb_sock: socket.socket | None = None
        self._lock_linhas = threading.Lock()
        self._linhas = {False: deque(maxlen=40), True: deque(maxlen=40)}  # à espera da cópia na outra porta (USB ou não)
        self._sock: socket.socket | None = None
        self.qmp_socket = os.path.join(self._tmp, "qmp.sock")
        self._qmp: Qmp | None = None
        self._gpio_path: str | None = None
        self.entradas = False  # True se este QEMU recebe entradas (patch do pcbsim)
        self.adc = False  # True se este QEMU tem o ADC do pcbsim (analogRead)
        self.niveis_iniciais: dict[int, int] = {}  # GPIO -> nível, aplicado antes de o firmware arrancar
        self.adc_inicial: dict[int, float] = {}  # GPIO -> tensão (V)
        self.i2c = False  # True se este QEMU tem o ecrã e o sensor I2C do pcbsim
        self.i2c_inicial: dict[str, dict] = {}  # "ecra"/"sensor" -> {ativo, endereco, temperatura_c, humidade}
        self.ina = False  # True se este QEMU tem os INA226 do pcbsim (I2C0)
        self.ina_inicial: dict[int, dict] = {}  # índice -> {ativo, endereco, shunt_v, bus_v}
        # ESP32-S3: ADC isolado no GP-SPI2 e nó CAN do pcbsim (patch do QEMU)
        self.amc = False
        self.amc_inicial: dict = {}  # {"ativo", "drdy", "ain_uv": [ch0, ch1, ch2]}
        self.can = False
        self.can_inicial: dict = {}  # {"ativo", "periodicos": ["100#01@50", ...]}
        # Modo por passos (relógio do pcbsim no QEMU): o QEMU para sozinho no fim de cada
        # passo de tempo virtual e a simulação corre aí os modelos de fora do chip.
        self.passo_s: float | None = None  # pedido antes de start(); None = tempo real
        self.icount = False  # -icount: o mesmo resultado em todas as corridas (mais lento)
        self.passos = False  # ficou ativo (o QEMU tem o relógio do pcbsim)
        self.t_virtual = 0.0  # tempo virtual da última paragem (s)
        self.paragens = 0  # paragens já vistas no registo do QEMU
        self.perfil = {"cont": 0.0, "ate_stop": 0.0, "rasto": 0.0, "passos": 0}  # s acumulados por parte do passo
        self._cond_passo = threading.Condition()
        self.em_reset = False  # EN a 0 ou brownout: o chip está parado
        self.escritas_mmio = 0  # escritas do firmware em registos (todas), vistas no rasto

    def command(self) -> list[str]:
        return [
            self.qemu,
            "-machine", MAQUINAS[self.familia][0],
            "-display", "none",
            "-monitor", "none",
            # A UART0 vai para um socket: o QEMU espera pela ligação antes de
            # arrancar, por isso não se perde nada da saída inicial.
            "-serial", f"unix:{self.serial_socket},server=on,wait=on",
            *(["-chardev", f"socket,id=pcbsim-usb,path={self.usb_socket},server=on,wait=off"] if self.usb else []),
            "-nic", "none",
            "-drive", f"file={self.flash_image},if=mtd,format=raw",
            *self._efuse_args(),
            "-global", f"driver={MAQUINAS[self.familia][2]},property=wdt_disable,value=true",
            "-trace", "memory_region_ops_write",
            # Com -icount o relógio virtual anda com as instruções: duas corridas iguais dão o
            # mesmo resultado (shift=2: 4 ns por instrução, ~240 MHz; sleep=off: sem esperas).
            *(["-icount", "shift=2,sleep=off"] if self.icount and tem_relogio(self.qemu) else []),
            # Começa parado: liga-se o QMP, põem-se os níveis das entradas e só então arranca.
            "-S",
            "-qmp", f"unix:{self.qmp_socket},server=on,wait=off",
        ]

    def _efuse_args(self) -> list[str]:
        if self.familia != "esp32s3":
            return []
        f = efuse_s3(os.path.join(self._tmp, "efuse.bin"))
        return ["-drive", f"file={f},if=none,format=raw,id=efuse", "-global", "driver=nvram.esp32s3.efuse,property=drive,value=efuse"]

    def start(self) -> None:
        self.proc = subprocess.Popen(
            self.command(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            bufsize=1,
            text=True,
            errors="replace",
        )
        self._vigia_proc = self._vigia(self.proc.pid)
        self._sock = self._connect_serial()
        if self.usb:
            self._usb_sock = self._connect_serial(caminho=self.usb_socket)
        try:
            self._qmp = Qmp(self.qmp_socket)
            self._gpio_path = self._qmp.find_type(MAQUINAS[self.familia][1])
            self.entradas = bool(self._gpio_path) and self._qmp.has_property(self._gpio_path, "pcbsim-in")
            if self.entradas and self.familia == "esp32s3":
                self.entradas = self._s3_le_entradas()
            # O ADC (bloco SENS): no S3 só com o QEMU que já tem a região "sens-s3".
            self.adc = bool(self._gpio_path) and self._qmp.has_property(self._gpio_path, "pcbsim-adc")
            if self.adc and self.familia == "esp32s3":
                self.adc = self._qmp.has_property(self._gpio_path, "esp32.gpio.sens-s3[0]")
            if self.entradas and self.niveis_iniciais:
                self.set_inputs(self.niveis_iniciais)
            if self.adc and self.adc_inicial:
                self.set_adc(self.adc_inicial)
            self._i2c_paths = {}
            for tipo, nome in (("ecra", "pcbsim-ecra"), ("sensor", "pcbsim-sensor")):
                caminho = f"{self._gpio_path.rsplit('/', 1)[0]}/{nome}" if self._gpio_path else ""
                if caminho and self._qom_existe(caminho) and self._qmp.has_property(caminho, "pcbsim-ativo"):
                    self._i2c_paths[tipo] = caminho
            self.i2c = len(self._i2c_paths) == 2
            for tipo, cfg in self.i2c_inicial.items():
                self.set_i2c(tipo, **cfg)
            self.ina = bool(self._gpio_path) and self._qom_existe(self._ina_path(0))
            for i, cfg in self.ina_inicial.items():
                self.set_ina(i, **cfg)
            if self.familia == "esp32s3":
                self.amc = self._qmp.has_property("/machine/soc/pcbsim-amc", "pcbsim-ativo") if self._qom_existe("/machine/soc/pcbsim-amc") else False
                self.can = self._qmp.has_property("/machine/soc/pcbsim-can", "pcbsim-ativo") if self._qom_existe("/machine/soc/pcbsim-can") else False
                if self.amc and self.amc_inicial:
                    self.set_amc(**self.amc_inicial)
                if self.can and self.can_inicial:
                    self.set_can(**self.can_inicial)
            self.passos = bool(self.passo_s) and self._qom_existe(RELOGIO)
            self.tracker.por_passos = self.passos
            if self.passos:
                # Fica parado: quem corre o firmware é avancar(), um passo de cada vez.
                self._qmp.cmd("qom-set", path=RELOGIO, property="passo-ns", value=max(1000, round(self.passo_s * 1e9)))
            else:
                self._qmp.cmd("cont")
        except (OSError, QemuError) as e:
            self.stop()
            raise QemuError(f"não consegui falar com o QEMU (QMP): {e}") from e
        self.started_at = time.monotonic()
        t1 = threading.Thread(target=self._read_serial, daemon=True)
        t2 = threading.Thread(target=self._read_trace, daemon=True)
        self._threads = [t1, t2]
        if self._usb_sock is not None:
            self._threads.append(threading.Thread(target=self._read_serial, args=(self._usb_sock,), daemon=True))
        for t in self._threads:
            t.start()

    def _s3_le_entradas(self) -> bool:
        """O bloco GPIO do S3 herda as propriedades do pcbsim, mas o GPIO_IN só as lê com
        o patch do S3 (QEMU compilado depois desta versão). Experimenta com o chip parado."""
        assert self._qmp is not None
        try:
            for prop, val in (("pcbsim-in", 1 << 4), ("pcbsim-mask", 1 << 4)):
                self._qmp.cmd("qom-set", path=self._gpio_path, property=prop, value=val)
            txt = self._qmp.cmd("human-monitor-command", **{"command-line": "xp /1wx 0x6000403c"})
            ok = int(txt.split()[-1], 16) & (1 << 4) != 0
        except (QemuError, ValueError, IndexError):
            ok = False
        for prop in ("pcbsim-in", "pcbsim-mask"):
            self._qmp.cmd("qom-set", path=self._gpio_path, property=prop, value=0)
        return ok

    @staticmethod
    def _vigia(pid: int) -> "subprocess.Popen | None":
        """Se o pcbsim morrer sem arrumar (kill, crash), o QEMU não fica órfão."""
        if os.name != "posix":
            return None
        script = f"while kill -0 {os.getpid()} 2>/dev/null; do sleep 1; done; kill {pid} 2>/dev/null; sleep 3; kill -9 {pid} 2>/dev/null"
        try:
            return subprocess.Popen(
                ["/bin/sh", "-c", script],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            )
        except OSError:
            return None

    def set_inputs(self, niveis: dict[int, int]) -> bool:
        """Nível imposto de fora em cada GPIO de entrada (os outros seguem o pull-up)."""
        if not self.entradas or self._qmp is None:
            return False
        v = m = v1 = m1 = 0
        for g, n in niveis.items():
            if 0 <= g < 32:
                m |= 1 << g
                v |= (1 << g) if n else 0
            elif 32 <= g < 54:
                m1 |= 1 << (g - 32)
                v1 |= (1 << (g - 32)) if n else 0
        for prop, val in (("pcbsim-in", v), ("pcbsim-mask", m), ("pcbsim-in1", v1), ("pcbsim-mask1", m1)):
            self._qmp.cmd("qom-set", path=self._gpio_path, property=prop, value=val)
        return True

    def set_adc(self, tensoes: dict[int, float]) -> bool:
        """Tensão (V) em cada pino com ADC; o firmware lê-a com analogRead."""
        if not self.adc or self._qmp is None:
            return False
        txt = ",".join(f"{g}={max(0, round(v * 1000))}" for g, v in sorted(tensoes.items()) if 0 <= g < 40)  # ESP_GPIO_MAX_PINS
        self._qmp.cmd("qom-set", path=self._gpio_path, property="pcbsim-adc", value=txt)
        return True

    def set_i2c(self, tipo: str, ativo: bool | None = None, endereco: int | None = None,
                temperatura_c: float | None = None, humidade: float | None = None) -> bool:
        """Ecrã ("ecra") ou sensor ("sensor") no I2C0: presente, endereço e valores medidos."""
        caminho = getattr(self, "_i2c_paths", {}).get(tipo)
        if not self.i2c or self._qmp is None or not caminho:
            return False
        if endereco is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-endereco", value=int(endereco))
        if ativo is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-ativo", value=bool(ativo))
        if temperatura_c is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-temperatura", value=round(temperatura_c * 1000))
        if humidade is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-humidade", value=round(humidade * 1000))
        return True

    def _ina_path(self, i: int) -> str:
        return f"{self._gpio_path.rsplit('/', 1)[0]}/pcbsim-ina226-{i}"

    def set_ina(self, i: int, ativo: bool | None = None, endereco: int | None = None,
                shunt_v: float | None = None, bus_v: float | None = None) -> bool:
        """INA226 n.º `i` no I2C0: com alimentação, endereço, e as tensões entre IN+ e IN− e no VBUS (V)."""
        if not self.ina or self._qmp is None:
            return False
        limita = lambda x: max(-2**31, min(2**31 - 1, round(x)))  # noqa: E731
        for prop, v in (("endereco", endereco), ("shunt-nv", None if shunt_v is None else limita(shunt_v * 1e9)),
                        ("bus-uv", None if bus_v is None else limita(bus_v * 1e6)), ("ativo", ativo)):  # o ativo no fim: já com as tensões
            if v is not None:
                self._qmp.cmd("qom-set", path=self._ina_path(i), property=f"pcbsim-{prop}", value=v)
        return True

    def _qom_existe(self, caminho: str) -> bool:
        pai, nome = caminho.rsplit("/", 1)
        try:
            return any(i.get("name") == nome for i in self._qmp.cmd("qom-list", path=pai) or [])
        except QemuError:
            return False

    def set_amc(self, ativo: bool | None = None, drdy: int | None = None, ain_uv: list | None = None) -> bool:
        """ADC isolado (AMC131M03) no GP-SPI2 do S3: ligado, GPIO do /DRDY e tensão em cada entrada (µV)."""
        if not self.amc or self._qmp is None:
            return False
        caminho = "/machine/soc/pcbsim-amc"
        if drdy is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-drdy", value=int(drdy))
        for ch, uv in enumerate(ain_uv or []):
            if uv is not None:
                self._qmp.cmd("qom-set", path=caminho, property=f"pcbsim-ain{ch}-uv", value=int(max(-2**31, min(2**31 - 1, round(uv)))))
        if ativo is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-ativo", value=bool(ativo))
        return True

    def set_can(self, ativo: bool | None = None, periodicos: list[str] | None = None) -> bool:
        """Nó CAN do pcbsim: ligado ao barramento e mensagens periódicas ("100#01@50")."""
        if not self.can or self._qmp is None:
            return False
        caminho = "/machine/soc/pcbsim-can"
        if periodicos is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-periodicos", value=";".join(periodicos))
        if ativo is not None:
            self._qmp.cmd("qom-set", path=caminho, property="pcbsim-ativo", value=bool(ativo))
        return True

    def can_enviar(self, frame: str) -> bool:
        if not self.can or self._qmp is None:
            return False
        self._qmp.cmd("qom-set", path="/machine/soc/pcbsim-can", property="pcbsim-enviar", value=frame)
        return True

    def can_recebidas(self) -> list[tuple[int, str, str]]:
        """Mensagens que o firmware enviou desde a última leitura: (t_ms, id, dados em hex)."""
        if not self.can or self._qmp is None:
            return []
        txt = self._qmp.cmd("qom-get", path="/machine/soc/pcbsim-can", property="pcbsim-recebidas") or ""
        out = []
        for item in txt.split(";"):
            if ":" in item and "#" in item:
                t, resto = item.split(":", 1)
                ident, dados = resto.split("#", 1)
                out.append((int(t), ident, dados))
        return out

    def ler_ecra(self, versao_vista: int = -1) -> tuple[dict, bytes | None] | None:
        """Estado do ecrã e a imagem (1024 bytes), só se mudou desde `versao_vista`."""
        caminho = getattr(self, "_i2c_paths", {}).get("ecra")
        if not self.i2c or self._qmp is None or not caminho:
            return None
        txt = self._qmp.cmd("qom-get", path=caminho, property="pcbsim-estado")
        estado = {k: int(v) for k, v in (x.split("=") for x in txt.split(","))}
        if estado["versao"] == versao_vista:
            return estado, None
        img = bytes.fromhex(self._qmp.cmd("qom-get", path=caminho, property="pcbsim-imagem"))
        return estado, img

    def reset(self) -> None:
        """Botão de reset (EN): reinicia o chip, como na placa."""
        if self._qmp is not None:
            self.em_reset = False
            self._qmp.cmd("system_reset")
            self.tracker.reiniciar()
            if not self.passos:  # no modo por passos é o próximo avancar() que o põe a correr
                self._qmp.cmd("cont")

    def hold_reset(self) -> None:
        """EN a 0: o chip para e os pinos ficam soltos (saídas desligadas) até se largar."""
        if self._qmp is None:
            return
        self.em_reset = True
        if not self.passos:  # no modo por passos o QEMU já está parado, no fim de um passo
            self._qmp.cmd("stop")
            time.sleep(0.1)  # deixar chegar o rasto das escritas feitas antes de parar
        self.tracker.write(GPIO_ENABLE, 0)
        self.tracker.write(GPIO_ENABLE1, 0)

    def avancar(self, timeout: float = 30.0) -> bool:
        """Modo por passos: deixa o firmware correr até à próxima paragem do relógio.

        Volta com o QEMU parado, com `t_virtual` no tempo dessa paragem e com o rasto
        dos GPIO já lido até lá. False se o QEMU terminou ou não parou a tempo.
        """
        if not self.passos or self._qmp is None or not self.running():
            return False
        alvo = self.paragens + 1
        pf, t0 = self.perfil, time.perf_counter()
        self._qmp.esquecer_evento("STOP")
        self._qmp.cmd("cont")
        t1 = time.perf_counter()
        if not self._qmp.esperar_evento("STOP", timeout):
            return False
        t2 = time.perf_counter()
        with self._cond_passo:
            self._cond_passo.wait_for(lambda: self.paragens >= alvo or not self.running(), timeout)
            ok = self.paragens >= alvo
        if "RESET" in self._qmp.eventos:
            self._qmp.esquecer_evento("RESET")
            # O firmware reiniciou o chip: no modelo do S3 os registos voltam a zero; no do ESP32 clássico
            # ficam (como no chip, em que o esp_restart só reinicia os núcleos).
            if self.tracker.state.familia == "esp32s3":
                self.tracker.reiniciar()
        self.tracker.tempo(self.t_virtual)
        t3 = time.perf_counter()
        # Onde vai o tempo de cada passo (`pcbsim simular --perfil`).
        pf["cont"] += t1 - t0
        pf["ate_stop"] += t2 - t1
        pf["rasto"] += t3 - t2
        pf["passos"] += 1
        return ok

    def _connect_serial(self, timeout: float = 10.0, caminho: str | None = None) -> socket.socket:
        caminho = caminho or self.serial_socket
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc and self.proc.poll() is not None:
                err = self.proc.stderr.read() if self.proc.stderr else ""
                raise QemuError(f"o QEMU terminou ao arrancar: {err.strip()[-2000:]}")
            if os.path.exists(caminho):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    s.connect(caminho)
                    return s
                except OSError:
                    s.close()
            time.sleep(0.02)
        self.stop()
        raise QemuError("o QEMU não abriu a porta série a tempo")

    def _read_serial(self, sock: socket.socket | None = None) -> None:
        sock = sock or self._sock
        assert sock
        buf = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except OSError:
                break
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                self._linha(sock is self._usb_sock, line)
        if buf:
            self._linha(sock is self._usb_sock, buf)

    def _linha(self, usb: bool, dados: bytes) -> None:
        """Uma linha da porta série. No S3 a ROM e o `abort` escrevem na UART0 e no USB: a segunda cópia não se mostra."""
        texto = dados.decode("utf-8", "replace").rstrip("\r")
        if self.usb and texto.strip():
            with self._lock_linhas:
                outra, minha = self._linhas[not usb], self._linhas[usb]
                if texto in outra:
                    while outra.popleft() != texto:  # as anteriores já não vão aparecer deste lado
                        pass
                    return
                minha.append(texto)
        self.on_serial(texto)

    def send_serial(self, data: bytes) -> None:
        if self._sock:
            self._sock.sendall(data)

    def _read_trace(self) -> None:
        assert self.proc and self.proc.stderr
        for line in self.proc.stderr:
            if line.startswith("memory_region_ops_write"):
                self.escritas_mmio += 1
                if line.endswith("'esp32.gpio'\n"):  # filtro rápido antes da regex
                    self.tracker.feed_line(line)
                elif line.endswith("ledc'\n"):  # o do patch (pcbsim_ledc.c) ou o do QEMU oficial
                    self.tracker.feed_ledc(line, self.t_virtual if self.passos else self.elapsed())
                elif " addr 0x60009" in line:
                    self.tracker.feed_iomux(line)
                elif line.endswith("twai'\n"):
                    self.tracker.feed_twai(line)
            elif line.startswith("pcbsim-passo "):
                # Paragem do relógio: tudo o que o firmware escreveu antes já passou por aqui.
                try:
                    _, n, ns = line.split()
                    with self._cond_passo:
                        self.paragens, self.t_virtual = int(n), int(ns) / 1e9
                        self._cond_passo.notify_all()
                except ValueError:
                    pass
            else:
                self.stderr_tail = (self.stderr_tail + [line.rstrip()])[-20:]
        with self._cond_passo:
            self._cond_passo.notify_all()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        if self._qmp is not None:
            self._qmp.close()
            self._qmp = None
        vigia = getattr(self, "_vigia_proc", None)
        if vigia is not None and vigia.poll() is None:
            vigia.kill()
            vigia.wait()
        if self._usb_sock:
            try:
                self._usb_sock.close()
            except OSError:
                pass
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
        shutil.rmtree(self._tmp, ignore_errors=True)

    def elapsed(self) -> float:
        return time.monotonic() - self.started_at if self.started_at else 0.0
