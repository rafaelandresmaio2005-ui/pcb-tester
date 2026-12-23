"""Janela única: Início, Preparar e Simular (janela.py, sim.Preparacao, servidor com fases).

Sem QEMU nem compilador: a compilação e a simulação são trocadas por versões falsas;
o que se testa é a passagem entre fases, o estado do Preparar que passa à simulação e
o que os servidores dizem à janela."""

import copy
import json
import re
import shutil
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pcbsim import cli, espaco, firmware, inicio, janela, projeto_sim, qemu, server, sim
from pcbsim.sim import Preparacao, Simulacao

EX = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def estacao(tmp_path, monkeypatch) -> Path:
    """Cópia do exemplo estacao (potenciómetro, sensor, ecrã, fonte) e um espaço de trabalho vazio."""
    monkeypatch.setenv("PCBSIM_ESPACO", str(tmp_path / "placas"))
    d = tmp_path / "estacao"
    shutil.copytree(EX / "estacao", d, ignore=shutil.ignore_patterns(".pcbsim"))
    monkeypatch.setattr(qemu, "find_qemu", lambda: "/bin/true")
    return d / "estacao.pcb_sim"


class _RunnerFalso(sim._SemQemu):
    def __init__(self, familia):
        super().__init__(familia)
        self.a_correr = False

    def running(self):
        return self.a_correr

    def stop(self):
        self.a_correr = False

    def set_inputs(self, *_):
        pass

    set_adc = set_i2c = set_can = hold_reset = reset = set_inputs


class SimFalsa(Simulacao):
    """Simulação sem QEMU: arranca e para."""

    iniciadas: list = []

    def _criar_runner(self, familia):
        return _RunnerFalso(familia)

    def start(self):
        self.runner.a_correr = True
        SimFalsa.iniciadas.append(self)
        self._emit("sistema", {"estado": "a correr"})


@pytest.fixture
def falsos(monkeypatch, tmp_path):
    """Compilação e simulação falsas. `ctl["bloquear"]` faz a compilação esperar."""
    ctl = {"chamadas": 0, "bloquear": None, "erro": None}
    flash = tmp_path / "flash.bin"
    flash.write_bytes(b"\xff" * 16)

    def build_flash(fw, env, out, familia="esp32", log=print, saida=None):
        ctl["chamadas"] += 1
        saida("linha 1 do compilador")
        if ctl["bloquear"] is not None:
            ctl["bloquear"].wait(5)
            saida("depois de esperar")
        if ctl["erro"]:
            raise firmware.FirmwareError(ctl["erro"])
        log(f"Imagem de flash: {flash}")
        return flash

    monkeypatch.setattr(cli, "_build_flash", build_flash)
    monkeypatch.setattr(janela, "Simulacao", SimFalsa)
    SimFalsa.iniciadas = []
    return ctl


def _esperar(cond, s=5.0):
    fim = time.monotonic() + s
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.01)
    return False


def _modelo(s, ref):
    return next(m for m in s.models if m.p.ref == ref)


# ---------------------------------------------------------------------------
# Preparar sem QEMU


def test_preparacao_estado_no_arranque(estacao):
    p = janela.ler_projeto(estacao, sem_kicad_cli=True)
    prep = Preparacao(copy.deepcopy(p.editor.amb), None, placa=p.placa, nome=p.nome)
    s = prep.snapshot()
    assert not s["a_correr"] and s["tempo"] == 0 and s["tem_placa"]
    cartoes = {c["ref"]: c for c in s["perifericos"]}
    # Sem os avisos "o firmware não vê": só se sabe quando o QEMU arrancar.
    assert cartoes["J3.1"]["firmware"] and cartoes["SHT1"]["firmware"]
    # A energia é a do instante 0 (a fonte já diz a corrente em repouso).
    assert cartoes["J2"]["energia"] and "mA" in cartoes["J2"]["texto"]
    with pytest.raises(RuntimeError):
        prep.start()

    eventos = []
    prep.listeners.append(eventos.append)
    for v in (1.0, 2.0, 2.5):  # arrastar o potenciómetro: fica só o último
        assert prep.entrada("J3.1", v)
    assert prep.entrada("SHT1", {"temperatura_c": 30})
    assert not prep.entrada("NADA", 1)
    assert prep.iniciais == [("J3.1", 2.5), ("SHT1", {"temperatura_c": 30})]
    assert _modelo(prep, "J3.1").tensao == 2.5
    assert any(e.tipo == "periferico" and e.dados["ref"] == "SHT1" for e in eventos)

    # Editar os periféricos (modelos novos) não perde o estado de arranque.
    prep.reconfigurar(copy.deepcopy(p.editor.amb))
    assert _modelo(prep, "J3.1").tensao == 2.5 and _modelo(prep, "SHT1").p.detalhes["temperatura_c"] == 30
    assert eventos[-1].tipo == "config"


# ---------------------------------------------------------------------------
# Aplicacao: Preparar -> compilar -> Simular -> Preparar


def test_fases_e_estado_que_passa_a_simulacao(estacao, falsos):
    app = janela.Aplicacao()
    eventos = []
    app.ouvir(eventos.append)
    assert app.estado()["fase"] == "inicio" and app.aberto() is None
    app.url_projeto = "http://projeto/"
    assert app.abrir(estacao) == "http://projeto/"
    assert app.fase == "preparar" and isinstance(app.sim, Preparacao)
    assert app.aberto() == {"nome": "estacao", "ir": "http://projeto/", "fase": "preparar", "ficheiro": str(estacao.resolve())}
    assert app.sim.entrada("J3.1", 2.5)

    app.simular()
    assert _esperar(lambda: app.fase == "simular")
    s = app.sim
    assert isinstance(s, SimFalsa) and s.runner.a_correr and SimFalsa.iniciadas == [s]
    assert _modelo(s, "J3.1").tensao == 2.5  # o estado do Preparar entra antes do arranque
    assert [e.dados["fase"] for e in eventos if e.tipo == "fase"] == ["a compilar", "simular"]
    linhas = [e.dados["linha"] for e in eventos if e.tipo == "compilacao"]
    assert linhas[0] == "linha 1 do compilador" and linhas[-1].startswith("Imagem de flash:")
    assert app.estado()["registo"] == linhas
    assert (estacao.parent / ".pcbsim" / "ambiente.json").exists()
    app.simular()  # já a simular: nada muda
    assert falsos["chamadas"] == 1

    app.preparar()
    assert app.fase == "preparar" and isinstance(app.sim, Preparacao) and not s.runner.a_correr
    assert _modelo(app.sim, "J3.1").tensao == 2.5  # o estado de arranque continua lá
    assert not any(e.tipo == "sistema" and e.dados.get("estado") == "parado" for e in eventos)  # desligada antes de parar
    assert app.mudar_fase("nada") == {"erro": "fase desconhecida: 'nada'"}

    app.fechar()
    assert app.sim is None and app.projeto is None and app.estado()["fase"] == "inicio"


def test_compilacao_falhada_volta_ao_preparar(estacao, falsos):
    falsos["erro"] = "a compilação falhou:\nsrc/main.cpp:3: erro"
    app = janela.Aplicacao()
    app.abrir(estacao)
    prep = app.sim
    app.simular()
    assert _esperar(lambda: app.fase == "preparar" and app.erro)
    assert app.erro.startswith("a compilação falhou") and app.sim is prep and not SimFalsa.iniciadas
    assert app.estado()["erro"] == app.erro


def test_voltar_ao_preparar_cancela_a_compilacao(estacao, falsos):
    falsos["bloquear"] = threading.Event()
    app = janela.Aplicacao()
    app.abrir(estacao)
    app.simular()
    assert _esperar(lambda: falsos["chamadas"] == 1)
    assert app.fase == "a compilar"
    app.sim.entrada("J3.1", 1.2)  # ainda se pode mudar o arranque enquanto compila
    app.preparar()
    assert app.fase == "preparar"
    falsos["bloquear"].set()
    time.sleep(0.2)
    assert app.fase == "preparar" and isinstance(app.sim, Preparacao) and not SimFalsa.iniciadas
    assert "depois de esperar" not in app.registo  # a saída da compilação cancelada já não conta
    assert _modelo(app.sim, "J3.1").tensao == 1.2  # mudado enquanto compilava: não se perde


def test_sem_qemu_nem_mcu(estacao, falsos, monkeypatch):
    app = janela.Aplicacao()
    app.abrir(estacao)
    monkeypatch.setattr(qemu, "find_qemu", lambda: None)
    app.simular()
    assert _esperar(lambda: app.fase == "preparar" and app.erro)
    assert "pcbsim instalar-qemu --compilar" in app.erro and falsos["chamadas"] == 0
    app.projeto.editor.amb.mcu = None
    assert "não tem um MCU" in app.mudar_fase("simular")["erro"]
    with pytest.raises(janela.ErroJanela):
        janela.Aplicacao().simular()


def test_entrada_do_terminal_so_na_primeira_simulacao(estacao, falsos):
    app = janela.Aplicacao()
    app.abrir(estacao, entradas=["J3.1=3@2"])
    app.simular()
    assert _esperar(lambda: app.fase == "simular")
    assert app.sim._agenda and app.projeto.entradas == []
    app.preparar()
    app.simular()
    assert _esperar(lambda: app.fase == "simular" and len(SimFalsa.iniciadas) == 2)
    assert not app.sim._agenda


# ---------------------------------------------------------------------------
# O projeto aberto acompanha o disco


@pytest.fixture
def app(estacao, falsos):
    a = janela.Aplicacao(janela.Opcoes(sem_kicad_cli=True))
    a.espera_s = 0.05
    a.eventos = []
    a.ouvir(a.eventos.append)
    yield a
    a.fechar()


def _sem_pistas(pasta):
    """Como se no KiCad se apagassem as pistas todas."""
    f = pasta / "estacao.kicad_pcb"
    texto = f.read_text(encoding="utf-8")
    novo = re.sub(r"\n\s*\(segment\b(?:[^()]|\([^()]*\))*\)", "", texto)
    assert novo != texto and "(segment" not in novo
    f.write_text(novo, encoding="utf-8")


def _erros(s):
    return [a for a in s.ambiente.avisos if a.gravidade == "erro"]


def _da(app, tipo):
    return [e.dados for e in app.eventos if e.tipo == tipo]


def test_simular_le_a_placa_como_esta_no_disco(estacao, app):
    app.espera_s = 60  # sem a vigia: é o próprio Simular que vê
    app.abrir(estacao)
    assert not _erros(app.sim)
    assert app.sim.entrada("J3.1", 2.5)
    _sem_pistas(estacao.parent)
    app.simular()
    assert _esperar(lambda: app.fase == "simular")
    assert _erros(app.sim) and any("estacao.kicad_pcb" in linha for linha in app.registo)
    assert _modelo(app.sim, "J3.1").tensao == 2.5


def test_preparar_volta_a_ler_quando_a_placa_muda(estacao, app):
    app.abrir(estacao)
    assert app.sim.entrada("J3.1", 2.5)
    time.sleep(0.3)
    assert not _da(app, "placa")  # nada mudou
    _sem_pistas(estacao.parent)
    assert _esperar(lambda: _da(app, "placa"))
    assert _da(app, "placa") == [{"vista": True, "erro": ""}]
    assert app.fase == "preparar" and _erros(app.sim) and _modelo(app.sim, "J3.1").tensao == 2.5


def test_a_simular_so_avisa_e_o_preparar_usa_a_nova(estacao, app):
    app.abrir(estacao)
    app.simular()
    assert _esperar(lambda: app.fase == "simular")
    s = app.sim
    _sem_pistas(estacao.parent)
    avisos = lambda: [d for d in _da(app, "sistema") if d.get("aviso")]  # noqa: E731
    assert _esperar(avisos)
    time.sleep(0.3)
    assert len(avisos()) == 1 and "estacao.kicad_pcb" in avisos()[0]["motivo"]
    assert app.sim is s and not _erros(s) and not _da(app, "placa")
    app.preparar()
    assert _esperar(lambda: _erros(app.sim))


def test_ficheiro_estragado_fica_com_a_versao_anterior(estacao, app):
    app.abrir(estacao)
    bom = estacao.read_text(encoding="utf-8")
    estacao.write_text("[[externo\n", encoding="utf-8")
    assert _esperar(lambda: _da(app, "placa"))
    assert "não deu para ler" in _da(app, "placa")[0]["erro"] and app.sim.models
    app.simular()
    assert _esperar(lambda: app.erro)
    assert app.fase == "preparar" and not SimFalsa.iniciadas
    estacao.write_text(bom, encoding="utf-8")
    app.simular()
    assert _esperar(lambda: app.fase == "simular")


def test_guardar_nao_apaga_o_que_mudou_no_disco(estacao, app):
    app.espera_s = 60
    app.abrir(estacao)
    ed = app.projeto.editor
    externos = ed.estado()["externos"]
    app.reconfigurar(ed.aplicar(externos))  # gravado pela própria janela: não conta como mudança
    assert not app.projeto.mudou()
    app.reconfigurar(ed.aplicar(externos))
    de_fora = estacao.read_text(encoding="utf-8") + "\n# escrito por outro programa\n"
    estacao.write_text(de_fora, encoding="utf-8")
    with pytest.raises(projeto_sim.ErroPcbSim, match="mudou no disco"):
        ed.aplicar(externos)
    assert estacao.read_text(encoding="utf-8") == de_fora
    ed.aplicar(externos, str(estacao.with_name("outro.pcb_sim")))  # com outro nome, sim
    assert estacao.read_text(encoding="utf-8") == de_fora


def test_firmware_que_nao_existe_e_um_erro(estacao, app):
    texto = estacao.read_text(encoding="utf-8")
    estacao.write_text(re.sub(r'(\[firmware\]\n)pasta = "[^"]*"', r'\1pasta = "nao-ha"', texto), encoding="utf-8")
    app.abrir(estacao)
    assert any("nao-ha" in a.mensagem for a in _erros(app.sim))
    app.simular()
    assert _esperar(lambda: app.erro)
    assert "nao-ha" in app.erro and not SimFalsa.iniciadas
    app.projeto.flash = str(estacao.with_name("nao-ha.bin"))
    app.simular()
    assert _esperar(lambda: "nao-ha.bin" in app.erro)


def test_stm32_na_janela_nao_pede_o_qemu(estacao, app, falsos, monkeypatch):
    app.espera_s = 60
    app.abrir(estacao)
    app.projeto.editor.amb.mcu.familia = "stm32f4"
    monkeypatch.setattr(qemu, "find_qemu", lambda: None)
    monkeypatch.setattr(janela.renode, "encontrar", lambda: None)
    app.simular()
    assert _esperar(lambda: app.erro)
    assert "Renode" in app.erro and "QEMU" not in app.erro
    monkeypatch.setattr(janela.renode, "encontrar", lambda: "/bin/true")
    app.simular()
    assert _esperar(lambda: app.fase == "simular")
    assert falsos["chamadas"] == 1


# ---------------------------------------------------------------------------
# Os dois servidores, como a janela os usa


def _pedido(url, corpo=None):
    if corpo is None:
        req = urllib.request.Request(url)
    else:
        req = urllib.request.Request(url, json.dumps(corpo).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_servidores_inicio_preparar_simular(estacao, falsos):
    esp = espaco.Espaco.carregar()
    pid = esp.registar(estacao)["id"]
    esp.guardar()
    app = janela.Aplicacao()
    estado = inicio.Estado()
    estado.carregar = app.abrir
    estado.aberto = app.aberto
    h_inicio, h_proj = inicio.servir(estado), server.serve(app, port=0)
    app.url_inicio = f"http://127.0.0.1:{h_inicio.server_address[1]}/"
    app.url_projeto = base = f"http://127.0.0.1:{h_proj.server_address[1]}/"
    eventos: list[dict] = []

    def ouvir_sse():
        try:
            with urllib.request.urlopen(base + "eventos", timeout=10) as r:
                for linha in r:
                    if linha.startswith(b"data: "):
                        eventos.append(json.loads(linha[6:]))
        except OSError:  # o servidor fechou (fim do teste)
            pass

    try:
        st, s = _pedido(base + "estado")
        assert st == 200 and s["fase"] == "inicio" and s["inicio"] == app.url_inicio  # a página volta ao Início
        assert _pedido(app.url_inicio + "projetos")[1]["aberto"] is None

        st, j = _pedido(app.url_inicio + "abrir", {"id": pid})
        assert st == 200 and j["ir"] == base and j["aberto"]["fase"] == "preparar" and j["aberto"]["nome"] == "estacao"
        st, s = _pedido(base + "estado")
        assert s["fase"] == "preparar" and not s["a_correr"] and {c["ref"] for c in s["perifericos"]} >= {"J3.1", "SHT1", "J2"}
        st, placa = _pedido(base + "placa")
        assert placa["componentes"]
        assert _pedido(base + "config")[1]["externos"]

        threading.Thread(target=ouvir_sse, daemon=True).start()
        assert _esperar(lambda: len(app.ouvintes) == 1)
        time.sleep(0.2)  # o cliente SSE liga-se
        assert _pedido(base + "entrada", {"ref": "J3.1", "valor": 2.0}) == (200, {"ok": True})
        assert app.sim.iniciais == [("J3.1", 2.0)]

        st, j = _pedido(base + "fase", {"fase": "simular"})
        assert st == 200 and j["fase"] in ("a compilar", "simular")
        assert _esperar(lambda: app.fase == "simular")
        assert _pedido(app.url_inicio + "projetos")[1]["aberto"]["fase"] == "simular"
        st, s = _pedido(base + "estado")
        assert s["fase"] == "simular" and s["a_correr"] and s["registo"]
        assert _esperar(lambda: any(e["tipo"] == "fase" and e["dados"]["fase"] == "simular" for e in eventos))
        tipos = [e["tipo"] for e in eventos]
        assert "compilacao" in tipos and tipos.index("compilacao") > tipos.index("fase")

        assert _pedido(base + "fase", {"fase": "outra"})[0] == 400
        assert _pedido(base + "fase", {"fase": "preparar"})[1]["fase"] == "preparar"

        # Um projeto que já não abre: o Início diz porquê.
        estacao.with_name("estacao.kicad_sch").unlink()
        st, j = _pedido(app.url_inicio + "abrir", {"id": pid})
        assert st == 400 and "não existe" in j["erro"]
    finally:
        app.fechar()
        h_proj.shutdown()
        h_inicio.shutdown()


# ---------------------------------------------------------------------------
# A janela (pywebview falso) e o js_api


class _JanelaFalsa:
    def __init__(self, url, **k):
        self.url, self.k, self.titulos, self.urls, self.js = url, k, [], [], []
        self.dialogo = None

    def create_file_dialog(self, *a, **k):
        return self.dialogo

    def set_title(self, t):
        self.titulos.append(t)

    def load_url(self, url):
        self.urls.append(url)

    def evaluate_js(self, js):
        self.js.append(js)


@pytest.fixture
def webview_falso(monkeypatch):
    criadas = []

    def create_window(titulo, url, **k):
        w = _JanelaFalsa(url, titulo=titulo, **k)
        criadas.append(w)
        return w

    mod = types.SimpleNamespace(create_window=create_window, start=lambda: None, OPEN_DIALOG=10, SAVE_DIALOG=30, FOLDER_DIALOG=20)
    monkeypatch.setitem(sys.modules, "webview", mod)
    return criadas


def test_janela_abre_no_preparar_ou_no_inicio(estacao, falsos, webview_falso):
    assert cli.main(["simular", str(estacao), "--preparar", "--sem-kicad-cli"]) == 0
    w = webview_falso[-1]
    assert w.k["titulo"] == "pcbsim" and w.url.startswith("http://127.0.0.1:") and isinstance(w.k["js_api"], janela.Api)
    assert falsos["chamadas"] == 0 and janela.api_atual is None  # --preparar: não compila; a janela fechou

    assert janela.main() == 0
    assert webview_falso[-1].url.endswith("/") and "?" not in webview_falso[-1].url

    with pytest.raises(SystemExit, match="Não encontrei"):
        janela.main(estacao.with_name("nada.pcb_sim"))
    assert janela.main(estacao.with_name("nada.pcb_sim"), inicio_se_falhar=True) == 0  # app: o Início com o erro
    assert "?erro=N%C3%A3o%20deu%20para%20abrir" in webview_falso[-1].url


def test_api_da_janela(estacao, falsos, webview_falso):
    app = janela.Aplicacao()
    app.url_projeto = "http://projeto/"
    api = janela.Api(app, inicio.Estado())
    # O pywebview percorre os atributos públicos do js_api: só funções.
    assert [a for a in dir(api) if not a.startswith("_") and not callable(getattr(api, a))] == []
    api._win = w = _JanelaFalsa("x")
    assert api.titulo("Placa — pcbsim") and w.titulos == ["Placa — pcbsim"]
    assert api.abrir() == {}  # cancelado
    w.dialogo = (str(estacao),)
    assert api.abrir() == {"ir": "http://projeto/"} and app.fase == "preparar"
    w.dialogo = (str(estacao.with_name("nada.pcb_sim")),)
    assert api.abrir()["erro"].startswith("Não encontrei")
    api._abrir_ficheiro(str(estacao))
    assert w.urls == ["http://projeto/"]
    api._mostrar_erro('falhou "isto"')
    assert w.js == ['window.pcbsimErro && window.pcbsimErro("falhou \\"isto\\"")']
    w.dialogo = None
    assert api.guardar_como() == "" and api.importar_modelo3d("NADA") == {"erro": "não há NADA na placa"}
