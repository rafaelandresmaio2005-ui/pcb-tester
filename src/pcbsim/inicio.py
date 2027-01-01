"""Página Início da app: a lista dos projetos, importar do KiCad e abrir um .pcb_sim.

A página é a página inicial do OrcaSlicer (ui/orca/, AGPL-3.0) ligada ao pcbsim por
ui/ponte.js: as mensagens que lá iam para o C++ vêm para este servidor.

É o separador Início da janela única (janela.py): escolhido um projeto, este
servidor pede à aplicação que o abra (`Estado.carregar`) e a página passa ao
separador Preparar do projeto. Com um projeto aberto, os separadores Preparar e
Simular voltam a ele sem o ler outra vez (`Estado.aberto`).

O servidor só escuta em 127.0.0.1 e só aceita POST com JSON (um site qualquer não
consegue enviar application/json para aqui sem CORS, que nunca damos).
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, espaco, estaticos, traducao

ESTATICOS = {
    "/": "ui/inicio.html",
    "/inicio.html": "ui/inicio.html",
    "/inicio.css": "ui/inicio.css",
    "/ponte.js": "ui/ponte.js",
}


# Página dos donativos (a mesma do .github/FUNDING.yml). Abre no browser do sistema: os
# pagamentos são todos lá, a app não recebe nem guarda nada.
URL_DONATIVOS = "https://github.com/sponsors/rafaelandresmaio2005-ui"


class Estado:
    """Ligação do Início à aplicação: o .pcb_sim escolhido e o projeto aberto."""

    def __init__(self):
        self.abrir: str | None = None  # o último .pcb_sim escolhido na lista
        self.lock = threading.Lock()
        self.ao_abrir = None  # chamado depois de responder ao /abrir
        self.carregar = None  # (ficheiro) -> endereço da página do projeto; levanta erro se não abrir
        self.cancelados: set[str] = set()  # importações que o utilizador cancelou a meio
        self.aberto = None  # () -> {"nome", "ir", "fase"} do projeto aberto, ou None
        self.config_claude: Path | None = None  # outra configuração do Claude Desktop (testes); None = a do sistema


def _publico(esp: espaco.Espaco, estado: Estado | None = None) -> dict:
    return {
        "projetos": esp.listar(),
        "preferencias": {
            "tema": esp.preferencias.get("tema", "escuro"),
            "idioma": esp.preferencias.get("idioma", "pt"),
        },
        "raiz": str(espaco.raiz()),
        "versao": __version__,
        "donativos": URL_DONATIVOS,
        "aberto": estado.aberto() if estado is not None and estado.aberto is not None else None,
    }


def servir(estado: Estado, host: str = "127.0.0.1", port: int = 0) -> ThreadingHTTPServer:
    ficheiros = estaticos.tabela(ESTATICOS)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # silencioso
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ficheiros:
                rel = ficheiros[path]
                corpo = estaticos.ler(rel)
                if rel.endswith(".html"):
                    corpo = estaticos.com_tema(corpo)
                self._send(200, corpo, estaticos.tipo(rel))
            elif path == "/projetos":
                try:
                    self._json(200, _publico(espaco.Espaco.carregar(), estado))
                except espaco.ErroEspaco as e:
                    self._json(500, {"erro": str(e)})
            elif path == "/claude-desktop":
                from . import servidor_mcp

                self._json(200, servidor_mcp.estado_claude_desktop(estado.config_claude))
            elif path.startswith("/miniatura/"):
                pid = path.rsplit("/", 1)[1]
                try:
                    p = espaco.Espaco.carregar().projeto(pid)
                except espaco.ErroEspaco:
                    self._send(404, b"nao encontrado", "text/plain")
                    return
                svg = espaco.miniatura(p["placas"][0]["pcb_sim"])
                if svg is None:
                    self._send(404, b"sem miniatura", "text/plain")
                else:
                    self._send(200, svg.encode(), "image/svg+xml; charset=utf-8")
            else:
                self._send(404, b"nao encontrado", "text/plain")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._send(415, b"so JSON", "text/plain")
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 100_000)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError
            except (ValueError, json.JSONDecodeError):
                self._json(400, {"erro": traducao.texto_erro("pedido inválido")})
                return
            if path == "/claude-desktop":
                self._ligar_claude()
                return
            if path == "/cancelar-importar":  # fora do lock: a importação a cancelar tem-no
                if body.get("pedido"):
                    estado.cancelados.add(str(body["pedido"]))
                self._json(200, {"ok": True})
                return
            try:
                with estado.lock:
                    esp = espaco.Espaco.carregar()
                    resposta = self._acao(path, body, esp)
                    if resposta is None:
                        self._send(404, b"nao encontrado", "text/plain")
                        return
                    esp.guardar()
            except espaco.ErroEspaco as e:
                self._json(400, {"erro": traducao.texto_erro(str(e))})
                return
            except Exception as e:  # noqa: BLE001 — mostrar na janela em vez de falhar calado
                self._json(500, {"erro": traducao.texto_erro(_mensagem(e))})
                return
            if path == "/abrir" and estado.carregar is not None:
                # Lê o projeto (KiCad, cobre, placa 3D) e passa-o ao Preparar. Fora do
                # lock: a aplicação também atualiza a lista de projetos.
                try:
                    resposta["ir"] = estado.carregar(resposta["abrir"])
                except Exception as e:  # noqa: BLE001
                    self._json(400, {"erro": traducao.texto_erro(_mensagem(e)), **_publico(esp, estado)})
                    return
            self._json(200, {"ok": True, **resposta, **_publico(esp, estado)})
            if path == "/abrir" and estado.ao_abrir is not None:
                estado.ao_abrir()

        def _ligar_claude(self) -> None:
            """Só aqui (o utilizador carregou no botão e confirmou) se muda a configuração do Claude Desktop."""
            from . import servidor_mcp

            try:
                with estado.lock:
                    f, copia = servidor_mcp.instalar_com_copia(estado.config_claude)
            except (servidor_mcp.ErroFerramenta, OSError) as e:
                self._json(400, {"erro": traducao.texto_erro(str(e)), "estado": servidor_mcp.estado_claude_desktop(estado.config_claude)})
                return
            self._json(200, {"ok": True, "config": str(f), "copia": str(copia) if copia else None,
                             "estado": servidor_mcp.estado_claude_desktop(estado.config_claude)})

        def _acao(self, path: str, body: dict, esp: espaco.Espaco) -> dict | None:
            texto = lambda k: str(body.get(k) or "").strip()  # noqa: E731
            if path == "/importar-kicad":
                ja = esp.importados_de(texto("pasta")) if texto("pasta") and not body.get("duplicar") else []
                if ja:  # a janela pergunta antes de criar uma cópia
                    return {"duplicado": [{"id": p["id"], "nome": p["nome"]} for p in ja]}
                notas: list[str] = []
                p = esp.importar_kicad(texto("pasta"), texto("firmware") or None, texto("nome") or None, notas=notas,
                                       cancelado=lambda: str(body.get("pedido") or "") in estado.cancelados)
                return {"projeto": p["id"], "notas": notas}
            if path == "/importar-pcb_sim":
                p = esp.registar(texto("ficheiro"))
                return {"projeto": p["id"]}
            if path == "/renomear":
                esp.renomear(texto("id"), texto("nome"))
                return {}
            if path == "/remover":
                esp.remover(texto("id"))
                return {}
            if path == "/limpar":
                esp.projetos = []  # só a lista: os ficheiros ficam no disco
                return {}
            if path == "/tema":
                esp.definir_tema(texto("tema"))
                return {}
            if path == "/idioma":
                lang = texto("idioma")
                esp.definir_idioma(lang)
                traducao.aplicar_idioma_sistema(lang)
                return {"idioma": lang, "textos": estaticos.textos_idioma(lang)}
            if path == "/abrir":
                p = esp.projeto(texto("id"))
                f = Path(p["placas"][0]["pcb_sim"])
                if not f.exists():
                    raise espaco.ErroEspaco(f"{f} já não existe (foi movido ou apagado?)")
                esp.marcar_aberto(f)
                estado.abrir = str(f)
                return {"abrir": str(f)}
            return None

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _mensagem(e: BaseException) -> str:
    """Texto de um erro para a janela (o SystemExit do carregar_projeto traz a mensagem)."""
    if isinstance(e, SystemExit):
        return str(e.code)
    from . import firmware, janela, kicad, projeto_sim, qemu
    from .sexpr import SExprError

    if isinstance(e, (espaco.ErroEspaco, janela.ErroJanela, kicad.KicadError, firmware.FirmwareError, qemu.QemuError, projeto_sim.ErroPcbSim, SExprError)):
        return str(e)
    return f"{type(e).__name__}: {e}"


class Api:
    """Funções da janela chamadas pelo JavaScript (pywebview js_api): diálogos do sistema."""

    def __init__(self, estado: Estado):
        self._estado, self._win = estado, None

    def escolher_pasta(self, inicial: str = "") -> str:
        import webview

        r = self._win.create_file_dialog(webview.FOLDER_DIALOG, directory=inicial or str(Path.home()))
        return (r if isinstance(r, str) else r[0]) if r else ""

    def escolher_kicad(self) -> str:
        """Uma pasta, ou o .kicad_pro (no Finder é mais fácil escolher o ficheiro)."""
        import webview

        from . import traducao

        r = self._win.create_file_dialog(
            webview.OPEN_DIALOG,
            directory=str(Path.home()),
            file_types=traducao.filtros_dialogo(("Projeto KiCad (*.kicad_pro;*.kicad_sch)", "Todos os ficheiros (*.*)")),
        )
        return (r if isinstance(r, str) else r[0]) if r else ""

    def escolher_pcb_sim(self) -> str:
        import webview

        from . import traducao

        r = self._win.create_file_dialog(
            webview.OPEN_DIALOG,
            directory=str(espaco.raiz() if espaco.raiz().exists() else Path.home()),
            file_types=traducao.filtros_dialogo(("Projeto NeoSim (*.pcb_sim)",)),
        )
        return (r if isinstance(r, str) else r[0]) if r else ""

    def mostrar(self, caminho: str) -> bool:
        """Mostra o ficheiro no Finder (só caminhos de projetos da lista)."""
        esp = espaco.Espaco.carregar()
        if esp.por_ficheiro(Path(caminho)) is None or sys.platform != "darwin":
            return False
        subprocess.run(["open", "-R", caminho], check=False)
        return True

    def donativos(self) -> bool:
        """Abre a página dos donativos no browser do sistema (o endereço é fixo, não vem da página)."""
        import webbrowser

        return webbrowser.open(URL_DONATIVOS)


def main() -> int:
    """`pcbsim inicio`: a janela única, no Início."""
    from . import janela

    return janela.main()
