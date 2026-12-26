"""Ficheiro de projeto de simulação `.pcb_sim`.

Um ficheiro de texto (TOML) com tudo o que a simulação precisa: a placa (esquemático e
PCB), o firmware, os periféricos externos ligados aos conectores e as fichas de peças
que não estão na biblioteca. A IA pode escrevê-lo e o pcbsim abre-o já pronto a
simular; o que se muda à mão na janela fica guardado no mesmo ficheiro e a IA
consegue lê-lo. O formato está descrito em `docs/formato-pcb_sim.md`.

Os periféricos externos funcionam assim:

* sem nenhuma entrada `[[externo]]`, usam-se os que o pcbsim encontra sozinho;
* cada `[[externo]]` com o `id` de um periférico encontrado altera-o (tipo, GPIO,
  parâmetros...) ou retira-o (`ligado = false`);
* um `id` novo acrescenta um periférico ligado ao pino `conector` (ex.: "J3.2");
* `predefinicao = "<id>"` usa uma ficha do catálogo de periféricos (`perifericos.py`):
  o tipo e os parâmetros vêm da ficha e os do ficheiro sobrepõem-se;
* a ordem no ficheiro é a ordem no painel da janela.
"""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import board
from .biblioteca import so_montadas
from .board import Ambiente, Aviso, Mcu, Periferico
from .netlist import Netlist

EXTENSAO = ".pcb_sim"
FORMATO = "pcb_sim"
VERSAO = 1

# Tipos de periféricos externos que se podem pôr num conector.
TIPOS = {
    "fonte": "Fonte de alimentação",
    "bateria": "Bateria",
    "carga": "Carga num relé",
    "led": "LED externo",
    "sinal": "Sinal digital (saída)",
    "botao": "Botão",
    "interruptor": "Interruptor",
    "entrada": "Sinal digital (entrada)",
    "analogico": "Sinal analógico (potenciómetro, sensor)",
    "ecra": "Ecrã OLED I2C (SSD1306, 128x64)",
    "sensor": "Sensor de temperatura e humidade I2C (SHT3x)",
    "can": "Nó CAN (o resto do carro: envia e recebe mensagens)",
    "pre_carga": "Sistema de tração: acumulador, relés com aux e condensador do inversor",
}
# Último número de GPIO de cada família (STM32: porto·16 + pino, até ao porto K).
GPIO_MAX = {"esp32": 39, "esp32s3": 48, "stm32": 16 * 11 - 1}
I2C = {"ecra": 0x3C, "sensor": 0x44}  # tipo -> endereço por omissão
ENTRADAS = {"botao", "interruptor", "entrada", "analogico"}
ALIMENTACAO = {"fonte", "bateria"}
CORES_LED = ["vermelho", "verde", "azul", "amarelo", "laranja", "branco"]


class ErroPcbSim(Exception):
    pass


@dataclass
class ConfigSim:
    caminho: Path | None = None
    nome: str = ""
    esquematico: str = ""
    pcb: str = ""
    ligacoes: str = "cobre"  # "cobre" (como vai ser fabricada) ou "esquema"
    firmware: str = ""
    env: str = ""
    flash: str = ""
    externos: list[dict] | None = None  # None = usar os encontrados automaticamente
    pecas: list[dict] = field(default_factory=list)
    notas: str = ""
    leitura: list[str] = field(default_factory=list)  # o que se escolheu ao ler uma pasta sem .pcb_sim (não vai para o ficheiro)

    @property
    def pasta(self) -> Path:
        return self.caminho.parent if self.caminho else Path(".")

    def _abs(self, rel: str) -> Path | None:
        return (self.pasta / rel).resolve() if rel else None

    @property
    def esquematico_path(self) -> Path | None:
        return self._abs(self.esquematico)

    @property
    def pcb_path(self) -> Path | None:
        return self._abs(self.pcb)

    @property
    def firmware_path(self) -> Path | None:
        return self._abs(self.firmware)

    @property
    def flash_path(self) -> Path | None:
        return self._abs(self.flash)


# --- ler e escrever ---------------------------------------------------------------


def carregar(caminho: str | Path) -> ConfigSim:
    caminho = Path(caminho).resolve()
    try:
        doc = tomllib.loads(caminho.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as e:
        raise ErroPcbSim(f"{caminho.name}: o ficheiro não é TOML válido ({e})") from e
    except UnicodeDecodeError as e:
        raise ErroPcbSim(f"{caminho.name}: o ficheiro tem de estar em UTF-8 ({e})") from e
    return de_dict(doc, caminho)


def de_dict(doc: dict, caminho: Path | None = None) -> ConfigSim:
    if doc.get("formato", FORMATO) != FORMATO:
        raise ErroPcbSim(f"formato desconhecido: {doc.get('formato')!r} (esperava {FORMATO!r})")
    if int(doc.get("versao", VERSAO)) > VERSAO:
        raise ErroPcbSim(f"o ficheiro é da versão {doc['versao']}; este pcbsim só lê até à {VERSAO}")
    placa = doc.get("placa", {})
    fw = doc.get("firmware", {})
    if not isinstance(placa, dict):
        raise ErroPcbSim("placa tem de ser uma tabela: [placa] com esquematico = \"...\"")
    if not isinstance(fw, dict):
        raise ErroPcbSim("firmware tem de ser uma tabela: [firmware] com pasta = \"...\"")
    for nome_t, tabela, campos in (("placa", placa, ("esquematico", "pcb", "ligacoes")), ("firmware", fw, ("pasta", "env", "flash"))):
        for k in campos:
            if k in tabela and not isinstance(tabela[k], str):
                raise ErroPcbSim(f"[{nome_t}] {k} tem de ser texto entre aspas, não {tabela[k]!r}")
    for k in ("nome", "notas"):
        if k in doc and not isinstance(doc[k], str):
            raise ErroPcbSim(f"{k} tem de ser texto entre aspas")
    for k, exemplo in (("externo", "[[externo]]"), ("peca", "[[peca]]")):
        if k in doc and not (isinstance(doc[k], list) and all(isinstance(x, dict) for x in doc[k])):
            raise ErroPcbSim(f"{k} tem de ser uma lista de tabelas: escreve {exemplo} (com dois parênteses retos)")
    ligacoes = placa.get("ligacoes", "cobre")
    if ligacoes not in ("cobre", "esquema"):
        raise ErroPcbSim(f"[placa] ligacoes tem de ser \"cobre\" ou \"esquema\", não {ligacoes!r}")
    externos = doc.get("externo")
    if externos is not None:
        vistos = set()
        for i, e in enumerate(externos, 1):
            if not e.get("id"):
                raise ErroPcbSim(f"o [[externo]] n.º {i} não tem id")
            if e["id"] in vistos:
                raise ErroPcbSim(f"há dois [[externo]] com o id {e['id']!r}")
            vistos.add(e["id"])
            if e.get("tipo") and e["tipo"] not in TIPOS:
                raise ErroPcbSim(f"{e['id']}: tipo {e['tipo']!r} desconhecido (tipos: {', '.join(TIPOS)})")
            if "predefinicao" in e and not isinstance(e["predefinicao"], str):
                raise ErroPcbSim(f"{e['id']}: predefinicao tem de ser o id de uma ficha de periférico (texto)")
    for i, p in enumerate(doc.get("peca", []), 1):
        if not p.get("id") or not p.get("tipo"):
            raise ErroPcbSim(f"a [[peca]] n.º {i} precisa de id e tipo (ver biblioteca/LEIA-ME.md)")
    return ConfigSim(
        caminho=caminho,
        nome=doc.get("nome", "") or (caminho.stem if caminho else ""),
        esquematico=placa.get("esquematico", ""),
        pcb=placa.get("pcb", ""),
        ligacoes=ligacoes,
        firmware=fw.get("pasta", ""),
        env=fw.get("env", ""),
        flash=fw.get("flash", ""),
        externos=[_limpo(e) for e in externos] if externos is not None else None,
        pecas=[dict(p) for p in doc.get("peca", [])],
        notas=doc.get("notas", ""),
    )


def _limpo(e: dict) -> dict:
    """Tira os campos só da janela (começados por _) e valida os tipos."""
    out = {k: v for k, v in e.items() if not str(k).startswith("_") and v is not None and v != ""}
    if "gpio" in out:
        try:
            out["gpio"] = int(out["gpio"])
        except (TypeError, ValueError):
            raise ErroPcbSim(f"{out.get('id')}: gpio tem de ser um número")
    if out.get("ativo") not in (None, "alto", "baixo"):
        raise ErroPcbSim(f"{out.get('id')}: ativo tem de ser \"alto\" ou \"baixo\"")
    par = out.get("parametros")
    if par is not None and not isinstance(par, dict):
        raise ErroPcbSim(f"{out.get('id')}: parametros tem de ser uma tabela")
    if par:
        if "endereco" in par:
            try:
                v = par["endereco"]
                par["endereco"] = int(v, 0) if isinstance(v, str) else int(v)
            except (TypeError, ValueError):
                raise ErroPcbSim(f"{out.get('id')}: endereco tem de ser um número (ex.: 0x3C)")
        for k in ("tensao_v", "corrente_max_a", "tensao_max_v", "temperatura_c", "humidade", "capacidade_mah", "carga_pct", "consumo_ma", "resistencia_ohm"):
            if k in par:
                try:
                    par[k] = float(par[k])
                except (TypeError, ValueError):
                    raise ErroPcbSim(f"{out.get('id')}: {k} tem de ser um número")
        if "nivel" in par and par["nivel"] not in (0, 1):  # True/False também passam (== 1/0)
            raise ErroPcbSim(f"{out.get('id')}: nivel tem de ser 0 ou 1 (deu {par['nivel']!r})")
        out["parametros"] = {k: v for k, v in par.items() if v is not None and v != ""}
    return out


def para_dict(cfg: ConfigSim) -> dict:
    doc: dict = {"formato": FORMATO, "versao": VERSAO, "nome": cfg.nome}
    if cfg.notas:
        doc["notas"] = cfg.notas
    doc["placa"] = {"esquematico": cfg.esquematico, "pcb": cfg.pcb, "ligacoes": cfg.ligacoes}
    fw = {"pasta": cfg.firmware}
    if cfg.env:
        fw["env"] = cfg.env
    if cfg.flash:
        fw["flash"] = cfg.flash
    doc["firmware"] = fw
    if cfg.externos is not None:
        doc["externo"] = cfg.externos
    if cfg.pecas:
        doc["peca"] = cfg.pecas
    return doc


CABECALHO = """\
# Projeto de simulação do pcbsim (formato em docs/formato-pcb_sim.md).
# Pode ser escrito pela IA ou editado na janela do pcbsim; é texto TOML.
"""


def guardar(cfg: ConfigSim, caminho: str | Path | None = None) -> Path:
    caminho = Path(caminho or cfg.caminho).resolve()
    if caminho.suffix != EXTENSAO:
        caminho = caminho.with_suffix(EXTENSAO)
    # Os comentários de quem escreveu o ficheiro (à mão ou pela IA) passam para o novo.
    antigo = ""
    for origem in (cfg.caminho, caminho):
        if origem and Path(origem).is_file():
            try:
                antigo = Path(origem).read_text(encoding="utf-8")
                break
            except (OSError, UnicodeDecodeError):
                pass
    if cfg.caminho and cfg.caminho.parent != caminho.parent:
        # Os caminhos são relativos ao ficheiro: recalcula-os para a nova pasta.
        for attr in ("esquematico", "pcb", "firmware", "flash"):
            rel = getattr(cfg, attr)
            if rel:
                setattr(cfg, attr, _rel((cfg.pasta / rel).resolve(), caminho.parent))
    cfg.caminho = caminho
    from . import perifericos

    doc = para_dict(cfg)
    if doc.get("externo"):
        doc["externo"] = perifericos.reduzir(doc["externo"], perifericos.catalogo(caminho.parent))
    texto = com_comentarios(CABECALHO + "\n" + dumps(doc), antigo)
    tomllib.loads(texto)  # nunca escrever um ficheiro que depois não se consegue abrir
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_name(caminho.name + ".tmp")
    tmp.write_text(texto, encoding="utf-8")
    tmp.replace(caminho)
    return caminho


def _rel(p: Path, base: Path) -> str:
    try:
        return p.relative_to(base).as_posix()
    except ValueError:
        import os

        return Path(os.path.relpath(p, base)).as_posix()


# --- TOML (escrita) ----------------------------------------------------------------

_CHAVE_NUA = re.compile(r"^[A-Za-z0-9_-]+$")


def _chave(k: str) -> str:
    return k if _CHAVE_NUA.match(k) else _str(k)


def _str(s: str) -> str:
    out = s.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    out = "".join(c if ord(c) >= 0x20 or c in "\\" else f"\\u{ord(c):04x}" for c in out)
    return f'"{out}"'


def _valor(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            raise ValueError("número inválido")
        return repr(v)
    if isinstance(v, str):
        return _str(v)
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_valor(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{_chave(k)} = {_valor(x)}" for k, x in v.items() if x is not None) + " }" if v else "{}"
    raise TypeError(f"valor não suportado em TOML: {type(v).__name__}")


# Chaves escritas em hexadecimal (os endereços I2C leem-se assim nas datasheets).
CHAVES_HEX = {"endereco"}


def _valor_de(k: str, v) -> str:
    if k in CHAVES_HEX and isinstance(v, int) and not isinstance(v, bool) and v >= 0:
        return f"0x{v:02X}"
    return _valor(v)


def _e_tabelas(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


# Tabelas cujas sub-tabelas se escrevem na mesma linha (`pinos = { ... }`), como nas
# fichas da biblioteca: uma [[peca]] lê-se melhor assim do que com [peca.pinos] à parte.
INLINE = {"peca"}


def _tabela(nome: str, d: dict, linhas: list[str], cabecalho: str | None) -> None:
    inline = nome in INLINE
    simples = {k: v for k, v in d.items() if v is not None and (inline or not isinstance(v, dict)) and not _e_tabelas(v)}
    subs = {k: v for k, v in d.items() if isinstance(v, dict) and not inline}
    listas = {k: v for k, v in d.items() if _e_tabelas(v)}
    if cabecalho:
        linhas.append(cabecalho)
    for k, v in simples.items():
        linhas.append(f"{_chave(k)} = {_valor_de(k, v)}")
    for k, v in subs.items():
        linhas.append("")
        _tabela(f"{nome}.{_chave(k)}" if nome else _chave(k), v, linhas, f"[{nome + '.' if nome else ''}{_chave(k)}]")
    for k, v in listas.items():
        for item in v:
            linhas.append("")
            n = f"{nome}.{_chave(k)}" if nome else _chave(k)
            _tabela(n, item, linhas, f"[[{n}]]")


def dumps(doc: dict) -> str:
    linhas: list[str] = []
    _tabela("", doc, linhas, None)
    return "\n".join(linhas).strip() + "\n"


# --- comentários ----------------------------------------------------------------------
# O ficheiro é reescrito inteiro a partir dos dados; os comentários do antigo voltam a
# entrar ao pé do que comentavam. Cada linha é situada pelo bloco onde está (o cabeçalho
# da tabela e, nas listas como [[externo]], o id do item) e pela chave da linha seguinte.

_CABECALHO_RE = re.compile(r"^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$")
_CHAVE_RE = re.compile(r"^\s*(\"[^\"]*\"|'[^']*'|[A-Za-z0-9_-]+)\s*(?:\.[^=]*)?=")
_ID_RE = re.compile(r"^\s*id\s*=\s*(\"[^\"]*\"|'[^']*')")


def _sem_aspas(s: str) -> str:
    s = s.strip()
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'" else s


def _comentario_em_linha(linha: str) -> str:
    """O `# ...` no fim de uma linha de valor (fora de strings), ou ''."""
    aspas = None
    i = 0
    while i < len(linha):
        c = linha[i]
        if aspas:
            if c == "\\" and aspas == '"':
                i += 2
                continue
            if c == aspas:
                aspas = None
        elif c in "\"'":
            aspas = c
        elif c == "#":
            return linha[i:].rstrip()
        i += 1
    return ""


def _blocos(texto: str) -> list[dict]:
    """Divide o TOML em blocos (um por cabeçalho) com a chave que os identifica."""
    blocos = [{"cab": "", "linhas": []}]
    for linha in texto.splitlines():
        m = _CABECALHO_RE.match(linha)
        if m and not linha.lstrip().startswith("#"):
            blocos.append({"cab": m.group(1).replace(" ", ""), "lista": linha.lstrip().startswith("[["), "linhas": [linha]})
        else:
            blocos[-1]["linhas"].append(linha)
    pai: dict[str, str] = {}  # raiz de uma lista -> id do item atual
    for b in blocos:
        ident = ""
        for linha in b["linhas"]:
            m = _ID_RE.match(linha)
            if m:
                ident = _sem_aspas(m.group(1))
                break
        raiz = b["cab"].split(".")[0]
        if b.get("lista"):
            pai[b["cab"]] = ident
            b["chave"] = (b["cab"], ident)
        else:
            b["chave"] = (b["cab"], pai.get(raiz, "") if "." in b["cab"] else "")
    return blocos


def _chave_da_linha(linha: str) -> str | None:
    if linha.lstrip().startswith("#"):
        return None
    m = _CHAVE_RE.match(linha)
    return _sem_aspas(m.group(1)) if m else None


def com_comentarios(novo: str, antigo: str) -> str:
    """O texto `novo` com os comentários de `antigo` no sítio do que comentavam."""
    if "#" not in antigo:
        return novo
    blocos_a = _blocos(antigo)
    # O cabeçalho do ficheiro (comentários antes da primeira chave) substitui o padrão.
    topo: list[str] = []
    for linha in blocos_a[0]["linhas"]:
        if linha.strip() and not linha.lstrip().startswith("#"):
            break
        topo.append(linha)
    if any(linha.lstrip().startswith("#") for linha in topo):
        blocos_a[0]["linhas"] = blocos_a[0]["linhas"][len(topo):]
        while topo and not topo[-1].strip():
            topo.pop()
    else:
        topo = []
    antes: dict[tuple, list[str]] = {}  # (bloco, chave ou None = antes do cabeçalho) -> linhas
    em_linha: dict[tuple, str] = {}
    pendentes: list[str] = []
    orfaos: list[str] = []

    def guardar_pendentes(destino: tuple) -> None:
        if any(x.lstrip().startswith("#") for x in pendentes):
            antes.setdefault(destino, []).extend(x for x in pendentes if x.lstrip().startswith("#"))
        pendentes.clear()

    for b in blocos_a:
        for i, linha in enumerate(b["linhas"]):
            if i == 0 and b["cab"]:
                guardar_pendentes((b["chave"], None))
                c = _comentario_em_linha(linha)
                if c:
                    em_linha[(b["chave"], None)] = c
                continue
            if linha.lstrip().startswith("#"):
                pendentes.append(linha.strip())
                continue
            k = _chave_da_linha(linha)
            if k is None:
                continue
            guardar_pendentes((b["chave"], k))
            c = _comentario_em_linha(linha)
            if c:
                em_linha[(b["chave"], k)] = c
    fim = [x for x in pendentes if x.lstrip().startswith("#")]

    blocos_n = _blocos(novo)
    if topo:  # troca o cabeçalho padrão pelo do ficheiro
        n0 = blocos_n[0]["linhas"]
        j = 0
        while j < len(n0) and (not n0[j].strip() or n0[j].lstrip().startswith("#")):
            j += 1
        blocos_n[0]["linhas"] = topo + [""] + n0[j:]
    usados: set[tuple] = set()
    saida: list[str] = []
    for b in blocos_n:
        for i, linha in enumerate(b["linhas"]):
            if i == 0 and b["cab"]:
                alvo = (b["chave"], None)
            else:
                k = _chave_da_linha(linha)
                alvo = (b["chave"], k) if k is not None else None
            if alvo is not None:
                if alvo in antes:
                    saida.extend(antes[alvo])
                    usados.add(alvo)
                if alvo in em_linha and not _comentario_em_linha(linha):
                    linha = f"{linha}  {em_linha[alvo]}"
                    usados.add(alvo)
            saida.append(linha)
    for alvo, linhas in antes.items():
        if alvo not in usados:
            orfaos.extend(linhas)
    for alvo, c in em_linha.items():
        if alvo not in usados and alvo not in antes:
            orfaos.append(c)
    resto = orfaos + fim
    if resto:
        while saida and not saida[-1].strip():
            saida.pop()
        saida += [""] + resto
    return "\n".join(saida).rstrip() + "\n"


# --- criar a partir de uma pasta de projeto -----------------------------------------


def novo(pasta: Path, sch: Path, pcb: Path | None, fw: Path | None, nome: str | None = None) -> ConfigSim:
    pasta = pasta.resolve()
    return ConfigSim(
        caminho=pasta / f"{nome or pasta.name}{EXTENSAO}",
        nome=nome or pasta.name,
        esquematico=_rel(sch.resolve(), pasta),
        pcb=_rel(pcb.resolve(), pasta) if pcb else "",
        ligacoes="cobre" if pcb else "esquema",
        firmware=_rel(fw.resolve(), pasta) if fw else "",
    )


def encontrar(pasta: Path) -> Path | None:
    """O .pcb_sim de uma pasta de projeto, se houver só um."""
    fs = sorted(pasta.glob(f"*{EXTENSAO}"))
    return fs[0] if len(fs) == 1 else None


# --- periféricos externos -------------------------------------------------------------


def id_de(p: Periferico) -> str:
    return p.ref


def externo_de(p: Periferico, origem: str = "auto", completo: bool = False) -> dict:
    """Como um periférico externo fica escrito no .pcb_sim.

    O GPIO e o nível ativo dos periféricos encontrados vêm das ligações da placa: só
    se escrevem quando foram mudados à mão (ou com `completo`, para a janela).
    """
    d = p.detalhes
    e: dict = {"id": id_de(p), "tipo": p.tipo, "conector": p.conector or p.ref}
    if p.tipo not in ALIMENTACAO:
        g = p.gpio if p.gpio >= 0 else d.get("gpio_esquema", -1)
        if g is not None and g >= 0 and (completo or d.get("gpio_manual")):
            e["gpio"] = int(g)
        if p.ativo in ("alto", "baixo") and (completo or d.get("ativo_manual")):
            e["ativo"] = p.ativo
    if d.get("predefinicao"):
        e["predefinicao"] = str(d["predefinicao"])
    if d.get("nome") and (completo or d.get("nome") != d.get("predefinicao_nome")):
        e["nome"] = str(d["nome"])
    e["ligado"] = not d.get("desligada")  # uma saída da própria placa (o 3V3 do regulador num conector)
    e["origem"] = origem
    par = parametros_de(p)
    if not completo and d.get("predefinicao"):
        da_ficha = d.get("predefinicao_parametros") or {}
        par = {k: v for k, v in par.items() if k not in da_ficha or da_ficha[k] != v}
    if par:
        e["parametros"] = par
    return e


def parametros_de(p: Periferico) -> dict:
    d = p.detalhes
    if p.tipo in ALIMENTACAO:
        out = {"tensao_v": d.get("tensao_v")}
        if d.get("corrente_max_a") is not None:
            out["corrente_max_a"] = d["corrente_max_a"]
        if p.tipo == "bateria":
            for k in ("capacidade_mah", "carga_pct", "resistencia_ohm"):
                if d.get(k) is not None:
                    out[k] = d[k]
        return {k: v for k, v in out.items() if v is not None}
    if p.tipo == "led":
        return {"cor": d.get("cor", "verde")}
    if p.tipo == "carga":
        out = {}
        if d.get("rele"):
            out["rele"] = d["rele"]
        if d.get("carga"):
            out["carga"] = d["carga"]
        return out
    if p.tipo == "analogico":
        return {"tensao_v": float(d.get("tensao_v", 0.0)), "tensao_max_v": float(d.get("tensao_max_v", 3.3))}
    if p.tipo in I2C:
        out = {"endereco": int(d.get("endereco", I2C[p.tipo]))}
        for k in ("sda", "scl"):
            if d.get(k + "_manual"):
                out[k] = d[k]
        if p.tipo == "sensor":
            out["temperatura_c"] = float(d.get("temperatura_c", 22.0))
            out["humidade"] = float(d.get("humidade", 50.0))
        return out
    if p.tipo in ENTRADAS:
        return {"premido": bool(d.get("premido", False))} if p.tipo != "entrada" else {
            "nivel": int(d.get("nivel", 0)), **({"tensao_v": d["tensao_v"]} if d.get("tensao_v") and not d.get("tensao_suposta") else {})}
    if p.tipo == "can":
        out = {"periodicos": list(d.get("periodicos", []))}
        if d.get("descodificar"):
            out["descodificar"] = d["descodificar"]
        return out
    if p.tipo == "pre_carga":
        from .precarga import NOMES_RELES, PARAMS_NUM

        out = {k: d[k] for k in PARAMS_NUM if d.get(k) is not None and not (k == "r_pre_ohm" and d.get("r_pre_refs"))}
        for k in ("acumulador", "acumulador_menos", "entrada_pre", "veiculo", "sdc"):
            if d.get(k):
                out[k] = d[k]
        for nome in NOMES_RELES:
            for papel in ("saida", "aux"):
                if d.get(f"{papel}_{nome}"):
                    out[f"{papel}_{nome}"] = d[f"{papel}_{nome}"]
        for k in ("colados", "nao_fecham", "aux_partidos"):
            if d.get(k):
                out[k] = list(d[k])
        if d.get("f2_aberto"):
            out["f2_aberto"] = True
        return out
    return {}


def niveis_altos(nl: Netlist, amb: Ambiente) -> None:
    """Tensão do nível alto das entradas digitais de fora da placa que não a dizem (`tensao_v`). Uma entrada
    com um divisor que a alimentação do MCU não chega a pôr a 1 foi feita para um sinal da tensão de
    entrada da placa: supõe-se essa, e diz-se."""
    from .precarga import _resolve_divisor

    vio = 3.3
    fontes = [float(p.detalhes.get("tensao_v") or 0) for p in amb.perifericos if p.tipo in ("fonte", "bateria")]
    v_placa = max(fontes, default=0.0)
    supostas = []
    for p in amb.perifericos:
        if p.tipo != "entrada" or p.local != "externo" or p.detalhes.get("tensao_v") or amb.mcu is None or "." not in p.conector:
            continue
        comp, pino = _pino(nl, p.conector)
        if pino is None or not pino.net:
            continue
        buf = nl.components.get(p.detalhes.get("buffer", ""))
        ent = board._papel(buf, "entrada") if buf is not None else None
        frac = _resolve_divisor(nl, pino.net, "", ent.net, 0.0) if ent is not None and ent.net and ent.net != pino.net else (
            board.divisor(nl, amb.mcu, pino.net, comp.ref)[0])
        if frac * vio < 0.75 * vio <= frac * v_placa:
            p.detalhes["tensao_v"], p.detalhes["tensao_suposta"] = v_placa, True
            supostas.append(p.ref)
    if supostas:
        amb.avisos.append(Aviso("info", f"{', '.join(supostas)}: o divisor da placa não chega a 1 com 3,3 V; suponho que o sinal de fora é de "
                                f"{v_placa:g} V, como a alimentação (muda-se com tensao_v nos parâmetros).", supostas, "config"))


def _pino(nl: Netlist, conector: str):
    ref, _, num = conector.partition(".")
    comp = nl.components.get(ref)
    if comp is None:
        return None, None
    if not num:
        return comp, None
    return comp, comp.pins.get(num) or comp.pin_by_name(num)


def gpio_do_pino(nl: Netlist, mcu: Mcu | None, conector: str) -> tuple[int | None, str]:
    """GPIO a que chega um pino de conector (pelas ligações usadas na simulação)."""
    comp, pin = _pino(nl, conector)
    if mcu is None or pin is None or not pin.net:
        return None, pin.net if pin is not None else ""
    g, gnet, _ = board._trace_to_gpio(nl, mcu, pin.net, comp.ref)
    return g, pin.net


def aplicar(amb: Ambiente, nl: Netlist, cfg: ConfigSim | None) -> list[str]:
    """Aplica os [[externo]] do ficheiro ao ambiente. Devolve os ids retirados."""
    if cfg is None or cfg.externos is None:
        return []
    from . import perifericos

    cat = perifericos.catalogo(cfg.pasta if cfg.caminho else None)
    if any(e.get("predefinicao") for e in cfg.externos):
        for erro in cat.erros:
            _uma_vez(amb, Aviso("aviso", f"Biblioteca de periféricos: {erro}", [], "config"))
    externos = [p for p in amb.perifericos if p.local == "externo"]
    placa = [p for p in amb.perifericos if p.local != "externo"]
    auto = {id_de(p): p for p in externos}
    usados: set[str] = set()
    retirados: list[str] = []
    novos: list[Periferico] = []
    for e in cfg.externos:
        eid = str(e["id"])
        base = auto.get(eid)
        if base is not None:
            usados.add(eid)
        if not e.get("ligado", True):
            retirados.append(eid)
            if base is not None and base.tipo in ("fonte", "bateria") and base.net and not base.detalhes.get("desligada"):
                amb.sem_fonte_ok.add(base.net)  # sem tensão de propósito: não é um erro
            continue
        p = _periferico(e, base, nl, amb, cat)
        if p is not None:
            novos.append(p)
    # Periféricos que apareceram depois de o ficheiro ser guardado (ex.: placa alterada).
    for eid, p in auto.items():
        if eid not in usados:
            p.detalhes["novo"] = True
            novos.append(p)
    # Os pinos SDA/SCL de um ecrã ou sensor I2C são o barramento, não um sinal à parte.
    i2c = {p.detalhes.get(k) for p in novos if p.tipo in I2C for k in ("sda", "scl")} - {"", None}
    novos = [p for p in novos if p.tipo in I2C or p.conector not in i2c or p.tipo not in ("sinal", "led")]
    amb.perifericos = placa + novos
    return retirados


def _periferico(e: dict, base: Periferico | None, nl: Netlist, amb: Ambiente, cat=None) -> Periferico | None:
    eid = str(e["id"])
    conector = str(e.get("conector") or (base.conector if base else eid))
    ficha = _ficha(e, cat, amb, conector)
    if ficha is None and e.get("predefinicao") and not e.get("tipo"):
        return None  # sem a ficha não se sabe o tipo (o aviso já ficou)
    if ficha is not None:
        tipo, par = ficha.motor, {**ficha.parametros, **(e.get("parametros") or {})}
    else:
        tipo, par = e.get("tipo") or (base.tipo if base else "sinal"), dict(e.get("parametros") or {})
    det = dict(base.detalhes) if base is not None and base.tipo == tipo else {}
    for k in ("predefinicao", "predefinicao_nome", "predefinicao_parametros"):
        det.pop(k, None)
    if ficha is not None:
        det.update(predefinicao=ficha.id, predefinicao_nome=ficha.nome, predefinicao_parametros=dict(ficha.parametros))
        det["nome"] = ficha.nome
    if base is None or base.tipo != tipo:
        det.pop("avaria", None)
    if e.get("nome"):
        det["nome"] = str(e["nome"])
    det["manual"] = base is None or e.get("origem") == "manual"
    mudou_pino = base is not None and conector != base.conector
    if mudou_pino:
        det.pop("avaria", None)
        det.pop("gpio_esquema", None)
    if tipo in ALIMENTACAO:
        comp, pin = _pino(nl, conector)
        net = pin.net if pin is not None and pin.net else (base.net if base is not None and not mudou_pino else "")
        if not net:
            amb.avisos.append(Aviso("aviso", f"{eid}: o pino {conector} não existe na placa; a {TIPOS[tipo].lower()} não fica ligada.", [conector.split(".")[0]], "config"))
            return None
        det.pop("desligada", None)  # no ficheiro está ligada: é o utilizador que manda
        if par.get("tensao_v") is not None:
            det.pop("tensao_suposta", None)
        det.update({"net": net, "nome": det.get("nome") or (comp.value if comp else net.lstrip("/"))})
        det["tensao_v"] = float(par.get("tensao_v", det.get("tensao_v") or (3.7 if tipo == "bateria" else 5.0)))
        det["corrente_max_a"] = par.get("corrente_max_a", det.get("corrente_max_a"))
        if tipo == "bateria":
            det["capacidade_mah"] = float(par.get("capacidade_mah", det.get("capacidade_mah") or 1000))
            det["carga_pct"] = max(0.0, min(100.0, float(par.get("carga_pct", det.get("carga_pct", 100)))))
            if par.get("resistencia_ohm") is not None:
                det["resistencia_ohm"] = float(par["resistencia_ohm"])
        return Periferico(tipo, eid, -1, "", net, det, local="externo", conector=conector)

    if tipo in I2C:
        return _periferico_i2c(eid, tipo, conector, par, det, nl, amb)
    if tipo == "can":
        from . import precarga

        return precarga.periferico_can(eid, conector, par, det, amb)
    if tipo == "pre_carga":
        from . import precarga

        return precarga.periferico_pre_carga(eid, conector, par, det, nl, amb)

    # Saídas e entradas comandadas/lidas por um GPIO.
    gpio = e.get("gpio")
    net = base.net if base is not None and not mudou_pino else ""
    if gpio is None or mudou_pino:
        g, pnet = gpio_do_pino(nl, amb.mcu, conector) if "." in conector else (None, "")
        if g is None and base is not None and not mudou_pino:
            g = base.gpio
        if g is None and gpio is None:
            comp, pino = _pino(nl, conector) if conector else (None, None)
            if comp is None:
                porque = f"não há nenhum {conector.split('.')[0]} na placa" if conector else "falta o conector"
            elif "." in conector and pino is None:
                porque = f"o {comp.ref} não tem o pino {conector.partition('.')[2]}"
            else:
                porque = f"o pino {conector} não chega a nenhum GPIO do MCU"
            amb.avisos.append(
                Aviso("aviso", f"{eid}: {porque}; o {TIPOS.get(tipo, tipo).lower()} não vai mudar.", [conector.split(".")[0]], "config")
            )
        gpio = g if gpio is None else gpio
        net = net or pnet
    gpio = int(gpio) if gpio is not None else -1
    if e.get("gpio") is not None and amb.mcu is not None:
        maximo = GPIO_MAX.get(amb.mcu.familia, GPIO_MAX["stm32"] if amb.mcu.familia.startswith("stm32") else None)
        if maximo is not None and not 0 <= gpio <= maximo and gpio not in set(amb.mcu.gpio_por_pino.values()):
            raise ErroPcbSim(f"{eid}: o GPIO{gpio} não existe no {amb.mcu.modelo or amb.mcu.familia} "
                             f"(vai de 0 a {maximo}); tira o gpio para usar o do conector")
    if e.get("gpio") is not None and "." in conector:
        real, _ = gpio_do_pino(nl, amb.mcu, conector)
        if real != gpio:
            onde = f"ao GPIO{real}" if real is not None else "a nenhum GPIO"
            amb.avisos.append(
                Aviso("aviso", f"{eid}: escolheste o GPIO{gpio}, mas na placa o pino {conector} liga {onde}. A simulação usa o GPIO{gpio}.", [conector.split(".")[0]], "config")
            )
    if e.get("gpio") is not None and (base is None or mudou_pino or int(e["gpio"]) not in (base.gpio, det.get("gpio_esquema"))):
        det["gpio_manual"] = True
    if base is not None and base.gpio == -2 and gpio == det.get("gpio_esquema") and not mudou_pino:
        gpio = -2  # continua sem ligação no cobre
    herdado = base.ativo if base is not None and base.tipo == tipo and base.ativo else ("baixo" if tipo in ("botao", "interruptor") else "alto")
    ativo = e.get("ativo") or herdado
    if e.get("ativo") and (base is None or e["ativo"] != herdado):
        det["ativo_manual"] = True
    if tipo == "led":
        det["cor"] = par.get("cor", det.get("cor", "verde"))
    elif tipo == "carga":
        if par.get("rele"):
            det["rele"] = par["rele"]
        if par.get("carga"):
            det["carga"] = par["carga"]
    elif tipo in ("botao", "interruptor"):
        det["premido"] = bool(par.get("premido", False))
    elif tipo == "entrada":
        det["nivel"] = int(par.get("nivel", 0))
        if par.get("tensao_v") is not None:
            det["tensao_v"] = float(par["tensao_v"])
            det.pop("tensao_suposta", None)
    elif tipo == "analogico":
        comp_pin = _pino(nl, conector) if "." in conector else (None, None)
        if amb.mcu is not None and comp_pin[1] is not None and comp_pin[1].net:
            frac, quem = board.divisor(nl, amb.mcu, comp_pin[1].net, comp_pin[0].ref)
            if frac < 0.999:
                det["divisor"] = round(frac, 5)
                det["divisor_texto"] = quem
                det.setdefault("tensao_max_v", round(3.3 / frac, 1))
        det["tensao_max_v"] = float(par.get("tensao_max_v", det.get("tensao_max_v", 3.3)))
        det["tensao_v"] = min(float(par.get("tensao_v", det.get("tensao_v", 0.0))), det["tensao_max_v"])
        from .qemu import adc_gpio

        familia = amb.mcu.familia if amb.mcu else "esp32"
        if familia.startswith("stm32"):
            from . import renode
            from .board import nome_familia, nome_gpio

            ref = [conector.split(".")[0]]
            if familia not in renode.ADC_STM32:
                amb.avisos.append(Aviso("info", f"{eid}: o ADC do {nome_familia(familia)} ainda não chega ao firmware no Renode (só o do STM32F4); a tensão entra no circuito e no osciloscópio, mas o analogRead não a lê.", ref, "config"))
            elif gpio >= 0 and gpio not in renode.adc_gpio(familia):
                amb.avisos.append(Aviso("erro", f"{eid}: o {nome_gpio(familia, gpio)} não tem ADC1 no {nome_familia(familia)} ({renode.ADC_STM32[familia]['texto']}); o analogRead não vai ler esta tensão.", ref, "config"))
            return Periferico(tipo, eid, gpio, ativo, net, det, local="externo", conector=conector)
        adc1, adc2 = adc_gpio(familia)
        nome_fam, pinos_adc1 = ("ESP32-S3", "GPIO1-10") if familia == "esp32s3" else ("ESP32", "GPIO32-39")
        if gpio >= 0 and gpio not in adc1 + adc2:
            amb.avisos.append(Aviso("erro", f"{eid}: o GPIO{gpio} não tem ADC no {nome_fam}; o analogRead não vai ler esta tensão.", [conector.split(".")[0]], "config"))
        elif gpio in adc2:
            amb.avisos.append(Aviso("info", f"{eid}: o GPIO{gpio} é do ADC2, que não funciona com o Wi-Fi ligado. Se o firmware usar Wi-Fi, passa para um pino do ADC1 ({pinos_adc1}).", [conector.split(".")[0]], "config"))
    return Periferico(tipo, eid, gpio, ativo, net, det, local="externo", conector=conector)


def _ficha(e: dict, cat, amb: Ambiente, conector: str):
    """A ficha do catálogo que um [[externo]] usa (`predefinicao`), ou None."""
    pid = str(e.get("predefinicao") or "")
    if not pid or cat is None:
        return None
    ref = [conector.split(".")[0]]
    f = cat.get(pid)
    if f is None:
        sem = "fica sem ela" if e.get("tipo") else "não entra na simulação"
        amb.avisos.append(Aviso("erro", f"{e['id']}: não há nenhuma ficha de periférico {pid!r} (pcbsim perifericos mostra o catálogo); {sem}.", ref, "config"))
        return None
    if e.get("tipo") and e["tipo"] != f.motor:
        amb.avisos.append(Aviso("aviso", f"{e['id']}: a ficha {pid!r} é do tipo {f.motor}, não {e['tipo']}; uso o tipo {e['tipo']} sem a ficha.", ref, "config"))
        return None
    return f


_RE_SDA = re.compile(r"(^|[^A-Z])SDA($|[^A-Z])", re.I)
_RE_SCL = re.compile(r"(^|[^A-Z])SC[LK]($|[^A-Z])", re.I)


def _pino_i2c(nl: Netlist, conector: str, padrao: re.Pattern, escolhido: str | None) -> str | None:
    """Pino do conector com SDA/SCL no nome do pino ou da net (ou o escolhido à mão)."""
    if escolhido:
        return escolhido
    comp, pin = _pino(nl, conector)
    if comp is None:
        return None
    for num, p in sorted(comp.pins.items(), key=lambda kv: board._natural_ref(kv[0])):
        if padrao.search(p.name or "") or padrao.search((p.net or "").lstrip("/")):
            return f"{comp.ref}.{num}"
    return None


def _periferico_i2c(eid: str, tipo: str, conector: str, par: dict, det: dict, nl: Netlist, amb: Ambiente) -> Periferico:
    """Ecrã ou sensor I2C: só responde no firmware se SDA e SCL chegarem a GPIOs."""
    ref = conector.split(".")[0]
    det["endereco"] = int(par.get("endereco", det.get("endereco", I2C[tipo])))
    if not 0x08 <= det["endereco"] <= 0x77:
        amb.avisos.append(Aviso("erro", f"{eid}: o endereço I2C 0x{det['endereco']:02X} não é válido.", [ref], "config"))
    if tipo == "sensor":
        det["temperatura_c"] = float(par.get("temperatura_c", det.get("temperatura_c", 22.0)))
        det["humidade"] = max(0.0, min(100.0, float(par.get("humidade", det.get("humidade", 50.0)))))
    falta = []
    for linha, padrao in (("sda", _RE_SDA), ("scl", _RE_SCL)):
        det[linha + "_manual"] = bool(par.get(linha))
        pino = _pino_i2c(nl, ref, padrao, par.get(linha))
        g, net = gpio_do_pino(nl, amb.mcu, pino) if pino else (None, "")
        det[linha], det[linha + "_gpio"], det[linha + "_net"] = pino or "", g if g is not None else -1, net
        if pino is None:
            falta.append(f"o conector {ref} não tem um pino {linha.upper()} (diz qual em parametros.{linha})")
        elif g is None:
            falta.append(f"o {linha.upper()} ({pino}) não chega a nenhum GPIO")
        elif not any(board._is_rail(n) and not board.e_massa(n) for n in _vizinhas_i2c(nl, net)):
            _uma_vez(amb, Aviso("info", f"{ref}: o {linha.upper()} ({pino}, GPIO{g}) não tem pull-up na placa; confirma que o módulo ligado o tem.", [ref], "config"))
    det["avaria"] = "; ".join(falta)
    if falta:
        amb.avisos.append(Aviso("erro", f"{eid}: {'; '.join(falta)}. O firmware não o vai encontrar no I2C.", [ref], "config"))
    else:
        pinos = (det["sda_gpio"], det["scl_gpio"])
        if pinos != (21, 22):
            _uma_vez(amb, Aviso("info", f"{ref}: SDA no GPIO{pinos[0]} e SCL no GPIO{pinos[1]}; o Wire usa 21/22 por omissão, por isso o firmware tem de chamar Wire.begin({pinos[0]}, {pinos[1]}).", [ref], "config"))
    return Periferico(tipo, eid, det["sda_gpio"], "alto", det.get("sda_net", ""), det, local="externo", conector=conector)


def _uma_vez(amb: Ambiente, aviso: Aviso) -> None:
    """Vários módulos no mesmo barramento dão o mesmo aviso: fica só um."""
    if not any(a.mensagem == aviso.mensagem for a in amb.avisos):
        amb.avisos.append(aviso)


def _vizinhas_i2c(nl: Netlist, net: str) -> set[str]:
    return board._vizinhas(nl, net, "") if net else set()


def externos_atuais(amb: Ambiente, completo: bool = False) -> list[dict]:
    out = []
    for p in amb.perifericos:
        if p.local != "externo":
            continue
        e = externo_de(p, "manual" if p.detalhes.get("manual") else "auto", completo)
        if completo:
            e["_avaria"] = p.detalhes.get("avaria", "")
            e["_novo"] = bool(p.detalhes.get("novo"))
            e["_gpio_auto"] = not p.detalhes.get("gpio_manual")
            e["_ativo_auto"] = not p.detalhes.get("ativo_manual")
        out.append(e)
    return out


def externos_para_criar(amb: Ambiente, firmware: Path | None = None) -> list[dict]:
    """Os [[externo]] de um .pcb_sim novo: os encontrados, com uma só fonte ligada e,
    com o `firmware`, a direção de cada pino tirada do código.

    O cobre não diz se um pino ligado diretamente a um GPIO é uma saída ou uma
    entrada (fica `sinal`); se o código do firmware o lê (`digitalRead`, interrupção,
    gpio_config de entrada) passa a `entrada`, e com `analogRead` a `analogico`.

    Uma placa com várias entradas de alimentação (12 V no conector principal, USB, o
    3V3 da ficha de programação...) arranca com todas ligadas ao mesmo tempo, e a de
    tensão mais baixa alimenta o MCU por cima dos reguladores, que ficam sem carga.
    Fica ligada a de tensão mais alta (a entrada principal) e as que alimentam o que ela
    não alimenta (24 V para os relés e 5 V à parte para o MCU); as outras ficam no
    ficheiro com `ligado = false`, para se ligarem na janela.
    """
    from . import alimentacao

    out = externos_atuais(amb)
    if firmware is not None and Path(firmware).is_dir() and amb.mcu is not None:
        from . import pinos_firmware

        usos = pinos_firmware.analisar(firmware, amb.mcu.familia)
        por_id = {p.ref: p for p in amb.perifericos if p.local == "externo"}
        for e in out:
            p = por_id.get(e["id"])
            if p is None or p.tipo != "sinal" or p.gpio < 0 or p.detalhes.get("saida"):
                continue
            d = usos.direcao(p.gpio)
            if d == "entrada":
                e["tipo"], e["parametros"] = "entrada", {"nivel": 0}
            elif d == "analogico":
                e["tipo"], e["parametros"] = "analogico", {"tensao_v": 0.0}
    fontes = [e for e in out if e.get("tipo") in ALIMENTACAO and e.get("ligado") is not False]
    ligs = amb.energia.ligacoes if getattr(amb, "energia", None) is not None else []
    nets = {p.ref: p.net for p in amb.perifericos}
    chega: set[str] = set()
    for e in sorted(fontes, key=lambda e: -float((e.get("parametros") or {}).get("tensao_v") or 0.0)):
        net = nets.get(e["id"], "")
        novas = alimentacao.chega_a(ligs, {net})
        if chega and novas - {net} <= chega:
            e["ligado"] = False
        else:
            chega |= novas
    return out


def conectores(nl: Netlist, mcu: Mcu | None) -> list[dict]:
    """Pinos dos conectores da placa, para escolher onde ligar um periférico."""
    nl = so_montadas(nl)
    out = []
    for comp in sorted(nl.components.values(), key=lambda c: board._natural_ref(c.ref)):
        if not board._is_connector(comp):
            continue
        pinos = []
        for num, pin in sorted(comp.pins.items(), key=lambda kv: board._natural_ref(kv[0])):
            g = None
            if pin.net and mcu is not None:
                g, _, _ = board._trace_to_gpio(nl, mcu, pin.net, comp.ref)
            pinos.append({"pino": f"{comp.ref}.{num}", "nome": pin.name, "net": pin.net, "gpio": g})
        out.append({"ref": comp.ref, "valor": comp.value, "pinos": pinos})
    return out
