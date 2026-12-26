"""Espaço de trabalho (lista de projetos) e servidor da janela Início."""

import json
import shutil
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pcbsim import cli, espaco, inicio, projeto_sim

EX = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def ambiente(tmp_path, monkeypatch):
    monkeypatch.setenv("PCBSIM_CASA", str(tmp_path / "casa"))
    monkeypatch.setenv("PCBSIM_ESPACO", str(tmp_path / "placas"))
    return tmp_path


@pytest.fixture
def placa_ro(ambiente) -> Path:
    """Cópia de uma placa sem .pcb_sim, como uma pasta do KiCad do Rafael."""
    d = ambiente / "kicad" / "Reles 4 Canais"
    shutil.copytree(EX / "reles-4-canais", d, ignore=shutil.ignore_patterns(".pcbsim", "*.pcb_sim"))
    return d


def _foto(pasta: Path) -> dict:
    return {str(p.relative_to(pasta)): p.stat().st_mtime_ns for p in pasta.rglob("*")}


def test_slug():
    assert espaco.slug("ELP Precharge (v2)") == "elp-precharge-v2"
    assert espaco.slug("Pré-carga ç") == "pre-carga-c"
    assert espaco.slug("###") == "projeto"


def test_indice_vazio_e_ida_e_volta(ambiente):
    esp = espaco.Espaco.carregar()
    assert esp.projetos == [] and esp.listar() == []
    esp.definir_tema("claro")
    esp.guardar()
    doc = json.loads((ambiente / "casa" / "espaco.json").read_text())
    assert doc["formato"] == "pcbsim-espaco" and doc["preferencias"] == {"tema": "claro"}
    assert espaco.Espaco.carregar().preferencias["tema"] == "claro"
    with pytest.raises(espaco.ErroEspaco):
        esp.definir_tema("roxo")


def test_indice_estragado_nao_se_perde(ambiente):
    f = ambiente / "casa" / "espaco.json"
    f.parent.mkdir(parents=True)
    f.write_text("{ isto não é json")
    assert espaco.Espaco.carregar().projetos == []
    assert list(f.parent.glob("espaco-estragado-*.json"))


def test_importar_kicad_nao_mexe_na_pasta(ambiente, placa_ro):
    antes = _foto(placa_ro)
    esp = espaco.Espaco.carregar()
    p = esp.importar_kicad(placa_ro, nome="Relés 4 canais")
    esp.guardar()
    assert _foto(placa_ro) == antes  # só leitura
    assert p["id"] == "reles-4-canais" and p["nome"] == "Relés 4 canais"
    f = Path(p["placas"][0]["pcb_sim"])
    assert f == ambiente / "placas" / "reles-4-canais" / "reles-4-canais.pcb_sim"
    cfg = projeto_sim.carregar(f)
    assert cfg.esquematico_path == (placa_ro / "reles-4-canais.kicad_sch").resolve()
    assert cfg.firmware_path == (placa_ro / "firmware").resolve()
    assert cfg.externos, "os periféricos encontrados ficam no ficheiro"
    r = p["placas"][0]["resumo"]
    assert r["mcu"] and r["componentes"] > 10 and r["firmware"] is True
    # O simular lê o ficheiro e os builds ficam ao lado dele, não na pasta do KiCad.
    cfg2, sch, pcb, fw, usar = cli.carregar_projeto(f)
    assert cfg2.pasta == f.parent and usar
    # Importar outra vez dá outro id (nunca escreve por cima).
    p2 = esp.importar_kicad(placa_ro, nome="Relés 4 canais")
    assert p2["id"] == "reles-4-canais-2"


def test_importar_kicad_firmware_noutra_pasta(ambiente, placa_ro):
    fw = ambiente / "Firmware"
    shutil.move(placa_ro / "firmware", fw)
    esp = espaco.Espaco.carregar()
    p = esp.importar_kicad(placa_ro / "reles-4-canais.kicad_sch", firmware=fw, analisar=False)
    cfg = projeto_sim.carregar(p["placas"][0]["pcb_sim"])
    assert cfg.firmware_path == fw.resolve()
    with pytest.raises(espaco.ErroEspaco, match="platformio"):
        esp.importar_kicad(placa_ro, firmware=ambiente)


def test_importar_kicad_erros(ambiente):
    esp = espaco.Espaco.carregar()
    with pytest.raises(espaco.ErroEspaco, match="não existe"):
        esp.importar_kicad(ambiente / "nada")
    (ambiente / "vazia").mkdir()
    with pytest.raises(espaco.ErroEspaco, match="kicad_sch"):
        esp.importar_kicad(ambiente / "vazia")


def test_registar_pcb_sim_e_recentes(ambiente):
    d = ambiente / "blink"
    shutil.copytree(EX / "blink", d, ignore=shutil.ignore_patterns(".pcbsim"))
    esp = espaco.Espaco.carregar()
    p = esp.registar(d / "blink.pcb_sim")
    assert esp.registar(d / "blink.pcb_sim") is p  # não duplica
    assert p["origem"]["tipo"] == "pcb_sim" and p["placas"][0]["resumo"]["pcb"] is True
    with pytest.raises(espaco.ErroEspaco):
        esp.registar(d / "blink.kicad_sch")
    q = esp.importar_kicad(EX / "potenciometro", analisar=False)
    esp.marcar_aberto(d / "blink.pcb_sim")
    assert [x["id"] for x in esp.listar()][0] == p["id"]  # o último aberto vem primeiro
    esp.renomear(q["id"], "Pot")
    assert esp.projeto(q["id"])["nome"] == "Pot"
    esp.remover(p["id"])
    assert (d / "blink.pcb_sim").exists()  # tirar da lista não apaga
    assert [x["id"] for x in esp.listar()] == [q["id"]]
    p = esp.registar(d / "blink.pcb_sim")
    (d / "blink.pcb_sim").unlink()
    assert {x["id"]: x["existe"] for x in esp.listar()} == {q["id"]: True, p["id"]: False}


def test_miniatura(ambiente):
    svg = espaco.miniatura(EX / "reles-4-canais" / "reles-4-canais.pcb_sim")
    assert svg.startswith("<svg") and 'mask id="furos"' in svg and 'fill="#1d5e36"' in svg and 'fill="#d8b25a"' in svg
    assert list((ambiente / "casa" / "miniaturas").glob("*.svg"))
    assert espaco.miniatura(ambiente / "nada.pcb_sim") is None


def _pedido(url, caminho, corpo=None):
    if corpo is None:
        with urllib.request.urlopen(url + caminho) as r:
            return r.status, r.read()
    req = urllib.request.Request(url + caminho, json.dumps(corpo).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_servidor_inicio(ambiente, placa_ro):
    estado = inicio.Estado()
    fechou = threading.Event()
    estado.ao_abrir = fechou.set
    httpd = inicio.servir(estado)
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        st, html = _pedido(url, "/")
        assert st == 200 and b'id="FileList"' in html and b'data-tema="escuro"' in html
        # A página do OrcaSlicer e o que ela usa (ui/orca/) são servidos; nada fora da lista.
        for f in ("/orca/global.css", "/orca/home.css", "/orca/home.js", "/orca/i18n.js", "/orca/jquery-3.6.0.min.js",
                  "/orca/img/i4.png", "/orca/icones/tab_home_active.svg", "/ponte.js", "/inicio.css", "/barra.css", "/sem-placa.svg"):
            assert _pedido(url, f)[0] == 200, f
        with urllib.request.urlopen(url + "/orca/img/i4.png") as r:
            assert r.headers["Content-Type"] == "image/png"
        for mau in ("/orca/LICENSE/..", "/orca/../espaco.py", "/../pyproject.toml", "/orca/nada.js"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(url + mau)
            assert e.value.code == 404, mau
        st, j = _pedido(url, "/importar-kicad", {"pasta": str(placa_ro), "nome": "Placa A"})
        assert st == 200 and j["projeto"] == "placa-a" and j["projetos"][0]["nome"] == "Placa A"
        st, j = _pedido(url, "/importar-kicad", {"pasta": str(ambiente / "nada")})
        assert st == 400 and "não existe" in j["erro"]
        st, svg = _pedido(url, "/miniatura/placa-a")
        assert st == 200 and svg.startswith(b"<svg")
        st, j = _pedido(url, "/tema", {"tema": "claro"})
        assert j["preferencias"]["tema"] == "claro"
        st, j = _pedido(url, "/abrir", {"id": "placa-a"})
        assert st == 200 and j["abrir"].endswith("placa-a.pcb_sim") and estado.abrir == j["abrir"]
        assert fechou.wait(5)  # o servidor responde primeiro e só depois fecha a janela
        assert j["projetos"][0]["aberto"]
        st, j = _pedido(url, "/remover", {"id": "placa-a"})
        assert j["projetos"] == []
        _pedido(url, "/importar-kicad", {"pasta": str(placa_ro), "nome": "B"})
        st, j = _pedido(url, "/limpar", {})
        assert st == 200 and j["projetos"] == [] and list((ambiente / "placas").glob("*/*.pcb_sim"))  # ficheiros ficam
        # Só JSON: um formulário de um site qualquer não passa.
        req = urllib.request.Request(url + "/remover", b"id=x", {"Content-Type": "application/x-www-form-urlencoded"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 415
    finally:
        httpd.shutdown()


def test_cli_projetos(ambiente, placa_ro, capsys):
    assert cli.main(["projetos"]) == 0
    assert "Ainda não há projetos" in capsys.readouterr().out
    assert cli.main(["projetos", "--importar-kicad", str(placa_ro), "--nome", "R4"]) == 0
    assert "Importado: R4" in capsys.readouterr().out
    assert cli.main(["projetos", "--remover", "nada"]) == 1


def test_importar_pelo_kicad_pro_encontra_o_firmware(ambiente, placa_ro):
    (placa_ro / "reles-4-canais.kicad_pro").write_text("{}")
    esp = espaco.Espaco.carregar()
    p = esp.importar_kicad(placa_ro / "reles-4-canais.kicad_pro", analisar=False)
    cfg = projeto_sim.carregar(p["placas"][0]["pcb_sim"])
    assert cfg.firmware_path == (placa_ro / "firmware").resolve()


def test_marcar_aberto_com_resumo_nao_le_o_kicad(ambiente, monkeypatch):
    d = ambiente / "blink"
    shutil.copytree(EX / "blink", d, ignore=shutil.ignore_patterns(".pcbsim"))
    monkeypatch.setattr(espaco, "_analisar", lambda cfg: pytest.fail("leu o KiCad outra vez"))
    esp = espaco.Espaco.carregar()
    p = esp.marcar_aberto(d / "blink.pcb_sim", {"mcu": "ESP32-X", "erros": 0})
    assert p["aberto"] and p["placas"][0]["resumo"]["mcu"] == "ESP32-X"
    esp.marcar_aberto(d / "blink.pcb_sim", {"erros": 2})
    assert esp.listar()[0]["placas"][0]["resumo"] == {**p["placas"][0]["resumo"], "erros": 2}
    assert len(esp.projetos) == 1


def test_janela_da_simulacao_com_o_estilo_do_orca(ambiente):
    from pcbsim import kicad_pcb
    from pcbsim.board import Ambiente
    from pcbsim.server import serve
    from pcbsim.sim import Simulacao

    esp = espaco.Espaco.carregar()
    esp.definir_tema("claro")
    esp.guardar()
    placa = kicad_pcb.parse_pcb(EX / "blink" / "blink.kicad_pcb")
    sim = Simulacao(Ambiente(None, [], []), Path("/nao/existe.bin"), qemu="/bin/true", placa=placa, nome="t")
    httpd = serve(sim, port=0)
    url = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        st, html = _pedido(url, "/")
        assert st == 200 and b'data-tema="claro"' in html and b'id="Barra"' in html and b"/orca/global.css" in html
        for f in ("/orca/global.css", "/barra.css", "/orca/icones/tab_home_active.svg", "/orca/icones/tab_preview_active.svg", "/app.js"):
            assert _pedido(url, f)[0] == 200, f
        st, j = _pedido(url, "/tema", {"tema": "escuro"})
        assert st == 200 and espaco.Espaco.carregar().preferencias["tema"] == "escuro"
        st, j = _pedido(url, "/tema", {"tema": "roxo"})
        assert st == 400
    finally:
        httpd.shutdown()


def test_botao_claude_desktop(tmp_path, monkeypatch):
    """O Início só lê a configuração do Claude Desktop; muda-a com o POST do botão, com cópia."""
    import sys

    cfg = tmp_path / "Claude" / "claude_desktop_config.json"
    estado = inicio.Estado()
    estado.config_claude = cfg
    httpd = inicio.servir(estado)
    url = f"http://127.0.0.1:{httpd.server_address[1]}"

    def ler():
        st, corpo = _pedido(url, "/claude-desktop")
        return st, json.loads(corpo)

    try:
        st, j = ler()
        assert st == 200 and not j["existe"] and not j["ligado"] and j["este"]["command"] == sys.executable
        assert not cfg.exists()  # ler não cria nada
        cfg.parent.mkdir()
        cfg.write_text(json.dumps({"mcpServers": {"pcbsim": {"command": "/nao/existe/python", "args": []}, "outro": {"command": "x"}}}))
        st, j = ler()
        assert j["ligado"] and not j["igual"] and "já não existe" in j["problema"]
        st, j = _pedido(url, "/claude-desktop", {})
        assert st == 200 and j["estado"]["igual"] and j["copia"]
        doc = json.loads(cfg.read_text())
        assert doc["mcpServers"]["outro"] == {"command": "x"} and doc["mcpServers"]["pcbsim"]["command"] == sys.executable
        assert "/nao/existe/python" in (tmp_path / "Claude" / j["copia"].rsplit("/", 1)[1]).read_text()
        # Uma configuração estragada não se muda: o erro vai para a janela.
        cfg.write_text("{")
        st, j = _pedido(url, "/claude-desktop", {})
        assert st == 400 and "não é JSON válido" in j["erro"] and cfg.read_text() == "{"
        # A app aberta numa cópia temporária do macOS não se liga (o caminho desaparece).
        cfg.write_text("{}")
        monkeypatch.setattr(sys, "executable", "/private/var/folders/x/AppTranslocation/ABC/d/PCBSim.app/Contents/Resources/python/bin/python3")
        st, j = _pedido(url, "/claude-desktop", {})
        assert st == 400 and "Aplicações" in j["erro"] and cfg.read_text() == "{}"
        assert "App Translocation" in ler()[1]["problema"]
    finally:
        httpd.shutdown()


def test_importar_sem_pasta_pede_uma(ambiente):
    with pytest.raises(espaco.ErroEspaco, match="escolhe a pasta"):
        espaco.Espaco.carregar().importar_kicad("  ")


def test_importacao_cancelada_nao_deixa_nada(ambiente, placa_ro):
    esp = espaco.Espaco.carregar()
    with pytest.raises(espaco.ErroEspaco, match="cancelada"):
        esp.importar_kicad(placa_ro, nome="X", cancelado=lambda: True)
    assert esp.projetos == [] and not list((ambiente / "placas").glob("*/*.pcb_sim"))


def test_miniatura_de_outra_versao_nao_serve(ambiente):
    ficheiro = EX / "reles-4-canais" / "reles-4-canais.pcb_sim"
    certa = espaco.miniatura(ficheiro)
    cache = next((ambiente / "casa" / "miniaturas").glob("*.svg"))
    velha = cache.with_name(cache.name.replace(f"-v{espaco.VERSAO_MINIATURA}-", "-"))
    cache.rename(velha)
    velha.write_text("<svg>velha</svg>")
    assert espaco.miniatura(ficheiro) == certa and not velha.exists()
