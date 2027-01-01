"""Servidor interno da app: serve a interface, a geometria da placa e os eventos (SSE).

Só escuta em 127.0.0.1. A janela da app (pywebview) liga-se aqui; não há browser.

Serve uma simulação só (`serve(sim)`) ou a aplicação da janela única
(`janela.Aplicacao`), em que o projeto aberto passa do Preparar (sem QEMU) à
simulação e volta: aí a simulação "atual" muda e o servidor segue-a.
"""

from __future__ import annotations

import json
import queue
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import estaticos, modelos3d, testar_placa, traducao
from .sim import Evento, Simulacao

STATIC = {  # mais os de estaticos.COMUNS e os de ui/orca/
    "/": "ui/app.html",
    "/app.html": "ui/app.html",
    "/app.js": "ui/app.js",
    "/assistente.js": "ui/assistente.js",
    "/assistente.css": "ui/assistente.css",
    "/abas.js": "ui/abas.js",
    "/energia.js": "ui/energia.js",
    "/cobre.js": "ui/cobre.js",
    "/firmware.js": "ui/firmware.js",
    "/testes.js": "ui/testes.js",
    "/occt-worker.js": "ui/occt-worker.js",
    "/vendor/three.module.min.js": "ui/vendor/three.module.min.js",
    "/vendor/OrbitControls.js": "ui/vendor/OrbitControls.js",
    "/vendor/VRMLLoader.js": "ui/vendor/VRMLLoader.js",
    "/vendor/chevrotain.module.min.js": "ui/vendor/chevrotain.module.min.js",
    "/vendor/occt-import-js.js": "ui/vendor/occt-import-js.js",
    "/vendor/occt-import-js.wasm": "ui/vendor/occt-import-js.wasm",
}


def _imagem(projeto):
    """O firmware já compilado que o projeto da janela usa (--flash ou [firmware] do .pcb_sim), ou None."""
    if projeto is None:
        return None
    return projeto.flash or projeto.cfg.flash_path


class _Fixo:
    """Uma simulação só, sem separadores (testes e `serve(sim)`)."""

    fases = False

    def __init__(self, sim: Simulacao, editor=None):
        self.sim, self.editor = sim, editor

    def atual(self):
        return self.sim

    def placa(self) -> dict | None:
        return self.sim.placa

    def ouvir(self, fn) -> None:
        self.sim.listeners.append(fn)

    def estado(self) -> dict:
        return self.sim.snapshot()

    def reconfigurar(self, amb) -> None:
        self.sim.reconfigurar(amb)


def serve(sim, host: str = "127.0.0.1", port: int = 0, editor=None) -> ThreadingHTTPServer:
    """`sim`: uma Simulacao (com o `editor` dos periféricos, se houver) ou a
    janela.Aplicacao (que tem o seu editor e muda de simulação)."""
    ctx = sim if hasattr(sim, "atual") else _Fixo(sim, editor)
    clients: list[queue.Queue] = []
    lock = threading.Lock()
    enviados = [0]  # eventos já enviados: a janela sabe quais já estão no /estado que leu

    def broadcast(ev: Evento) -> None:
        dados = traducao.evento(ev.tipo, ev.dados)
        with lock:
            enviados[0] += 1
            msg = json.dumps({"n": enviados[0], "t": ev.t, "tipo": ev.tipo, "dados": dados}, ensure_ascii=False)
            for q in clients:
                q.put(msg)

    ctx.ouvir(broadcast)
    testes = testar_placa.NaJanela()
    ficheiros = estaticos.tabela(STATIC)

    def modelos_da_placa() -> tuple[list, Path]:
        # A lista é a da placa (não uma cópia): um modelo importado na janela
        # acrescenta-se lá e passa a poder ser pedido.
        placa = ctx.placa() or {}
        return placa.get("modelos3d", []), Path(placa.get("fonte", ".")).resolve().parent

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

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/assistente":
                self._assistente("GET", path, {})
            elif path in ficheiros:
                rel = ficheiros[path]
                corpo = estaticos.ler(rel)
                if rel.endswith(".html"):
                    corpo = estaticos.com_tema(corpo)
                self._send(200, corpo, estaticos.tipo(rel))
            elif path.startswith("/modelo/"):
                # Só os modelos que a placa referencia (nunca um caminho qualquer).
                modelos, projeto = modelos_da_placa()
                try:
                    i = int(path.rsplit("/", 1)[1])
                    if i < 0:
                        raise IndexError(i)
                    ficheiro = modelos[i]
                except (ValueError, IndexError):
                    self._send(404, b"nao encontrado", "text/plain")
                    return
                got = modelos3d.obter(ficheiro, projeto)
                if got is None:
                    self._send(404, b"sem modelo", "text/plain")
                else:
                    data, fmt = got
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("X-Formato", fmt)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(data)
            elif path == "/config":
                if ctx.editor is None:
                    self._send(404, b"sem editor", "text/plain")
                else:
                    self._json(200, ctx.editor.estado())
            elif path == "/estado":
                n = enviados[0]  # antes de ler o estado: um evento a mais não faz mal, um a menos perdia-se
                body = json.dumps({**traducao.estado_app(ctx.estado()), "n": n}, ensure_ascii=False).encode()
                self._send(200, body, "application/json; charset=utf-8")
            elif path == "/tempo":  # leve: a janela pede-o a cada segundo, que com a placa quieta não há eventos
                sim = ctx.atual()
                self._json(200, {"t": sim.tempo() if sim is not None else None})
            elif path == "/placa":
                self._send(200, json.dumps(ctx.placa() or {}, ensure_ascii=False).encode(), "application/json; charset=utf-8")
            elif path == "/eventos":
                # Na lista antes de responder: com a ligação aberta, a janela pede o /estado e não perde nenhum evento.
                q: queue.Queue = queue.Queue()
                with lock:
                    clients.append(q)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    while True:
                        try:
                            msg = q.get(timeout=15)
                            self.wfile.write(f"data: {msg}\n\n".encode())
                        except queue.Empty:
                            self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                finally:
                    with lock:
                        clients.remove(q)
            else:
                self._send(404, b"nao encontrado", "text/plain")

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _assistente(self, metodo: str, path: str, body: dict) -> None:
            from . import assistente

            code, res = assistente.pedido_http(getattr(ctx, "assistente", None), metodo, path, body, self.headers.get("Host") or "")
            self._json(code, traducao.assistente(res))

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            # Só pedidos JSON da própria janela (um site qualquer não consegue enviar
            # application/json para aqui sem autorização CORS, que nunca damos).
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                self._send(415, b"so JSON", "text/plain")
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(max(n, 0), 2_000_000)) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("o corpo tem de ser um objeto JSON")
            except (ValueError, json.JSONDecodeError):
                self._json(400, {"erro": traducao.texto_erro("pedido inválido")})
                return
            if path.startswith("/assistente/"):
                self._assistente("POST", path, body)
            elif path == "/tema":
                from . import espaco

                try:
                    esp = espaco.Espaco.carregar()
                    esp.definir_tema(str(body.get("tema") or ""))
                    esp.guardar()
                except espaco.ErroEspaco as e:
                    self._json(400, {"erro": traducao.texto_erro(str(e))})
                    return
                self._json(200, {"ok": True})
            elif path == "/idioma":
                from . import espaco

                try:
                    lang = str(body.get("idioma") or "")
                    esp = espaco.Espaco.carregar()
                    esp.definir_idioma(lang)
                    esp.guardar()
                    traducao.aplicar_idioma_sistema(lang)
                except espaco.ErroEspaco as e:
                    self._json(400, {"erro": traducao.texto_erro(str(e))})
                    return
                self._json(200, {"ok": True, "idioma": lang, "textos": estaticos.textos_idioma(lang)})
            elif path == "/entrada":
                v = body.get("valor")
                if isinstance(v, dict):  # sensor: {"temperatura_c": .., "humidade": ..}
                    v = {k: float(x) for k, x in v.items() if k in ("temperatura_c", "humidade", "carga_pct", "acelerar") and isinstance(x, (int, float))}
                elif isinstance(v, str) and len(v) <= 200:
                    pass  # nó CAN ("100#01") e sistema de tração ("f2_aberto=1")
                elif isinstance(v, list) and len(v) <= 64 and all(isinstance(x, str) and len(x) <= 40 for x in v):
                    pass  # nó CAN: a lista das mensagens periódicas
                elif not (isinstance(v, (int, float)) and not isinstance(v, bool)):
                    v = bool(v)
                atual = ctx.atual()
                ok = atual is not None and atual.entrada(str(body.get("ref", "")), v)
                self._json(200 if ok else 404, {"ok": ok})
            elif path == "/medir":
                from . import multimetro

                atual = ctx.atual()
                placa = getattr(getattr(atual, "ambiente", None), "dc", None)
                if placa is None:
                    self._json(404, {"erro": traducao.texto_erro("sem placa para medir")})
                    return
                modo = str(body.get("modo") or "v")
                try:
                    sol = atual.solucao_dc() if modo in ("v", "a") else None
                    m = multimetro.medir(placa, sol, modo, str(body.get("vermelha") or ""), str(body.get("preta") or "") or None,
                                         str(body.get("ref") or ""), atual.fechados(), getattr(atual, "tensao_no_ngspice", None),
                                         getattr(getattr(atual.ambiente, "quedas", None), "redes", None))
                except multimetro.ErroMedida as e:
                    self._json(400, {"erro": traducao.texto_erro(str(e))})
                    return
                self._json(200, traducao.medida(m.para_dict()))
            elif path == "/osciloscopio/ponta":
                from . import osciloscopio

                try:
                    self._json(200, osciloscopio.ponta(ctx.atual(), str(body.get("ponta") or "")))
                except osciloscopio.ErroPonta as e:
                    self._json(400, {"erro": traducao.texto_erro(str(e))})
            elif path == "/osciloscopio":
                from . import osciloscopio

                atual = ctx.atual()
                osc = getattr(atual, "osc", None)
                if osc is None:
                    self._json(404, {"erro": traducao.texto_erro("sem simulação")})
                    return
                self._json(200, traducao.osciloscopio(osciloscopio.pedido(atual, body)))
            elif path == "/cobre":
                atual = ctx.atual()
                r = atual.cobre(bool(body.get("tudo"))) if getattr(atual, "ambiente", None) is not None else None
                self._json(200 if r is not None else 404, r if r is not None else {"erro": traducao.texto_erro("sem o cobre da placa")})
            elif path == "/firmware":
                from . import estado_firmware

                atual, erro = ctx.atual(), ""
                if getattr(atual, "ambiente", None) is None:
                    self._json(404, {"erro": traducao.texto_erro("sem placa")})
                    return
                if body.get("reiniciar"):
                    erro = atual.reiniciar()
                elif isinstance(body.get("linha"), str) and len(body["linha"]) <= 500:
                    erro = atual.escrever_serie(body["linha"])
                if erro:
                    self._json(409, {"erro": traducao.texto_erro(erro)})
                    return
                r = estado_firmware.calcular(atual, getattr(getattr(ctx, "projeto", None), "fw", None), _imagem(getattr(ctx, "projeto", None)))
                self._json(200 if r is not None else 404, traducao.estado_firmware(r) if r is not None else {"erro": traducao.texto_erro("sem placa")})
            elif path == "/energia":
                atual = ctx.atual()
                r = atual.fluxo(bool(body.get("tudo"))) if getattr(atual, "ambiente", None) is not None else None
                self._json(200 if r is not None else 404, traducao.energia(r) if r is not None else {"erro": traducao.texto_erro("sem placa")})
            elif path == "/termica":
                from . import termica

                atual = ctx.atual()
                amb = getattr(atual, "ambiente", None)
                if amb is None or getattr(amb, "termica", None) is None:
                    self._json(404, {"erro": traducao.texto_erro("sem placa")})
                    return
                ta = body.get("ambiente_c")
                ta = float(ta) if isinstance(ta, (int, float)) and not isinstance(ta, bool) and -60 <= ta <= 200 else None
                temps = atual.temperaturas(ta, tudo=bool(body.get("tudo"))) or {}
                ta = ta if ta is not None else amb.termica.t_ambiente
                r = {**termica.resumo(temps), "ambiente_c": ta}
                ult = amb.termica.ultima
                if body.get("mapa") and ult is not None:
                    r["mapa"] = ult.mapa(ta)
                self._json(200, r)
            elif path == "/testar":
                r = testes.pedido(ctx, body)
                self._json(404 if set(r) == {"erro"} else 200, traducao.resultado_testes(r))
            elif path == "/fase" and ctx.fases:
                r = ctx.mudar_fase(str(body.get("fase") or ""))
                if r.get("erro"):
                    r = {**r, "erro": traducao.texto_erro(r["erro"])}
                self._json(400 if r.get("erro") else 200, r)
            elif path == "/config" and ctx.editor is not None:
                from .projeto_sim import ErroPcbSim

                editor = ctx.editor
                externos = body.get("externos") or []
                if not isinstance(externos, list) or not all(isinstance(e, dict) for e in externos):
                    self._json(400, {"erro": traducao.texto_erro("externos tem de ser uma lista de periféricos")})
                    return
                try:
                    visto = body.get("versao")
                    amb = editor.aplicar(externos, body.get("caminho") or None, bool(body.get("guardar", True)), visto if isinstance(visto, str) else None)
                except ErroPcbSim as e:
                    self._json(400, {"erro": traducao.texto_erro(str(e))})
                    return
                except Exception as e:  # noqa: BLE001 — mostrar na janela em vez de falhar calado
                    self._json(500, {"erro": f"{type(e).__name__}: {e}"})
                    return
                ctx.reconfigurar(amb)
                self._json(
                    200,
                    {
                        "ok": True,
                        **editor.estado(),
                        "avisos": [{**a.__dict__, "mensagem": traducao.texto_mensagem(a.mensagem)} if traducao._en() else a.__dict__ for a in amb.avisos],
                    },
                )
            else:
                self._send(404, b"nao encontrado", "text/plain")

    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd
