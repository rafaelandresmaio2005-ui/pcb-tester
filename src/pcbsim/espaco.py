"""Espaço de trabalho do pcbsim: a lista dos projetos que a app gere.

    ~/.pcbsim/espaco.json                 índice (projetos, recentes, preferências)
    ~/.pcbsim/miniaturas/<id>.svg         miniatura de cada placa (cache)
    ~/Documents/pcbsim-placas/<id>/       pasta de cada projeto importado do KiCad:
        <id>.pcb_sim                      o projeto de simulação
        .pcbsim/                          builds e ficheiros gerados

Importar um projeto do KiCad nunca escreve na pasta do KiCad nem na do firmware:
o `.pcb_sim` fica na pasta do projeto no espaço de trabalho e aponta para lá com
caminhos relativos (as pastas das placas são só de leitura). Importar um `.pcb_sim`
existente só o acrescenta à lista, no sítio onde está.

Um projeto tem uma lista de placas (`placas`), hoje sempre com uma: é aí que entram
os projetos com várias placas, sem mudar o formato do índice.

`PCBSIM_CASA` muda a pasta do índice (por omissão `~/.pcbsim`) e `PCBSIM_ESPACO` a
dos projetos (por omissão `~/Documents/pcbsim-placas`); servem para os testes.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from . import projeto_sim

FORMATO = "pcbsim-espaco"
VERSAO = 1
TEMAS = ("escuro", "claro")
IDIOMAS = ("pt", "en")


class ErroEspaco(Exception):
    """Pedido inválido ao espaço de trabalho (mensagem para mostrar ao utilizador)."""


def casa() -> Path:
    return Path(os.environ.get("PCBSIM_CASA") or Path.home() / ".pcbsim").expanduser()


def raiz() -> Path:
    """Pasta onde ficam os projetos importados do KiCad."""
    return Path(os.environ.get("PCBSIM_ESPACO") or Path.home() / "Documents" / "pcbsim-placas").expanduser()


def _indice() -> Path:
    return casa() / "espaco.json"


def _agora() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def slug(texto: str) -> str:
    """Nome de pasta seguro: sem acentos, minúsculas, hífenes."""
    t = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    t = re.sub(r"[^A-Za-z0-9]+", "-", t).strip("-").lower()
    return t or "projeto"


# --- índice -------------------------------------------------------------------------


@dataclass
class Espaco:
    projetos: list[dict]
    preferencias: dict

    @classmethod
    def carregar(cls) -> "Espaco":
        f = _indice()
        try:
            doc = json.loads(f.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                raise ValueError("não é um objeto JSON")
        except FileNotFoundError:
            doc = {}
        except (OSError, ValueError) as e:  # ValueError inclui o JSONDecodeError
            # Nunca perder o índice em silêncio: guarda-se uma cópia e começa-se de novo.
            copia = f.with_name(f"espaco-estragado-{int(time.time())}.json")
            try:
                f.replace(copia)
            except OSError:
                pass
            print(f"Aviso: {f} estava ilegível ({e}); ficou em {copia.name}.")
            doc = {}
        if doc and doc.get("formato") != FORMATO:
            raise ErroEspaco(f"{f} não é um índice do pcbsim")
        projetos = [p for p in doc.get("projetos", []) if isinstance(p, dict) and p.get("id") and p.get("placas")]
        return cls(projetos, dict(doc.get("preferencias") or {}))

    def guardar(self) -> None:
        f = _indice()
        f.parent.mkdir(parents=True, exist_ok=True)
        doc = {"formato": FORMATO, "versao": VERSAO, "preferencias": self.preferencias, "projetos": self.projetos}
        tmp = f.with_name(f.name + ".tmp")
        tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        tmp.replace(f)

    # --- consulta ---

    def projeto(self, pid: str) -> dict:
        for p in self.projetos:
            if p["id"] == pid:
                return p
        raise ErroEspaco(f"não há nenhum projeto {pid!r} na lista")

    def por_ficheiro(self, ficheiro: Path) -> dict | None:
        ficheiro = Path(ficheiro).resolve()
        for p in self.projetos:
            if any(Path(pl["pcb_sim"]).resolve() == ficheiro for pl in p["placas"]):
                return p
        return None

    def _id_livre(self, base: str) -> str:
        ids = {p["id"] for p in self.projetos}
        pid, n = base, 2
        while pid in ids or (raiz() / pid).exists():
            pid, n = f"{base}-{n}", n + 1
        return pid

    def listar(self) -> list[dict]:
        """Os projetos, mais recentes primeiro, com o que a página Início mostra."""
        out = []
        for p in sorted(self.projetos, key=lambda p: p.get("aberto") or p.get("criado") or "", reverse=True):
            placas = []
            for pl in p["placas"]:
                f = Path(pl["pcb_sim"])
                placas.append({**pl, "existe": f.exists(), "pasta": str(f.parent)})
            out.append({**p, "placas": placas, "existe": all(pl["existe"] for pl in placas)})
        return out

    # --- alterações ---

    def _novo(self, nome: str, ficheiro: Path, resumo: dict, pid: str | None = None, origem: dict | None = None) -> dict:
        agora = _agora()
        p = {
            "id": pid or self._id_livre(slug(nome)),
            "nome": nome,
            "criado": agora,
            "aberto": "",
            "origem": origem or {},
            "placas": [{"id": "principal", "nome": nome, "pcb_sim": str(Path(ficheiro).resolve()), "resumo": resumo}],
        }
        self.projetos.append(p)
        return p

    def registar(self, ficheiro: str | Path, analisar: bool = True) -> dict:
        """Acrescenta um .pcb_sim existente à lista (sem o copiar). Se já lá está, devolve-o."""
        f = Path(ficheiro).expanduser().resolve()
        if f.suffix != projeto_sim.EXTENSAO:
            raise ErroEspaco(f"{f.name} não é um ficheiro {projeto_sim.EXTENSAO}")
        if not f.exists():
            raise ErroEspaco(f"{f} não existe")
        try:
            cfg = projeto_sim.carregar(f)
        except projeto_sim.ErroPcbSim as e:
            raise ErroEspaco(f"{f.name}: {e}")
        existente = self.por_ficheiro(f)
        if existente is not None:
            return existente
        resumo = {**(_analisar(cfg) if analisar else {}), **resumo_rapido(cfg)}
        return self._novo(cfg.nome or f.stem, f, resumo, origem={"tipo": "pcb_sim"})

    def importar_kicad(self, pasta: str | Path, firmware: str | Path | None = None, nome: str | None = None, analisar: bool = True,
                       notas: list[str] | None = None, cancelado=None) -> dict:
        """Cria o projeto a partir de uma pasta do KiCad (ou do .kicad_pro / .kicad_sch).

        O .pcb_sim é escrito em <raiz>/<id>/<id>.pcb_sim; a pasta do KiCad e a do
        firmware só são lidas. Com `analisar`, os periféricos externos encontrados
        ficam já no ficheiro (como no `pcbsim criar`). `notas` recebe o que se escolheu
        entre vários (firmwares, esquemáticos), que fica também nas notas do .pcb_sim, e o resumo
        dos modelos 3D criados para as peças que não têm nenhum. `cancelado()`
        vê-se antes de escrever: se for verdade, não fica nada no disco nem na lista.
        """
        from . import cli, kicad

        notas = notas if notas is not None else []
        if not str(pasta).strip():  # Path("") é a pasta atual (na app, a raiz do disco)
            raise ErroEspaco("escolhe a pasta do projeto KiCad")
        alvo = Path(pasta).expanduser().resolve()
        if alvo.is_file():
            if alvo.suffix not in (".kicad_pro", ".kicad_sch"):
                raise ErroEspaco(f"{alvo.name}: escolhe a pasta do projeto KiCad, o .kicad_pro ou o .kicad_sch")
            sch = alvo.with_suffix(".kicad_sch") if alvo.suffix == ".kicad_pro" else alvo
            if not sch.exists():
                raise ErroEspaco(f"não encontrei {sch.name} ao lado de {alvo.name}")
            pasta_kicad = alvo.parent
            try:  # o firmware procura-se na pasta, como quando se escolhe a pasta
                _, fw = cli.find_project(pasta_kicad, exigir_firmware=False, notas=notas)
                notas[:] = [n for n in notas if "esquemáticos" not in n]  # o esquemático foi escolhido
            except SystemExit:
                fw = None
        elif alvo.is_dir():
            try:
                sch, fw = cli.find_project(alvo, exigir_firmware=False, notas=notas)
            except SystemExit as e:
                raise ErroEspaco(str(e))
            pasta_kicad = alvo
        else:
            raise ErroEspaco(f"{alvo} não existe")
        if firmware:
            fw = Path(firmware).expanduser().resolve()
            from . import firmware as fwmod

            if not fw.is_dir() or not ((fw / "platformio.ini").exists() or fwmod.e_sketch(fw)):
                raise ErroEspaco(f"{fw} não tem platformio.ini nem é um sketch do Arduino (pasta X com X.ino)")
            notas[:] = [n for n in notas if "firmwares" not in n]  # o firmware foi escolhido
        pcb = cli.find_pcb(sch)
        nome = (nome or "").strip() or (sch.stem if sch.stem else pasta_kicad.name)
        pid = self._id_livre(slug(nome))
        destino = raiz() / pid
        if _dentro(destino, pasta_kicad) or (fw is not None and _dentro(destino, fw)):
            raise ErroEspaco("o espaço de trabalho não pode ficar dentro da pasta do KiCad nem da do firmware")
        cfg = projeto_sim.novo(destino, sch, pcb, fw, pid)
        cfg.nome = nome
        cfg.notas = "\n".join([cfg.notas, *notas]).strip()
        resumo = {}
        if analisar:
            try:
                nl = kicad.load(sch)
                amb, ver, _ = cli.build_environment(nl, sch, pcb is not None, cfg, pcb)
            except (kicad.KicadError, SystemExit) as e:
                raise ErroEspaco(f"não consegui ler o projeto KiCad: {e}")
            cfg.externos = projeto_sim.externos_para_criar(amb, fw)
            resumo = resumo_de(nl, amb, ver)
        resumo.update(resumo_rapido(cfg))
        if cancelado is not None and cancelado():
            raise ErroEspaco("importação cancelada")
        destino.mkdir(parents=True, exist_ok=False)
        f = projeto_sim.guardar(cfg)
        if analisar:
            from . import componentes

            componentes.registar_seguro(nl, sch, amb.pecas)  # índice de componentes e datasheets
            from . import criar_modelos3d

            if texto := criar_modelos3d.ao_gerar(cfg, nl, sch, pcb):  # as peças sem modelo 3D
                notas.append(texto)
        origem = {"tipo": "kicad", "pasta": str(pasta_kicad), "firmware": str(fw) if fw else ""}
        return self._novo(nome, f, resumo, pid=pid, origem=origem)

    def importados_de(self, pasta: str | Path) -> list[dict]:
        """Os projetos já importados desta pasta do KiCad (ou do .kicad_pro / .kicad_sch) cujo
        .pcb_sim ainda existe: para avisar antes de criar outro igual."""
        alvo = Path(pasta).expanduser().resolve()
        if alvo.is_file():
            alvo = alvo.parent
        return [
            p for p in self.projetos
            if (p.get("origem") or {}).get("tipo") == "kicad" and Path((p.get("origem") or {}).get("pasta") or "/nada").resolve() == alvo
            and any(Path(pl["pcb_sim"]).exists() for pl in p["placas"])
        ]

    def marcar_aberto(self, ficheiro: str | Path, resumo: dict | None = None) -> dict:
        """Regista a abertura de um .pcb_sim (acrescenta-o à lista se ainda lá não está).
        Com `resumo` (o simular já leu a placa), atualiza-o sem ler o KiCad outra vez."""
        f = Path(ficheiro).resolve()
        p = self.por_ficheiro(f) or self.registar(f, analisar=resumo is None)
        p["aberto"] = _agora()
        if resumo:
            for pl in p["placas"]:
                if Path(pl["pcb_sim"]).resolve() == f:
                    pl["resumo"] = {**(pl.get("resumo") or {}), **resumo}
        return p

    def renomear(self, pid: str, nome: str) -> dict:
        nome = (nome or "").strip()
        if not nome or len(nome) > 120:
            raise ErroEspaco("o nome tem de ter entre 1 e 120 caracteres")
        p = self.projeto(pid)
        p["nome"] = nome
        return p

    def remover(self, pid: str) -> None:
        """Tira o projeto da lista. Os ficheiros ficam no disco."""
        self.projeto(pid)
        self.projetos = [p for p in self.projetos if p["id"] != pid]

    def definir_tema(self, tema: str) -> None:
        if tema not in TEMAS:
            raise ErroEspaco(f"tema desconhecido: {tema!r}")
        self.preferencias["tema"] = tema

    def definir_idioma(self, idioma: str) -> None:
        if idioma not in IDIOMAS:
            raise ErroEspaco(f"idioma desconhecido: {idioma!r}")
        self.preferencias["idioma"] = idioma


def _dentro(p: Path, pasta: Path) -> bool:
    try:
        p.resolve().relative_to(pasta.resolve())
        return True
    except ValueError:
        return False


# --- resumo e miniatura ------------------------------------------------------------------


def _analisar(cfg: projeto_sim.ConfigSim) -> dict:
    """Resumo da placa (MCU, componentes, erros do cobre) a partir do .pcb_sim.
    Um projeto que não se lê fica só com o resumo rápido: a lista não depende disto."""
    from . import cli, kicad

    sch, pcb = cfg.esquematico_path, cfg.pcb_path if cfg.pcb else None
    if sch is None or not sch.exists():
        return {}
    try:
        nl = kicad.load(sch)
        amb, ver, _ = cli.build_environment(nl, sch, cfg.ligacoes == "cobre" and pcb is not None, cfg, pcb)
    except Exception:  # noqa: BLE001
        return {}
    return resumo_de(nl, amb, ver)


def resumo_rapido(cfg: projeto_sim.ConfigSim) -> dict:
    """O que se sabe só pelo .pcb_sim, sem ler o KiCad."""
    return {
        "pcb": bool(cfg.pcb),
        "firmware": bool(cfg.firmware or cfg.flash),
        "externos": len([e for e in (cfg.externos or []) if e.get("ligado", True)]),
        "ligacoes": cfg.ligacoes,
    }


def resumo_de(nl, amb, ver) -> dict:
    erros = [a for a in amb.avisos if a.gravidade == "erro"]
    return {
        "componentes": len(nl.components),
        "mcu": amb.mcu.modelo if amb.mcu else "",
        "erros": len(erros),
        "avisos": len([a for a in amb.avisos if a.gravidade == "aviso"]),
        "ilhas_cobre": ver.ilhas if ver is not None else None,
    }


VERSAO_MINIATURA = 2  # muda com o desenho do svg_placa: as miniaturas em cache fazem-se outra vez


def miniatura(ficheiro_pcb_sim: str | Path) -> str | None:
    """SVG da placa vista de cima (contorno, furos e componentes), com cache por data do .kicad_pcb."""
    try:
        cfg = projeto_sim.carregar(ficheiro_pcb_sim)
    except (OSError, projeto_sim.ErroPcbSim):
        return None
    pcb = cfg.pcb_path
    if pcb is None or not pcb.exists():
        return None
    chave = hashlib.sha1(str(Path(ficheiro_pcb_sim).resolve()).encode()).hexdigest()[:16]
    cache = casa() / "miniaturas" / f"{chave}-v{VERSAO_MINIATURA}-{int(pcb.stat().st_mtime)}.svg"
    if cache.exists():
        return cache.read_text(encoding="utf-8")
    from . import kicad_pcb

    try:
        svg = svg_placa(kicad_pcb.parse_pcb(pcb))
    except Exception:  # noqa: BLE001 — uma placa que não se lê fica sem miniatura, não parte a lista
        return None
    cache.parent.mkdir(parents=True, exist_ok=True)
    for velho in cache.parent.glob(f"{chave}-*.svg"):
        velho.unlink(missing_ok=True)
    cache.write_text(svg, encoding="utf-8")
    return svg


def svg_placa(placa: dict) -> str:
    """Placa vista de cima, com cores fixas (a miniatura vai num <img>, sem o CSS da página):
    máscara, cobre e pistas, pads, corpos dos componentes de cima, furos recortados."""
    x0, y0, x1, y1 = placa.get("limites") or (0, 0, 100, 100)
    m = max(x1 - x0, y1 - y0) * 0.04
    vb = f"{x0 - m:.2f} {y0 - m:.2f} {x1 - x0 + 2 * m:.2f} {y1 - y0 + 2 * m:.2f}"

    def caminho(pts) -> str:
        return "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z" if pts else ""

    def rect(x, y, w, h, rot, extra) -> str:
        return (
            f'<rect x="{-w / 2:.2f}" y="{-h / 2:.2f}" width="{w:.2f}" height="{h:.2f}" '
            f'transform="translate({x:.2f},{y:.2f}) rotate({-float(rot or 0):.1f})" {extra}/>'
        )

    d = caminho(placa.get("contorno") or [])
    d += "".join(" " + caminho(r) for r in placa.get("recortes") or [])
    furos = [(h["x"], h["y"], min(h["w"], h["h"]) / 2) for h in placa.get("furos") or [] if min(h["w"], h["h"]) / 2 >= 0.15]
    furos += [(v["x"], v["y"], v["furo"] / 2) for v in placa.get("vias") or [] if v.get("furo")]
    partes = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vb}" preserveAspectRatio="xMidYMid meet">']
    partes.append(f'<mask id="furos" maskUnits="userSpaceOnUse" x="{x0 - m:.2f}" y="{y0 - m:.2f}" width="{x1 - x0 + 2 * m:.2f}" height="{y1 - y0 + 2 * m:.2f}">')
    partes.append(f'<rect x="{x0 - m:.2f}" y="{y0 - m:.2f}" width="{x1 - x0 + 2 * m:.2f}" height="{y1 - y0 + 2 * m:.2f}" fill="#fff"/>')
    partes += [f'<circle cx="{x:.2f}" cy="{y:.2f}" r="{r:.2f}" fill="#000"/>' for x, y, r in furos]
    partes.append('</mask><g mask="url(#furos)">')
    partes.append(f'<path d="{d}" fill="#1d5e36" fill-rule="evenodd"/>')
    for z in placa.get("zonas") or []:
        if z.get("camada") == "F.Cu":
            partes.append(f'<path d="{caminho(z["pontos"])}" fill="#2a7a45"/>')
    segs = "".join(f'M{t["x1"]:.2f},{t["y1"]:.2f} L{t["x2"]:.2f},{t["y2"]:.2f} ' for t in placa.get("pistas") or [] if t.get("camada") == "F.Cu")
    if segs:
        partes.append(f'<path d="{segs}" stroke="#2f8a4f" stroke-width="0.4" fill="none" stroke-linecap="round"/>')
    for c in placa.get("componentes") or []:
        for p in c.get("pads") or []:
            if not any(l in ("F.Cu", "*.Cu") for l in p.get("camadas") or []):
                continue
            if p.get("forma") == "circle":
                partes.append(f'<circle cx="{p["x"]:.2f}" cy="{p["y"]:.2f}" r="{p["w"] / 2:.2f}" fill="#d8b25a"/>')
            else:
                partes.append(rect(p["x"], p["y"], p["w"], p["h"], p.get("rot"), 'fill="#d8b25a"'))
    for c in placa.get("componentes") or []:
        if c.get("lado", "F") != "F":
            continue
        a, b, c2, d2 = c.get("caixa") or (-1, -1, 1, 1)
        partes.append(
            f'<rect x="{a:.2f}" y="{b:.2f}" width="{c2 - a:.2f}" height="{d2 - b:.2f}" rx="0.3" '
            f'transform="translate({c["x"]:.2f},{c["y"]:.2f}) rotate({-float(c.get("rot") or 0):.1f})" '
            'fill="#e8e8e4" fill-opacity="0.55" stroke="#f4f4f0" stroke-opacity="0.8" stroke-width="0.15"/>'
        )
    partes.append("</g></svg>")
    return "".join(partes)
