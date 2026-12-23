"""Modelos 3D dos componentes: os mesmos que o KiCad usa e os que se associam à mão.

Primeiro, as associações à mão: um `modelos3d.toml` na biblioteca do projeto
(`<pasta do .pcb_sim>/pcbsim-biblioteca/modelos3d/`) e outro na do utilizador
(`~/.pcbsim/biblioteca/modelos3d/`) dizem que modelo usar para um footprint, um MPN
ou (só no projeto) uma referência. A do projeto ganha à do utilizador e, em cada uma,
a referência ganha ao MPN e este ao footprint. Uma associação ganha ao modelo que o
footprint do KiCad indica. Formato em docs/modelos3d.md.

Depois, o modelo do footprint (ex.: `${KICAD8_3DMODEL_DIR}/Resistor_SMD.3dshapes/
R_0805_2012Metric.wrl`). Procura-se por esta ordem:

1. no projeto (`${KIPRJMOD}`) ou numa variável de ambiente com o mesmo nome;
2. na instalação do KiCad (macOS, Linux);
3. na cache do pcbsim (`~/.pcbsim/modelos3d`);
4. na biblioteca oficial do KiCad (só STEP), que é descarregada e fica na cache.

Se o .wrl não existir, tenta-se o .step com o mesmo nome (e o contrário).
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import tomllib
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

OFICIAL = "https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/master/"
TENTAR_OUTRA_VEZ_S = 300.0  # depois de uma descarga falhada (sem rede), antes de voltar a tentar

SISTEMA = [
    Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport/3dmodels"),
    Path.home() / "Library/Application Support/kicad/3dmodels",
    Path("/usr/share/kicad/3dmodels"),
    Path("/usr/local/share/kicad/3dmodels"),
    Path("/usr/share/kicad-packages3D"),
]

_VAR = re.compile(r"^\$\{([A-Z0-9_]+)\}[/\\]?(.*)$")
_lock = threading.Lock()
_falhou: dict[str, float] = {}  # modelo -> quando falhou


def cache() -> Path:
    """~/.pcbsim/modelos3d (PCBSIM_CASA muda o ~/.pcbsim)."""
    return Path(os.environ.get("PCBSIM_CASA") or Path.home() / ".pcbsim").expanduser() / "modelos3d"


def _alternativas(rel: str) -> list[str]:
    base, ext = os.path.splitext(rel)
    exts = [ext] + [e for e in (".step", ".stp", ".wrl") if e != ext.lower()]
    return [base + e for e in exts]


def _sistema_dirs(var: str) -> list[Path]:
    dirs = []
    for name in (var, "KICAD10_3DMODEL_DIR", "KICAD9_3DMODEL_DIR", "KICAD8_3DMODEL_DIR", "KICAD7_3DMODEL_DIR", "KICAD6_3DMODEL_DIR", "KISYS3DMOD"):
        v = os.environ.get(name)
        if v:
            dirs.append(Path(v))
    return dirs + SISTEMA


def resolve(ficheiro: str, projeto: Path) -> tuple[Path | None, str | None]:
    """Ficheiro local do modelo (ou None) e o caminho relativo na biblioteca oficial (ou None)."""
    ficheiro = ficheiro.replace("\\", "/")
    if os.path.splitext(ficheiro)[1].lower() not in (".step", ".stp", ".wrl"):
        return None, None  # só modelos 3D, nunca outro ficheiro qualquer
    m = _VAR.match(ficheiro)
    if m:
        var, rel = m.groups()
        if var == "KIPRJMOD":
            dirs = [projeto]
            oficial = None
        else:
            dirs = _sistema_dirs(var)
            oficial = rel if ".3dshapes/" in rel else None
    elif os.path.isabs(ficheiro):
        dirs, rel, oficial = [Path("/")], ficheiro.lstrip("/"), None
    else:
        dirs, rel, oficial = [projeto], ficheiro, None
    for d in dirs:
        for alt in _alternativas(rel):
            p = d / alt
            if p.is_file():
                return p, oficial
    if oficial:
        for alt in _alternativas(oficial):
            p = cache() / alt
            if p.is_file():
                return p, oficial
    return None, oficial


def obter(ficheiro: str, projeto: Path, descarregar: bool = True) -> tuple[bytes, str] | None:
    """Conteúdo do modelo e o formato ("step" ou "wrl"); None se não houver."""
    local, oficial = resolve(ficheiro, projeto)
    if local is None and oficial and descarregar:
        local = _descarregar(oficial)
    if local is None:
        return None
    fmt = "wrl" if local.suffix.lower() == ".wrl" else "step"
    return local.read_bytes(), fmt


def _descarregar(rel: str) -> Path | None:
    step = os.path.splitext(rel)[0] + ".step"  # a biblioteca oficial atual só tem STEP
    with _lock:
        if time.monotonic() - _falhou.get(step, -TENTAR_OUTRA_VEZ_S) < TENTAR_OUTRA_VEZ_S:
            return None
    from . import componentes

    destino = cache() / step
    try:
        data = componentes.descarregar(OFICIAL + urllib.parse.quote(step))  # com o curl, se o Python não tiver certificados
    except componentes.ErroComponentes:
        data = b""
    if not data.lstrip().startswith(b"ISO-10303"):
        with _lock:
            _falhou[step] = time.monotonic()
        return None
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_name(f"{destino.name}.{threading.get_ident()}.parcial")  # a janela pede vários ao mesmo tempo
    tmp.write_bytes(data)
    tmp.replace(destino)
    return destino


# ---------------------------------------------------------------------------
# Associações à mão (modelos3d.toml)

TOML = "modelos3d.toml"
PASTA_PROJETO = Path("pcbsim-biblioteca") / "modelos3d"
EXTENSOES = (".step", ".stp", ".wrl")
LIMITE_MODELO = 50 * 2**20  # o mesmo das datasheets; um STEP maior fica muito lento na janela
CHAVES = ("ref", "mpn", "footprint")  # da mais à menos específica
CAMPOS = {*CHAVES, "ficheiro", "offset_mm", "rotacao_graus", "escala", "origem", "nome"}
CABECALHO_TOML = """\
# Modelos 3D associados à mão a footprints, MPNs ou referências (formato em
# docs/modelos3d.md). O pcbsim acrescenta entradas ao importar um modelo; pode
# editar-se à mão (offset_mm, rotacao_graus e escala são como no KiCad).
"""

# O que `estado` diz de cada componente.
ESTADOS = {
    "associado": "associado à mão",
    "kicad": "do KiCad",
    "por_descarregar": "na biblioteca oficial do KiCad (descarrega-se ao abrir a janela)",
    "em_falta": "o footprint indica um modelo que não encontro",
    "sem_modelo": "o footprint não indica nenhum modelo",
}
FALTAM = ("em_falta", "sem_modelo")


class ErroModelo(Exception):
    pass


class JaAssociado(ErroModelo):
    """Já há um modelo para a mesma chave e não se pediu para o substituir."""


def dir_utilizador() -> Path:
    """~/.pcbsim/biblioteca/modelos3d (PCBSIM_CASA muda o ~/.pcbsim)."""
    casa = Path(os.environ.get("PCBSIM_CASA") or Path.home() / ".pcbsim").expanduser()
    return casa / "biblioteca" / "modelos3d"


def dir_projeto(pasta: str | Path) -> Path:
    return Path(pasta) / PASTA_PROJETO


def _mpn(texto: str) -> str:
    from .componentes import mpn_norm

    return mpn_norm(texto)


@dataclass
class Associacao:
    chave: str  # "ref", "mpn" ou "footprint"
    valor: str  # o MPN já normalizado (componentes.mpn_norm)
    caminho: Path
    offset: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    rotacao: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0])
    escala: list[float] = field(default_factory=lambda: [1.0, 1.0, 1.0])
    origem: str = ""  # "projeto" ou "utilizador"
    fonte: str = ""  # de onde veio o ficheiro (endereço ou nome original)
    toml: str = ""

    def modelo(self) -> dict:
        """No formato dos modelos de kicad_pcb (`componente["modelos"]`), sem o id."""
        return {"ficheiro": str(self.caminho), "offset": list(self.offset), "escala": list(self.escala),
                "rotacao": list(self.rotacao), "associacao": self.origem}

    def descrever(self) -> str:
        return f"{self.chave} = {self.valor!r} -> {self.caminho.name} (biblioteca do {self.origem})"


@dataclass
class Associacoes:
    mapa: dict[tuple[str, str, str], Associacao] = field(default_factory=dict)
    erros: list[str] = field(default_factory=list)

    def para(self, ref: str, footprint: str, mpn: str = "") -> Associacao | None:
        """A associação de um componente: a do projeto ganha à do utilizador e, em cada
        uma, a referência ganha ao MPN e este ao footprint. Um footprint escrito sem a
        biblioteca ("SOIC-8_3.9x4.9mm_P1.27mm") vale para todas."""
        nome = footprint.split(":")[-1]
        procurar = (("ref", ref), ("mpn", _mpn(mpn) if mpn else ""), ("footprint", footprint), ("footprint", nome))
        for origem in ("projeto", "utilizador"):
            for chave, valor in procurar:
                a = self.mapa.get((origem, chave, valor)) if valor else None
                if a is not None:
                    return a
        return None

    def lista(self) -> list[Associacao]:
        return list(self.mapa.values())


def _tripla(v, omissao: list[float], nome: str, escalar: bool = False) -> list[float]:
    if v is None:
        return list(omissao)
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
    if escalar and num(v):
        return [float(v)] * 3
    if isinstance(v, list) and len(v) == 3 and all(num(x) for x in v):
        return [float(x) for x in v]
    raise ErroModelo(f"{nome} tem de ser uma lista de 3 números" + (" (ou um número só)" if escalar else ""))


def _entrada(d: dict, pasta: Path, origem: str, toml: str = "") -> Associacao:
    """Valida uma entrada [[modelo]] de um modelos3d.toml."""
    if not isinstance(d, dict):
        raise ErroModelo("cada [[modelo]] tem de ser uma tabela")
    chaves = [k for k in CHAVES if str(d.get(k) or "").strip()]
    if len(chaves) != 1:
        raise ErroModelo("cada [[modelo]] tem um (e só um) de footprint, mpn ou ref")
    chave = chaves[0]
    valor = str(d[chave]).strip()
    if chave == "ref" and origem != "projeto":
        raise ErroModelo(f"ref = {valor!r}: as referências só valem na biblioteca do projeto")
    if chave == "mpn":
        valor = _mpn(valor)
    estranhos = sorted(set(d) - CAMPOS)
    if estranhos:
        raise ErroModelo(f"{chave} = {valor!r}: não conheço {', '.join(estranhos)} (campos: {', '.join(sorted(CAMPOS))})")
    f = str(d.get("ficheiro") or "").strip().replace("\\", "/")
    if not f:
        raise ErroModelo(f"{chave} = {valor!r}: falta o ficheiro")
    rel = Path(os.path.normpath(f))
    if rel.is_absolute() or not rel.parts or rel.parts[0] == "..":
        raise ErroModelo(f"{f}: o ficheiro tem de estar na pasta do {TOML}")
    if rel.suffix.lower() not in EXTENSOES:
        raise ErroModelo(f"{f}: só modelos STEP (.step, .stp) ou VRML (.wrl)")
    caminho = pasta / rel
    if not caminho.is_file():
        raise ErroModelo(f"{f} não existe em {pasta}")
    return Associacao(
        chave, valor, caminho,
        offset=_tripla(d.get("offset_mm"), [0.0, 0.0, 0.0], "offset_mm"),
        rotacao=_tripla(d.get("rotacao_graus"), [0.0, 0.0, 0.0], "rotacao_graus"),
        escala=_tripla(d.get("escala"), [1.0, 1.0, 1.0], "escala", escalar=True),
        origem=origem, fonte=str(d.get("origem") or "").strip(), toml=toml,
    )


def _ler_toml(toml: Path, origem: str, ass: Associacoes) -> None:
    try:
        doc = tomllib.loads(toml.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        ass.erros.append(f"{toml}: {e}")
        return
    except tomllib.TOMLDecodeError as e:
        ass.erros.append(f"{toml}: não é TOML válido ({e})")
        return
    entradas = doc.get("modelo", [])
    if not isinstance(entradas, list):
        ass.erros.append(f"{toml}: as entradas são [[modelo]] (com dois parênteses retos)")
        return
    vistos: set[tuple[str, str, str]] = set()
    for i, d in enumerate(entradas, 1):
        try:
            a = _entrada(d, toml.parent, origem, str(toml))
        except ErroModelo as e:
            ass.erros.append(f"{toml}, [[modelo]] n.º {i}: {e}")
            continue
        k = (origem, a.chave, a.valor)
        if k in vistos:
            ass.erros.append(f"{toml}: há duas entradas para {a.chave} = {a.valor!r} (fica a última)")
        vistos.add(k)
        ass.mapa[k] = a


def associacoes(pasta_projeto: str | Path | None = None) -> Associacoes:
    """As associações da biblioteca do utilizador e, com `pasta_projeto`, da do projeto."""
    ass = Associacoes()
    fontes = [("utilizador", dir_utilizador() / TOML)]
    if pasta_projeto is not None:
        fontes.append(("projeto", dir_projeto(pasta_projeto) / TOML))
    for origem, f in fontes:
        if f.is_file():
            _ler_toml(f, origem, ass)
    return ass


def mpns(nl, pasta_kicad: Path | None = None) -> dict[str, str]:
    """Referência -> MPN das peças do esquemático (campos MPN e afins, ou o valor quando
    não é genérico), para as associações por MPN."""
    from .componentes import dados_de

    out = {}
    for ref, c in nl.components.items():
        d = dados_de(c, pasta_kicad)
        if d is not None and d.mpn:
            out[ref] = d.mpn
    return out


def aplicar(placa: dict, pasta_projeto: str | Path | None, mpns_: dict[str, str] | None = None,
            ass: Associacoes | None = None) -> list[str]:
    """Põe nos componentes da placa os modelos associados à mão, em vez dos que o
    footprint indica. Os ficheiros entram em `placa["modelos3d"]` (a lista de modelos que a
    janela pode pedir). Devolve as referências cujos modelos mudaram."""
    if ass is None:
        ass = associacoes(pasta_projeto)
    lista = placa.setdefault("modelos3d", [])
    mudaram = []
    for fp in placa.get("componentes", []):
        ref = fp.get("ref", "")
        a = ass.para(ref, fp.get("lib", ""), (mpns_ or {}).get(ref, ""))
        if a is None:
            continue
        f = str(a.caminho)
        if f not in lista:
            lista.append(f)
        novo = [{**a.modelo(), "id": lista.index(f)}]
        if fp.get("modelos") != novo:
            fp["modelos"] = novo
            mudaram.append(ref)
    return mudaram


def estado(placa: dict, projeto: Path, descarregar: bool = False) -> list[dict]:
    """De onde vem o modelo 3D de cada componente montado (sem furos de fixação,
    fiduciais nem pontos de teste). Com `descarregar`, experimenta a biblioteca oficial."""
    out = []
    for fp in placa.get("componentes", []):
        if fp.get("tipo") == "nenhum" or fp.get("dnp"):
            continue
        item = {"ref": fp.get("ref", ""), "valor": fp.get("valor", ""), "footprint": fp.get("lib", ""), "lado": fp.get("lado", "F")}
        mods = fp.get("modelos") or []
        if not mods:
            item.update(estado="sem_modelo", ficheiro="")
        elif mods[0].get("associacao"):
            item.update(estado="associado", ficheiro=mods[0]["ficheiro"], origem=mods[0]["associacao"])
        else:
            item.update(_estado_kicad(mods, projeto, descarregar))
        out.append(item)
    return out


def _estado_kicad(mods: list[dict], projeto: Path, descarregar: bool) -> dict:
    oficiais = []
    for m in mods:
        local, oficial = resolve(m["ficheiro"], projeto)
        if local is not None:
            return {"estado": "kicad", "ficheiro": str(local)}
        if oficial:
            oficiais.append(oficial)
    if oficiais and descarregar:
        for o in oficiais:
            local = _descarregar(o)
            if local is not None:
                return {"estado": "kicad", "ficheiro": str(local)}
        oficiais = []
    return {"estado": "por_descarregar" if oficiais else "em_falta", "ficheiro": mods[0]["ficheiro"]}


def _ler_modelo(origem: str | Path) -> tuple[bytes, str, str]:
    """Bytes, nome do ficheiro e de onde veio (o endereço, ou o nome do ficheiro local)."""
    texto = str(origem)
    if re.match(r"^https?://", texto, re.I):
        from . import componentes

        try:
            dados = componentes.descarregar(texto)
        except componentes.ErroComponentes as e:
            raise ErroModelo(str(e)) from None
        nome = urllib.parse.unquote(urllib.parse.urlparse(texto).path.rstrip("/").rsplit("/", 1)[-1]) or "modelo"
        return dados, nome, texto
    p = Path(texto).expanduser()
    if not p.is_file():
        raise ErroModelo(f"{texto!r} não é um endereço http(s) nem um ficheiro que exista")
    if p.stat().st_size > LIMITE_MODELO:
        raise ErroModelo(f"{p.name} tem mais de {LIMITE_MODELO // 2**20} MB")
    return p.read_bytes(), p.name, p.name


def formato(dados: bytes, nome: str = "") -> str:
    """A extensão a usar (".step", ".stp" ou ".wrl") pelo conteúdo do ficheiro."""
    inicio = dados[:4096].lstrip(b"\xef\xbb\xbf \t\r\n")
    if inicio.startswith(b"ISO-10303-21"):
        return ".stp" if nome.lower().endswith(".stp") else ".step"
    if inicio.startswith(b"#VRML"):
        return ".wrl"
    if inicio.startswith(b"PK\x03\x04"):
        raise ErroModelo(f"{nome or 'o ficheiro'} é um .zip: tira de lá o .step e importa esse")
    if b"<html" in inicio[:512].lower() or inicio[:15].lower().startswith(b"<!doctype html"):
        raise ErroModelo(f"{nome or 'o endereço'} deu uma página HTML, não um modelo (o site pede sessão iniciada?)")
    raise ErroModelo(f"{nome or 'o ficheiro'} não é um modelo STEP (ISO-10303-21) nem VRML")


def _blocos(texto: str) -> tuple[str, list[str]]:
    """Divide o texto de um modelos3d.toml no início e num bloco por [[modelo]] (com os
    comentários que estão logo por cima do cabeçalho)."""
    linhas = texto.splitlines(keepends=True)
    cab = [i for i, linha in enumerate(linhas) if re.match(r"\s*\[\[\s*modelo\s*\]\]", linha)]
    inicios = []
    for h in cab:
        s = h
        while s > 0 and (s - 1) not in cab and linhas[s - 1].lstrip().startswith("#"):
            s -= 1
        inicios.append(s)
    if not inicios:
        return texto, []
    return "".join(linhas[: inicios[0]]), ["".join(linhas[a:b]) for a, b in zip(inicios, inicios[1:] + [len(linhas)])]


def _escrever(toml: Path, entrada: dict, chave: str, valor: str, substituir: bool) -> None:
    """Acrescenta a entrada ao modelos3d.toml sem mexer no resto (comentários incluídos);
    com `substituir`, tira antes as entradas com a mesma chave."""
    from .projeto_sim import dumps

    novo = dumps({"modelo": [entrada]})
    erro_texto = f"não consigo mexer em {toml} sem estragar o resto; acrescenta a entrada à mão:\n{novo}"
    antes: list = []
    iguais: list[int] = []
    if not toml.exists():
        texto = CABECALHO_TOML + "\n" + novo
    else:
        try:
            texto = toml.read_text(encoding="utf-8")
            antes = tomllib.loads(texto).get("modelo", [])
        except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
            raise ErroModelo(f"não consigo ler {toml} ({e}); corrige-o primeiro") from None
        if not isinstance(antes, list):
            raise ErroModelo(f"{toml}: as entradas são [[modelo]] (com dois parênteses retos); corrige-o primeiro")
        for i, d in enumerate(antes):
            v = str(d.get(chave) or "").strip() if isinstance(d, dict) else ""
            if v and (_mpn(v) if chave == "mpn" else v) == valor:
                iguais.append(i)
        if iguais and not substituir:
            f = antes[iguais[-1]].get("ficheiro", "?")
            raise JaAssociado(f"já há um modelo para {chave} = {valor!r} em {toml} ({f})")
        inicio, blocos = _blocos(texto)
        if len(blocos) != len(antes):
            raise ErroModelo(erro_texto)
        resto = inicio + "".join(b for i, b in enumerate(blocos) if i not in iguais)
        texto = resto.rstrip("\n") + "\n\n" + novo if resto.strip() else CABECALHO_TOML + "\n" + novo
    try:
        depois = tomllib.loads(texto).get("modelo", [])  # nunca escrever um ficheiro que não se lê
    except tomllib.TOMLDecodeError:
        raise ErroModelo(erro_texto) from None
    if len(depois) != len(antes) - len(iguais) + 1 or depois[-1] != tomllib.loads(novo)["modelo"][0]:
        raise ErroModelo(erro_texto)
    toml.parent.mkdir(parents=True, exist_ok=True)
    tmp = toml.with_name(toml.name + ".tmp")
    tmp.write_text(texto, encoding="utf-8")
    tmp.replace(toml)


def importar(origem: str | Path, *, footprint: str = "", mpn: str = "", ref: str = "",
             pasta_projeto: str | Path | None = None, offset=None, rotacao=None, escala=None,
             substituir: bool = False) -> Associacao:
    """Copia um modelo STEP ou VRML (ficheiro local ou endereço http(s)) para a biblioteca
    do utilizador ou, com `pasta_projeto`, para a do projeto, e associa-o a um footprint,
    a um MPN ou (só no projeto) a uma referência."""
    chaves = [(k, v.strip()) for k, v in (("ref", ref), ("mpn", mpn), ("footprint", footprint)) if v and v.strip()]
    if len(chaves) != 1:
        raise ErroModelo("indica um (e só um) de footprint, mpn ou ref")
    chave, valor = chaves[0]
    if chave == "ref" and pasta_projeto is None:
        raise ErroModelo("uma associação a uma referência só vale num projeto: guarda-a na biblioteca do projeto")
    if chave == "mpn":
        valor = _mpn(valor)
    off = _tripla(offset, [0.0, 0.0, 0.0], "offset_mm")
    rot = _tripla(rotacao, [0.0, 0.0, 0.0], "rotacao_graus")
    esc = _tripla(escala, [1.0, 1.0, 1.0], "escala", escalar=True)
    if any(not x > 0 for x in esc):
        raise ErroModelo(f"a escala tem de ser maior do que 0 (deu {escala}); 1 é o tamanho do ficheiro")
    dados, nome, fonte = _ler_modelo(origem)
    ext = formato(dados, nome)
    pasta = dir_projeto(pasta_projeto) if pasta_projeto is not None else dir_utilizador()
    radical = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(nome).stem).strip("._-")[:60] or "modelo"
    destino = pasta / f"{radical}-{hashlib.sha256(dados).hexdigest()[:8]}{ext}"
    entrada: dict = {chave: valor if chave != "mpn" else (mpn.strip()), "ficheiro": destino.name}
    if fonte:
        entrada["origem"] = fonte
    if off != [0.0, 0.0, 0.0]:
        entrada["offset_mm"] = off
    if rot != [0.0, 0.0, 0.0]:
        entrada["rotacao_graus"] = rot
    if esc != [1.0, 1.0, 1.0]:
        entrada["escala"] = esc
    pasta.mkdir(parents=True, exist_ok=True)
    criado = not destino.exists()
    if criado:
        tmp = destino.with_name(destino.name + ".parcial")
        tmp.write_bytes(dados)
        tmp.replace(destino)
    try:
        _escrever(pasta / TOML, entrada, chave, valor, substituir)
    except ErroModelo:
        if criado:
            destino.unlink(missing_ok=True)
        raise
    return _entrada(entrada, pasta, "projeto" if pasta_projeto is not None else "utilizador", str(pasta / TOML))
