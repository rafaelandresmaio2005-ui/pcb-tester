"""Orquestrador da simulação: liga o MCU emulado aos modelos de periféricos.

Não chama a IA. Lê o ambiente (MCU + periféricos) e corre.

Há dois relógios:

- por passos (com o relógio do patch do pcbsim no QEMU): o QEMU para sozinho no fim
  de cada passo de tempo virtual (ex.: 1 ms); só então andam os modelos de fora do
  chip (sistema de tração, nó CAN, energia, ecrã) e entram as mudanças das entradas.
  O firmware e os modelos usam o mesmo relógio, por isso o resultado não depende da
  carga do Mac; com `icount` é mesmo igual em todas as corridas;
- tempo real (QEMU sem o relógio, ou `passo_s=None`): o QEMU corre sem parar e os
  modelos andam em threads pelo relógio do Mac.
"""

from __future__ import annotations

import heapq
import itertools
import threading
import time
from bisect import bisect_right
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import eletrico, monitores, multimetro, netlist_spice, nomes, osciloscopio, pwm
from .biblioteca import so_montadas
from .board import Ambiente, Periferico
from .energia import MAX_ITER
from .netlist_spice import DESLIGADO_V
from .precarga import R_CABOS_OHM, no_circuito, valida_frame
from .qemu import GpioState, GpioTracker, QemuError, QemuRunner, adc_gpio

# Entradas do MCU pelo circuito: o nível que o pino lê sai da tensão na net, com os limiares
# do CMOS (VIL/VIH em fração da alimentação do pino) e histerese entre eles. Só conta quando o
# circuito impõe a tensão (Thévenin abaixo de R_IMPOE): acima disso ganha o pull interno.
VIL_FRACAO, VIH_FRACAO = 0.25, 0.75
R_IMPOE_OHM = 100e3
CAN_MAX_PERIODICAS = 64  # as que o nó CAN do QEMU guarda (MAX_PER em pcbsim_can.c)
CIRCUITO_MIN_S = 0.005  # com as saídas a mudar, o circuito resolve-se no máximo a cada 5 ms (virtuais)
R_FONTE_EXTERNA_OHM = 100.0  # sinal, potenciómetro ou fonte num conector
ATRASO_BITS_MAX_S = 0.5  # bits da UART e do CAN à espera de vez no circuito; o que passar disto não entra
# O nó CAN do pcbsim no barramento, num bit dominante: 4 V e 1 V por 15 Ω, que com os 60 Ω das duas
# terminações dão os 3,5 V e 1,5 V nominais da ISO 11898-2.
V_NO_CAN = (4.0, 1.0)
R_NO_CAN_OHM = 15.0
R_BARRAMENTO_CAN_OHM = 60.0  # as duas terminações de 120 Ω: o resto do barramento traz as que a placa não tem
COSIM_SEM_PEDIDO_S = 3.0  # a co-simulação com o ngspice para se a janela deixar de pedir canais analógicos
# Placa sem MCU com o circuito no tempo (ngspice sempre a correr): sondas dos LEDs, das bobinas dos relés e
# dos pinos (a ponte em C tem 1024; ficam algumas para as pontas do osciloscópio) e amostras guardadas por
# sonda entre duas leituras (lê-se em cada passo). O que não couber segue a solução DC, com um aviso.
MULTIMETRO_S = 0.1  # o multímetro mostra a média deste tempo (s)
MULTIMETRO_SEM_PEDIDO_S = 2.0  # sem leituras há este tempo, a ponta dele deixa de se seguir no ngspice
TEMPO_MAX_SONDAS = 960
PASSO_LIGAR_S, T_LIGAR_MAX_S = 5e-4, 1.0  # com a placa a ligar: de quanto em quanto se vê o EN, e até quando se espera
PASSO_CI_V = 0.05  # V: a saída de um CI do ngspice só passa à solução DC quando muda disto
AMC_MIN_V = 5e-6  # V: no pino do ADC isolado, abaixo disto é ruído numérico do ngspice (3 mV no lado de 420 V)
TEMPO_MAX_AMOSTRAS = 50_000
# Avisos da comparação do cobre com o esquemático (cobre.verify e cobre.environment)
TIPOS_COBRE = ("aberto", "curto", "falta", "solto", "diferente", "avaria", "zona")
R_BOTAO_EXTERNO_OHM = 1.0  # botão externo premido: curto ao nível ativo
# Relé com a bobina em PWM: liga e larga pela tensão média (com o díodo, a corrente não para), nas
# frações da tensão nominal dos relés SRD (75 % e 10 %, como em biblioteca/reles.toml).
PWM_LIGA, PWM_LARGA = 0.75, 0.10
I_VISIVEL_A = 5e-4  # corrente a partir da qual um LED se vê aceso (como em eletrico.apply)

def _media(pts: list[tuple[float, float]]) -> float | None:
    """Média no tempo (trapézios) de uma série (t, valor); o último valor se só há um ponto."""
    if not pts:
        return None
    if len(pts) == 1 or pts[-1][0] - pts[0][0] <= 0:
        return pts[-1][1]
    area = sum((t1 - t0) * (v0 + v1) / 2 for (t0, v0), (t1, v1) in itertools.pairwise(pts))
    return area / (pts[-1][0] - pts[0][0])


TEXTOS = {
    "led": ("aceso", "apagado"),
    "rele": ("ligado", "desligado"),
    "carga": ("COM–NO fechado", "COM–NC fechado"),
    "sinal": ("nível alto", "nível baixo"),
    "low-side": ("conduz (carga à massa)", "aberta"),
    "high-side": ("dá tensão à carga", "aberta"),
}


@dataclass
class OutputModel:
    """Periférico comandado por um GPIO: LED, relé, carga num relé, sinal digital."""

    p: Periferico
    ativo: bool = False
    transicoes: int = 0
    brilho: float = 1.0  # com PWM no pino: a fração do tempo em que conduz
    onda: str = ""  # "PWM 25 % a 1 kHz"

    @property
    def saida(self) -> str:
        """Saída com transístor para uma carga de fora da placa (ex.: a bobina de um contactor): "low-side"
        puxa-a à massa, "high-side" dá-lhe a alimentação; "" se não é uma."""
        return self.p.detalhes.get("saida") or ""

    @property
    def solto(self) -> bool:
        """Ligado com o pino do MCU solto: antes de o firmware o pôr como saída e em reset."""
        return bool((self.p.detalhes.get("eletrico") or {}).get("solto"))

    def _pwm(self, onda) -> bool:
        """O pino tem um PWM: um LED vê-se com menos brilho, um relé liga pela tensão média na bobina."""
        alto = self.p.tipo == "sinal" and not self.saida or self.p.ativo == "alto"
        f = onda.alto if alto else 1 - onda.alto
        if self.p.tipo in ("rele", "carga"):
            on = f >= (PWM_LARGA if self.ativo else PWM_LIGA)
        else:
            on = True
        texto = onda.texto() if alto or self.p.tipo == "sinal" else onda._replace(alto=f).texto()
        antes = (self.ativo, self.brilho, self.onda)
        self.transicoes += on != self.ativo
        self.ativo, self.brilho, self.onda = on, round(f, 4), texto
        return antes != (self.ativo, self.brilho, self.onda)

    def update(self, gpio: GpioState) -> bool:
        level = gpio.level(self.p.gpio)
        driven = gpio.is_output(self.p.gpio)
        onda = gpio.onda(self.p.gpio) if driven and self.p.ativo in ("alto", "baixo") else None
        if onda is not None:
            return self._pwm(onda)
        tinha, self.onda, self.brilho = bool(self.onda), "", 1.0
        return self._nivel(level, driven) or tinha

    def _nivel(self, level: int, driven: bool) -> bool:
        if self.p.ativo == "circuito":  # decidido pela solução DC em cada passo (`circuito`)
            return False
        if self.p.ativo in ("sempre", "nunca"):  # decidido pelo modelo elétrico
            on = self.p.ativo == "sempre"
        elif self.p.tipo == "sinal" and not self.saida:
            on = driven and level == 1
        elif not driven:  # pino solto: o que o circuito faz sem o MCU (ex.: um pull-up na base)
            on = self.solto
        else:
            on = level == (1 if self.p.ativo == "alto" else 0)
        if on != self.ativo:
            self.ativo = on
            self.transicoes += 1
            return True
        return False

    def circuito(self, sol) -> bool:
        """Aceso/fechado pelo que o circuito dá (dc.Solucao); True se mudou. Uma saída para fora da placa
        precisa da solução com a carga de teste no pino (`Simulacao._cargas_das_saidas`)."""
        if self.p.ativo != "circuito":
            return False
        c = sol.componentes.get(self.p.ref, {})
        if self.p.tipo == "carga":
            on = bool(sol.reles.get(self.p.detalhes.get("rele")))
        elif self.saida:
            on = eletrico.saida_liga(self.p, sol)
        elif self.p.tipo == "rele":
            on = bool(sol.reles.get(self.p.ref))
            self.p.detalhes["eletrico"] = {"i_bobina_ma": round(abs(c.get("i_a") or 0.0) * 1000, 2)}
        else:
            i = c.get("i_a") or 0.0
            on = i >= float(self.p.detalhes.get("i_visivel_a", I_VISIVEL_A))
            self.p.detalhes["eletrico"] = {"i_ma": round(i * 1000, 2)}
        if on != self.ativo:
            self.ativo = on
            self.transicoes += 1
            return True
        return False

    def mostrar_onda(self, onda) -> bool:
        """O texto e o brilho de um LED com PWM (ou sem), sem mexer em estar aceso; True se mudou."""
        antes = (self.brilho, self.onda)
        if onda is None:
            self.brilho, self.onda = 1.0, ""
        else:
            alto = onda.alto if self.p.ativo == "alto" else 1 - onda.alto
            self.brilho, self.onda = round(alto, 4), onda._replace(alto=alto).texto()
        return antes != (self.brilho, self.onda)

    def alimentado(self, tensoes: dict[str, float]) -> bool:
        """LED de alimentação (sem GPIO): aceso só com tensão no rail que o alimenta.

        Recebe as tensões dos rails (energia.Estado.tensoes); True se o estado mudou.
        """
        el = self.p.detalhes.get("eletrico") or {}
        if self.p.gpio >= 0 or self.p.tipo != "led" or self.p.ativo == "nunca" or not el.get("rail"):
            return False
        v = tensoes.get(el["rail"])
        if v is None:  # rail que o modelo de energia não segue: fica como está
            return False
        on = el.get("v_min") is not None and v >= el["v_min"]
        if on != self.ativo:
            self.ativo = on
            self.transicoes += 1
            return True
        return False

    def card(self) -> dict:
        on_txt, off_txt = TEXTOS.get(self.saida or self.p.tipo, ("ligado", "desligado"))
        avaria = self.p.detalhes.get("avaria", "")
        return {
            "tipo": self.p.tipo,
            "ref": self.p.ref,
            "gpio": self.p.gpio,
            "local": self.p.local,
            "conector": self.p.conector,
            "detalhes": self.p.detalhes,
            "cor": self.p.detalhes.get("cor", "vermelho"),
            "aceso": self.ativo,
            "transicoes": self.transicoes,
            "texto": "não funciona" if avaria else (on_txt if self.ativo else off_txt) + (f" · {self.onda}" if self.onda else ""),
            "brilho": self.brilho if self.ativo else 0.0,
            "avaria": avaria,
            "modo": self.p.ativo,
            "eletrico": self.p.detalhes.get("eletrico"),
        }


@dataclass
class SupplyModel:
    """Fonte ou bateria externa ligada a um conector."""

    p: Periferico
    ligada: bool = True
    energia: dict = field(default_factory=dict)  # tensão, corrente, carga (energia.Estado.fontes[ref])
    reguladores: list = field(default_factory=list)

    def update(self, gpio: GpioState) -> bool:
        return False

    def card(self) -> dict:
        v = self.p.detalhes.get("tensao_v")
        e = self.energia
        if not self.ligada:
            texto = "desligada"
        elif e:
            texto = f"{e['tensao']:.2f} V · {e['corrente_ma']:.0f} mA"
            if e.get("carga_pct") is not None:
                texto += f" · {e['carga_pct']:.0f} %"
            texto = texto.replace(".", ",")
        else:
            texto = f"{v:.1f} V".replace(".", ",") if v is not None else "ligada"
        return {
            "energia": e,
            "reguladores": self.reguladores,
            "tipo": self.p.tipo,
            "ref": self.p.ref,
            "gpio": -1,
            "local": self.p.local,
            "conector": self.p.conector,
            "detalhes": self.p.detalhes,
            "aceso": self.ligada,
            "texto": texto,
        }


@dataclass
class InputModel:
    """Botão, interruptor ou sinal de entrada (na placa ou ligado a um conector).

    O estado muda na janela e chega ao firmware pelo registo GPIO_IN quando o QEMU
    tem o patch do pcbsim (`pcbsim instalar-qemu --compilar`). O botão de reset
    (pino EN) reinicia o chip.
    """

    p: Periferico
    transicoes: int = 0

    def __post_init__(self):
        d = self.p.detalhes
        self.ativo = bool(d.get("premido")) if self.p.tipo != "entrada" else bool(d.get("nivel"))
        self.tensao = float(d.get("tensao_v", 0.0))  # só para "analogico"

    @property
    def analogico(self) -> bool:
        return self.p.tipo == "analogico"

    def update(self, gpio: GpioState) -> bool:
        return False

    def set(self, valor) -> bool:
        if self.analogico:
            v = max(0.0, min(float(valor), float(self.p.detalhes.get("tensao_max_v", 3.3))))
            if abs(v - self.tensao) < 1e-4:
                return False
            self.tensao = v
            self.p.detalhes["tensao_v"] = round(v, 4)
            self.transicoes += 1
            return True
        if bool(valor) == self.ativo:
            return False
        self.ativo = bool(valor)
        self.transicoes += 1
        if self.p.tipo == "entrada":
            self.p.detalhes["nivel"] = int(self.ativo)
        else:
            self.p.detalhes["premido"] = self.ativo
        return True

    def nivel(self) -> int:
        """Nível no pino do MCU (um botão ativo a nível baixo puxa o pino a 0)."""
        if self.p.tipo == "entrada":
            return int(self.ativo)
        return int(self.ativo) if self.p.ativo == "alto" else int(not self.ativo)

    firmware: bool = False  # o firmware vê esta entrada?

    def card(self) -> dict:
        if self.analogico:
            texto = f"{self.tensao:.2f} V".replace(".", ",")
        elif self.p.tipo == "reset":
            texto = "premido: chip em reset" if self.ativo else "solto"
        elif self.p.tipo == "entrada":
            texto = "nível alto" if self.ativo else "nível baixo"
        elif self.p.tipo == "interruptor":
            texto = "ligado" if self.ativo else "desligado"
        else:
            texto = "premido" if self.ativo else "solto"
        return {
            "tipo": self.p.tipo,
            "ref": self.p.ref,
            "gpio": self.p.gpio,
            "local": self.p.local,
            "conector": self.p.conector,
            "detalhes": self.p.detalhes,
            "aceso": self.ativo,
            "transicoes": self.transicoes,
            "texto": texto if self.p.gpio < 0 or self.analogico else f"{texto} · pino a {self.nivel()}",
            "tensao": self.tensao if self.analogico else None,
            "tensao_max": float(self.p.detalhes.get("tensao_max_v", 3.3)) if self.analogico else None,
            "modo": self.p.ativo,
            "entrada": True,
            "firmware": self.firmware,
            "cor": "vermelho",
        }


@dataclass
class I2cModel:
    """Ecrã OLED ou sensor ligado ao I2C (respondem no firmware pelo QEMU do pcbsim)."""

    p: Periferico
    firmware: bool = False
    estado: dict = field(default_factory=dict)  # ecrã: ligado, invertido, contraste...
    imagem: str = ""  # ecrã: 1024 bytes em hexadecimal (8 páginas x 128 colunas)
    transicoes: int = 0

    def update(self, gpio: GpioState) -> bool:
        return False

    @property
    def ativo(self) -> bool:
        return not self.p.detalhes.get("avaria")

    def set(self, valor) -> bool:
        """Sensor: novo valor medido ({"temperatura_c": .., "humidade": ..})."""
        if self.p.tipo != "sensor" or not isinstance(valor, dict):
            return False
        d, mudou = self.p.detalhes, False
        for k, lim in (("temperatura_c", (-40.0, 125.0)), ("humidade", (0.0, 100.0))):
            if valor.get(k) is not None:
                v = max(lim[0], min(lim[1], float(valor[k])))
                if abs(v - float(d.get(k, 0))) > 1e-6:
                    d[k] = round(v, 3)
                    mudou = True
        self.transicoes += mudou
        return mudou

    def card(self) -> dict:
        d = self.p.detalhes
        avaria = d.get("avaria", "")
        if self.p.tipo == "sensor":
            texto = f"{float(d.get('temperatura_c', 0)):.1f} °C · {float(d.get('humidade', 0)):.0f} %".replace(".", ",")
        else:
            texto = "desligado" if not self.estado.get("ligado") else "ligado"
        return {
            "tipo": self.p.tipo,
            "ref": self.p.ref,
            "gpio": self.p.gpio,
            "local": self.p.local,
            "conector": self.p.conector,
            "detalhes": d,
            "aceso": bool(self.estado.get("ligado")) if self.p.tipo == "ecra" else True,
            "transicoes": self.transicoes,
            "texto": "não responde" if avaria else texto,
            "avaria": avaria,
            "firmware": self.firmware,
            "estado": self.estado,
            "imagem": self.imagem,
            "i2c": True,
        }


def ecra_pixeis(imagem_hex: str, estado: dict | None = None) -> list[list[int]]:
    """Imagem do SSD1306 (páginas de 8 linhas) -> 64 linhas x 128 colunas de 0/1, como se vê no vidro.

    Os módulos habituais montam o vidro de forma que, com remapeamento de segmentos
    (A1) e varrimento invertido (C8), o píxel (0,0) da RAM fica em cima à esquerda; é
    o que as bibliotecas (Adafruit, U8g2) enviam. Sem eles, a imagem sai espelhada.
    """
    estado = estado or {}
    ram = bytes.fromhex(imagem_hex) if imagem_hex else bytes(1024)
    inv, tudo, ini = estado.get("invertido", 0), estado.get("tudo_aceso", 0), estado.get("linha_ini", 0)
    vx, vy = estado.get("virado_x", 1), estado.get("virado_y", 1)
    linhas = []
    for y in range(64):
        ry = (y + ini) % 64
        pg, bit = divmod(ry, 8)
        lin = [(1 if tudo else (ram[pg * 128 + x] >> bit) & 1) ^ inv for x in range(128)]
        linhas.append(lin if vx else lin[::-1])
    return linhas if vy else linhas[::-1]


def ecra_texto(imagem_hex: str, estado: dict | None = None) -> str:
    """O ecrã em texto (2 linhas de píxeis por carácter), para o terminal."""
    if estado and not estado.get("ligado"):
        return "(ecrã desligado)"
    px = ecra_pixeis(imagem_hex, estado)
    car = {(0, 0): " ", (1, 0): "▀", (0, 1): "▄", (1, 1): "█"}
    return "\n".join("".join(car[(a, b)] for a, b in zip(px[y], px[y + 1])).rstrip() for y in range(0, 64, 2))


@dataclass
class AdcIsoladoModel:
    """ADC isolado na placa (AMC131M03 no GP-SPI2 do ESP32-S3): mede as tensões do sistema de tração."""

    p: Periferico
    firmware: bool = False
    tensoes: dict = field(default_factory=dict)  # canal -> V na entrada do divisor (lado do conector)
    transicoes: int = 0
    _mostradas: dict = field(default_factory=dict)
    pinos: dict = field(default_factory=dict)  # canal -> V no pino do ADC, com a placa no ngspice

    def update(self, gpio: GpioState) -> bool:
        return False

    def ain_uv(self) -> list[float]:
        out = [0.0, 0.0, 0.0]
        for c in self.p.detalhes.get("canais", []):
            out[c["canal"]] = self.pinos[c["canal"]] * 1e6 if c["canal"] in self.pinos else self.tensoes.get(c["canal"], 0.0) * c["ganho"] * 1e6
        return out

    def card(self) -> dict:
        partes = [f"CH{c['canal']} {self.tensoes.get(c['canal'], 0.0):.1f} V".replace(".", ",") for c in self.p.detalhes.get("canais", [])]
        return {
            "tipo": self.p.tipo, "ref": self.p.ref, "gpio": self.p.detalhes.get("drdy", -1), "local": self.p.local,
            "conector": "", "detalhes": self.p.detalhes, "aceso": self.firmware, "transicoes": self.transicoes,
            "texto": " · ".join(partes) if self.firmware else "não responde (QEMU sem o ADC isolado)",
            "firmware": self.firmware,
        }


@dataclass
class MonitorModel:
    """INA226 na placa: mede a corrente numa resistência e a tensão do VBUS, e o firmware lê-o pelo I2C."""

    p: Periferico
    firmware: bool = False
    alimentado: bool = False
    shunt_v: float = 0.0  # entre IN+ e IN−
    bus_v: float = 0.0
    transicoes: int = 0
    enviado: tuple = ()  # (alimentado, shunt, bus) que o QEMU tem
    mostrado: tuple = (-1e9, False, 0.0, 0.0)  # (t, alimentado, shunt, bus) do último cartão
    fora_de_escala: bool = False  # já se disse

    def update(self, gpio: GpioState) -> bool:
        return False

    @property
    def ativo(self) -> bool:
        return not self.p.detalhes.get("avaria")

    @property
    def corrente(self) -> float | None:
        r = self.p.detalhes.get("shunt_ohm")
        return self.shunt_v / r if r else None

    def medir(self, vs: float, shunt_v: float, bus_v: float) -> bool:
        """As tensões nos pinos agora. True se o QEMU ainda não as tem (uma diferença de meio bit não conta)."""
        self.alimentado = vs >= (monitores.VS_POR_V if self.alimentado else monitores.VS_MIN_V)
        self.shunt_v, self.bus_v = shunt_v, bus_v
        antes = self.enviado
        if antes and antes[0] == self.alimentado and abs(antes[1] - shunt_v) < monitores.SHUNT_LSB_V / 2 and abs(antes[2] - bus_v) < monitores.BUS_LSB_V / 2:
            return False
        self.enviado = (self.alimentado, shunt_v, bus_v)
        return True

    def mostrar(self, t: float) -> bool:
        """O cartão mudou o bastante para se mostrar outra vez (no máximo a cada 0,25 s)?"""
        _, alimentado, shunt, bus = self.mostrado
        mudou = alimentado != self.alimentado or abs(shunt - self.shunt_v) > max(1e-5, 0.02 * abs(shunt)) or abs(bus - self.bus_v) > max(0.01, 0.01 * abs(bus))
        if not mudou or t - self.mostrado[0] < 0.25:
            return False
        self.mostrado = (t, self.alimentado, self.shunt_v, self.bus_v)
        return True

    def card(self) -> dict:
        d, i = self.p.detalhes, self.corrente
        avaria = d.get("avaria", "")
        partes = [f"{self.shunt_v * 1000:.3f} mV no shunt", f"{self.bus_v:.2f} V"]
        if i is not None:
            partes.insert(0, f"{i:.3f} A" if abs(i) >= 1 else f"{i * 1000:.1f} mA")
        texto = " · ".join(partes).replace(".", ",")
        if avaria:
            texto = "não responde"
        elif not self.alimentado:
            texto = "sem alimentação no VS"
        elif not self.firmware:
            texto += " (o firmware não o lê: este QEMU não tem o INA226)"
        return {
            "tipo": self.p.tipo, "ref": self.p.ref, "gpio": d.get("sda_gpio", -1), "local": self.p.local, "conector": "",
            "detalhes": d, "aceso": self.firmware and self.alimentado, "transicoes": self.transicoes, "texto": texto, "avaria": avaria,
            "firmware": self.firmware, "i2c": True, "shunt_v": round(self.shunt_v, 8), "bus_v": round(self.bus_v, 5),
            "corrente_a": round(i, 6) if i is not None else None,
        }


@dataclass
class CanModel:
    """Nó CAN externo: mensagens periódicas para o firmware e as que o firmware envia."""

    p: Periferico
    firmware: bool = False
    ultimas: dict = field(default_factory=dict)  # id -> (t_ms, dados em hex, quantas)
    transicoes: int = 0
    # Quando o nó do QEMU (pcbsim_can.c) envia cada periódica, para o osciloscópio: a mesma
    # regra do patch (uma nova começa já; a que mantém ID e período mantém a fase).
    agenda: dict = field(default_factory=dict)  # (id, período ms) -> [próximo t (s, tempo do QEMU), id, dados]

    def programar(self, t: float) -> None:
        nova = {}
        for v in self.periodicos:
            ident, _, resto = v.partition("#")
            dados, _, per = resto.partition("@")
            try:
                chave = (ident.lower(), int(per or 100))
            except ValueError:
                continue
            antes = self.agenda.get(chave)
            nova[chave] = [antes[0] if antes else t, ident, dados]
        self.agenda = nova

    def enviadas_ate(self, t: float) -> list[tuple[float, str, str]]:
        """As mensagens periódicas que o nó enviou até t (com o fio cortado não envia)."""
        out = []
        for (_, per), item in self.agenda.items():
            while item[0] <= t:
                if not self.p.detalhes.get("desligado"):
                    out.append((item[0], item[1], item[2]))
                item[0] += per / 1000
        return sorted(out)

    def update(self, gpio: GpioState) -> bool:
        return False

    @property
    def periodicos(self) -> list[str]:
        return list(self.p.detalhes.get("periodicos", []))

    def set(self, valor) -> bool:
        """"100#01": muda os dados da mensagem periódica com esse ID (ou junta-a, a 100 ms);
        "100#01@50": com período; lista: substitui todas."""
        if isinstance(valor, list):
            novos = [str(v) for v in valor]
        else:
            txt = str(valor).strip()
            ident, _, resto = txt.partition("#")
            dados, _, per = resto.partition("@")
            novos, achou = [], False
            for v in self.periodicos:
                i2, _, r2 = v.partition("#")
                d2, _, p2 = r2.partition("@")
                if i2.lower() == ident.lower():
                    novos.append(f"{ident}#{dados}@{per or p2}")
                    achou = True
                else:
                    novos.append(v)
            if not achou:
                novos.append(f"{ident}#{dados}@{per or 100}")
        if len(novos) > CAN_MAX_PERIODICAS or not all(valida_frame(v, True) for v in novos):
            raise ValueError("esperava ID#dados@ms (ex.: 100#01@50)")
        if novos == self.periodicos:
            return False
        self.p.detalhes["periodicos"] = novos
        self.transicoes += 1
        return True

    def recebidas(self, frames) -> bool:
        mudou = False
        for t, ident, dados in frames:
            antes = self.ultimas.get(ident)
            self.ultimas[ident] = (t, dados, (antes[2] if antes else 0) + 1)
            mudou = mudou or antes is None or antes[1] != dados
        return mudou

    def card(self) -> dict:
        rx = " · ".join(f"{i}#{d}" for i, (t, d, n) in sorted(self.ultimas.items()))
        return {
            "tipo": self.p.tipo, "ref": self.p.ref, "gpio": -1, "local": self.p.local, "conector": self.p.conector,
            "detalhes": self.p.detalhes, "aceso": self.firmware, "transicoes": self.transicoes,
            "texto": f"envia {', '.join(self.periodicos) or 'nada'}; recebe {rx or 'nada'}",
            "recebidas": {i: {"t_ms": t, "dados": d, "n": n} for i, (t, d, n) in self.ultimas.items()},
            "firmware": self.firmware,
        }


@dataclass
class TracaoModel:
    """Sistema de tração fora da placa (precarga.SistemaTracao)."""

    p: Periferico
    sistema: object = None
    transicoes: int = 0
    no_circuito: bool = False  # está na netlist do ngspice: os valores das peças dele já não mudam
    _ultimo: tuple = ()

    def __post_init__(self):
        from .precarga import sistema_de

        self.sistema = sistema_de(self.p.detalhes)

    def update(self, gpio: GpioState) -> bool:
        return False

    def set(self, valor) -> bool:
        """"acumulador_v=400", "f2_aberto=1", "colados=pre,air_mais", ou um dict."""
        from .precarga import NOMES_RELES, PARAMS_NO_CIRCUITO, PARAMS_NUM, aplicar_falhas

        if isinstance(valor, str):
            k, _, v = valor.partition("=")
            valor = {k.strip(): v.strip()}
        d = self.p.detalhes
        novos = {}
        for k, v in valor.items():
            if k in PARAMS_NUM:
                novos[k] = float(str(v).replace(",", "."))
                if self.no_circuito and k in PARAMS_NO_CIRCUITO and novos[k] != getattr(self.sistema, k):
                    raise ValueError(f"{k} é o valor de uma peça do circuito: muda-se antes de a simulação começar")
            elif k in ("colados", "nao_fecham", "aux_partidos"):
                novos[k] = [x.strip() for x in (v.split(",") if isinstance(v, str) else v) if x.strip()]
                if mal := [x for x in novos[k] if x not in NOMES_RELES]:
                    raise ValueError(f"{k}: não há o relé {', '.join(mal)} (há {', '.join(NOMES_RELES)})")
            elif k == "f2_aberto":
                novos[k] = str(v).lower() not in ("0", "false", "nao", "não", "")
            else:  # um nome mal escrito não pode passar por uma falha que não aconteceu
                raise ValueError(f"o sistema de tração não tem {k!r}")
        for k, v in novos.items():
            d[k] = v
            if k in PARAMS_NUM:
                setattr(self.sistema, k, v)
        aplicar_falhas(self.sistema, d)
        self.transicoes += 1
        return True

    def estado(self) -> tuple:
        s = self.sistema
        pct = round(100 * s.v_veiculo() / s.acumulador_v) if s.acumulador_v > 0 else 0
        return tuple(r.fechado for r in s.reles.values()) + (pct // 5,)

    def card(self) -> dict:
        s = self.sistema
        reles = ", ".join(f"{n.replace('_mais', '+').replace('_menos', '−').replace('air', 'AIR')} {'fechado' if r.fechado else 'aberto'}" for n, r in s.reles.items())
        pct = 100 * s.v_veiculo() / s.acumulador_v if s.acumulador_v > 0 else 0
        texto = f"acumulador {s.acumulador_v:.0f} V · veículo {s.v_veiculo():.0f} V ({pct:.0f} %) · {reles}".replace(".", ",")
        return {
            "tipo": self.p.tipo, "ref": self.p.ref, "gpio": -1, "local": self.p.local, "conector": self.p.conector,
            "detalhes": self.p.detalhes, "aceso": any(r.fechado for r in s.reles.values()), "transicoes": self.transicoes,
            "texto": texto, "v_acumulador": s.acumulador_v, "v_veiculo": round(s.v_veiculo(), 2),
            "reles": {n: r.fechado for n, r in s.reles.items()},
        }


ENTRADAS = ("botao", "interruptor", "entrada", "reset", "analogico")
I2C = ("ecra", "sensor")
ESTADOS_PINO = {"z": "z", "solto": "z", "entrada": "z", "0": "0", "baixo": "0", "1": "1", "alto": "1"}


@dataclass
class PinoModel:
    """Um GPIO do MCU numa placa sem firmware: o utilizador põe-no a 0, a 1 ou solto
    (entrada, alta impedância) no painel, como faria o firmware.

    Não vai para o `.pcb_sim`: existe só enquanto a placa corre sem firmware. Solto,
    mostra a tensão que o circuito põe no pino (dc.Solucao) e o nível que o MCU leria."""

    p: Periferico
    estado: str = "z"  # "z" | "0" | "1"
    transicoes: int = 0
    tensao: float | None = None  # V na net do pino, pela última solução do circuito
    vdd: float = 3.3
    v_max: float | None = None  # máximo absoluto do pino (ficha do MCU, `v_max_pino_v`)

    @property
    def so_entrada(self) -> bool:
        return bool(self.p.detalhes.get("so_entrada"))

    def set(self, valor) -> bool:
        if isinstance(valor, bool):
            novo = "1" if valor else "0"
        else:
            novo = ESTADOS_PINO.get(str(valor).strip().lower())
        if novo is None:
            raise ValueError(f"{self.p.ref}: estado {valor!r} desconhecido (usa 0, 1 ou solto)")
        if novo != "z" and self.so_entrada:
            raise ValueError(f"{self.p.ref}: o {self.p.detalhes.get('nome')} só pode ser entrada")
        if novo == self.estado:
            return False
        self.estado = novo
        self.transicoes += 1
        return True

    def ler(self, sol) -> bool:
        """Guarda a tensão que o circuito dá no pino; True se mudou o que o cartão mostra."""
        return self.ler_tensao(sol.tensao(self.p.net) if sol is not None else None)

    def ler_tensao(self, v: float | None, casas: int = 3) -> bool:
        """Guarda a tensão `v` (V) da net do pino; True se mudou. Pelo ngspice usa-se `casas=2`
        (10 mV, como o cartão mostra): num transitório a tensão muda em todos os passos."""
        v = None if v is None else round(v, casas) + 0.0  # + 0,0: sem "-0,00 V"
        if v == self.tensao:
            return False
        self.tensao = v
        return True

    def nivel_lido(self) -> int | None:
        """O que o MCU leria no pino (limiares do CMOS), ou None com o pino flutuante."""
        if self.estado != "z":
            return int(self.estado)
        if self.tensao is None:
            return None
        if self.tensao >= VIH_FRACAO * self.vdd:
            return 1
        if self.tensao <= VIL_FRACAO * self.vdd:
            return 0
        return None

    def card(self) -> dict:
        v = "" if self.tensao is None else f" · {self.tensao:.2f} V".replace(".", ",")
        if self.estado == "z":
            lido = self.nivel_lido()
            texto = "solto" + (v or " · flutuante") + ("" if lido is None or not v else f" · lê {lido}")
        else:
            texto = f"saída a {self.estado}{v}"
        acima = self.v_max is not None and self.tensao is not None and self.tensao > self.v_max
        if acima:  # o modelo DC não tem os díodos de proteção do pino: na placa real passa corrente por eles
            texto += f" · acima do máximo do pino ({self.v_max:g} V)".replace(".", ",")
        return {
            "tipo": "pino",
            "ref": self.p.ref,
            "gpio": self.p.gpio,
            "local": "placa",
            "conector": self.p.conector,
            "detalhes": self.p.detalhes,
            "aceso": self.estado == "1",
            "estado": self.estado,
            "transicoes": self.transicoes,
            "texto": texto,
            "tensao": self.tensao,
            "lido": self.nivel_lido(),
            "acima_do_maximo": acima,
            "modo": "",
            "entrada": True,
            "firmware": True,
            "cor": "verde",
        }

    def update(self, gpio: GpioState) -> bool:
        return False


def pinos_sem_firmware(ambiente: Ambiente) -> list[PinoModel]:
    """Um `PinoModel` por GPIO do MCU cuja net chega a outra peça da placa."""
    from .board import FAMILIAS, nome_gpio

    mcu = ambiente.mcu
    placa = getattr(ambiente, "dc", None)
    if mcu is None:
        return []
    so_entrada = set(FAMILIAS.get(mcu.familia, {}).get("so_entrada", ()))
    if placa is not None:
        outras: dict[str, set[str]] = {}
        for c in so_montadas(placa.nl).components.values():
            for pin in c.pins.values():
                if pin.net:
                    outras.setdefault(pin.net, set()).add(c.ref)
        gpio_net = {g: n for g, n in placa.gpio_net.items() if outras.get(n, set()) - {mcu.ref}}
        vdd = float(placa.drive.get("v", 3.3))
        v_max = placa.drive.get("v_max")
    else:
        gpio_net = {g: "" for g in mcu.gpio_por_pino.values()}
        vdd, v_max = 3.3, None
    out = []
    for g in sorted(gpio_net):
        nome = nome_gpio(mcu.familia, g)
        p = Periferico("pino", f"{mcu.ref}.{nome}", g, "", gpio_net[g],
                       {"nome": nome, "net": gpio_net[g], "so_entrada": g in so_entrada}, local="placa",
                       conector=f"{mcu.ref}.{nome}")
        out.append(PinoModel(p, vdd=vdd, v_max=v_max))
    return out


class _EstadoBancada:
    """O lugar do GpioState numa placa sem firmware: o nível de cada pino é o que o
    utilizador pôs no painel ("0", "1" ou "z")."""

    def __init__(self, familia: str):
        self.familia = familia
        self.niveis: dict[int, str] = {}
        self.sinal: dict = {}

    def periferico(self, gpio: int) -> str | None:
        return None

    def level(self, gpio: int) -> int:
        return 1 if self.niveis.get(gpio) == "1" else 0

    valor = level

    def onda(self, gpio: int) -> None:
        return None

    def nivel(self, gpio: int) -> str:
        return self.niveis.get(gpio, "z")

    def sem_modelo(self, gpio: int) -> None:
        return None

    def is_output(self, gpio: int) -> bool:
        return self.niveis.get(gpio, "z") != "z"

    def solto(self, gpio: int) -> bool:
        return not self.is_output(gpio)


@dataclass
class _TrackerBancada:
    state: _EstadoBancada
    on_change: Callable | None = None

    def bitrate_can(self) -> float | None:
        return None


def make_model(p: Periferico):
    if p.tipo in I2C:
        return I2cModel(p)
    if p.tipo == "adc_isolado":
        return AdcIsoladoModel(p)
    if p.tipo == "monitor_i2c":
        return MonitorModel(p)
    if p.tipo == "can":
        return CanModel(p)
    if p.tipo == "pre_carga":
        return TracaoModel(p)
    if p.tipo in ENTRADAS:
        return InputModel(p)
    if p.detalhes.get("avaria"):  # existe no esquemático, mas o cobre da PCB não o liga
        return OutputModel(p)
    if p.tipo in ("fonte", "bateria"):
        return SupplyModel(p, ligada=not p.detalhes.get("desligada"))
    if p.ativo == "circuito":  # o estado vem da solução DC da placa
        return OutputModel(p)
    if p.gpio < 0:  # ex.: LED de alimentação, aceso enquanto a placa tem energia
        return OutputModel(p, ativo=p.ativo != "nunca")
    m = OutputModel(p)
    m.ativo = p.ativo == "sempre" or (p.ativo in ("alto", "baixo") and m.solto)  # o pino ainda está solto
    return m


@dataclass
class Evento:
    t: float
    tipo: str  # "serie" | "periferico" | "sistema"
    dados: dict


@dataclass
class Simulacao:
    ambiente: Ambiente
    flash_image: Path
    qemu: str | None = None
    listeners: list[Callable[[Evento], None]] = field(default_factory=list)
    placa: dict | None = None  # geometria da PCB (kicad_pcb.parse_pcb) para a vista 3D
    nome: str = ""
    passo_s: float | None = None  # passo do relógio do pcbsim (s); None = tempo real
    icount: bool = False  # com o relógio: -icount, o mesmo resultado em todas as corridas
    ritmo_real: bool = False  # por passos: não andar mais depressa do que o relógio do Mac
    # Placa com MCU mas sem firmware: o MCU não corre; os pinos põem-se à mão no painel
    # (`PinoModel`) e o resto (circuito, energia, instrumentos) anda com o relógio do pcbsim.
    sem_firmware: bool = False
    # Com a libngspice, a placa inteira anda no tempo no ngspice (condensadores, 555, ampops,
    # comparadores, portas lógicas), a par do firmware se o houver: os LEDs, os relés, as saídas e as
    # entradas do MCU seguem-no; a solução DC continua para o multímetro e a térmica. False (ou sem
    # ngspice) = só DC.
    circuito_spice: bool = True
    resistencia_pistas: bool = True  # com o circuito no tempo, o cobre da placa tem resistência (`pistas.py`)
    # Só no modo por passos: chamadas no fim de cada passo, com o tempo, e com as tramas [(t, ID, dados)] que o
    # firmware enviou pelo CAN (`pcbsim testar`).
    ao_passo: list[Callable[[float], None]] = field(default_factory=list)
    ao_can: list[Callable[[list], None]] = field(default_factory=list)

    def __post_init__(self):
        if self.passo_s is not None and not self.passo_s > 0:  # um passo ≤ 0 nunca faz andar o tempo
            raise ValueError(f"o passo do relógio tem de ser positivo (deu {self.passo_s * 1000:g} ms)")
        if self.ambiente.mcu is None:
            self.sem_firmware = False
        if self.sem_firmware and self.passo_s is None:
            self.passo_s = _SemFirmware.passo_s
        self.models = self._fazer_modelos(self.ambiente)
        if self.ambiente.alimentacao:  # placa sem energia: nada na placa acende
            for m in self.models:
                if isinstance(m, OutputModel):
                    m.ativo = False
        self.serial: list[str] = []
        self._lock = threading.Lock()
        self.osc = osciloscopio.Registo()  # flancos de cada GPIO, para o osciloscópio
        self.energia = None  # último energia.Estado
        self._sem_modelo: set[int] = set()  # pinos de periféricos que não se simulam, já avisados
        self._brownout = False  # o chip está em reset por falta de tensão (ou com o EN à massa)
        self.houve_brownout = False
        self._a_ligar = False  # no `start`, antes de o firmware correr: os avisos saem depois
        self._motivo_reset = ""
        familia = self.ambiente.mcu.familia if self.ambiente.mcu else "esp32"
        self.runner = self._criar_runner(familia)
        if self.passo_s is not None or self.ambiente.mcu is not None:  # sem MCU: o passo do _SemFirmware
            self.runner.passo_s = self.passo_s
        self.runner.icount = self.icount
        self._t_extra = 0.0  # tempo passado com o chip em reset (o QEMU parado, o resto não)
        self._agenda: list[tuple[float, int, str, object]] = []  # (t, ordem, ref, valor)
        self._n_agenda = 0
        self.erro: str = ""  # porque é que a simulação parou antes do tempo, se parou
        self._pendentes: list[Callable[[], object]] = []  # pedidos da janela, para o fim do passo
        self._ciclo_thread: threading.Thread | None = None
        self._fim: float | None = None  # `wait()`: o relógio por passos para aqui
        self._recusa = ""  # porque é que a última entrada não foi aceite, se se sabe
        self._iniciada = False
        self._parar = False
        self._circuito_sujo = True  # uma entrada do circuito mudou: resolver no fim do passo
        self._i_circuito: dict[str, float] | None = None  # corrente de cada rail pela solução DC (None: ainda não se sabe)
        self._nivel_circ: dict[int, int] = {}  # GPIO de entrada -> nível que o circuito impõe
        self._v_circ: dict[int, float] = {}  # GPIO com ADC -> tensão que o circuito põe no pino
        self._enviados: dict[int, int] | None = None  # últimos níveis mandados ao QEMU
        self._sem_efeito: set[int] = set()  # GPIO de um botão da placa premido que não chega ao pino (pista em falta)
        # Co-simulação com o ngspice (osciloscópio analógico): só enquanto a janela a pede.
        self.cosim = None  # cosim.CoSim a correr
        self._cosim_t0 = 0.0  # tempo da simulação em que começou
        # GPIO -> [(t, nível)] que o firmware escreveu e o ngspice ainda não correu, e o último nível que ele levou
        self._flancos: dict[int, list[tuple[float, str]]] = {}
        self._lock_flancos = threading.Lock()
        self._nivel_pino: dict[int, str] = {}
        # Bits da UART e do CAN que vão para o ngspice, com uma ponta analógica por perto (`_quer_bits`):
        # pino ou net -> [(t, 0 ou 1)] por correr; `_bits_fim`: quando a linha volta a ficar livre.
        self._bits: dict[int | str, list[tuple[float, int]]] = {}
        self._bits_v: dict[int | str, int] = {}
        self._bits_fim: dict[str, float] = {}
        self._perto_de: dict[str, set[str]] = {}
        self._pares_can: list[tuple[str, str]] | None = None
        self._cosim_quer: set[str] = set()  # pontas do osciloscópio: nets, ou pads ("GND@J1.2")
        self._mm: dict[str, float] = {}  # pontas do multímetro -> quando se leram pela última vez
        self._cosim_pedido = 0.0  # quando foi o último pedido (relógio do Mac)
        self._cosim_erro = ""
        self._cosim_erro_nets: set[str] = set()  # as pontas que se pediam quando o ngspice falhou
        self._dc_sem_solucao = False  # a solução DC deste estado não convergiu (já se disse)
        self._falhas: set[str] = set()  # partes da simulação que já falharam (dizem-se uma vez)
        # Com True, o ngspice calcula o passo k no fio dele enquanto o QEMU corre o passo k+1
        # (dois núcleos): mais rápido, mas as tensões do circuito chegam ao firmware um passo
        # do relógio mais tarde. Desligado por omissão para não perder precisão (`--spice-paralelo`).
        self.cosim_paralelo = False
        self._cosim_lancado = False
        self._ultima_sol = None  # última dc.Solucao (a resistência de Thévenin de cada entrada)
        self._tempo_spice = False  # o circuito anda no ngspice: ver `circuito_spice`
        self._tempo_erro = ""  # porque é que o circuito no tempo não arrancou ou parou
        self._ultima_serie: list[tuple[float, float]] = []  # as amostras que o `_serie` leu
        self._sem_tempo_dito = ""  # o último motivo que já se mostrou
        # Sonda interna -> ("led", ref) | ("bobina", ref, lado) | ("rail", net).
        self._internas: dict[str, tuple] = {}
        self._tempo_ant: dict[str, tuple[float, float]] = {}  # sonda -> último (t, valor) do passo anterior
        self._i_tempo: dict[str, float] = {}  # rail -> corrente média do último passo no ngspice (A)
        self._v_ci: dict[str, tuple[float, float]] = {}  # net que um CI do ngspice comanda -> (V, Ω)
        self._queda_mcu = ""  # a alimentação do MCU está abaixo do mínimo no ngspice: porquê
        self._en_baixo = False  # o EN está a nível baixo no ngspice: o chip em reset
        self._em_preparacao = False  # o circuito a ligar, antes de o EN soltar o MCU
        self.t_en: float | None = None  # quanto a placa levou a ligar até o EN soltar o MCU (s)
        # Tempo real (s) gasto em cada parte do ciclo por passos (`pcbsim simular --perfil`).
        self.perfil = {"qemu": 0.0, "modelos": 0.0, "cosim": 0.0, "passos": 0}
        self._cache_tracao: dict | None = None
        self.perfil_python = False  # `--perfil-python`: o ciclo corre com o cProfile
        self.perfil_stats = None  # cProfile.Profile do ciclo, no fim

    def _fazer_modelos(self, ambiente: Ambiente, antes: list | None = None) -> list:
        """Os modelos dos periféricos e, sem firmware, um `PinoModel` por GPIO ligado
        (com o estado que já tinha, ao reconfigurar)."""
        models = [make_model(p) for p in ambiente.perifericos]
        # Os botões e interruptores da placa não estão no .pcb_sim: ficam como estavam na janela.
        da_placa = {m.p.ref: m for m in (antes or []) if isinstance(m, InputModel) and m.p.local == "placa"}
        for m in models:
            if isinstance(m, InputModel) and m.p.local == "placa" and (a := da_placa.get(m.p.ref)) is not None and a.p.tipo == m.p.tipo:
                m.set(a.tensao if a.analogico else a.ativo)
                m.transicoes = a.transicoes
        if self.sem_firmware:
            estados = {m.p.gpio: m.estado for m in (antes or []) if isinstance(m, PinoModel)}
            for m in pinos_sem_firmware(ambiente):
                m.estado = estados.get(m.p.gpio, "z")
                models.append(m)
        return models

    def _criar_runner(self, familia: str):
        if self.ambiente.mcu is None:  # placa sem MCU: só o circuito, com o relógio do pcbsim
            return _SemFirmware()
        if self.sem_firmware:  # MCU sem firmware: os pinos são os do painel
            r = _SemFirmware(familia, on_gpio=self._on_gpio)
            for m in self.models:
                if isinstance(m, PinoModel):
                    r.tracker.state.niveis[m.p.gpio] = m.estado
            return r
        from . import renode

        if renode.e_stm32(familia):  # STM32: o Renode, com o ELF (flash_image é o ELF)
            gpios = sorted(set(self.ambiente.mcu.gpio_por_pino.values()))
            return renode.RenodeRunner(self.flash_image, familia, gpios, on_serial=self._on_serial, on_gpio=self._on_gpio,
                                       relogio_hz=getattr(self, "relogio_hz", None))
        return QemuRunner(self.flash_image, qemu=self.qemu, on_serial=self._on_serial, on_gpio=self._on_gpio, familia=familia)

    # --- eventos ---------------------------------------------------------
    def tempo(self) -> float:
        """Tempo da simulação (s): o virtual do QEMU no modo por passos, senão o do Mac."""
        if getattr(self.runner, "passos", False):
            return self.runner.t_virtual + self._t_extra
        return self.runner.elapsed()

    def _emit(self, tipo: str, dados: dict) -> None:
        ev = Evento(round(self.tempo(), 3), tipo, dados)
        for fn in list(self.listeners):
            try:
                fn(ev)
            except Exception:  # um ouvinte com erro não pode parar a simulação
                pass

    def _on_serial(self, line: str) -> None:
        self._uart_no_osciloscopio((line + "\n").encode("utf-8", "replace"))
        with self._lock:
            self.serial = (self.serial + [line])[-500:]
        self._emit("serie", {"linha": line})

    def _uart_no_osciloscopio(self, dados: bytes) -> None:
        placa = getattr(self.ambiente, "dc", None)
        tx = osciloscopio._gpio_tx(getattr(self.ambiente.mcu, "familia", None)) if self.ambiente.mcu is not None else None
        net = placa.gpio_net.get(tx) if placa is not None and tx is not None else None
        fim = self.tempo()
        if net and self._quer_bits(net):
            bit = 1.0 / self.osc.baud
            with self._lock_flancos:
                t = max(fim, self._bits_fim.get("uart", 0.0))
                if t - fim <= ATRASO_BITS_MAX_S:  # com a linha entupida (o QEMU escreve sem esperar), o resto só no canal lógico
                    bits = osciloscopio.bits_uart(dados)
                    self._bits.setdefault(tx, []).extend(osciloscopio.transicoes(bits, t, bit))
                    fim = self._bits_fim["uart"] = t + len(bits) * bit
        self.osc.uart(dados, fim)

    def _quer_bits(self, net: str) -> bool:
        """Há uma ponta analógica nesta net ou no que ela comanda (até duas peças adiante)? Só então os bits
        entram no ngspice: cada flanco custa-lhe uns 15 pontos da placa inteira."""
        if self.cosim is None or not self._cosim_quer:
            return False
        if net not in self._perto_de:
            from .biblioteca import so_montadas

            placa, mcu = self.ambiente.dc, self.ambiente.mcu
            pecas = [{p.net for p in c.pins.values() if p.net} for c in so_montadas(placa.nl).components.values()
                     if mcu is None or c.ref != mcu.ref]
            perto = {net}
            for _ in range(2):
                perto |= {n for ns in pecas if ns & perto for n in ns if n not in placa.rails and not nomes.e_massa(n)}
            self._perto_de[net] = perto
        return bool(self._perto_de[net] & self._nets_das_pontas(set(self._cosim_quer)))

    def _tirar_bits(self, ate: float) -> dict[int | str, list[tuple[float, int]]]:
        """Os bits até `ate`, por pino (UART e TXD do CAN) ou net (o nó CAN); os outros ficam."""
        with self._lock_flancos:
            out = {}
            for k, fl in self._bits.items():
                n = bisect_right(fl, ate + 1e-12, key=lambda x: x[0])
                out[k], self._bits[k] = fl[:n], fl[n:]
                if n:
                    self._bits_v[k] = fl[n - 1][1]
            return out

    def _on_gpio(self, state: GpioState, gpio: int, level: int) -> None:
        if self.ambiente.alimentacao:
            return
        # Com o QEMU do pcbsim sabe-se a hora da escrita; sem ela, conta no início do passo do relógio.
        hora = getattr(self.runner.tracker, "hora", lambda: None)()
        t = self.tempo() if hora is None else hora + self._t_extra
        self.osc.registar(osciloscopio.gpio(gpio), state.valor(gpio) if state.is_output(gpio) else None, t)
        cs = self.cosim
        if hora is not None and cs is not None and gpio in cs.ns.gpios:
            with self._lock_flancos:
                self._flancos.setdefault(gpio, []).append((t, state.nivel(gpio)))
        self._avisar_sem_modelo(state, gpio)
        if state.is_output(gpio):
            self._circuito_sujo = True  # uma saída mudou: as entradas que dela dependem também
        for m in self.models:
            if m.p.gpio == gpio and not self._do_ngspice(m) and m.update(state):
                self._emit("periferico", m.card())

    def _avisar_sem_modelo(self, state: GpioState, gpio: int) -> None:
        """Um pino ligado a um periférico que não se simula fica parado: dizê-lo uma vez."""
        nome = state.sem_modelo(gpio)
        placa = getattr(self.ambiente, "dc", None)
        if not nome or gpio in self._sem_modelo or not state.is_output(gpio) or (placa is not None and gpio not in placa.gpio_net):
            return
        self._sem_modelo.add(gpio)
        self._emit("sistema", {"estado": "periférico sem modelo", "aviso": True,
                               "motivo": f"o firmware usa o {nome} no GPIO{gpio}, que o pcbsim não simula: o pino fica parado"})

    # --- controlo --------------------------------------------------------
    def start(self) -> None:
        if self.ambiente.alimentacao:
            # Na placa real o MCU não arrancava: não há firmware a correr.
            self._emit("sistema", {"estado": "sem alimentação", "motivo": self.ambiente.alimentacao})
            return
        self._tempo_spice = self._quer_tempo()
        self._a_ligar = True
        self._ligar_placa()
        self.passo_circuito()  # o que o circuito impõe às entradas já no arranque
        if self._tempo_spice and self.com_firmware and not self._brownout:
            self._iniciar_tempo(0.0)  # a placa liga antes de o firmware correr: até o EN soltar o MCU
        self._a_ligar = False
        self.runner.niveis_iniciais = self._enviados = self._niveis()
        for g, n in self.runner.niveis_iniciais.items():
            self.osc.registar(osciloscopio.gpio(g), n, 0.0)
        self.runner.adc_inicial = self._tensoes()
        self.runner.i2c_inicial = self._i2c()
        self._passo_tracao(0.0, aplicar=False)
        self.runner.amc_inicial = self._amc()
        self._passo_monitores(aplicar=False)
        self.runner.ina_inicial = {m.p.detalhes["indice"]: {"endereco": m.p.detalhes["endereco"], "ativo": m.alimentado,
                                                            "shunt_v": m.shunt_v, "bus_v": m.bus_v} for m in self._monitores()}
        self.runner.can_inicial = self._can()
        for m in self.models:
            if isinstance(m, CanModel):
                m.programar(0.0)
        try:
            self.runner.start()
        except BaseException:
            self._parar_cosim()
            raise
        if self.com_firmware and self._tempo_spice and not self.runner.passos:
            self._sem_tempo("este QEMU não tem o relógio por passos do pcbsim (pcbsim instalar-qemu --compilar)")
        self._iniciada = True
        self._marcar_entradas()
        self._emit("sistema", {"estado": "a correr", "entradas_firmware": self.runner.entradas, "relogio": self.relogio(),
                               "sem_qemu": getattr(self.runner, "proc", None) is None})
        if not self._tempo_spice and self._tempo_erro and self._sem_tempo_dito != self._tempo_erro:
            self._emit("sistema", {"estado": "circuito no tempo", "motivo": self._tempo_erro, "aviso": True})
        if self._brownout:  # sem tensão (ou com o EN à massa) logo no arranque: o firmware não anda
            self._em_reset(self._motivo_reset)
        self.passo_circuito()
        if self._tempo_spice and self.cosim is None:
            self._iniciar_tempo(self.tempo())  # a placa a ligar: condensadores descarregados
        if self.runner.passos:
            self._ciclo_thread = threading.Thread(target=self._ciclo, daemon=True)
            self._ciclo_thread.start()
        else:
            with self._lock:
                agenda, self._agenda = self._agenda, []
            for t, _, ref, valor in agenda:
                self._agendar_real(t, ref, valor)
            if any(isinstance(m, (TracaoModel, AdcIsoladoModel)) for m in self.models):
                threading.Thread(target=self._ver_tracao, daemon=True).start()
            if any(isinstance(m, CanModel) for m in self.models) and self.runner.can:
                threading.Thread(target=self._ver_can, daemon=True).start()
            if any(isinstance(m, I2cModel) and m.p.tipo == "ecra" for m in self.models) and self.runner.i2c:
                threading.Thread(target=self._ver_ecra, daemon=True).start()
            if getattr(self.ambiente, "energia", None) is not None and self.ambiente.energia.fontes:
                threading.Thread(target=self._ver_energia, daemon=True).start()

    def _ligar_placa(self) -> None:
        """A placa a receber energia: o que o circuito liga da alimentação (interruptores, MOSFET, o EN dos
        reguladores) e as tensões com que o MCU arranca."""
        en, placa = getattr(self.ambiente, "energia", None), getattr(self.ambiente, "dc", None)
        if en is None or not en.fontes:
            return
        try:
            if en.comandadas and placa is not None:
                placa.reles = dict.fromkeys(placa.reles, False)
                self._i_circuito = placa.consumo(en.arrancar(placa, self.niveis_todos(), self.fechados(), self.externas()))
            self.passo_energia(0)
        except Exception as e:  # noqa: BLE001 — a energia é informativa: nunca para a simulação
            self._falhou("a energia", e)

    def _falhou(self, parte: str, erro: Exception) -> None:
        """Uma parte da simulação falhou e o resto continua: dizê-lo uma vez (menos com o QEMU a fechar)."""
        if self._parar or parte in self._falhas or self._iniciada and not self.runner.running():
            return
        self._falhas.add(parte)
        self._emit("sistema", {"estado": "erro na simulação", "aviso": True,
                               "motivo": f"{parte} falhou e pode estar errada daqui para a frente ({type(erro).__name__}: {erro})"})

    def _em_reset(self, motivo: str) -> None:
        """O chip fica parado: sem tensão, ou com o EN à massa."""
        self._brownout = True
        self._motivo_reset = motivo
        sem_tensao = not self.ambiente.em_reset
        self.houve_brownout |= sem_tensao
        en = getattr(self.ambiente, "energia", None)
        if en is not None:
            en.em_reset = True
        if self.runner.running():
            self.runner.hold_reset()
        if not self._a_ligar:
            self._emit("sistema", {"estado": "brownout" if sem_tensao else "em reset", "motivo": motivo})

    def relogio(self) -> str:
        """Como anda o tempo nesta simulação, para mostrar."""
        if self.runner.passos:
            ms = f"{(self.runner.passo_s or 0) * 1000:g}".replace(".", ",")
            if self.ambiente.mcu is None:
                if self._tempo_spice:
                    return f"circuito no tempo (ngspice), passos de {ms} ms"
                return f"só o circuito, passos de {ms} ms"
            if self.sem_firmware:
                tempo = ", circuito no tempo (ngspice)" if self._tempo_spice else ""
                return f"sem firmware (pinos do MCU à mão){tempo}, passos de {ms} ms"
            return f"passos de {ms} ms" + (", placa inteira no ngspice" if self._tempo_spice else "") + (", igual em todas as corridas (icount)" if self.runner.icount else "")
        return "tempo real"

    # --- modo por passos -------------------------------------------------
    def _ciclo(self) -> None:
        """O firmware corre um passo e para; só então andam os modelos de fora do chip
        e entram as mudanças das entradas. Tudo no tempo virtual do QEMU."""
        r = self.runner
        passo = r.passo_s or 0.001
        inicio_real = time.monotonic()
        pf = self.perfil
        tem_tracao = any(isinstance(m, (TracaoModel, AdcIsoladoModel)) for m in self.models)
        tem_can = any(isinstance(m, CanModel) for m in self.models)
        prof = None
        if self.perfil_python:
            import cProfile

            prof = self.perfil_stats = cProfile.Profile()
            prof.enable()
        try:
            self._ciclo_passos(r, passo, pf, tem_tracao, tem_can, inicio_real)
        finally:
            if prof is not None:
                prof.disable()

    def _ciclo_passos(self, r, passo, pf, tem_tracao, tem_can, inicio_real) -> None:
        prox_can = prox_ecra = 0.0
        t_energia = 0.0
        t_circuito = -1.0
        versao_ecra = -1
        while not self._parar and r.running():
            if self._fim is not None and self.tempo() >= self._fim - 1e-9:
                # `wait()` chegou ao fim pedido: não passar dele (sem MCU o relógio corre muito à
                # frente do Mac); os pedidos da janela continuam a entrar.
                self._aplicar_pendentes(self.tempo())
                if self._circuito_sujo:
                    self.passo_circuito()
                time.sleep(0.002)
                continue
            t_ini = time.perf_counter()
            antes = self.tempo()
            if r.em_reset:
                time.sleep(passo)  # o chip está parado, mas lá fora o tempo continua
                self._t_extra += passo
            else:
                try:
                    ok = r.avancar()
                except (OSError, QemuError):  # o QEMU fechou (fim da simulação)
                    break
                if not ok:
                    if r.running() and not self._parar:
                        self.erro = "o QEMU não parou no fim de um passo do relógio; a simulação foi interrompida"
                        self._emit("sistema", {"estado": "parado", "motivo": self.erro})
                        r.stop()
                    break
            agora = self.tempo()
            t_qemu = time.perf_counter()
            pf["qemu"] += t_qemu - t_ini
            t_cosim = 0.0
            try:
                self._aplicar_pendentes(agora)
                if tem_tracao:
                    self._passo_tracao(agora - antes)
                if r.can and agora >= prox_can and tem_can:
                    prox_can = agora + (0.0 if self._bits_can() else 0.1)  # com os bits no circuito, a cada passo
                    self._ler_can()
                if r.i2c and agora >= prox_ecra:
                    prox_ecra = agora + 1 / 15
                    versao_ecra = self._ler_ecra(versao_ecra)
                if agora - t_energia >= 0.25:
                    if getattr(self.ambiente, "energia", None) is not None and self.ambiente.energia.fontes:
                        antes_v = dict(self.energia.tensoes) if self.energia is not None else None
                        self.passo_energia(agora - t_energia)
                        # Com as tensões dos rails iguais (fonte fixa, as mesmas saídas), a solução
                        # DC dava o mesmo: só se resolve outra vez se mudaram (ou já estava sujo).
                        if self.energia is None or dict(self.energia.tensoes) != antes_v:
                            self._circuito_sujo = True
                    else:
                        self._circuito_sujo = True
                    t_energia = agora
                # Saídas a mudar: o circuito resolve-se no máximo a cada CIRCUITO_MIN_S (cada
                # solução DC custa milissegundos); uma entrada mudada (_entrada) resolve-se já.
                if self._circuito_sujo and agora - t_circuito >= CIRCUITO_MIN_S - 1e-9:
                    t_circuito = agora
                    self.passo_circuito()
                if self._cosim_quer or self.cosim is not None or self._tempo_spice:
                    t_c = time.perf_counter()
                    self._passo_cosim(agora)
                    t_cosim = time.perf_counter() - t_c
                if self._tempo_spice:
                    self._passo_monitores()
            except Exception as e:  # noqa: BLE001 — o QEMU a fechar; um modelo não pode parar a simulação
                if not r.running():
                    break
                self._falhou("um passo dos modelos da placa", e)
            pf["modelos"] += time.perf_counter() - t_qemu - t_cosim
            pf["cosim"] += t_cosim
            pf["passos"] += 1
            for fn in self.ao_passo:
                fn(agora)
            if self.ritmo_real:  # com icount o firmware pode andar mais depressa do que o Mac
                adiantado = agora - (time.monotonic() - inicio_real)
                if adiantado > 0.002:
                    time.sleep(adiantado)

    def _aplicar_pendentes(self, agora: float) -> None:
        with self._lock:
            pendentes, self._pendentes = self._pendentes, []
            devidas = []
            while self._agenda and self._agenda[0][0] <= agora + 1e-9:
                devidas.append(heapq.heappop(self._agenda))
        for acao in pendentes:
            acao()
        for _, _, ref, valor in devidas:
            self._recusa = ""
            if not self._entrada(ref, valor):  # agendada e sem efeito: a corrida já não é a que se pediu
                self._emit("sistema", {"estado": "entrada recusada", "aviso": True,
                                       "motivo": f"{ref} não aceita {valor!r}: " + (self._recusa or "fica como estava")})

    def _no_ciclo(self) -> bool:
        """True se é a thread do modo por passos (ou se não há modo por passos)."""
        return not getattr(self.runner, "passos", False) or threading.current_thread() is self._ciclo_thread

    def agendar(self, t: float, ref: str, valor) -> None:
        """Muda uma entrada aos `t` segundos de simulação (`--entrada REF=valor@t`).

        Pode chamar-se antes de start(): no modo por passos entra no fim do passo em que
        o tempo virtual chega a `t`, por isso a mesma corrida dá sempre o mesmo resultado.
        """
        if self._iniciada and not self.runner.passos:
            self._agendar_real(t, ref, valor)
            return
        with self._lock:
            self._n_agenda += 1
            heapq.heappush(self._agenda, (float(t), self._n_agenda, ref, valor))

    def _agendar_real(self, t: float, ref: str, valor) -> None:
        tm = threading.Timer(max(0.0, t - self.tempo()), self.entrada, (ref, valor))
        tm.daemon = True
        tm.start()

    def _niveis(self) -> dict[int, int]:
        """Nível em cada GPIO de entrada: o que o circuito impõe (`passo_circuito`) e, onde
        ele não decide (net solta ou só com peças de alta impedância), o do cartão."""
        out = {m.p.gpio: m.nivel() for m in self.models if isinstance(m, InputModel) and m.p.gpio >= 0 and not m.analogico
               and m.p.gpio not in self._sem_efeito}
        out.update(self._nivel_circ)
        return out

    def _tensoes(self) -> dict[int, float]:
        """Tensão no pino do MCU: a do conector vezes o divisor da placa, se houver
        (com o pino limitado a 3,6 V, como pelos díodos de proteção)."""
        out = {}
        for m in self.models:
            if isinstance(m, InputModel) and m.p.gpio >= 0 and m.analogico:
                out[m.p.gpio] = min(m.tensao * float(m.p.detalhes.get("divisor", 1.0)), 3.6)
        out.update({g: v for g, v in self._v_circ.items() if g in out})  # a tensão que o circuito dá no pino
        return out

    def _amc(self) -> dict:
        m = next((m for m in self.models if isinstance(m, AdcIsoladoModel)), None)
        if m is None:
            return {"ativo": False}
        return {"ativo": True, "drdy": int(m.p.detalhes.get("drdy", -1)), "ain_uv": m.ain_uv()}

    def _monitores(self) -> list[MonitorModel]:
        return [m for m in self.models if isinstance(m, MonitorModel) and m.ativo]

    def _ponta_monitor(self, m: MonitorModel, papel: str) -> str:
        """Um pino do INA226 como ponta do ngspice: a net no pad dele ("VLOAD@U3.9"), com a queda das pistas até lá."""
        net, pad = m.p.detalhes.get(papel), m.p.detalhes.get("pad_" + papel)
        return f"{net}@{pad}" if net and pad else ""

    def _passo_monitores(self, aplicar: bool = True) -> None:
        """Dá a cada INA226 da placa as tensões que ele mede."""
        sol = None
        for m in self._monitores():
            v = self._tensoes_monitor_ngspice(m)
            if v is None:
                if sol is None and (sol := self._ultima_sol or self.solucao_dc()) is None:
                    return
                v = self._tensoes_monitor_dc(m, sol)
            mudou = m.medir(*v)
            if not aplicar:
                continue
            if mudou and self.runner.running() and getattr(self.runner, "ina", False):
                self.runner.set_ina(m.p.detalhes["indice"], ativo=m.alimentado, shunt_v=m.shunt_v, bus_v=m.bus_v)
            if not m.fora_de_escala and m.alimentado and abs(m.shunt_v) > monitores.SHUNT_MAX_V:
                m.fora_de_escala = True
                n = f"{abs(m.shunt_v) * 1000:.1f}".replace(".", ",")
                self._emit("sistema", {"estado": "INA226", "aviso": True, "motivo":
                                       f"{m.p.ref}: {n} mV entre o IN+ e o IN−, acima dos 81,92 mV que o INA226 mede; o firmware lê o máximo"})
            if m.mostrar(self.tempo()):
                self._emit("periferico", m.card())

    def _tensoes_monitor_ngspice(self, m: MonitorModel) -> tuple[float, float, float] | None:
        """(VS, IN+ − IN−, VBUS) à massa do INA226, no último ponto do ngspice."""
        cs = self.cosim
        if not self._tempo_spice or cs is None:
            return None
        v = {}
        for papel in ("in_mais", "in_menos", "vbus", "vcc", "gnd"):
            ponta = self._ponta_monitor(m, papel)
            v[papel] = 0.0 if not ponta or cs.ns.no(ponta) == "0" else cs.ultimo.get(ponta)
            if v[papel] is None:
                return None
        return v["vcc"] - v["gnd"], v["in_mais"] - v["in_menos"], v["vbus"] - v["gnd"]

    def _tensoes_monitor_dc(self, m: MonitorModel, sol) -> tuple[float, float, float]:
        """O mesmo pela solução DC. Um shunt em série na alimentação não tem lá queda (os dois lados são o mesmo
        rail): a tensão nele é a corrente que o atravessa vezes a resistência."""
        d = m.p.detalhes
        v = {papel: sol.tensao(d[papel]) or 0.0 for papel in ("in_mais", "in_menos", "vbus", "vcc", "gnd")}
        queda = v["in_mais"] - v["in_menos"]
        em_serie = [ref for ref in d.get("shunts", ()) if ref in self.ambiente.dc.passa]
        if em_serie:  # com vários em paralelo, a energia põe a corrente toda num deles
            i = max(abs(sol.componentes.get(ref, {}).get("i_a") or 0.0) for ref in em_serie)
            en = getattr(self.ambiente, "energia", None)
            lig = next((x for x in en._ordem() if x.chave in em_serie), None) if en is not None else None
            queda = i * d["shunt_ohm"] * (-1 if lig is not None and lig.entrada == d["shunt_menos"] else 1)
        return v["vcc"] - v["gnd"], queda, v["vbus"] - v["gnd"]

    def _can(self) -> dict:
        m = next((m for m in self.models if isinstance(m, CanModel)), None)
        return {"ativo": m is not None, "periodicos": m.periodicos if m else []}

    def _passo_tracao(self, dt: float, aplicar: bool = True) -> None:
        """Um passo do sistema de tração: bobinas pelas saídas low-side e pelo SDC, contactos
        auxiliares para as entradas da placa e tensões para o ADC isolado."""
        c = self._modelos_tracao()
        t, adc = c["tracao"], c["adc"]
        if t is not None:
            s = t.sistema
            saidas = {m.p.conector: m.ativo for m in c["saidas"]}
            sdc = c["sdc"]
            sdc_v = sdc.tensao if sdc is not None and sdc.analogico else (12.0 if sdc is None or sdc.ativo else 0.0)
            v = self._tracao_ngspice()
            s.passo(dt, saidas, sdc_v, *(v or ()))
            if aplicar:
                for nome, aux in c["aux"].items():
                    if aux is not None and aux.ativo != s.aux(nome):
                        self.entrada(aux.p.ref, s.aux(nome))
            novo = t.estado()
            if novo != t._ultimo:
                t._ultimo = novo
                if aplicar:
                    self._emit("periferico", t.card())
        if adc is not None:
            antes = dict(adc.tensoes)
            for c in adc.p.detalhes.get("canais", []):
                v = 0.0
                if t is not None:
                    d = t.p.detalhes
                    if (med := self._v_ngspice(c["net"], c["ref"])) is not None:
                        v = round(med, 2)
                    elif d.get("acumulador") in c["conectores"]:
                        v = t.sistema.acumulador_v
                    elif d.get("veiculo") in c["conectores"]:
                        v = t.sistema.v_veiculo()
                adc.tensoes[c["canal"]] = v
            pinos = {c["canal"]: med for c in adc.p.detalhes.get("canais", [])
                     if c.get("no") and (med := self._v_ngspice(c["no"], c["ref"])) is not None}
            if any(abs(v - adc.pinos.get(k, 1e9)) > AMC_MIN_V for k, v in pinos.items()) or bool(pinos) != bool(adc.pinos):
                adc.pinos, mudou = pinos, True
            else:
                mudou = not pinos and adc.tensoes != antes
            if aplicar and mudou and self.runner.running():
                self.runner.set_amc(ain_uv=adc.ain_uv())
            if aplicar and any(abs(v - adc._mostradas.get(k, -1e9)) >= 5.0 for k, v in adc.tensoes.items()):
                adc._mostradas = dict(adc.tensoes)  # o painel só muda de 5 em 5 V
                self._emit("periferico", adc.card())

    def _v_ngspice(self, mais: str, menos: str = "") -> float | None:
        """Tensão entre duas nets no último ponto do ngspice; None se ele não as tem."""
        cs = self.cosim
        if not self._tempo_spice or cs is None or mais not in cs.sondas or menos and cs.ns.no(menos) != "0" and menos not in cs.sondas:
            return None
        a, b = cs.tensao(mais), cs.tensao(menos) if menos and cs.ns.no(menos) != "0" else 0.0
        return a - b if a is not None and b is not None else None

    def _tracao_ngspice(self) -> tuple[dict[str, float], float, float] | None:
        """(tensão em cada bobina, no condensador do inversor e no lado do veículo contra o TS−) com o sistema de tração no ngspice."""
        cs = self.cosim
        if not self._tempo_spice or cs is None or not cs.ns.tracao:
            return None
        v = cs.ultimo
        dif = lambda k: v.get(f"ts:{k}:a", 0.0) - v.get(f"ts:{k}:b", 0.0)  # noqa: E731
        return {n: dif(n) for n in cs.ns.tracao["bobinas"]}, dif("cap"), dif("veic")

    def _modelos_tracao(self) -> dict:
        """Os modelos que o `_passo_tracao` usa, procurados uma vez (corre em cada passo de 1 ms;
        procurá-los de cada vez na lista custava dezenas de µs por passo)."""
        c = self._cache_tracao
        if c is not None and c["n"] == len(self.models):
            return c
        t = next((m for m in self.models if isinstance(m, TracaoModel)), None)
        entradas = [m for m in self.models if isinstance(m, InputModel)]
        sdc_con = t.p.detalhes.get("sdc") if t is not None else None
        c = self._cache_tracao = {
            "n": len(self.models),
            "tracao": t,
            "adc": next((m for m in self.models if isinstance(m, AdcIsoladoModel)), None),
            "saidas": [m for m in self.models if isinstance(m, OutputModel) and m.p.conector],
            "sdc": next((m for m in entradas if m.p.conector == sdc_con), None),
            "aux": {nome: next((m for m in entradas if m.p.conector == r.aux), None)
                    for nome, r in (t.sistema.reles.items() if t is not None else ())},
        }
        return c

    def _ver_tracao(self) -> None:
        antes = time.monotonic()
        while self.runner.running():
            time.sleep(0.001)
            agora = time.monotonic()
            try:
                self._passo_tracao(agora - antes)
            except Exception as e:  # noqa: BLE001 — pode ser só o QEMU a fechar
                self._falhou("o sistema de tração", e)
            antes = agora

    def _ver_can(self) -> None:
        while self.runner.running():
            time.sleep(0.1)
            self._ler_can()

    def _ler_can(self) -> None:
        """Mensagens que o firmware enviou, para o cartão do nó CAN."""
        m = next((m for m in self.models if isinstance(m, CanModel)), None)
        try:
            frames = self.runner.can_recebidas()
        except Exception:  # noqa: BLE001
            frames = []
        if frames and self.ao_can:
            extra = self.tempo() - self._t_qemu()
            for fn in self.ao_can:
                fn([(t / 1000 + extra, i, d) for t, i, d in frames])
        if m is not None and frames and m.recebidas(frames):
            self._emit("periferico", m.card())
        self._can_no_osciloscopio(m, frames)

    def _t_qemu(self) -> float:
        return self.tempo() - self._t_extra if getattr(self.runner, "passos", False) else self.tempo()

    def bitrate_can(self) -> float:
        tr = getattr(self.runner, "tracker", None)
        return (tr.bitrate_can() if tr is not None and hasattr(tr, "bitrate_can") else None) or osciloscopio.BITRATE_CAN

    def _can_no_osciloscopio(self, m, frames) -> None:
        """Tramas do firmware (pino TX e barramento) e do nó do pcbsim (barramento) em bits."""
        extra = self.tempo() - self._t_qemu()
        fw = []
        for t_ms, ident, dados in frames:
            try:
                fw.append((t_ms / 1000 + extra, *osciloscopio.trama_de_texto(ident, dados)))
            except ValueError:
                continue
        no = []
        if m is not None:
            for t, ident, dados in m.enviadas_ate(self._t_qemu()):
                try:
                    no.append((t + extra, *osciloscopio.trama_de_texto(ident, dados)))
                except ValueError:
                    continue
        bitrate = self.bitrate_can()
        if (fw or no) and (alvo := self._bits_can()):
            fw, no = self._can_no_circuito(fw, no, bitrate, *alvo)
        if fw:
            self.osc.can(fw, bitrate, osciloscopio.CAN_TX)
        if fw or no:
            self.osc.can(sorted(fw + no, key=lambda x: x[0]), bitrate, osciloscopio.CAN)

    def _bits_can(self) -> tuple[list[int], list[tuple[str, str]]] | None:
        """(GPIOs do TXD, pares CANH/CANL) se os bits do CAN vão para o ngspice, senão None."""
        if self.cosim is None or not self._cosim_quer:
            return None
        placa = self.ambiente.dc
        if self._pares_can is None:
            self._pares_can = osciloscopio.pares_can(placa, self.ambiente.bib)
        _, tx = osciloscopio.nets_can(placa, self.ambiente.bib) if self._pares_can else (set(), set())
        if not any(self._quer_bits(n) for n in tx | {h for h, _ in self._pares_can}):
            return None
        return [g for g, n in placa.gpio_net.items() if n in tx], self._pares_can

    def _can_no_circuito(self, fw, no, bitrate: float, gpios, pares):
        """Põe as tramas no ngspice, uma de cada vez no barramento e a partir de agora (o que já passou não se
        refaz). Devolve-as com as horas a que passam, para o canal lógico bater certo com o analógico."""
        agora, bit = self.tempo(), 1.0 / bitrate
        novas: tuple[list, list] = ([], [])
        with self._lock_flancos:
            for t, k, resto in sorted([(x[0], 0, x[1:]) for x in fw] + [(x[0], 1, x[1:]) for x in no], key=lambda x: x[:2]):
                t = max(t, agora, self._bits_fim.get("can", 0.0))
                novas[k].append((t, *resto))
                bits = osciloscopio.bits_can(*resto)
                self._bits_fim["can"] = t + (len(bits) + 3) * bit
                if t - agora > ATRASO_BITS_MAX_S:
                    continue
                for alvo in (gpios if k == 0 else [n for par in pares for n in par]):
                    self._bits.setdefault(alvo, []).extend(osciloscopio.transicoes(bits, t, bit))
        return novas

    def _i2c(self) -> dict[str, dict]:
        """O QEMU tem um ecrã e um sensor no I2C0: ativa os que a placa tem."""
        out: dict[str, dict] = {t: {"ativo": False} for t in I2C}
        for m in self.models:
            if isinstance(m, I2cModel) and m.ativo and not out[m.p.tipo]["ativo"]:
                d = m.p.detalhes
                out[m.p.tipo] = {"ativo": True, "endereco": d.get("endereco")}
                if m.p.tipo == "sensor":
                    out["sensor"].update(temperatura_c=d.get("temperatura_c"), humidade=d.get("humidade"))
        return out

    def _ver_ecra(self) -> None:
        """Lê a imagem do ecrã ~15 vezes por segundo e manda-a à janela quando muda."""
        versao = -1
        while self.runner.running():
            versao = self._ler_ecra(versao)
            time.sleep(1 / 15)

    def _ler_ecra(self, versao: int) -> int:
        """Imagem do ecrã, se mudou desde `versao`; devolve a versão vista."""
        m = next((m for m in self.models if isinstance(m, I2cModel) and m.p.tipo == "ecra" and m.ativo), None)
        try:
            r = self.runner.ler_ecra(versao) if m else None
        except Exception:  # o QEMU a fechar
            r = None
        if r and m:
            estado, img = r
            if img is not None or estado != m.estado:
                versao = estado["versao"]
                m.transicoes += bool(estado.get("ligado")) != bool(m.estado.get("ligado"))
                m.estado = estado
                if img is not None:
                    m.imagem = img.hex()
                self._emit("periferico", m.card())
        return versao

    def niveis_gpio(self) -> dict[int, str]:
        """Nível de cada GPIO como o modelo de energia o quer: "0", "1", "z" (entrada) ou a fração do PWM ("0.25")."""
        st = self.runner.tracker.state
        en = self.ambiente.energia
        return {g: st.nivel(g) for g in (en.consumo_gpio if en else {})}

    def niveis_todos(self) -> dict[int, str]:
        """Nível de todos os GPIOs ligados na placa: "0", "1" ou "z" (entrada ou ainda não configurado)."""
        placa = getattr(self.ambiente, "dc", None)
        st = self.runner.tracker.state
        gpios = set(placa.gpio_net) if placa is not None else set()
        return {g: st.nivel(g) for g in gpios}

    def solucao_dc(self, cargas: dict[str, tuple[float, float]] | None = None):
        """Tensões e correntes da placa inteira agora (dc.Solucao), ou None sem placa. Com `cargas` (net ->
        (V, Ω)), com elas ligadas aos pinos dos conectores; o estado dos relés não muda."""
        placa = getattr(self.ambiente, "dc", None)
        if placa is None:
            return None
        est = self.energia
        tensoes = dict(est.tensoes) if est is not None else {}
        if self.ambiente.alimentacao or (est is not None and est.brownout and not tensoes):
            tensoes = {n: 0.0 for n in placa.rails}
        niveis = {} if self._brownout else self.niveis_todos()
        externas = {**self._v_ci, **self.externas()}
        if not cargas:
            return placa.resolver(niveis, tensoes, est, self.fechados(), externas)
        reles = dict(placa.reles)
        try:
            return placa.resolver(niveis, tensoes, est, self.fechados(), {**cargas, **externas})
        finally:
            placa.reles = reles

    def _r_externa(self, net: str) -> float:
        """Resistência de um sinal ou fonte num conector. O SDC que alimenta as bobinas do sistema de tração
        é uma linha de potência (só os cabos): com a de um sinal, a corrente das bobinas baixava-o."""
        t = next((m for m in self.models if isinstance(m, TracaoModel)), None)
        ref, _, num = str(t.p.detalhes.get("sdc") or "").partition(".") if t is not None else ("", "", "")
        comp = self.ambiente.dc.nl.components.get(ref)
        pino = comp.pins.get(num) if comp is not None else None
        return R_CABOS_OHM if pino is not None and pino.net == net else R_FONTE_EXTERNA_OHM

    def externas(self) -> dict[str, tuple[float, float]]:
        """O que os conectores impõem ao circuito: net -> (V, resistência da fonte)."""
        placa = getattr(self.ambiente, "dc", None)
        if placa is None:
            return {}
        vdd = placa.drive.get("v", 3.3)
        out: dict[str, tuple[float, float]] = {}
        for m in self.models:
            if not isinstance(m, InputModel) or m.p.local != "externo" or not m.p.conector or "." not in m.p.conector:
                continue
            ref, num = m.p.conector.split(".", 1)
            pino = placa.nl.components.get(ref).pins.get(num) if ref in placa.nl.components else None
            if pino is None or not pino.net:
                continue
            if m.analogico:
                out[pino.net] = (m.tensao, self._r_externa(pino.net))
            elif m.p.tipo == "entrada":
                out[pino.net] = (float(m.p.detalhes.get("tensao_v") or vdd) if m.ativo else 0.0, R_FONTE_EXTERNA_OHM)
            elif m.ativo:  # botão/interruptor externo fechado: puxa ao nível ativo
                out[pino.net] = (vdd if m.p.ativo == "alto" else 0.0, R_BOTAO_EXTERNO_OHM)
        return out

    def _enviar_niveis(self) -> None:
        """Manda ao QEMU os níveis das entradas, só se mudaram desde a última vez."""
        n = self._niveis()
        if n != self._enviados:
            self._enviados = n
            self.runner.set_inputs(n)

    def _entradas_do_circuito(self, sol, tensoes_cosim: dict[str, float] | None = None) -> tuple[bool, bool]:
        """Nível lógico e tensão do ADC de cada GPIO de entrada pela solução DC (ou, com a
        co-simulação a correr, pela tensão do ngspice no pino). Devolve (os níveis
        mudaram, as tensões mudaram)."""
        placa = self.ambiente.dc
        st = self.runner.tracker.state
        vdd = placa.drive.get("v", 3.3)
        analogicos = {m.p.gpio for m in self.models if isinstance(m, InputModel) and m.analogico and m.p.gpio >= 0}
        niveis, tensoes = {}, {}
        for g, net in placa.gpio_net.items():
            if not st.solto(g):
                # Dreno aberto a 0: se o firmware o soltar a meio do passo, lê o que lá estava da última vez.
                if g in getattr(st, "dreno_aberto", ()) and g in self._nivel_circ:
                    niveis[g] = self._nivel_circ[g]
                continue
            v, r = sol.tensao(net), sol.rth.get(net, float("inf"))
            if tensoes_cosim and net in tensoes_cosim:
                v = tensoes_cosim[net]
                if self._tempo_spice and self.cosim is not None and g in self.cosim.ns.pulls and getattr(st, "pull", {}).get(g):
                    r = min(r, netlist_spice.R_PULL_MCU)
            if v is None or r > R_IMPOE_OHM:
                continue
            if g in analogicos:
                tensoes[g] = round(min(max(v, 0.0), vdd + 0.3), 4)
                continue
            antes = self._nivel_circ.get(g)
            if v >= VIH_FRACAO * vdd:
                niveis[g] = 1
            elif v <= VIL_FRACAO * vdd:
                niveis[g] = 0
            elif antes is not None:  # entre os limiares: fica como estava (histerese)
                niveis[g] = antes
        # Botão da placa premido sem efeito no pino (o cobre não o liga): o cartão não manda.
        da_placa = placa.refs_interruptores()
        sem_efeito = {m.p.gpio for m in self.models
                      if isinstance(m, InputModel) and m.p.local == "placa" and m.p.gpio >= 0 and m.ativo
                      and m.p.ref in da_placa and m.p.gpio in placa.gpio_net and m.p.gpio not in niveis}
        mudou_n = niveis != self._nivel_circ or sem_efeito != self._sem_efeito
        self._sem_efeito = sem_efeito
        mudou_v = set(tensoes) != set(self._v_circ) or any(abs(tensoes[g] - self._v_circ[g]) > 1e-3 for g in tensoes)
        for g, n in niveis.items():
            if self._nivel_circ.get(g) != n:
                self.osc.registar(osciloscopio.gpio(g), n, self.tempo())
        self._nivel_circ, self._v_circ = niveis, tensoes
        return mudou_n, mudou_v

    def fechados(self) -> dict[str, bool]:
        """Botões e interruptores da placa: premido/ligado (são interruptores do circuito)."""
        return {m.p.ref: m.ativo for m in self.models
                if isinstance(m, InputModel) and m.p.local == "placa" and m.p.tipo in ("botao", "interruptor", "reset")}

    def _cargas_das_saidas(self) -> dict[str, tuple[float, float]]:
        """Carga de teste nos pinos das saídas para fora da placa que seguem o circuito: net -> (V, Ω)."""
        return {m.p.detalhes["net_saida"]: (eletrico.SAIDAS[m.saida], eletrico.R_CARGA_EXT) for m in self.models
                if isinstance(m, OutputModel) and m.p.ativo == "circuito" and m.p.detalhes.get("net_saida") and m.saida}

    def _comandar_alimentacao(self, sol):
        """Abre e fecha as passagens da alimentação pelo que a solução dá, até a placa estabilizar."""
        en, placa = getattr(self.ambiente, "energia", None), self.ambiente.dc
        if en is None or not en.fontes or not en.comandadas or self.ambiente.alimentacao:
            return sol
        for _ in range(MAX_ITER):
            if not en.comandar(sol, self.fechados()):
                break
            self._i_circuito = placa.consumo(sol)
            self.passo_energia(0)
            sol = self.solucao_dc()
        return sol

    def passo_circuito(self) -> None:
        """Resolve a placa: põe a alimentação como o circuito a manda (interruptores, MOSFET, EN) e nos LEDs
        e relés do circuito (`ativo = "circuito"`) o que ela dá."""
        self._circuito_sujo = False
        placa = getattr(self.ambiente, "dc", None)
        com_mcu = self.ambiente.mcu is not None and placa is not None and bool(placa.gpio_net)
        en = getattr(self.ambiente, "energia", None)
        if not com_mcu and not (en is not None and en.comandadas) and not any(
                isinstance(m, OutputModel) and m.p.ativo == "circuito" for m in self.models):
            return
        try:
            sol = self.solucao_dc()
            if sol is None:
                return
            sol = self._comandar_alimentacao(sol)
            cargas = self._cargas_das_saidas()
            com_cargas = self.solucao_dc(cargas) if cargas else sol
        except Exception as e:  # noqa: BLE001 — o circuito não para a simulação
            self._falhou("a solução DC do circuito", e)
            return
        if not sol.convergiu:  # não se sabe o que a placa faz neste estado: fica tudo como estava
            if not self._dc_sem_solucao:
                self._dc_sem_solucao = True
                self._emit("sistema", {"estado": "circuito", "aviso": True, "motivo":
                                       "a solução DC não convergiu neste estado da placa: os LEDs, relés e tensões do circuito ficam como estavam"})
            return
        self._dc_sem_solucao = False
        self._ultima_sol = sol
        for m in self.models:
            if isinstance(m, OutputModel) and not self._do_ngspice(m) and m.circuito(com_cargas if m.saida else sol):
                self._emit("periferico", m.card())
            elif isinstance(m, PinoModel) and not self._do_ngspice(m) and m.ler(sol):
                self._emit("periferico", m.card())
        if com_mcu and not self.ambiente.alimentacao:
            self._aplicar_entradas(sol, self.cosim.ultimo if self.cosim is not None else None)
        if self.ambiente.mcu is None:  # com o ngspice a correr, a corrente é a que ele dá
            self._corrente_circuito(self._i_tempo or placa.consumo(sol) or {})
        else:  # a energia usa-a no próximo passo dela (nas placas com MCU, a cada 0,25 s)
            self._i_circuito = placa.consumo(sol)
            if not self._tempo_spice:
                self._passo_monitores()

    def _corrente_circuito(self, i_rails: dict[str, float]) -> None:
        """Placa sem MCU: a corrente que o circuito tira a cada rail (da solução DC, ou do
        ngspice com o circuito no tempo) passa para a energia."""
        if i_rails != self._i_circuito:
            self._i_circuito = dict(i_rails)
            try:  # a fonte mostra logo a corrente nova (e as baterias gastam por ela)
                self.passo_energia(0)
            except Exception as e:  # noqa: BLE001 — a energia é informativa
                self._falhou("a energia", e)

    def _aplicar_entradas(self, sol, tensoes_cosim=None) -> None:
        mudou_n, mudou_v = self._entradas_do_circuito(sol, tensoes_cosim)
        if self.runner.running():
            if mudou_n:
                self._enviar_niveis()
            if mudou_v:
                self.runner.set_adc(self._tensoes())

    # --- co-simulação com o ngspice (osciloscópio analógico) ---------------------
    def nets_analogicas(self) -> list[str]:
        """Nets que o osciloscópio analógico pode ver (as da netlist SPICE da placa)."""
        placa = getattr(self.ambiente, "dc", None)
        if placa is None or getattr(self.ambiente, "bib", None) is None:
            return []
        nets = {p.net for c in placa.nl.components.values() for p in c.pins.values() if p.net and not p.net.startswith("unconnected-")}
        return sorted((n for n in nets if netlist_spice._no(n) != "0"), key=lambda n: n.lstrip("/").lower())

    def estado_analogico(self) -> dict:
        from . import cosim

        cs = self.cosim
        if not getattr(self.runner, "passos", False) and self.ambiente.mcu is not None:
            motivo = "precisa do relógio por passos (não funciona com --tempo-real)"
        elif getattr(self.ambiente, "bib", None) is None or getattr(self.ambiente, "dc", None) is None:
            motivo = "sem placa"
        else:
            motivo = ""
        fora = {n.lstrip("/"): r for n in sorted(self._cosim_quer) if (r := self.analogico_fora(n))}
        return {"ativo": cs is not None, "erro": self._cosim_erro or None, "motivo": motivo or None,
                "passo_max_s": cosim.PASSO_MAX_S, "nets": sorted(self._cosim_quer),
                "omitidos": dict(cs.ns.omitidos) if cs is not None else None, "fora": fora}

    def analogico_fora(self, net: str) -> str | None:
        """Porque é que o ngspice não dá esta net (None se está no circuito ou ainda não se sabe).

        Uma net que só liga a peças sem modelo SPICE (ex.: CAN_H/CAN_L com o transcetor e o
        TVS omitidos) não existe na netlist: o canal fica sem amostras."""
        cs = self.cosim
        if cs is None:
            return None
        if cs.ns.no(net) == "0" and "@" in net:
            return "é a massa do MCU, a referência do osciloscópio"
        if cs.ns.tem(net):
            return None
        placa, net = self.ambiente.dc, net.rpartition("@")[0] or net
        pecas = sorted({c.ref for c in placa.nl.components.values() for p in c.pins.values()
                        if p.net and p.net.lstrip("/") == net.lstrip("/")})
        omitidas = [f"{r} {placa.nl.components[r].value} ({cs.ns.omitidos[r]})".replace("  ", " ")
                    for r in pecas if r in cs.ns.omitidos]
        if omitidas:
            return "só liga a peças sem modelo SPICE: " + ", ".join(omitidas)
        return "não liga a nenhuma peça com modelo SPICE"

    def ponta_v(self, texto: str) -> str | None:
        """Uma ponta analógica como a simulação a conhece: a net ("/SDA") ou um pad dela ("GND@J1.2"); None se não existe."""
        for net in self.nets_analogicas():
            if net.lstrip("/") == texto.lstrip("/"):
                return net
        base, _, pad = texto.rpartition("@")
        ref, _, num = pad.rpartition(".")
        comp = self.ambiente.dc.nl.components.get(ref) if base else None
        pino = comp.pins.get(num) if comp is not None else None
        return f"{pino.net}@{pad}" if pino is not None and pino.net and pino.net.lstrip("/") == base.lstrip("/") else None

    def ponta_do_pad(self, net: str, alvo: str) -> str | None:
        """O que o osciloscópio analógico vê com a ponta em `alvo` ("J1.2"), que está nesta net: a net, ou só esse
        pad quando a resistência das pistas o põe a outra tensão. None se não há nada para ver (a massa de referência)."""
        cobre = getattr(self.ambiente, "quedas", None)
        ref, _, num = alvo.rpartition(".")
        if cobre is not None and self.resistencia_pistas and self.circuito_spice and net in cobre.redes and (ref, num) in cobre.redes[net].indice:
            ns = self.cosim.ns if self.cosim is not None else self._netlist_pads()
            if ns is not None and ns.nos_pino.get((ref, num), ns.no(net)) != ns.no(net):
                return f"{net}@{alvo}"
        return net if net in self.nets_analogicas() else None

    def _netlist_pads(self):
        """A netlist da placa só para saber que pads têm um nó seu, antes de o ngspice arrancar."""
        try:
            return self._netlist_tempo()
        except Exception:  # noqa: BLE001 — o arranque do circuito dirá porquê
            return None

    def tensao_no_ngspice(self, ponta: str) -> float | None:
        """A tensão média de uma ponta (uma net, ou "net@REF.pad") nos últimos `MULTIMETRO_S`, à massa do MCU, com a
        placa a correr no ngspice; None se não está, ou se esta net não existe para ele."""
        cs = self.cosim
        if not self._tempo_spice or cs is None or not cs.ns.tem(ponta):
            return None
        if cs.ns.no(ponta) == "0":
            return 0.0
        canal, nova = osciloscopio.canal_v(ponta), ponta not in self._mm
        with self._lock:
            self._mm[ponta] = time.monotonic()
        for _ in range(30 if nova else 1):  # a primeira leitura espera pelas primeiras amostras
            agora = self.tempo()
            m = self.osc.forma_analogica(canal, max(agora - MULTIMETRO_S, 0.0), agora)["medidas"]
            if "v_media" in m:
                return m["v_media"]
            if not self.runner.running():
                break
            time.sleep(0.01)
        return cs.ultimo.get(ponta)

    def _pontas(self) -> set[str]:
        """As nets e os pads que os instrumentos seguem agora: o osciloscópio e o multímetro."""
        if not self._mm:
            return self._cosim_quer
        limite = time.monotonic() - MULTIMETRO_SEM_PEDIDO_S
        with self._lock:
            self._mm = {p: t for p, t in self._mm.items() if t > limite}
            return self._cosim_quer | set(self._mm)

    def _nets_das_pontas(self, pontas: set[str] | None = None) -> set[str]:
        """As nets onde há pontas ("+3V3@U2.2" é a +3V3 no pad 2 do U2)."""
        pontas = self._pontas() if pontas is None else pontas
        if not any("@" in p for p in pontas):  # o `nets` percorre a placa toda
            return set(pontas)
        nets = self.ambiente.dc.nl.nets
        return {p.rpartition("@")[0] if p not in nets and "@" in p else p for p in pontas}

    def pedir_analogico(self, nets: list[str]) -> dict:
        """A janela quer ver estas pontas: a co-simulação arranca (ou continua) no próximo passo."""
        quer = {p for n in nets if (p := self.ponta_v(n)) is not None}
        with self._lock:
            if self.cosim is None and time.monotonic() - self._cosim_pedido > COSIM_SEM_PEDIDO_S:
                self._cosim_erro = ""  # o osciloscópio esteve fechado: tentar outra vez
            self._cosim_quer = quer
            self._cosim_pedido = time.monotonic()
        return self.estado_analogico()

    def seguir(self, nets: list[str]) -> None:
        """Como `pedir_analogico`, para a corrida toda e sem ter de repetir o pedido."""
        self.pedir_analogico(nets)
        self._cosim_pedido = float("inf")

    def tensao_da_net(self, ponta: str) -> float | None:
        """A tensão da net (V) no fim do último passo: a do ngspice se ele a segue, senão a da solução DC."""
        cs = self.cosim
        if cs is not None and cs.ns.tem(ponta):
            if cs.ns.no(ponta) == "0":
                return 0.0
            if (v := cs.ultimo.get(ponta)) is not None:
                return v
        sol = self.solucao_dc()
        return sol.tensao(ponta) if sol is not None else None

    def _externas_possiveis(self) -> dict[str, float]:
        """Nets dos conectores onde se pode ligar alguma coisa: net -> resistência da fonte (Ω)."""
        placa = self.ambiente.dc
        out: dict[str, float] = {}
        for m in self.models:
            if not isinstance(m, InputModel) or m.p.local != "externo" or not m.p.conector or "." not in m.p.conector:
                continue
            ref, num = m.p.conector.split(".", 1)
            pino = placa.nl.components.get(ref).pins.get(num) if ref in placa.nl.components else None
            if pino is not None and pino.net:
                out[pino.net] = self._r_externa(pino.net) if (m.analogico or m.p.tipo == "entrada") else R_BOTAO_EXTERNO_OHM
        if any(isinstance(m, CanModel) for m in self.models):  # o nó CAN: só puxa o barramento nos bits dominantes
            for par in osciloscopio.pares_can(placa, self.ambiente.bib):
                for net in par:
                    out.setdefault(net, R_NO_CAN_OHM)
        return out

    def _terminacoes_can(self) -> list[tuple[str, str, float]]:
        """(CANH, CANL, Ω) da terminação que o resto do barramento traz, com um nó CAN ligado: a que falta à placa para
        os 60 Ω. Sem ela, o barramento de uma placa sem terminação própria não voltava ao repouso dentro de um bit."""
        placa, out = self.ambiente.dc, []
        if not any(isinstance(m, CanModel) for m in self.models):
            return out
        for h, lo in osciloscopio.pares_can(placa, self.ambiente.bib):
            r = multimetro.resistencia(placa, h, lo).valor
            g = 1 / R_BARRAMENTO_CAN_OHM - (1 / r if r else 0.0)
            if r != 0 and g > 1e-3:
                out.append((h, lo, 1 / g))
        return out

    def _tirar_flancos(self, ate: float) -> tuple[dict[int, list[tuple[float, str]]], set[int]]:
        """O que o firmware escreveu nos pinos até `ate`, com a hora: GPIO -> [(t, nível)]. E os GPIO com
        escritas já depois disso, que ficam guardadas (o QEMU leva uns µs a parar no fim de um passo)."""
        with self._lock_flancos:
            todos, self._flancos = self._flancos, {}
            for g, fl in todos.items():
                k = bisect_right(fl, ate + 1e-12, key=lambda x: x[0])
                if k < len(fl):
                    self._flancos[g] = fl[k:]
                todos[g] = fl[:k]
            return todos, set(self._flancos)

    def _cosim_entradas(self, cs) -> None:
        placa = self.ambiente.dc
        v_io = placa.drive.get("v", 3.3) if placa.drive else 3.3
        parado = self._brownout or self._en_baixo
        niveis = {} if parado else self.niveis_todos()
        st = self.runner.tracker.state
        t0, agora = self._cosim_t0 + self._t_extra, self.tempo()
        flancos, por_vir = self._tirar_flancos(agora)
        # Num pino só com um pull-up (o CS de um CI sem modelo) um flanco não mexe com mais nada: só entra na hora
        # certa com uma ponta nessa net. Cada um custa uns 15 pontos da placa inteira ao ngspice.
        if flancos and cs.ns.so_pull:
            vistas = self._nets_das_pontas()
            for g in cs.ns.so_pull & flancos.keys():
                if placa.gpio_net.get(g) not in vistas:
                    del flancos[g]
        bits = self._tirar_bits(agora)
        if parado:  # em reset não se transmite: o que faltava perde-se
            with self._lock_flancos:
                for k in [k for k in self._bits if isinstance(k, int)]:
                    del self._bits[k]
                    self._bits_v.pop(k, None)
        for g in cs.ns.gpios:
            nivel, fl = niveis.get(g, "z"), [] if parado else flancos.get(g, [])
            if g in bits and not parado:
                cs.pino(g, str(self._bits_v.get(g, 1)), v_io, None, 0, [(t - self._cosim_t0, str(x)) for t, x in bits[g]])
                continue
            if g in por_vir and not parado:  # escreveu-o já depois da paragem do relógio: é do passo seguinte
                nivel = fl[-1][1] if fl else self._nivel_pino.get(g, nivel)
            elif fl and fl[-1][1] != nivel:  # mudou sem ser por uma escrita (o PWM, um reset): no fim do passo
                fl.append((agora, nivel))
            self._nivel_pino[g] = nivel
            onda = st.onda(g) if self.com_firmware and pwm.fracao(nivel) is not None else None
            cs.pino(g, nivel, v_io, onda._replace(fase=onda.fase - t0) if onda is not None else None,
                    st.pull.get(g, 0) if self.com_firmware and not parado else 0,
                    [(t - self._cosim_t0, n) for t, n in fl])
        en = getattr(self.ambiente, "energia", None)
        if cs.ns.mcu and en is not None:
            cs.fonte(cs.ns.mcu, en.i_mcu_reset if parado or self._em_preparacao else en.i_mcu)
        ts = self._modelos_tracao()["tracao"] if cs.ns.tracao else None
        if ts is not None:
            cs.fonte(cs.ns.tracao["acumulador"], ts.sistema.acumulador_v)
            for nome, fechado in ts.sistema.contactos().items():
                if nome in cs.ns.tracao["contactos"]:
                    cs.fonte(cs.ns.tracao["contactos"][nome], 1.0 if fechado else 0.0)
        fechados = self.fechados()
        for ref in cs.ns.controlos:
            cs.interruptor(ref, fechados.get(ref, cs.ns.fechados.get(ref, False)))
        tensoes = self.energia.tensoes if self.energia is not None else {}
        for net in cs.ns.fontes:
            cs.alimentacao(net, tensoes.get(net, placa.rails.get(net, 0.0)))
        ext = self.externas()
        can = {net: v for par in self._pares_can or () for net, v in zip(par, V_NO_CAN)}
        for net in cs.ns.externas:
            if net in can and (fl := bits.get(net)):
                cs.eventos(cs.ns.externas[net], [(t - self._cosim_t0, DESLIGADO_V if x else can[net]) for t, x in fl])
            elif net in can and net not in ext:
                cs.externa(net, can[net] if self._bits_v.get(net) == 0 else None)
            else:
                cs.externa(net, ext[net][0] if net in ext else None)

    def _passo_cosim(self, agora: float) -> None:
        if self._tempo_spice:  # placa sem MCU: o ngspice corre sempre, com a placa inteira
            if self.cosim is None and not self._iniciar_tempo(agora):
                return
            if time.monotonic() - self._cosim_pedido > COSIM_SEM_PEDIDO_S:
                self._cosim_quer = set()  # a janela deixou de pedir pontas: o circuito continua
        elif self.cosim is not None and (not self._cosim_quer or time.monotonic() - self._cosim_pedido > COSIM_SEM_PEDIDO_S):
            self._parar_cosim()
            self._cosim_quer = set()
            return
        nets = self._nets_das_pontas(self._cosim_quer)
        if not self._tempo_spice and self.cosim is not None and self.cosim.ns.recorte is not None and not nets <= self.cosim.ns.recorte:
            self._parar_cosim()  # uma ponta nova fora do pedaço que se está a simular: recortar outra vez
        if self.cosim is None:
            # Depois de uma falha, volta a tentar-se quando se pedem outras pontas ou se volta a abrir o osciloscópio.
            if self._cosim_erro and self._cosim_quer != self._cosim_erro_nets:
                self._cosim_erro = ""
            if not self._cosim_quer or self._cosim_erro or self.estado_analogico()["motivo"]:
                return
            from . import cosim

            amb, placa = self.ambiente, self.ambiente.dc
            try:
                ns = netlist_spice.gerar(placa.nl, amb.bib, amb, placa.rails, externo=True,
                                         pasta=getattr(amb, "pasta", None), externas=self._externas_possiveis(), resistencias=self._terminacoes_can())
                # Só o pedaço da placa ligado às pontas, com os rails como fontes ideais ao valor
                # da solução DC: menos nós e menos fontes, muito mais depressa.
                sol = self._ultima_sol or self.solucao_dc()
                fixas = {n: (sol.nets.get(n) if sol is not None and sol.nets.get(n) is not None else placa.rails.get(n, 0.0))
                         for n in ns.rigidas}
                ns = netlist_spice.recortar(ns, nets, fixas) or ns
                cs = cosim.CoSim(ns)
                for net in set(placa.gpio_net.values()) | self._cosim_quer:
                    cs.sondar(net)
                self._cosim_entradas(cs)
                cs.iniciar()
            except Exception as e:  # noqa: BLE001 — sem ngspice ou netlist recusada: o resto continua
                self._cosim_erro, self._cosim_erro_nets = str(e), set(self._cosim_quer)
                self._emit("sistema", {"estado": "osciloscópio analógico", "motivo": self._cosim_erro, "aviso": True})
                return
            self.cosim, self._cosim_t0 = cs, agora
        cs = self.cosim
        if not self._cosim_recolher():
            return
        for net in self._pontas():
            cs.sondar(net)
        self._cosim_entradas(cs)
        if not cs.lancar(agora - self._cosim_t0):
            self._cosim_falhou(cs)
            return
        self._cosim_lancado = True
        if not self.cosim_paralelo:
            self._cosim_recolher()

    def _cosim_recolher(self) -> bool:
        """Espera pelo passo do ngspice lançado e passa as amostras e as tensões dos pinos."""
        cs = self.cosim
        if cs is None or not self._cosim_lancado:
            return cs is not None
        self._cosim_lancado = False
        if not cs.esperar():
            self._cosim_falhou(cs)
            return False
        t0 = self._cosim_t0
        amostras, pontas = cs.ler_amostras(), self._pontas()
        for net, pts in amostras.items():
            if net not in self._internas and (not self._tempo_spice or net in pontas):  # só as pontas pedidas ocupam memória
                self.osc.amostras(osciloscopio.canal_v(net), [(t0 + t, v) for t, v in pts])
        if self._tempo_spice:
            self._aplicar_tempo(cs, amostras)
        if self._ultima_sol is not None and self.ambiente.mcu is not None and not self.ambiente.alimentacao:
            self._aplicar_entradas(self._ultima_sol, cs.ultimo)
        return True

    def _cosim_falhou(self, cs) -> None:
        if self._parar:  # foi o `stop` que o mandou parar
            return
        self._cosim_erro, self._cosim_erro_nets = cs.erro or "o ngspice parou", set(self._cosim_quer)
        self._parar_cosim()
        if self._tempo_spice:
            self._sem_tempo(self._cosim_erro)
            return
        self._emit("sistema", {"estado": "osciloscópio analógico", "motivo": self._cosim_erro, "aviso": True})

    # --- circuito no tempo (ngspice sempre a correr, com a placa inteira) -----------
    @property
    def com_firmware(self) -> bool:
        return self.ambiente.mcu is not None and not self.sem_firmware

    def _quer_tempo(self) -> bool:
        """O circuito anda no ngspice? Sempre que há uma placa para calcular (com firmware, no modo por
        passos) e a libngspice."""
        if not self.circuito_spice or self.ambiente.alimentacao:
            return False
        if self.com_firmware and not getattr(self.runner, "passo_s", None):
            return False  # em tempo real o circuito e o firmware não andam juntos
        if getattr(self.ambiente, "dc", None) is None or getattr(self.ambiente, "bib", None) is None:
            return False
        from . import spice

        if not spice.disponivel():
            self._tempo_erro = "sem a libngspice (brew install libngspice): só a solução DC"
            return False
        return True

    def _segue_ngspice(self, m) -> bool:
        """Com o circuito no tempo, este modelo segue o ngspice? Os LEDs e relés do circuito e, sem
        firmware, também os que os pinos do MCU comandam, as cargas desses relés e os próprios pinos."""
        if isinstance(m, PinoModel):
            return True
        if not isinstance(m, OutputModel):
            return False
        if m.p.tipo == "carga":  # a carga nos contactos de um relé segue o relé
            rele = m.p.detalhes.get("rele")
            return any(x.p.ref == rele and x.p.tipo == "rele" and self._segue_ngspice(x)
                       for x in self.models if isinstance(x, OutputModel))
        if m.p.tipo == "sinal" and m.saida:  # saída com transístor num conector: segue a corrente na carga
            return self.com_firmware and bool(eletrico.net_da_saida(self.ambiente.dc.nl, m.p))
        if m.p.tipo not in ("led", "rele"):
            return False
        if m.p.ativo == "circuito" or m.p.ativo == "sempre" and self.com_firmware:
            return True
        return self.ambiente.mcu is not None and m.p.gpio >= 0 and m.p.ativo in ("alto", "baixo")

    def _do_ngspice(self, m) -> bool:
        """Este modelo segue agora o ngspice (e não a solução DC nem o nível do pino)?"""
        if not self._tempo_spice or not self._segue_ngspice(m):
            return False
        if self.cosim is None:  # o ngspice ainda está a arrancar: a placa começa desligada, não pela DC
            return True
        ref = m.p.detalhes.get("rele") if m.p.tipo == "carga" else m.p.ref
        return any(x[0] in ("led", "bobina", "pino", "saida") and x[1] == ref for x in self._internas.values())

    def _netlist_tempo(self):
        """A netlist da placa inteira para o circuito no tempo, com um amperímetro em cada LED."""
        amb, placa = self.ambiente, self.ambiente.dc
        leds = [m.p.ref for m in self.models if isinstance(m, OutputModel) and m.p.tipo == "led" and self._segue_ngspice(m)]
        cargas = {eletrico.net_da_saida(placa.nl, m.p): (eletrico.SAIDAS[m.saida], eletrico.R_CARGA_EXT)
                  for m in self.models if isinstance(m, OutputModel) and m.p.tipo == "sinal" and self._segue_ngspice(m)}
        c, tracao = self._modelos_tracao(), None
        if c["tracao"] is not None and self.com_firmware:
            canais = c["adc"].p.detalhes.get("canais", []) if c["adc"] is not None else []
            tracao = no_circuito(c["tracao"].p.detalhes, c["tracao"].sistema, placa.nl, canais)
        cobre = getattr(amb, "quedas", None) if self.resistencia_pistas else None
        conectores = {n: m.p.conector for m in self.models for n in self._nets_do_conector(m)}
        return netlist_spice.gerar(placa.nl, amb.bib, amb, placa.rails, externo=True, pasta=getattr(amb, "pasta", None),
                                   externas=self._externas_possiveis(), resistencias=self._terminacoes_can(), amperimetros=leds, cargas=cargas, tracao=tracao,
                                   pistas=cobre.redes if cobre is not None else None, i_max=cobre.i_max if cobre is not None else None,
                                   conectores={**conectores, **(tracao or {}).get("conectores", {})})

    def _nets_do_conector(self, m) -> list[str]:
        """A net do pino do conector onde este modelo liga (nenhuma, se é uma peça da placa)."""
        ref, _, num = (m.p.conector or "").partition(".") if getattr(m, "p", None) is not None and m.p.local == "externo" else ("", "", "")
        comp = self.ambiente.dc.nl.components.get(ref)
        pino = comp.pins.get(num) if comp is not None else None
        return [pino.net] if pino is not None and pino.net else []

    def _iniciar_tempo(self, agora: float) -> bool:
        """Arranca o ngspice com a placa inteira, do zero (`uic`: condensadores descarregados). Se ele desiste com a
        placa a ligar ("Timestep too small": um CI a passar o limiar dele), recomeça com as opções seguintes de `cosim.TOLERANCIAS`."""
        from . import cosim

        erro = ""
        for tolerancias in cosim.TOLERANCIAS:
            try:
                self._tempo_com(agora, tolerancias)
            except Exception as e:  # noqa: BLE001 — sem ngspice ou netlist recusada: fica a solução DC
                erro = str(e)
                if "Timestep too small" not in erro:
                    break
                continue
            if tolerancias:
                self._emit("sistema", {"estado": "circuito no tempo",
                                       "motivo": f"o ngspice só conseguiu ligar a placa com outras opções de cálculo ({tolerancias})"})
            return True
        self._sem_tempo(erro)
        return False

    def _tempo_com(self, agora: float, tolerancias: str) -> None:
        from . import cosim

        placa = self.ambiente.dc
        try:
            ns = self._netlist_tempo()
            cs = cosim.CoSim(ns, uic=True, max_amostras=TEMPO_MAX_AMOSTRAS, tolerancias=tolerancias)
            internas: dict[str, tuple] = {}
            de_fora: list[str] = []
            for m in self.models:  # os pinos estão no fim: os LEDs e os relés têm as sondas primeiro
                if not self._segue_ngspice(m):
                    continue
                if len(internas) >= TEMPO_MAX_SONDAS:
                    de_fora.append(m.p.ref)
                    continue
                ref = m.p.ref
                if isinstance(m, PinoModel):
                    if m.p.net and ns.tem(m.p.net):  # uma net que só liga a peças sem modelo fica pela DC
                        internas[f"pino:{ref}"] = ("pino", ref)
                        cs.sondar_no(f"pino:{ref}", ns.no(m.p.net))
                elif m.p.tipo == "led" and ref in ns.amperimetros:
                    internas[f"i:{ref}"] = ("led", ref)
                    cs.sondar_no(f"i:{ref}", ns.amperimetros[ref])
                elif m.p.tipo == "rele" and ref in ns.bobinas:
                    a, b, _, _ = ns.bobinas[ref]
                    ctl = ns.comandos.get(ref)  # com a inércia da bobina: um PWM não a faz bater
                    if ctl:
                        internas[f"bobina:{ref}:c"] = ("bobina", ref, "c")
                        cs.sondar_no(f"bobina:{ref}:c", ctl)
                    for lado, no in (("a", a), ("b", b)):
                        internas[f"bobina:{ref}:{lado}"] = ("bobina", ref, lado)
                        if no != "0":
                            cs.sondar_no(f"bobina:{ref}:{lado}", no)
                elif m.p.tipo == "sinal":
                    net = eletrico.net_da_saida(placa.nl, m.p)
                    if net in ns.cargas or net in ns.tracao.get("nets", ()):
                        internas[f"saida:{ref}"] = ("saida", ref, net)
                        cs.sondar_no(f"saida:{ref}", ns.no(net))
            if ns.tracao:
                pares = {**ns.tracao["bobinas"], "cap": (ns.tracao["nos"]["veic_mais"], ns.tracao["nos"]["veic_menos"]),
                         "veic": (ns.tracao["nos"]["veic_mais"], ns.tracao["nos"]["menos"])}
                for nome, nos in pares.items():
                    for lado, no in zip("ab", nos):
                        if no != "0":
                            internas[f"ts:{nome}:{lado}"] = ("ts", nome)
                            cs.sondar_no(f"ts:{nome}:{lado}", no)
            if self.ambiente.mcu is None or ns.mcu:  # sem firmware, a energia vem das tabelas do MCU
                for net, vetor in sorted(ns.rails_fonte.items()):  # a corrente de cada fonte, para a energia
                    if len(internas) < TEMPO_MAX_SONDAS:
                        internas[f"rail:{net}"] = ("rail", net)
                        cs.sondar_no(f"rail:{net}", vetor)
            nets = set()
            if self.com_firmware:  # o que o firmware lê, a alimentação do MCU, o EN e as saídas dos CIs
                nets = {*placa.gpio_net.values(), *ns.saidas_ci, ns.mcu_net, self._net_en()} - {"", None}
                for m in self.models:
                    if isinstance(m, AdcIsoladoModel):
                        nets |= {c[k] for c in m.p.detalhes.get("canais", []) for k in ("net", "ref", "no") if c.get(k)}
            else:
                nets = set(ns.saidas_ci)
            for m in self._monitores():
                nets |= {p for papel in ("in_mais", "in_menos", "vbus", "vcc", "gnd") if (p := self._ponta_monitor(m, papel))}
            for net in sorted(nets | self._cosim_quer):
                if net in self._cosim_quer or ns.tem(net):
                    cs.sondar(net)
            self._cosim_t0 = agora
            self._em_preparacao = self.com_firmware
            self._cosim_entradas(cs)
            cs.iniciar()
            preparado = self._ate_ao_en(cs) if self.com_firmware and not self._brownout else 0.0
        except Exception:
            self._em_preparacao = False
            if self.cosim is None and "cs" in locals():
                cs.parar()
            raise
        self._em_preparacao, self._en_baixo = False, False
        self._internas, self._tempo_ant = internas, {}
        self.cosim, self._cosim_t0 = cs, agora - preparado
        self._queda_mcu = ""
        if self.com_firmware:
            self._ler_ci(cs)
            if not self._iniciada:
                self.t_en = preparado
                self.passo_circuito()  # os níveis e as tensões com que o firmware começa
        if de_fora:
            self._emit("sistema", {"estado": "circuito no tempo", "aviso": True,
                                   "motivo": f"sinais a mais para o ngspice: {', '.join(de_fora)} seguem só a solução DC"})
        fora = sorted(r for r in ns.omitidos if placa.nl.components.get(r) is not None)
        if fora:
            self._emit("sistema", {"estado": "circuito no tempo", "aviso": True,
                                   "motivo": "peças fora do ngspice (sem modelo): " + ", ".join(fora)})

    def _net_en(self) -> str | None:
        from .board import _en_net

        return _en_net(self.ambiente.dc.nl, self.ambiente.mcu) if self.ambiente.mcu is not None else None

    def _ate_ao_en(self, cs) -> float:
        """A placa a ligar com o MCU em reset: anda até a alimentação dele chegar e o EN passar o nível alto
        (o condensador do EN a carregar). Devolve quanto levou (s); o firmware começa aí."""
        ns, en = cs.ns, self._net_en()
        v_min = getattr(self.ambiente.energia, "mcu_v_min", 0.0) if getattr(self.ambiente, "energia", None) is not None else 0.0
        com_en = bool(en) and ns.tem(en) and ns.no(en) != "0"
        t = 0.0
        while t < T_LIGAR_MAX_S:
            t += PASSO_LIGAR_S
            if not cs.avancar(t):
                raise RuntimeError(cs.erro or "o ngspice parou com a placa a ligar")
            v = cs.ultimo
            vdd = v.get(ns.mcu_net) if ns.mcu_net else None
            if vdd is not None and vdd < v_min:
                continue
            if not com_en or v.get(en, 0.0) >= VIH_FRACAO * (vdd if vdd is not None else self.ambiente.dc.drive.get("v", 3.3)):
                break
        else:
            self._emit("sistema", {"estado": "circuito no tempo", "aviso": True, "motivo":
                                   f"no ngspice, a alimentação ou o EN do MCU não chegam ao nível alto em {T_LIGAR_MAX_S:g} s: "
                                   "na placa real o firmware pode não arrancar"})
        cs.ler_amostras()  # as de antes de o firmware correr não têm tempo no osciloscópio
        return t

    def _ler_ci(self, cs) -> None:
        """As saídas dos CIs que só o ngspice corre passam à solução DC (multímetro, térmica, quem manda em cada pino)."""
        v = cs.ultimo
        novo = {n: (round(v[n] / PASSO_CI_V) * PASSO_CI_V, r) for n, r in cs.ns.saidas_ci.items() if n in v}
        if novo != self._v_ci:
            self._v_ci = novo
            self._circuito_sujo = True

    def _tempo_reconfigurado(self) -> None:
        """A janela mudou a placa (uma fonte, um externo): se a netlist mudou, o ngspice
        recomeça com ela no passo seguinte (do zero, como a placa a ligar outra vez)."""
        if not self._tempo_spice or self.cosim is None:
            return
        try:
            nova, atual = self._netlist_tempo(), self.cosim.ns
            # O valor das fontes não está no texto: a tensão de uma que muda chega pelo `_cosim_entradas`.
            igual = nova.texto == atual.texto and (self.com_firmware or nova.fontes == atual.fontes)
        except Exception:  # noqa: BLE001 — se não der para comparar, recomeça
            igual = False
        if igual:
            return
        self._parar_cosim()
        self._emit("sistema", {"estado": "circuito no tempo", "aviso": True,
                               "motivo": "a placa mudou: o ngspice recomeçou do zero (condensadores descarregados)"})

    def _sem_tempo(self, motivo: str) -> None:
        """O ngspice não arrancou ou parou: os LEDs e os relés voltam à solução DC."""
        self._tempo_spice = False
        self._tempo_erro = self._sem_tempo_dito = motivo
        self._internas, self._i_tempo, self._v_ci, self._queda_mcu = {}, {}, {}, ""
        self.runner.tracker and self._repor_saidas()
        self._emit("sistema", {"estado": "circuito no tempo", "motivo": f"{motivo}; continua só com a solução DC", "aviso": True})
        self._circuito_sujo = True
        try:
            self.passo_circuito()
        except Exception:  # noqa: BLE001
            pass

    def _repor_saidas(self) -> None:
        """Sem o ngspice, os LEDs, relés e saídas dos pinos voltam a seguir o nível deles."""
        if self.com_firmware:
            for m in self.models:
                if isinstance(m, OutputModel) and m.p.gpio >= 0 and m.p.ativo in ("alto", "baixo") and m.update(self.runner.tracker.state):
                    self._emit("periferico", m.card())

    def _serie(self, cs, amostras: dict, chave: str) -> list[tuple[float, float]]:
        """As amostras deste passo de uma sonda interna, com a última do passo anterior à frente."""
        pts = list(amostras.get(chave) or [])
        ant = self._tempo_ant.get(chave)
        if pts:
            self._tempo_ant[chave] = pts[-1]
            self._ultima_serie = pts
        elif chave in cs.ultimo:  # o ngspice não deu pontos novos: o valor mantém-se
            pts = self._ultima_serie = [(cs.t, cs.ultimo[chave])]
        return ([ant] if ant is not None else []) + pts

    def _aplicar_tempo(self, cs, amostras: dict) -> None:
        """LEDs pela corrente média do passo; relés pela bobina, com a histerese do ngspice (e as
        cargas pelo relé); pinos do MCU pela última tensão do passo."""
        por_ref = {m.p.ref: m for m in self.models if isinstance(m, (OutputModel, PinoModel)) and self._segue_ngspice(m)}
        feitos: set[str] = set()
        i_rails: dict[str, float] = {}
        estado = self.runner.tracker.state
        for chave, info in self._internas.items():
            if info[0] == "ts":  # lê-se no `_passo_tracao`
                continue
            if info[0] == "rail":  # a corrente que a fonte dá: no ngspice entra no + (negativa)
                i = _media(self._serie(cs, amostras, chave))
                if i is not None:
                    i_rails[info[1]] = -i
                continue
            m = por_ref.get(info[1])
            if m is None or info[1] in feitos:
                continue
            if info[0] == "pino":  # o que o pino lê é o valor de agora, não a média
                serie = self._serie(cs, amostras, chave)
                if serie and m.ler_tensao(serie[-1][1], casas=2):
                    self._emit("periferico", m.card())
                continue
            if info[0] == "led":
                i = _media(self._serie(cs, amostras, chave))
                if i is None:
                    continue
                m.p.detalhes["eletrico"] = {**(m.p.detalhes.get("eletrico") or {}), "i_ma": round(i * 1000, 2)}
                onda = estado.onda(m.p.gpio) if self.com_firmware and m.p.gpio >= 0 and estado.is_output(m.p.gpio) else None
                if onda is not None:  # com PWM vê-se aceso se a corrente do pico chega, com menos brilho
                    i = max(v for _, v in self._ultima_serie)
                on = i >= float(m.p.detalhes.get("i_visivel_a", I_VISIVEL_A))
                if m.mostrar_onda(onda) and on == m.ativo:
                    self._emit("periferico", m.card())
            elif info[0] == "saida":  # conduz se a carga de fora fica com mais de metade da tensão dela
                v, outro = _media(self._serie(cs, amostras, chave)), self._outro_lado(cs, info[2])
                if v is None:
                    continue
                on = abs(outro - v) > max(abs(outro) / 2, 1.0) if m.saida == "low-side" else v > eletrico.V_HIGH_SIDE
            elif f"bobina:{info[1]}:c" in cs.sondas:
                feitos.add(info[1])
                _, _, op, lib = cs.ns.bobinas[info[1]]
                on = m.ativo
                for _, v in self._serie(cs, amostras, f"bobina:{info[1]}:c"):
                    on = v >= op if not on else v > lib
                r = self.ambiente.dc._r_bobina(info[1]) if hasattr(self.ambiente.dc, "_r_bobina") else 0.0
                m.p.detalhes["eletrico"] = {"i_bobina_ma": round(cs.ultimo.get(f"bobina:{info[1]}:c", 0.0) / r * 1000, 2) if r else None}
            else:
                feitos.add(info[1])
                _, _, op, lib = cs.ns.bobinas[info[1]]
                sa = self._serie(cs, amostras, f"bobina:{info[1]}:a") if f"bobina:{info[1]}:a" in cs.sondas else []
                sb = self._serie(cs, amostras, f"bobina:{info[1]}:b") if f"bobina:{info[1]}:b" in cs.sondas else []
                on = m.ativo
                for k in range(max(len(sa), len(sb))):
                    va = sa[min(k, len(sa) - 1)][1] if sa else 0.0
                    vb = sb[min(k, len(sb) - 1)][1] if sb else 0.0
                    v = abs(va - vb)  # como os contactos no ngspice: a bobina não tem polaridade
                    on = v >= op if not on else v > lib
                if sa or sb:
                    va = sa[-1][1] if sa else 0.0
                    vb = sb[-1][1] if sb else 0.0
                    r = self.ambiente.dc._r_bobina(info[1]) if hasattr(self.ambiente.dc, "_r_bobina") else 0.0
                    m.p.detalhes["eletrico"] = {"i_bobina_ma": round(abs(va - vb) / r * 1000, 2) if r else None}
            if on != m.ativo:
                m.ativo = on
                m.transicoes += 1
                self._emit("periferico", m.card())
        for m in self.models:  # a carga nos contactos de um relé que segue o ngspice
            if isinstance(m, OutputModel) and m.p.tipo == "carga" and self._do_ngspice(m):
                rele = por_ref.get(m.p.detalhes.get("rele"))
                if rele is not None and rele.ativo != m.ativo:
                    m.ativo = rele.ativo
                    m.transicoes += 1
                    self._emit("periferico", m.card())
        if i_rails:
            self._i_tempo = {n: round(i, 6) for n, i in i_rails.items()}  # ao µA: sem mudar por ruído numérico
            if self.ambiente.mcu is None:
                self._corrente_circuito(self._i_tempo)
        self._ler_ci(cs)
        if self.com_firmware:
            if cs.ns.mcu:
                self._ver_queda(cs, amostras.get(cs.ns.mcu_net) or [])
            self._ver_en(cs, amostras)

    def _outro_lado(self, cs, net: str) -> float:
        """Tensão do lado de fora da carga ligada a uma saída: a do SDC, nas bobinas do sistema de tração."""
        if net in cs.ns.cargas:
            return cs.ns.cargas[net][0]
        no = cs.ns.no(net)
        nome = next((n for n, (_, b) in cs.ns.tracao["bobinas"].items() if b == no), None)
        return cs.ultimo.get(f"ts:{nome}:a", 0.0)

    def _ver_queda(self, cs, pts: list[tuple[float, float]]) -> None:
        """Brownout pelo ngspice: a alimentação do MCU abaixo do mínimo dentro do passo (um pico de corrente)."""
        en = self.ambiente.energia
        v_min = getattr(en, "mcu_v_min", 0.0)
        v = min((x for _, x in pts), default=cs.ultimo.get(cs.ns.mcu_net, v_min))
        agora = cs.ultimo.get(cs.ns.mcu_net, v)
        if v < v_min and not self._queda_mcu:
            self._queda_mcu = f"a alimentação do {en.mcu_ref or 'MCU'} caiu a {v:.2f} V no ngspice, abaixo do mínimo ({v_min:.2f} V)".replace(".", ",")
            if not self._brownout:
                self._em_reset(self._queda_mcu)
        elif self._queda_mcu and agora >= v_min:
            self._queda_mcu = ""
            if not self._en_baixo:
                self.passo_energia(0)  # solta o chip já, se a energia deixar

    def _en_no_ngspice(self) -> bool:
        cs, net = self.cosim, self._net_en()
        return self._tempo_spice and self.com_firmware and cs is not None and bool(net) and net in cs.sondas

    def _ver_en(self, cs, amostras: dict) -> None:
        """O reset pela tensão no EN: para o chip abaixo de VIL e só o solta acima de VIH, com o tempo que o
        condensador do EN leva a carregar (o botão de reset, ou uma queda da alimentação)."""
        if not self._en_no_ngspice():
            return
        net = self._net_en()
        vdd = cs.ultimo.get(cs.ns.mcu_net) if cs.ns.mcu_net else None
        vdd = self.ambiente.dc.drive.get("v", 3.3) if vdd is None else vdd
        v = cs.ultimo.get(net, vdd)
        if not self._en_baixo and min((x for _, x in amostras.get(net) or []), default=v) < VIL_FRACAO * vdd:
            self._en_baixo = True
            if self.runner.running() and not self._brownout:
                self.runner.hold_reset()
                self._emit("sistema", {"estado": "MCU parado", "motivo": self.mcu_parado(), "aviso": True})
        if self._en_baixo and v >= VIH_FRACAO * vdd:
            self._en_baixo = False
            if self._brownout:
                self.passo_energia(0)
            elif self.runner.running():
                self.runner.reset()
                self._emit("sistema", {"estado": "MCU a arrancar", "motivo": f"o EN voltou a subir ({v:.2f} V)".replace(".", ","), "aviso": True})

    def mcu_parado(self) -> str:
        """Porque é que o MCU não está a correr o firmware, com os valores que o dizem ("" se está a correr ou se não há MCU)."""
        mcu = self.ambiente.mcu
        if mcu is None:
            return ""
        nome, n = f"{mcu.ref} parado: ", lambda x: f"{x:.2f} V".replace(".", ",")
        if self.ambiente.alimentacao:
            return nome + self.ambiente.alimentacao
        if self._brownout:
            return nome + (self._motivo_reset or self.ambiente.em_reset or "sem tensão na alimentação.")
        if self._en_baixo and self.cosim is not None:
            cs, net = self.cosim, self._net_en()
            vdd = cs.ultimo.get(cs.ns.mcu_net) if cs.ns.mcu_net else None
            vdd = self.ambiente.dc.drive.get("v", 3.3) if vdd is None else vdd
            return f"{nome}o EN ({net.lstrip('/')}) está a {n(cs.ultimo.get(net, 0.0))} e só arranca acima de {n(VIH_FRACAO * vdd)}."
        if any(m.p.tipo == "reset" and m.ativo for m in self.models):
            return nome + "o botão de reset está premido (EN à massa)."
        return ""

    def _parar_cosim(self) -> None:
        cs, self.cosim = self.cosim, None
        self._cosim_lancado = False
        if cs is not None:
            try:
                cs.parar()
            except Exception:  # noqa: BLE001
                pass

    def temperaturas(self, t_ambiente: float | None = None) -> dict | None:
        """Temperatura de cada peça agora (termica.Termica.calcular), ou None sem placa."""
        ter = getattr(self.ambiente, "termica", None)
        sol = self.solucao_dc() if ter is not None else None
        return ter.calcular(sol, t_ambiente) if sol is not None else None

    def passo_energia(self, dt: float) -> None:
        """Atualiza correntes, tensões e baterias; brownout se o MCU ficar sem tensão."""
        en = getattr(self.ambiente, "energia", None)
        if en is None:
            return
        # Com a placa no ngspice, a corrente de cada rail é a que ele dá, com o MCU e os reguladores.
        medidas = self._i_tempo if self._tempo_spice and self._i_tempo else None
        est = en.passo(self.niveis_gpio(), dt, self._i_circuito, medidas)
        self.energia = est
        regs = list(est.reguladores.items())
        for m in self.models:
            if isinstance(m, SupplyModel) and m.p.ref in est.fontes:
                antes = (m.card()["texto"], len(m.reguladores))
                m.energia = est.fontes[m.p.ref]
                m.reguladores = [{"ref": r, **d} for r, d in regs]
                if (m.card()["texto"], len(m.reguladores)) != antes:
                    self._emit("periferico", m.card())
            elif isinstance(m, OutputModel) and not self._do_ngspice(m) and m.alimentado(est.tensoes):
                self._emit("periferico", m.card())
        if self.ambiente.em_reset:  # o EN à massa: o chip nunca sai do reset
            if not self._brownout:
                self._em_reset(self.ambiente.em_reset)
        elif est.brownout and not self._brownout:
            self._em_reset(est.avisos[-1] if est.avisos else "")
        elif self._brownout and not est.brownout and not self._queda_mcu and not self._en_baixo:
            # Em reset o chip gasta pouco e a tensão sobe: só volta a arrancar se aguentar a correr.
            en.em_reset = False
            if en.passo(self.niveis_gpio(), circuito=self._i_circuito).brownout:
                en.em_reset = True
                return
            self._brownout = False
            if self.runner.running():
                self.runner.reset()
            self._emit("sistema", {"estado": "a correr"})

    def _ver_energia(self) -> None:
        antes = time.monotonic()
        while self.runner.running():
            time.sleep(0.25)
            agora = time.monotonic()
            try:
                self.passo_energia(agora - antes)
                self.passo_circuito()
            except Exception as e:  # noqa: BLE001 — a energia é informativa: nunca para a simulação
                self._falhou("a energia", e)
            antes = agora

    def _marcar_entradas(self) -> None:
        for m in self.models:
            if isinstance(m, I2cModel):
                m.firmware = bool(getattr(self.runner, "i2c", False)) and m.ativo
            if isinstance(m, AdcIsoladoModel):
                m.firmware = bool(getattr(self.runner, "amc", False))
            if isinstance(m, MonitorModel):
                m.firmware = bool(getattr(self.runner, "ina", False)) and m.ativo
            if isinstance(m, CanModel):
                m.firmware = bool(getattr(self.runner, "can", False))
            if isinstance(m, InputModel):
                if m.analogico:
                    m.firmware = getattr(self.runner, "adc", False) and m.p.gpio in sum(adc_gpio(getattr(self.runner, "familia", "esp32")), ())
                else:
                    # Entrada do circuito (placa sem MCU): é a simulação que a vê, sem firmware.
                    m.firmware = m.p.ativo == "circuito" or (self.runner.entradas and (m.p.gpio >= 0 or m.p.tipo == "reset"))
                    if self.sem_firmware:  # sem firmware: o cartão do pino mostra o que ele lê
                        m.firmware = True

    def stop(self) -> None:
        self._parar = True
        self.runner.stop()
        self._parar_cosim()
        self._emit("sistema", {"estado": "parado"})

    def _nomes_gpio(self) -> dict[str, str]:
        """GPIO -> nome do pino para a janela, quando não é "GPIO<n>" (STM32: PA5, PC13)."""
        mcu = self.ambiente.mcu
        if mcu is None or not mcu.familia.startswith("stm32"):
            return {}
        from .board import nome_gpio

        return {str(g): nome_gpio(mcu.familia, g) for g in sorted(set(mcu.gpio_por_pino.values()))}

    def snapshot(self) -> dict:
        with self._lock:
            serial = list(self.serial[-200:])
        return {
            "nome": self.nome,
            "mcu": self.ambiente.mcu.modelo if self.ambiente.mcu else None,
            "mcu_ref": self.ambiente.mcu.ref if self.ambiente.mcu else None,
            "nomes_gpio": self._nomes_gpio(),
            "tempo": round(self.tempo(), 1),
            "relogio": self.relogio(),
            "a_correr": self.runner.running(),
            "perifericos": [m.card() for m in self.models],
            "avisos": [a.__dict__ for a in self.ambiente.avisos],
            "serie": serial,
            "tem_placa": self.placa is not None,
            "alimentacao": self.ambiente.alimentacao,
            "em_reset": self.ambiente.em_reset,
            "brownout": self._brownout,
            "mcu_parado": self.mcu_parado(),
            "origem": self.ambiente.origem,
            "avisos_cobre": sum(a.gravidade in ("erro", "aviso") and a.tipo in TIPOS_COBRE for a in self.ambiente.avisos),
            "entradas_firmware": self.runner.entradas,
            "sem_firmware": self.sem_firmware,
            "circuito_tempo": self._tempo_spice,
            "energia": self.energia.para_dict() if self.energia is not None else None,
        }

    def reconfigurar(self, ambiente: Ambiente) -> None:
        """Troca os periféricos (editados na janela) sem parar o firmware."""
        if not self._no_ciclo():  # modo por passos: no fim do passo em curso
            with self._lock:
                self._pendentes.append(lambda: self._reconfigurar(ambiente))
            return
        self._reconfigurar(ambiente)

    def _reconfigurar(self, ambiente: Ambiente) -> None:
        models = self._fazer_modelos(ambiente, self.models)
        state = self.runner.tracker.state
        for m in models:
            if isinstance(m, OutputModel):
                if ambiente.alimentacao:
                    m.ativo = False
                elif m.p.gpio >= 0 and m.p.ativo not in ("sempre", "nunca") and not self._do_ngspice(m):
                    m.update(state)
                    m.transicoes = 0
        antes = self.ambiente
        with self._lock:
            self.ambiente = ambiente
            self.models = models
            self._perto_de, self._pares_can = {}, None
        self._manter_estado(antes)
        en = getattr(ambiente, "energia", None)
        if en is not None and en.fontes:
            en.em_reset = self._brownout  # a energia nova começa como o chip está
            try:  # já com a tensão nova: LED de alimentação, brownout
                self.passo_energia(0)
            except Exception as e:  # noqa: BLE001 — a energia é informativa: nunca para a simulação
                self._falhou("a energia", e)
        self._circuito_sujo = True
        self._marcar_entradas()
        if self.runner.running():
            self.runner.set_inputs(self._niveis())
            if getattr(self.runner, "adc", False):
                self.runner.set_adc(self._tensoes())
            if getattr(self.runner, "i2c", False):
                for tipo, cfg in self._i2c().items():
                    self.runner.set_i2c(tipo, **cfg)
        self._tempo_reconfigurado()
        self._apos_reconfigurar()
        self._emit("config", {"perifericos": [m.card() for m in self.models]})

    def _manter_estado(self, antes: Ambiente) -> None:
        """A placa continua ligada quando a janela muda um externo: as passagens da alimentação, os relés e a
        carga das baterias (a não ser que seja ela que mudou) ficam como estavam no ambiente de `antes`."""
        en, en_antes = getattr(self.ambiente, "energia", None), getattr(antes, "energia", None)
        if en is not None and en_antes is not None:
            en.manter(en_antes)
            en.acelerar = en_antes.acelerar
            carga = lambda amb: {p.ref: p.detalhes.get("carga_pct") for p in amb.perifericos if p.tipo == "bateria"}  # noqa: E731
            pedida, pedida_antes = carga(self.ambiente), carga(antes)
            velhas = {f.ref: f for f in en_antes.fontes if f.tipo == "bateria"}
            for f in en.fontes:
                if f.ref in velhas and pedida.get(f.ref) == pedida_antes.get(f.ref):
                    f.carga_pct = velhas[f.ref].carga_pct
        placa, placa_antes = getattr(self.ambiente, "dc", None), getattr(antes, "dc", None)
        if placa is not None and placa_antes is not None:
            placa.reles = {ref: placa_antes.reles.get(ref, on) for ref, on in placa.reles.items()}

    def _apos_reconfigurar(self) -> None:
        """Gancho para a Preparacao: repor o estado de arranque nos modelos novos."""

    def entrada(self, ref: str, valor) -> bool:
        """Carregar num botão / mudar um interruptor na janela.

        No modo por passos, um pedido de outra thread (a janela) entra no fim do passo
        em curso, com o QEMU parado."""
        if not self._no_ciclo():
            m = next((m for m in self.models if m.p.ref == ref), None)
            if m is None:
                return False
            if isinstance(m, PinoModel) and not isinstance(valor, bool) and str(valor).strip().lower() not in ESTADOS_PINO:
                return False
            with self._lock:
                self._pendentes.append(lambda: self._entrada(ref, valor))
            return True
        return self._entrada(ref, valor)

    def _entrada(self, ref: str, valor) -> bool:
        for m in self.models:
            if isinstance(m, PinoModel) and m.p.ref == ref:
                try:
                    mudou = m.set(valor)
                except ValueError:
                    return False
                v_antes = m.tensao
                if mudou:
                    self.runner.forcar(m.p.gpio, m.estado)
                    self._circuito_sujo = True
                    self.passo_circuito()  # o pino mexe já no circuito (LEDs, multímetro)
                if m.tensao == v_antes:  # senão o passo_circuito já mandou o cartão
                    self._emit("periferico", m.card())
                return True
            if isinstance(m, SupplyModel) and m.p.ref == ref and isinstance(valor, dict):
                en = getattr(self.ambiente, "energia", None)
                f = next((f for f in (en.fontes if en else []) if f.ref == ref), None)
                if f is None:
                    return False
                if valor.get("carga_pct") is not None and f.tipo == "bateria":
                    f.carga_pct = max(0.0, min(100.0, float(valor["carga_pct"])))
                    m.p.detalhes["carga_pct"] = round(f.carga_pct, 2)
                if valor.get("acelerar") is not None:
                    en.acelerar = max(1.0, float(valor["acelerar"]))
                self.passo_energia(0)
                self._emit("periferico", m.card())
                return True
            if isinstance(m, CanModel) and m.p.ref == ref:
                if str(valor).strip().lower() in ("desligado", "ligado"):  # fio do CAN cortado / reposto
                    m.p.detalhes["desligado"] = str(valor).strip().lower() == "desligado"
                    if self.runner.running():
                        self.runner.set_can(ativo=not m.p.detalhes["desligado"])
                    self._emit("periferico", m.card())
                    return True
                try:
                    mudou = m.set(valor)
                except ValueError:  # mal escrita: fica tudo como estava
                    self._emit("periferico", m.card())
                    return False
                if mudou:
                    if self.runner.running():
                        self.runner.set_can(periodicos=m.periodicos)
                        m.programar(self._t_qemu())
                    self._emit("periferico", m.card())
                return True
            if isinstance(m, TracaoModel) and m.p.ref == ref:
                m.no_circuito = self._tempo_spice and self.cosim is not None and bool(self.cosim.ns.tracao)
                try:
                    m.set(valor)
                except (ValueError, TypeError, AttributeError) as e:
                    self._recusa = str(e)
                    return False
                self._emit("periferico", m.card())
                return True
            if isinstance(m, I2cModel) and m.p.ref == ref:
                if m.set(valor):
                    if self.runner.running() and m.ativo:
                        d = m.p.detalhes
                        self.runner.set_i2c("sensor", temperatura_c=d.get("temperatura_c"), humidade=d.get("humidade"))
                    self._emit("periferico", m.card())
                return True
            if isinstance(m, InputModel) and m.p.ref == ref:
                if m.set(valor):
                    if self.runner.running() and not self.ambiente.alimentacao:
                        if m.p.tipo == "reset" and self._en_no_ngspice():
                            pass  # é a tensão no EN (com o condensador dele) que para e solta o chip
                        elif m.p.tipo == "reset":
                            if m.ativo:  # EN a 0: o chip para e as saídas soltam-se
                                self.runner.hold_reset()
                            else:  # ao largar o botão, o chip volta a arrancar
                                self.runner.reset()
                        else:
                            self.passo_circuito()  # o circuito já com a entrada nova (botão da placa, pull-up...)
                            if m.analogico:
                                self.runner.set_adc(self._tensoes())
                            else:
                                self._enviar_niveis()
                    if m.p.gpio >= 0 and not m.analogico:
                        self.osc.registar(osciloscopio.gpio(m.p.gpio), m.nivel(), self.tempo())
                    self._emit("periferico", m.card())
                    self._circuito_sujo = True
                    if not self._iniciada or not self.runner.running():
                        self.passo_circuito()  # sem ciclo a correr: já
                return True
        return False

    def limitar(self, seconds: float | None) -> None:
        """No modo por passos, o relógio não passa dos `seconds` (antes do `start`: nem um passo a mais)."""
        if getattr(self.runner, "passos", False):
            self._fim = seconds

    def wait(self, seconds: float) -> None:
        """Espera até a simulação chegar aos `seconds` segundos (tempo virtual no modo por passos)."""
        self.limitar(seconds)
        if self.ambiente.alimentacao and not self.runner.running():
            time.sleep(seconds)  # a placa não arranca: não há relógio do QEMU
            return
        while self.tempo() < seconds - 1e-9 and self.runner.running():  # a mesma folga do `_fim` no ciclo
            time.sleep(0.02)


class _SemQemu:
    """O lugar do QemuRunner no Preparar: o QEMU não arranca e nada corre."""

    passos = entradas = adc = i2c = amc = can = em_reset = icount = False
    passo_s = None
    t_virtual = 0.0
    proc = None

    def __init__(self, familia: str):
        self.familia = familia
        self.tracker = GpioTracker()  # todos os GPIO como no reset: entradas soltas
        self.stderr_tail: list[str] = []

    def running(self) -> bool:
        return False

    def elapsed(self) -> float:
        return 0.0

    def stop(self) -> None:
        pass


class _SemFirmware(_SemQemu):
    """O lugar do QemuRunner numa placa sem MCU: o relógio do pcbsim anda sozinho e
    em cada passo só o circuito (e a energia, a tração, as entradas agendadas) anda."""

    passos = True
    passo_s = 0.01

    def __init__(self, familia: str = "", on_gpio: Callable | None = None):
        super().__init__(familia)
        self._a_correr = False
        self.t_virtual = 0.0
        self._n_passos = 0  # o tempo é passos × passo_s, sem somar 0,01 mil vezes (o erro acumula)
        if familia:  # MCU sem firmware: o nível de cada pino vem do painel (`forcar`)
            self.tracker = _TrackerBancada(_EstadoBancada(familia), on_gpio)

    def forcar(self, gpio: int, estado: str) -> None:
        """Põe um pino do MCU a "0", "1" ou "z" (solto), como o firmware faria."""
        st = self.tracker.state
        if not isinstance(st, _EstadoBancada):
            return
        antes = (st.is_output(gpio), st.level(gpio))
        st.niveis[gpio] = estado
        if (st.is_output(gpio), st.level(gpio)) != antes and self.tracker.on_change:
            self.tracker.on_change(st, gpio, st.level(gpio))

    def start(self) -> None:
        self._a_correr = True

    def running(self) -> bool:
        return self._a_correr

    def avancar(self) -> bool:
        self._n_passos += 1
        self.t_virtual = self._n_passos * (self.passo_s or 0.01)
        return True

    def elapsed(self) -> float:
        return self.t_virtual

    def stop(self) -> None:
        self._a_correr = False

    def _nada(self, *a, **k) -> bool:
        return False

    set_inputs = set_adc = set_i2c = set_can = hold_reset = reset = _nada


def _tipo_de_entrada(valor) -> tuple:
    """O que uma entrada muda, para juntar as seguidas (arrastar um cursor manda dezenas)."""
    if isinstance(valor, dict):
        return ("dict", tuple(sorted(valor)))
    if isinstance(valor, str):
        return ("str", valor.split("=", 1)[0] if "=" in valor else valor.split("#", 1)[0])
    if isinstance(valor, list):
        return ("lista",)
    return ("valor", type(valor).__name__)


class Preparacao(Simulacao):
    """A placa no separador Preparar: os periféricos e a energia como ficam no arranque,
    sem o QEMU nem o firmware.

    As entradas mudadas aqui (interruptores, carga da bateria, potenciómetros, sensores,
    tensões e falhas do sistema de tração, mensagens do nó CAN) ficam em `iniciais` e a
    janela passa-as à simulação antes de o firmware arrancar (`Simulacao.entrada` antes
    do `start`)."""

    def __post_init__(self):
        super().__post_init__()
        self.iniciais: list[tuple[str, object]] = []
        self._marcar_entradas()
        self._estatico()

    def _criar_runner(self, familia: str):
        return _SemQemu(familia)

    def start(self) -> None:
        raise RuntimeError("o Preparar não arranca o QEMU")

    def _marcar_entradas(self) -> None:
        # Antes de o QEMU arrancar não se sabe o que o firmware vê: sem os avisos
        # "o firmware não vê esta entrada" nos cartões.
        for m in self.models:
            if hasattr(m, "firmware"):
                m.firmware = True

    def _estatico(self) -> None:
        """Sistema de tração e energia no instante 0 (com todos os GPIO soltos)."""
        self._passo_tracao(0.0, aplicar=False)
        self._ligar_placa()
        self.passo_circuito()

    def entrada(self, ref: str, valor) -> bool:
        if not self._entrada(ref, valor):
            return False
        if self.iniciais and self.iniciais[-1][0] == ref and _tipo_de_entrada(self.iniciais[-1][1]) == _tipo_de_entrada(valor):
            self.iniciais[-1] = (ref, valor)
        else:
            self.iniciais.append((ref, valor))
        adc = next((m for m in self.models if isinstance(m, AdcIsoladoModel)), None)
        antes = dict(adc.tensoes) if adc is not None else None
        self._estatico()
        if adc is not None and adc.tensoes != antes:
            self._emit("periferico", adc.card())
        return True

    def _apos_reconfigurar(self) -> None:
        # Os modelos são novos: volta a pôr o estado de arranque escolhido antes.
        for ref, valor in self.iniciais:
            self._entrada(ref, valor)
        self._estatico()
