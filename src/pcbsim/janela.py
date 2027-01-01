"""Janela única da app: Início, Preparar e Simular em separadores, como no OrcaSlicer.

Um processo, uma janela (pywebview) e dois servidores locais (só 127.0.0.1):

- o do Início (`inicio.servir`): a lista de projetos, importar do KiCad, abrir um
  .pcb_sim;
- o do projeto aberto (`server.serve` com a `Aplicacao`): a placa em 3D, os
  periféricos, a verificação da placa e a simulação.

A janela passa de uma página à outra. O projeto aberto está numa de três fases:

- "preparar": a placa, o cobre e os periféricos, sem QEMU (`sim.Preparacao`). Aqui
  editam-se os [[externo]], vê-se a verificação da placa, importam-se modelos 3D e
  escolhe-se o estado das entradas no arranque (passa à simulação);
- "a compilar": o firmware a compilar, com a saída no Monitor série;
- "simular": o QEMU a correr (`sim.Simulacao`).

Voltar ao Preparar para a simulação. Ir ao Início não fecha o projeto (a simulação
continua); abrir outro projeto fecha o que estava aberto. Nada disto chama a IA.

O projeto aberto acompanha o disco: quando o KiCad grava a placa, ou alguém muda o
.pcb_sim ou uma ficha da biblioteca, o Preparar lê tudo outra vez sozinho, e Simular
nunca corre com uma versão antiga. Com a simulação a correr só avisa.
"""

from __future__ import annotations

import copy
import json
import sys
import threading
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from . import assistente, biblioteca, board, cli, espaco, estaticos, firmware, inicio, kicad, projeto_sim, qemu, renode, server
from .sim import Evento, Preparacao, Simulacao

api_atual: Api | None = None  # a da janela aberta (o app_mac abre nela os ficheiros do Finder)


class ErroJanela(Exception):
    """Pedido que a janela não consegue fazer (mensagem para mostrar)."""


ESPERA_MUDANCAS_S = 1.0  # de quanto em quanto tempo se vê se os ficheiros do projeto mudaram no disco


class _Cancelado(Exception):
    """A compilação deixou de interessar (voltou-se ao Preparar ou abriu-se outro projeto)."""


@dataclass
class Opcoes:
    """Opções do `pcbsim simular` que valem para todas as simulações da janela."""

    passo_ms: float | None = None
    tempo_real: bool = False
    deterministico: bool = False
    spice_paralelo: bool = False
    acelerar_bateria: float | None = None
    sem_kicad_cli: bool = False
    serie: bool = False
    porta: int = 0
    sem_firmware: bool = False  # --sem-firmware: não compila; os pinos do MCU põem-se à mão
    circuito_dc: bool = False  # --circuito-dc: só a solução DC (sem o ngspice)

    @classmethod
    def de_args(cls, args) -> Opcoes:
        return cls(passo_ms=args.passo_ms, tempo_real=args.tempo_real, deterministico=args.deterministico,
                   spice_paralelo=getattr(args, "spice_paralelo", False),
                   acelerar_bateria=args.acelerar_bateria, sem_kicad_cli=args.sem_kicad_cli, serie=args.serie, porta=args.porta,
                   sem_firmware=getattr(args, "sem_firmware", False), circuito_dc=getattr(args, "circuito_dc", False))


@dataclass
class Projeto:
    """O projeto aberto, já lido: ligações do cobre, periféricos, placa 3D."""

    cfg: object  # projeto_sim.Config
    sch: Path
    fw: Path | None
    nl: object
    editor: cli.Editor
    placa: dict | None
    aviso_qemu: board.Aviso | None = None
    flash: str | None = None  # --flash do terminal (só no projeto do arranque)
    env: str | None = None  # --env do terminal
    entradas: list = field(default_factory=list)  # --entrada do terminal (só na primeira simulação)
    alvo: Path | None = None  # o que se abriu (sem .pcb_sim, a pasta do KiCad)
    so_esquema: bool = False
    fontes: list[Path] = field(default_factory=list)  # o esquemático com as folhas e a PCB
    visto: dict[str, str] = field(default_factory=dict)  # ficheiro -> versão no disco quando se leu

    @property
    def nome(self) -> str:
        return self.cfg.nome or self.cfg.pasta.name

    def no_disco(self) -> dict[str, str]:
        """Os ficheiros de que o projeto depende (KiCad, .pcb_sim e fichas) e a versão de cada um agora."""
        pastas = [Path(p) / biblioteca.PROJECT_DIR for p in cli._pastas_biblioteca(self.cfg, self.sch)] + [biblioteca.dir_utilizador()]
        fichas = {f for d in pastas for padrao in ("*.toml", "*/*.toml", "modelos/*.lib") for f in d.glob(padrao)}
        return {str(f): cli.versao(f) for f in [self.cfg.caminho, *self.fontes, *sorted(fichas)] if f is not None}

    def mudou(self) -> list[str]:
        """Os ficheiros que mudaram no disco desde que se leram."""
        agora = self.no_disco()
        return sorted({Path(f).name for f in agora.keys() | self.visto.keys() if agora.get(f, "") != self.visto.get(f, "")})

    def gravado(self, *sufixos: str) -> None:
        """A própria janela gravou o .pcb_sim ou um modelo 3D: não é uma mudança de fora."""
        dela = lambda f: f.endswith(sufixos)  # noqa: E731
        self.visto = {f: v for f, v in self.visto.items() if not dela(f)} | {f: v for f, v in self.no_disco().items() if dela(f)}


def ler_projeto(alvo, *, so_esquema: bool = False, sem_kicad_cli: bool = False) -> Projeto:
    """Lê o projeto como o `pcbsim simular` (cobre da PCB, biblioteca de peças, .pcb_sim),
    sem compilar nem arrancar o QEMU."""
    from . import kicad_pcb

    try:
        cfg, sch, pcb, fw, usar_cobre = cli.carregar_projeto(alvo, so_esquema)
    except SystemExit as e:
        raise ErroJanela(str(e.code)) from None
    pcb_3d = pcb or cli.find_pcb(sch)
    p = Projeto(cfg, sch, fw, None, None, None, alvo=Path(alvo).resolve(), so_esquema=so_esquema,
                fontes=kicad.folhas(sch) + ([pcb_3d] if pcb_3d else []))
    p.visto = p.no_disco()  # antes de ler: o que mudar durante a leitura também conta
    nl = kicad.load(sch, use_kicad_cli=False if sem_kicad_cli else None)
    amb, ver, _, usada = cli._build(nl, sch, usar_cobre, cfg, pcb)
    cli._print_ambiente(nl, amb, ver)
    cli._indexar(nl, sch, amb)
    if cfg.caminho and cfg.caminho.exists():
        cli._marcar_recente(cfg.caminho, nl, amb, ver)
    no_renode = amb.mcu is not None and (renode.e_stm32(amb.mcu.familia) or not amb.mcu.corre)
    aviso = None if no_renode else qemu.aviso_patch(qemu.find_qemu())
    aviso_qemu = board.Aviso("aviso", aviso[0].upper() + aviso[1:], [], "qemu") if aviso else None
    if aviso:
        print(f"Aviso: {aviso}")
    editor = cli.Editor(cfg, nl, sch, pcb, usar_cobre, usada, amb)
    editor.lido = p.visto.get(str(cfg.caminho), "")
    placa = None
    if pcb_3d:
        placa = kicad_pcb.parse_pcb(pcb_3d)
        print(f"Placa: {pcb_3d.name} ({len(placa['componentes'])} componentes)")
        assoc = cli._modelos_associados(placa, cfg, nl, sch)
        if assoc:
            criados = sum(bool(c["modelos"][0].get("criado")) for c in placa["componentes"] if c["ref"] in assoc)
            print(f"Modelos 3D: {len(assoc) - criados} componente(s) com um associado à mão, {criados} com um criado pelo pcbsim")
    else:
        print("Aviso: não há .kicad_pcb ao lado do esquemático; a vista 3D fica vazia.")
    p.nl, p.editor, p.placa, p.aviso_qemu = nl, editor, placa, aviso_qemu
    return p


class Aplicacao:
    """O projeto aberto na janela e a fase em que está. É o contexto do `server.serve`:
    a simulação "atual" é a Preparacao no Preparar e a Simulacao a simular."""

    fases = True

    def __init__(self, opcoes: Opcoes | None = None):
        self.opcoes = opcoes or Opcoes()
        self.lock = threading.RLock()
        self.ouvintes: list = []  # os do servidor (eventos para a janela), em todas as simulações
        self.projeto: Projeto | None = None
        self.sim: Simulacao | None = None
        self.fase = "inicio"  # "inicio" (sem projeto), "preparar", "a compilar" ou "simular"
        self.erro = ""  # porque é que a última simulação não arrancou
        self.registo: list[str] = []  # saída da última compilação
        self.iniciais: list[tuple[str, object]] = []  # entradas escolhidas no Preparar
        self._geracao = 0  # muda quando a compilação em curso deixa de interessar
        self._compilar = threading.Lock()  # uma compilação de cada vez
        self._ler = threading.Lock()  # uma leitura do projeto de cada vez
        self._vigia: threading.Thread | None = None  # vê se os ficheiros do projeto mudam no disco
        self._acordar = threading.Event()  # para a vigia ver já
        self._fim = threading.Event()
        self.espera_s = ESPERA_MUDANCAS_S
        self.url_inicio = ""
        self.url_projeto = ""
        self.assistente = assistente.Assistente(self._estado_para_a_ia)  # a conversa com a IA (só arranca se a usarem)

    # --- o que o servidor usa ----------------------------------------------
    @property
    def editor(self):
        p = self.projeto
        return p.editor if p is not None else None

    def atual(self):
        return self.sim

    def placa(self) -> dict | None:
        p = self.projeto
        return p.placa if p is not None else None

    def ouvir(self, fn) -> None:
        with self.lock:
            self.ouvintes.append(fn)
            if self.sim is not None:
                self.sim.listeners.append(fn)

    def estado(self) -> dict:
        with self.lock:
            sim, p = self.sim, self.projeto
            extra = {"fase": self.fase, "erro": self.erro, "registo": self.registo[-300:], "inicio": self.url_inicio,
                     "ficheiro": str(p.cfg.caminho) if p is not None and p.cfg.caminho else ""}
        if sim is None:
            return {"nome": "", "perifericos": [], "avisos": [], "serie": [], "tem_placa": False, **extra}
        return {**sim.snapshot(), **extra}

    def _estado_para_a_ia(self) -> dict:
        """O estado, mais o que a IA tem de saber antes de querer gravar ao lado deste .pcb_sim."""
        e = self.estado()
        with self.lock:
            p = self.projeto
        if p is not None and p.cfg.caminho:
            pasta = Path(p.cfg.caminho).parent
            origens = [p.sch.parent, p.cfg.pcb_path.parent if p.cfg.pcb else None, p.fw]
            if any(o is not None and espaco._dentro(pasta, Path(o)) for o in origens):
                e["so_leitura"] = (f"{pasta} é a pasta do KiCad ou do firmware: o NeoSim não grava lá. criar_pcb_sim com projeto = "
                                   f"\"{p.sch.parent}\" faz um .pcb_sim novo no espaço de trabalho ({espaco.raiz()}).")
        return e

    def reconfigurar(self, amb) -> None:
        """Os periféricos editados na janela (o editor já refez o ambiente)."""
        with self.lock:
            sim = self.sim
            if self.projeto is not None:
                self.projeto.gravado(projeto_sim.EXTENSAO)
            copia = self._copia(amb) if self.projeto is not None else amb
        if sim is not None:
            sim.reconfigurar(copia)

    def usar_firmware(self, ficheiro: str | Path | None) -> dict:
        """Passa a correr um firmware de STM32 já compilado (.hex, .elf ou .bin); None volta ao código do projeto. Fica no
        .pcb_sim, menos quando ele está numa pasta que só se lê (KiCad ou firmware) ou mudou no disco: aí vale só enquanto o
        projeto estiver aberto e a resposta traz uma `nota`. A correr, a simulação recomeça com ele."""
        with self.lock:
            p, a_simular = self.projeto, self.fase in ("a compilar", "simular")
        if p is None or p.editor.amb.mcu is None or not renode.e_stm32(p.editor.amb.mcu.familia) or not p.editor.amb.mcu.corre:
            raise ErroJanela("só se escolhe um firmware já compilado para um STM32 que o NeoSim corra")
        if ficheiro is not None:
            renode.ver_firmware(ficheiro)
        ed, nota = p.editor, ""
        with ed.lock:
            cfg = ed.cfg
            cfg.flash = projeto_sim._rel(Path(ficheiro).resolve(), cfg.pasta.resolve()) if ficheiro is not None else ""
            p.flash = None  # o do --flash deixa de valer
            origens = [p.sch.parent, cfg.pcb_path.parent if cfg.pcb else None, p.fw]
            if not (cfg.caminho and cfg.caminho.exists()):
                nota = "O projeto ainda não tem um ficheiro .pcb_sim: a escolha vale enquanto ele estiver aberto."
            elif any(o is not None and espaco._dentro(cfg.pasta, Path(o)) for o in origens):
                nota = "O .pcb_sim está na pasta do KiCad ou do firmware, onde o NeoSim não grava: a escolha vale enquanto o projeto estiver aberto."
            elif cli.versao(cfg.caminho) != ed.lido:
                nota = "O .pcb_sim mudou no disco, por isso não o gravei: a escolha vale enquanto o projeto estiver aberto."
            else:
                projeto_sim.guardar(cfg)
                ed.lido = cli.versao(cfg.caminho)
                p.gravado(projeto_sim.EXTENSAO)
        if a_simular:
            self.preparar()
            self.simular()
        return {"ok": True, "nota": nota}

    def mudar_fase(self, fase: str) -> dict:
        """POST /fase: "preparar" ou "simular" (compila e arranca o QEMU)."""
        try:
            if fase == "preparar":
                self.preparar()
            elif fase == "simular":
                self.simular()
            else:
                raise ErroJanela(f"fase desconhecida: {fase!r}")
        except ErroJanela as e:
            return {"erro": str(e)}
        with self.lock:
            return {"ok": True, "fase": self.fase, "erro": self.erro}

    def aberto(self) -> dict | None:
        """Para o Início: o projeto aberto (os separadores Preparar e Simular voltam a ele)."""
        with self.lock:
            p = self.projeto
            if p is None:
                return None
            return {"nome": p.nome, "ir": self.url_projeto, "fase": self.fase, "ficheiro": str(p.cfg.caminho) if p.cfg.caminho else ""}

    # --- fases ---------------------------------------------------------------
    def abrir(self, alvo, *, flash: str | None = None, env: str | None = None, entradas=(), so_esquema: bool = False) -> str:
        """Lê o projeto e passa-o ao Preparar (fecha o que estava aberto). Devolve o
        endereço da página do projeto."""
        p = ler_projeto(alvo, so_esquema=so_esquema, sem_kicad_cli=self.opcoes.sem_kicad_cli)
        p.flash, p.env, p.entradas = flash, env, list(entradas or [])
        with self.lock:
            self._geracao += 1
            self._parar()
            self.projeto = p
            self.iniciais = []
            self.registo = []
            self.erro = ""
            self._para_preparar()
            if self._vigia is None:
                self._fim.clear()
                self._vigia = threading.Thread(target=self._vigiar, daemon=True, name="pcbsim-vigia")
                self._vigia.start()
        return self.url_projeto

    def preparar(self) -> None:
        """Volta ao Preparar: para a simulação (ou deixa a compilação em curso para trás)."""
        with self.lock:
            if self.projeto is None:
                raise ErroJanela("não há nenhum projeto aberto")
            if self.fase == "preparar":
                return
            self._geracao += 1
            if isinstance(self.sim, Preparacao):  # a compilar: o que se mudou entretanto conta
                self.iniciais = list(self.sim.iniciais)
            self._parar()
            self.erro = ""
            self._para_preparar()
            dados = self._dados_fase()
        self._emitir("fase", dados)
        self._acordar.set()  # o que mudou no disco com a simulação a correr

    def simular(self) -> None:
        """Compila o firmware (numa thread) e arranca o QEMU com o estado do Preparar."""
        with self.lock:
            p = self.projeto
            if p is None:
                raise ErroJanela("não há nenhum projeto aberto")
            if self.fase in ("a compilar", "simular"):
                return
            if not p.mudou():
                self._simulavel(p)
            self._geracao += 1
            g = self._geracao
            self.fase = "a compilar"
            self.erro = ""
            self.registo = []
            dados = self._dados_fase()
        self._emitir("fase", dados)
        threading.Thread(target=self._compilar_e_arrancar, args=(g,), daemon=True, name="pcbsim-compilar").start()

    def fechar(self) -> None:
        """A janela fechou: para tudo."""
        self.assistente.fechar()
        self._fim.set()
        self._acordar.set()
        with self.lock:
            self._vigia = None
            self._geracao += 1
            self._parar()
            self.sim = None
            self.projeto = None
            self.fase = "inicio"

    # --- o projeto no disco ------------------------------------------------------
    @staticmethod
    def _simulavel(p: Projeto) -> None:
        if p.editor.amb.mcu is None and not cli.so_circuito(p.editor.amb):
            raise ErroJanela("a placa não tem um MCU que o NeoSim simule (ESP32, ESP32-S3 ou STM32) nem um circuito com entradas e saídas")

    def _reler(self, p: Projeto) -> Projeto:
        """(com o _ler) Lê o projeto outra vez e põe-no no lugar de `p`, com as entradas escolhidas no Preparar.
        Se entretanto se abriu outro, fica o que está. Levanta o erro da leitura, sem mudar nada."""
        alvo = p.cfg.caminho if p.cfg.caminho and Path(p.cfg.caminho).exists() else p.alvo
        novo = ler_projeto(alvo, so_esquema=p.so_esquema, sem_kicad_cli=self.opcoes.sem_kicad_cli)
        novo.flash, novo.env, novo.entradas = p.flash, p.env, p.entradas
        with self.lock:
            if self.projeto is not p or not isinstance(self.sim, Preparacao):
                return self.projeto
            self.iniciais = list(self.sim.iniciais)
            self.projeto = novo
            self._para_preparar(self.fase)
        self._emitir("placa", {"vista": novo.placa != p.placa, "erro": ""})
        return novo

    def _vigiar(self) -> None:
        """(thread) Enquanto há um projeto aberto: no Preparar, lê-o outra vez quando os ficheiros dele mudam no
        disco; a simular, avisa. Só conta uma mudança igual em duas vezes seguidas (o KiCad já acabou de gravar)."""
        antes: dict | None = None
        tratado: tuple | None = None  # já se avisou, ou não deu para ler: esperar por outra mudança
        while not self._fim.is_set():
            self._acordar.wait(self.espera_s)
            self._acordar.clear()
            with self.lock:
                p, fase = self.projeto, self.fase
            if p is None or self._fim.is_set():
                continue
            agora = p.no_disco()
            igual, antes = agora == antes, agora
            if agora == p.visto or not igual or (agora, fase) == tratado:
                continue
            tratado = agora, fase
            if fase == "simular":
                self._emitir("sistema", {"estado": "a placa mudou no disco", "aviso": True,
                                         "motivo": f"{', '.join(p.mudou())}. Esta simulação corre com a versão anterior: Reiniciar usa a nova."})
            elif fase == "preparar":
                try:
                    with self._ler:
                        if self.projeto is p and p.mudou():
                            print(f"Mudou no disco: {', '.join(p.mudou())}. A ler outra vez...")
                            self._reler(p)
                except Exception as e:  # noqa: BLE001 — a janela diz porquê e fica com o que tinha
                    from . import traducao

                    print(f"Erro: {inicio._mensagem(e)}", file=sys.stderr)
                    self._emitir("placa", {"vista": False, "erro": traducao.texto_erro(f"mudou no disco, mas não deu para ler: {inicio._mensagem(e)}")})

    def _projeto_atual(self, g: int) -> Projeto:
        """O projeto como está agora no disco: a simulação nunca corre com uma placa antiga."""
        with self._ler:
            with self.lock:
                self._vivo(g)
                p = self.projeto
            if mudou := p.mudou():
                self._log(g, f"Mudou no disco: {', '.join(mudou)}. A ler outra vez...")
                p = self._reler(p)
        with self.lock:
            self._vivo(g)
        self._simulavel(p)
        return p

    # --- por dentro ------------------------------------------------------------
    def _dados_fase(self) -> dict:
        return {"fase": self.fase, "erro": self.erro}

    def _emitir(self, tipo: str, dados: dict) -> None:
        ev = Evento(0.0, tipo, dados)
        for fn in list(self.ouvintes):
            try:
                fn(ev)
            except Exception:  # noqa: BLE001 — uma janela fechada não pode parar a aplicação
                pass

    def _copia(self, amb):
        """Cada simulação tem a sua cópia do ambiente: as baterias descarregam e as
        entradas mudam nela, não no projeto (a próxima começa do mesmo sítio)."""
        a = copy.deepcopy(amb)
        av = self.projeto.aviso_qemu if self.projeto is not None else None
        if av is not None and not any(x.mensagem == av.mensagem for x in a.avisos):
            a.avisos.insert(0, copy.copy(av))
        return a

    def _parar(self) -> None:
        """(com o lock) Para a simulação a correr, se houver. Primeiro desliga-a da
        janela: o que ela ainda disser ao parar já não é da fase seguinte."""
        sim = self.sim
        if sim is not None and not isinstance(sim, Preparacao):
            sim.listeners[:] = [fn for fn in sim.listeners if fn not in self.ouvintes]
            sim.stop()

    def _para_preparar(self, fase: str = "preparar") -> None:
        """(com o lock) Preparar novo, com as entradas escolhidas antes."""
        p = self.projeto
        prep = Preparacao(self._copia(p.editor.amb), None, placa=p.placa, nome=p.nome)
        for ref, valor in self.iniciais:
            prep.entrada(ref, valor)
        prep.listeners.extend(self.ouvintes)
        self.sim = prep
        self.fase = fase

    def _vivo(self, g: int) -> None:
        """(com o lock) Levanta _Cancelado se esta compilação deixou de interessar."""
        if g != self._geracao:
            raise _Cancelado()

    def _log(self, g: int, linha: str) -> None:
        with self.lock:
            self._vivo(g)
            self.registo.append(linha)
            if len(self.registo) > 2000:
                del self.registo[:-1500]
        print(linha)
        self._emitir("compilacao", {"linha": linha})

    def _compilar_e_arrancar(self, g: int) -> None:
        try:
            p = self._projeto_atual(g)
            if p.editor.amb.mcu is None:  # placa sem MCU: só o circuito, nada a compilar
                self._log(g, "Placa sem MCU: simula-se só o circuito, sem firmware.")
                self._arrancar(g, p, None, None)
                return
            imagem, fw = (None, None) if self.opcoes.sem_firmware or not p.editor.amb.mcu.corre else cli.escolher_firmware(p.cfg, p.fw, p.flash)
            if imagem is None and fw is None:  # MCU sem firmware: os pinos põem-se à mão no painel
                self._log(g, "Sem firmware: o MCU não corre; os pinos dele põem-se à mão no painel (0, 1 ou solto).")
                self._arrancar(g, p, None, None)
                return
            exe = None
            if renode.e_stm32(p.editor.amb.mcu.familia):
                if renode.encontrar() is None:
                    raise ErroJanela("falta o Renode, que corre o firmware dos STM32: descarrega o renode-<versão>.osx-arm64-portable.dmg em "
                                     "https://github.com/renode/renode/releases e arrasta-o para Aplicações")
            elif (exe := qemu.find_qemu()) is None:
                raise ErroJanela("falta o QEMU da Espressif: corre `pcbsim instalar-qemu --compilar` no Terminal")
            if imagem is not None:
                self._log(g, f"Firmware já compilado: {imagem}" if exe is None else f"Imagem de flash: {imagem}")
            self._arrancar(g, p, imagem or self._compilado(g, p, fw), exe)
        except _Cancelado:
            return
        except BaseException as e:  # noqa: BLE001 — tudo volta à janela
            if not isinstance(e, (ErroJanela, firmware.FirmwareError, qemu.QemuError, SystemExit, OSError)):
                traceback.print_exc()
            self._falhou(g, inicio._mensagem(e))

    def _compilado(self, g: int, p: Projeto, fw: Path) -> Path:
        """A imagem de flash (ou o ELF, num STM32) do firmware em `fw`, compilada agora."""
        cfg, amb = p.cfg, p.editor.amb
        work = cfg.pasta / ".pcbsim"
        work.mkdir(exist_ok=True)
        (work / "ambiente.json").write_text(json.dumps(amb.to_dict(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

        def log(linha: str) -> None:
            self._log(g, linha)

        if firmware.e_sketch(fw) and not (fw / "platformio.ini").exists():
            firmware.garantir_core_arduino(log)
        with self._compilar:  # a compilação cancelada pode ainda estar a acabar
            with self.lock:
                self._vivo(g)
            return cli._build_flash(fw, p.env or cfg.env or None, work, amb.mcu.familia, log=log, saida=log)

    def _arrancar(self, g: int, p: Projeto, flash: Path | None, exe: str | None) -> None:
        o = self.opcoes
        with self.lock:
            self._vivo(g)
            if isinstance(self.sim, Preparacao):  # o que se mudou no Preparar enquanto compilava conta
                self.iniciais = list(self.sim.iniciais)
            iniciais = list(self.iniciais)
            amb = self._copia(p.editor.amb)
        passo_s = None
        sem_firmware = amb.mcu is not None and flash is None
        if amb.mcu is None or sem_firmware:
            passo_s = (o.passo_ms or cli.PASSO_SEM_MCU_MS) / 1000
        elif renode.e_stm32(amb.mcu.familia) or not o.tempo_real and qemu.tem_relogio(exe):  # o Renode anda sempre por passos
            passo_s = (o.passo_ms or cli.passo_automatico_ms(amb)) / 1000
        if o.deterministico and passo_s is None:
            print("Aviso: --deterministico precisa do relógio do pcbsim no QEMU; a simulação corre em tempo real.")
        if o.acelerar_bateria and getattr(amb, "energia", None) is not None:
            amb.energia.acelerar = o.acelerar_bateria
        sim = Simulacao(amb, flash, qemu=exe, placa=p.placa, nome=p.nome, passo_s=passo_s,
                        icount=bool(o.deterministico and passo_s) and not sem_firmware, ritmo_real=True,
                        sem_firmware=sem_firmware, circuito_spice=not o.circuito_dc)
        sim.cosim_paralelo = o.spice_paralelo
        sim.listeners.append(cli.mostrar_eventos(o.serie))
        for ref, valor in iniciais:  # antes do start: o firmware arranca já com estes níveis
            sim.entrada(ref, valor)
        if p.entradas:  # --entrada do terminal: só na primeira simulação
            entradas, p.entradas = p.entradas, []
            cli.agendar_entradas(sim, entradas)
        with self.lock:
            # Com o lock até o QEMU arrancar: um Preparar a meio não pode deixar um QEMU órfão.
            self._vivo(g)
            sim.listeners.extend(self.ouvintes)
            self.sim = sim
            self.fase = "simular"
            dados = self._dados_fase()
            self._emitir("fase", dados)
            sim.start()
        cli.avisos_do_arranque(sim, o.tempo_real)

    def _falhou(self, g: int, msg: str) -> None:
        print(f"Erro: {msg}", file=sys.stderr)
        with self.lock:
            if g != self._geracao:
                return
            if self.projeto is not None and not isinstance(self.sim, Preparacao):
                self._parar()
                self._para_preparar()
            self.fase = "preparar"
            self.erro = msg
            dados = self._dados_fase()
        self._emitir("fase", dados)


class Api(inicio.Api):
    """Funções da janela chamadas pelo JavaScript (pywebview js_api): os diálogos do
    sistema e o que precisa deles. Tudo o que não começa por _ fica visível ao
    JavaScript (o pywebview percorre os atributos públicos)."""

    def __init__(self, app: Aplicacao, estado: inicio.Estado):
        super().__init__(estado)
        self._app = app

    def titulo(self, texto: str) -> bool:
        """Título da janela (cada página diz o seu)."""
        if self._win is not None and texto:
            self._win.set_title(str(texto)[:200])
        return True

    def abrir(self) -> dict:
        """Abrir… na página do projeto: escolher outro .pcb_sim e abri-lo no Preparar."""
        import webview

        p = self._app.projeto
        pasta = p.cfg.pasta if p is not None else (espaco.raiz() if espaco.raiz().exists() else Path.home())
        from . import traducao

        r = self._win.create_file_dialog(webview.OPEN_DIALOG, directory=str(pasta), file_types=traducao.filtros_dialogo(("Projeto NeoSim (*.pcb_sim)", "Todos os ficheiros (*.*)")))
        if not r:
            return {}
        try:
            return {"ir": self._app.abrir(r if isinstance(r, str) else r[0])}
        except Exception as e:  # noqa: BLE001 — mostrar na janela
            return {"erro": traducao.texto_erro(inicio._mensagem(e))}

    def guardar_como(self) -> str:
        import webview

        p = self._app.projeto
        if p is None:
            return ""
        cfg = p.editor.cfg
        from . import traducao

        r = self._win.create_file_dialog(
            webview.SAVE_DIALOG, directory=str(cfg.pasta), save_filename=f"{cfg.nome or 'projeto'}.pcb_sim", file_types=traducao.filtros_dialogo(("Projeto NeoSim (*.pcb_sim)",))
        )
        if not r:
            return ""
        return r if isinstance(r, str) else r[0]

    def escolher_firmware(self) -> dict:
        """Escolhe um firmware de STM32 já compilado (o que o STM32CubeIDE ou o Keil geram) e passa a corrê-lo."""
        import webview

        p = self._app.projeto
        if p is None:
            from . import traducao

            return {"erro": traducao.texto_erro("não há nenhum projeto aberto")}
        atual = p.cfg.flash_path if p.cfg.flash else None
        pasta = atual.parent if atual is not None and atual.parent.is_dir() else p.fw if p.fw is not None and Path(p.fw).is_dir() else p.cfg.pasta
        from . import traducao

        r = self._win.create_file_dialog(webview.OPEN_DIALOG, directory=str(pasta), file_types=traducao.filtros_dialogo(("Firmware (*.hex;*.elf;*.bin)", "Todos os ficheiros (*.*)")))
        if not r:
            return {}
        return self._usar_firmware(r if isinstance(r, str) else r[0])

    def esquecer_firmware(self) -> dict:
        """Deixa de usar o firmware escolhido: volta a compilar o código do projeto, se houver."""
        return self._usar_firmware(None)

    def _usar_firmware(self, ficheiro: str | None) -> dict:
        try:
            return self._app.usar_firmware(ficheiro)
        except Exception as e:  # noqa: BLE001 — mostrar na janela
            from . import traducao

            return {"erro": traducao.texto_erro(inicio._mensagem(e))}

    def importar_modelo3d(self, ref: str) -> dict:
        """Escolhe um modelo STEP ou VRML para o componente `ref` e guarda-o na biblioteca
        do utilizador, associado ao footprint (vale para todas as placas com esse
        footprint). Devolve os modelos dos componentes que mudaram, para a janela os pôr."""
        import webview

        from . import modelos3d

        p = self._app.projeto
        placa = (p.placa if p is not None else None) or {}
        fp = next((c for c in placa.get("componentes", []) if c.get("ref") == ref), None)
        if fp is None:
            from . import traducao

            return {"erro": traducao.texto_erro(f"não há {ref} na placa")}
        from . import traducao

        r = self._win.create_file_dialog(webview.OPEN_DIALOG, file_types=traducao.filtros_dialogo(("Modelos 3D (*.step;*.stp;*.wrl)", "Todos os ficheiros (*.*)")))
        if not r:
            return {}
        origem = r if isinstance(r, str) else r[0]
        cfg = p.editor.cfg
        try:
            if fp.get("lib"):
                a = modelos3d.importar(origem, footprint=fp["lib"], substituir=True)
            elif cfg.caminho and cfg.caminho.exists():
                a = modelos3d.importar(origem, ref=ref, pasta_projeto=cfg.pasta, substituir=True)
            else:
                return {"erro": traducao.texto_erro(f"o {ref} não tem footprint: guarda primeiro o projeto (.pcb_sim) para associar o modelo à referência")}
        except modelos3d.ErroModelo as e:
            return {"erro": traducao.texto_erro(str(e))}
        p.gravado("modelos3d.toml")
        mudaram = cli._modelos_associados(placa, cfg, p.nl, p.sch, mostrar=False)
        print(f"Modelo 3D importado: {a.descrever()}")
        res = {"associacao": a.descrever(), "componentes": {c["ref"]: c["modelos"] for c in placa["componentes"] if c["ref"] in mudaram}}
        if (fp.get("modelos") or [{}])[0].get("ficheiro") != str(a.caminho):
            res["aviso"] = (f"o modelo ficou na tua biblioteca, mas o {ref} usa outro, associado na biblioteca do projeto "
                            f"({modelos3d.dir_projeto(cfg.pasta) / modelos3d.TOML})")
        return res

    def confirmar_altura3d(self, ref: str, altura: str) -> dict:
        """Confirma a altura (mm) da peça `ref` na biblioteca do projeto. Devolve os modelos e as
        alturas das peças a que se aplica, para a janela os pôr."""
        from . import criar_modelos3d, modelos3d

        p = self._app.projeto
        placa = p.placa if p is not None else None
        if not placa:
            from . import traducao

            return {"erro": traducao.texto_erro(f"não há {ref} na placa")}
        try:
            mm = cli._numero(str(altura), "altura")
        except modelos3d.ErroModelo:
            from . import traducao

            return {"erro": traducao.texto_erro("Escreve a altura em mm, só o número (ex.: 12,5).")}
        cfg = p.editor.cfg
        try:
            pasta = criar_modelos3d.pasta_do_projeto(cfg, p.sch, Path(placa["fonte"]))
            r = criar_modelos3d.confirmar(placa, pasta, modelos3d.mpns(p.nl, p.sch.parent), ref, {"altura_mm": mm}, "confirmada na janela")
        except (modelos3d.ErroModelo, OSError) as e:
            from . import traducao

            return {"erro": traducao.texto_erro(str(e).replace("altura_mm", "a altura"))}
        p.gravado("modelos3d.toml")
        return {"componentes": {c["ref"]: {k: c[k] for k in ("modelos", "altura", "altura_estado")} for c in placa["componentes"] if c["ref"] in r["refs"]}}

    def _abrir_ficheiro(self, caminho: str) -> None:
        """Um .pcb_sim aberto no Finder com a janela aberta (app_mac): abre-o no Preparar."""
        url = self._app.abrir(caminho)
        if self._win is not None:
            self._win.load_url(url)

    def _mostrar_erro(self, texto: str) -> None:
        if self._win is not None:
            self._win.evaluate_js(f"window.pcbsimErro && window.pcbsimErro({json.dumps(texto, ensure_ascii=False)})")


def abrir_janela(url: str, api: Api, projeto: bool) -> bool:
    """Abre a janela (pywebview) e espera que feche. False se o pywebview não está instalado."""
    try:
        import webview  # pywebview
    except ImportError:
        return False
    claro = estaticos.tema() == "claro"
    if projeto:  # fundo da vista 3D do OrcaSlicer
        fundo = "#E7E7E7" if claro else "#54545A"
    else:  # --bg-color-sidebar do OrcaSlicer (página Início)
        fundo = "#FFFFFF" if claro else "#242428"
    win = webview.create_window("NeoSim", url, width=1440, height=900, min_size=(960, 620), background_color=fundo, js_api=api)
    api._win = win
    webview.start()  # bloqueia até a janela fechar (no macOS tem de correr na thread principal)
    return True


def main(abrir=None, *, simular: bool = False, opcoes: Opcoes | None = None, flash: str | None = None,
         env: str | None = None, entradas=(), so_esquema: bool = False, inicio_se_falhar: bool = False) -> int:
    """A janela única. Sem `abrir`, começa no Início; com `abrir` (pasta ou .pcb_sim),
    no Preparar desse projeto, ou já a simular com `simular`. Se o projeto não abrir:
    erro no terminal (SystemExit), ou o Início com o erro, com `inicio_se_falhar` (app)."""
    global api_atual
    opcoes = opcoes or Opcoes()
    app = Aplicacao(opcoes)
    estado = inicio.Estado()
    estado.carregar = lambda f: app.abrir(f)
    estado.aberto = app.aberto
    httpd_inicio = inicio.servir(estado)
    httpd = server.serve(app, port=opcoes.porta)
    app.url_inicio = f"http://127.0.0.1:{httpd_inicio.server_address[1]}/"
    app.url_projeto = f"http://127.0.0.1:{httpd.server_address[1]}/"
    try:
        url = app.url_projeto
        if abrir is not None:
            try:
                app.abrir(abrir, flash=flash, env=env, entradas=entradas, so_esquema=so_esquema)
            except Exception as e:  # noqa: BLE001
                if not inicio_se_falhar:
                    if isinstance(e, ErroJanela):
                        raise SystemExit(str(e)) from None
                    raise
                traceback.print_exc()
                abrir = None
                from . import traducao

                url = app.url_inicio + "?erro=" + quote(traducao.texto_erro(f"Não deu para abrir o projeto: {inicio._mensagem(e)}"))
            if abrir is not None and simular:
                try:
                    app.simular()
                except ErroJanela as e:  # ex.: placa sem MCU: a janela abre no Preparar e diz porquê
                    print(f"Erro: {e}", file=sys.stderr)
                    app.erro = str(e)
        else:
            url = app.url_inicio
        api_atual = Api(app, estado)
        if not abrir_janela(url, api_atual, projeto=abrir is not None):
            print("A janela precisa do pywebview: pip install pywebview", file=sys.stderr)
            print(f"(Enquanto isso, a interface está em {url}; Ctrl+C para sair)")
            threading.Event().wait()
    except KeyboardInterrupt:
        pass
    finally:
        api_atual = None
        app.fechar()
        httpd.shutdown()
        httpd_inicio.shutdown()
    return 0
