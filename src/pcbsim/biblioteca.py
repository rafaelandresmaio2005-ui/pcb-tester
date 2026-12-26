"""Biblioteca de peças: reconhece componentes e dá os papéis dos pinos e os valores elétricos.

As fichas são ficheiros TOML (ver `biblioteca/LEIA-ME.md`). Procura-se primeiro na
biblioteca do projeto, depois na do utilizador e por fim na que vem com o pcbsim.
Sem ficha, tenta-se pelo símbolo do KiCad (`simbolo.py`): os pinos e a descrição dizem se é
uma porta lógica, um MOSFET, um regulador... O que nem assim se reconhece fica numa lista: é
isso que a IA terá de descrever.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field, replace
from functools import lru_cache
from importlib import resources
from pathlib import Path

from . import nomes
from .netlist import Component, Netlist, Pin

USER_DIR = Path.home() / ".pcbsim" / "biblioteca"  # sem PCBSIM_CASA; ver dir_utilizador()
PROJECT_DIR = "pcbsim-biblioteca"
TIPOS = ("resistencia", "condensador", "bobine", "fusivel", "led", "diodo", "npn", "pnp", "nmos", "pmos", "opto", "rele",
         "regulador", "mcu", "conector", "botao", "interruptor", "protecao", "ci", "buffer", "cristal", "mecanico", "jumper",
         "temporizador", "ampop", "comparador", "logica", "flipflop", "potenciometro", "fonte_corrente")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
DE_FABRICA = "pcbsim/biblioteca/"  # origem das fichas que vêm com o pcbsim
ORIGEM_SIMBOLO = "símbolo do KiCad"  # origem das fichas feitas a partir do símbolo (`simbolo.py`)
# Ligações de cada tipo de peça simples: com mais pinos do que isto, é outra coisa (`Peca._serve`).
TERMINAIS = {"resistencia": 2, "condensador": 2, "bobine": 2, "fusivel": 2, "led": 2, "diodo": 2, "fonte_corrente": 2,
             "npn": 3, "pnp": 3, "nmos": 3, "pmos": 3}
# Papéis sem os quais a peça não entra no circuito, com o nome deles para as mensagens.
PAPEIS = {
    "led": {"anodo": "ânodo", "catodo": "cátodo"}, "diodo": {"anodo": "ânodo", "catodo": "cátodo"},
    "npn": {"c": "coletor", "b": "base", "e": "emissor"}, "pnp": {"c": "coletor", "b": "base", "e": "emissor"},
    "nmos": {"d": "dreno", "g": "porta", "s": "fonte"}, "pmos": {"d": "dreno", "g": "porta", "s": "fonte"},
    "opto": {"anodo": "ânodo", "catodo": "cátodo", "coletor": "coletor", "emissor": "emissor"},
    "rele": {"bobina_a": "bobina", "bobina_b": "bobina"}, "regulador": {"entrada": "entrada", "saida": "saída"},
    "potenciometro": {"a": "ponta", "cursor": "cursor", "b": "ponta"},
    "fonte_corrente": {"entrada": "entrada", "saida": "saída"},
}
# Papéis de que o modelo comportamental do pcbsim precisa (netlist_spice.comportamental):
# em `pinos` ou, nas peças com várias unidades, em cada unidade.
PAPEIS_MODELO = {
    "temporizador": ("gnd", "vcc", "disparo", "limiar", "saida"),
    "ampop": ("vcc", "vee", "mais", "menos", "saida"),
    "comparador": ("vcc", "gnd", "mais", "menos", "saida"),
    "logica": ("vcc", "gnd", "a", "y"),
    "flipflop": ("vcc", "gnd", "d", "relogio"),
}


def dir_utilizador() -> Path:
    """~/.pcbsim/biblioteca (PCBSIM_CASA muda o ~/.pcbsim, como no espaço de trabalho)."""
    casa = os.environ.get("PCBSIM_CASA")
    return Path(casa).expanduser() / "biblioteca" if casa else USER_DIR


class ErroFicha(ValueError):
    pass


@dataclass
class Peca:
    id: str
    tipo: str
    descricao: str = ""
    prioridade: int = 50
    reconhecer: dict[str, list[str]] = field(default_factory=dict)
    pinos: dict[str, list[str]] = field(default_factory=dict)
    unidades: list[dict[str, list[str]]] = field(default_factory=list)
    eletrico: dict = field(default_factory=dict)
    origem: str = ""
    spice: dict = field(default_factory=dict)  # modelo SPICE do fabricante (netlist_spice.py)

    def __post_init__(self):
        self._re = {k: [re.compile(p, re.I) for p in (v if isinstance(v, list) else [v])] for k, v in self.reconhecer.items()}

    def pontua(self, comp: Component) -> int:
        """0 se não for esta peça; senão, a prioridade (mais alto ganha)."""
        r, de_fabrica = self._re, self.origem.startswith(DE_FABRICA)
        if "ref" in r and not any(p.search(comp.ref) for p in r["ref"]):
            return 0
        textos = {
            "valor": textos_valor(comp),
            "lib": [comp.lib_id],
            "footprint": [comp.footprint],
        }
        if any(p.search(t) for p in r.get("nao_valor", []) for t in textos["valor"] if t):
            return 0
        if de_fabrica and self.tipo != "conector" and e_conector(comp):
            textos["valor"] = []  # "TS- ACUMULADOR", "ESP32_PROG": o que lá se liga, não o que a peça é
        hit = any(p.search(t) for k in ("valor", "lib", "footprint") for p in r.get(k, []) for t in textos[k] if t)
        if not hit and any(k in r for k in ("valor", "lib", "footprint")):
            return 0
        if not hit and "ref" not in r:
            return 0
        if de_fabrica and not self._serve(comp):
            return 0
        return self.prioridade + (1 if hit else 0)

    def _serve(self, comp: Component) -> bool:
        """Uma peça com mais pinos do que o tipo da ficha tem (um WS2812B com o símbolo na biblioteca LED, uma
        ponte retificadora, dois transístores num SOT-363, um potenciómetro) só é a da ficha se os papéis se
        encontrarem pelo nome dos pinos, como num MOSFET com três pinos S. Pelos números, saía outra ligação."""
        n = TERMINAIS.get(self.tipo)
        if n is None or len(comp.pins) <= n or self.unidades:
            return True
        numeros = [int(x) for nomes in self.pinos.values() for x in nomes if x.isdigit()]
        if numeros and max(numeros) > n:  # a ficha já é de um encapsulamento com mais pinos
            return True
        for nomes in self.pinos.values():
            ha = [p for p in comp.pins.values() if any(p.name.upper() == x.upper() for x in nomes if not x.isdigit())]
            if not ha or n == 2 and len(ha) > 1:  # dois ânodos são dois díodos
                return False
        return True


@dataclass
class Reconhecido:
    comp: Component
    peca: Peca

    @property
    def tipo(self) -> str:
        return self.peca.tipo

    def pino(self, papel: str, unidade: int = 0) -> Pin | None:
        """O pino deste papel: o da unidade ou, se ela não o tem, o comum a todas."""
        u = self.peca.unidades[unidade] if self.peca.unidades else {}
        return resolve_pin(self.comp, u.get(papel) or self.peca.pinos.get(papel, []))

    def unidades(self) -> list[dict[str, Pin | None]]:
        mapas = [{**self.peca.pinos, **u} for u in self.peca.unidades or [{}]]
        return [{papel: resolve_pin(self.comp, nomes) for papel, nomes in m.items()} for m in mapas]

    def terminais(self) -> tuple[Pin, Pin] | None:
        """Os dois lados de uma peça de dois terminais (resistência, bobine, fusível): os papéis `a` e `b`
        da ficha (os pinos 1 e 4 de um shunt de quatro) ou, sem eles, os dois únicos pinos."""
        a, b = self.pino("a"), self.pino("b")
        if a is None or b is None or a is b:
            if len(self.comp.pins) != 2:
                return None
            a, b = self.comp.pins.values()
        return a, b

    def contactos(self) -> list[tuple[str, Pin, Pin]]:
        """Os contactos de um relé: (lado, comum, pino), com o lado "no" ou "nc" ("no2" e "nc2" no segundo polo)."""
        out = []
        for polo in ("", "2"):
            com = self.pino("com" + polo)
            out += [(lado + polo, com, p) for lado in ("no", "nc")
                    if com is not None and (p := self.pino(lado + polo)) is not None and p is not com]
        return out

    def em_falta(self) -> list[str]:
        """Os papéis de que o modelo precisa e que não se encontram nos pinos da peça."""
        papeis = PAPEIS.get(self.tipo) or {x: x for x in PAPEIS_MODELO.get(self.tipo, ())}
        comuns = self.peca.pinos
        falta = [nome for u in self.peca.unidades or [comuns] for papel, nome in papeis.items()
                 if resolve_pin(self.comp, u.get(papel) or comuns.get(papel, [])) is None]
        return list(dict.fromkeys(falta))

    def limite(self, chave: str) -> float | None:
        """Um máximo do `eletrico` da ficha para esta peça (ex.: `v_max_entrada_v`).

        É um número, ou uma tabela {expressão regular do valor/MPN: número} quando a ficha
        junta peças com máximos diferentes (AMS1117 e LM1117 na mesma ficha). Sem número
        para esta peça, None: o máximo não se verifica (não se inventa um valor).
        """
        v = self.peca.eletrico.get(chave)
        if isinstance(v, dict):
            textos = [t for t in textos_valor(self.comp) if t]
            for padrao, x in v.items():
                if any(re.search(padrao, t, re.I) for t in textos):
                    return float(x)
            return None
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def e_conector(comp: Component) -> bool:
    """Pelo símbolo: das bibliotecas de conectores do KiCad ou um `Conn_...` copiado para outra."""
    return bool(re.match(r"conn(ector)?[\w-]*:", comp.lib_id, re.I) or re.search(r":Conn_", comp.lib_id, re.I))


def textos_valor(comp: Component) -> list[str]:
    """O valor e os campos com o número da peça (MPN, LCSC, o MP do SnapEDA...), onde se reconhece a peça."""
    return [comp.value, *(v for k, v in comp.fields.items() if re.search(r"mpn|part|manufacturer_part|lcsc|pn$|^mp$", k, re.I))]


TENSOES_BOBINA = (3, 5, 6, 9, 12, 24, 48)
_BOBINA = [re.compile(x, re.I) for x in (r"(?<![\d.])0?(3|5|6|9|12|24|48)\s?V(?!AC)", r"DC\s?-?0?(3|5|6|9|12|24|48)(?!\d)", r"0(05|06|09|12|24|48)(?!\d)")]


def tensao_da_bobina(comp: Component) -> float | None:
    """A tensão da bobina de um relé, pelo valor ou pelo MPN: 'SRD-05VDC' -> 5, 'G5LE-1-DC12' -> 12, 'RT314024' -> 24."""
    for padrao in _BOBINA:
        for t in textos_valor(comp):
            if t and (m := padrao.search(t)):
                return float(m[1])
    return None


def resolve_pin(comp: Component, nomes: list[str]) -> Pin | None:
    """O pino de um papel: primeiro pelo nome, depois pelo número. `#7` é sempre o pino número 7.

    Com vários iguais (os três S de um MOSFET num encapsulamento de oito pinos), o que está ligado."""
    ha = [comp.pins[n[1:]] for n in nomes if n[:1] == "#" and n[1:] in comp.pins]
    if ha:
        return next((p for p in ha if ligado(p.net)), ha[0])
    for n in nomes:
        ha = [q for q in comp.pins.values() if q.name == n] or [q for q in comp.pins.values() if q.name.upper() == n.upper()]
        if ha:
            return next((p for p in ha if ligado(p.net)), ha[0])
    for n in nomes:
        if n in comp.pins:
            return comp.pins[n]
    return None


def ligado(net: str | None) -> bool:
    """O pino está numa net com nome, e não sozinho (sem net, por ligar no KiCad ou sem pad na PCB)."""
    return bool(net) and not net.startswith(("unconnected-", "Sem-pad-"))


class Biblioteca:
    def __init__(self, pecas: list[Peca]):
        self.pecas = pecas
        self.erros: list[str] = []  # fichas do utilizador ou do projeto que não se conseguem ler (não entram)
        self._cache: dict[tuple, Peca | None] = {}
        self._simbolos: dict[tuple, Peca | None] = {}  # as peças sem ficha, reconhecidas pelo símbolo
        self._reles: dict[tuple, Peca] = {}

    @classmethod
    def carregar(cls, projeto: str | Path | list | tuple | None = None, extras: list[dict] | None = None,
                 origem_extras: str = ".pcb_sim") -> "Biblioteca":
        """`extras`: fichas escritas no próprio .pcb_sim, que ganham a todas as outras.

        `projeto`: a pasta (ou as pastas) com `pcbsim-biblioteca/`: a do .pcb_sim e a do
        esquemático, quando são diferentes (a do .pcb_sim primeiro)."""
        pecas: list[Peca] = [_peca(d, origem_extras, 1000) for d in extras or []]
        pastas = [] if projeto is None else list(projeto) if isinstance(projeto, (list, tuple)) else [projeto]
        dirs: list[tuple[Path, int]] = []
        for pasta in pastas:
            d = Path(pasta) / PROJECT_DIR
            if all(d.resolve() != x.resolve() for x, _ in dirs):
                dirs.append((d, 20))
        dirs.append((dir_utilizador(), 10))
        erros: list[str] = []
        for d, bonus in dirs:
            if d.is_dir():
                for f in sorted(d.glob("*.toml")):
                    # Fichas do projeto e do utilizador ganham às do pcbsim com a mesma força.
                    try:
                        pecas += _load_file(f.read_bytes(), str(f), bonus=bonus)
                    except Exception as e:  # noqa: BLE001 — uma ficha estragada não pode fechar todos os projetos
                        erros.append(f"{f}: {type(e).__name__}: {e}")
        pkg = resources.files("pcbsim").joinpath("biblioteca")
        for f in sorted(pkg.iterdir(), key=lambda p: p.name):
            if f.name.endswith(".toml"):
                pecas += _load_file(f.read_bytes(), f"pcbsim/biblioteca/{f.name}")
        bib = cls(pecas)
        bib.erros = erros
        return bib

    def identificar(self, comp: Component) -> Reconhecido | None:
        # Com os campos (o MPN) e o número de pinos: a biblioteca serve para mais do que uma placa.
        key = (comp.ref, comp.value, comp.lib_id, comp.footprint, len(comp.pins), *comp.fields.values())
        if key not in self._cache:
            best, score = None, 0
            for p in self.pecas:
                s = p.pontua(comp)
                if s > score:
                    best, score = p, s
            self._cache[key] = best
        peca = self._cache[key] or self._pelo_simbolo(comp, key)
        if peca is None:
            return None
        if peca.tipo == "rele" and "v_bobina_v" not in peca.eletrico:
            peca = self._com_a_bobina(peca, comp)
        return Reconhecido(comp, peca)

    def _pelo_simbolo(self, comp: Component, key: tuple) -> Peca | None:
        """A ficha feita a partir do símbolo (`simbolo.peca`), que não depende das nets."""
        chave = (key, comp.descricao, comp.palavras, *((p.number, p.name, p.tipo, p.unidade, p.desenho) for p in comp.pins.values()))
        if chave not in self._simbolos:
            from . import simbolo

            self._simbolos[chave] = simbolo.peca(comp, self._de_fabrica)
        return self._simbolos[chave]

    def _de_fabrica(self, fid: str) -> Peca | None:
        return next((p for p in self.pecas if p.id == fid and p.origem.startswith(DE_FABRICA)), None)

    def _com_a_bobina(self, peca: Peca, comp: Component) -> Peca:
        """Ficha genérica de um relé: a tensão da bobina vem do valor («G5LE-1-DC12») ou, se ele não a diz, da
        alimentação a que a bobina está ligada; a resistência, da potência típica (`p_bobina_w`)."""
        nets = tuple(p.net for x in ("bobina_a", "bobina_b") if (p := resolve_pin(comp, peca.pinos.get(x, []))) is not None)
        chave = (peca.id, peca.origem, *textos_valor(comp), nets)
        if chave not in self._reles:
            v = tensao_da_bobina(comp)
            alim = next((t for n in nets if (t := nomes.tensao(n))), None)
            nominal = v or max((x for x in TENSOES_BOBINA if x <= 1.05 * (alim or 5.0)), default=TENSOES_BOBINA[0])
            self._reles[chave] = replace(peca, eletrico={
                **peca.eletrico, "v_bobina_v": float(nominal), "r_bobina_ohm": round(nominal**2 / peca.eletrico.get("p_bobina_w", 0.36), 1),
                "bobina_suposta": v is None})
        return self._reles[chave]

    def tipo(self, comp: Component) -> str | None:
        r = self.identificar(comp)
        return r.tipo if r else None

    def relatorio(self, nl: Netlist) -> tuple[dict[str, str], list[str]]:
        """(ref -> id da peça) e a lista de referências não reconhecidas."""
        ok, falta = {}, []
        for c in nl.components.values():
            if not c.pins and not c.value:
                continue
            r = self.identificar(c)
            if r:
                ok[c.ref] = r.peca.id
            else:
                falta.append(c.ref)
        return ok, sorted(falta, key=_natural)


def _load_file(data: bytes, origem: str, bonus: int = 0) -> list[Peca]:
    doc = tomllib.loads(data.decode("utf-8"))
    return [_peca(d, origem, bonus) for d in doc.get("peca", [])]


def _peca(d: dict, origem: str, bonus: int = 0) -> Peca:
    return Peca(
        id=d["id"],
        tipo=d["tipo"],
        descricao=d.get("descricao", ""),
        prioridade=int(d.get("prioridade", 50)) + bonus,
        reconhecer=d.get("reconhecer", {}),
        pinos=d.get("pinos", {}),
        unidades=d.get("unidades", []),
        eletrico=d.get("eletrico", {}),
        origem=origem,
        spice=d.get("spice", {}),
    )


def validar_ficha(d: dict) -> Peca:
    """Uma [[peca]] escrita à mão (ou pela IA) -> Peca, ou ErroFicha com o que está mal."""
    if not isinstance(d, dict):
        raise ErroFicha("a [[peca]] tem de ser uma tabela")
    fid = str(d.get("id") or "").strip()
    if not _ID.fullmatch(fid):
        raise ErroFicha(f"id {fid!r} inválido: letras, algarismos, _, . e - (até 80), a começar por letra ou algarismo")
    if d.get("tipo") not in TIPOS:
        raise ErroFicha(f"{fid}: tipo {d.get('tipo')!r} desconhecido (tipos: {', '.join(TIPOS)})")
    rec = d.get("reconhecer")
    if not isinstance(rec, dict) or not any(k in rec for k in ("valor", "lib", "footprint")):
        raise ErroFicha(f"{fid}: falta reconhecer.valor, reconhecer.lib ou reconhecer.footprint (sem isso nunca é reconhecida)")
    for chave in ("pinos", "eletrico", "spice"):
        if chave in d and not isinstance(d[chave], dict):
            raise ErroFicha(f"{fid}: {chave} tem de ser uma tabela")
    if "unidades" in d and not (isinstance(d["unidades"], list) and all(isinstance(u, dict) for u in d["unidades"])):
        raise ErroFicha(f"{fid}: unidades tem de ser uma lista de tabelas ([[peca.unidades]])")
    if d["tipo"] == "regulador" and d.get("unidades"):  # os canais digitais de um conversor isolado
        comuns = set(d.get("pinos") or {})
        for k, u in enumerate(d["unidades"], 1):
            if falta := [x for x in PAPEIS_MODELO["logica"] if x not in comuns and x not in u]:
                raise ErroFicha(f"{fid}: ao canal {k} faltam os papéis {', '.join(falta)}")
    if d["tipo"] == "fonte_corrente" and not (d.get("eletrico") or {}).get("i_a"):
        raise ErroFicha(f"{fid}: uma fonte de corrente precisa de eletrico.i_a (A)")
    if d["tipo"] in PAPEIS_MODELO:
        comuns, unidades = set(d.get("pinos") or {}), d.get("unidades") or [{}]
        falta = [x for x in PAPEIS_MODELO[d["tipo"]] if x not in comuns and not all(x in u for u in unidades)]
        if falta:
            raise ErroFicha(f"{fid}: o modelo do tipo {d['tipo']} precisa dos papéis {', '.join(falta)} "
                            "(em pinos, ou em cada unidade)")
        if d["tipo"] == "logica":
            from .netlist_spice import FUNCOES_LOGICAS

            dita = (d.get("eletrico") or {}).get("funcao", "")
            if isinstance(dita, list) and len(dita) != len(unidades):
                raise ErroFicha(f"{fid}: eletrico.funcao tem {len(dita)} funções para {len(unidades)} unidades")
            for funcao in dita if isinstance(dita, list) else [dita]:
                if str(funcao).lower() not in FUNCOES_LOGICAS:
                    raise ErroFicha(f"{fid}: eletrico.funcao {funcao or '(em falta)'} desconhecida "
                                    f"(uma de: {', '.join(sorted(FUNCOES_LOGICAS))})")
        if d["tipo"] == "flipflop" and not all({"q", "nq"} & (comuns | set(u)) for u in unidades):
            raise ErroFicha(f"{fid}: um flip-flop precisa da saída q ou nq em cada unidade")
    try:
        return _peca(d, "ficha nova")
    except re.error as e:
        raise ErroFicha(f"{fid}: expressão regular inválida em reconhecer ({e})") from None
    except (TypeError, ValueError) as e:
        raise ErroFicha(f"{fid}: {e}") from None


def _natural(ref: str):
    m = re.match(r"([A-Za-z_#]*)(\d*)", ref)
    return (m.group(1), int(m.group(2) or 0), ref) if m else (ref, 0, ref)


# --- valores --------------------------------------------------------------------

_SI = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "meg": 1e6, "G": 1e9}
# Os prefixos que fazem sentido em cada grandeza, e as formas de escrever a unidade.
_PREFIXOS = {"R": "uµμmkKMG", "F": "fpnuµμmPNU", "H": "pnuµμmPNU", "V": "uµμmkK", "A": "pnuµμmkK"}
_UNIDADES = {"R": "RrΩΩ", "F": "Ff", "H": "Hh", "V": "Vv", "A": "Aa"}
_ENCAPSULAMENTOS = {"0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512"}
# Número, prefixo e unidade; o prefixo (ou o R e o V) pode fazer de vírgula: 4k7, 0R01, 3V3.
_RE_VALOR = {u: re.compile(
    rf"(?<![\w.+\-])(?P<n>\d+(?:\.\d+)?|\.\d+)(?:\s?(?:(?P<mult>[Mm][Ee][Gg]|[{_PREFIXOS[u]}])(?P<u1>[{un}])?(?P<frac>\d+)?\s?(?P<u3>[{un}])?"
    rf"|(?P<u2>[{un}]){'(?P<f2>[0-9]+)?' if u in 'RV' else '(?P<f2>(?!))?'})(?=$|[\s/();,_±\-])|(?=$|[\s/(]))") for u, un in _UNIDADES.items()}


@lru_cache(maxsize=8192)
def valor_si(texto: str, unidade: str = "") -> float | None:
    """'10k/R0603' -> 10000, '2K2' -> 2200, '4.7k' -> 4700, '330R' -> 330, 'R010' e '10mR' -> 0.01,
    '100nF 50V X7R' -> 1e-7, '3V3' -> 3.3; None se não se consegue ler.

    `unidade`: "R", "F", "H", "V" ou "A"; sem ela, a primeira que servir. Só uma resistência ou uma tensão se
    lê sem prefixo nem unidade: um condensador de "100" tanto pode ser de 100 pF como o código de 10 pF."""
    if not texto:
        return None
    if not unidade:
        return next((v for u in "RFHVA" if (v := valor_si(texto, u)) is not None), None)
    t = re.sub(r"(?<=\d),(?=\d)", ".", texto.strip())
    if unidade == "R":
        t = re.sub(r"(?i)ohms?", "Ω", t)
    simples = None
    for m in _RE_VALOR[unidade].finditer(t):
        n, mult, frac = m["n"], m["mult"], m["frac"] or m["f2"]
        if frac and "." in n:
            continue
        v = float(f"{n}.{frac}" if frac else n)
        if mult is None and not m["u2"]:
            simples = v if m.start() == 0 else simples
            continue
        # "1N4148" não é 1,4 nF, nem "5u" uma resistência: aqui o prefixo só conta com a unidade escrita.
        if mult and mult in ("uµμ" if unidade == "R" else "PNU") and not (m["u1"] or m["u3"]):
            continue
        return v * _SI[mult if mult in _SI else mult.lower()] if mult else v
    if simples is None and unidade == "R" and (m := re.match(r"R(\d{2,4})(?=$|[\s/();,_±\-])", t)) and m[1] not in _ENCAPSULAMENTOS:
        return float("0." + m[1])
    return simples if unidade in ("R", "V") else None


# O valor dentro do número da peça, para quem escreve o número no lugar do valor. O código é o da EIA: dois
# algarismos (três nas resistências de 1 %) e o número de zeros, em pF ou em ohms; o R, o K e o M fazem de vírgula.
# Só séries de que se conhece o sítio do código; num eletrolítico o código é em µF e fica de fora.
_CODIGOS = {
    "F": [re.compile(p, re.I) for p in (
        r"^C\d{3,4}[CFSTX](\d{3}|\dR\d)[BCDFGJKMZ]\d",  # KEMET: C0805C104K5RACTU, C320C104M1U5TA
        r"^CL\d\d[ABCFX](\d{3}|\dR\d)[BCDFGJKMZ][A-Z]\d",  # Samsung: CL10B104KB8NNNC
        r"^G[CRJ][JMTU]\w{2,3}[1-9A-F](?:R\d|[5CX]\w|\w\w)[0-9][A-Z](\d{3}|\dR\d)[BCDFGJKMWZ]",  # Murata: GRM188R71H104KA93D
        r"^CC\d{4}[A-Z]R[A-Z0-9]{3}\d[A-Z]{2}(\d{3}|\dR\d)$",  # Yageo: CC0603KRX7R9BB104
        r"^C\d{4}(?:X[5678][RST]|C0G|NP0)\d[A-Z](\d{3}|\dR\d)[BCDFGJKM]",  # TDK: C1608X7R1H104K080AA
        r"^(?:0201|0402|0603|0805|1206|1210)[0-9A-Z][ACDGZ](\d{3}|\dR\d)[BCDFGJKMZ]A[TJ]",  # Kyocera AVX: 08055C104KAT2A
    )],
    "R": [re.compile(p, re.I) for p in (
        r"^RC\d{4}[A-Z]R-\d{2}(\d+(?:[RKM]\d*)?)L?$",  # Yageo: RC0603FR-0710KL
        r"^CRCW\d{4}(\d+[RKM]\d*)[A-Z]",  # Vishay: CRCW060310K0FKEA
        r"^RMCF\d{4}[A-Z]T(\d+[RKM]\d*)$",  # Stackpole: RMCF0603FT10K0
        r"^NCP\d\d[A-Z]{2}(\d{3})[A-Z]\d",  # termístores da Murata, a 25 °C: NCP18XH103F03RB
    )],
}


def valor_de(comp: Component, unidade: str) -> float | None:
    """O valor de uma resistência ("R"), de um condensador ("F") ou de uma bobine ("H"): o que está escrito no
    valor ou, se lá não está, o código no número da peça ("C320C104M1U5TA" -> 100 nF)."""
    v = valor_si(comp.value, unidade)
    if v is not None:
        return v
    for t in textos_valor(comp):
        for padrao in _CODIGOS.get(unidade, ()):
            if m := padrao.search((t or "").strip()):
                c = m[1].upper()
                n = float(c[:-1]) * 10 ** int(c[-1]) if re.fullmatch(r"\d{3}", c) else valor_si(c, "R")
                return n if n is None or unidade != "F" else n * 1e-12
    return None


def nao_montado(comp: Component) -> bool:
    """DNP ou valor 'NA(...)' (convenção da Olimex)."""
    return comp.fields.get("dnp") == "yes" or bool(re.match(r"^(NA|DNP|NC)(\(|$)", comp.value or "", re.I))


def so_montadas(nl: Netlist) -> Netlist:
    """A netlist sem as peças por montar: na placa ficam só os pads, que não ligam nada."""
    if not any(nao_montado(c) for c in nl.components.values()):
        return nl
    return replace(nl, components={r: c for r, c in nl.components.items() if not nao_montado(c)})


_DEFAULT: Biblioteca | None = None


def default() -> Biblioteca:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Biblioteca.carregar()
    return _DEFAULT
