"""Nomes das nets: massa, alimentação ou sinal.

O KiCad só dá o nome da net: é dele que se tira a tensão de uma alimentação (`+3V3`,
`VBAT`, `USB_VBUS`) e o que é massa (`GND`, `PGND`, `GND_TS`, `BAT-`). Uma alimentação com
uma palavra de controlo ou de medida (`3V3_EN`, `VBAT_SENSE`, `USB_CC1`) é um sinal: não
espera tensão de uma fonte e pode ir ter a um GPIO.

Os nomes das subfolhas (`/saidas/PGND`) contam pela última parte; as nets sem nome do
KiCad (`Net-(D1-A)`, `unconnected-(...)`) e as ilhas de cobre do pcbsim não dizem nada.
"""

from __future__ import annotations

import re
from functools import lru_cache

_SEM_NOME = re.compile(r"unconnected-|Net-\(|Ilha-|Sem-pad-")

# Palavras que fazem de "3V3_..." ou "VBAT_..." um sinal (sem os algarismos do fim: CC1, ADC2).
_SINAIS = frozenset(
    "EN ENA ENABLE PG PGOOD GOOD PWRGD OK SENSE SNS SEN FB DET DETECT MON MEAS ADC AIN DIV CTRL CTL CMD STAT STATUS "
    "FLT FAULT SEL ID CC DP DN DM DATA SDA SCL SCK MISO MOSI TX RX TXD RXD GATE DRV PWM RST RESET NRST SHDN OC OVP "
    "UVLO ALERT IRQ LOW TEMP NTC CHG CS SIG".split())
_GND = re.compile(r"[A-Z]{0,3}GND(?:A|D|S|P|PWR|REF|ISO|IO|PLL|RF|HV|LV)?\d*|[AD]?VSS(?:A|D|IO|Q|PLL)?\d*")
_BATERIA = r"(?:V?BATT?|BATTERY|BATERIA|V?LIPO)"
_BATERIA_NEG = re.compile(rf"{_BATERIA}\d*-|-{_BATERIA}\d*|B-")

_ANTES = r"(?:VDD|VCC|AVDD|DVDD|AVCC|VIN|VOUT|VSYS|SYS|USB|V|P|D|A)?"  # VCC3V3, P3V3
_DEPOIS = r"(?:A|D|P|S|M|F|IN|OUT|DC|IO|SB|USB|ISO|MCU|SW|AUX|EXT|INT|BAT|REG|RAW)?"  # 3V3A, 24VDC
_VOLTS = re.compile(rf"{_ANTES}(\d+)(?:V(\d*)|\.(\d+)V){_DEPOIS}")
# Palavras que podem vir antes da tensão: VDD_3V3, USB_5V, BAT_12V.
_PREFIXOS = frozenset(
    "V P D A VDD VCC AVDD DVDD AVCC PVDD VDDIO VIN VOUT VSYS VBUS USB PWR POWER DC SYS MCU ESP EXT ISO LV HV MAIN BAT "
    "BATT VBAT REG LDO BUCK AUX RAIL SUPPLY SUP".split())
_USB_ALIM = frozenset("USB VCC VDD PWR POWER VIN V IN BUS SUPPLY".split())
_ALIMENTACAO = re.compile(
    r"[A-Z]?V(?:CC|DD)(?:A|D|IO|INT|AUX|Q|P|PLL|RF|USB|SPI|SDIO|RTC|IN|OUT)?\d*|VIN\d*|VSYS\d*|VMOT\d*|VPWR\d*|VSUP(?:PLY)?\d*|VEE")


def nome(net: str | None) -> str:
    """O nome que alguém deu à net ('/saidas/PGND' -> 'PGND'); '' se não tem nenhum."""
    n = net or ""
    if _SEM_NOME.match(n):
        return ""
    n = n.rsplit("/", 1)[-1]
    return "" if _SEM_NOME.match(n) else n


def _palavras(n: str) -> list[str]:
    return [p for p in re.split(r"[^A-Z0-9.]+", n.upper()) if p]


def _tem_sinal(palavras: list[str]) -> bool:
    return any(p in _SINAIS or p.rstrip("0123456789") in _SINAIS for p in palavras)


def _volts(palavra: str) -> float | None:
    m = _VOLTS.fullmatch(palavra)
    return float(f"{m.group(1)}.{m.group(2) or m.group(3) or 0}") if m else None


@lru_cache(maxsize=8192)
def e_massa(net: str | None) -> bool:
    """GND e as variantes (PGND, GNDPWR, GND_TS, VSSA, 0V, Earth...) e o negativo da bateria (BAT-).

    Cada massa conta como 0 V, também as isoladas (as tensões do lado isolado são em relação
    à massa dele). O negativo de outra alimentação (TS-, VIN-) não: pode não ser a massa."""
    n = nome(net).upper()
    if not n:
        return False
    if n == "0" or _BATERIA_NEG.fullmatch(n):
        return True
    p = _palavras(n)
    if not p or _tem_sinal(p) or {"SW", "LOSS"} & set(p):  # GND_SW: massa comutada por um transístor
        return False
    if p[0] in ("0V", "EARTH", "MASSA") or any(_GND.fullmatch(x) for x in p):
        return True
    if p[-1] in ("RTN", "RET", "RETURN") and _volts(p[0]) is not None:  # 24V_RTN: o retorno dos 24 V
        return True
    return bool({"NEG", "N", "MINUS"} & set(p)) and any(re.fullmatch(_BATERIA + r"\d*", x) for x in p)


def _de_alimentacao(net: str | None, n: str, p: list[str]) -> bool:
    """Pode ser o nome de uma alimentação positiva: nem massa, nem sinal, nem negativa."""
    # LED_5V é o LED que mostra os 5 V; +5V_LED é a alimentação dos LEDs
    return bool(p) and not (n.startswith("-") or n.endswith("-") or e_massa(net) or _tem_sinal(p) or "LED" in p and not n.startswith("+"))


@lru_cache(maxsize=8192)
def escrita(net: str | None) -> float | None:
    """A tensão escrita no nome ('+3V3' -> 3.3, 'VBAT_12V' -> 12.0); None em 'VBAT' ou 'VBUS', que não a dizem."""
    n = nome(net).upper()
    p = _palavras(n)
    if not _de_alimentacao(net, n, p):
        return None
    v = _volts(p[0])
    return _volts(p[1]) if v is None and len(p) > 1 and p[0] in _PREFIXOS else v


@lru_cache(maxsize=8192)
def tensao(net: str | None) -> float | None:
    """'+3V3' -> 3.3, '/+12V_IN' -> 12.0, 'VBAT' -> 3.7 (nominal), 'USB_VBUS' -> 5.0; None se o
    nome não diz a tensão, se é um sinal (3V3_EN) ou se é negativa (-12V)."""
    n = nome(net).upper()
    p = _palavras(n)
    if not _de_alimentacao(net, n, p):
        return None
    if (v := escrita(net)) is not None:
        return v
    if any(re.fullmatch(_BATERIA + r"\d*", x) for x in p):
        return 3.7
    if any(re.fullmatch(r"(?:USB)?VBUS\d*|VUSB\d*", x) for x in p) or "USB" in p and set(p) <= _USB_ALIM:
        return 5.0
    return None


@lru_cache(maxsize=8192)
def e_alimentacao(net: str | None) -> bool:
    """O nome é de uma alimentação, mesmo sem dizer a tensão (VCC, VIN_BUCK, +VSW, -12V). A massa não conta."""
    if tensao(net) is not None:
        return True
    n = nome(net).upper()
    p = _palavras(n)
    if not n or e_massa(net) or _tem_sinal(p):
        return False
    if n[0] == "+" or n == "V+" or re.match(r"-\d+(?:\.\d+)?V", n):
        return True
    return not n.endswith("-") and "LED" not in p and any(_ALIMENTACAO.fullmatch(x) for x in p)
