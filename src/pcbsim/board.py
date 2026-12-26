"""Análise determinística da placa: encontra o MCU e os periféricos ligados.

Na fase 1 esta etapa passa a ser feita pela IA (via MCP), que produz o mesmo
ficheiro de ambiente. Aqui ficam as regras simples que bastam para a fase 0 e
que continuam a servir de base às verificações sem IA.
"""

from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field

from . import biblioteca as _biblioteca
from . import nomes
from .netlist import Component, Netlist
from .nomes import e_massa

# Nomes de pinos do ESP32 que não seguem o padrão IOn / GPIOn.
ESP32_SPECIAL = {
    "TXD0": 1, "TX": 1, "U0TXD": 1,
    "RXD0": 3, "RX": 3, "U0RXD": 3,
    "SENSOR_VP": 36, "SVP": 36, "SENSOR_VN": 39, "SVN": 39,
    # Como vêm escritos nas placas DevKit (o RX2 e o TX2 são os da UART2 por omissão no Arduino).
    "TX0": 1, "RX0": 3, "TX2": 17, "RX2": 16, "VP": 36, "VN": 39,
}
# No ESP32-S3 a UART0 está noutros pinos e o USB nativo usa o GPIO19/20.
ESP32S3_SPECIAL = {
    "TXD0": 43, "TX": 43, "U0TXD": 43,
    "RXD0": 44, "RX": 44, "U0RXD": 44, "TX0": 43, "RX0": 44,
    "USB_D-": 19, "USB_D+": 20,
}

# Pinos de cada família: só de entrada, de strapping e com ADC (ADC1 + ADC2).
FAMILIAS = {
    "esp32": {"so_entrada": (34, 35, 36, 37, 38, 39), "strapping": (0, 2, 5, 12, 15), "maquina": "esp32", "consola": (1, 3)},
    "esp32s3": {"so_entrada": (), "strapping": (0, 3, 45, 46), "maquina": "esp32s3", "consola": (43, 44)},
}
# STM32 (no Renode, `renode.py`): GPIO = porto·16 + pino (PA0 = 0, PB0 = 16, PC13 = 45).
# Nenhum pino é só de entrada; o arranque escolhe-se pelo BOOT0, que não é um GPIO.
for _f in ("stm32f0", "stm32f1", "stm32f4", "stm32f7", "stm32g0", "stm32h7", "stm32h745", "stm32l0", "stm32l1", "stm32l5"):
    FAMILIAS[_f] = {"so_entrada": (), "strapping": (), "maquina": "renode"}
# Série do MPN (STM32F407 -> F4) -> família do pcbsim. As outras séries (F2, F3, G4, L4,
# U5, WB...) e os de dois núcleos WL5x/MP1 ainda não correm firmware. O H745/H747/H755/H757
# (Cortex-M7 + Cortex-M4) é a família "stm32h745": dois ELF, um por núcleo (`renode.py`).
_SERIES_STM32 = {"F0": "stm32f0", "F1": "stm32f1", "F4": "stm32f4", "F7": "stm32f7", "G0": "stm32g0",
                 "H7": "stm32h7", "L0": "stm32l0", "L1": "stm32l1", "L5": "stm32l5"}
_STM32_RE = re.compile(r"STM32([A-Z]{1,2}\d)(\d{2,3})?")
_DOIS_NUCLEOS = re.compile(r"STM32(WL5|MP1)")
_H7_DOIS_NUCLEOS = re.compile(r"STM32H7[45][57]")


@dataclass
class Mcu:
    ref: str
    familia: str
    modelo: str
    gpio_por_pino: dict[str, int] = field(default_factory=dict)  # número do pino -> GPIO
    corre: bool = True  # o pcbsim corre o firmware desta família; senão, os pinos põem-se à mão no painel


@dataclass
class Periferico:
    tipo: str
    ref: str
    gpio: int
    ativo: str  # "alto" ou "baixo"
    net: str
    detalhes: dict = field(default_factory=dict)
    local: str = "placa"  # "placa" (componente da PCB) ou "externo" (ligado a um conector)
    conector: str = ""  # ex.: "J1.1" para periféricos externos


@dataclass
class Aviso:
    gravidade: str  # "erro" | "aviso" | "info"
    mensagem: str
    refs: list[str] = field(default_factory=list)
    tipo: str = ""  # "aberto" | "curto" | ... quando vem da verificação do cobre
    pontos: list[list[float]] = field(default_factory=list)  # onde está o problema na placa (mm)
    linhas: list[list[float]] = field(default_factory=list)  # ligações em falta [x1, y1, x2, y2]


@dataclass
class Ambiente:
    """Configuração do ambiente de simulação (o que a IA vai produzir na fase 1)."""

    mcu: Mcu | None
    perifericos: list[Periferico]
    avisos: list[Aviso]
    alimentacao: str = ""  # vazio = o MCU tem alimentação; senão, porque é que não arranca
    em_reset: str = ""  # a placa tem energia mas o chip fica sempre em reset (EN à massa): porquê
    origem: str = "esquemático"  # "esquemático" ou "cobre da PCB"
    pecas: dict[str, str] = field(default_factory=dict)  # ref -> ficha da biblioteca
    nao_reconhecidas: list[str] = field(default_factory=list)  # o que a IA terá de descrever
    energia: object = None  # energia.Energia: consumos, reguladores e baterias (preenchido em cli._build)
    termica: object = None  # termica.Termica: a ficha térmica de cada peça (cli._build)
    dc: object = None  # dc.PlacaDC: o circuito da placa inteira, para o multímetro e a térmica (cli._build)
    bib: object = None  # biblioteca.Biblioteca usada (a netlist SPICE da co-simulação; cli._build)
    pasta: object = None  # pasta do projeto (modelos SPICE relativos), ou None
    quedas: object = None  # quedas.Quedas: a resistência das pistas e o que ela faz à placa (cli._build; None sem PCB)
    rails: dict[str, float] = field(default_factory=dict)  # tensão de cada alimentação
    sem_fonte_ok: set[str] = field(default_factory=set)  # nets de fontes desligadas no .pcb_sim (ex.: USB por ligar)

    def to_dict(self) -> dict:
        return {
            "versao": 1,
            "origem": self.origem,
            "alimentacao": self.alimentacao,
            "em_reset": self.em_reset,
            "pecas": self.pecas,
            "nao_reconhecidas": self.nao_reconhecidas,
            "rails": self.rails,
            "mcu": asdict(self.mcu) if self.mcu else None,
            "perifericos": [asdict(p) for p in self.perifericos],
            "avisos": [asdict(a) for a in self.avisos],
        }


def esp32_gpio(pin_name: str, familia: str = "esp32") -> int | None:
    """'IO2' -> 2, 'GPIO13' -> 13, 'TXD0/IO1' -> 1, 'IO36 (VP)' -> 36, 'SENSOR_VP' -> 36 (no S3, 'TXD0' -> 43)."""
    especiais = ESP32S3_SPECIAL if familia == "esp32s3" else ESP32_SPECIAL
    for part in re.split(r"[/,]", pin_name.upper()):
        part = part.strip()
        m = re.fullmatch(r"(?:GPIO|IO|P)(\d{1,2})", part)
        if m:
            return int(m.group(1))
        if part in especiais:
            return especiais[part]
    # Com mais texto à volta ("IO1_TX", "TXD0(IO1)", "GPIO_4"); o RTC_GPIO17 é outra numeração.
    m = re.search(r"(?<![A-Z0-9])(?<!RTC_)(?:GPIO|IO)[_ ]?(\d{1,2})(?!\d)", pin_name.upper())
    return int(m.group(1)) if m else None


def _gpios_do_esp32(comp: Component, familia: str) -> dict[str, int]:
    """Número do pino -> GPIO, pelos nomes dos pinos do símbolo."""
    out = {num: g for num, pin in comp.pins.items() if (g := esp32_gpio(pin.name, familia)) is not None}
    # DevKit V1 (DOIT) e iguais: a placa diz D2, D4... D35, com o número do GPIO. Noutras (D1 mini,
    # Nano ESP32, FireBeetle) os D0 a D13 são os do Arduino e não os GPIO: só se sabe que são os do
    # chip quando há números acima dos do Arduino (D25 a D35).
    ds = {num: int(m.group(1)) for num, pin in comp.pins.items() if (m := re.fullmatch(r"D(\d{1,2})", pin.name.strip().upper()))}
    if familia == "esp32" and any(g >= 25 for g in ds.values()) and all(g <= 39 for g in ds.values()):
        out = {**ds, **out}
    return out


def stm32_gpio(pin_name: str) -> int | None:
    """'PA5' -> 5, 'PC13' -> 45, 'PB12/SPI2_NSS' e 'PB12(SPI2_NSS)' -> 28 (porto·16 + pino)."""
    m = re.search(r"(?<![A-Z0-9])P([A-K])(\d{1,2})(?!\d)", pin_name.upper())
    return "ABCDEFGHIJK".index(m.group(1)) * 16 + int(m.group(2)) if m and int(m.group(2)) < 16 else None


def nome_gpio(familia: str | None, g: int) -> str:
    """Como se chama o pino: 'GPIO2' no ESP32, 'PC13' no STM32."""
    if familia and familia.startswith("stm32") and g >= 0:
        return f"P{'ABCDEFGHIJK'[g // 16]}{g % 16}"
    return f"GPIO{g}"


def nome_familia(familia: str | None) -> str:
    if familia == "esp32s3":
        return "ESP32-S3"
    if familia == "stm32h745":
        return "STM32H745/H747"
    if familia and familia.startswith("stm32"):
        return familia.upper()
    if m := re.fullmatch(r"esp32([a-z]\d)", familia or ""):
        return f"ESP32-{m[1].upper()}"
    return "ESP32"


def _stm32(comp: Component) -> str | None:
    """Família do STM32 da peça (ou None se não for um STM32 que o pcbsim corra)."""
    text = f"{comp.lib_id} {comp.value}".upper().replace(" ", "")
    if _DOIS_NUCLEOS.search(text):
        return None
    if _H7_DOIS_NUCLEOS.search(text):
        return "stm32h745"
    m = _STM32_RE.search(text)
    return _SERIES_STM32.get(m.group(1)) if m else None


def find_mcu(nl: Netlist) -> Mcu | None:
    """O MCU da placa: ESP32 clássico, ESP32-S3 ou um STM32 de uma série suportada."""
    return next(iter(mcus(nl)), None)


def mcus(nl: Netlist) -> list[Mcu]:
    """Os MCU da placa que o pcbsim corre: primeiro os STM32, depois os ESP32, pela ordem da referência.

    Um conector chamado "ESP32_PROG" não é um. Uma peça com "ESP32" no nome mas sem nenhum pino que se
    reconheça como GPIO (uma antena, um módulo com outros nomes) só conta se não houver outra."""
    out: list[Mcu] = []
    pecas = [c for c in sorted(nl.components.values(), key=lambda c: _natural_ref(c.ref)) if not _biblioteca.e_conector(c)]
    for comp in pecas:
        fam = _stm32(comp)
        if fam is not None:
            gpios = {num: g for num, pin in comp.pins.items() if (g := stm32_gpio(pin.name)) is not None}
            out.append(Mcu(ref=comp.ref, familia=fam, modelo=comp.value or comp.lib_id, gpio_por_pino=gpios))
    for comp in pecas:
        text = f"{comp.lib_id} {comp.value}".upper()
        if "ESP32" not in text or re.search(r"ESP32-?(S2|C2|C3|C5|C6|H2|P4)", text) and not re.search(r"ESP32-?S3", text):
            continue
        familia = "esp32s3" if re.search(r"ESP32-?S3", text) else "esp32"
        out.append(Mcu(ref=comp.ref, familia=familia, modelo=comp.value or comp.lib_id, gpio_por_pino=_gpios_do_esp32(comp, familia)))
    com_gpio = [m for m in out if m.gpio_por_pino]
    if not out:
        return _sem_modelo(pecas)
    return com_gpio or [m for m in out if len(nl.components[m.ref].pins) > 2][:1]


def _sem_modelo(pecas: list[Component]) -> list[Mcu]:
    """Os MCU cujo firmware o pcbsim não corre (STM32G4, ESP32-C3...) mas de que se sabem os pinos."""
    out = []
    for comp in pecas:
        texto = f"{comp.value} {comp.lib_id}".upper().replace(" ", "")
        if m := re.search(r"ESP32-?(S2|C2|C3|C5|C6|H2|P4)", texto):
            familia = f"esp32{m[1].lower()}"
            gpios = _gpios_do_esp32(comp, familia)
        elif m := re.search(r"STM32([A-Z]{1,2}\d)", texto):
            familia = f"stm32{m[1].lower()}"
            gpios = {num: g for num, pin in comp.pins.items() if (g := stm32_gpio(pin.name)) is not None}
        else:
            continue
        if gpios:
            out.append(Mcu(comp.ref, familia, comp.value or comp.lib_id, gpios, corre=False))
    return out


def _avisos_mcu(nl: Netlist, mcu: Mcu, outros: list[Mcu]) -> list[Aviso]:
    out = []
    if not mcu.corre:
        out.append(Aviso("aviso", f"O pcbsim não corre o firmware do {mcu.ref} ({mcu.modelo}): os pinos dele põem-se à mão no painel "
                         "(0, 1 ou solto) e o resto da placa simula-se. Corre o do ESP32 clássico, do ESP32-S3 e dos STM32 "
                         "F0, F1, F4, F7, G0, H7, L0, L1 e L5.", [mcu.ref]))
    if not mcu.gpio_por_pino:
        nomes = [p.name or f"(pino {p.number} sem nome)" for p in nl.components[mcu.ref].pins.values()]
        como = "PA5" if mcu.familia.startswith("stm32") else "IO4 ou GPIO4"
        out.append(Aviso("erro", f"{mcu.ref} ({mcu.modelo}): não reconheço nenhum pino como GPIO, e nada na placa fica ligado ao firmware. "
                         f"Os pinos do símbolo chamam-se {', '.join(nomes[:6])}{'...' if len(nomes) > 6 else ''}; "
                         f"os GPIO têm de ter nomes como {como}.", [mcu.ref]))
    if outros:
        lista = ", ".join(f"{m.ref} ({m.modelo})" for m in outros)
        out.append(Aviso("aviso", f"A placa tem mais do que um microcontrolador: só {'o firmware do ' + mcu.ref + ' corre' if mcu.corre else 'os pinos do ' + mcu.ref + ' se põem à mão'}. "
                         f"Os pinos do {lista} ficam soltos.", [m.ref for m in outros]))
    return out


def _outro_mcu(nl: Netlist) -> tuple[str, str] | None:
    """Um MCU que o pcbsim ainda não simula: ESP32 de outra família (S2, C3...) ou um STM32
    de outra série ou com dois núcleos."""
    for comp in sorted(nl.components.values(), key=lambda c: c.ref):
        if _biblioteca.e_conector(comp):
            continue
        texto = f"{comp.value} {comp.lib_id}".upper()  # o valor é o modelo exato; o símbolo serve a vários
        m = re.search(r"ESP32-?(S2|C2|C3|C5|C6|H2|P4)", texto)
        if m:
            return comp.ref, f"ESP32-{m.group(1)}"
        m = re.search(r"STM32[A-Z0-9]+", texto)
        if m:
            dois = " (dois núcleos: ainda não)" if _DOIS_NUCLEOS.search(texto.replace(" ", "")) else ""
            return comp.ref, m.group(0) + dois
    return None


# A análise em curso neste fio (o Início e o projeto aberto analisam placas ao mesmo tempo): a
# biblioteca (a do projeto, se houver) e a tensão das nets sem nome, dada pelos pinos dos conectores.
_analise = threading.local()


def _bib() -> _biblioteca.Biblioteca:
    return getattr(_analise, "bib", None) or _biblioteca.default()


@contextmanager
def com_biblioteca(bib: _biblioteca.Biblioteca | None, tensoes: dict[str, float] | None = None):
    """Neste fio, as peças identificam-se com `bib` e as nets de `tensoes` são alimentações."""
    antes = getattr(_analise, "bib", None), getattr(_analise, "tensoes", None)
    _analise.bib, _analise.tensoes = bib, tensoes
    try:
        yield
    finally:
        _analise.bib, _analise.tensoes = antes


@contextmanager
def analise_de(nl: Netlist, bib: _biblioteca.Biblioteca | None):
    """`com_biblioteca` com as tensões que os conectores de `nl` dão às nets sem nome."""
    with com_biblioteca(bib):
        tensoes = _tensoes_pelos_pinos(nl)
        with com_biblioteca(bib, tensoes):
            tensoes = {**_tensoes_pela_jusante(nl), **tensoes}
    with com_biblioteca(bib, tensoes):
        yield


def _tipo(c: Component) -> str | None:
    """Tipo da peça segundo a biblioteca; None se não for reconhecida."""
    return _bib().tipo(c)


def _papel(c: Component, papel: str, unidade: int = 0):
    r = _bib().identificar(c)
    return r.pino(papel, unidade) if r else None


def _is_led(c: Component) -> bool:
    t = _tipo(c)
    if t is not None:
        return t == "led"
    return bool(re.search(r"LED", f"{c.lib_id} {c.value}", re.I)) and c.ref.upper().startswith(("D", "LED"))


def _is_resistor(c: Component) -> bool:
    t = _tipo(c)
    if t is not None:
        return t == "resistencia" and len(c.pins) == 2  # um shunt de quatro terminais é da solução DC
    return c.ref.upper().startswith("R") and len(c.pins) == 2 and not c.ref.upper().startswith("RL")


def _led_pins(c: Component):
    a = _papel(c, "anodo") or c.pin_by_name("A") or c.pins.get("2")
    k = _papel(c, "catodo") or c.pin_by_name("K") or c.pins.get("1")
    return a, k


def _opto_pins(c: Component) -> dict:
    """ânodo/cátodo do LED e coletor/emissor da saída de um optoacoplador."""
    return {k: _papel(c, k) or c.pins.get(n) for k, n in (("anodo", "1"), ("catodo", "2"), ("emissor", "3"), ("coletor", "4"))}


def _gpio_on_net(nl: Netlist, mcu: Mcu, net: str) -> int | None:
    for comp, pin in nl.members(net):
        if comp.ref == mcu.ref and pin.number in mcu.gpio_por_pino:
            return mcu.gpio_por_pino[pin.number]
    return None


def _trace_to_gpio(nl: Netlist, mcu: Mcu, net: str, exclude: str):
    """Procura um GPIO na net, diretamente ou através de uma resistência em série."""
    g = _gpio_on_net(nl, mcu, net)
    if g is not None:
        return g, net, None
    if _is_rail(net):  # massa e alimentação: um pull-up/pull-down não faz deste pino um sinal
        return None, None, None
    for comp, pin in nl.members(net):
        if comp.ref == exclude or not _is_resistor(comp):
            continue
        other = next(p for p in comp.pins.values() if p.number != pin.number)
        if other.net and other.net != net:
            g = _gpio_on_net(nl, mcu, other.net)
            if g is not None:
                return g, other.net, comp
    return None, None, None


def divisor(nl: Netlist, mcu: Mcu, net: str, exclude: str) -> tuple[float, str]:
    """Fração da tensão de `net` que chega ao GPIO: 1 se for a mesma net; R_baixo/(R_cima+R_baixo)
    num divisor (resistência em série até ao GPIO e resistências do GPIO à massa). Devolve
    (fração, texto)."""
    g, gnet, res = _trace_to_gpio(nl, mcu, net, exclude)
    if g is None or res is None:
        return 1.0, ""
    r_cima = _biblioteca.valor_de(res, "R") or 0.0
    g_baixo = 0.0
    nomes = []
    for comp, pin in nl.members(gnet):
        if comp.ref in (res.ref, mcu.ref) or not _is_resistor(comp):
            continue
        outro = next((p for p in comp.pins.values() if p.number != pin.number), None)
        r = _biblioteca.valor_de(comp, "R") or 0.0
        if outro is not None and e_massa(outro.net) and r > 0:
            g_baixo += 1 / r
            nomes.append(f"{comp.ref} ({comp.value})")
    if r_cima <= 0 or g_baixo == 0:
        return 1.0, ""
    r_baixo = 1 / g_baixo
    return r_baixo / (r_cima + r_baixo), f"{res.ref} ({res.value}) / {', '.join(nomes)}"


def _is_opto(c: Component) -> bool:
    t = _tipo(c)
    if t is not None:
        return t == "opto"
    return bool(re.search(r"PC817|EL817|LTV|TLP\d|opto|Isolator", f"{c.lib_id} {c.value}", re.I))


def _is_diode(c: Component) -> bool:
    t = _tipo(c)
    if len(c.pins) != 2:  # num par (BAT54S) os sinais não passam de um pino para outro
        return False
    return t == "diodo" if t is not None else c.ref.upper().startswith("D")


def _is_relay(c: Component) -> bool:
    t = _tipo(c)
    if t is not None:
        return t == "rele"
    return bool(re.search(r"relay|rel[eé]|SRD-|RAS-|G5LE|HK19", f"{c.lib_id} {c.value} {c.footprint}", re.I)) and c.ref.upper().startswith(
        ("K", "REL", "RL", "RY")
    )


_CONTACT = re.compile(r"^(COM|NO|NC)\d*$", re.I)


def _is_rail(net: str | None) -> bool:
    """Massa ou alimentação, pelo nome (`nomes.py`) ou pelo pino do conector (VBUS)."""
    return e_massa(net) or _supply_voltage(net) is not None or nomes.e_alimentacao(net)


def _pass_through(comp: Component, pin) -> list:
    """Pinos pelos quais um sinal passa em série: resistências, díodos e a entrada de um optoacoplador."""
    if _is_resistor(comp) or _is_diode(comp) or _is_led(comp):
        return [p for p in comp.pins.values() if p.number != pin.number]
    if _is_opto(comp):
        op = _opto_pins(comp)
        entrada = [op["anodo"], op["catodo"]]
        if any(p is not None and p.number == pin.number for p in entrada):
            return [p for p in entrada if p is not None and p.number != pin.number]
    return []


def _series_resistor(nl: Netlist, net: str, exclude: set[str], depth: int = 4):
    """Procura uma resistência no caminho em série a partir de `net` até uma alimentação."""
    if depth == 0 or not net or _is_rail(net):
        return None
    for comp, pin in nl.members(net):
        if comp.ref in exclude:
            continue
        if _is_resistor(comp):
            return comp
        for other in _pass_through(comp, pin):
            found = _series_resistor(nl, other.net, exclude | {comp.ref}, depth - 1)
            if found:
                return found
    return None


def _gpio_chain(nl: Netlist, mcu: Mcu, net: str, exclude: set[str], depth: int = 4):
    """GPIO alcançado a partir de `net` por elementos em série (R, LED, entrada de opto)."""
    if depth == 0 or not net or _is_rail(net):
        return None
    g = _gpio_on_net(nl, mcu, net)
    if g is not None:
        return g
    for comp, pin in nl.members(net):
        if comp.ref in exclude or comp.ref == mcu.ref:
            continue
        for other in _pass_through(comp, pin):
            g = _gpio_chain(nl, mcu, other.net, exclude | {comp.ref}, depth - 1)
            if g is not None:
                return g
    return None


def _control(nl: Netlist, mcu: Mcu, net: str, exclude: set[str], depth: int = 5):
    """Que GPIO controla esta net (base de transístor, etc.) e com que nível fica ativa.

    Devolve (gpio, "alto"|"baixo") ou (None, "").
    """
    if depth == 0 or not net or _is_rail(net):
        return None, ""
    g = _gpio_on_net(nl, mcu, net)
    if g is not None:
        return g, "alto"
    for comp, pin in nl.members(net):
        if comp.ref in exclude or comp.ref == mcu.ref:
            continue
        if _is_resistor(comp):
            other = next(p for p in comp.pins.values() if p.number != pin.number)
            g, lvl = _control(nl, mcu, other.net, exclude | {comp.ref}, depth - 1)
            if g is not None:
                return g, lvl
        elif _is_opto(comp) and any(p is not None and p.number == pin.number for p in (_opto_pins(comp)["emissor"], _opto_pins(comp)["coletor"])):
            # Saída do opto: conduz quando o LED de entrada acende.
            anode, cathode = _opto_pins(comp)["anodo"], _opto_pins(comp)["catodo"]
            if cathode is not None:
                g = _gpio_chain(nl, mcu, cathode.net, exclude | {comp.ref})
                if g is not None:
                    return g, "baixo"
            if anode is not None:
                g = _gpio_chain(nl, mcu, anode.net, exclude | {comp.ref})
                if g is not None:
                    return g, "alto"
    return None, ""


SUPPLY_SIDE, GROUND_SIDE = "alimentacao", "massa"


def _reaches(nl: Netlist, net: str, avoid: str, exclude: str, side: str, depth: int = 2) -> bool:
    """A net chega à alimentação (ou à massa) diretamente ou por uma resistência?"""
    def ok(n):
        return e_massa(n) if side == GROUND_SIDE else _is_rail(n) and not e_massa(n)
    if ok(net):
        return True
    if depth == 0 or not net or net.startswith("unconnected-"):
        return False
    for comp, pin in nl.members(net):
        if comp.ref == exclude or not _is_resistor(comp):
            continue
        other = next(p for p in comp.pins.values() if p.number != pin.number)
        if other.net and other.net != avoid and _reaches(nl, other.net, avoid, comp.ref, side, depth - 1):
            return True
    return False


def _switch_driving(nl: Netlist, net: str):
    """Transístor (NPN/MOSFET N) cujo coletor/dreno está em `net`; devolve a net da base/gate."""
    for comp, pin in nl.members(net):
        r = _bib().identificar(comp)
        if r is not None and r.tipo in ("npn", "nmos"):
            for u in r.unidades():
                col, base = (u.get("c"), u.get("b")) if r.tipo == "npn" else (u.get("d"), u.get("g"))
                if col is not None and col.number == pin.number and base is not None and base.net:
                    return comp, base.net
            continue
        if not comp.ref.upper().startswith(("Q", "T", "FET")):
            continue
        if pin.name.upper() in ("C", "D", "C1", "D1"):
            base = comp.pin_by_name("B") or comp.pin_by_name("G")
            if base is not None and base.net:
                return comp, base.net
    return None, None


CONTACTOS = ("com", "no", "nc", "com2", "no2", "nc2")


def _relays(nl: Netlist, mcu: Mcu, avisos: list[Aviso]) -> list[Periferico]:
    out: list[Periferico] = []
    for comp in sorted(nl.components.values(), key=lambda c: _natural_ref(c.ref)):
        if not _is_relay(comp):
            continue
        coil = [p for p in (_papel(comp, "bobina_a"), _papel(comp, "bobina_b")) if p is not None]
        contacts = {k.upper(): p.net for k in CONTACTOS if (p := _papel(comp, k)) is not None}
        if not coil:
            coil = [p for p in comp.pins.values() if not (_CONTACT.match(p.name) or _CONTACT.match(p.number))]
            contacts = {(p.name or p.number).upper(): p.net for p in comp.pins.values() if _CONTACT.match(p.name) or _CONTACT.match(p.number)}
        g, ativo, driver = None, "", None
        for cp in coil:
            if cp.net and not _is_rail(cp.net):
                driver, base = _switch_driving(nl, cp.net)
                if base:
                    g, ativo = _control(nl, mcu, base, {driver.ref})
                else:
                    g, ativo = _control(nl, mcu, cp.net, {comp.ref})
                if g is not None:
                    break
        det = {"modelo": comp.value, "contactos": contacts}
        if driver is not None:
            det["transistor"] = driver.ref
        if g is None:  # quem manda nele vê-se depois, com a solução DC da placa (`eletrico.py`)
            g, ativo = -1, "circuito"
        out.append(Periferico("rele", comp.ref, g, ativo, "", det))
        # O que está ligado aos contactos do relé é uma carga externa.
        for conn in sorted({c.ref for n in contacts.values() if n for c, _ in nl.members(n) if c.ref != comp.ref and _is_connector(c)}):
            c = nl.components[conn]
            mapa = {k: f"{conn}.{p.number}" for k, n in contacts.items() for p in c.pins.values() if p.net == n}
            out.append(
                Periferico(
                    "carga", conn, g, ativo, "",
                    {"rele": comp.ref, "nome": c.value, "terminais": mapa},
                    local="externo", conector=conn,
                )
            )
    return out


_EN_PINS = ("EN", "CHIP_PU", "CHIP_EN", "RST", "RESET")


def _en_net(nl: Netlist, mcu: Mcu) -> str | None:
    comp = nl.components.get(mcu.ref)
    if comp is None:
        return None
    for nome in _EN_PINS:
        p = comp.pin_by_name(nome)
        if p is not None and p.net:
            return p.net
    return None


def _do_circuito(comp: Component, tipo: str, ref: str, contactos: list, na_alimentacao: bool) -> Periferico:
    """Um botão ou interruptor que é só do circuito (não vai ter a um GPIO): fecha e abre na janela, e
    quem diz o que isso faz é a solução DC. Em série na alimentação começa ligado (`alimentacao.py`)."""
    from . import alimentacao

    pressao = alimentacao.de_pressao(comp, tipo)
    det: dict = {"nets": sorted({n for _, a, b, _ in contactos for n in (a, b)})}
    if na_alimentacao:
        det["premido"] = not pressao
    if alimentacao.e_jumper(comp, tipo):
        det["nome"] = "jumper"
    if len(contactos) > 1:  # comutador: ligado, o comum vai ao pino 1; desligado, ao 3
        det["posicoes"] = {k: [b for _, _, b, lig in contactos if lig is v] for k, v in (("ligado", True), ("desligado", False))}
    return Periferico("botao" if tipo == "botao" and (pressao or not na_alimentacao) else "interruptor", ref, -1, "circuito",
                      contactos[0][1], det)


def _interruptores_na_alimentacao(nl: Netlist, mcu: Mcu | None = None) -> set[str]:
    from . import alimentacao

    return {lig.ref for lig in alimentacao.ligacoes(nl, _bib(), mcu) if lig.tipo == "interruptor" and not lig.fixa}


def _buttons(nl: Netlist, mcu: Mcu, avisos: list[Aviso]) -> list[Periferico]:
    """Botões e interruptores da própria placa: entre um GPIO (ou o EN, que faz reset) e a massa ou a
    alimentação; os outros (em série na alimentação ou com um LED, teclados em matriz) são do circuito."""
    from . import alimentacao

    out: list[Periferico] = []
    na_alimentacao = _interruptores_na_alimentacao(nl, mcu)
    for comp in sorted(nl.components.values(), key=lambda c: _natural_ref(c.ref)):
        tipo = _tipo(comp)
        grupos = alimentacao.interruptores(comp, tipo)
        if not grupos and tipo in ("botao", "interruptor"):
            avisos.append(Aviso("aviso", f"{comp.ref}: {'botão' if tipo == 'botao' else tipo} sem duas ligações; não entra na simulação.",
                                [comp.ref], "sem duas ligações"))
        for ref, contactos in grupos.items():
            if ref in na_alimentacao:
                out.append(_do_circuito(comp, tipo, ref, contactos, True))
            elif tipo in ("botao", "interruptor"):
                p = _num_gpio(nl, mcu, comp, tipo, ref, contactos[0][1:3], avisos) if len(contactos) == 1 else None
                out.append(p or _do_circuito(comp, tipo, ref, contactos, False))
    return out


def _num_gpio(nl: Netlist, mcu: Mcu, comp: Component, tipo: str, ref: str, nets: tuple[str, str], avisos: list[Aviso]) -> Periferico | None:
    """O botão ou interruptor que puxa um GPIO (ou o EN) à massa ou à alimentação; None se não é esse o caso."""
    en = _en_net(nl, mcu)
    so_entrada = FAMILIAS.get(mcu.familia, {}).get("so_entrada", ())
    for lado, outro in (sorted(nets), sorted(nets)[::-1]):
        if e_massa(outro):
            ativo = "baixo"
        elif _is_rail(outro):
            ativo = "alto"
        else:
            continue
        if en and (lado == en or _series_resistor(nl, lado, {comp.ref}) is not None and en in _vizinhas(nl, lado, comp.ref)):
            return Periferico("reset", ref, -1, ativo, lado, {"nome": "reset (EN)"})
        g, gnet, res = _trace_to_gpio(nl, mcu, lado, comp.ref)
        if g is None:
            continue
        det: dict = {}
        if res is not None:
            det["resistencia"] = {"ref": res.ref, "valor": res.value}
        puxa, pull = (SUPPLY_SIDE, "pull-up") if ativo == "baixo" else (GROUND_SIDE, "pull-down")
        if _reaches(nl, gnet, outro, comp.ref, puxa):
            det["pull"] = "externo"
        elif g in so_entrada:
            det["pull"] = "nenhum"
            avisos.append(Aviso(
                "erro", f"{ref}: o GPIO{g} não tem resistência de {pull} na placa, nem {pull} interno (é só de entrada): "
                "com o contacto aberto o pino fica solto e o firmware lê ruído.", [comp.ref]))
        else:
            det["pull"] = "interno"
            avisos.append(Aviso(
                "info", f"{ref}: o GPIO{g} não tem resistência de {pull} na placa; o firmware tem de ligar o {pull} interno.", [comp.ref]))
        return Periferico(tipo, ref, g, ativo, gnet or lado, det)
    return None


def _vizinhas(nl: Netlist, net: str, exclude: str) -> set[str]:
    """Nets do outro lado das resistências ligadas a esta net."""
    out = set()
    for comp, pin in nl.members(net):
        if comp.ref != exclude and _is_resistor(comp):
            out |= {p.net for p in comp.pins.values() if p.net and p.net != net}
    return out


def _natural_ref(ref: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", ref)]


def analyse(nl: Netlist, bib: _biblioteca.Biblioteca | None = None, da_placa: set[str] | None = None) -> Ambiente:
    """`da_placa`: as nets que a placa alimenta segundo o esquemático (`alimentacao.geradas`), quando `nl`
    são as ligações do cobre: um conector com o 3V3 do regulador é uma saída mesmo com o cobre dele partido."""
    nl = _biblioteca.so_montadas(nl)
    with analise_de(nl, bib):
        return _analyse(nl, da_placa)


def _analyse(nl: Netlist, da_placa: set[str] | None = None) -> Ambiente:
    avisos: list[Aviso] = [Aviso("aviso", t) for t in nl.avisos]
    todos = mcus(nl)
    mcu = todos[0] if todos else None
    perifericos: list[Periferico] = []
    if mcu is not None:
        avisos += _avisos_mcu(nl, mcu, todos[1:])
    if mcu is None:
        outro = _outro_mcu(nl)
        if outro:
            ref, modelo = outro
            avisos.append(
                Aviso(
                    "erro",
                    f"{ref} é um {modelo}: o pcbsim corre firmware do ESP32 clássico, do ESP32-S3 e dos STM32 "
                    "F0, F1, F4, F7, G0, H7 (um núcleo), L0, L1 e L5. "
                    "O cobre e o circuito são verificados, mas o firmware não corre.",
                    [ref],
                )
            )
        perifericos = _circuito_sem_mcu(nl, avisos, da_placa)
        if not outro:
            avisos.append(
                Aviso(
                    "info",
                    "Placa sem microcontrolador: simula-se só o circuito (botões, interruptores, relés, LEDs e "
                    "alimentação), sem firmware." if perifericos else "Não encontrei nenhum ESP32 no esquemático.",
                )
            )
        return Ambiente(None, perifericos, avisos)

    for comp in sorted(nl.components.values(), key=lambda c: c.ref):
        if not _is_led(comp):
            continue
        a, k = _led_pins(comp)
        if not a or not k or not a.net or not k.net:
            avisos.append(Aviso("aviso", f"{comp.ref}: LED com pinos por ligar.", [comp.ref]))
            continue
        # GPIO no ânodo e cátodo à massa (diretamente ou pela resistência em série): acende com nível alto.
        g, gnet, res = _trace_to_gpio(nl, mcu, a.net, comp.ref)
        if g is not None and _reaches(nl, k.net, a.net, comp.ref, GROUND_SIDE):
            ativo = "alto"
        else:
            g, gnet, res = _trace_to_gpio(nl, mcu, k.net, comp.ref)
            ativo = "baixo" if g is not None else ""
        detalhes = {"cor": cor_do_led(comp)}
        if g is None:
            # LED comandado por um transístor (ex.: indicador de relé).
            driver, base = _switch_driving(nl, k.net)
            if base:
                g, ativo = _control(nl, mcu, base, {driver.ref})
                gnet = base
                if g is not None:
                    detalhes["transistor"] = driver.ref
                    res = _series_resistor(nl, a.net, {comp.ref, mcu.ref}) or None
                    if res is not None:
                        detalhes["resistencia"] = {"ref": res.ref, "valor": res.value}
                    perifericos.append(Periferico("led", comp.ref, g, ativo, gnet or "", detalhes))
                    continue
        if g is None:
            # LED de alimentação: ânodo na alimentação e cátodo à massa (com resistência pelo meio).
            if _reaches(nl, a.net, k.net, comp.ref, SUPPLY_SIDE) and _reaches(nl, k.net, a.net, comp.ref, GROUND_SIDE):
                res = _series_resistor(nl, k.net, {comp.ref}) or _series_resistor(nl, a.net, {comp.ref})
                if res is not None:
                    detalhes["resistencia"] = {"ref": res.ref, "valor": res.value}
                detalhes["funcao"] = "alimentação"
                perifericos.append(Periferico("led", comp.ref, -1, "sempre", a.net, detalhes))
                continue
            # Um P-MOSFET do lado da alimentação, um interruptor, dois GPIO...: quem manda nele vê-se
            # depois, com a solução DC da placa (`eletrico.py`).
            res = _series_resistor(nl, a.net, {comp.ref, mcu.ref}) or _series_resistor(nl, k.net, {comp.ref, mcu.ref})
            if res is not None:
                detalhes["resistencia"] = {"ref": res.ref, "valor": res.value}
            perifericos.append(Periferico("led", comp.ref, -1, "circuito", a.net, detalhes))
            continue
        if res is None:
            # A resistência pode estar do outro lado do LED (ou depois de um opto).
            other = k.net if ativo == "alto" else a.net
            res = _series_resistor(nl, other, {comp.ref, mcu.ref})
        if res is None:
            avisos.append(
                Aviso("erro", f"{comp.ref} está ligado ao GPIO{g} sem resistência em série.", [comp.ref, mcu.ref])
            )
        else:
            detalhes["resistencia"] = {"ref": res.ref, "valor": res.value}
        perifericos.append(Periferico("led", comp.ref, g, ativo, gnet or "", detalhes))

    perifericos += _relays(nl, mcu, avisos)
    perifericos += _buttons(nl, mcu, avisos)
    perifericos += _external_on_connectors(nl, mcu, avisos, da_placa)

    por_gpio: dict[int, list[str]] = {}
    for p in perifericos:
        if p.gpio >= 0 and p.local == "placa":
            por_gpio.setdefault(p.gpio, []).append(p.ref)
    fam = FAMILIAS.get(mcu.familia, FAMILIAS["esp32"])
    nome_fam = nome_familia(mcu.familia)
    for g, refs in sorted(por_gpio.items()):
        lista = ", ".join(refs)
        saidas = [p.ref for p in perifericos if p.gpio == g and p.local == "placa" and p.tipo in ("led", "rele")]
        if g in fam["so_entrada"] and saidas:
            avisos.append(Aviso("erro", f"{', '.join(saidas)} usa(m) o GPIO{g}, que no {nome_fam} só funciona como entrada.", saidas))
        if g in fam["strapping"]:
            avisos.append(
                Aviso(
                    "info",
                    f"GPIO{g} ({lista}) é um pino de strapping do {nome_fam}; confirma que este circuito não muda o modo de arranque.",
                    refs,
                )
            )
    return Ambiente(mcu, perifericos, avisos)


def _is_connector(c: Component) -> bool:
    t = _tipo(c)
    if t is not None:
        return t == "conector"
    return c.ref.upper().startswith(("J", "P", "CN", "X", "USB", "BAT", "CON")) and bool(
        re.search(r"conn|header|pinheader|terminal|jst|molex|usb|type-c|jack|bat_con", f"{c.lib_id} {c.footprint}", re.I)
    ) or bool(re.search(r"USB|TYPE-C|BAT_CON|PWR.?J", f"{c.lib_id} {c.value}", re.I))


def _low_side(nl: Netlist, mcu: Mcu, comp: Component, num: str, pin) -> Periferico | None:
    """Pino do conector puxado à massa por um transístor que um GPIO comanda (driver
    low-side de uma bobina fora da placa): uma saída, ativa quando o transístor conduz."""
    if _is_rail(pin.net):
        return None
    driver, base = _switch_driving(nl, pin.net)
    if not base:
        return None
    g, ativo = _control(nl, mcu, base, {driver.ref})
    if g is None:
        return None
    det = {"nome": pin.net.lstrip("/"), "driver": driver.ref, "saida": "low-side"}
    return Periferico("sinal", f"{comp.ref}.{num}", g, ativo, base, det, local="externo", conector=f"{comp.ref}.{num}")


def _high_side(nl: Netlist, comp: Component, num: str, pin) -> Periferico | None:
    """Pino do conector a que um P-MOSFET ou um PNP da placa dá a alimentação: uma saída, ligada quando o
    transístor conduz. O GPIO que o comanda vê-se depois, com a solução DC da placa (`eletrico.py`)."""
    if _is_rail(pin.net):
        return None
    for c, p in nl.members(pin.net):
        r = _bib().identificar(c)
        if r is None or r.tipo not in ("pmos", "pnp"):
            continue
        for u in r.unidades():
            sai, ent, base = (u.get(x) for x in (("d", "s", "g") if r.tipo == "pmos" else ("c", "e", "b")))
            if sai is not None and sai.number == p.number and ent is not None and base is not None and base.net and ent.net and not e_massa(ent.net):
                det = {"nome": pin.net.lstrip("/"), "driver": c.ref, "saida": "high-side"}
                return Periferico("sinal", f"{comp.ref}.{num}", -1, "circuito", base.net, det, local="externo", conector=f"{comp.ref}.{num}")
    return None


def _entrada_por_buffer(nl: Netlist, mcu: Mcu, comp: Component, num: str, pin) -> Periferico | None:
    """Pino do conector que chega a um GPIO por resistências (divisor) e um buffer
    lógico: uma entrada digital para o firmware (ex.: contacto auxiliar de um relé)."""
    if _is_rail(pin.net):
        return None
    vistas, fila = {pin.net}, [(pin.net, 0, None, False)]
    while fila:
        net, d, buf, inverte = fila.pop(0)
        g = _gpio_on_net(nl, mcu, net) if buf else None
        if g is not None:
            det = {"nome": pin.net.lstrip("/"), "buffer": buf}
            return Periferico("entrada", f"{comp.ref}.{num}", g, "baixo" if inverte else "alto", net, det, local="externo", conector=f"{comp.ref}.{num}")
        if d >= 3:
            continue
        for c, p in nl.members(net):
            if c.ref in (comp.ref, mcu.ref):
                continue
            seguintes = []
            if _is_resistor(c):
                seguintes = [(q.net, buf, inverte) for q in c.pins.values() if q.number != p.number]
            elif _tipo(c) == "buffer":
                ent, sai = _papel(c, "entrada"), _papel(c, "saida")
                if ent is not None and ent.number == p.number and sai is not None:
                    seguintes = [(sai.net, c.ref, inverte)]
            elif _tipo(c) == "logica":  # uma porta de uma entrada (74HC14, 74HC04, 74HC125)
                seguintes = [(sai.net, c.ref, inverte ^ troca) for ent, sai, troca in _portas_de_uma_entrada(c) if ent.number == p.number]
            for n2, b2, i2 in seguintes:
                if n2 and n2 not in vistas and not _is_rail(n2):
                    vistas.add(n2)
                    fila.append((n2, d + 1, b2, i2))
    return None


def _portas_de_uma_entrada(comp: Component) -> list[tuple]:
    """As portas lógicas de uma entrada da peça: (pino de entrada, pino de saída, inverte?)."""
    r = _bib().identificar(comp)
    if r is None:
        return []
    unidades, funcao = r.unidades(), r.peca.eletrico.get("funcao", "")
    funcoes = funcao if isinstance(funcao, list) else [funcao] * len(unidades)
    return [(u["a"], u["y"], f in ("not", "inversor")) for u, f in zip(unidades, funcoes)
            if f in ("buf", "buffer", "not", "inversor") and u.get("a") is not None and u.get("y") is not None and u["y"].net]


def _circuito_sem_mcu(nl: Netlist, avisos: list[Aviso], da_placa: set[str] | None = None) -> list[Periferico]:
    """Placa sem MCU que o pcbsim simule: as entradas e as saídas são do circuito.

    Botões e interruptores são interruptores do circuito (o utilizador carrega na
    janela); LEDs e relés mostram o que a solução DC da placa dá em cada passo
    (`ativo = "circuito"`); fontes e baterias nos conectores alimentam a placa.
    """
    from . import alimentacao

    out: list[Periferico] = []
    fontes = alimentacao.fontes(nl, _bib(), None, da_placa, avisos)
    na_alimentacao = _interruptores_na_alimentacao(nl)
    for comp in sorted(nl.components.values(), key=lambda c: _natural_ref(c.ref)):
        t = _tipo(comp)
        grupos = alimentacao.interruptores(comp, t)
        if t in ("botao", "interruptor") or set(grupos) & na_alimentacao:
            out += [_do_circuito(comp, t, ref, contactos, ref in na_alimentacao) for ref, contactos in grupos.items()]
            if not grupos:
                avisos.append(Aviso("aviso", f"{comp.ref}: {'botão' if t == 'botao' else t} sem duas ligações; não entra no circuito.", [comp.ref]))
        elif _is_led(comp):
            a, k = _led_pins(comp)
            if not a or not k or not a.net or not k.net:
                avisos.append(Aviso("aviso", f"{comp.ref}: LED com pinos por ligar.", [comp.ref]))
                continue
            det = {"cor": cor_do_led(comp)}
            res = _series_resistor(nl, a.net, {comp.ref}) or _series_resistor(nl, k.net, {comp.ref})
            if res is not None:
                det["resistencia"] = {"ref": res.ref, "valor": res.value}
            out.append(Periferico("led", comp.ref, -1, "circuito", a.net, det))
        elif _is_relay(comp):
            contactos = {k.upper(): p.net for k in CONTACTOS if (p := _papel(comp, k)) is not None}
            out.append(Periferico("rele", comp.ref, -1, "circuito", "", {"modelo": comp.value, "contactos": contactos}))
        out += fontes.get(comp.ref, [])
    return out


def _external_on_connectors(nl: Netlist, mcu: Mcu, avisos: list[Aviso], da_placa: set[str] | None = None) -> list[Periferico]:
    """Periféricos externos: pinos de conectores ligados a GPIO.

    O tipo do periférico vem do nome da net (na fase 1 é a IA que o decide e o
    utilizador confirma). Sem pista no nome, fica como sinal digital.
    """
    from . import alimentacao

    out: list[Periferico] = []
    consola = FAMILIAS.get(mcu.familia, {}).get("consola", ())
    por_net: dict[str, Periferico] = {}  # o mesmo sinal em vários pinos (ex.: SDC em dois conectores) é um só
    fontes = alimentacao.fontes(nl, _bib(), mcu, da_placa, avisos)
    for comp in sorted(nl.components.values(), key=lambda c: _natural_ref(c.ref)):
        out += fontes.get(comp.ref, [])  # também o USB de um DevKit, que não é um conector da placa
        if not _is_connector(comp):
            continue
        for num, pin in sorted(comp.pins.items(), key=lambda kv: _natural_ref(kv[0])):
            if not pin.net or re.fullmatch(r"D[+-]|D[PMN]|USB_?D[+-PMN]", (pin.name or "").upper()):
                continue  # linhas de dados do USB: não são um sinal para o painel
            if pin.net in por_net:
                por_net[pin.net].detalhes.setdefault("outros_pinos", []).append(f"{comp.ref}.{num}")
                continue
            g, gnet, res = _trace_to_gpio(nl, mcu, pin.net, comp.ref)
            if g is not None and g in consola:
                continue  # TX/RX da UART0: é a porta série da janela, não um sinal do painel
            if g is None:
                extra = _low_side(nl, mcu, comp, num, pin) or _entrada_por_buffer(nl, mcu, comp, num, pin) or _high_side(nl, comp, num, pin)
                if extra:
                    out.append(extra)
                    por_net[pin.net] = extra
                continue
            name = pin.net.lstrip("/")
            tipo = "led" if re.search(r"LED", name, re.I) else "sinal"
            det = {"nome": name}
            if tipo == "led":
                det["cor"] = _led_colour(name) if _led_colour(name) != "vermelho" else "verde"
            if res is not None:
                det["resistencia"] = {"ref": res.ref, "valor": res.value}
            p = Periferico(tipo, f"{comp.ref}.{num}", g, "alto", gnet or pin.net, det, local="externo", conector=f"{comp.ref}.{num}")
            out.append(p)
            por_net[pin.net] = p
    return out


def _supply_voltage(net: str | None) -> float | None:
    """Tensão nominal de uma alimentação pelo nome ('+3V3' -> 3.3, 'VBAT' -> 3.7; ver `nomes.tensao`)
    ou, numa net sem nome, pelo pino do conector (VBUS, bateria)."""
    v = (getattr(_analise, "tensoes", None) or {}).get(net)
    return v if v is not None else nomes.tensao(net)


def _tensoes_pelos_pinos(nl: Netlist) -> dict[str, float]:
    """Alimentações cujo nome não diz a tensão, dadas pelo conector: o VBUS de uma ficha USB (5 V), o
    positivo de um conector de bateria (3,7 V), antes do fusível ou do díodo (`Net-(D1-A)`), e a tensão
    escrita no valor («BATERIA 12V», «LiPo 2S»)."""
    out: dict[str, float] = {}
    for comp in nl.components.values():
        if not _is_connector(comp):
            continue
        ligados = [p for p in comp.pins.values() if p.net and not p.net.startswith("unconnected-")]
        if not any(nomes.tensao(p.net) for p in ligados):
            out.update({p.net: 5.0 for p in ligados if p.name.upper() == "VBUS" and not e_massa(p.net)})
        bateria = bool(re.search(r"BAT", comp.ref + comp.lib_id, re.I))
        v = _tensao_do_conector(comp)
        pode = {p.net for p in ligados if p.name not in ("-", "NEG", "N") and nomes.escrita(p.net) is None and p.net not in out
                and (bateria and p.net.startswith("Net-(") or nomes.e_alimentacao(p.net) and not nomes.nome(p.net).startswith("-"))}
        if v is not None and len(pode) == 1:
            out[pode.pop()] = v
        elif bateria:
            out.update({n: 3.7 for n in pode if nomes.tensao(n) is None})
    return out


def _tensoes_pela_jusante(nl: Netlist) -> dict[str, float]:
    """Entradas de alimentação só reconhecíveis pelo que vem a seguir: a net de um conector («LV_IN») que, por um
    fusível, um díodo ou um MOSFET em série, é a única a poder dar uma alimentação com tensão no nome («+12V»)."""
    from . import alimentacao

    ligs = alimentacao.ligacoes(nl, _bib(), find_mcu(nl))
    dadas = alimentacao.geradas(nl, _bib())
    nos_conectores = {p.net for c in nl.components.values() if _is_connector(c) for p in c.pins.values() if p.net and not e_massa(p.net)}
    out: dict[str, float] = {}
    for net in sorted(n for n in nos_conectores if not n.startswith("unconnected-") and not _is_rail(n) and n not in dadas):
        vistas, fila = {net}, [net]
        while fila:
            n = fila.pop()
            for lig in ligs:
                if lig.entrada == n and lig.tipo != "regulador" and lig.r < 1 and lig.saida not in vistas:
                    vistas.add(lig.saida)
                    fila.append(lig.saida)
        vs = {v for n in vistas if _is_rail(n) and (v := nomes.tensao(n))}
        if len(vs) == 1 and not vistas & dadas and not (vistas - {net}) & nos_conectores:
            out[net] = vs.pop()
    return out


def _tensao_do_conector(comp: Component) -> float | None:
    """A tensão que o valor de um conector ou de uma bateria diz: «BATERIA 12V» -> 12, «LiPo 2S» -> 7,4."""
    t = comp.value or ""
    vs = {float(x.replace(",", ".")) for x in re.findall(r"(?<![\w.,])(\d+(?:[.,]\d+)?)\s?V(?:DC)?(?!\w)", t, re.I)}
    if len(vs) == 1 and 1 <= (v := vs.pop()) <= 60:
        return v
    if not vs and re.search(r"BAT|LI-?PO|LI-?ION|18650|21700", f"{t} {comp.ref} {comp.lib_id}", re.I) and (m := re.search(r"(?<!\w)(\d)S(?!\w)", t, re.I)):
        return round(3.7 * int(m[1]), 1)
    return None


def cor_do_led(comp: Component) -> str:
    """A cor de um LED: pelo valor ou, se ele não a diz («LATCH», um MPN), pela descrição e pelo nome do símbolo."""
    return next((cor for t in (comp.value, comp.descricao, *_biblioteca.textos_valor(comp)[1:], comp.lib_id.rpartition(":")[2], comp.palavras)
                 if (cor := _cor(t or ""))), "vermelho")


def _led_colour(value: str) -> str:
    return _cor(value) or "vermelho"


def _cor(value: str) -> str:
    """A cor escrita num texto («Red 0805» -> vermelho); "" se não diz nenhuma."""
    v = value.lower()
    if re.search(r"infra|(?<![a-z])ir(?![a-z])", v):
        return "infravermelho"  # antes do "red" de "infrared"
    for key, col in [
        ("red", "vermelho"), ("verm", "vermelho"), ("green", "verde"), ("verde", "verde"),
        ("blue", "azul"), ("azul", "azul"), ("yellow", "amarelo"), ("amarel", "amarelo"),
        ("orange", "laranja"), ("white", "branco"), ("branc", "branco"),
    ]:
        if re.search(rf"{key}(?!uc|und|ist)", v):  # nem «reduced» nem «redundant»
            return col
    return ""
