"""Renode: o segundo motor de emulação do pcbsim, para os STM32 (o QEMU fica para o ESP32).

`RenodeRunner` tem a interface do `qemu.QemuRunner` que a `Simulacao` usa (relógio por
passos, GPIO, entradas, série, reset). O Renode corre como outro processo, com o monitor
num porto TCP (`renode -P <porto> --disable-gui`), como no teste do Mac
(`scripts/teste-renode/`, Renode 1.17.1: 1,8 a 2,4 ms por passo de 1 ms).

- Plataforma: a `.repl` do CPU da família (`FAMILIAS`), o firmware é o ELF do PlatformIO
  (`sysbus LoadELF`), sem imagem de flash.
- Relógio: cada `avancar()` é um `emulation RunFor` de um passo (1 ms por omissão).
  O SysTick do Renode não segue o RCC: põe-se a frequência do núcleo com
  `sysbus.nvic Frequency` (`relogio_hz`, por omissão o relógio máximo da família; o teste
  do Mac precisou de 168 MHz no F407 com o core Arduino).
- Saídas: depois de cada passo leem-se o MODER/ODR (CRL/CRH/ODR no F1) de cada porto
  usado, no mesmo pedido que o `RunFor` (um só vaivém no monitor). Um pino em função
  alternativa (UART, PWM de um timer) não conta como saída GPIO.
- Entradas: `sysbus.gpioPortX OnGPIO <pino> true|false`. Um pino de entrada que o
  circuito não impõe segue o pull-up/pull-down configurado pelo firmware (PUPDR).
- Série: cada USART/UART que existir na plataforma escreve para um ficheiro, lido por
  um fio (`CreateFileBackend`).

GPIO do pcbsim num STM32: porto·16 + pino (PA0 = 0, PB0 = 16, PC13 = 45); o nome
`PC13` vem de `board.nome_gpio`.

Dois núcleos (STM32H745/H747, família "stm32h745"): o M7 corre o ELF dado e, se houver
um `cm4.elf` ao lado (ou `elf_m4`), um Cortex-M4 junta-se à plataforma com o seu NVIC
(`REPL_M4`). Os GPIO são os mesmos para os dois núcleos (lidos pelos registos).
Confirmado no Mac com o Renode 1.17.1: `scripts/teste-renode-h745/`.

Confirmado também que a `.repl` de cada família carrega, com o GPIO nos endereços de
`FAMILIAS`. Firmware só correu no F4 e no H745; falta confirmar os `usartN` nas outras.
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .qemu import GpioState, GpioTracker, QemuError

# família -> (plataforma do Renode, endereço do GPIOA, distância entre portos, tipo de GPIO, relógio por omissão em Hz)
# Endereços dos manuais de referência (RM0090 F4, RM0008 F1, RM0091 F0, RM0385 F7, RM0444 G0,
# RM0433 H7, RM0367 L0, RM0038 L1, RM0438 L5). O relógio é o máximo de cada família.
FAMILIAS: dict[str, tuple[str, int, int, str, int]] = {
    "stm32f0": ("platforms/cpus/stm32f072.repl", 0x48000000, 0x400, "v2", 48_000_000),
    "stm32f1": ("platforms/cpus/stm32f103.repl", 0x40010800, 0x400, "f1", 72_000_000),
    "stm32f4": ("platforms/cpus/stm32f4.repl", 0x40020000, 0x400, "v2", 168_000_000),
    "stm32f7": ("platforms/cpus/stm32f746.repl", 0x40020000, 0x400, "v2", 216_000_000),
    "stm32g0": ("platforms/cpus/stm32g0.repl", 0x50000000, 0x400, "v2", 64_000_000),
    "stm32h7": ("platforms/cpus/stm32h743.repl", 0x58020000, 0x400, "v2", 480_000_000),
    # H745/H747/H755/H757: o Cortex-M7 do stm32h747.repl e, com o ELF do M4, a REPL_M4.
    "stm32h745": ("platforms/cpus/stm32h747.repl", 0x58020000, 0x400, "v2", 480_000_000),
    "stm32l0": ("platforms/cpus/stm32l072.repl", 0x50000000, 0x400, "v2", 32_000_000),
    "stm32l1": ("platforms/cpus/stm32l151.repl", 0x40020000, 0x400, "v2", 32_000_000),
    "stm32l5": ("platforms/cpus/stm32l552.repl", 0x42020000, 0x400, "v2", 110_000_000),
}
# Dois núcleos (H745/H747): o Renode só traz o M7. Junta-se um Cortex-M4 com o seu NVIC,
# visível só para ele; o NVIC do M7 passa também a ser só do M7 (um registo global tapa os
# por núcleo). Variante "por_nucleo" do scripts/teste-renode-h745, confirmada no Mac com o Renode 1.17.1.
DOIS_NUCLEOS = {"stm32h745": {"relogio_m4_hz": 240_000_000, "vtor_m4": 0x08100000}}
REPL_M4 = """using "{base}"

nvic: @ sysbus new Bus.BusPointRegistration {{ address: 0xE000E000; cpu: cpu }}

cpu2: CPU.CortexM @ sysbus
    cpuType: "cortex-m4"
    nvic: nvic2
    cpuId: 1

nvic2: IRQControllers.NVIC @ sysbus new Bus.BusPointRegistration {{ address: 0xE000E000; cpu: cpu2 }}
    systickFrequency: {relogio}
    -> cpu2@0
"""
# ADC: o Renode não tem ADC no stm32f4.repl; junta-se o STM32_ADC (registos SR/CR1/CR2/
# SQR/DR do F2/F4/F7, conversão por SWSTART) no endereço do ADC1. A tensão entra com
# `FeedSample <valor> <canal> -1` (valor bruto de 12 bits, repetido até mudar).
# Canais do ADC1 do F407 (RM0090; PinMap_ADC do stm32duino): PA0-7 = IN0-7, PB0/PB1 =
# IN8/IN9, PC0-5 = IN10-15. As outras famílias ainda não (outros modelos de ADC no Renode).
ADC_VREF_V = 3.3  # VDDA/VREF+ suposto
ADC_STM32 = {
    "stm32f4": {
        "nome": "adc1",
        "repl": "adc1: Analog.STM32_ADC @ sysbus 0x40012000\n    IRQ -> nvic@18\n",
        "canais": {**{g: g for g in range(8)}, 16: 8, 17: 9, **{32 + i: 10 + i for i in range(6)}},
        "texto": "PA0-PA7, PB0, PB1, PC0-PC5",
    },
}


def adc_gpio(familia: str) -> tuple[int, ...]:
    """GPIO com ADC que o Renode lê nesta família (vazio se ainda não há)."""
    return tuple(sorted(ADC_STM32.get(familia, {}).get("canais", {})))


ELF_M4 = "cm4.elf"  # o ELF do Cortex-M4 fica ao lado do do M7 (cli._build_flash)
PORTOS = "ABCDEFGHIJK"
UARTS = ("usart1", "usart2", "usart3", "uart4", "uart5", "usart6", "uart7", "uart8", "lpuart1")
PROMPT = re.compile(rb"\((?:monitor|machine-\d+)\) ?$")
PROMPT_EM = re.compile(rb"\((?:monitor|machine-\d+)\) ")  # o prompt no meio do que chega
CANDIDATOS = [
    "/Applications/Renode.app/Contents/MacOS/macos_run.command",
    "/Applications/Renode.app/Contents/MacOS/renode",
    "/opt/homebrew/bin/renode",
    "/usr/local/bin/renode",
]


def e_stm32(familia: str | None) -> bool:
    return bool(familia) and familia in FAMILIAS


def encontrar() -> list[str] | None:
    """Comando para correr o Renode: `PCBSIM_RENODE`/`RENODE`, o PATH, a app no Mac
    (ou dentro do NeoSim.app, em `Resources/ferramentas/renode`)."""
    for var in ("PCBSIM_RENODE", "RENODE"):
        if os.environ.get(var):
            c = os.environ[var]
            return ["sh", c] if c.endswith(".command") else [c]
    try:
        from .app_mac import recursos

        r = recursos()
        if r is not None:
            for c in (r / "ferramentas" / "renode" / "renode", r / "ferramentas" / "renode" / "macos_run.command"):
                if c.exists():
                    return ["sh", str(c)] if c.suffix == ".command" else [str(c)]
    except Exception:  # noqa: BLE001 — fora da app
        pass
    no_path = shutil.which("renode")
    if no_path:
        return [no_path]
    for c in CANDIDATOS:
        if Path(c).exists():
            return ["sh", c] if c.endswith(".command") else [c]
    return None


def porto_pino(g: int) -> tuple[str, int]:
    return PORTOS[g // 16], g % 16


class Monitor:
    """O monitor do Renode por TCP. `lote` manda vários comandos de uma vez e devolve as
    respostas pela mesma ordem (um vaivém só)."""

    def __init__(self, porto: int, espera: float = 60.0, sock: socket.socket | None = None):
        if sock is None:
            fim = time.monotonic() + espera
            while True:
                try:
                    sock = socket.create_connection(("127.0.0.1", porto), timeout=5)
                    break
                except OSError:
                    if time.monotonic() > fim:
                        raise
                    time.sleep(0.2)
        self.s = sock
        self.s.settimeout(120)
        self._resto = b""
        self._ler()  # boas-vindas e prompt

    def _ler(self) -> str:
        """Texto até ao próximo prompt; o que vem depois dele (com vários comandos de uma vez,
        o eco do seguinte) fica para a próxima leitura."""
        buf = self._resto
        while True:
            limpo = re.sub(rb"\x1b\[[0-9;]*[A-Za-z]|\xff[\xfb-\xfe].|\r", b"", buf)
            m = PROMPT_EM.search(limpo)
            if m is not None:
                self._resto = limpo[m.end():]
                return limpo[: m.start()].decode("utf-8", "replace")
            parte = self.s.recv(65536)
            if not parte:
                self._resto = b""
                return limpo.decode("utf-8", "replace")
            buf = limpo + parte

    def lote(self, cmds: list[str]) -> list[str]:
        self.s.sendall("".join(c + "\n" for c in cmds).encode())
        out = []
        for c in cmds:
            resp = self._ler()
            linhas = [x for x in resp.splitlines() if x.strip() and x.strip() != c and not PROMPT.search(x.strip().encode())]
            out.append("\n".join(linhas).strip())
        return out

    def cmd(self, c: str) -> str:
        return self.lote([c])[0]

    def close(self) -> None:
        try:
            self.s.close()
        except OSError:
            pass


def _hex(resp: str) -> int | None:
    m = re.search(r"0x[0-9a-fA-F]+", resp)
    return int(m.group(0), 16) if m else None


def _ns(passo_s: float) -> str:
    """Tempo no formato do Renode (hh:mm:ss.fffffff)."""
    total = round(passo_s * 1e7)  # unidades de 100 ns
    s, frac = divmod(total, 10_000_000)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h:02d}:{m:02d}:{s:02d}.{frac:07d}"


@dataclass
class GpioStateStm32(GpioState):
    """Saídas de um STM32: bit `porto·16 + pino` em `saidas` e `nivel_out`."""

    saidas: int = 0
    nivel_out: int = 0

    def level(self, gpio: int) -> int:
        return (self.nivel_out >> gpio) & 1

    def is_output(self, gpio: int) -> bool:
        return bool((self.saidas >> gpio) & 1)


class RenodeRunner:
    passos = True
    entradas = True
    adc = i2c = amc = can = icount = usb = False

    def __init__(self, elf: str | os.PathLike, familia: str, gpios: list[int] | None = None,
                 on_serial: Callable[[str], None] | None = None, on_gpio: Callable[[GpioState, int, int], None] | None = None,
                 renode: list[str] | None = None, relogio_hz: int | None = None, elf_m4: str | os.PathLike | None = None):
        if familia not in FAMILIAS:
            raise QemuError(f"o pcbsim ainda não simula a família {familia}")
        self.familia = familia
        self.elf = Path(elf)
        # Dois núcleos: o ELF do M4 dado ou o cm4.elf ao lado do do M7; sem ele só corre o M7.
        m4 = Path(elf_m4) if elf_m4 else self.elf.with_name(ELF_M4)
        self.elf_m4 = m4 if familia in DOIS_NUCLEOS and m4.exists() and m4 != self.elf else None
        self.renode = renode or encontrar()
        if not self.renode:
            raise QemuError("Renode não encontrado. No Mac: descarrega o renode-<versão>.osx-arm64-portable.dmg em "
                            "https://github.com/renode/renode/releases e arrasta-o para Aplicações (ou PCBSIM_RENODE=<caminho>).")
        self.plataforma, self.base, self.passo_porto, self.tipo, relogio = FAMILIAS[familia]
        self.relogio_hz = relogio_hz or relogio
        self.portos = sorted({porto_pino(g)[0] for g in (gpios or [])}) or list("ABC")
        self.on_serial = on_serial or (lambda linha: None)
        self.tracker = GpioTracker(state=GpioStateStm32(), on_change=on_gpio)
        self.passo_s: float | None = 0.001
        self.t_virtual = 0.0
        self.em_reset = False
        self.niveis_iniciais: dict[int, int] = {}
        self.adc_inicial = self.i2c_inicial = self.amc_inicial = self.can_inicial = self.ina_inicial = None
        self.proc: subprocess.Popen | None = None
        self.mon: Monitor | None = None
        self.stderr_tail: list[str] = []
        self.uarts: list[str] = []
        self._impostos: dict[int, int] = {}  # GPIO -> nível que o circuito impõe
        self._enviados: dict[int, bool] = {}  # o que o Renode tem em cada entrada
        self._pull: dict[str, int] = {}  # porto -> PUPDR
        self.adc = familia in ADC_STM32 and self.elf_m4 is None
        self._adc_enviado: dict[int, int] = {}  # canal -> valor bruto no Renode
        self._adc_tensoes: dict[int, float] = {}
        self._dir = Path(tempfile.mkdtemp(prefix="pcbsim-renode-"))
        self._parar = False
        self._lock = threading.Lock()
        self.started_at = 0.0

    # --- arranque ---------------------------------------------------------------------
    def _registo(self, linha: str) -> None:
        self.stderr_tail = (self.stderr_tail + [linha])[-50:]

    def start(self) -> None:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            porto = s.getsockname()[1]
        try:
            ajuda = subprocess.run(self.renode + ["--help"], capture_output=True, text=True, timeout=60, check=False).stdout
        except (OSError, subprocess.TimeoutExpired):
            ajuda = ""
        sem_janela = "--disable-gui" if "--disable-gui" in ajuda else "--disable-xwt"
        self.proc = subprocess.Popen(self.renode + [sem_janela, "-P", str(porto)], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
        threading.Thread(target=self._ler_saida, daemon=True).start()
        try:
            self.mon = Monitor(porto)
            self._configurar()
        except Exception as e:
            self.stop()
            raise QemuError(f"o Renode não arrancou: {e}\n" + "\n".join(self.stderr_tail[-10:])) from e
        self.started_at = time.monotonic()

    def _configurar(self) -> None:
        plataforma = self.plataforma
        if self.elf_m4 is not None:
            d = DOIS_NUCLEOS[self.familia]
            plataforma = self._dir / "dois-nucleos.repl"
            plataforma.write_text(REPL_M4.format(base=self.plataforma, relogio=d["relogio_m4_hz"]), encoding="utf-8")
        elif self.adc:
            plataforma = self._dir / "com-adc.repl"
            plataforma.write_text(f'using "{self.plataforma}"\n\n' + ADC_STM32[self.familia]["repl"], encoding="utf-8")
        r = self.mon.lote(["mach create", f"machine LoadPlatformDescription @{plataforma}", f"sysbus LoadELF @{self.elf}",
                           f"sysbus.nvic Frequency {self.relogio_hz}"])
        for c, resp in zip(("plataforma", "firmware"), r[1:3]):
            if re.search(r"error|could not|no such", resp, re.I):
                raise QemuError(f"{c}: {resp[:300]}")
        if self.elf_m4 is not None:
            r = self.mon.lote(self._cmds_m4())
            if re.search(r"error|could not|no such", r[0], re.I):
                raise QemuError(f"firmware do Cortex-M4: {r[0][:300]}")
        for u in UARTS:
            ficheiro = self._dir / f"{u}.txt"
            resp = self.mon.cmd(f"sysbus.{u} CreateFileBackend @{ficheiro} true")
            if not re.search(r"error|no such|could not|not found", resp, re.I):
                self.uarts.append(u)
                threading.Thread(target=self._ler_uart, args=(ficheiro,), daemon=True).start()
        self._ler_pull()
        self.set_inputs(self.niveis_iniciais)
        if self.adc and self.adc_inicial:
            self.set_adc(self.adc_inicial)

    def _cmds_m4(self) -> list[str]:
        """Carrega o ELF do M4 no cpu2 (o PC e a pilha vêm da tabela de vetores no banco 2
        da flash) e põe o SysTick dele no relógio do M4."""
        d = DOIS_NUCLEOS[self.familia]
        return [f"sysbus LoadELF @{self.elf_m4} false cpu2", f"cpu2 VectorTableOffset {d['vtor_m4']:#x}",
                f"sysbus.nvic2 Frequency {d['relogio_m4_hz']}"]

    def _ler_saida(self) -> None:
        for linha in iter(self.proc.stdout.readline, b""):
            self._registo(linha.decode("utf-8", "replace").rstrip())

    def _ler_uart(self, ficheiro: Path) -> None:
        resto = ""
        pos = 0
        while not self._parar:
            try:
                with open(ficheiro, "rb") as f:
                    f.seek(pos)
                    novo = f.read()
            except OSError:
                novo = b""
            if novo:
                pos += len(novo)
                resto += novo.decode("utf-8", "replace")
                *linhas, resto = resto.split("\n")
                for linha in linhas:
                    self.on_serial(linha.rstrip("\r"))
            else:
                time.sleep(0.02)

    # --- passos -----------------------------------------------------------------------
    def _leituras(self) -> list[str]:
        cmds = []
        for p in self.portos:
            base = self.base + PORTOS.index(p) * self.passo_porto
            if self.tipo == "f1":
                cmds += [f"sysbus ReadDoubleWord {base:#x}", f"sysbus ReadDoubleWord {base + 4:#x}", f"sysbus ReadDoubleWord {base + 0xC:#x}"]
            else:
                cmds += [f"sysbus ReadDoubleWord {base:#x}", f"sysbus ReadDoubleWord {base + 0x14:#x}"]
        return cmds

    def _aplicar_leituras(self, resp: list[str]) -> None:
        st: GpioStateStm32 = self.tracker.state
        saidas, nivel = st.saidas, st.nivel_out
        k = 0
        for p in self.portos:
            i0 = PORTOS.index(p) * 16
            if self.tipo == "f1":
                crl, crh, odr = (_hex(x) for x in resp[k:k + 3])
                k += 3
                if None in (crl, crh, odr):
                    continue
                cfg = crl | (crh << 32)
                # MODE != 00 e CNF de saída "geral" (CNF1 = 0): saída GPIO; CNF1 = 1 é função alternativa.
                modo = [((cfg >> (4 * n)) & 3) != 0 and not ((cfg >> (4 * n + 3)) & 1) for n in range(16)]
            else:
                moder, odr = (_hex(x) for x in resp[k:k + 2])
                k += 2
                if None in (moder, odr):
                    continue
                modo = [((moder >> (2 * n)) & 3) == 1 for n in range(16)]
            for n in range(16):
                g = i0 + n
                saidas = (saidas | (1 << g)) if modo[n] else (saidas & ~(1 << g))
                nivel = (nivel | (1 << g)) if (odr >> n) & 1 else (nivel & ~(1 << g))
        dif = (saidas ^ st.saidas) | ((nivel ^ st.nivel_out) & saidas)
        mudou = [g for g in range(dif.bit_length()) if (dif >> g) & 1]
        st.saidas, st.nivel_out = saidas, nivel
        if self.tracker.on_change:
            for g in mudou:
                self.tracker.on_change(st, g, st.level(g))

    def avancar(self, timeout: float = 30.0) -> bool:
        if self.mon is None or not self.running():
            return False
        passo = self.passo_s or 0.001
        with self._lock:
            try:
                resp = self.mon.lote([f'emulation RunFor "{_ns(passo)}"'] + self._leituras())
            except (OSError, socket.timeout):
                return False
        self.t_virtual += passo
        self._aplicar_leituras(resp[1:])
        if self.tipo != "f1":
            self._ler_pull()
        return True

    # --- entradas ---------------------------------------------------------------------
    def _ler_pull(self) -> None:
        """PUPDR de cada porto (pull-up/pull-down das entradas que o circuito não impõe)."""
        if self.mon is None or self.tipo == "f1":
            return
        cmds = [f"sysbus ReadDoubleWord {self.base + PORTOS.index(p) * self.passo_porto + 0xC:#x}" for p in self.portos]
        with self._lock:
            resp = self.mon.lote(cmds)
        pull = {p: (_hex(r) or 0) for p, r in zip(self.portos, resp)}
        if pull != self._pull:
            self._pull = pull
            self._mandar()

    def _alvo(self) -> dict[int, bool]:
        alvo: dict[int, bool] = {}
        for p, v in self._pull.items():
            for n in range(16):
                x = (v >> (2 * n)) & 3
                if x in (1, 2):
                    alvo[PORTOS.index(p) * 16 + n] = x == 1
        alvo.update({g: bool(n) for g, n in self._impostos.items()})
        return alvo

    def _mandar(self) -> None:
        if self.mon is None:
            return
        cmds = []
        for g, v in sorted(self._alvo().items()):
            if self._enviados.get(g) != v:
                p, n = porto_pino(g)
                cmds.append(f"sysbus.gpioPort{p} OnGPIO {n} {'true' if v else 'false'}")
                self._enviados[g] = v
        if cmds:
            with self._lock:
                self.mon.lote(cmds)

    def set_inputs(self, niveis: dict[int, int]) -> bool:
        self._impostos = dict(niveis)
        if self.mon is not None:
            self._mandar()
        return True

    def set_adc(self, tensoes: dict[int, float]) -> bool:
        """Tensão (V) em cada pino com ADC; o firmware lê-a com analogRead / HAL_ADC."""
        if not self.adc or self.mon is None:
            return False
        a = ADC_STM32[self.familia]
        self._adc_tensoes = dict(tensoes)
        cmds = []
        for g, v in sorted(tensoes.items()):
            canal = a["canais"].get(g)
            if canal is None:
                continue
            bruto = round(min(max(float(v), 0.0), ADC_VREF_V) / ADC_VREF_V * 4095)
            if self._adc_enviado.get(canal) != bruto:
                self._adc_enviado[canal] = bruto
                cmds.append(f"sysbus.{a['nome']} FeedSample {bruto} {canal} -1")
        if cmds:
            with self._lock:
                self.mon.lote(cmds)
        return True

    def set_i2c(self, *a, **k) -> bool:
        return False

    set_amc = set_can = set_ina = set_i2c

    def can_recebidas(self) -> list:
        return []

    def ler_ecra(self, *a, **k):
        return None

    # --- reset e fim ------------------------------------------------------------------
    def reset(self) -> None:
        if self.mon is not None:
            self.em_reset = False
            with self._lock:
                self.mon.lote(["machine Reset", f"sysbus.nvic Frequency {self.relogio_hz}"]
                              + ([f"sysbus.nvic2 Frequency {DOIS_NUCLEOS[self.familia]['relogio_m4_hz']}"] if self.elf_m4 else []))
            self._enviados.clear()
            self._mandar()
            self._adc_enviado.clear()  # o reset apaga as amostras dos canais
            self.set_adc(self._adc_tensoes)

    def hold_reset(self) -> None:
        """NRST a 0: o chip para e os pinos ficam soltos até se largar (o `_ciclo` não chama
        o `avancar` enquanto `em_reset`)."""
        self.em_reset = True
        st: GpioStateStm32 = self.tracker.state
        antes, st.saidas = st.saidas, 0
        if self.tracker.on_change:
            for g in range(antes.bit_length()):
                if (antes >> g) & 1:
                    self.tracker.on_change(st, g, 0)

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None and not self._parar

    def elapsed(self) -> float:
        return self.t_virtual

    def stop(self) -> None:
        self._parar = True
        if self.mon is not None:
            try:
                self.mon.s.sendall(b"quit\n")
            except OSError:
                pass
            self.mon.close()
            self.mon = None
        if self.proc is not None:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        shutil.rmtree(self._dir, ignore_errors=True)
