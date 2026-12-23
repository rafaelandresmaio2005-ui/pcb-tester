"""Biblioteca de peças: reconhece componentes e dá os papéis dos pinos e os valores elétricos.

As fichas são ficheiros TOML (ver `biblioteca/LEIA-ME.md`). Procura-se primeiro na
biblioteca do projeto, depois na do utilizador e por fim na que vem com o pcbsim.
O que não for reconhecido fica numa lista: é isso que a IA terá de descrever.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path

from .netlist import Component, Netlist, Pin

USER_DIR = Path.home() / ".pcbsim" / "biblioteca"  # sem PCBSIM_CASA; ver dir_utilizador()
PROJECT_DIR = "pcbsim-biblioteca"
TIPOS = ("resistencia", "condensador", "bobine", "fusivel", "led", "diodo", "npn", "pnp", "nmos", "pmos", "opto", "rele",
         "regulador", "mcu", "conector", "botao", "interruptor", "protecao", "ci", "buffer", "cristal", "mecanico", "jumper",
         "temporizador", "ampop", "comparador", "logica")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}")
# Papéis de que o modelo comportamental do pcbsim precisa (netlist_spice.comportamental):
# em `pinos` ou, nas peças com várias unidades, em cada unidade.
PAPEIS_MODELO = {
    "temporizador": ("gnd", "vcc", "disparo", "limiar", "saida"),
    "ampop": ("vcc", "vee", "mais", "menos", "saida"),
    "comparador": ("vcc", "gnd", "mais", "menos", "saida"),
    "logica": ("vcc", "gnd", "a", "y"),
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
        r = self._re
        if "ref" in r and not any(p.search(comp.ref) for p in r["ref"]):
            return 0
        textos = {
            "valor": textos_valor(comp),
            "lib": [comp.lib_id],
            "footprint": [comp.footprint],
        }
        hit = any(p.search(t) for k in ("valor", "lib", "footprint") for p in r.get(k, []) for t in textos[k] if t)
        if not hit and any(k in r for k in ("valor", "lib", "footprint")):
            return 0
        if not hit and "ref" not in r:
            return 0
        return self.prioridade + (1 if hit else 0)


@dataclass
class Reconhecido:
    comp: Component
    peca: Peca

    @property
    def tipo(self) -> str:
        return self.peca.tipo

    def pino(self, papel: str, unidade: int = 0) -> Pin | None:
        mapa = self.peca.unidades[unidade] if self.peca.unidades else self.peca.pinos
        return resolve_pin(self.comp, mapa.get(papel, []))

    def unidades(self) -> list[dict[str, Pin | None]]:
        mapas = self.peca.unidades or [self.peca.pinos]
        return [{papel: resolve_pin(self.comp, nomes) for papel, nomes in m.items()} for m in mapas]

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


def textos_valor(comp: Component) -> list[str]:
    """O valor e os campos com o número da peça (MPN, LCSC...), onde se reconhece a peça."""
    return [comp.value, *(v for k, v in comp.fields.items() if re.search(r"mpn|part|manufacturer_part|lcsc|pn$", k, re.I))]


def resolve_pin(comp: Component, nomes: list[str]) -> Pin | None:
    """Primeiro pelo nome do pino, depois pelo número."""
    for n in nomes:
        p = comp.pin_by_name(n) or next((q for q in comp.pins.values() if q.name.upper() == n.upper()), None)
        if p is not None:
            return p
    for n in nomes:
        if n in comp.pins:
            return comp.pins[n]
    return None


class Biblioteca:
    def __init__(self, pecas: list[Peca]):
        self.pecas = pecas
        self._cache: dict[tuple, Reconhecido | None] = {}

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
        for d, bonus in dirs:
            if d.is_dir():
                for f in sorted(d.glob("*.toml")):
                    # Fichas do projeto e do utilizador ganham às do pcbsim com a mesma força.
                    pecas += _load_file(f.read_bytes(), str(f), bonus=bonus)
        pkg = resources.files("pcbsim").joinpath("biblioteca")
        for f in sorted(pkg.iterdir(), key=lambda p: p.name):
            if f.name.endswith(".toml"):
                pecas += _load_file(f.read_bytes(), f"pcbsim/biblioteca/{f.name}")
        return cls(pecas)

    def identificar(self, comp: Component) -> Reconhecido | None:
        key = (comp.ref, comp.value, comp.lib_id, comp.footprint)
        if key not in self._cache:
            best, score = None, 0
            for p in self.pecas:
                s = p.pontua(comp)
                if s > score:
                    best, score = p, s
            self._cache[key] = Reconhecido(comp, best) if best else None
        hit = self._cache[key]
        return Reconhecido(comp, hit.peca) if hit else None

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
    if d["tipo"] in PAPEIS_MODELO:
        comuns, unidades = set(d.get("pinos") or {}), d.get("unidades") or [{}]
        falta = [x for x in PAPEIS_MODELO[d["tipo"]] if x not in comuns and not all(x in u for u in unidades)]
        if falta:
            raise ErroFicha(f"{fid}: o modelo do tipo {d['tipo']} precisa dos papéis {', '.join(falta)} "
                            "(em pinos, ou em cada unidade)")
        if d["tipo"] == "logica":
            from .netlist_spice import FUNCOES_LOGICAS

            funcao = str((d.get("eletrico") or {}).get("funcao", "")).lower()
            if funcao not in FUNCOES_LOGICAS:
                raise ErroFicha(f"{fid}: eletrico.funcao {funcao or '(em falta)'} desconhecida "
                                f"(uma de: {', '.join(sorted(FUNCOES_LOGICAS))})")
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

_SI = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "R": 1.0, "r": 1.0}


def valor_si(texto: str) -> float | None:
    """'10k/R0603' -> 10000, '2K2' -> 2200, '4.7k' -> 4700, '330R' -> 330, '0R' -> 0, '22uF' -> 2.2e-5."""
    if not texto:
        return None
    t = texto.strip().split("/")[0].split("(")[0].strip().replace(",", ".").replace("Ω", "").replace("ohm", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([pnuµmkKMGRr]?)(\d*)\s*[FHAVfha]?", t)
    if not m and " " in t:
        # '330k 1%', '100nF 50V X7R', '2k 100W TO-247': o valor é a primeira palavra
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([pnuµmkKMGRr]?)(\d*)[FHAVfha]?", t.split()[0])
    if not m:
        return None
    num, mult, frac = m.groups()
    v = float(num + ("." + frac if frac and "." not in num else ""))
    return v * _SI.get(mult, 1.0)


def nao_montado(comp: Component) -> bool:
    """DNP ou valor 'NA(...)' (convenção da Olimex)."""
    return comp.fields.get("dnp") == "yes" or bool(re.match(r"^(NA|DNP|NC)(\(|$)", comp.value or "", re.I))


def so_montadas(nl: Netlist) -> Netlist:
    """A netlist sem as peças por montar: na placa ficam só os pads, que não ligam nada."""
    if not any(nao_montado(c) for c in nl.components.values()):
        return nl
    return Netlist({r: c for r, c in nl.components.items() if not nao_montado(c)}, nl.source)


_DEFAULT: Biblioteca | None = None


def default() -> Biblioteca:
    global _DEFAULT
    if _DEFAULT is None:
        _DEFAULT = Biblioteca.carregar()
    return _DEFAULT
