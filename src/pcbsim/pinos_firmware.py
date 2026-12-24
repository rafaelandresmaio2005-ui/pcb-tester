"""O que o firmware faz com cada GPIO, lido no código-fonte (sem compilar, sem IA).

Serve para a IA (pelo MCP) escrever um `.pcb_sim` que bate com o firmware: um pino
do conector que o firmware lê com `digitalRead` é uma entrada, não um sinal de
saída; um `analogRead` é um analógico. É uma leitura por padrões do código C/C++
(Arduino e ESP-IDF), não um compilador: o que não se consegue resolver (pinos num
array, contas com variáveis) fica em `nao_resolvidos`, para a IA ver no código.

    r = analisar(pasta_do_firmware, familia="esp32s3")
    r.por_gpio()   # {GPIO: [Uso, ...]}
    r.direcao(5)   # "saida" | "entrada" | "analogico" | "barramento" | "conflito" | None
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

EXTENSOES = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".ino"}
IGNORAR = {".pio", ".pcbsim", ".git", "build", ".vscode", "managed_components", "test"}
MAX_FICHEIROS = 400
MAX_BYTES = 512 * 1024

# Papel de cada uso -> direção do pino vista de fora.
SAIDAS = {"saida", "pwm"}
ENTRADAS = {"entrada", "interrupcao"}
BARRAMENTOS = {"i2c_sda", "i2c_scl", "uart_tx", "uart_rx", "can_tx", "can_rx", "spi_sck", "spi_miso", "spi_mosi", "spi_cs"}

# Canal do ADC1 -> GPIO.
_ADC1 = {
    "esp32": {0: 36, 1: 37, 2: 38, 3: 39, 4: 32, 5: 33, 6: 34, 7: 35},
    "esp32s3": {n: n + 1 for n in range(10)},
}


@dataclass
class Uso:
    gpio: int
    papel: str
    ficheiro: str
    linha: int
    texto: str

    def onde(self) -> str:
        return f"{self.ficheiro}:{self.linha}"


@dataclass
class Resultado:
    pasta: Path
    usos: list[Uso] = field(default_factory=list)
    nao_resolvidos: list[tuple[str, str, int]] = field(default_factory=list)  # (expressão, ficheiro, linha)
    ficheiros: int = 0

    def por_gpio(self) -> dict[int, list[Uso]]:
        out: dict[int, list[Uso]] = {}
        for u in self.usos:
            out.setdefault(u.gpio, []).append(u)
        return dict(sorted(out.items()))

    def direcao(self, gpio: int) -> str | None:
        papeis = {u.papel for u in self.usos if u.gpio == gpio}
        if not papeis:
            return None
        if papeis & BARRAMENTOS:
            return "barramento"
        if "analogico" in papeis and not papeis & SAIDAS:
            return "analogico"
        sai, ent = bool(papeis & SAIDAS), bool(papeis & ENTRADAS)
        modos = {u.papel for u in self.usos if u.gpio == gpio and u.texto.startswith(("pinMode", "gpio_set_direction", "gpio_config"))}
        if sai and ent and modos == {"saida"}:
            return "saida"  # digitalWrite(LED, !digitalRead(LED)): lê o nível da própria saída
        if sai and ent:
            return "conflito"
        return "saida" if sai else "entrada" if ent else None

    def texto(self) -> str:
        if not self.usos and not self.nao_resolvidos:
            return f"Não encontrei usos de GPIOs no código de {self.pasta} ({self.ficheiros} ficheiro(s) lido(s))."
        linhas = [f"Firmware em {self.pasta}: {self.ficheiros} ficheiro(s) lido(s)."]
        for g, us in self.por_gpio().items():
            d = self.direcao(g) or "?"
            vistos, partes = set(), []
            for u in us:
                if (u.papel, u.onde()) in vistos:
                    continue
                vistos.add((u.papel, u.onde()))
                partes.append(f"{u.papel} ({u.onde()}: {u.texto})")
            linhas.append(f"- GPIO{g} [{d}]: " + "; ".join(partes[:6]) + (f"; +{len(partes) - 6}" if len(partes) > 6 else ""))
        if self.nao_resolvidos:
            linhas.append("Não resolvidos (vê no código):")
            for expr, f, n in self.nao_resolvidos[:20]:
                linhas.append(f"- {expr} em {f}:{n}")
        return "\n".join(linhas)


# ---------------------------------------------------------------------------
# Leitura


def _sem_comentarios(texto: str) -> str:
    """Tira os comentários e o conteúdo das strings, mantendo as linhas."""
    def troca(m: re.Match) -> str:
        s = m.group(0)
        if s.startswith(("/", )):
            return re.sub(r"[^\n]", " ", s)
        return s[0] + re.sub(r"[^\n]", " ", s[1:-1]) + s[-1]

    return re.sub(r"//[^\n]*|/\*.*?\*/|\"(?:\\.|[^\"\\\n])*\"|'(?:\\.|[^'\\\n])*'", troca, texto, flags=re.S)


def _fontes(pasta: Path) -> list[Path]:
    out = []
    for p in sorted(pasta.rglob("*")):
        if len(out) >= MAX_FICHEIROS:
            break
        rel = p.relative_to(pasta).parts
        if any(x in IGNORAR or x.startswith(".") for x in rel[:-1]):
            continue
        if p.is_file() and p.suffix.lower() in EXTENSOES and p.stat().st_size <= MAX_BYTES:
            out.append(p)
    return out


_DEFINE = re.compile(r"^[ \t]*#[ \t]*define[ \t]+([A-Za-z_]\w*)[ \t]+([^\n]+)$", re.M)
_CONST = re.compile(
    r"\b(?:static\s+)?(?:constexpr|const)\s+(?:static\s+)?(?:unsigned\s+)?(?:int|uint8_t|int8_t|uint16_t|int16_t|uint32_t|"
    r"int32_t|byte|gpio_num_t|pin_size_t|auto|long|short|char|size_t)\s+([^;{}\[\]()]+?);"
)
_DECL = re.compile(r"^\s*([A-Za-z_]\w*)\s*=\s*(.+?)\s*$")
_ARRAY = re.compile(
    r"\b(?:static\s+)?(?:constexpr|const)?\s*(?:static\s+)?(?:unsigned\s+)?(?:int|uint8_t|int8_t|uint16_t|byte|gpio_num_t|pin_size_t)"
    r"\s+(?:const\s+)?([A-Za-z_]\w*)\s*\[\s*\w*\s*\]\s*=\s*\{([^{}]*)\}"
)
_ENUM_GPIO = re.compile(r"\b([A-Za-z_]\w*)\s*=\s*(GPIO_NUM_\d+|\d+)\s*[,}]")


def _arrays(textos: dict[str, str]) -> dict[str, list[str]]:
    """Tabelas de pinos (`const int RELES[] = {25, 26, 27};`)."""
    out: dict[str, list[str]] = {}
    for t in textos.values():
        for m in _ARRAY.finditer(t):
            out.setdefault(m.group(1), [x.strip() for x in m.group(2).split(",") if x.strip()])
    return out


def _simbolos_de(t: str) -> dict[str, str | None]:
    """Constantes de um ficheiro; None quando o mesmo nome tem dois valores (ex.: num #if de outra placa)."""
    sim: dict[str, str | None] = {}

    def por(nome: str, valor: str) -> None:
        valor = valor.strip()
        sim[nome] = valor if sim.get(nome, valor) == valor else None

    for m in _DEFINE.finditer(t):
        por(m.group(1), m.group(2))
    for m in _CONST.finditer(t):
        for parte in m.group(1).split(","):  # const int A = 4, B = 5;
            d = _DECL.match(parte)
            if d:
                por(d.group(1), d.group(2))
    firmes = set(sim)
    for m in _ENUM_GPIO.finditer(t):
        if m.group(1) not in firmes:
            por(m.group(1), m.group(2))
    return sim


def _simbolos(textos: dict[str, str]) -> dict[str, dict[str, str | None]]:
    """As constantes que cada ficheiro vê: as suas e, para as outras, as dos outros ficheiros. Um nome com
    valores diferentes em dois deles (um `static const` em cada .cpp) não se adivinha: fica None."""
    por_ficheiro = {nome: _simbolos_de(t) for nome, t in textos.items()}
    todos: dict[str, str | None] = {}
    for sim in por_ficheiro.values():
        for k, v in sim.items():
            todos[k] = v if todos.get(k, v) == v else None
    return {nome: {**todos, **sim} for nome, sim in por_ficheiro.items()}


_COND = re.compile(r"^[ \t]*#[ \t]*(if|ifdef|ifndef|elif|else|endif)\b(.*)$")
_ALVO = re.compile(r"(!?)\s*(?:defined\s*\(?\s*)?\bCONFIG_IDF_TARGET_(ESP32\w*)\b\s*\)?")


def _alvo(cond: str, familia: str) -> bool | None:
    """Uma condição só com CONFIG_IDF_TARGET_...: se vale para este chip. None = não se sabe."""
    resto = _ALVO.sub("", cond)
    if not _ALVO.search(cond) or re.sub(r"[\s()|]", "", resto):
        return None
    return any((m.group(2).lower() == familia) != bool(m.group(1)) for m in _ALVO.finditer(cond))


def _so_deste_chip(texto: str, familia: str) -> str:
    """Apaga (mantendo as linhas) o que está em `#if CONFIG_IDF_TARGET_...` de outro chip."""
    pilha: list[list] = []  # por nível: [este ramo conta?, já houve um ramo certo?]
    out = []
    for linha in texto.split("\n"):
        m = _COND.match(linha)
        if m:
            op, cond = m.groups()
            if op in ("if", "ifdef", "ifndef"):
                v = _alvo(cond, familia)
                v = (not v) if op == "ifndef" and v is not None else v
                pilha.append([v is not False, v is True])
            elif op in ("elif", "else") and pilha:
                v = _alvo(cond, familia) if op == "elif" else None
                pilha[-1] = [not pilha[-1][1] and v is not False, pilha[-1][1] or v is True]
            elif op == "endif" and pilha:
                pilha.pop()
            out.append("")
            continue
        out.append(linha if all(n[0] for n in pilha) else "")
    return "\n".join(out)


_CAST = re.compile(r"^\(\s*(?:gpio_num_t|int|uint8_t|uint32_t|pin_size_t|int8_t)\s*\)\s*")


def _numero(expr: str, sim: dict[str, str | None], prof: int = 0) -> int | None:
    e = expr.strip()
    while True:
        e2 = _CAST.sub("", e).strip()
        if e2.startswith("(") and e2.endswith(")") and _fecha_no_fim(e2):
            e2 = e2[1:-1].strip()
        e2 = re.sub(r"^static_cast<\s*\w+\s*>\((.*)\)$", r"\1", e2)
        if e2 == e:
            break
        e = e2
    if re.fullmatch(r"\d+[uUlL]*", e):
        return int(re.match(r"\d+", e).group(0))
    m = re.fullmatch(r"GPIO_NUM_(\d+)|GPIO(\d+)", e)
    if m:
        return int(next(x for x in m.groups() if x))
    if prof < 6 and re.fullmatch(r"[A-Za-z_]\w*", e) and sim.get(e) is not None:
        return _numero(sim[e], sim, prof + 1)
    return None


def _fecha_no_fim(e: str) -> bool:
    n = 0
    for i, c in enumerate(e):
        n += c == "("
        n -= c == ")"
        if n == 0 and i < len(e) - 1:
            return False
    return True


def _argumentos(texto: str, inicio: int) -> tuple[list[str], int]:
    """Argumentos de uma chamada a partir do '(' em `inicio`."""
    n, atual, args, i = 0, [], [], inicio
    while i < len(texto):
        c = texto[i]
        if c in "([{":
            n += 1
            if n > 1:
                atual.append(c)
        elif c in ")]}":
            n -= 1
            if n == 0:
                args.append("".join(atual).strip())
                return args, i
            atual.append(c)
        elif c == "," and n == 1:
            args.append("".join(atual).strip())
            atual = []
        else:
            atual.append(c)
        i += 1
    return args, i


# Chamada -> [(índice do argumento, papel)]; o papel pode depender de outro argumento.
_CHAMADAS: dict[str, list[tuple[int, str]]] = {
    "digitalWrite": [(0, "saida")],
    "digitalRead": [(0, "entrada")],
    "analogRead": [(0, "analogico")],
    "analogReadMilliVolts": [(0, "analogico")],
    "analogReadRaw": [(0, "analogico")],
    "analogWrite": [(0, "pwm")],
    "ledcAttachPin": [(0, "pwm")],
    "ledcAttach": [(0, "pwm")],
    "ledcAttachChannel": [(0, "pwm")],
    "tone": [(0, "pwm")],
    "attachInterrupt": [(0, "interrupcao")],
    "gpio_set_level": [(0, "saida")],
    "gpio_get_level": [(0, "entrada")],
    "gpio_isr_handler_add": [(0, "interrupcao")],
    "gpio_wakeup_enable": [(0, "entrada")],
    "TWAI_GENERAL_CONFIG_DEFAULT": [(0, "can_tx"), (1, "can_rx")],
    "TWAI_GENERAL_CONFIG_DEFAULT_V2": [(1, "can_tx"), (2, "can_rx")],
    "uart_set_pin": [(1, "uart_tx"), (2, "uart_rx")],
}
_CAMPOS = {
    "sda_io_num": "i2c_sda", "scl_io_num": "i2c_scl", "sda": "i2c_sda", "scl": "i2c_scl",
    "mosi_io_num": "spi_mosi", "miso_io_num": "spi_miso", "sclk_io_num": "spi_sck", "spics_io_num": "spi_cs",
    "tx_io": "can_tx", "rx_io": "can_rx", "gpio_num": "pwm",
}
_RE_CHAMADA = re.compile(r"\b(" + "|".join(sorted(_CHAMADAS, key=len, reverse=True)) + r"|pinMode|gpio_set_direction"
                         r"|(?:Wire\d?|i2c\w*)\.(?:begin|setPins)|(?:Serial\d|HWSerial\d?|\w*[Ss]erial\w*)\.begin|(?:SPI\d?|hspi|vspi|fspi|\w*spi\w*)\.begin)\s*\(")
_RE_CAMPO = re.compile(r"\.\s*(" + "|".join(_CAMPOS) + r")\s*=\s*([^,;}\n]+)")
_RE_MASCARA = re.compile(r"\bpin_bit_mask\s*=\s*([^;}]+)")
_RE_BIT = re.compile(r"(?:1U?L?L?U?\s*<<\s*|BIT(?:64)?\s*\(\s*)\(?\s*([A-Za-z_0-9]+)\s*\)?")
_RE_MODO = re.compile(r"\.\s*mode\s*=\s*(GPIO_MODE_\w+)")
_RE_ADC1 = re.compile(r"\b(?:adc1_get_raw|adc1_config_channel_atten|adc_oneshot_read|adc_oneshot_config_channel)\s*\([^;]*?\bADC1?_CHANNEL_(\d+)")


def _inicializador(t: str, pos: int) -> str | None:
    """O texto do `{ ... }` que contém `pos` (o inicializador da estrutura), ou None."""
    n, i = 0, pos
    while i > 0 and pos - i < 2000:
        i -= 1
        if t[i] == "}":
            n += 1
        elif t[i] == "{":
            if n == 0:
                break
            n -= 1
    else:
        return None
    if t[i] != "{":
        return None
    n, j = 0, i
    while j < len(t) and j - i < 4000:
        n += t[j] == "{"
        n -= t[j] == "}"
        if n == 0:
            return t[i:j + 1]
        j += 1
    return None


def _modo(m: str) -> str | None:
    m = m.upper()
    if "OUTPUT" in m:
        return "saida"
    if "INPUT" in m:
        return "entrada"
    return None


def analisar(pasta: str | Path, familia: str = "esp32") -> Resultado:
    pasta = Path(pasta).resolve()
    res = Resultado(pasta)
    if not pasta.is_dir():
        return res
    textos: dict[str, str] = {}
    for f in _fontes(pasta):
        try:
            textos[f.relative_to(pasta).as_posix()] = _so_deste_chip(_sem_comentarios(f.read_text(encoding="utf-8", errors="replace")), familia)
        except OSError:
            continue
    res.ficheiros = len(textos)
    simbolos = _simbolos(textos)
    tabelas = _arrays(textos)

    def linha_de(t: str, pos: int) -> int:
        return t.count("\n", 0, pos) + 1

    def juntar(expr: str, papel: str, nome: str, t: str, pos: int, chamada: str) -> None:
        n, sim = linha_de(t, pos), simbolos[nome]
        tab = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*\[[^\]]*\]\s*", expr)
        if tab and tab.group(1) in tabelas:
            gs = [_numero(x, sim) for x in tabelas[tab.group(1)]]
            if gs and all(g is not None for g in gs):
                for g in gs:
                    if g >= 0:
                        res.usos.append(Uso(g, papel, nome, n, chamada))
                return
        g = _numero(expr, sim)
        if g is None:
            e = expr.strip()
            if e and not re.fullmatch(r"-1|GPIO_NUM_NC|NULL|nullptr|UART_PIN_NO_CHANGE", e):
                res.nao_resolvidos.append((f"{chamada} → {e}", nome, n))
            return
        if g < 0:
            return
        res.usos.append(Uso(g, papel, nome, n, chamada))

    for nome, t in textos.items():
        for m in _RE_CHAMADA.finditer(t):
            func = m.group(1)
            args, fim = _argumentos(t, m.end() - 1)
            curto = re.sub(r"\s+", " ", t[m.start():fim + 1])[:80]
            base = func.split(".")[-1]
            if func == "pinMode" and len(args) >= 2:
                papel = _modo(args[1])
                if papel:
                    juntar(args[0], papel, nome, t, m.start(), curto)
            elif func == "gpio_set_direction" and len(args) >= 2:
                papel = _modo(args[1])
                if papel:
                    juntar(args[0], papel, nome, t, m.start(), curto)
            elif func == "attachInterrupt" and args:
                a0 = re.sub(r"^digitalPinToInterrupt\s*\((.*)\)$", r"\1", args[0])
                juntar(a0, "interrupcao", nome, t, m.start(), curto)
            elif func in _CHAMADAS:
                for i, papel in _CHAMADAS[func]:
                    if i < len(args):
                        juntar(args[i], papel, nome, t, m.start(), curto)
            elif "." in func and base in ("begin", "setPins"):
                obj = func.split(".")[0].lower()
                if obj.startswith("wire") or obj.startswith("i2c"):
                    for i, papel in ((0, "i2c_sda"), (1, "i2c_scl")):
                        if i < len(args) and args[i]:
                            juntar(args[i], papel, nome, t, m.start(), curto)
                elif "serial" in obj:
                    for i, papel in ((2, "uart_rx"), (3, "uart_tx")):
                        if i < len(args) and args[i]:
                            juntar(args[i], papel, nome, t, m.start(), curto)
                elif "spi" in obj:
                    for i, papel in ((0, "spi_sck"), (1, "spi_miso"), (2, "spi_mosi"), (3, "spi_cs")):
                        if i < len(args) and args[i]:
                            juntar(args[i], papel, nome, t, m.start(), curto)
        for m in _RE_CAMPO.finditer(t):
            juntar(m.group(2), _CAMPOS[m.group(1)], nome, t, m.start(), m.group(0).strip()[:80])
        for m in _RE_MASCARA.finditer(t):
            # gpio_config_t: o modo está no mesmo inicializador (umas linhas antes ou depois).
            janela = _inicializador(t, m.start())
            if janela is None:  # cfg.pin_bit_mask = ...; cfg.mode = ...; o modo mais perto
                perto = [(abs(x.start() - m.start()), x) for x in _RE_MODO.finditer(t, max(0, m.start() - 400), m.end() + 400)]
                modo = min(perto, key=lambda kv: kv[0])[1] if perto else None
            else:
                modo = _RE_MODO.search(janela)
            papel = _modo(modo.group(1)) if modo else None
            if not papel:
                continue
            for b in _RE_BIT.finditer(m.group(1)):
                juntar(b.group(1), papel, nome, t, m.start(), f"gpio_config ({modo.group(1)})")
        for m in _RE_ADC1.finditer(t):
            g = _ADC1.get(familia, _ADC1["esp32"]).get(int(m.group(1)))
            if g is not None:
                res.usos.append(Uso(g, "analogico", nome, linha_de(t, m.start()), f"ADC1_CHANNEL_{m.group(1)}"))
    return res
