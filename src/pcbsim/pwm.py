"""PWM do ESP32 e do ESP32-S3 (LEDC), pelas escritas do firmware nos registos (rasto do QEMU).

O QEMU não gera a forma de onda: cada canal fica descrito pela fração do tempo a 1 e pela
frequência, e é isso que segue para os LEDs, os relés, o circuito (a média no tempo) e o
osciloscópio (que desenha os flancos). Registos em ledc_struct.h do ESP-IDF e no TRM, cap.
LED PWM Controller; índices dos sinais em gpio_sig_map.h.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from typing import NamedTuple

BASE = {"esp32": 0x3FF59000, "esp32s3": 0x60019000}
TAMANHO = 0x200
FADE_PASSO = 0.005  # num fade, só conta uma mudança do duty a partir de meio por cento


class _Chip(NamedTuple):
    sinal: int  # sinal da matriz do canal 0
    canais: int
    temporizadores: int  # offset do CONF do temporizador 0
    conf: int  # offset do CONF global (relógio)
    bits_res: int  # bits do DUTY_RES (a seguir vem o divisor, com 18)


CHIPS = {"esp32": _Chip(71, 16, 0x140, 0x190, 5), "esp32s3": _Chip(73, 8, 0xA0, 0xD0, 4)}
DUTY_MAX = {"esp32": 0x1FFFFFF, "esp32s3": 0x7FFFF}


class Onda(NamedTuple):
    """Um pino a mudar sozinho: a 1 durante `alto` (0 a 1) de cada período, com as subidas em `fase` + n/`hz`."""

    alto: float
    hz: float
    fase: float = 0.0

    def texto(self) -> str:
        p, f = f"{self.alto * 100:.3g}".replace(".", ","), self.hz
        return f"PWM {p} % a " + (f"{f / 1000:.3g} kHz" if f >= 1000 else f"{f:.3g} Hz").replace(".", ",")


@dataclass
class _Canal:
    ligado: bool = False
    d0: float = 0.0  # duty (com os 4 bits da fração) no início e no fim de um fade
    d1: float = 0.0
    t0: float = 0.0
    dur: float = 0.0
    fase: float = 0.0
    visto: Onda | int | None = None


@dataclass
class Ledc:
    """Os canais do LEDC como os registos os deixam."""

    familia: str = "esp32"
    regs: dict[int, int] = field(default_factory=dict)
    canais: dict[int, _Canal] = field(default_factory=dict)

    @property
    def chip(self) -> _Chip:
        return CHIPS[self.familia]

    def canal_do_sinal(self, sinal: int | None) -> int | None:
        c = CHIPS.get(self.familia)
        return sinal - c.sinal if c is not None and sinal is not None and 0 <= sinal - c.sinal < c.canais else None

    def escrever(self, off: int, valor: int, t: float = 0.0, com_tempo: bool = False) -> bool:
        """Uma escrita num registo; True se pode mudar algum pino. `com_tempo`: o relógio anda por passos e
        um fade segue-o (senão vai logo para o valor final)."""
        c = self.chip
        self.regs[off] = valor
        if off < c.canais * 0x14:
            n, reg = divmod(off, 0x14)
            if reg == 0x0C and valor >> 31:
                self._arrancar(n, valor, t, com_tempo)
            return reg in (0x00, 0x0C)
        return (c.temporizadores <= off < c.temporizadores + 8 * (c.canais // 2) and off % 8 == 0) or off == c.conf

    def _arrancar(self, n: int, conf1: int, t: float, com_tempo: bool) -> None:
        escala, ciclos, passos = conf1 & 0x3FF, (conf1 >> 10) & 0x3FF, (conf1 >> 20) & 0x3FF
        k, maximo = self.canais.setdefault(n, _Canal()), DUTY_MAX[self.familia]
        k.d0 = self.regs.get(n * 0x14 + 8, 0) & maximo
        delta = passos * escala * 16
        k.d1 = min(max(k.d0 + (delta if conf1 >> 30 & 1 else -delta), 0), maximo)
        hz = self._temporizador(n)[1]
        k.t0, k.dur = t, passos * ciclos / hz if com_tempo and hz and k.d1 != k.d0 else 0.0

    def _temporizador(self, n: int) -> tuple[int, float]:
        """(bits de resolução, frequência em Hz) do temporizador do canal; (0, 0.0) por configurar."""
        c = self.chip
        lento = self.familia == "esp32s3" or n >= 8
        t = (self.regs.get(n * 0x14, 0) & 3) + (4 if self.familia == "esp32" and lento else 0)
        conf, geral = self.regs.get(c.temporizadores + 8 * t, 0), self.regs.get(c.conf, 0)
        res, div = conf & ((1 << c.bits_res) - 1), (conf >> c.bits_res) & 0x3FFFF
        if not res or not div:
            return 0, 0.0
        if self.familia == "esp32s3":
            relogio = {1: 80e6, 2: 17.5e6, 3: 40e6}.get(geral & 3, 80e6)  # APB, RC_FAST, XTAL
        elif not conf >> 25 & 1:
            relogio = 1e6  # REF_TICK
        else:
            relogio = 80e6 if not lento or geral & 1 else 8e6  # APB ou RC_FAST
        return res, relogio / (div / 256) / (1 << res)

    def fades(self, t: float) -> bool:
        """Há algum canal a mudar aos poucos em `t` (ou que acabou de o fazer)?"""
        ativos = [k for k in self.canais.values() if k.dur]
        for k in ativos:
            if t >= k.t0 + k.dur:
                k.d0, k.dur = k.d1, 0.0
        return bool(ativos)

    def saida(self, n: int, t: float = 0.0) -> Onda | int:
        """O que o canal põe no pino: uma `Onda`, ou 0/1 se está parado."""
        conf0 = self.regs.get(n * 0x14, 0)
        if not conf0 >> 2 & 1:  # SIG_OUT_EN a 0: o nível de repouso
            return conf0 >> 3 & 1
        res, hz = self._temporizador(n)
        k = self.canais.get(n)
        if not res or k is None:
            return 0
        d = k.d1 if not k.dur or t >= k.t0 + k.dur else k.d0 + (k.d1 - k.d0) * max(t - k.t0, 0.0) / k.dur
        alto = min(d / 16 / (1 << res), 1.0)
        antes = k.visto
        if alto <= 0 or alto >= 1:
            k.visto = int(alto >= 1)
        elif not isinstance(antes, Onda) or antes.hz != hz:
            k.visto = Onda(alto, hz, t)
        elif abs(antes.alto - alto) >= FADE_PASSO or not k.dur:
            k.visto = Onda(alto, hz, antes.fase)  # o contador não recomeça quando muda o duty
        return k.visto


def inverter(x: Onda | int) -> Onda | int:
    return Onda(1 - x.alto, x.hz, x.fase + x.alto / x.hz) if isinstance(x, Onda) else 1 - x


# --- o circuito com PWM: a média das situações por que passa em cada período ------------------


def fracao(nivel) -> float | None:
    """A fração do tempo a 1 de um nível "0,xx" (texto com ponto), ou None se é "0", "1" ou "z"."""
    texto = str(nivel)
    return float(texto) if "." in texto else None


def situacoes(niveis: dict[int, str]) -> list[tuple[float, dict[int, str]]]:
    """Os estados dos pinos em cada período e o peso de cada um. Supõe os canais em fase (o LEDC sobe-os todos
    no início do período, quando usam o mesmo temporizador)."""
    altos = {g: f for g, n in niveis.items() if (f := fracao(n)) is not None}
    if not altos:
        return [(1.0, niveis)]
    cortes = sorted({0.0, 1.0, *altos.values()})
    return [(b - a, {**niveis, **{g: "1" if a < f else "0" for g, f in altos.items()}}) for a, b in zip(cortes, cortes[1:]) if b > a]


# --- osciloscópio: os flancos de uma onda ------------------------------------------------------


def flancos(onda: Onda, t0: float, t1: float, maximo: int = 4000) -> tuple[list[tuple[float, int]], int]:
    """Os flancos entre t0 (exclusive) e t1, e por quanto se multiplicou o período para não passar do `maximo`
    (uma janela grande de uma onda rápida desenha-se com menos períodos, com o mesmo duty)."""
    periodo = 1 / onda.hz
    k = max(1, int(2 * (t1 - t0) / periodo / maximo) + 1) if t1 > t0 else 1
    periodo *= k
    out, n = [], int((t0 - onda.fase) // periodo) - 1
    while (s := onda.fase + n * periodo) <= t1:
        out += [(t, v) for t, v in ((s, 1), (s + onda.alto * periodo, 0)) if t0 < t <= t1]
        n += 1
    return out, k


def nivel_em(onda: Onda, t: float) -> int:
    return int(((t - onda.fase) * onda.hz) % 1.0 < onda.alto)


def expandir(ts: list[float], vs: list, inicial, t0: float, t1: float) -> tuple[int | None, list[list], int]:
    """(nível em t0, flancos entre t0 e t1, k) de um canal cujos valores podem ser ondas (ver `flancos`)."""
    i, j = bisect_right(ts, t0), bisect_right(ts, t1)
    v = vs[i - 1] if i else inicial
    out, k = [], 1
    nivel = primeiro = nivel_em(v, t0) if isinstance(v, Onda) else v
    limites = [(t0, v)] + [(ts[n], vs[n]) for n in range(i, j)]
    for n, (a, v) in enumerate(limites):
        b = limites[n + 1][0] if n + 1 < len(limites) else t1
        novos = [(a, nivel_em(v, a) if isinstance(v, Onda) else v)] if n else []
        if isinstance(v, Onda):
            mais, kk = flancos(v, a, b)
            novos, k = novos + mais, max(k, kk)
        for t, x in novos:
            if x != nivel:
                out.append([t, x])
                nivel = x
    return primeiro, out, k


def ultimo_flanco(onda: Onda, a: float, b: float, flanco: str) -> float | None:
    """O último flanco pedido ("subida", "descida" ou "qualquer") entre a e b."""
    quer = {"subida": (1,), "descida": (0,)}.get(flanco, (0, 1))
    fs, _ = flancos(onda, max(a, b - 3 / onda.hz), b)
    return next((t for t, v in reversed(fs) if v in quer), None)
