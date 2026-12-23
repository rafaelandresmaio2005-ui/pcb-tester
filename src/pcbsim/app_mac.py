"""Arranque do pcbsim como aplicação do macOS (PCBSim.app), sem Terminal.

    PCBSim.app/Contents/MacOS/PCBSim                  executável (Python embutido)
    PCBSim.app/Contents/Resources/python              Python com o pcbsim e as dependências
    PCBSim.app/Contents/Resources/ferramentas         QEMU com o patch, arduino-cli, pio, ngspice (libngspice)

O que faz, por esta ordem:

1. recebe o .pcb_sim do Finder (duplo clique ou arrastar para o ícone); uma pasta
   do KiCad sem .pcb_sim é primeiro importada para o espaço de trabalho;
2. abre a janela única (janela.py): no Preparar desse projeto ou, aberta sem
   ficheiro, no Início (lista de projetos, importar do KiCad). O separador Simular
   compila o firmware (a primeira vez pode descarregar a toolchain do PlatformIO ou
   o core esp32 do arduino-cli) e mostra a saída no Monitor série da própria janela;
3. um .pcb_sim aberto no Finder com a janela aberta abre-se nela, no Preparar;
4. um erro aparece num alerta ou na janela, e tudo o que o pcbsim escreve fica em
   ~/Library/Logs/pcbsim/pcbsim.log.

Também corre fora do .app (`python -m pcbsim.app_mac [ficheiro]`), com as
ferramentas que o pcbsim encontra sozinho.
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import traceback
from pathlib import Path

REGISTO = Path.home() / "Library" / "Logs" / "pcbsim" / "pcbsim.log"


def recursos() -> Path | None:
    """Contents/Resources do PCBSim.app, quando se corre de dentro dele."""
    exe = Path(sys.executable).resolve()
    if exe.parent.name == "MacOS" and exe.parent.parent.name == "Contents":
        return exe.parent.parent / "Resources"
    return None


def preparar_ambiente() -> None:
    """Ferramentas do .app nas variáveis do pcbsim e um PATH de Terminal (o Finder dá um PATH mínimo)."""
    os.environ.pop("PYTHONHOME", None)  # do lançador; não passar a outros Pythons (toolchains)
    res = recursos()
    if res is not None:
        f = res / "ferramentas"
        for var, caminho in (
            ("PCBSIM_QEMU", f / "qemu" / "bin" / "qemu-system-xtensa"),
            ("PCBSIM_PIO", f / "bin" / "pio"),
            ("PCBSIM_ARDUINO_CLI", f / "bin" / "arduino-cli"),
            ("PCBSIM_NGSPICE", f / "ngspice" / "lib" / "libngspice.0.dylib"),
            ("PCBSIM_NGSPICE_CM", f / "ngspice" / "lib" / "ngspice"),
            ("SPICE_SCRIPTS", f / "ngspice" / "share" / "ngspice" / "scripts"),
        ):
            if caminho.exists() and not os.environ.get(var):
                os.environ[var] = str(caminho)
        extra = [str(f / "bin")]
    else:
        extra = []
    extra += ["/opt/homebrew/bin", "/usr/local/bin", "/Applications/KiCad/KiCad.app/Contents/MacOS"]
    atual = os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin").split(":")
    os.environ["PATH"] = ":".join(extra + [p for p in atual if p not in extra])


class _Saida:
    """stdout/stderr para o ficheiro de registo (e para o Terminal, se houver)."""

    def __init__(self, ficheiro, original=None):
        self.f, self.original = ficheiro, original

    def write(self, s):
        self.f.write(s)
        self.f.flush()
        if self.original is not None:
            try:
                self.original.write(s)
            except (OSError, ValueError):
                pass
        return len(s)

    def flush(self):
        self.f.flush()

    def isatty(self):
        return False


def _redirecionar() -> list[_Saida]:
    REGISTO.parent.mkdir(parents=True, exist_ok=True)
    f = open(REGISTO, "a", encoding="utf-8", buffering=1)
    import time

    f.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} · pcbsim {sys.argv[1:]} =====\n")
    tty = sys.stdout is not None and sys.stdout.isatty()
    saidas = [_Saida(f, sys.stdout if tty else None), _Saida(f, sys.stderr if tty else None)]
    sys.stdout, sys.stderr = saidas
    return saidas


def _no_espaco(alvo: str) -> str:
    """Uma pasta do KiCad sem .pcb_sim arrastada para o ícone é importada para o espaço
    de trabalho (a pasta da placa só é lida; os builds ficam em ~/Documents/pcbsim-placas)."""
    from . import espaco, projeto_sim

    p = Path(alvo)
    if not (p.is_dir() or p.suffix == ".kicad_pro") or (p.is_dir() and projeto_sim.encontrar(p)):
        return alvo
    esp = espaco.Espaco.carregar()
    if ja := esp.importados_de(p):  # arrastar outra vez a mesma pasta abre o projeto que já existe
        return next(pl["pcb_sim"] for pl in ja[-1]["placas"] if Path(pl["pcb_sim"]).exists())
    novo = esp.importar_kicad(p)
    esp.guardar()
    print(f"Projeto importado para {novo['placas'][0]['pcb_sim']}")
    return novo["placas"][0]["pcb_sim"]


def _ganchos_pywebview() -> None:
    """Um .pcb_sim aberto no Finder com a janela aberta abre-se nela (no Preparar)."""
    import objc
    import AppKit
    from webview.platforms import cocoa

    from . import inicio, janela

    def abrir_outro(self, _app, nomes):
        _app.replyToOpenOrPrint_(AppKit.NSApplicationDelegateReplySuccess)
        api = janela.api_atual
        if api is None or api._win is None or not nomes:
            return
        alvo = str(nomes[0])

        def trabalho():  # ler a placa demora: fora da thread do Cocoa
            try:
                api._abrir_ficheiro(_no_espaco(alvo))
            except Exception as e:  # noqa: BLE001 — aparece na janela e no registo
                traceback.print_exc()
                api._mostrar_erro(inicio._mensagem(e))

        threading.Thread(target=trabalho, daemon=True).start()

    objc.classAddMethods(cocoa.BrowserView.AppDelegate, [objc.selector(abrir_outro, selector=b"application:openFiles:", signature=b"v@:@@")])


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    preparar_ambiente()
    _redirecionar()

    import AppKit
    import Foundation

    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
    estado = {"ficheiros": [a for a in argv if not a.startswith("-psn_")], "lancada": False}

    def parar():
        app.stop_(None)
        # o stop_ só se nota depois do próximo evento
        ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
            AppKit.NSEventTypeApplicationDefined, Foundation.NSMakePoint(0, 0), 0, 0, 0, None, 0, 0, 0
        )
        app.postEvent_atStart_(ev, True)

    def alerta(titulo: str, texto: str) -> None:
        a = AppKit.NSAlert.alloc().init()
        a.setMessageText_(titulo)
        a.setInformativeText_(texto[-3000:])
        a.addButtonWithTitle_("OK")
        a.addButtonWithTitle_("Ver o registo")
        app.activateIgnoringOtherApps_(True)
        if a.runModal() == AppKit.NSAlertSecondButtonReturn:
            subprocess.run(["open", "-a", "Console", str(REGISTO)])

    def menu():
        barra = AppKit.NSMenu.alloc().init()
        item = AppKit.NSMenuItem.alloc().init()
        barra.addItem_(item)
        sub = AppKit.NSMenu.alloc().init()
        sub.addItemWithTitle_action_keyEquivalent_("Sair do pcbsim", "terminate:", "q")
        item.setSubmenu_(sub)
        app.setMainMenu_(barra)

    # --- 1. que projeto abrir (o Finder manda-o logo a seguir ao arranque) ------
    class Delegado(AppKit.NSObject):
        def application_openFiles_(self, _app, nomes):
            estado["ficheiros"] += [str(n) for n in nomes]
            _app.replyToOpenOrPrint_(AppKit.NSApplicationDelegateReplySuccess)
            if estado["lancada"]:
                parar()

        def applicationDidFinishLaunching_(self, _n):
            # Com um ficheiro do Finder, o application:openFiles: chega antes disto.
            estado["lancada"] = True
            parar()

        def applicationShouldTerminate_(self, _app):
            return AppKit.NSTerminateNow

    delegado = Delegado.alloc().init()
    app.setDelegate_(delegado)
    menu()
    app.run()
    _ganchos_pywebview()
    alvo = estado["ficheiros"][-1] if estado["ficheiros"] else None
    if alvo is not None:
        try:
            alvo = _no_espaco(alvo)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            alerta("O pcbsim não conseguiu importar o projeto", f"{type(e).__name__}: {e}")
            alvo = None

    # --- 2. a janela única (Início, Preparar, Simular) ---------------------------
    from . import janela

    try:
        return janela.main(alvo, inicio_se_falhar=True) or 0
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        alerta("O pcbsim parou com um erro", f"{type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
