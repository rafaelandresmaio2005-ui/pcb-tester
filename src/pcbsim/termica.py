"""Câmara térmica: temperatura de cada componente a partir da potência que dissipa.

Fichas `[[termico]]` por encapsulamento (`biblioteca/termicos/`, formato no LEIA-ME.md
de lá): θJA, temperatura máxima e potência máxima. A potência vem da solução DC da
placa inteira (`dc.py`), com o estado atual dos GPIOs.

Regime permanente. Sem .kicad_pcb, cada peça sozinha: T = T_ambiente + P · θJA. Com a
placa, a grelha térmica (`grelha_termica.py`: condução no cobre e no FR4, convecção pelas
duas faces) junta o que as outras peças aquecem os pads de cada uma e dá o mapa contínuo
da placa para a câmara térmica.

Procura-se na pasta do pcbsim, na do utilizador (`~/.pcbsim/biblioteca/termicos/`) e
na do projeto (`<projeto>/pcbsim-biblioteca/termicos/`); com o mesmo id, ganha a última.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path

from .board import Aviso
from .netlist import Component, Netlist

T_AMBIENTE = 25.0
MARGEM_C = 10.0  # aviso quando fica a menos disto da temperatura máxima
P_MINIMA = 1e-3  # abaixo de 1 mW não vale a pena pedir ficha
PASTA_PROJETO = Path("pcbsim-biblioteca") / "termicos"


class ErroFicha(ValueError):
    pass


@dataclass
class FichaTermica:
    id: str
    theta_ja: float  # °C/W
    t_max: float  # °C
    descricao: str = ""
    p_max: float | None = None
    theta_jc: float | None = None
    prioridade: int = 50
    reconhecer: dict[str, list[str]] = field(default_factory=dict)
    fonte: str = ""
    origem: str = ""

    def __post_init__(self):
        self._re = {k: [re.compile(p, re.IGNORECASE) for p in (v if isinstance(v, list) else [v])] for k, v in self.reconhecer.items()}

    def pontua(self, comp: Component) -> int:
        fp = comp.footprint or ""
        nome_fp = fp.split(":", 1)[-1]
        textos = {"footprint": [fp, nome_fp], "valor": [comp.value, *(v for k, v in comp.fields.items() if re.search(r"mpn|part|lcsc|pn$", k, re.IGNORECASE))]}
        for k, pats in self._re.items():
            if k in textos and any(p.search(t) for p in pats for t in textos[k] if t):
                return self.prioridade + (10 if k == "valor" else 0)
        return 0

    def para_dict(self) -> dict:
        return {"id": self.id, "descricao": self.descricao, "theta_ja_c_w": self.theta_ja, "t_max_c": self.t_max,
                "p_max_w": self.p_max, "fonte": self.fonte, "origem": self.origem}


def ficha(d: dict, origem: str = "") -> FichaTermica:
    if not isinstance(d, dict):
        raise ErroFicha("a ficha tem de ser uma tabela: escreve [[termico]] (com dois parênteses retos)")
    fid = str(d.get("id") or "").strip()
    if not fid:
        raise ErroFicha("falta o id")
    try:
        theta, tmax = float(d["theta_ja_c_w"]), float(d["t_max_c"])
    except (KeyError, TypeError, ValueError):
        raise ErroFicha(f"{fid}: theta_ja_c_w e t_max_c são obrigatórios (números)") from None
    if theta <= 0:
        raise ErroFicha(f"{fid}: theta_ja_c_w tem de ser positivo")
    rec = d.get("reconhecer") or {}
    if not isinstance(rec, dict) or not any(k in rec for k in ("footprint", "valor")):
        raise ErroFicha(f"{fid}: falta reconhecer.footprint ou reconhecer.valor")
    try:
        f = FichaTermica(fid, theta, tmax, str(d.get("descricao") or ""), float(d["p_max_w"]) if d.get("p_max_w") else None,
                         float(d["theta_jc_c_w"]) if d.get("theta_jc_c_w") else None, int(d.get("prioridade", 50)), rec,
                         str(d.get("fonte") or ""), origem)
    except re.error as e:
        raise ErroFicha(f"{fid}: expressão regular inválida ({e})") from None
    except (TypeError, ValueError) as e:
        raise ErroFicha(f"{fid}: p_max_w, theta_jc_c_w e prioridade são números, e reconhecer usa textos ({e})") from None
    return f


@dataclass
class Catalogo:
    fichas: dict[str, FichaTermica] = field(default_factory=dict)
    erros: list[str] = field(default_factory=list)

    def para(self, comp: Component) -> FichaTermica | None:
        best, score = None, 0
        for f in self.fichas.values():
            s = f.pontua(comp)
            if s > score:
                best, score = f, s
        return best


def dir_utilizador() -> Path:
    casa = Path(os.environ.get("PCBSIM_CASA") or Path.home() / ".pcbsim").expanduser()
    return casa / "biblioteca" / "termicos"


@lru_cache(maxsize=1)
def _do_pcbsim() -> tuple[tuple[str, str], ...]:
    pasta = resources.files("pcbsim").joinpath("biblioteca").joinpath("termicos")
    return tuple((f.name, f.read_text(encoding="utf-8")) for f in sorted(pasta.iterdir(), key=lambda f: f.name) if f.name.endswith(".toml"))


def _ler(texto: str, origem: str, cat: Catalogo) -> None:
    try:
        doc = tomllib.loads(texto)
    except tomllib.TOMLDecodeError as e:
        cat.erros.append(f"{origem}: não é TOML válido ({e})")
        return
    fichas = doc.get("termico", [])
    for i, d in enumerate(fichas if isinstance(fichas, list) else [None], 1):
        try:
            f = ficha(d, origem)
        except ErroFicha as e:
            cat.erros.append(f"{origem}, [[termico]] n.º {i}: {e}")
            continue
        cat.fichas[f.id] = f


def catalogo(pasta_projeto: str | Path | None = None) -> Catalogo:
    cat = Catalogo()
    for nome, texto in _do_pcbsim():
        _ler(texto, f"pcbsim/biblioteca/termicos/{nome}", cat)
    pastas = [dir_utilizador()]
    if pasta_projeto is not None:
        pastas.append(Path(pasta_projeto) / PASTA_PROJETO)
    for pasta in pastas:
        if pasta.is_dir():
            for f in sorted(pasta.glob("*.toml")):
                try:
                    _ler(f.read_text(encoding="utf-8"), str(f), cat)
                except (OSError, UnicodeDecodeError) as e:
                    cat.erros.append(f"{f}: {e}")
    return cat


# --- temperaturas ---------------------------------------------------------------------


@dataclass
class Termica:
    """As fichas de cada peça da placa, escolhidas uma vez."""

    nl: Netlist
    fichas: dict[str, FichaTermica]  # ref -> ficha
    t_ambiente: float = T_AMBIENTE
    pcb: Path | None = None  # .kicad_pcb para a grelha térmica
    ultima: object = None  # grelha_termica.Solucao do último cálculo (mapa da janela)
    _grelha: object = None
    _sem_grelha: str | None = None

    @classmethod
    def construir(cls, nl: Netlist, cat: Catalogo, t_ambiente: float = T_AMBIENTE, pcb: str | Path | None = None) -> Termica:
        fichas = {}
        for comp in nl.components.values():
            f = cat.para(comp)
            if f is not None:
                fichas[comp.ref] = f
        return cls(nl, fichas, t_ambiente, Path(pcb) if pcb else None)

    def grelha(self):
        """A grelha térmica da placa (feita no primeiro uso), ou None sem .kicad_pcb ou sem numpy."""
        if self._grelha is None and self._sem_grelha is None:
            if self.pcb is None:
                self._sem_grelha = "sem .kicad_pcb"
            else:
                try:
                    from . import grelha_termica

                    self._grelha = grelha_termica.para(self.pcb)
                except ImportError:
                    self._sem_grelha = "falta o numpy"
                except Exception as e:  # noqa: BLE001 — a térmica é informativa: sem grelha, peças sozinhas
                    self._sem_grelha = f"grelha térmica: {e}"
        return self._grelha

    def calcular(self, sol, t_ambiente: float | None = None, grelha: bool = True) -> dict[str, dict]:
        """ref -> {p_w, t_c, t_max_c, margem_c, estado, ficha, vizinhos_c, t_placa_c}.
        estado: ok | quente | excesso | sem_ficha. Com a grelha, `vizinhos_c` é o que as outras
        peças aquecem os pads e `t_placa_c` a temperatura da placa nos pads."""
        ta = self.t_ambiente if t_ambiente is None else float(t_ambiente)
        pot = {ref: float(c.get("p_w") or 0.0) for ref, c in sol.componentes.items()}
        g = self.grelha() if grelha else None
        sg = g.resolver(pot) if g is not None else None
        self.ultima = sg
        out: dict[str, dict] = {}
        for ref, c in sol.componentes.items():
            p = pot[ref]
            f = self.fichas.get(ref)
            viz = sg.outros.get(ref, 0.0) if sg is not None else 0.0
            extra = {"vizinhos_c": viz, "t_placa_c": ta + sg.placa[ref]} if sg is not None and ref in sg.placa else {}
            if f is None:
                if p >= P_MINIMA:
                    out[ref] = {"p_w": p, "t_c": None, "estado": "sem_ficha", **extra}
                continue
            t = ta + p * f.theta_ja + viz
            estado = "ok"
            if t > f.t_max or (f.p_max and p > f.p_max):
                estado = "excesso"
            elif t > f.t_max - MARGEM_C or (f.p_max and p > 0.8 * f.p_max):
                estado = "quente"
            out[ref] = {"p_w": p, "t_c": t, "t_max_c": f.t_max, "p_max_w": f.p_max, "margem_c": f.t_max - t, "estado": estado, "ficha": f.id, **extra}
        return out


def avisos(temps: dict[str, dict], contexto: str = "") -> list[Aviso]:
    out = []
    n = lambda x, c=0: f"{x:.{c}f}".replace(".", ",")
    for ref, d in sorted(temps.items(), key=lambda kv: -(kv[1].get("t_c") or 0)):
        if d["estado"] == "excesso":
            potencia = bool(d.get("p_max_w")) and d["p_w"] > d["p_max_w"]
            casas = 1 if potencia and round(d["p_w"] * 1000) == round(d["p_max_w"] * 1000) else 0  # 75,4 > 75,0
            p_txt = f"dissipa {n(d['p_w'] * 1000, casas)} mW, acima do máximo ({n(d['p_max_w'] * 1000, casas)} mW)" if potencia else ""
            if d["t_c"] > d["t_max_c"]:
                extra = f" e {p_txt}" if potencia else ""
                msg = f"{ref}: chega a {n(d['t_c'])} °C, acima do máximo ({n(d['t_max_c'])} °C){extra}{contexto}."
            else:  # só a potência passa do máximo da ficha
                msg = f"{ref}: {p_txt}; chega a {n(d['t_c'])} °C (máx. {n(d['t_max_c'])} °C){contexto}."
            out.append(Aviso("erro", msg, [ref], "termica"))
        elif d["estado"] == "quente":
            out.append(Aviso("aviso", f"{ref}: chega a {n(d['t_c'])} °C, perto do máximo ({n(d['t_max_c'])} °C){contexto}.", [ref], "termica"))
    sem = sorted(r for r, d in temps.items() if d["estado"] == "sem_ficha" and d["p_w"] >= 0.05)
    if sem:
        out.append(Aviso("info", f"Peças que dissipam mais de 50 mW sem ficha térmica: {', '.join(sem)}.", sem, "termica"))
    return out


def resumo(temps: dict[str, dict]) -> dict:
    """Para a janela: valores arredondados e o intervalo de temperaturas."""
    ts = [d["t_c"] for d in temps.values() if d.get("t_c") is not None]
    return {
        "pecas": {r: {k: (round(v, 4) if isinstance(v, float) else v) for k, v in d.items()} for r, d in temps.items()},
        "min_c": round(min(ts), 2) if ts else None,
        "max_c": round(max(ts), 2) if ts else None,
    }
