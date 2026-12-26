"""`pcbsim testar`: corre os cenários de uma placa com o firmware real e diz quais passam (docs/cenarios.md).

Um cenário é o estado de partida, o que muda a meio e o que se espera ver: na porta série, no CAN, nos
periféricos, nas tensões e na verificação da placa. Cada um corre num processo à parte (a libngspice só
aceita um circuito por processo), com o relógio determinístico: o mesmo cenário dá sempre o mesmo resultado.

`--avarias` estraga cópias da placa (`avarias.py`), uma avaria de cada vez, e diz as que a verificação não apanha.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from . import avarias as av

FORMATO, VERSAO = "cenarios", 1
FOLGA_S = 1e-6

CAMPOS_FICHEIRO = {"formato", "versao", "projeto", "duracao_s", "inicio", "ignorar_erros", "cenario"}
CAMPOS_CENARIO = {"nome", "duracao_s", "inicio", "entradas", "avarias", "ignorar_erros", "espera"}
QUANDO = {"aos_s", "durante_s", "entre_s", "nunca"}
# O que se espera -> os campos que o acompanham (além do quando).
TIPOS = {
    "serie": {"sequencia", "vezes"},
    "can": {"dados", "vezes"},
    "ref": {"campo", "valor", "min", "max", "contem"},
    "tensao": {"min_v", "max_v"},
    "sistema": {"vezes"},
    "aviso": set(),
}
EVENTOS = ("serie", "can", "sistema")

PANICO = re.compile(r"Guru Meditation|abort\(\) was called|Task watchdog got triggered|Stack smashing|HardFault", re.I)
ARRANQUE = re.compile(r"\brst:0x")


class ErroCenario(ValueError):
    pass


# --- ler o ficheiro ------------------------------------------------------------------------------------------


@dataclass
class Cenario:
    nome: str
    duracao_s: float
    inicio: list[str] = field(default_factory=list)
    entradas: list[str] = field(default_factory=list)
    avarias: list[str] = field(default_factory=list)
    ignorar_erros: list[str] = field(default_factory=list)
    espera: list[dict] = field(default_factory=list)

    @property
    def simula(self) -> bool:
        """Só com `aviso`, basta a verificação da placa: não se simula nada."""
        return any("aviso" not in e for e in self.espera)


def _numero(v, onde: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ErroCenario(f"{onde}: esperava um número e está {v!r}")
    return float(v)


def _textos(v, onde: str) -> list[str]:
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ErroCenario(f"{onde}: esperava uma lista de textos")
    return list(v)


def _regex(v, onde: str) -> str:
    if not isinstance(v, str) or not v:
        raise ErroCenario(f"{onde}: esperava um texto (expressão regular)")
    try:
        re.compile(v)
    except re.error as e:
        raise ErroCenario(f"{onde}: a expressão regular {v!r} não é válida ({e})") from None
    return v


def _so(d: dict, campos: set[str], onde: str) -> None:
    if mal := sorted(set(d) - campos):
        raise ErroCenario(f"{onde}: não conheço {', '.join(mal)} (há {', '.join(sorted(campos))})")


def separar_entrada(texto: str) -> tuple[str, str, float]:
    """"CAN=100#01@50@3" -> ("CAN", "100#01@50", 3.0): o tempo é o do último @."""
    ref, igual, resto = texto.partition("=")
    valor, arroba, quando = resto.rpartition("@")
    try:
        t = float(quando.replace(",", "."))
    except ValueError:
        t = -1.0
    if not (ref and igual and arroba and valor) or not 0 <= t < math.inf:
        raise ErroCenario(f"entrada {texto!r}: usa REF=valor@segundos (ex.: SW2=1@3)")
    return ref, valor, t


def _espera(e: dict, onde: str, duracao: float) -> dict:
    if not isinstance(e, dict):
        raise ErroCenario(f"{onde}: tem de ser uma tabela [[cenario.espera]]")
    tipos = [t for t in TIPOS if t in e]
    if len(tipos) != 1:
        raise ErroCenario(f"{onde}: precisa de um e um só destes campos: {', '.join(TIPOS)}")
    tipo = tipos[0]
    _so(e, {tipo} | TIPOS[tipo] | (QUANDO if tipo != "aviso" else {"nunca"}), onde)
    quando = [q for q in ("aos_s", "durante_s", "entre_s") if q in e]
    if len(quando) > 1:
        raise ErroCenario(f"{onde}: só um de aos_s, durante_s e entre_s")
    if "nunca" in e and e["nunca"] is not True:
        raise ErroCenario(f"{onde}: nunca só pode ser true")
    if "aos_s" in e:
        if tipo in EVENTOS:
            raise ErroCenario(f"{onde}: para {tipo} usa entre_s = [a, b] em vez de aos_s")
        if not 0 <= _numero(e["aos_s"], f"{onde}, aos_s") <= duracao:
            raise ErroCenario(f"{onde}: aos_s = {e['aos_s']} fica fora dos {duracao:g} s do cenário")
    for k in ("durante_s", "entre_s"):
        if k in e:
            if not isinstance(e[k], list) or len(e[k]) != 2:
                raise ErroCenario(f"{onde}: {k} tem de ser [início, fim]")
            a, b = (_numero(x, f"{onde}, {k}") for x in e[k])
            if not 0 <= a < b <= duracao:
                raise ErroCenario(f"{onde}: {k} = {e[k]} tem de caber nos {duracao:g} s do cenário")
    if "durante_s" in e and tipo in EVENTOS:
        raise ErroCenario(f"{onde}: durante_s é para valores (ref, tensao); para {tipo} usa entre_s")
    if e.get("nunca") and ("durante_s" in e or "aos_s" in e or "vezes" in e or "sequencia" in e):
        raise ErroCenario(f"{onde}: nunca só se junta a entre_s")
    if tipo in ("serie", "aviso", "sistema"):
        _regex(e[tipo], f"{onde}, {tipo}")
    elif not isinstance(e[tipo], str) or not e[tipo]:
        raise ErroCenario(f"{onde}: {tipo} tem de ser um texto")
    if "dados" in e:
        _regex(e["dados"], f"{onde}, dados")
    if "vezes" in e and (isinstance(e["vezes"], bool) or not isinstance(e["vezes"], int) or e["vezes"] < 1):
        raise ErroCenario(f"{onde}: vezes tem de ser um inteiro a partir de 1 (para zero, nunca = true)")
    if "sequencia" in e:
        _textos(e["sequencia"], f"{onde}, sequencia")
        if "vezes" in e or re.compile(e["serie"]).groups < 1:
            raise ErroCenario(f"{onde}: sequencia compara o primeiro grupo ( ) da expressão regular, e não leva vezes")
    for k in ("min", "max", "min_v", "max_v"):
        if k in e:
            _numero(e[k], f"{onde}, {k}")
    if tipo == "tensao" and "min_v" not in e and "max_v" not in e:
        raise ErroCenario(f"{onde}: falta min_v ou max_v")
    if tipo == "ref":
        if sum(("valor" in e, "contem" in e, "min" in e or "max" in e)) != 1:
            raise ErroCenario(f"{onde}: falta o que comparar: valor, contem, ou min/max (só um dos três)")
        if "contem" in e and not isinstance(e["contem"], str):
            raise ErroCenario(f"{onde}: contem tem de ser um texto")
    return dict(e)


@dataclass
class Ficheiro:
    caminho: Path
    projeto: Path
    cenarios: list[Cenario]


def ler(caminho: str | Path) -> Ficheiro:
    caminho = Path(caminho).resolve()
    try:
        doc = tomllib.loads(caminho.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ErroCenario(f"não encontrei {caminho}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ErroCenario(f"{caminho.name}: não é TOML válido ({e})") from None
    if doc.get("formato") != FORMATO:
        raise ErroCenario(f"{caminho.name}: falta formato = \"{FORMATO}\"")
    if doc.get("versao", VERSAO) != VERSAO:
        raise ErroCenario(f"{caminho.name}: versão {doc['versao']!r} desconhecida (este pcbsim lê a {VERSAO})")
    _so(doc, CAMPOS_FICHEIRO, caminho.name)
    if not isinstance(doc.get("projeto"), str):
        raise ErroCenario(f"{caminho.name}: falta projeto = \"<ficheiro>.pcb_sim\"")
    projeto = (caminho.parent / doc["projeto"]).resolve()
    if not projeto.exists():
        raise ErroCenario(f"{caminho.name}: o projeto {doc['projeto']!r} não existe")
    if not isinstance(doc.get("cenario"), list) or not doc["cenario"]:
        raise ErroCenario(f"{caminho.name}: não tem nenhum [[cenario]]")
    cenarios, nomes = [], set()
    comum = {k: _textos(doc.get(k, []), k) for k in ("inicio", "ignorar_erros")}
    for i, c in enumerate(doc["cenario"], 1):
        if not isinstance(c, dict) or not isinstance(c.get("nome"), str) or not c["nome"].strip():
            raise ErroCenario(f"{caminho.name}: o cenário n.º {i} não tem nome")
        onde = f"cenário {c['nome']!r}"
        if c["nome"] in nomes:
            raise ErroCenario(f"{onde}: há dois com este nome")
        nomes.add(c["nome"])
        _so(c, CAMPOS_CENARIO, onde)
        esperas = c.get("espera")
        if not isinstance(esperas, list) or not esperas:
            raise ErroCenario(f"{onde}: não tem nenhum [[cenario.espera]], por isso não verificava nada")
        dur = c.get("duracao_s", doc.get("duracao_s"))
        so_avisos = all(isinstance(e, dict) and "aviso" in e for e in esperas)
        if dur is None and not so_avisos:
            raise ErroCenario(f"{onde}: falta duracao_s")
        dur = _numero(dur, f"{onde}, duracao_s") if dur is not None else 0.0
        if dur <= 0 and not so_avisos:
            raise ErroCenario(f"{onde}: duracao_s tem de ser maior do que 0")
        entradas = _textos(c.get("entradas", []), f"{onde}, entradas")
        for e in entradas:
            if separar_entrada(e)[2] >= dur:
                raise ErroCenario(f"{onde}: a entrada {e!r} só mudava depois do fim ({dur:g} s)")
        proprio = _textos(c.get("inicio", []), f"{onde}, inicio")
        for e in comum["inicio"] + proprio:
            if "=" not in e:
                raise ErroCenario(f"{onde}: início {e!r}: usa REF=valor")
        avs = _textos(c.get("avarias", []), f"{onde}, avarias")
        for a in avs:
            try:
                av.ler(a)
            except av.ErroAvaria as err:
                raise ErroCenario(f"{onde}: {err}") from None
        ign = comum["ignorar_erros"] + _textos(c.get("ignorar_erros", []), f"{onde}, ignorar_erros")
        for r in ign:
            _regex(r, f"{onde}, ignorar_erros")
        cenarios.append(Cenario(c["nome"], dur, comum["inicio"] + proprio, entradas, avs, ign,
                                [_espera(e, f"{onde}, espera n.º {n}", dur) for n, e in enumerate(esperas, 1)]))
    return Ficheiro(caminho, projeto, cenarios)


def ficheiro_do_projeto(alvo: Path) -> Path:
    """Os cenários de um .pcb_sim ou de uma pasta: `<projeto>.cenarios.toml` ou `cenarios.toml` ao lado."""
    pasta = alvo if alvo.is_dir() else alvo.parent
    nomes = ([f"{alvo.stem}.cenarios.toml"] if alvo.is_file() else []) + ["cenarios.toml"]
    for n in nomes:
        if (pasta / n).exists():
            return pasta / n
    varios = sorted(pasta.glob("*.cenarios.toml")) if alvo.is_dir() else []
    if len(varios) == 1:
        return varios[0]
    raise ErroCenario(f"não há cenários para {alvo.name}: cria {pasta / nomes[0]} (formato em docs/cenarios.md)"
                      if not varios else f"há vários ficheiros de cenários em {pasta}: indica um")


# --- comparar o que aconteceu com o que se esperava ----------------------------------------------------------


def _num(v) -> str:
    return "nada" if v is None else (f"{v:.4g}".replace(".", ",") if isinstance(v, float) else str(v))


def descrever(e: dict) -> str:
    """A espera por palavras, para o relatório."""
    if "serie" in e:
        o_que = f"série /{e['serie']}/" + (f" na ordem {' → '.join(e['sequencia'])}" if "sequencia" in e else "")
    elif "can" in e:
        o_que = f"CAN {e['can']}" + (f"#/{e['dados']}/" if "dados" in e else "")
    elif "sistema" in e:
        o_que = f"simulação /{e['sistema']}/"
    elif "aviso" in e:
        o_que = f"erro da placa /{e['aviso']}/"
    else:
        quem = f"tensão em {e['tensao']}" if "tensao" in e else f"{e['ref']}.{e.get('campo', 'aceso')}"
        mn, mx = e.get("min", e.get("min_v")), e.get("max", e.get("max_v"))
        un = " V" if "tensao" in e else ""
        if "valor" in e:
            cond = f" = {_sim_nao(e['valor'])}"
        elif "contem" in e:
            cond = f" com {e['contem']!r}"
        else:
            cond = (f" ≥ {_num(mn)}{un}" if mn is not None else "") + (" e" if mn is not None and mx is not None else "") + (
                f" ≤ {_num(mx)}{un}" if mx is not None else "")
        o_que = quem + cond
    if "aos_s" in e:
        o_que += f" aos {_num(e['aos_s'])} s"
    for k, txt in (("durante_s", "sempre de"), ("entre_s", "entre")):
        if k in e:
            o_que += f" {txt} {_num(e[k][0])} {'a' if k == 'durante_s' else 'e'} {_num(e[k][1])} s"
    if "vezes" in e:
        o_que += f", {e['vezes']} vez(es)"
    return ("nunca: " if e.get("nunca") else "") + o_que


def _sim_nao(v) -> str:
    return {True: "sim", False: "não"}.get(v, repr(v)) if isinstance(v, bool) else str(v)


class Vigia:
    """Uma espera de um valor (`ref` ou `tensao`): vê-o no fim de cada passo."""

    def __init__(self, espera: dict, ler_valor):
        self.e, self._ler = espera, ler_valor
        self.vistos = self.certos = 0
        self.falhou_em: tuple[float, object] | None = None  # a primeira vez que não bateu certo
        self.certo_em: tuple[float, object] | None = None
        self.menor = self.maior = self.ultimo = None
        self.feito = False

    def certo(self, v) -> bool:
        e = self.e
        if v is None:
            return False
        if "valor" in e:
            q = e["valor"]
            if isinstance(v, bool) or isinstance(q, bool):
                return type(v) is type(q) and v == q
            if isinstance(q, (int, float)) and isinstance(v, (int, float)):
                return math.isclose(v, q, rel_tol=1e-9, abs_tol=1e-9)
            return v == q
        if "contem" in e:
            return e["contem"] in str(v)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        mn, mx = e.get("min", e.get("min_v")), e.get("max", e.get("max_v"))
        return (mn is None or v >= mn) and (mx is None or v <= mx)

    def passo(self, t: float) -> None:
        e = self.e
        if self.feito:
            return
        if "aos_s" in e:
            if t < e["aos_s"] - FOLGA_S:
                return
            self.feito = True
        else:
            a, b = e.get("durante_s") or e.get("entre_s") or (0.0, math.inf)
            if not a - FOLGA_S <= t <= b + FOLGA_S:
                return
        v = self._ler()
        self.vistos += 1
        self.ultimo = v
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            self.menor = v if self.menor is None else min(self.menor, v)
            self.maior = v if self.maior is None else max(self.maior, v)
        if self.certo(v):
            self.certos += 1
            self.certo_em = self.certo_em or (t, v)
        elif self.falhou_em is None:
            self.falhou_em = (t, v)

    def resultado(self) -> tuple[bool, str]:
        e = self.e
        if not self.vistos:
            return False, "a simulação não chegou a esse instante"
        gama = f"; andou entre {_num(self.menor)} e {_num(self.maior)}" if self.menor is not None and self.menor != self.maior else ""
        if e.get("nunca"):
            return self.certos == 0, "" if not self.certos else f"aconteceu aos {_num(self.certo_em[0])} s ({self._v(self.certo_em[1])})"
        if "durante_s" in e or "aos_s" in e:
            ok = self.falhou_em is None
            return ok, "" if ok else f"aos {_num(self.falhou_em[0])} s estava {self._v(self.falhou_em[1])}{gama}"
        return self.certos > 0, "" if self.certos else f"nunca; no fim estava {self._v(self.ultimo)}{gama}"

    @staticmethod
    def _v(v) -> str:
        return "sem tensão definida" if v is None else _sim_nao(v) if isinstance(v, bool) else _num(v)


def ver_eventos(e: dict, eventos: list[tuple[float, str, str]]) -> tuple[bool, str]:
    """Uma espera de acontecimentos: `eventos` = [(t, texto, dados)] (linhas da série, tramas ou estados)."""
    a, b = e.get("entre_s", (0.0, math.inf))
    if "can" in e:
        quer = int(e["can"], 16)
        padrao = re.compile(e.get("dados", ""), re.I)
        certos = [(t, f"{i}#{d}", None) for t, i, d in eventos if int(i, 16) == quer and padrao.search(d)]
    else:
        padrao = re.compile(e.get("serie") or e.get("sistema"))
        certos = [(t, x, m) for t, x, _ in eventos if (m := padrao.search(x))]
    dentro = [c for c in certos if a - FOLGA_S <= c[0] <= b + FOLGA_S]
    if e.get("nunca"):
        return not dentro, "" if not dentro else f"apareceu aos {_num(dentro[0][0])} s: {dentro[0][1]}"
    if "sequencia" in e:
        visto = [m.group(1) or "" for _, _, m in dentro]
        return visto == e["sequencia"], "" if visto == e["sequencia"] else f"foi {' → '.join(visto) or 'nenhuma'}"
    if "vezes" in e:
        ok = len(dentro) == e["vezes"]
        return ok, "" if ok else f"foram {len(dentro)}"
    if dentro:
        return True, ""
    if certos:
        return False, "só apareceu aos " + ", ".join(_num(c[0]) for c in certos[:5]) + " s"
    return False, "nunca apareceu"


# --- correr um cenário (num processo próprio) ----------------------------------------------------------------


def _ler_projeto(projeto: Path, sem_cli: bool):
    from . import cli, kicad

    cfg, sch, pcb, fw, usar = cli.carregar_projeto(projeto)
    return cfg, sch, pcb, fw, usar, kicad.load(sch, use_kicad_cli=False if sem_cli else None)


def _com_avarias(avarias: list[str], cfg, sch, pcb, usar, nl, pasta: Path, sem_cli: bool, cb=None, externos=None):
    """(Placa estragada, netlist dela, ambiente)."""
    from . import cli, kicad

    if any(av.ler(a)[0] == "tensao" for a in avarias) and externos is None:
        def externos():
            from . import projeto_sim

            return projeto_sim.externos_atuais(cli._build(copy.deepcopy(nl), sch, usar, cfg, pcb)[0])
    if usar is False and any(av.ler(a)[0] == "cortar" for a in avarias):
        raise av.ErroAvaria("a simulação deste projeto não usa o cobre (ligacoes = \"esquema\"): cortar uma pista não mudava nada")
    placa = av.aplicar(avarias, cfg, sch, pcb, pasta, nl=nl, cb=cb, externos=externos)
    novo = kicad.load(placa.sch, use_kicad_cli=False if sem_cli else None) if any(av.ler(a)[0] == "valor" for a in avarias) else copy.deepcopy(nl)
    amb = cli._build(novo, placa.sch, usar, placa.cfg, placa.pcb)[0]
    return placa, amb


def _provar_entradas(amb, c: Cenario) -> None:
    """Experimenta cada entrada numa cópia dos modelos: uma que a placa não aceita dava um cenário que não testa nada."""
    from . import cli
    from .sim import CanModel, InputModel, pinos_sem_firmware, make_model

    modelos = [make_model(copy.deepcopy(p)) for p in amb.perifericos] + pinos_sem_firmware(amb)
    falsa = SimpleNamespace(models=modelos)
    ordem = [(e.partition("=")[0], e.partition("=")[2], -1.0) for e in c.inicio] + sorted(map(separar_entrada, c.entradas), key=lambda x: x[2])
    for ref, texto, t in ordem:
        onde = f"{ref}={texto}" + (f"@{t:g}" if t >= 0 else "")
        try:
            v = cli.valor_da_entrada(falsa, ref, texto)
            m = next(m for m in modelos if m.p.ref == ref and hasattr(m, "set") or m.p.ref == ref and m.p.tipo == "bateria")
            if isinstance(m, CanModel) and str(v).lower() in ("ligado", "desligado") or m.p.tipo == "bateria":
                continue
            if isinstance(m, InputModel) and not m.analogico and texto.strip() not in ("0", "1", "false", "true", "solto", "premido"):
                raise ErroCenario("o valor tem de ser 0 ou 1")
            m.set(v)
            if isinstance(m, InputModel) and m.analogico and abs(m.tensao - v) > 1e-3:
                raise ErroCenario(f"esta entrada vai de 0 a {float(m.p.detalhes.get('tensao_max_v', 3.3)):g} V")
        except SystemExit as err:
            raise ErroCenario(str(err).removeprefix("--entrada: ")) from None
        except (ValueError, TypeError, AttributeError) as err:
            raise ErroCenario(f"entrada {onde}: {err}") from None


def _campo(cartao: dict, campo: str):
    """`reles.air_mais` no cartão de um periférico; KeyError se não existir."""
    v = cartao
    for k in campo.split("."):
        v = v[k]
    return v


def _simulacao(amb, cfg, flash: Path | None, rapido: bool, passo_ms: float | None):
    """A simulação como o `pcbsim simular` a faz: sem MCU, sem firmware ou com firmware."""
    from . import cli, qemu
    from .sim import Simulacao

    if amb.mcu is None or flash is None:
        return Simulacao(amb, None, nome=cfg.nome, passo_s=(passo_ms or cli.PASSO_SEM_MCU_MS) / 1000, sem_firmware=amb.mcu is not None)
    if not amb.mcu.familia.startswith("stm32") and not qemu.tem_relogio(qemu.find_qemu()):
        raise ErroCenario("este QEMU não tem o relógio por passos do pcbsim: corre `pcbsim instalar-qemu --compilar`")
    return Simulacao(amb, flash, nome=cfg.nome, passo_s=(passo_ms or cli.passo_automatico_ms(amb)) / 1000, icount=not rapido)


def correr_cenario(projeto: Path, c: Cenario, flash: Path | None, *, rapido: bool = False, passo_ms: float | None = None,
                   sem_cli: bool = False, registo=None) -> dict:
    """Corre um cenário até ao fim. {"passou", "falhas", "notas", "esperas": [{"texto", "passou", "porque"}]}."""
    diz = registo or (lambda x: None)
    falhas: list[str] = []
    notas: list[str] = []
    esperas: list[dict] = []

    def fim(simulado: float = 0.0) -> dict:
        return {"nome": c.nome, "passou": not falhas and all(e["passou"] for e in esperas), "falhas": falhas, "notas": notas,
                "esperas": esperas, "simulado_s": round(simulado, 3)}

    with tempfile.TemporaryDirectory(prefix="pcbsim-cen-") as tmp:
        cfg, sch, pcb, _, usar, nl = _ler_projeto(projeto, sem_cli)
        from . import cli

        if c.avarias:
            placa, amb = _com_avarias(c.avarias, cfg, sch, pcb, usar, nl, Path(tmp) / "placa", sem_cli)
            for x in placa.feito:
                notas.append(f"avaria: {x}")
                diz(f"avaria: {x}")
            cfg = placa.cfg
        else:
            amb = cli._build(nl, sch, usar, cfg, pcb)[0]
        erros = [a.mensagem for a in amb.avisos if a.gravidade == "erro"]
        for x in erros:
            diz(f"erro da placa: {x}")
        quer_erros = [re.compile(e["aviso"]) for e in c.espera if "aviso" in e and not e.get("nunca")]
        for e in c.espera:
            if "aviso" in e:
                achou = [x for x in erros if re.search(e["aviso"], x)]
                ok = bool(achou) != bool(e.get("nunca"))
                esperas.append({"texto": descrever(e), "passou": ok, "porque": "" if ok else (achou[0] if achou else (
                    "os erros foram: " + " | ".join(erros) if erros else "a placa não deu erro nenhum"))})
        ignora = [re.compile(r) for r in c.ignorar_erros]
        if not c.avarias:  # com uma avaria de propósito, os erros da placa são o esperado
            falhas += [f"erro da placa: {x}" for x in erros if not any(r.search(x) for r in ignora + quer_erros)]
        if not c.simula:
            return fim()
        if amb.mcu is None and not cli.so_circuito(amb):
            raise ErroCenario("esta placa não tem nada que se simule (nem MCU, nem LEDs, relés ou interruptores)")
        if flash is not None:  # o firmware pode escrever na flash: cada cenário começa com a sua
            copia = Path(tmp) / Path(flash).name
            copia.write_bytes(Path(flash).read_bytes())
            m4 = Path(flash).with_name("cm4.elf")
            if m4.exists() and m4 != Path(flash):
                (Path(tmp) / m4.name).write_bytes(m4.read_bytes())
            flash = copia
        if flash is not None or amb.mcu is None:
            pass
        else:
            notas.append("sem firmware: os pinos do MCU só mudam com as entradas do cenário")
        _provar_entradas(amb, c)
        return _correr(amb, cfg, c, flash, rapido, passo_ms, falhas, notas, esperas, ignora, fim, diz)


def _correr(amb, cfg, c, flash, rapido, passo_ms, falhas, notas, esperas, ignora, fim, diz) -> dict:
    from . import cli

    sim = _simulacao(amb, cfg, flash, rapido, passo_ms)
    serie: list[tuple[float, str, str]] = []
    tramas: list[tuple[float, str, str]] = []
    estados: list[tuple[float, str, str]] = []
    vigias: list[Vigia | None] = []
    nets = []
    for e in c.espera:
        if "ref" in e:
            m = next((m for m in sim.models if m.p.ref == e["ref"]), None)
            if m is None:
                raise ErroCenario(f"não há {e['ref']} nesta placa (há {', '.join(sorted(m.p.ref for m in sim.models))})")
            campo = e.get("campo", "aceso")
            try:
                _campo(m.card(), campo)
            except (KeyError, TypeError, IndexError):
                raise ErroCenario(f"{e['ref']} não tem o campo {campo} (tem {', '.join(sorted(m.card()))})") from None

            def ler_valor(ref=e["ref"], campo=campo):
                m = next(m for m in sim.models if m.p.ref == ref)
                try:
                    return _campo(m.card(), campo)
                except (KeyError, TypeError, IndexError):
                    return None

            vigias.append(Vigia(e, ler_valor))
        elif "tensao" in e:
            ponta = sim.ponta_v(e["tensao"])
            if ponta is None:
                raise ErroCenario(f"não há a net {e['tensao']} no circuito desta placa")
            nets.append(ponta)
            vigias.append(Vigia(e, lambda p=ponta: sim.tensao_da_net(p)))
        else:
            if "can" in e:
                if not any(m.p.tipo == "can" for m in sim.models):
                    raise ErroCenario("espera uma mensagem CAN, mas a placa não tem um nó CAN ([[externo]] do tipo can)")
                try:
                    int(e["can"], 16)
                except ValueError:
                    raise ErroCenario(f"CAN {e['can']!r}: o ID escreve-se em hexadecimal (ex.: 101)") from None
            vigias.append(None)

    def ouvir(ev):
        d = ev.dados
        if ev.tipo == "serie":
            serie.append((ev.t, d["linha"], ""))
            diz(f"[{ev.t:8.3f}] série: {d['linha']}")
        elif ev.tipo == "sistema":
            estados.append((ev.t, f"{d.get('estado', '')}: {d.get('motivo', '')}", "aviso" if d.get("aviso") else ""))
            diz(f"[{ev.t:8.3f}] {d.get('estado', '')}: {d.get('motivo', '')}")
        elif ev.tipo == "periferico" and not d.get("i2c") and d.get("tipo") not in ("fonte", "bateria"):
            diz(f"[{ev.t:8.3f}] {d['ref']} {d['texto']}")

    erro_vigia: list[str] = []

    def passo(t: float):
        try:
            for v in vigias:
                if v is not None:
                    v.passo(t)
        except Exception as err:  # noqa: BLE001 — sem isto a falha parava o relógio em silêncio
            if not erro_vigia:
                erro_vigia.append(f"não consegui ler o que se esperava ({type(err).__name__}: {err})")

    sim.listeners.append(ouvir)
    sim.ao_passo.append(passo)
    sim.ao_can.append(tramas.extend)
    for e in c.inicio:
        ref, _, texto = e.partition("=")
        if not sim.entrada(ref, cli.valor_da_entrada(sim, ref, texto)):
            raise ErroCenario(f"a placa não aceita {e} no início")
    cli.agendar_entradas(sim, c.entradas)
    if nets:
        sim.seguir(sorted(set(nets)))
    sim.limitar(c.duracao_s)
    if amb.alimentacao:
        falhas.append(f"a placa não arranca: {amb.alimentacao}")
        esperas += [{"texto": descrever(e), "passou": False, "porque": "a placa não arranca"} for e in c.espera if "aviso" not in e]
        return fim()
    com_spice = sim._quer_tempo()
    if not com_spice:
        notas.append(f"circuito só em DC, sem o ngspice ({sim._tempo_erro or 'não disponível'})")
    try:
        sim.start()
        sim.wait(c.duracao_s)
        t_fim = sim.tempo()
        vivo = sim.runner.running()
        if vivo and tramas is not None and any(m.p.tipo == "can" for m in sim.models) and sim.runner.can:
            sim._ler_can()  # as mensagens do último décimo de segundo
        caiu_spice = com_spice and not sim._tempo_spice
    finally:
        sim.stop()

    def ignorado(x: str) -> bool:
        return any(r.search(x) for r in ignora) or any("sistema" in e and not e.get("nunca") and re.search(e["sistema"], x) for e in c.espera)

    problemas = list(erro_vigia)
    if sim.erro:
        problemas.append(sim.erro)
    if not vivo or t_fim < c.duracao_s - 1e-6:
        fim_qemu = " | ".join(getattr(sim.runner, "stderr_tail", [])[-3:])
        problemas.append(f"a simulação parou aos {_num(t_fim)} s" + (f": {fim_qemu}" if fim_qemu else ""))
    for t, x, aviso in estados:
        estado = x.partition(":")[0]
        if estado in ("erro na simulação", "entrada recusada", "brownout", "em reset"):
            problemas.append(f"aos {_num(t)} s, {x}")
        elif aviso and not (estado == "circuito no tempo" and caiu_spice):
            notas.append(x)
    if caiu_spice:
        problemas.append(f"o ngspice parou a meio ({sim._tempo_erro}): o resto da corrida foi só em DC")
    problemas += [f"o firmware rebentou aos {_num(t)} s: {x}" for t, x, _ in serie if PANICO.search(x)]
    arranques = [t for t, x, _ in serie if ARRANQUE.search(x)]
    if len(arranques) > 1 and not any(m.p.tipo == "reset" and any(e.startswith(f"{m.p.ref}=") for e in c.entradas) for m in sim.models):
        problemas.append(f"o MCU reiniciou a meio (arrancou {len(arranques)} vezes; a segunda aos {_num(arranques[1])} s)")
    falhas += [p for p in dict.fromkeys(problemas) if not ignorado(p)]
    for e, v in zip(c.espera, vigias):
        if "aviso" in e:
            continue
        ok, porque = v.resultado() if v is not None else ver_eventos(e, serie if "serie" in e else tramas if "can" in e else estados)
        esperas.append({"texto": descrever(e), "passou": ok, "porque": porque})
    notas[:] = dict.fromkeys(notas)
    return fim(t_fim)


# --- o varrimento de avarias ---------------------------------------------------------------------------------

FATORES_TENSAO = (1.5, 2, 3, 5, 10)
FATORES_R = (100, 0.01)
_VALOR_UN = re.compile(r"-?\d+(?:[.,]\d+)?(?=\s?(?:[kMmµun]?(?:V|A|W|Ω)|%|°C|s\b|ms\b|mm\b))")


def _chave(a) -> tuple:
    """Um aviso sem as medidas que ele traz: o mesmo aviso com outra corrente não é novo."""
    return a.gravidade, tuple(sorted(a.refs)), _VALOR_UN.sub("#", a.mensagem)


def _r_texto(ohm: float) -> str:
    for f, s in ((1e6, "M"), (1e3, "k")):
        if ohm >= f:
            return f"{ohm / f:g}{s}"
    return f"{ohm:g}"


def _sem_maximo(amb, avaria: str) -> str:
    """Porque é que uma sobretensão não deu nada: as peças nessa net sem o máximo absoluto na ficha."""
    ref = av.ler(avaria)[1]
    net = next((p.net for p in amb.perifericos if p.ref == ref), "")
    refs = sorted({c.ref for c, _ in amb.dc.nl.members(net) if not c.ref.startswith(("J", "H", "TP"))
                   and (r := amb.bib.identificar(c)) is not None and r.tipo not in ("conector", "resistencia", "condensador")
                   and not any(r.limite(k) for k in ("v_max_alim_v", "v_max_entrada_v", "v_max_bobina"))}) if net else []
    return f"sem tensão máxima na ficha: {', '.join(refs)}" if refs else "nenhuma peça desta net tem uma tensão máxima para comparar"


def lista_de_avarias(projeto: Path, sem_cli: bool = False) -> dict:
    """As avarias a experimentar nesta placa e os erros que ela dá sem nenhuma."""
    from . import biblioteca, cli, cobre

    cfg, sch, pcb, _, usar, nl = _ler_projeto(projeto, sem_cli)
    amb, _, pcb_usada, usada = cli._build(copy.deepcopy(nl), sch, usar, cfg, pcb)
    grupos: list[dict] = []
    if usar and pcb_usada is not None:
        cb = cobre.load_copper(pcb_usada)
        grupos += [{"tipo": "pista", "nome": f"cortar {n.lstrip('/')}", "avarias": [f"cortar {n}"]} for n in av.nets_cortaveis(nl, cb)]
    for p in amb.perifericos:
        if p.tipo in ("fonte", "bateria") and p.local == "externo" and not p.detalhes.get("desligada") and p.detalhes.get("tensao_v"):
            v = float(p.detalhes["tensao_v"])
            grupos.append({"tipo": "tensao", "nome": f"sobretensão em {p.ref} ({v:g} V)".replace(".", ","),
                           "avarias": [f"tensao {p.ref} = {v * f:g}" for f in FATORES_TENSAO]})
            grupos.append({"tipo": "tensao", "nome": f"{p.ref} ao contrário", "avarias": [f"tensao {p.ref} = {-v:g}"]})
    for ref, comp in sorted(usada.components.items(), key=lambda x: biblioteca._natural(x[0])):
        if amb.bib.tipo(comp) != "resistencia" or biblioteca.nao_montado(comp) or not any(p.net for p in comp.pins.values()):
            continue
        r = biblioteca.valor_de(comp, "R")
        if r:
            grupos += [{"tipo": "valor", "nome": f"{ref} de {comp.value} para {_r_texto(r * f)}", "avarias": [f"valor {ref} = {_r_texto(r * f)}"]}
                       for f in FATORES_R]
    return {"grupos": grupos, "erros": [a.mensagem for a in amb.avisos if a.gravidade == "erro"]}


def provar_avarias(projeto: Path, grupos: list[dict], sem_cli: bool = False) -> list[dict]:
    """Para cada grupo, experimenta as avarias por ordem até uma dar um erro que a placa sã não dava."""
    from . import cli, cobre, projeto_sim

    cfg, sch, pcb, _, usar, nl = _ler_projeto(projeto, sem_cli)
    amb, _, pcb_usada, _ = cli._build(copy.deepcopy(nl), sch, usar, cfg, pcb)
    antes = {_chave(a) for a in amb.avisos}
    externos = projeto_sim.externos_atuais(amb)
    cb = cobre.load_copper(pcb_usada) if any(g["tipo"] == "pista" for g in grupos) else None
    out = []
    for g in grupos:
        r = {**g, "resultado": "nada", "mensagem": "", "feito": ""}
        for avaria in g["avarias"]:
            with tempfile.TemporaryDirectory(prefix="pcbsim-av-") as tmp:
                try:
                    placa, mau = _com_avarias([avaria], cfg, sch, pcb_usada, usar, nl, Path(tmp), sem_cli, cb, lambda: externos)
                except av.ErroAvaria as e:
                    r.update(resultado="sem corte" if "nenhum corte" in str(e) else "impossível", mensagem=str(e))
                    continue
                novos = [a for a in mau.avisos if _chave(a) not in antes]
            erros = [a for a in novos if a.gravidade == "erro"]
            avisos = [a for a in novos if a.gravidade == "aviso"]
            if erros:
                r.update(resultado="erro", mensagem=erros[0].mensagem, feito="; ".join(placa.feito))
                break
            if avisos:
                r.update(resultado="aviso", mensagem=avisos[0].mensagem, feito="; ".join(placa.feito))
            elif r["resultado"] != "aviso" and g["tipo"] == "tensao":
                r.update(resultado="nada", mensagem=_sem_maximo(amb, avaria), feito="; ".join(placa.feito))
            elif r["resultado"] != "aviso":
                r.update(resultado="nada", mensagem="", feito="; ".join(placa.feito))
        out.append(r)
    return out


# --- processos à parte ---------------------------------------------------------------------------------------


def _filho(pedido: dict, registo: Path | None = None) -> dict:
    """Corre `pcbsim testar --interno` com este pedido e devolve a resposta dele."""
    with tempfile.TemporaryDirectory(prefix="pcbsim-testar-") as tmp:
        ent, sai = Path(tmp) / "pedido.json", Path(tmp) / "resposta.json"
        ent.write_text(json.dumps({**pedido, "registo": str(registo) if registo else ""}), encoding="utf-8")
        r = subprocess.run([sys.executable, "-m", "pcbsim", "testar", "--interno", str(ent), str(sai)],
                           capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
        if not sai.exists():
            fim = " | ".join((r.stderr or r.stdout).strip().splitlines()[-3:])
            return {"erro": f"o processo acabou com o código {r.returncode}: {fim}"}
        return json.loads(sai.read_text(encoding="utf-8"))


def interno(entrada: str, saida: str) -> int:
    """O lado de lá do `_filho`."""
    p = json.loads(Path(entrada).read_text(encoding="utf-8"))
    projeto = Path(p["projeto"])
    reg = open(p["registo"], "w", encoding="utf-8") if p.get("registo") else None

    def diz(x: str) -> None:
        if reg:
            reg.write(x + "\n")
            reg.flush()

    try:
        if p["fazer"] == "lista":
            r = lista_de_avarias(projeto, p["sem_cli"])
        elif p["fazer"] == "avarias":
            r = {"grupos": provar_avarias(projeto, p["grupos"], p["sem_cli"])}
        else:
            r = correr_cenario(projeto, Cenario(**p["cenario"]), Path(p["flash"]) if p["flash"] else None, rapido=p["rapido"],
                               passo_ms=p["passo_ms"], sem_cli=p["sem_cli"], registo=diz)
    except (Exception, SystemExit) as e:  # noqa: BLE001 — vai para o relatório de quem chamou
        r = {"erro": str(e) if isinstance(e, (ErroCenario, av.ErroAvaria, SystemExit)) else f"{type(e).__name__}: {e}"}
        import traceback

        diz(traceback.format_exc())
    finally:
        if reg:
            reg.close()
    tmp = Path(saida).with_suffix(".tmp")
    tmp.write_text(json.dumps(r, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, saida)
    sys.stdout.flush()
    os._exit(0)  # o fio da libngspice não pode prender o fim do processo


def _processos(pedido: int | None) -> int:
    return pedido or max(1, (os.cpu_count() or 2) // 2)


def _nome_ficheiro(n: int, nome: str) -> str:
    return f"{n:02d}-" + (re.sub(r"[^\w-]+", "-", nome).strip("-").lower()[:60] or "cenario") + ".log"


def _segundos(s: float) -> str:
    return f"{s:.1f} s".replace(".", ",") if s < 60 else f"{int(s) // 60} min {int(s) % 60:02d} s"


# --- o comando -----------------------------------------------------------------------------------------------


def comando(args) -> int:
    if args.interno:
        return interno(*args.interno)
    if not args.alvo:
        raise SystemExit("Indica o ficheiro de cenários (.toml), o .pcb_sim ou a pasta do projeto.")
    alvo = Path(args.alvo).resolve()
    try:
        if args.avarias:
            return _varrer(ler(alvo).projeto if alvo.suffix == ".toml" else alvo, args)
        return _cenarios(ler(alvo if alvo.suffix == ".toml" else ficheiro_do_projeto(alvo)), args)
    except ErroCenario as e:
        print(f"Erro: {e}", file=sys.stderr)
        return 1


def _firmware(f: Ficheiro, args) -> Path | None:
    """A imagem do firmware, compilada uma vez para todos os cenários (None: sem firmware ou sem MCU)."""
    from . import cli, qemu

    cfg, sch, pcb, fw, usar, nl = _ler_projeto(f.projeto, args.sem_kicad_cli)
    amb = cli._build(nl, sch, usar, cfg, pcb)[0]
    if amb.mcu is None or not amb.mcu.corre:
        return None
    imagem, compilar = cli.escolher_firmware(cfg, fw, args.flash)
    if imagem is None and compilar is None:
        return None
    if not amb.mcu.familia.startswith("stm32") and (aviso := qemu.aviso_patch(qemu.find_qemu())):
        print(f"Aviso: {aviso}")
    work = cfg.pasta / ".pcbsim"
    work.mkdir(exist_ok=True)
    return Path(imagem or cli._build_flash(compilar, cfg.env or None, work, amb.mcu.familia)).resolve()


def _cenarios(f: Ficheiro, args) -> int:
    quero = [c for c in f.cenarios if not args.cenario or any(q.lower() in c.nome.lower() for q in args.cenario)]
    if not quero:
        raise ErroCenario(f"nenhum cenário com {', '.join(args.cenario)} no nome (há {', '.join(c.nome for c in f.cenarios)})")
    flash = _firmware(f, args) if any(c.simula for c in quero) else None
    logs = (f.projeto if f.projeto.is_dir() else f.projeto.parent) / ".pcbsim" / "testar"
    logs.mkdir(parents=True, exist_ok=True)
    n = min(_processos(args.processos), len(quero))
    print(f"{len(quero)} cenário(s) de {f.caminho.name}, {n} de cada vez" + (
        ", sem icount (os tempos podem mudar um pouco de corrida para corrida)." if args.rapido else "."))
    t0 = time.monotonic()
    resultados: dict[str, dict] = {}

    def correr(i_c):
        i, c = i_c
        t = time.monotonic()
        r = _filho({"fazer": "cenario", "projeto": str(f.projeto), "cenario": c.__dict__, "flash": str(flash or ""),
                    "rapido": args.rapido, "passo_ms": args.passo_ms, "sem_cli": args.sem_kicad_cli}, logs / _nome_ficheiro(i, c.nome))
        if "erro" in r:
            r = {"nome": c.nome, "passou": False, "falhas": [r["erro"]], "notas": [], "esperas": [], "simulado_s": 0.0}
        return c, {**r, "real_s": round(time.monotonic() - t, 1), "registo": str(logs / _nome_ficheiro(i, c.nome))}

    with ThreadPoolExecutor(n) as ex:
        for fut in as_completed([ex.submit(correr, x) for x in enumerate(quero, 1)]):
            c, r = fut.result()
            resultados[c.nome] = r
            _mostrar(r, args.detalhes)
    por_ordem = [resultados[c.nome] for c in quero]
    maus = [r["nome"] for r in por_ordem if not r["passou"]]
    print(f"\n{len(quero) - len(maus)} de {len(quero)} passaram em {_segundos(time.monotonic() - t0)}."
          + (f" Falharam: {'; '.join(maus)}." if maus else ""))
    print(f"Registo de cada corrida em {logs}")
    if args.json:
        Path(args.json).write_text(json.dumps({"ficheiro": str(f.caminho), "cenarios": por_ordem}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 1 if maus else 0


def _mostrar(r: dict, detalhes: bool) -> None:
    print(f"{'PASSA' if r['passou'] else 'FALHA'}  {r['nome']}  ({_segundos(r['simulado_s'])} simulados em {_segundos(r['real_s'])})")
    for x in r["falhas"]:
        print(f"       ✗ {x}")
    for e in r["esperas"]:
        if not e["passou"] or detalhes:
            print(f"       {'✓' if e['passou'] else '✗'} {e['texto']}" + (f" — {e['porque']}" if e["porque"] else ""))
    if detalhes or not r["passou"]:
        for x in r["notas"]:
            print(f"       · {x}")
    sys.stdout.flush()


def _varrer(projeto: Path, args) -> int:
    t0 = time.monotonic()
    base = {"projeto": str(projeto), "sem_cli": args.sem_kicad_cli}
    r = _filho({"fazer": "lista", **base})
    if "erro" in r:
        raise ErroCenario(r["erro"])
    grupos = r["grupos"]
    if r["erros"]:
        print(f"A placa já dá {len(r['erros'])} erro(s) sem avarias (só contam erros novos):")
        for x in r["erros"]:
            print(f"  {x}")
    else:
        print("A placa, sem avarias, não dá erros.")
    if not grupos:
        raise ErroCenario("não há nada para avariar nesta placa (sem PCB, fontes nem resistências)")
    n = _processos(args.processos)
    tam = max(1, min(10, math.ceil(len(grupos) / (n * 3))))
    lotes = [grupos[i:i + tam] for i in range(0, len(grupos), tam)]
    print(f"{len(grupos)} avarias, uma de cada vez, em {min(n, len(lotes))} processos.")
    sys.stdout.flush()
    with ThreadPoolExecutor(n) as ex:
        partes = list(ex.map(lambda g: _filho({"fazer": "avarias", "grupos": g, **base}), lotes))
    feitos = [x for p, g in zip(partes, lotes) for x in (p.get("grupos") or [{**a, "resultado": "impossível", "mensagem": p["erro"], "feito": ""} for a in g])]
    falhou = False
    for tipo, titulo in (("pista", "Pistas cortadas"), ("tensao", "Tensão errada"), ("valor", "Resistências com o valor ×100 e ÷100")):
        do_tipo = [x for x in feitos if x["tipo"] == tipo]
        if not do_tipo:
            continue
        conta = lambda q: sum(x["resultado"] == q for x in do_tipo)  # noqa: B023, E731
        print(f"\n{titulo}: {len(do_tipo)} · com erro {conta('erro')} · só com aviso {conta('aviso')} · sem sinal {conta('nada')}"
              + (f" · sem onde cortar {conta('sem corte')}" if conta("sem corte") else "")
              + (f" · por fazer {conta('impossível')}" if conta("impossível") else ""))
        for x in do_tipo:
            if x["resultado"] in ("nada", "impossível", "sem corte") or args.detalhes or x["resultado"] == "aviso" and tipo != "valor":
                print(f"  {x['resultado']:>10}  {x['nome']}" + (f" ({x['feito']})" if x["feito"] else "") + (f": {x['mensagem']}" if x["mensagem"] else ""))
        # Um valor trocado pode deixar a placa a funcionar: isso vê-se nos cenários, não é uma falha da verificação.
        falhou |= any(x["resultado"] == "impossível" or tipo != "valor" and x["resultado"] == "nada" for x in do_tipo)
    print(f"\n{'Há avarias que a verificação não apanha' if falhou else 'Todas as pistas cortadas e tensões erradas foram apanhadas'}"
          f" ({_segundos(time.monotonic() - t0)}).")
    if args.json:
        Path(args.json).write_text(json.dumps({"projeto": str(projeto), "erros_sem_avarias": r["erros"], "avarias": feitos}, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return 1 if falhou else 0
