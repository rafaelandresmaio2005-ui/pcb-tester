"""Osciloscópio lógico: o que se passa em cada GPIO ao longo do tempo da simulação.

Guarda os flancos de cada canal (GPIO de saída escritos pelo firmware, entradas
mudadas na janela) com o tempo da simulação (`Simulacao.tempo()`, o virtual do QEMU
no modo por passos). Dá à janela as formas de onda de uma janela de tempo, procura o
trigger (flanco ascendente/descendente) e faz as medições de um osciloscópio:
frequência, período, duty cycle e largura dos impulsos.

A UART não tem o pino no rasto do QEMU: o canal "UART" é sintetizado a partir dos
bytes recebidos (8N1 ao baud do firmware), com o fim do último byte no instante em
que a linha chegou. Vem com a descodificação de cada byte.

Resolução: no modo por passos, os flancos de um passo ficam todos no fim do passo
(o rasto do QEMU não traz o tempo de cada escrita). Diz-se na janela.

Canais sintetizados que o rasto do QEMU não tem:
- CAN (`can`: barramento, com as tramas do firmware e as do nó do pcbsim; `can_tx`: o pino
  TX do TWAI, só as do firmware). O QEMU passa as tramas inteiras (`pcbsim_can.c`); os
  bits (SOF, ID, DLC, dados, CRC-15, bit stuffing, ACK, EOF) são feitos aqui ao bitrate dos
  registos do TWAI, a começar no milissegundo em que a trama passou no barramento.
- Relógio (`clk:<ref>`): a saída de um oscilador (ficha do tipo `cristal` com pino OUT),
  quadrada a 50 % à frequência do valor (ex.: 8.192MHz), quando a solução DC diz que está
  alimentado e com o EN em alto. O ngspice não a vê (passos de 10 µs).

Canais analógicos (`V:<net>`): a tensão de uma net ao longo do tempo, da co-simulação
com o ngspice (`cosim.py`), que só corre enquanto a janela pede um canal analógico.
Medições: mín., máx., pico a pico, média, eficaz, frequência (passagens pelo meio, com
histerese), tempo de subida e de descida (10–90 %). Trigger por nível.
"""

from __future__ import annotations

import threading
from bisect import bisect_left, bisect_right
from collections import deque
from dataclasses import dataclass, field

from . import pwm

MAX_FLANCOS = 200_000  # por canal
MAX_AMOSTRAS = 1_000_000  # por canal analógico (10 s com pontos de 10 µs)
MAX_PONTOS = 2000  # pontos mandados à janela por canal (mín./máx. por coluna)
UART = "uart"
CAN = "can"  # barramento CAN: tramas do firmware e do nó do pcbsim
CAN_TX = "can_tx"  # pino TX do TWAI: só as tramas que o firmware envia
PREFIXO_V = "V:"
PREFIXO_RELOGIO = "clk:"
MAX_FLANCOS_RELOGIO = 4000  # acima disto (base de tempo larga) a janela desenha uma faixa
BITRATE_CAN = 500_000  # sem os registos do TWAI no rasto


def e_analogico(nome: str) -> bool:
    return nome.startswith(PREFIXO_V)


def canal_v(net: str) -> str:
    return PREFIXO_V + net.lstrip("/")


@dataclass
class Analogico:
    nome: str
    t: deque = field(default_factory=lambda: deque(maxlen=MAX_AMOSTRAS))
    v: deque = field(default_factory=lambda: deque(maxlen=MAX_AMOSTRAS))

    def janela(self, t0: float, t1: float) -> tuple[list[float], list[float]]:
        ts = self.t
        i = max(bisect_left(ts, t0) - 1, 0)
        j = min(bisect_right(ts, t1) + 1, len(ts))
        return [ts[k] for k in range(i, j)], [self.v[k] for k in range(i, j)]


def _pontos(ts: list[float], vs: list[float], t0: float, t1: float, n: int = MAX_PONTOS) -> list[list[float]]:
    """Reduz a `n` colunas com o mínimo e o máximo de cada uma (não se perdem picos)."""
    if len(ts) <= n:
        return [[t, v] for t, v in zip(ts, vs)]
    larg = (t1 - t0) / (n // 2) or 1.0
    out: list[list[float]] = []
    col, lo, hi = None, None, None
    for t, v in zip(ts, vs):
        c = int((t - t0) / larg)
        if c != col:
            if col is not None:
                out += sorted([lo, hi], key=lambda p: p[0]) if lo is not hi else [lo]
            col, lo, hi = c, [t, v], [t, v]
        else:
            if v < lo[1]:
                lo = [t, v]
            if v > hi[1]:
                hi = [t, v]
    if col is not None:
        out += sorted([lo, hi], key=lambda p: p[0]) if lo is not hi else [lo]
    return out


def medir_analogico(ts: list[float], vs: list[float], t0: float, t1: float) -> dict:
    """Medições de um osciloscópio sobre as amostras entre t0 e t1."""
    pares = [(t, v) for t, v in zip(ts, vs) if t0 <= t <= t1]
    if len(pares) < 2:
        return {"amostras": len(pares)}
    tt, vv = [p[0] for p in pares], [p[1] for p in pares]
    vmin, vmax = min(vv), max(vv)
    # Média e eficaz pesadas pelo tempo (os pontos do ngspice não são equidistantes).
    area = area2 = dur = 0.0
    for k in range(1, len(tt)):
        dt = tt[k] - tt[k - 1]
        m = (vv[k] + vv[k - 1]) / 2
        area += m * dt
        area2 += (vv[k] ** 2 + vv[k - 1] ** 2) / 2 * dt
        dur += dt
    out = {"amostras": len(pares), "v_min": vmin, "v_max": vmax, "v_pp": vmax - vmin,
           "v_media": area / dur if dur else vv[-1], "v_rms": (area2 / dur) ** 0.5 if dur else abs(vv[-1])}
    pp = vmax - vmin
    if pp < 1e-3:
        return out
    meio, hist = (vmax + vmin) / 2, pp * 0.1
    subidas, estado = [], None
    for t, v in pares:
        if v > meio + hist:
            if estado is False:
                subidas.append(t)
            estado = True
        elif v < meio - hist:
            estado = False
    if len(subidas) >= 2:
        per = (subidas[-1] - subidas[0]) / (len(subidas) - 1)
        out["periodo_s"] = per
        out["frequencia_hz"] = 1 / per if per > 0 else None
    lo, hi = vmin + 0.1 * pp, vmin + 0.9 * pp
    for chave, a, b in (("subida_s", lo, hi), ("descida_s", hi, lo)):
        ta = None
        for k in range(1, len(pares)):
            (tp, vp), (tc, vc) = pares[k - 1], pares[k]
            cruza = (lambda x: vp < x <= vc) if b > a else (lambda x: vp > x >= vc)
            if ta is None and cruza(a):
                ta = tp + (a - vp) / (vc - vp) * (tc - tp) if vc != vp else tc
            elif ta is not None and cruza(b):
                out[chave] = (tp + (b - vp) / (vc - vp) * (tc - tp) if vc != vp else tc) - ta
                break
            elif ta is not None and ((b > a and vc < a) or (b < a and vc > a)):
                ta = None  # voltou para trás antes de chegar: recomeça
    return out


@dataclass
class Canal:
    nome: str
    t: deque = field(default_factory=lambda: deque(maxlen=MAX_FLANCOS))  # instante de cada mudança (s)
    v: deque = field(default_factory=lambda: deque(maxlen=MAX_FLANCOS))  # nível depois dela: 0, 1 ou None (alta impedância)
    inicial: int | None = None  # nível antes do primeiro flanco guardado
    bytes_: deque = field(default_factory=lambda: deque(maxlen=20_000))  # UART: (t_inicio, t_fim, byte)
    tramas: deque = field(default_factory=lambda: deque(maxlen=20_000))  # CAN: (t_inicio, t_fim, "100#01")

    def nivel_em(self, t: float) -> int | None:
        i = bisect_right(self.t, t) - 1
        v = self.inicial if i < 0 else self.v[i]
        return pwm.nivel_em(v, t) if isinstance(v, pwm.Onda) else v


@dataclass
class Registo:
    canais: dict[str, Canal] = field(default_factory=dict)
    analogicos: dict[str, Analogico] = field(default_factory=dict)
    baud: int = 115200
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def amostras(self, nome: str, pontos) -> None:
        """Amostras (t, V) de um canal analógico, por ordem de tempo."""
        with self._lock:
            c = self.analogicos.get(nome)
            if c is None:
                c = self.analogicos[nome] = Analogico(nome)
            for t, v in pontos:
                if c.t and t <= c.t[-1]:
                    continue
                c.t.append(t)
                c.v.append(v)

    def forma_analogica(self, nome: str, t0: float, t1: float) -> dict:
        with self._lock:
            c = self.analogicos.get(nome)
            ts, vs = c.janela(t0, t1) if c is not None else ([], [])
        out = {"canal": nome, "analogico": True, "pontos": _pontos(ts, vs, t0, t1)}
        out["medidas"] = medir_analogico(ts, vs, t0, t1)
        return out

    def trigger_analogico(self, nome: str, nivel: float, flanco: str = "subida", antes_de: float | None = None) -> float | None:
        """Última passagem por `nivel` antes de `antes_de`."""
        with self._lock:
            c = self.analogicos.get(nome)
            if c is None or len(c.t) < 2:
                return None
            fim = bisect_right(c.t, antes_de) if antes_de is not None else len(c.t)
            ini = max(fim - 200_000, 1)
            ts, vs = c.t, c.v
            for k in range(fim - 1, ini - 1, -1):
                a, b = vs[k - 1], vs[k]
                if (flanco in ("subida", "qualquer") and a < nivel <= b) or (flanco in ("descida", "qualquer") and a > nivel >= b):
                    return ts[k - 1] + (nivel - a) / (b - a) * (ts[k] - ts[k - 1]) if b != a else ts[k]
        return None

    def canal(self, nome: str) -> Canal:
        c = self.canais.get(nome)
        if c is None:
            c = self.canais[nome] = Canal(nome)
        return c

    def registar(self, nome: str, nivel: int | pwm.Onda | None, t: float) -> None:
        with self._lock:
            c = self.canal(nome)
            ultimo = c.v[-1] if c.v else c.inicial
            if nivel == ultimo and (c.t or c.inicial is not None):
                return
            if c.t and t < c.t[-1]:
                t = c.t[-1]  # o tempo nunca anda para trás
            if len(c.t) == c.t.maxlen:  # o mais antigo sai: passa a ser o nível inicial
                c.inicial = c.v[0]
            c.t.append(t)
            c.v.append(nivel)

    def uart(self, dados: bytes, t_fim: float, nome: str = UART) -> None:
        """Bytes recebidos pela UART: sintetiza os bits (8N1) a acabar em t_fim."""
        if not dados:
            return
        bit = 1.0 / self.baud
        t = t_fim - len(dados) * 10 * bit
        with self._lock:
            c = self.canal(nome)
            if c.inicial is None and not c.t:
                c.inicial = 1  # linha em repouso a 1
            if c.t and t < c.t[-1]:
                t = c.t[-1]
            for b in dados:
                bits = [0] + [(b >> i) & 1 for i in range(8)] + [1]  # start, LSB primeiro, stop
                t0 = t
                for x in bits:
                    ultimo = c.v[-1] if c.v else c.inicial
                    if x != ultimo:
                        c.t.append(t)
                        c.v.append(x)
                    t += bit
                c.bytes_.append((t0, t, b))

    def can(self, tramas, bitrate: float, nome: str = CAN) -> None:
        """Tramas CAN [(t, id, dados, estendido, rtr), ...] por ordem: sintetiza os bits
        (1 = recessivo). Uma trama que começava antes de a anterior acabar espera por ela."""
        bit = 1.0 / bitrate
        with self._lock:
            c = self.canal(nome)
            if c.inicial is None and not c.t:
                c.inicial = 1  # barramento em repouso: recessivo
            fim = c.tramas[-1][1] if c.tramas else None
            for t, ident, dados, ext, rtr in tramas:
                if c.t and t < c.t[-1]:
                    t = c.t[-1]
                if fim is not None and t < fim:
                    t = fim
                t0 = t
                for x in bits_can(ident, dados, ext, rtr):
                    ultimo = c.v[-1] if c.v else c.inicial
                    if x != ultimo:
                        c.t.append(t)
                        c.v.append(x)
                    t += bit
                fim = t + 3 * bit  # espaço entre tramas
                c.tramas.append((t0, t, rotulo_can(ident, dados, ext, rtr)))

    # --- leitura --------------------------------------------------------------------
    def forma(self, nome: str, t0: float, t1: float) -> dict:
        """Nível em t0 e os flancos entre t0 e t1 (para desenhar)."""
        with self._lock:
            c = self.canais.get(nome)
            if c is None:
                return {"canal": nome, "inicial": None, "flancos": []}
            inicial, flancos, k = pwm.expandir(list(c.t), list(c.v), c.inicial, t0, t1)
            out = {"canal": nome, "inicial": inicial, "flancos": flancos}
            if k > 1:
                out["periodos_por_ciclo"] = k  # um PWM rápido numa janela grande: cada ciclo desenhado vale k
            if c.bytes_:
                bs = list(c.bytes_)
                k = bisect_left([b[1] for b in bs], t0)
                out["bytes"] = [[a, b, x] for a, b, x in bs[k:] if a <= t1][:2000]
            if c.tramas:
                tr = list(c.tramas)
                k = bisect_left([x[1] for x in tr], t0)
                out["tramas"] = [[a, b, x] for a, b, x in tr[k:] if a <= t1][:2000]
            return out

    def trigger(self, nome: str, flanco: str = "subida", antes_de: float | None = None, depois_de: float | None = None) -> float | None:
        """Instante do último flanco (subida/descida/qualquer) antes de `antes_de` (e depois de `depois_de`)."""
        with self._lock:
            c = self.canais.get(nome)
            if c is None or not c.t:
                return None
            ts, vs = list(c.t), list(c.v)
        fim = bisect_right(ts, antes_de) if antes_de is not None else len(ts)
        for k in range(fim - 1, -1, -1):
            if depois_de is not None and ts[k] < depois_de:
                break
            if isinstance(vs[k], pwm.Onda):  # o último flanco dentro da onda (até à mudança seguinte)
                b = min(x for x in (ts[k + 1] if k + 1 < len(ts) else None, antes_de) if x is not None) if k + 1 < len(ts) or antes_de is not None else ts[k]
                t = pwm.ultimo_flanco(vs[k], max(ts[k], depois_de if depois_de is not None else ts[k]), b, flanco)
                if t is not None:
                    return t
                continue
            antes = vs[k - 1] if k > 0 else c.inicial
            if isinstance(antes, pwm.Onda):
                antes = pwm.nivel_em(antes, ts[k])
            if (flanco in ("subida", "qualquer") and vs[k] == 1 and antes == 0) or (flanco in ("descida", "qualquer") and vs[k] == 0 and antes == 1):
                return ts[k]
        return None

    def medir(self, nome: str, t0: float, t1: float) -> dict:
        """Frequência, período, duty, larguras e número de flancos entre t0 e t1."""
        f = self.forma(nome, t0, t1)
        ts = [t for t, v in f["flancos"] if v in (0, 1)]
        subidas = [t for (t, v), antes in zip(f["flancos"], [f["inicial"]] + [v for _, v in f["flancos"]]) if v == 1 and antes == 0]
        descidas = [t for (t, v), antes in zip(f["flancos"], [f["inicial"]] + [v for _, v in f["flancos"]]) if v == 0 and antes == 1]
        out: dict = {"flancos": len(ts), "subidas": len(subidas), "descidas": len(descidas)}
        if len(subidas) >= 2:
            periodo = (subidas[-1] - subidas[0]) / (len(subidas) - 1)
            out["periodo_s"] = periodo
            out["frequencia_hz"] = 1 / periodo if periodo > 0 else None
        alto = baixo = 0.0
        nivel, t = f["inicial"], t0
        larg_alto, larg_baixo = [], []
        for tf, v in f["flancos"] + [[t1, None]]:
            dur = tf - t
            if nivel == 1:
                alto += dur
                if v is not None and t > t0:
                    larg_alto.append(dur)
            elif nivel == 0:
                baixo += dur
                if v is not None and t > t0:
                    larg_baixo.append(dur)
            nivel, t = v, tf
        if larg_alto and out.get("periodo_s"):
            out["duty"] = min(1.0, (sum(larg_alto) / len(larg_alto)) / out["periodo_s"])  # só com períodos inteiros
        elif alto + baixo > 0:
            out["duty"] = alto / (alto + baixo)  # sinal parado ou um só impulso: fração do tempo a 1
        if larg_alto:
            out["largura_alto_s"] = sum(larg_alto) / len(larg_alto)
        if larg_baixo:
            out["largura_baixo_s"] = sum(larg_baixo) / len(larg_baixo)
        if k := f.get("periodos_por_ciclo"):  # os flancos desenhados valem k períodos cada um
            out.update({x: out[x] * k for x in ("flancos", "subidas", "descidas", "frequencia_hz") if out.get(x)})
            out.update({x: out[x] / k for x in ("periodo_s", "largura_alto_s", "largura_baixo_s") if out.get(x)})
        return out

    def ultimo_t(self) -> float:
        with self._lock:
            return max((c.t[-1] for c in self.canais.values() if c.t), default=0.0)


def gpio(g: int) -> str:
    return f"GPIO{g}"


# --- CAN ------------------------------------------------------------------------------
def _crc15(bits: list[int]) -> int:
    crc = 0
    for b in bits:
        nxt = b ^ ((crc >> 14) & 1)
        crc = (crc << 1) & 0x7FFF
        if nxt:
            crc ^= 0x4599
    return crc


def _bits(x: int, n: int) -> list[int]:
    return [(x >> (n - 1 - i)) & 1 for i in range(n)]


def bits_can(ident: int, dados: bytes, ext: bool = False, rtr: bool = False) -> list[int]:
    """Os bits de uma trama CAN 2.0 no barramento (0 = dominante), com o bit stuffing
    (SOF até ao CRC), o ACK dado por outro nó e o fim de trama."""
    dados = bytes(dados)[:8]
    if ext:
        campos = [0] + _bits(ident >> 18, 11) + [1, 1] + _bits(ident & 0x3FFFF, 18) + [int(rtr), 0, 0]
    else:
        campos = [0] + _bits(ident, 11) + [int(rtr), 0, 0]
    campos += _bits(len(dados), 4)
    if not rtr:
        for b in dados:
            campos += _bits(b, 8)
    campos += _bits(_crc15(campos), 15)
    out: list[int] = []
    igual, ant = 0, None
    for b in campos:
        out.append(b)
        igual = igual + 1 if b == ant else 1
        ant = b
        if igual == 5:  # cinco iguais: vai um bit ao contrário, que conta para a sequência seguinte
            out.append(1 - b)
            ant, igual = 1 - b, 1
    return out + [1, 0, 1] + [1] * 7  # delimitador do CRC, ACK, delimitador do ACK, EOF


def rotulo_can(ident: int, dados: bytes, ext: bool = False, rtr: bool = False) -> str:
    i = f"{ident:08X}" if ext else f"{ident:03X}"
    return f"{i}#{'R' if rtr else bytes(dados).hex().upper()}"


def trama_de_texto(ident: str, dados: str) -> tuple[int, bytes, bool, bool]:
    """'x1ABC', '0102' (como o pcbsim_can.c as escreve) -> (id, dados, estendido, rtr)."""
    ext = ident[:1] in ("x", "X")
    rtr = dados.startswith("R")
    hexa = "" if rtr else dados
    return int(ident.lstrip("xX"), 16), bytes.fromhex(hexa[: len(hexa) // 2 * 2]), ext, rtr


def _pino_de(rec, comp, papeis: tuple[str, ...], nomes: list[str]):
    from .biblioteca import resolve_pin

    for papel in papeis:
        p = rec.pino(papel) if rec is not None else None
        if p is not None:
            return p
    return resolve_pin(comp, nomes)


def nets_can(placa, bib) -> tuple[set[str], set[str]]:
    """(nets do barramento, nets do TXD) dos transcetores CAN: peças com CANH e CANL
    (pelos papéis da ficha ou pelos nomes dos pinos). RXD conta como barramento."""
    barramento: set[str] = set()
    tx: set[str] = set()
    if placa is None:
        return barramento, tx
    from .biblioteca import so_montadas

    for comp in so_montadas(placa.nl).components.values():
        rec = bib.identificar(comp) if bib is not None else None
        h = _pino_de(rec, comp, ("canh",), ["CANH", "CAN_H"])
        lo = _pino_de(rec, comp, ("canl",), ["CANL", "CAN_L"])
        if h is None or lo is None or not h.net or not lo.net:
            continue
        barramento |= {h.net, lo.net}
        rx = _pino_de(rec, comp, ("rxd",), ["RXD", "R", "RX"])
        if rx is not None and rx.net:
            barramento.add(rx.net)
        t = _pino_de(rec, comp, ("txd",), ["TXD", "D", "TX"])
        if t is not None and t.net:
            tx.add(t.net)
    return barramento, tx


def pares_can(placa, bib) -> list[tuple[str, str]]:
    """(net do CANH, net do CANL) de cada transcetor CAN da placa."""
    from .biblioteca import so_montadas

    out: list[tuple[str, str]] = []
    for comp in so_montadas(placa.nl).components.values() if placa is not None else ():
        rec = bib.identificar(comp) if bib is not None else None
        h = _pino_de(rec, comp, ("canh",), ["CANH", "CAN_H"])
        lo = _pino_de(rec, comp, ("canl",), ["CANL", "CAN_L"])
        if h is not None and lo is not None and h.net and lo.net and (h.net, lo.net) not in out:
            out.append((h.net, lo.net))
    return out


def transicoes(bits: list[int], t: float, bit: float) -> list[tuple[float, int]]:
    """Os flancos de uma sequência de bits que começa em t, com a linha antes em repouso (1)."""
    out, antes = [], 1
    for k, x in enumerate(bits):
        if x != antes:
            out.append((t + k * bit, x))
            antes = x
    return out


def bits_uart(dados: bytes) -> list[int]:
    """8N1: start, 8 bits com o LSB primeiro e stop, por byte."""
    return [x for b in dados for x in ([0] + [(b >> i) & 1 for i in range(8)] + [1])]


# --- relógio de um oscilador ------------------------------------------------------------
def frequencia_hz(texto: str) -> float | None:
    """'8.192MHz', '8,192 MHz', '32.768kHz' -> Hz."""
    import re

    m = re.search(r"(\d+(?:[.,]\d+)?)\s*([kKmMgG]?)\s*Hz", texto or "")
    if not m:
        return None
    mult = {"": 1.0, "k": 1e3, "K": 1e3, "m": 1e6, "M": 1e6, "g": 1e9, "G": 1e9}[m.group(2)]
    return float(m.group(1).replace(",", ".")) * mult


R_SERIE_RELOGIO = 1000.0  # uma resistência em série mais pequena do que isto deixa passar o relógio


def relogios(placa, bib) -> dict[str, tuple[str, float]]:
    """net -> (ref, Hz): a saída dos osciladores (tipo `cristal` com um pino OUT e a
    frequência no valor) e as nets do outro lado de uma resistência em série pequena."""
    from .biblioteca import textos_valor, valor_de, valor_si

    out: dict[str, tuple[str, float]] = {}
    if placa is None or bib is None:
        return out
    comps = placa.nl.components
    for comp in comps.values():
        rec = bib.identificar(comp)
        if rec is None or rec.tipo != "cristal":
            continue
        f = next((x for x in (frequencia_hz(t) for t in [*textos_valor(comp), comp.fields.get("Description", "")]) if x), None)
        p = _pino_de(rec, comp, ("out",), ["OUT", "OUTPUT", "CLKOUT", "CLK"])
        if f is None or p is None or not p.net:
            continue
        out[p.net] = (comp.ref, f)
        for r in comps.values():
            if r.ref == comp.ref or len(r.pins) != 2:
                continue
            rr = bib.identificar(r)
            ohm = valor_de(r, "R") if rr is not None and rr.tipo == "resistencia" else None
            nets = [q.net for q in r.pins.values()]
            if ohm is not None and ohm < R_SERIE_RELOGIO and p.net in nets:
                outra = nets[1] if nets[0] == p.net else nets[0]
                if outra:
                    out.setdefault(outra, (comp.ref, f))
    return out


def relogio_ativo(sim, ref: str) -> bool:
    """O oscilador está alimentado (VDD ≥ 1,6 V) e com o EN/OE em alto (≥ 70 % do VDD)?
    Pela solução DC; sem tensão conhecida num pino, conta como ligado."""
    placa = getattr(getattr(sim, "ambiente", None), "dc", None)
    bib = getattr(getattr(sim, "ambiente", None), "bib", None)
    comp = placa.nl.components.get(ref) if placa is not None else None
    if comp is None:
        return False
    sol = getattr(sim, "_ultima_sol", None)
    if sol is None and hasattr(sim, "solucao_dc"):
        try:
            sol = sim.solucao_dc()
        except Exception:  # noqa: BLE001
            sol = None
    if sol is None:
        return True
    rec = bib.identificar(comp) if bib is not None else None
    vdd_p = _pino_de(rec, comp, ("vdd",), ["VDD", "Vdd", "VCC", "V+"])
    en_p = _pino_de(rec, comp, ("en", "oe"), ["EN", "OE", "ST", "OE/ST", "E/D"])
    vdd = sol.nets.get(vdd_p.net) if vdd_p is not None and vdd_p.net else None
    en = sol.nets.get(en_p.net) if en_p is not None and en_p.net else None
    if vdd is not None and vdd < 1.6:
        return False
    return en is None or en >= 0.7 * (vdd if vdd is not None else 3.3)


def forma_relogio(nome: str, f: float, ativo: bool, t0: float, t1: float) -> dict:
    """Quadrada a 50 %, com a fase a partir de t = 0. Com mais de MAX_FLANCOS_RELOGIO
    flancos na janela, só diz que é densa (a janela desenha uma faixa)."""
    import math

    out: dict = {"canal": nome, "relogio": True, "frequencia_hz": f}
    if not ativo:
        out.update(inicial=0, flancos=[], parado=True)
        return out
    meio = 0.5 / f
    k0, k1 = math.ceil(t0 / meio), math.floor(t1 / meio)
    if k1 - k0 + 1 > MAX_FLANCOS_RELOGIO:
        out.update(inicial=None, flancos=[], denso=True)
        return out
    out["inicial"] = 1 if math.floor(t0 / meio) % 2 == 0 else 0
    out["flancos"] = [[k * meio, 1 if k % 2 == 0 else 0] for k in range(max(k0, 0), k1 + 1) if k * meio > t0]
    return out


def medir_relogio(f: float, ativo: bool, t0: float, t1: float) -> dict:
    if not ativo:
        return {"flancos": 0, "subidas": 0, "descidas": 0, "duty": 0.0}
    n = int((t1 - t0) * f)
    return {"flancos": 2 * n, "subidas": n, "descidas": n, "periodo_s": 1 / f, "frequencia_hz": f,
            "duty": 0.5, "largura_alto_s": 0.5 / f, "largura_baixo_s": 0.5 / f}


def _relogio_de(sim, nome: str) -> tuple[float, bool] | None:
    ref = nome[len(PREFIXO_RELOGIO):]
    amb = getattr(sim, "ambiente", None)
    for r, f in relogios(getattr(amb, "dc", None), getattr(amb, "bib", None)).values():
        if r == ref:
            return f, relogio_ativo(sim, ref)
    return None


def _num(x, padrao: float, lo: float, hi: float) -> float:
    if isinstance(x, (int, float)) and not isinstance(x, bool):
        return max(lo, min(hi, float(x)))
    return padrao


class ErroPonta(ValueError):
    pass


def _gpio_tx(familia: str | None) -> int | None:
    """O GPIO do TX da UART0, onde o canal UART (sintetizado a partir da série) faz sentido."""
    from .board import ESP32_SPECIAL, ESP32S3_SPECIAL

    if familia == "esp32s3":
        return ESP32S3_SPECIAL["TXD0"]
    if familia in (None, "esp32"):
        return ESP32_SPECIAL["TXD0"]
    return None


def ponta(sim, alvo: str) -> dict:
    """Uma ponta do osciloscópio num pad (POST /osciloscopio/ponta), como as do multímetro.

    alvo: 'REF.pino' (ou o nome de uma net). Diz a net e os canais que se podem ver lá:
    lógico (o GPIO do MCU nessa net), UART (se a net é a do TX), CAN (nets de um transcetor:
    `can` no barramento e no RXD, `can_tx` no TXD), relógio (saída de um oscilador) e
    analógico (V:<net>, ngspice; V:<net>@REF.pino num pad que a resistência das pistas põe a outra
    tensão, incluindo os de massa). `padrao` é o que a janela escolhe primeiro: UART, CAN, relógio,
    lógico e por fim analógico.
    """
    from . import multimetro

    placa = getattr(getattr(sim, "ambiente", None), "dc", None)
    if placa is None:
        raise ErroPonta("Sem placa para pôr a ponta.")
    try:
        net = multimetro.net_de(placa, alvo)
    except multimetro.ErroMedida as e:
        raise ErroPonta(str(e)) from None
    mcu = getattr(sim.ambiente, "mcu", None)
    gpios = sorted(g for g, n in placa.gpio_net.items() if n == net)
    canais: dict[str, str | None] = {"logico": gpio(gpios[0]) if gpios else None, "uart": None, "can": None,
                                     "relogio": None, "analogico": None}
    if _gpio_tx(getattr(mcu, "familia", None)) in gpios:
        canais["uart"] = UART
    if mcu is not None:
        barramento, tx = nets_can(placa, getattr(sim.ambiente, "bib", None))
        canais["can"] = CAN_TX if net in tx else CAN if net in barramento else None
    rel = relogios(placa, getattr(sim.ambiente, "bib", None)).get(net)
    if rel is not None:
        canais["relogio"] = PREFIXO_RELOGIO + rel[0]
    if hasattr(sim, "ponta_do_pad") and (p := sim.ponta_do_pad(net, alvo)):
        canais["analogico"] = canal_v(p)
    padrao = canais["uart"] or canais["can"] or canais["relogio"] or canais["logico"] or canais["analogico"]
    if padrao is None:
        if net in getattr(placa, "rails", {}) and placa.rails[net] == 0.0:
            raise ErroPonta(f"{net.lstrip('/')} é a massa (a referência do osciloscópio).")
        raise ErroPonta(f"Na net {net.lstrip('/')} não há nenhum GPIO e o osciloscópio analógico não está disponível"
                        " (precisa da biblioteca de peças e do ngspice).")
    return {"ponta": alvo, "net": net.lstrip("/"), "canais": canais, "padrao": padrao}


def pedido(sim, body: dict) -> dict:
    """O pedido da janela (POST /osciloscopio): janela de tempo, trigger e canais.

    body: {"canais": ["GPIO2", "uart"], "janela_s": 0.01, "trigger": {"canal", "flanco", "posicao"},
           "t0": .., "t1": ..}  (t0/t1 só com o osciloscópio parado)
    """
    osc: Registo = sim.osc
    agora = sim.tempo()
    janela = _num(body.get("janela_s"), 0.01, 1e-6, 60.0)
    canais = body.get("canais") or []
    canais = [c for c in canais if isinstance(c, str)][:8] if isinstance(canais, list) else []
    trig = body.get("trigger") if isinstance(body.get("trigger"), dict) else {}
    analogicos = [c for c in canais + [str(trig.get("canal") or "")] if e_analogico(c)]
    estado_analogico = None
    if analogicos and hasattr(sim, "pedir_analogico"):
        estado_analogico = sim.pedir_analogico([c[len(PREFIXO_V):] for c in analogicos])
    disparo = None
    if isinstance(body.get("t0"), (int, float)) and isinstance(body.get("t1"), (int, float)) and body["t1"] > body["t0"]:
        t0, t1 = float(body["t0"]), float(body["t1"])
    else:
        pos = _num(trig.get("posicao"), 0.5, 0.0, 1.0)  # onde fica o trigger no ecrã (0,5 = ao centro)
        if trig.get("canal") and e_analogico(str(trig["canal"])):
            nivel = trig.get("nivel")
            if not isinstance(nivel, (int, float)) or isinstance(nivel, bool):
                m = osc.forma_analogica(str(trig["canal"]), agora - janela, agora)["medidas"]
                nivel = (m["v_min"] + m["v_max"]) / 2 if "v_min" in m else 0.0
            disparo = osc.trigger_analogico(str(trig["canal"]), float(nivel), str(trig.get("flanco") or "subida"),
                                            antes_de=agora - janela * (1 - pos))
        elif str(trig.get("canal") or "").startswith(PREFIXO_RELOGIO):
            rel = _relogio_de(sim, str(trig["canal"]))
            if rel is not None and rel[1]:
                fim = agora - janela * (1 - pos)
                disparo = int(fim * rel[0]) / rel[0]  # última subida (fase a partir de t = 0)
        elif trig.get("canal"):
            disparo = osc.trigger(str(trig["canal"]), str(trig.get("flanco") or "subida"), antes_de=agora - janela * (1 - pos))
        if disparo is not None:
            t0 = disparo - janela * pos
        else:
            t0 = agora - janela
        t1 = t0 + janela
    out = {"agora": agora, "t0": t0, "t1": t1, "disparo": disparo, "canais": {}}
    for c in canais:
        if e_analogico(c):
            out["canais"][c] = osc.forma_analogica(c, t0, t1)
            fora = sim.analogico_fora(c[len(PREFIXO_V):]) if hasattr(sim, "analogico_fora") else None
            if fora:
                out["canais"][c]["fora"] = fora
            continue
        if c.startswith(PREFIXO_RELOGIO):
            rel = _relogio_de(sim, c)
            if rel is not None:
                f = forma_relogio(c, rel[0], rel[1], t0, t1)
                f["medidas"] = medir_relogio(rel[0], rel[1], t0, t1)
                out["canais"][c] = f
            continue
        f = osc.forma(c, t0, t1)
        f["medidas"] = osc.medir(c, t0, t1)
        if c in (CAN, CAN_TX):
            f["bitrate"] = getattr(sim, "bitrate_can", lambda: BITRATE_CAN)()
        out["canais"][c] = f
    placa = getattr(sim.ambiente, "dc", None)
    gpios = sorted(placa.gpio_net.items()) if placa is not None else []
    out["disponiveis"] = [{"id": gpio(g), "net": net.lstrip("/")} for g, net in gpios]
    if getattr(sim.ambiente, "mcu", None) is not None:  # sem MCU não há porta série
        out["disponiveis"].append({"id": UART, "net": f"UART0 TX ({osc.baud} baud)"})
    spice_nets = sim.nets_analogicas() if hasattr(sim, "nets_analogicas") else []
    out["disponiveis"] += [{"id": canal_v(n), "net": n.lstrip("/"), "analogico": True} for n in spice_nets]
    out["analogico"] = estado_analogico or (sim.estado_analogico() if hasattr(sim, "estado_analogico") else None)
    out["passo_s"] = getattr(sim, "passo_s", None)
    return out
