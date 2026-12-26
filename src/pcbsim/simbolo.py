"""Peças sem ficha, reconhecidas pelo próprio símbolo do KiCad.

Quando nenhuma ficha da biblioteca serve, ainda se sabe muito de uma peça: os nomes, os tipos elétricos e as
unidades dos pinos, a descrição e as palavras-chave do símbolo, o número da peça. Chega para ver que é uma porta NAND
de duas entradas, um MOSFET N ou um LDO de 3,3 V, seja qual for a placa. Cada função `_...` da lista `FAMILIAS` é uma
família de peças: a primeira que servir devolve uma ficha feita na hora (`Peca`), que o resto do pcbsim usa como as
outras. Uma ficha da biblioteca ganha sempre a estas.

- O número da peça manda; a descrição só conta quando os pinos estão de acordo com ela.
- Os pinos ficam pelo número (`"#7"`, ver `biblioteca.resolve_pin`), tirados dos nomes, das unidades e dos tipos.
- Os números de cada família vêm de uma datasheet dela (a fonte está ao lado). O que não está escrito em lado nenhum
  (o Vgs(th) de um MOSFET, a queda de um regulador) fica com um valor usual e vai para `eletrico["suposto"]`: o
  `validar` diz que peça é e o que se supôs (`avisos`). Para o tirar, faz-se uma ficha com os valores da datasheet.

Não chama a IA nem a rede.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .biblioteca import ORIGEM_SIMBOLO, Peca, e_conector, textos_valor, valor_de, valor_si
from .netlist import Component

_NAO_E_PECA = re.compile(r"(J|P|CN|CON|H|TP|MH|FID|X|BT|MK|LOGO|SYM)\d", re.I)
_SAIDA = {"output", "open_collector", "open_emitter", "tri_state"}
_VCC = {"VCC", "VDD", "V+", "VS", "VCC+", "VDD+", "VS+", "+VS", "+VCC", "+VDD", "+V", "VSUPPLY", "VSUP", "VP", "VCCA", "AVDD", "AVCC", "VDDA"}
_GND = {"GND", "VSS", "V-", "VEE", "VCC-", "VSS-", "VS-", "-VS", "-VCC", "-V", "GNDA", "AGND", "DGND", "VSSA", "0V", "VN", "PGND", "AVSS"}
_SOLTO = {"NC", "N.C.", "N/C", "DNC", "NIC", "N.C"}


@dataclass(frozen=True)
class _P:
    """Um pino com o nome limpo: maiúsculas, sem espaços nem a barra de «ativo a 0» (que fica em `barra`)."""

    num: str
    nome: str
    barra: bool
    tipo: str
    unidade: int
    desenho: str

    @property
    def sai(self) -> bool:
        return self.tipo in _SAIDA


def _limpa(nome: str) -> tuple[str, bool]:
    n = nome.strip()
    barra = "~{" in n or bool(re.match(r"[/~!#]", n)) or bool(re.search(r"\w[#*]$", n))
    return re.sub(r"~?\{([^}]*)\}", r"\1", n).strip("~/#!* ").upper().replace(" ", "").replace("_", ""), barra


class _Vista:
    """O que se sabe de uma peça: os números dela, o que a descreve e os pinos."""

    def __init__(self, comp: Component):
        self.comp = comp
        simbolo = comp.lib_id.rpartition(":")[2]
        self.numeros = list(dict.fromkeys(t.strip() for t in (*textos_valor(comp), simbolo) if t and t.strip()))
        campos = [v for k, v in comp.fields.items() if re.match(r"desc", k, re.I)]
        self.texto = " ".join(dict.fromkeys(t for t in (comp.descricao, *campos, comp.palavras) if t))
        self.tudo = " | ".join((*self.numeros, self.texto, comp.lib_id))
        self.pinos = [_P(p.number, *_limpa(p.name), p.tipo, p.unidade, p.desenho) for p in comp.pins.values()]
        self.uteis = [p for p in self.pinos if p.tipo != "no_connect" and p.nome not in _SOLTO]

    def diz(self, padrao: str) -> bool:
        return bool(re.search(padrao, self.tudo, re.I))

    def com_nome(self, *nomes: str) -> list[_P]:
        return [p for n in nomes for p in self.uteis if p.nome == n]

    def alimentacao(self, massa: tuple[str, ...] = ()) -> tuple[list[_P], list[_P]]:
        """Os pinos de alimentação e de massa. `massa`: o nome a preferir (num LM311 há GND e V-)."""
        mais, menos = [p for p in self.uteis if p.nome in _VCC], [p for p in self.uteis if p.nome in _GND]
        return mais, self.com_nome(*massa) or menos


def _nums(*pinos: _P) -> list[str]:
    return [f"#{p.num}" for p in pinos]


def _ficha(fid: str, tipo: str, descricao: str, pinos: dict[str, list[str]], eletrico: dict, unidades: list | None = None,
           suposto: list[str] = ()) -> Peca:
    return Peca(f"simbolo-{fid}", tipo, descricao, 1, pinos=pinos, unidades=unidades or [], origem=ORIGEM_SIMBOLO,
                eletrico={**eletrico, **({"suposto": list(suposto)} if suposto else {})})


def _n(x: float, unidade: str = "") -> str:
    """0.0117 -> '12 mΩ', 3.0 -> '3 V'."""
    for escala, prefixo in ((1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p")):
        if abs(x) >= escala * 0.9995:
            return f"{float(f'{x / escala:.3g}'):g} {prefixo}{unidade}".replace(".", ",").strip()
    return f"{x:g} {unidade}".strip()


# --- lógica ----------------------------------------------------------------------------------------------------------

# Níveis em fração do VCC, resistência das saídas, atraso e corrente parada, a 25 °C. `vt`: limiar de uma entrada
# normal (o meio entre VIL e VIH); `st`: os dois de uma entrada Schmitt.
# HC: TI SCLS081J (SN74HC08), p. 4 a 6: VIH 0,7 e VIL 0,3 do VCC; VOL 0,17 V e VOH 4,3 V típ. a 4 mA com 4,5 V; tpd 10 ns
#   típ.; ICC 2 µA máx. Schmitt: Nexperia 74HC_HCT14 Rev. 10, p. 5: VT+ 2,38 V e VT- 1,40 V típ. a 4,5 V.
# HCT: TI SCLS063G (SN74HCT08), p. 4 e 5: VIH 2 V e VIL 0,8 V; tpd 13 ns típ. a 5,5 V. Schmitt: Nexperia, p. 5: 1,41 e 0,85 V.
# AHC: TI SCLS342O (SN74AHC1G02), p. 4 a 6: VOL <= 0,36 V e VOH >= 3,94 V a 8 mA com 4,5 V; tpd 3,6 ns típ. a 5 V; ICC 1 µA máx.
# LVC: TI SCES217AA (SN74LVC1G08), p. 5 a 7: VIH 2 V e VIL 0,8 V a 3,3 V; VOL <= 0,4 V e VOH >= 2,4 V a 16 mA com 3 V; tpd
#   3,6 ns máx. a 3,3 V; ICC 10 µA máx. Schmitt: TI SCES351Y (SN74LVC1G17), p. 6, o meio das gamas a 3 V.
# HCS: TI SCLS762B (SN74HCS7266), p. 5: todas as entradas Schmitt, VT+ 2,47 V e VT- 1,36 V típ. a 4,5 V; VOL 0,18 V a 4 mA;
#   tpd 6 ns típ.; ICC 0,1 µA típ.
# 4000: TI SCHS059C (CD4078B), p. 2: VIL 1,5 V e VIH 3,5 V a 5 V; 1 mA típ. a 0,4 V da massa ou do VDD (400 Ω); fig. 7: 150 ns
#   a 5 V com 50 pF.
# F: TI SDFS043A (SN74F30), p. 2 e 3: VIH 2 V e VIL 0,8 V; VOL 0,3 V a 20 mA e VOH 3,4 V típ. a 1 mA com 4,5 V; tpd 3,1 ns
#   típ.; ICC 2,2 mA típ.
_FAMILIA = {
    "HC": {"vt": 0.5, "st": (0.53, 0.31), "r": 46.0, "t": 10e-9, "iq": 2e-6, "vmax": 7.0},
    "HCT": {"vt": 0.28, "st": (0.31, 0.19), "r": 46.0, "t": 13e-9, "iq": 2e-6, "vmax": 7.0},
    "AHC": {"vt": 0.5, "st": (0.53, 0.31), "r": 45.0, "t": 3.6e-9, "iq": 1e-6, "vmax": 7.0},
    "AHCT": {"vt": 0.28, "st": (0.31, 0.19), "r": 45.0, "t": 3.6e-9, "iq": 1e-6, "vmax": 7.0},
    "LVC": {"vt": 0.42, "st": (0.567, 0.348), "r": 31.0, "t": 3.6e-9, "iq": 10e-6, "vmax": 6.5},
    "HCS": {"vt": 0.42, "st": (0.549, 0.302), "r": 45.0, "t": 6e-9, "iq": 0.1e-6, "vmax": 7.0},
    "4000": {"vt": 0.5, "st": (0.53, 0.31), "r": 400.0, "t": 150e-9, "iq": 0.01e-6, "vmax": 20.0},
    "F": {"vt": 0.28, "st": (0.31, 0.19), "r": 15.0, "t": 3.1e-9, "iq": 2.2e-3, "vmax": 7.0, "queda_alta": 1.1},
}
# As que não têm datasheet lida ficam com os valores da mais parecida, com um aviso. As de TTL são bipolares.
_PARECIDA = {"HCU": "HC", "VHC": "AHC", "VHCT": "AHCT", "VHCV": "AHC", "AHCV": "AHC", "LV": "AHC", "LVX": "AHC", "AC": "LVC", "ACT": "HCT",
             "ACQ": "LVC", "LVCE": "LVC", "LVCU": "LVC", "ALVC": "LVC", "LCX": "LVC", "AUC": "LVC", "AUP": "LVC", "AXC": "LVC",
             "LVT": "HCT", "LVTH": "HCT", "ABT": "HCT", "BCT": "HCT", "FCT": "HCT", "SZ": "LVC", "SP": "LVC", "UZ": "LVC",
             "": "F", "S": "F", "LS": "F", "ALS": "F", "AS": "F", "H": "F", "L": "F"}
_LETRAS = "|".join(sorted({*(k for k in _FAMILIA if k != "4000"), *_PARECIDA} - {""}, key=len, reverse=True))
# 74HC14D, SN74AHC1G02DBVR, 74LVC2G17, SN74F30N, 7430N. Sem as letras da família, só com um prefixo de fabricante
# de lógica (o AD7414 é um sensor de temperatura). Um número maior que cinco algarismos é outra coisa.
_N74 = re.compile(rf"(?<![0-9])(?:54|74)(?P<fam>{_LETRAS})(?:(?P<g>[1-9])[GT][TUX]?)?(?P<n>\d{{2,5}})(?!\d)", re.I)
_N74_TTL = re.compile(r"(?:^|[^A-Z0-9])(?:SN|DM|MC|HD|N|M)?(?:54|74)(?P<n>\d{2,4})(?!\d)", re.I)
# NC7S08, NC7SZ14, TC7SH08, NL17SZ32: portas soltas da onsemi e da Toshiba.
_N7S = re.compile(r"(?:[NT]C7|NL[123]7)(?:S|W)(?P<fam>Z|H|HU|HT|ZU|P)?(?P<n>\d{2,3})(?!\d)", re.I)
_N4000 = re.compile(r"(?:^|[^A-Z0-9])(?:CD|HEF|HCF|HCC|HFF|TC|MC1|NTE|BU|F)?(?P<n>4\d{3}|40106)(?!\d)", re.I)
_TC4S = re.compile(r"TC4S(?P<n>01|11|30|69|71|81|584)(?!\d)", re.I)

# Função de cada número; `oc`: saída em coletor aberto, `st`: entradas Schmitt, `z0`/`z1`: três estados, ativa a 0 ou a 1.
_PORTAS_74 = {
    "00": ("nand", ""), "01": ("nand", "oc"), "02": ("nor", ""), "03": ("nand", "oc"), "04": ("not", ""), "05": ("not", "oc"),
    "06": ("not", "oc"), "07": ("buf", "oc"), "08": ("and", ""), "09": ("and", "oc"), "10": ("nand", ""), "11": ("and", ""),
    "12": ("nand", "oc"), "13": ("nand", "st"), "14": ("not", "st"), "15": ("and", "oc"), "16": ("not", "oc"), "17": ("buf", "oc"),
    "20": ("nand", ""), "21": ("and", ""), "22": ("nand", "oc"), "27": ("nor", ""), "28": ("nor", ""), "30": ("nand", ""),
    "32": ("or", ""), "33": ("nor", "oc"), "34": ("buf", ""), "37": ("nand", ""), "38": ("nand", "oc"), "40": ("nand", ""),
    "86": ("xor", ""), "125": ("buf", "z0"), "126": ("buf", "z1"), "132": ("nand", "st"), "136": ("xor", "oc"), "266": ("xnor", "oc"),
    "332": ("or", ""), "386": ("xor", ""), "7266": ("xnor", ""),
}
_PORTAS_4000 = {
    "4001": ("nor", ""), "4002": ("nor", ""), "4011": ("nand", ""), "4012": ("nand", ""), "4023": ("nand", ""), "4025": ("nor", ""),
    "4030": ("xor", ""), "4049": ("not", ""), "4050": ("buf", ""), "4068": ("nand", ""), "4069": ("not", ""), "4070": ("xor", ""),
    "4071": ("or", ""), "4072": ("or", ""), "4073": ("and", ""), "4075": ("or", ""), "4077": ("xnor", ""), "4078": ("nor", ""),
    "4081": ("and", ""), "4082": ("and", ""), "4093": ("nand", "st"), "40106": ("not", "st"), "4584": ("not", "st"),
}
_NOMES_PORTA = {"nand": "NAND", "and": "AND", "nor": "NOR", "or": "OR", "xor": "XOR", "xnor": "XNOR", "not": "inversor", "buf": "buffer"}


@dataclass
class _Logico:
    """O que o número (ou a descrição) diz de um CI lógico."""

    numero: str  # "08", "7266", "4013"; "" se veio da descrição
    serie: str  # "74" ou "4000"
    familia: str  # "HC", "LVC"...; "" num 7408
    soltas: int = 0  # número de portas de um 74LVC2G08; 0 nos outros
    texto: str = ""


def _logico(v: _Vista) -> _Logico | None:
    """O primeiro número que se lê; se ele não diz a família («747266N»), a de outro número da mesma peça."""
    lidos = [x for t in v.numeros if (x := _um_logico([t])) is not None]
    return next((x for x in lidos if x.familia and x.numero == lidos[0].numero), lidos[0]) if lidos else None


def _um_logico(numeros: list[str]) -> _Logico | None:
    for t in numeros:
        if m := _N74.search(t):
            return _Logico(m["n"], "74", m["fam"].upper(), int(m["g"] or 0), m[0])
        if m := _N7S.search(t):
            return _Logico(m["n"], "74", {"Z": "LVC", "ZU": "LVC", "P": "AUP", "H": "VHC", "HU": "VHC", "HT": "VHCT"}.get((m["fam"] or "").upper(), "HC"), 1, m[0])
        if m := _N74_TTL.search(t):
            return _Logico(m["n"], "74", "", 0, m[0].strip())
        if m := _TC4S.search(t):
            return _Logico({"584": "4584"}.get(m["n"], "40" + m["n"]), "4000", "4000", 1, m[0])
        if m := _N4000.search(t):
            return _Logico(m["n"], "4000", "4000", 0, m[0].strip())
    return None


def _familia(l: _Logico) -> tuple[dict, list[str]]:
    """Os valores da família e o que deles é suposto."""
    if l.familia in _FAMILIA:
        return _FAMILIA[l.familia], []
    outra = _PARECIDA.get(l.familia, "HC")
    return _FAMILIA[outra], [f"níveis e atrasos da família 74{outra}"]


def _funcao_descrita(texto: str) -> tuple[str, str] | None:
    """A função de uma porta pela descrição, em inglês ou em português; None se não diz ou se diz mais do que uma."""
    t = re.sub(r"schmitt[- ]?trigger", "schmitt", texto, flags=re.I)
    regras = (("xnor", r"\bxnor\b|\bnxor\b|exclusive[- ]nor"), ("xor", r"\bxor\b|exclusive[- ]or|ou exclusiv"), ("nand", r"\bnand\b"),
              ("nor", r"\bnor\b"), ("and", r"\band\b(?=[^|]{0,12}(?:gate|port))|port\w+ and\b"), ("or", r"\bor\b(?=[^|]{0,12}(?:gate|port))|port\w+ or\b"),
              ("buf", r"non[- ]?inverting buffer|n[ãa]o inversor|\bbuffers?\b(?!\w)"), ("not", r"\binvert(?:er|ers|ing)\b|\binversor(?:es)?\b"))
    ha = []
    for funcao, padrao in regras:
        if re.search(padrao, t, re.I):
            ha.append(funcao)
            t = re.sub(padrao, " ", t, flags=re.I)
    if ha == ["buf", "not"] and re.search(r"invert\w+ buffer|inversor", texto, re.I):
        ha = ["not"]
    if len(ha) != 1:
        return None
    oc = re.search(r"open[- ]?(?:collector|drain)|(?:coletor|dreno) aberto", texto, re.I)
    return ha[0], "oc" if oc else "st" if re.search(r"schmitt", texto, re.I) else ""


def _grupos(sinais: list[_P]) -> list[list[_P]]:
    """Os pinos de cada porta: pelas unidades do símbolo, pelo algarismo do nome (1A, 1B, 1Y; A1, B1, Y1) ou, num
    símbolo de uma peça só e sem nomes, pelos pinos seguidos (1-2-3, 4-5-6), como em todas as de 14 pinos."""
    unidades = sorted({p.unidade for p in sinais})
    if len(unidades) > 1 and 0 not in unidades:
        return [[p for p in sinais if p.unidade == u] for u in unidades]
    grupos: dict[str, list[_P]] = {}
    for p in sinais:
        m = re.fullmatch(r"(\d*)([A-Z+-]+)(\d*)", p.nome)
        grupos.setdefault((m[1] + m[3]) if m else "", []).append(p)
    out = [grupos[k] for k in sorted(grupos)]
    saidas = sum(p.sai for p in sinais)
    if len(out) == 1 and saidas > 1 and len(sinais) % saidas == 0 and all(p.num.isdigit() for p in sinais) and not any(p.nome for p in sinais):
        n, ordem = len(sinais) // saidas, sorted(sinais, key=lambda p: int(p.num))
        seguidos = [ordem[i:i + n] for i in range(0, len(ordem), n)]
        if all(sum(p.sai for p in g) == 1 for g in seguidos):
            return seguidos
    return out


def _entradas_saidas(grupo: list[_P]) -> tuple[list[_P], list[_P]]:
    """Pelos tipos dos pinos ou, num símbolo que não os traz (tudo «passive» ou «bidirectional»), pelas letras."""
    sai, ent = [p for p in grupo if p.sai], [p for p in grupo if p.tipo == "input"]
    if not sai or len(sai) + len(ent) != len(grupo):
        letra = {p.num: re.sub(r"\d", "", p.nome) for p in grupo}
        sai = [p for p in grupo if letra[p.num] in ("Y", "Z", "X", "Q", "O", "OUT")]
        ent = [p for p in grupo if re.fullmatch(r"[A-H]|I|IN|IN[A-H]", letra[p.num])]
        if len(sai) + len(ent) != len(grupo):
            return [], []
    return sorted(ent, key=lambda p: (p.nome, p.num.zfill(3))), sai


def _portas(v: _Vista) -> Peca | None:
    """Portas lógicas: séries 74 (todas as famílias, também as de uma porta) e 4000, ou o que a descrição disser."""
    logico = _logico(v)
    funcao, suposto = None, []
    if logico is not None:
        funcao = _PORTAS_74.get(logico.numero) if logico.serie == "74" else _PORTAS_4000.get(logico.numero)
        if funcao is None and logico.numero in _PORTAS_4000:  # 74HC4078
            funcao = _PORTAS_4000[logico.numero]
        if logico.numero == "17" and logico.soltas:  # um 74LVC1G17 é um buffer Schmitt; o 7417, um de coletor aberto
            funcao = ("buf", "st")
        if funcao is None:
            return None
        valores, suposto = _familia(logico)
    else:
        funcao = _funcao_descrita(v.texto)
        if funcao is None or not re.search(r"gate|port[a]s?\b|inver|buffer|schmitt", v.texto, re.I):
            return None
        valores, suposto = _FAMILIA["HC"], ["níveis e atrasos da família 74HC"]
    nome, opcao = funcao
    mais, menos = v.alimentacao()
    if not mais or not menos:
        return None
    sinais = [p for p in v.uteis if p not in mais and p not in menos]
    unidades: list[dict[str, list[str]]] = []
    funcoes: list[str] = []
    n_entradas = set()
    for grupo in _grupos(sinais):
        oe = [p for p in grupo if opcao[:1] == "z" and re.fullmatch(r"\d?(N?OE|G|EN|E|CE)N?\d?", p.nome)]
        ent, sai = _entradas_saidas([p for p in grupo if p not in oe])
        if not ent or not sai:
            return None
        if len(sai) == 2 and logico is not None and logico.numero == "4078" and {p.num for p in sai} == {"1", "13"}:
            # CD4078B e 74HC4078: a saída NOR no pino 13 e a OR no 1 (TI SCHS059C, fig. 8).
            sai, quais = sorted(sai, key=lambda p: p.num != "13"), ["nor", "or"]
        elif len(sai) == 1:
            quais = [nome]
        else:
            return None
        if opcao[:1] == "z" and len(oe) != 1 or (len(ent) != 1) == (nome in ("not", "buf")) or len(ent) > 8:
            return None
        n_entradas.add(len(ent))
        for p, qual in zip(sai, quais):
            unidades.append({**{"abcdefgh"[i]: _nums(e) for i, e in enumerate(ent)}, "y": _nums(p), **({"oe": _nums(*oe)} if oe else {})})
            funcoes.append(qual)
            if p.tipo == "open_collector":
                opcao = opcao or "oc"
    if not unidades or len(n_entradas) != 1 or logico is not None and logico.soltas and len(unidades) > logico.soltas:
        return None
    schmitt = opcao == "st" or logico is not None and logico.familia == "HCS"
    e: dict = {"funcao": funcoes[0] if len(set(funcoes)) == 1 else funcoes, "r_saida_ohm": valores["r"], "t_atraso_s": valores["t"],
               "i_q_a": valores["iq"], "v_max_alim_v": valores["vmax"]}
    e.update({"schmitt": True, "vt_mais_frac": valores["st"][0], "vt_menos_frac": valores["st"][1]} if schmitt else {"vt_frac": valores["vt"]})
    if "queda_alta" in valores and opcao != "oc":
        e["queda_alta_v"] = valores["queda_alta"]
    if opcao == "oc":
        e["saida"] = "coletor_aberto"
    if opcao[:1] == "z":
        e["oe_ativo"] = "baixo" if opcao == "z0" else "alto"
    n = n_entradas.pop()
    descricao = (f"{len(unidades)} {'porta' if len(unidades) == 1 else 'portas'} " if n > 1 else f"{len(unidades)} x ") + _NOMES_PORTA[nome] \
        + (f" de {n} entradas" if n > 1 else "") + {"oc": ", coletor aberto", "st": ", Schmitt", "z0": ", três estados", "z1": ", três estados"}.get(opcao, "")
    return _ficha(nome, "logica", descricao, {"vcc": _nums(*mais), "gnd": _nums(*menos)}, e, unidades, suposto)


# Flip-flops D: nível dos pinos de set e reset. A tabela de funções: TI SCLS094F (SN74HC74), p. 11, e SCHS023E (CD4013B),
# tabela 1: copia D quando o relógio sobe; set e reset mandam sempre; os dois ativos põem as duas saídas a 1.
_FLIPFLOPS = {"74": "baixo", "4013": "alto", "79": "baixo", "80": "baixo", "174": "baixo", "175": "baixo", "273": "baixo", "40174": "baixo", "40175": "baixo"}
_FF = {"D": "d", "C": "relogio", "CLK": "relogio", "CP": "relogio", "CK": "relogio", "CLOCK": "relogio", ">": "relogio", "Q": "q", "QN": "nq", "NQ": "nq",
       "QB": "nq", "S": "set", "SET": "set", "PRE": "set", "PR": "set", "SD": "set", "PRESET": "set", "NS": "set", "R": "reset", "RESET": "reset",
       "RST": "reset", "CLR": "reset", "CL": "reset", "CD": "reset", "RD": "reset", "CLEAR": "reset", "MR": "reset", "NR": "reset"}


def _flipflop(v: _Vista) -> Peca | None:
    """Flip-flops D (74HC74, 74LVC1G74, CD4013, 74HC175...), pelos nomes dos pinos."""
    logico = _logico(v)
    if logico is not None and logico.numero not in _FLIPFLOPS or logico is None and not re.search(r"flip[- ]?flops?\W+(?:tipo )?D\b|D[- ]?(?:type)?[- ]?flip", v.texto, re.I):
        return None
    mais, menos = v.alimentacao()
    if not mais or not menos:
        return None
    sinais = [p for p in v.uteis if p not in mais and p not in menos]
    unidades = {p.unidade for p in sinais}
    pelas_unidades = len(unidades) > 1 and 0 not in unidades
    grupos: dict[str, dict[str, list[str]]] = {}
    barrados = set()
    for p in sinais:
        m = re.fullmatch(r"(\d*)(>|[A-Z]+)(\d*)", p.nome)
        papel = _FF.get(m[2]) if m else None
        if papel is None:
            return None
        if papel == "q" and p.barra:
            papel = "nq"
        if papel in ("set", "reset") and p.barra:
            barrados.add(papel)
        u = grupos.setdefault(str(p.unidade) if pelas_unidades else m[1] + m[3], {})
        if papel in u:
            return None
        u[papel] = _nums(p)
    comuns = grupos.pop("", {}) if len(grupos) > 1 else {}  # um relógio e um reset para todos, num 74HC175
    lista = [grupos[k] for k in sorted(grupos)]
    if not lista or any(not {"d", "relogio"} <= {*u, *comuns} or not {"q", "nq"} & {*u} for u in lista):
        return None
    valores, suposto = _familia(logico) if logico is not None else (_FAMILIA["HC"], ["níveis e atrasos da família 74HC"])
    ativo = _FLIPFLOPS[logico.numero] if logico is not None else "baixo" if barrados else "alto"
    if logico is not None and logico.numero == "80" and all("q" in u and "nq" not in u for u in lista):
        lista = [{**{k: x for k, x in u.items() if k != "q"}, "nq": u["q"]} for u in lista]  # o 1G80 só tem a saída negada
    # Atraso do relógio à saída: SN74HC74, p. 6: 20 ns típ. a 4,5 V, o dobro do de uma porta da família.
    e = {"vt_frac": valores["vt"], "r_saida_ohm": valores["r"], "t_atraso_s": 2 * valores["t"] if logico is None or logico.serie == "74" else valores["t"],
         "i_q_a": valores["iq"], "v_max_alim_v": valores["vmax"], "sr_ativo": ativo}
    return _ficha("flipflop-d", "flipflop", f"{len(lista)} flip-flop{'s' if len(lista) > 1 else ''} D", {"vcc": _nums(*mais), "gnd": _nums(*menos), **comuns}, e, lista, suposto)


# --- analógicos ------------------------------------------------------------------------------------------------------

def _com_sinal(nome: str) -> tuple[str, str] | None:
    """Entrada de um ampop ou comparador: '1IN+', 'IN1+', '+INA', 'INA+', '+' -> (unidade, sinal); None se não é uma."""
    n = re.sub(r"NON-?INV\w*(?:INPUT)?", "+", re.sub(r"(?<!NON-)(?<!NON)INV\w*(?:INPUT)?", "-", nome))
    if m := re.fullmatch(r"(\d?)V?IN(?:PUT)?([A-D1-4]?)([PN])", n):
        return m[1] + m[2], "+" if m[3] == "P" else "-"
    if n.count("+") + n.count("-") != 1 or n in _VCC or n in _GND:
        return None
    sinal = "+" if "+" in n else "-"
    resto = re.sub(r"V?IN(?:PUT)?", "", n.replace(sinal, ""))
    return (resto, sinal) if re.fullmatch(r"[A-D1-4]?", resto) else None


_COMPARADOR = re.compile(r"(?<![A-Z0-9])(?:LM[123](?:11|19|93|39|97)|LM29(?:01|03)|LMV(?:331|393|339|72\d\d)|TL331|TLV3[245]\d\d|TLV17\d\d|TLV70\d\d|MCP65\d\d|MAX9\d\d|TS(?:331|391|393|88\d))(?!\d)", re.I)
_AMPOP = re.compile(r"(?<![A-Z0-9])(?:LM(?:358|324|741|2904|2902)|LMV(?:321|324|358)|TL0[678][124]|NE5532|MCP6[0-2]\d\d?|OPA\d{3,4}|TLV(?:23|24|27|90)\d\d|TS(?:V|H|X)?9\d\d|AD8\d{3}|MC3307[24]|MC33174)(?!\d)", re.I)


def _amplificador(v: _Vista) -> Peca | None:
    """Ampops e comparadores, de uma ou mais unidades, pelas entradas + e -."""
    lib = v.comp.lib_id
    diz_comp = bool(re.match(r"Comparator:", lib, re.I)) or bool(re.search(r"\bcomparat(?:or|ors)\b|\bcomparador(?:es)?\b", v.texto, re.I)) \
        or any(_COMPARADOR.search(t) for t in v.numeros)
    diz_amp = bool(re.match(r"Amplifier_Operational:", lib, re.I)) or bool(re.search(r"\bop[- ]?amps?\b|operational ampl|ampops?\b|amplificador(?:es)? operaciona", v.texto, re.I)) \
        or any(_AMPOP.search(t) for t in v.numeros)
    if not (diz_comp or diz_amp) or re.search(r"instrumentation|current[- ]sense|shunt monitor|difference amp|isolat|instrumenta[çc][ãa]o", v.texto, re.I):
        return None
    comparador = diz_comp and not (diz_amp and re.match(r"Amplifier", lib, re.I))
    mais, menos = v.alimentacao(("GND",) if comparador else ())
    if not mais or not menos:
        return None
    sinais = [p for p in v.uteis if p not in mais and p.nome not in _GND]
    unidades = {p.unidade for p in sinais}
    pelas_unidades = len(unidades) > 1 and 0 not in unidades
    grupos: dict[str, dict[str, list[str]]] = {}
    abertas = False
    for p in sinais:
        entrada = _com_sinal(p.nome)
        saida = re.fullmatch(r"(\d?)(?:V?O(?:UT(?:PUT)?)?)?([A-D1-4]?)", p.nome) if entrada is None else None
        if entrada is not None:
            chave, papel = entrada[0], "mais" if entrada[1] == "+" else "menos"
        elif saida is not None and (p.nome or p.sai):
            chave, papel = saida[1] + saida[2], "saida"
            abertas |= p.tipo == "open_collector"
        elif re.fullmatch(r"BAL\w*|STRB?|STROBE|BALANCE|BAL/STRB|OFFSET\w*|NULL|N1|N2|SHDN|EN|CS|DIS|LE|REF|PAD|EP", p.nome):
            continue  # não entram no modelo
        else:
            return None
        u = grupos.setdefault(str(p.unidade) if pelas_unidades else chave, {})
        if papel in u:
            return None
        u[papel] = _nums(p)
    lista = [grupos[k] for k in sorted(grupos) if set(grupos[k]) == {"mais", "menos", "saida"}]
    if not lista or len(lista) != len(grupos):
        return None
    quantos = {1: "", 2: " duplo", 4: " quádruplo"}.get(len(lista), f" de {len(lista)} unidades")
    if comparador:
        aberto = abertas or v.diz(r"open[- ]?(?:collector|drain)|(?:coletor|dreno) aberto") or any(
            re.search(r"LM[123](?:11|93|39|97)|LM29(?:01|03)|LMV(?:331|393|339)|TL331|TS39\d", t, re.I) for t in v.numeros)
        pp = not aberto and v.diz(r"push[- ]?pull|totem|rail[- ]to[- ]rail out")
        # Resistência da saída a 0, corrente e tempo de resposta do LM393 (TI SLCS005AH, p. 8: 130 mV a 4 mA, 0,45 mA, 1,3 µs).
        suposto = ["resposta de 1,3 µs, saída de 33 Ω e consumo de 0,45 mA (os de um LM393)"]
        if not aberto and not pp:
            suposto.insert(0, "saída push-pull (o símbolo não diz se é de coletor aberto)")
        return _ficha("comparador", "comparador", f"Comparador{quantos}, {'coletor aberto' if aberto else 'push-pull'}", {"vcc": _nums(*mais), "gnd": _nums(*menos)},
                      {"saida": "coletor_aberto" if aberto else "push_pull", "r_on_ohm": 33.0, "t_resposta_s": 1.3e-6, "i_q_a": 0.45e-3}, lista, suposto)
    rail = v.diz(r"rail[- ]?to[- ]?rail|\bRRI?O\b")
    suposto = ["ganho × largura de banda de 1 MHz, 1 V/µs e saída de 50 Ω"] + ([] if rail else ["saída que chega às alimentações (rail-to-rail)"])
    return _ficha("ampop", "ampop", f"Amplificador operacional{quantos}", {"vcc": _nums(*mais), "vee": _nums(*menos)},
                  {"gbw_hz": 1e6, "slew_v_us": 1.0, "ganho_malha_aberta": 1e5, "r_saida_ohm": 50.0}, lista, suposto)


def _temporizador(v: _Vista) -> Peca | None:
    """O 555 e os compatíveis, pelos nomes dos pinos."""
    if not any(re.search(r"(?<!\d)7?555(?!\d)", t) for t in v.numeros) and not re.search(r"\b555\b", v.texto):
        return None
    mais, menos = v.alimentacao()
    papeis = {"disparo": v.com_nome("TR", "TRIG", "TRIGGER"), "limiar": v.com_nome("THR", "THRES", "THRESH", "THRESHOLD", "TH"),
              "saida": v.com_nome("Q", "OUT", "OUTPUT"), "reset": v.com_nome("R", "RESET", "RST"),
              "controlo": v.com_nome("CV", "CONT", "CTRL", "CONTROL", "CONTROLVOLTAGE"), "descarga": v.com_nome("DIS", "DISCH", "DISCHARGE", "DISC")}
    if not mais or not menos or any(len(papeis[x]) != 1 for x in ("disparo", "limiar", "saida")):
        return None
    return _ficha("555", "temporizador", "Temporizador 555", {"vcc": _nums(*mais), "gnd": _nums(*menos), **{k: _nums(*p) for k, p in papeis.items() if p}},
                  {"r_saida_ohm": 10.0, "r_descarga_ohm": 10.0}, suposto=["saída e descarga de 10 Ω"])


# --- transístores ----------------------------------------------------------------------------------------------------

_PEQUENO = re.compile(r"SOT-?(?:23|323|363|416|523|563|623|723|883)|SC-?(?:59|70|75|88|89)|TSOT|X2?-?DFN\d{4}(?!-8)|DFN1006|MICRO", re.I)


def _papeis_transistor(v: _Vista, nomes: dict[str, tuple[str, ...]]) -> tuple[list[dict[str, list[str]]], bool] | None:
    """As unidades de um transístor com os três papéis, e se vieram do desenho e não dos nomes dos pinos."""
    grupos: dict[str, dict[str, list[_P]]] = {}
    pelo_desenho = not any(p.nome for p in v.uteis)
    for p in v.uteis:
        nome = p.desenho if pelo_desenho else p.nome
        m = re.fullmatch(r"(\d?)([A-Z]+)(\d?)", nome)
        papel = next((k for k, ns in nomes.items() if m and m[2] in ns), None)
        if papel is None:
            return None
        grupos.setdefault(m[1] + m[3], {}).setdefault(papel, []).append(p)
    if len(grupos) > 2 or any(len(u) != 3 for u in grupos.values()):
        # S1, S2, S3 e D1..D4 de um só MOSFET num encapsulamento de oito pinos.
        juntos: dict[str, list[_P]] = {}
        for u in grupos.values():
            for k, ps in u.items():
                juntos.setdefault(k, []).extend(ps)
        portas = len(juntos.get(next(iter(nomes)), []))
        if len(juntos) != 3 or portas != 1:
            return None
        grupos = {"": juntos}
    return [{k: _nums(*sorted(ps, key=lambda p: p.num.zfill(3))) for k, ps in grupos[g].items()} for g in sorted(grupos)], pelo_desenho


def _pinos_ditos(u: dict[str, list[str]], nomes: dict[str, str]) -> str:
    """'1 porta, 2 fonte, 3 dreno'."""
    por_num = sorted((x.lstrip("#"), nomes[k]) for k, ns in u.items() for x in ns)
    return ", ".join(f"{n} {k}" for n, k in por_num)


def _mosfet(v: _Vista) -> Peca | None:
    """MOSFET N ou P, com os pinos G, D e S (também vários S ou D). O que a descrição do KiCad diz (corrente, Rds) conta."""
    tipo = "pmos" if v.diz(r"\bP-?(?:ch\b|chan|mos)|canal P\b|PMOS|MOSFET P\b") else "nmos" if v.diz(r"\bN-?(?:ch\b|chan|mos)|canal N\b|NMOS|MOSFET N\b") else None
    if v.diz(r"\bN[- /+&]*(?:and[- ]*)?P[- ]?ch|\bP[- /+&]*(?:and[- ]*)?N[- ]?ch|complementary|half[- ]bridge|driver|controller|switch(?!ing)\w* (?:IC|regulator)"):
        return None
    lados = {"g": ("G", "GATE"), "d": ("D", "DRAIN"), "s": ("S", "SOURCE")}
    achado = _papeis_transistor(v, lados) if tipo else None
    if achado is None and tipo and len(v.uteis) == 3 and {p.desenho for p in v.uteis} == {"<", "^", "v"}:
        # Sem nomes nem letras no desenho: a porta sai de lado; num canal N o dreno fica em cima, num canal P a fonte.
        por_lado = {p.desenho: p for p in v.uteis}
        cima, baixo = ("d", "s") if tipo == "nmos" else ("s", "d")
        achado = [{"g": _nums(por_lado["<"]), cima: _nums(por_lado["^"]), baixo: _nums(por_lado["v"])}], True
    if achado is None:
        return None
    unidades, pelo_desenho = achado
    m = re.search(r"(-?\d+(?:[.,]\d+)?)\s?(m?)A\s+(?:Id\b|continuous)", v.texto, re.I) or re.search(r"(-?\d+(?:[.,]\d+)?)\s?(m?)A\b", v.texto)
    i_d = abs(float(m[1].replace(",", "."))) * (1e-3 if m[2] else 1) if m else None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s?(m?)\s?(?:ohms?|Ω)(?:[^@|]{0,12}@\s*-?(\d+(?:[.,]\d+)?)\s?V)?", v.texto, re.I)
    rds = float(m[1].replace(",", ".")) * (1e-3 if m[2] else 1) if m else None
    v_on = float(m[3].replace(",", ".")) if m and m[3] else None
    logico = v.diz(r"logic[- ]level|n[ií]vel l[óo]gico") or bool(v_on and v_on <= 5) or v_on is None and not v.diz(r"n[ií]vel standard|standard level") \
        and bool(_PEQUENO.search(f"{v.comp.footprint} {v.texto}"))
    # Usuais: um MOSFET de nível lógico (IRLZ44N, Infineon Rev. 2.1, p. 2) tem 1 a 2 V; um standard (IRF9Z34, Vishay
    # 91092, p. 2), 2 a 4 V. O Rds em falta fica pela corrente: 1 V à corrente
    # máxima (nesses dois dá 21 e 56 mΩ; a datasheet diz 22 e 140 mΩ).
    vth, v_on = (1.5, v_on or 4.5) if logico else (3.0, v_on or 10.0)
    suposto = [f"Vgs(th) de {_n(vth, 'V')}"]
    if rds is None:
        rds = 1.0 / i_d if i_d else 0.5
        suposto.append(f"Rds(on) de {_n(rds, 'Ω')} com Vgs de {_n(v_on, 'V')}")
    if pelo_desenho:
        suposto.append(f"pinos pelo desenho do símbolo ({_pinos_ditos(unidades[0], {'g': 'porta', 'd': 'dreno', 's': 'fonte'})})")
    e = {"vgs_th_v": vth, "vgs_on_v": v_on, "rds_on_ohm": rds, **({"id_max_a": i_d} if i_d else {})}
    if tipo == "pmos":
        e.update(vgs_th_v=-vth, vgs_on_v=-v_on)
    dois = len(unidades) == 2
    return _ficha(tipo, tipo, f"{'Dois MOSFET' if dois else 'MOSFET'} {tipo[0].upper()}", {} if dois else unidades[0], e, unidades if dois else None, suposto)


def _bjt(v: _Vista) -> Peca | None:
    """NPN ou PNP com os pinos B, C e E."""
    npn, pnp = v.diz(r"\bNPN\b|_NPN|NPN_"), v.diz(r"\bPNP\b|_PNP|PNP_")
    if npn == pnp or v.diz(r"photo|opto|\bIGBT\b|pre-?bias|digital transistor|resistor-equipped"):
        return None
    tipo = "npn" if npn else "pnp"
    achado = _papeis_transistor(v, {"b": ("B", "BASE"), "c": ("C", "COL", "COLLECTOR"), "e": ("E", "EMITTER", "EMIT")})
    if achado is None and npn and len(v.uteis) == 3 and {p.desenho for p in v.uteis} == {"<", "^", "v"}:
        por_lado = {p.desenho: p for p in v.uteis}  # a base sai de lado, o coletor por cima
        achado = [{"b": _nums(por_lado["<"]), "c": _nums(por_lado["^"]), "e": _nums(por_lado["v"])}], True
    if achado is None:
        return None
    unidades, pelo_desenho = achado
    darlington = v.diz(r"darlington")
    m = re.search(r"(?:hfe|beta|gain)\D{0,4}(\d{2,5})", v.texto, re.I)
    hfe = float(m[1]) if m else 1000.0 if darlington else 100.0
    suposto = [] if m else [f"ganho (hFE) de {_n(hfe)}"]
    if pelo_desenho:
        suposto.append(f"pinos pelo desenho do símbolo ({_pinos_ditos(unidades[0], {'b': 'base', 'c': 'coletor', 'e': 'emissor'})})")
    m = re.search(r"(-?\d+(?:[.,]\d+)?)\s?(m?)A\b", v.texto)
    e = {"hfe_min": hfe / 2, "hfe": hfe, "vbe_v": 1.3 if darlington else 0.7, "vce_sat_v": 0.9 if darlington else 0.3}
    if m:
        e["ic_max_a"] = abs(float(m[1].replace(",", "."))) * (1e-3 if m[2] else 1)
    dois = len(unidades) == 2
    return _ficha(tipo, tipo, f"{'Dois' if dois else 'Transístor'} {tipo.upper()}", {} if dois else unidades[0], e, unidades if dois else None, suposto)


# --- alimentação -----------------------------------------------------------------------------------------------------

def _tensao_escrita(v: _Vista) -> float | None:
    """A tensão de saída de um regulador ou referência: «3.3V fixed output», AP2127K-3.3, HT7533, MCP1700-3302E, L78L12."""
    t = v.texto.replace(",", ".")
    for padrao in (r"(\d+(?:\.\d+)?)\s?V\s+(?:fixed|output|sa[ií]da)", r"(?:fixed(?: positive)? output|output(?: voltage)?|sa[ií]da)(?: of| de)?:?\s+(\d+(?:\.\d+)?)\s?V(?!\s*(?:-|to|a)\s*\d)",
                   r"(\d+(?:\.\d+)?)\s?V\b(?=[^|]{0,30}(?:reference|refer[êe]ncia))"):
        if m := re.search(padrao, t, re.I):
            return float(m[1])
    for x in v.numeros:
        if m := re.search(r"78[LMST]?(05|06|08|09|10|12|15|18|24)(?!\d)", x, re.I):
            return float(m[1])
        if m := re.search(r"[-_ ](\d{1,2}[.V]\d{1,2})(?!\d)", x) or re.search(r"[-_](?:ADJ)?(\d)\.?(\d)(?:0{0,2})(?![\d.])", x):
            return float(m[1].upper().replace("V", ".")) if m.lastindex == 1 else float(f"{m[1]}.{m[2]}")
        if m := re.search(r"(?:HT7[1-9]|MCP1[678]\d\d[AT]*-|XC6\d{3}[A-Z]?|ME6\d{3}[A-Z]?|TLV7\d\d|TPS7\d\d|LP59\d\d-|RT90\d\d-?|SPX3819M?\d?-)(\d)(\d)(?:0?2E?)?(?!\d)", x, re.I):
            return float(f"{m[1]}.{m[2]}")
    return None


def _corrente_escrita(texto: str) -> float | None:
    m = re.search(r"(?<![\w.])(\d+(?:[.,]\d+)?)\s?(m?)A\b", texto)
    return float(m[1].replace(",", ".")) * (1e-3 if m[2] else 1) if m else None


def _regulador(v: _Vista) -> Peca | None:
    """Reguladores (LDO, 78xx, buck) e referências de tensão com entrada, saída e massa."""
    if not (re.match(r"Regulator_(?:Linear|Switching|Current):|Reference_Voltage:", v.comp.lib_id, re.I)
            or re.search(r"\bLDO\b|voltage regulator|linear regulator|low[- ]drop|step[- ]?down|\bbuck\b|voltage reference|regulador|refer[êe]ncia de tens", v.texto, re.I)):
        return None
    if v.diz(r"boost|step[- ]?up|sepic|flyback|invert|charge pump|negative|negativ|tracking|controller|charger|isolated|isolado|LED driver|gate driver|dual|triple|current (?:source|regulator)"):
        return None
    entrada = v.com_nome("VIN", "VI", "IN", "PVIN", "VCC", "VDD", "INPUT", "+VIN", "VIN+", "AVIN", "SUPPLY")
    saida = v.com_nome("VOUT", "VO", "OUT", "OUTPUT", "+VOUT", "VOUT+", "OUTF", "VREF", "REF")
    comutado = v.com_nome("SW", "LX", "PH", "SWITCH")
    massa, ajuste = v.com_nome("GND", "VSS", "PGND", "AGND", "0V", "GND/ADJ", "ADJ/GND", "EP", "EPAD", "PAD"), v.com_nome("ADJ", "FB", "VFB", "ADJUST", "SET")
    buck = bool(comutado) and not saida
    if not entrada or not (saida or comutado) or not (massa or ajuste):
        return None
    if buck and not v.diz(r"step[- ]?down|\bbuck\b|redutor|abaixador"):
        return None
    vout = None if ajuste and not v.diz(r"fixed|fixo") else _tensao_escrita(v)
    en = v.com_nome("EN", "CE", "ON", "ENABLE", "ON/OFF", "SHDN", "SHUTDOWN", "CNTRL", "STBY")
    e: dict = {}
    suposto = []
    if vout:
        e["vout_v"] = vout
    else:
        e["vout_pela_net"] = True
    i_max = _corrente_escrita(v.texto)
    if i_max:
        e["i_max_a"] = i_max
    if buck:
        e.update(dropout_v=0.5, dropout_min_v=0.1, eficiencia=0.85, iq_a=1e-3)
        suposto += ["rendimento de 85 %", "queda mínima de 0,1 V"]
    elif v.diz(r"reference|refer[êe]ncia"):
        e.update(dropout_v=0.3, dropout_min_v=0.1, iq_a=0.2e-3)
        suposto.append("queda de 0,3 V")
    elif v.diz(r"\bLDO\b|low[- ]?drop|baixa queda"):
        e.update(dropout_v=0.4, dropout_min_v=0.1, iq_a=0.1e-3)
        suposto.append("queda de 0,4 V à corrente máxima")
    else:
        e.update(dropout_v=2.0, dropout_min_v=1.2, iq_a=5e-3)
        suposto.append("queda de 2 V à corrente máxima")
    pinos = {"entrada": _nums(*entrada), "saida": _nums(*(comutado if buck else saida))}
    if massa:
        pinos["massa"] = _nums(*massa)
    if en and not (en[0].nome in ("SHDN", "SHUTDOWN", "ON/OFF", "STBY") and not en[0].barra):  # um SHDN sem barra desliga a 1
        pinos["enable"] = _nums(*en)
        e.update(en_liga_v=1.5, en_desliga_v=0.4)
        suposto.append("EN liga acima de 1,5 V e desliga abaixo de 0,4 V")
    nome = "Referência de tensão" if v.diz(r"reference|refer[êe]ncia") else "Conversor redutor (buck)" if buck else "Regulador"
    return _ficha("regulador", "regulador", nome + (f" de {_n(vout, 'V')}" if vout else ""), pinos, e, suposto=suposto)


# Referências em paralelo (como um zener). LM4040 (TI SLOS456Q, p. 1 e 4): a letra é o grau e os dois algarismos a tensão.
_LM404 = {"20": 2.048, "2": 2.048, "2.0": 2.048, "2.048": 2.048, "25": 2.5, "2.5": 2.5, "30": 3.0, "3": 3.0, "3.0": 3.0, "41": 4.096, "4.1": 4.096,
          "4.096": 4.096, "50": 5.0, "5": 5.0, "5.0": 5.0, "82": 8.192, "8.2": 8.192, "8": 8.192, "10": 10.0, "10.0": 10.0}


def _shunt(v: _Vista) -> Peca | None:
    """Referência de tensão em paralelo de dois terminais (LM4040, LM385, LT1009): um zener com a tensão exata."""
    if not v.diz(r"shunt|LM4040|LM385|LT1009|paralelo") or not v.diz(r"reference|refer[êe]ncia|zener|LM4040|LM385"):
        return None
    if v.com_nome("ADJ", "REF", "FB"):
        return None
    k, a = v.com_nome("K", "C", "+", "CATHODE", "KATHODE", "V+"), v.com_nome("A", "-", "ANODE", "V-", "GND")
    if len(k) != 1 or not a:
        return None
    tensao = None
    for t in v.numeros:
        if m := re.search(r"LM4040\w*?-(\d+(?:\.\d+)?)", t, re.I) or re.search(r"LM4040[A-E](\d\d)", t, re.I):
            tensao = _LM404.get(m[1])
        elif m := re.search(r"LM[123]85\w*?-(\d\.\d)", t, re.I):
            tensao = float(m[1])
        tensao = tensao or valor_si(t, "V")
        if tensao:
            break
    tensao = tensao or _tensao_escrita(v) or (float(m[1].replace(",", ".")) if (m := re.search(r"(\d+(?:[.,]\d+)?)\s?V\b", v.texto)) else None)
    if not tensao:
        return None
    # LM4040: IZ mínimo 45 µA típ. (TI SLOS456Q, p. 9).
    return _ficha("referencia-shunt", "diodo", f"Referência de tensão em paralelo de {_n(tensao, 'V')}", {"anodo": _nums(*a), "catodo": _nums(*k)},
                  {"vf_v": 0.7, "if_a": 0.01, "n": 1.9, "zener": True, "vz_v": tensao, "iz_a": 45e-6})


# --- peças simples ---------------------------------------------------------------------------------------------------

def _dois(v: _Vista) -> bool:
    return len(v.pinos) == 2


def _led(v: _Vista, base: Callable[[str], Peca | None]) -> Peca | None:
    """Um LED pelo footprint ou pela descrição, quando nem o valor nem o símbolo o dizem («LATCH», «150120RS75000»)."""
    if not re.search(r"^LED_(?:SMD|THT):", v.comp.footprint) and not re.search(r"^\W*LED\b|\bLED (?:SMD|SMT|vermelho|verde|azul|amarelo|branco)|light[- ]emitting", v.texto, re.I):
        return None
    a, k = v.com_nome("A", "ANODE", "+"), v.com_nome("K", "C", "CATHODE", "KATHODE", "-")
    led = base("led")
    if not _dois(v) or len(a) != 1 or len(k) != 1 or led is None:
        return None
    return _ficha("led", "led", "LED (Vf pela cor)", {"anodo": _nums(*a), "catodo": _nums(*k)}, led.eletrico)


def _diodo(v: _Vista) -> Peca | None:
    """Um díodo com o símbolo de outra biblioteca, pelos pinos A e K."""
    if not re.search(r"\b(?:di[oó]d[eo]|rectifier|schottky|zener|retificador)\b", v.texto, re.I) or v.diz(r"bridge|ponte|photo|laser|TVS|ESD|suppress|varactor|varicap|\bdriver"):
        return None
    a, k = v.com_nome("A", "ANODE", "+"), v.com_nome("K", "C", "CATHODE", "KATHODE", "-")
    if not _dois(v) or len(a) != 1 or len(k) != 1:
        return None
    pinos = {"anodo": _nums(*a), "catodo": _nums(*k)}
    if v.diz(r"zener"):
        return _ficha("zener", "diodo", "Díodo zener (tensão pelo valor)", pinos, {"vf_v": 0.7, "if_a": 0.01, "n": 1.9, "zener": True})
    if v.diz(r"schottky"):
        return _ficha("schottky", "diodo", "Díodo Schottky", pinos, {"vf_v": 0.35, "if_a": 0.1, "n": 1.5}, suposto=["queda de 0,35 V a 0,1 A"])
    return _ficha("diodo", "diodo", "Díodo", pinos, {"vf_v": 0.7, "if_a": 0.01, "n": 1.9}, suposto=["queda de 0,7 V a 10 mA"])


def _protecao(v: _Vista) -> Peca | None:
    """TVS e proteções ESD: não conduzem em funcionamento normal."""
    if not re.search(r"\bTVS\b|\bESD\b|surge|supress|suppress", v.texto, re.I) or v.diz(r"transceiver|controller|\bMCU\b|gate|amplifier|isolat|switch|regulator|buffer"):
        return None
    if len(v.uteis) > 10 or any(p.sai for p in v.uteis):
        return None
    return _ficha("protecao", "protecao", "Proteção ESD ou TVS", {}, {}, suposto=["não conduz às tensões da placa (a tensão de rutura não se sabe)"])


def _potenciometro(v: _Vista) -> Peca | None:
    if not v.diz(r"potentiometer|potenci[óo]metro|trimmer|trimpot|:R_(?:Trim|Pot)") or v.diz(r"digital|I2C|SPI"):
        return None
    if {p.num for p in v.pinos} >= {"1", "2", "3"} and len(v.pinos) <= 5 and valor_de(v.comp, "R") is not None:
        return _ficha("potenciometro", "potenciometro", "Potenciómetro (cursor no pino 2)", {"a": ["#1"], "cursor": ["#2"], "b": ["#3"]}, {})
    return None


def _termistor(v: _Vista, base: Callable[[str], Peca | None]) -> Peca | None:
    if not v.diz(r"thermistor|term[íi]stor|\bNTC\b|\bPTC\b|_NTC|_PTC") or v.diz(r"polyfuse|resettable|fus[íie]") or not _dois(v) or valor_de(v.comp, "R") is None:
        return None
    return _ficha("termistor", "resistencia", "Termístor", {"a": _nums(v.pinos[0]), "b": _nums(v.pinos[1])}, {}, suposto=["o valor a 25 °C"])


def _interruptor(v: _Vista) -> Peca | None:
    """Botões e interruptores com outro símbolo, pelas palavras-chave."""
    if not (re.match(r"Switch:", v.comp.lib_id, re.I) or re.match(r"(?:SW|S|BTN|PB)\d", v.comp.ref, re.I)) or v.diz(r"analog|load switch|driver|encoder|SP[3-9]T|rotary|hall|reed relay"):
        return None
    if not v.diz(r"switch|button|interruptor|bot[ãa]o|comutador|\bSP[SD]T\b|\bDP[SD]T\b"):
        return None
    if v.diz(r"push|tact|button|bot[ãa]o|press"):
        return _ficha("botao", "botao", "Botão de pressão", {}, {})
    return _ficha("interruptor", "interruptor", "Interruptor", {}, {})


def _porta_fusiveis(v: _Vista, base: Callable[[str], Peca | None]) -> Peca | None:
    """Fusíveis e porta-fusíveis com dois pads de cada lado: 1_1 e 1_2 são o mesmo metal, 2_1 e 2_2 o outro."""
    if not (re.match(r"F\d", v.comp.ref, re.I) or v.diz(r"fuse|fus[íi]ve")):
        return None
    lados: dict[str, list[_P]] = {}
    for p in v.uteis:
        if (m := re.fullmatch(r"(\d+|[A-Z])[_.\-]\d+", p.num)) is None:
            return None
        lados.setdefault(m[1], []).append(p)
    fusivel = base("fusivel")
    if len(lados) != 2 or fusivel is None:
        return None
    a, b = (lados[k] for k in sorted(lados))
    return _ficha("fusivel", "fusivel", "Fusível num porta-fusíveis de quatro pinos", {"a": _nums(*a), "b": _nums(*b)}, fusivel.eletrico)


def _passivo_pelo_numero(v: _Vista) -> Peca | None:
    """Uma resistência ou um condensador com o número da peça no lugar do valor (C320C104M1U5TA, RC0603FR-0710KL)."""
    if not _dois(v):
        return None
    pinos = {"a": _nums(v.pinos[0]), "b": _nums(v.pinos[1])}
    if re.match(r"C\d", v.comp.ref, re.I) and (x := valor_de(v.comp, "F")) is not None:
        return _ficha("condensador", "condensador", f"condensador de {_n(x, 'F')}", pinos, {})
    if re.match(r"R\d", v.comp.ref, re.I) and (x := valor_de(v.comp, "R")) is not None:
        return _ficha("resistencia", "resistencia", f"resistência de {_n(x, 'Ω')}", pinos, {})
    return None


def _rele(v: _Vista, base: Callable[[str], Peca | None]) -> Peca | None:
    """Um relé pelos números da EN 50005 (A1, A2, 11, 12, 14, 21...) ou por COM, NO e NC, em qualquer biblioteca."""
    generico = base("rele-generico")
    if generico is None or v.diz(r"solid[- ]?state|\bSSR\b|estado s[óo]lido"):
        return None
    a, b = v.com_nome("A1", "COIL+", "COIL1", "COILA"), v.com_nome("A2", "COIL-", "COIL2", "COILB")
    com, no, nc = v.com_nome("COM", "COM1", "11", "13"), v.com_nome("NO", "NO1", "14"), v.com_nome("NC1", "12") or [p for p in v.pinos if p.nome == "NC" and p.tipo != "no_connect"]
    if len(a) != 1 or len(b) != 1 or not com or not (no or nc):
        return None
    pinos = {"bobina_a": _nums(*a), "bobina_b": _nums(*b), "com": _nums(*com), "no": _nums(*no), "nc": _nums(*nc)}
    pinos |= {k: _nums(*ps) for k, ps in (("com2", v.com_nome("COM2", "21", "23")), ("no2", v.com_nome("NO2", "24")), ("nc2", v.com_nome("NC2", "22"))) if ps}
    return _ficha("rele", "rele", "Relé", {k: x for k, x in pinos.items() if x}, generico.eletrico)


# --- CIs com dois lados ----------------------------------------------------------------------------------------------

def _isolador(v: _Vista) -> Peca | None:
    """Isolador digital sem conversor (ISO7721, ADuM1201, Si8621): cada canal é um buffer com a entrada alimentada de um
    lado e a saída do outro. Num SOIC, a primeira metade dos pinos é o lado 1."""
    if not re.search(r"digital isolat|isolad\w+ digita|galvanic\w* isolat\w+ logic", v.texto, re.I) or v.diz(r"DC[-/ ]?DC|isoPower|integrated power|conversor|transceiver|CAN\b|RS-?485"):
        return None
    if not all(p.num.isdigit() for p in v.pinos):
        return None
    meio = len(v.pinos) / 2
    lado = lambda p: 1 if int(p.num) <= meio else 2  # noqa: E731
    mais = {s: [p for p in v.uteis if lado(p) == s and re.fullmatch(r"(?:VDD|VCC|VDDA|VDDB|VCCA|VCCB)[12]?", p.nome)] for s in (1, 2)}
    menos = {s: [p for p in v.uteis if lado(p) == s and re.fullmatch(r"(?:GND|VSS|GNDA|GNDB)[12]?", p.nome)] for s in (1, 2)}
    canais: dict[str, dict[str, _P]] = {}
    for p in v.uteis:
        if m := re.fullmatch(r"V?(I|IN|O|OUT)([A-F1-6])", p.nome):
            canais.setdefault(m[2], {})["ent" if m[1].startswith("I") else "sai"] = p
        elif p not in (*mais[1], *mais[2], *menos[1], *menos[2]) and not re.fullmatch(r"(?:V?EN?|OE|CTRL|DIS|VE)[12AB]?", p.nome):
            return None
    if not all(mais.values()) or not all(menos.values()) or not canais or any(len(c) != 2 or lado(c["ent"]) == lado(c["sai"]) for c in canais.values()):
        return None
    unidades = [{"a": _nums(c["ent"]), "y": _nums(c["sai"]), "vcc_e": _nums(*mais[lado(c["ent"])]), "gnd_e": _nums(*menos[lado(c["ent"])]),
                 "vcc": _nums(*mais[lado(c["sai"])]), "gnd": _nums(*menos[lado(c["sai"])])} for _, c in sorted(canais.items())]
    # ISOW7821 (TI SLLSF40B, p. 11 a 13): limiares de 0,7 e 0,3 do VSI e saída de 50 Ω típ.
    return _ficha("isolador", "logica", f"Isolador digital de {len(unidades)} canais", {},
                  {"funcao": "buf", "schmitt": True, "vt_mais_frac": 0.6, "vt_menos_frac": 0.4, "r_saida_ohm": 50.0, "t_atraso_s": 15e-9, "sem_entrada": 1},
                  unidades, ["saída a 1 com o outro lado sem alimentação", "saídas de 50 Ω e atraso de 15 ns"])


FAMILIAS: list[Callable] = [_flipflop, _portas, _temporizador, _amplificador, _shunt, _regulador, _isolador, _mosfet, _bjt, _led, _protecao, _diodo,
                            _potenciometro, _termistor, _porta_fusiveis, _rele, _interruptor, _passivo_pelo_numero]
_COM_BASE = {_led, _termistor, _porta_fusiveis, _rele}


def peca(comp: Component, base: Callable[[str], Peca | None]) -> Peca | None:
    """A ficha feita a partir do símbolo, ou None se não dá para saber o que a peça é.

    `base(id)`: a ficha do pcbsim com esse id, para as famílias que usam os valores dela (o LED, o relé genérico)."""
    if not comp.pins or len(comp.pins) > 64 or e_conector(comp):
        return None
    v = _Vista(comp)
    if _NAO_E_PECA.match(comp.ref) and not re.match(r"(?:Device|Switch|Transistor\w*|Amplifier\w*|Regulator\w*|74xx|4xxx\w*):", comp.lib_id):
        return None
    for familia in FAMILIAS:
        p = familia(v, base) if familia in _COM_BASE else familia(v)
        if p is not None:
            return p
    return None


@dataclass
class _Grupo:
    valor: str
    peca: Peca
    refs: list[str] = field(default_factory=list)


def avisos(reconhecidas: list[tuple[Component, Peca]]) -> list[tuple[str, str, list[str]]]:
    """O que dizer das peças reconhecidas pelo símbolo e das fichas com valores supostos: (gravidade, mensagem, refs),
    uma linha por peça diferente. As que têm valores supostos são avisos; as outras ficam juntas numa nota."""
    grupos: dict[tuple, _Grupo] = {}
    for comp, p in reconhecidas:
        chave = (comp.value, p.id, p.descricao, tuple(p.eletrico.get("suposto", ())))
        grupos.setdefault(chave, _Grupo(comp.value or comp.lib_id.rpartition(":")[2], p)).refs.append(comp.ref)
    out, certas = [], []
    for g in grupos.values():
        lista = ", ".join(g.refs[:6]) + (f" e mais {len(g.refs) - 6}" if len(g.refs) > 6 else "")
        suposto = g.peca.eletrico.get("suposto")
        if suposto and g.peca.origem != ORIGEM_SIMBOLO:
            out.append(("aviso", f"{lista} ({g.valor}): na ficha {g.peca.id} há valores que não vêm da datasheet; suponho {_e_lista(suposto)}.", g.refs))
        elif suposto:
            out.append(("aviso", f"{lista} ({g.valor}): não há ficha desta peça na biblioteca. Pelo símbolo do KiCad é {_artigo(g.peca.descricao)}; "
                        f"suponho {_e_lista(suposto)}. Uma ficha com os valores da datasheet tira a dúvida.", g.refs))
        else:
            certas.append((f"{lista} ({g.valor}, {g.peca.descricao})", g.refs))
    if certas:
        out.append(("info", "Reconhecidas pelo símbolo do KiCad, com os valores típicos da família: " + "; ".join(t for t, _ in certas) + ".",
                    [r for _, refs in certas for r in refs]))
    return out


def _artigo(descricao: str) -> str:
    """'Regulador de 5 V' -> 'um regulador de 5 V'; «LED» e «NPN» ficam como estão."""
    d = descricao if re.match(r"[A-Z]{2}|\d|x ", descricao) else descricao[0].lower() + descricao[1:]
    if re.match(r"\d|dois", d):
        return d
    return ("uma " if re.match(r"(?:referência|porta|proteção|resistência)", d) else "um ") + d


def _e_lista(xs: list[str]) -> str:
    return " e ".join(x for x in (", ".join(xs[:-1]), xs[-1]) if x)

