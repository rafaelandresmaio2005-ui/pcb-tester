"""Catálogo de periféricos externos: fichas TOML com predefinições dos tipos que já existem.

Uma ficha `[[periferico]]` dá nome, categoria e parâmetros a um dos tipos de
`projeto_sim.TIPOS` (o "motor"), por exemplo uma fonte de bancada de 24 V / 3 A. Num
`[[externo]]` do .pcb_sim, `predefinicao = "<id>"` usa a ficha, e os parâmetros que
estiverem no ficheiro sobrepõem-se aos dela. Uma ficha só junta valores: um tipo novo
continua a precisar de código.

Procura-se na biblioteca do projeto (`<pasta do .pcb_sim>/pcbsim-biblioteca/perifericos/`),
na do utilizador (`~/.pcbsim/biblioteca/perifericos/`) e na que vem com o pcbsim
(`biblioteca/perifericos/`). Com o mesmo id, a do projeto ganha à do utilizador e esta à
do pcbsim. Formato em `biblioteca/perifericos/LEIA-ME.md`.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources
from pathlib import Path

from . import precarga, projeto_sim

PASTA_PROJETO = Path("pcbsim-biblioteca") / "perifericos"

CATEGORIAS = {
    "alimentacao": "Alimentação",
    "entradas": "Entradas",
    "saidas": "Saídas",
    "i2c": "I2C",
    "can": "CAN",
    "tracao": "Sistema de tração",
    "outros": "Outros",
}

# Parâmetros que cada tipo entende (os mesmos de `projeto_sim._periferico`).
PARAMETROS: dict[str, set[str]] = {
    "fonte": {"tensao_v", "corrente_max_a"},
    "bateria": {"tensao_v", "corrente_max_a", "capacidade_mah", "carga_pct", "resistencia_ohm"},
    "carga": {"rele", "carga"},
    "led": {"cor"},
    "sinal": set(),
    "botao": {"premido"},
    "interruptor": {"premido"},
    "entrada": {"nivel", "tensao_v"},
    "analogico": {"tensao_v", "tensao_max_v"},
    "ecra": {"endereco", "sda", "scl"},
    "sensor": {"endereco", "sda", "scl", "temperatura_c", "humidade"},
    "can": {"periodicos", "descodificar"},
    "pre_carga": set(precarga.PARAMS_NUM)
    | {"acumulador", "acumulador_menos", "entrada_pre", "veiculo", "sdc", "colados", "nao_fecham", "aux_partidos", "f2_aberto"}
    | {f"{papel}_{nome}" for papel in ("saida", "aux") for nome in precarga.NOMES_RELES},
}

_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")


@dataclass
class Predefinicao:
    id: str
    motor: str
    nome: str
    categoria: str = "outros"
    parametros: dict = field(default_factory=dict)
    descricao: str = ""
    datasheet: str = ""
    origem: str = ""  # "pcbsim", "utilizador" ou "projeto"
    ficheiro: str = ""

    def para_json(self) -> dict:
        return {
            "id": self.id, "motor": self.motor, "tipo": projeto_sim.TIPOS.get(self.motor, self.motor),
            "nome": self.nome, "categoria": self.categoria, "categoria_nome": CATEGORIAS.get(self.categoria, self.categoria),
            "parametros": dict(self.parametros), "descricao": self.descricao, "datasheet": self.datasheet,
            "origem": self.origem,
        }


@dataclass
class Catalogo:
    fichas: dict[str, Predefinicao] = field(default_factory=dict)
    erros: list[str] = field(default_factory=list)

    def get(self, pid: str) -> Predefinicao | None:
        return self.fichas.get(pid)

    def lista(self) -> list[Predefinicao]:
        """Por categoria e, dentro de cada uma, pela ordem dos ficheiros."""
        ordem = list(CATEGORIAS)
        return sorted(self.fichas.values(), key=lambda p: ordem.index(p.categoria))

    def para_json(self) -> list[dict]:
        return [p.para_json() for p in self.lista()]


class ErroFicha(Exception):
    pass


def dir_utilizador() -> Path:
    """~/.pcbsim/biblioteca/perifericos (PCBSIM_CASA muda o ~/.pcbsim, como no espaço de trabalho)."""
    casa = Path(os.environ.get("PCBSIM_CASA") or Path.home() / ".pcbsim").expanduser()
    return casa / "biblioteca" / "perifericos"


def ficha(d: dict, origem: str = "", ficheiro: str = "") -> Predefinicao:
    """Valida uma entrada [[periferico]] e devolve a ficha."""
    if not isinstance(d, dict):
        raise ErroFicha("a ficha tem de ser uma tabela: escreve [[periferico]] (com dois parênteses retos)")
    pid = str(d.get("id") or "").strip()
    if not _ID.match(pid):
        raise ErroFicha(f"id {pid!r} inválido (letras minúsculas, algarismos e hífenes, ex.: fonte-bancada-24v)")
    motor = str(d.get("motor") or "")
    if motor not in projeto_sim.TIPOS:
        raise ErroFicha(f"{pid}: motor {motor!r} desconhecido (motores: {', '.join(projeto_sim.TIPOS)})")
    nome = str(d.get("nome") or "").strip()
    if not nome:
        raise ErroFicha(f"{pid}: falta o nome")
    categoria = str(d.get("categoria") or "outros")
    if categoria not in CATEGORIAS:
        raise ErroFicha(f"{pid}: categoria {categoria!r} desconhecida (categorias: {', '.join(CATEGORIAS)})")
    par = d.get("parametros") or {}
    if not isinstance(par, dict):
        raise ErroFicha(f"{pid}: parametros tem de ser uma tabela")
    estranhos = sorted(set(par) - PARAMETROS[motor])
    if estranhos:
        aceites = ", ".join(sorted(PARAMETROS[motor])) or "nenhum"
        raise ErroFicha(f"{pid}: o motor {motor} não usa {', '.join(estranhos)} (aceita: {aceites})")
    try:
        par = projeto_sim._limpo({"id": pid, "parametros": dict(par)}).get("parametros", {})
    except projeto_sim.ErroPcbSim as e:
        raise ErroFicha(str(e)) from e
    if "cor" in par and par["cor"] not in projeto_sim.CORES_LED:
        raise ErroFicha(f"{pid}: cor {par['cor']!r} desconhecida (cores: {', '.join(projeto_sim.CORES_LED)})")
    for k in ("premido", "f2_aberto"):
        if k in par and not isinstance(par[k], bool):
            raise ErroFicha(f"{pid}: {k} tem de ser true ou false")
    if "nivel" in par and (isinstance(par["nivel"], bool) or par["nivel"] not in (0, 1)):
        raise ErroFicha(f"{pid}: nivel tem de ser 0 ou 1")
    if "periodicos" in par:
        per = par["periodicos"]
        per = [x for x in per.split(";") if x] if isinstance(per, str) else per
        if not isinstance(per, list) or not all(isinstance(x, str) and precarga.valida_frame(x, True) for x in per):
            raise ErroFicha(f"{pid}: periodicos tem de ser uma lista de mensagens \"ID#dados@ms\" (ex.: \"100#01@50\")")
    if "descodificar" in par and not isinstance(par["descodificar"], dict):
        raise ErroFicha(f"{pid}: descodificar tem de ser uma tabela")
    return Predefinicao(
        id=pid, motor=motor, nome=nome, categoria=categoria, parametros=par,
        descricao=str(d.get("descricao") or "").strip(), datasheet=str(d.get("datasheet") or "").strip(),
        origem=origem, ficheiro=ficheiro,
    )


def _ler(texto: str, origem: str, ficheiro: str, cat: Catalogo) -> None:
    try:
        doc = tomllib.loads(texto)
    except tomllib.TOMLDecodeError as e:
        cat.erros.append(f"{ficheiro}: não é TOML válido ({e})")
        return
    vistos: set[str] = set()
    fichas = doc.get("periferico", [])
    for i, d in enumerate(fichas if isinstance(fichas, list) else [None], 1):
        try:
            p = ficha(d, origem, ficheiro)
        except ErroFicha as e:
            cat.erros.append(f"{ficheiro}, [[periferico]] n.º {i}: {e}")
            continue
        if p.id in vistos:
            cat.erros.append(f"{ficheiro}: há duas fichas com o id {p.id!r}")
        vistos.add(p.id)
        cat.fichas[p.id] = p  # as fontes seguintes (utilizador, projeto) ganham às anteriores


@lru_cache(maxsize=1)
def _do_pcbsim() -> tuple[tuple[str, str], ...]:
    pasta = resources.files("pcbsim").joinpath("biblioteca").joinpath("perifericos")
    return tuple((f.name, f.read_text(encoding="utf-8")) for f in sorted(pasta.iterdir(), key=lambda f: f.name) if f.name.endswith(".toml"))


def catalogo(pasta_projeto: str | Path | None = None) -> Catalogo:
    """As fichas do pcbsim, do utilizador e do projeto (por esta ordem de prioridade crescente)."""
    cat = Catalogo()
    for nome, texto in _do_pcbsim():
        _ler(texto, "pcbsim", f"biblioteca/perifericos/{nome}", cat)
    pastas = [("utilizador", dir_utilizador())]
    if pasta_projeto is not None:
        pastas.append(("projeto", Path(pasta_projeto) / PASTA_PROJETO))
    for origem, pasta in pastas:
        if not pasta.is_dir():
            continue
        for f in sorted(pasta.glob("*.toml")):
            try:
                texto = f.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError) as e:
                cat.erros.append(f"{f}: {e}")
                continue
            _ler(texto, origem, str(f), cat)
    return cat


def com_ficha(e: dict, p: Predefinicao) -> tuple[str, dict]:
    """Tipo e parâmetros de um [[externo]] que usa a ficha `p` (os do ficheiro ganham)."""
    return p.motor, {**p.parametros, **(e.get("parametros") or {})}


def reduzir(externos: list[dict] | None, cat: Catalogo) -> list[dict] | None:
    """Para escrever no .pcb_sim: tira dos [[externo]] com ficha o que é igual ao da ficha
    (nome e parâmetros). Assim, mudar a ficha muda todos os projetos que a usam e não a
    alteraram."""
    if externos is None:
        return None
    out = []
    for e in externos:
        p = cat.get(str(e.get("predefinicao") or ""))
        if p is None or (e.get("tipo") and e["tipo"] != p.motor):
            out.append(e)
            continue
        e = dict(e)
        par = {k: v for k, v in (e.get("parametros") or {}).items() if k not in p.parametros or p.parametros[k] != v}
        if par:
            e["parametros"] = par
        else:
            e.pop("parametros", None)
        if e.get("nome") == p.nome:
            e.pop("nome")
        out.append(e)
    return out
