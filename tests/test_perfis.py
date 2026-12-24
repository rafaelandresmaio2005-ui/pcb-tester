"""Erros encontrados ao usar o pcbsim como dez perfis diferentes de utilizador (relatório de
5 dez 2026): ficheiros estragados, valores impossíveis e pedidos estranhos dão mensagens
claras em vez de um traceback, e nada falha calado."""

import json
import shutil
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from pcbsim import board, espaco, inicio, kicad, modelos3d, multimetro, osciloscopio, projeto_sim, servidor_mcp, termica
from pcbsim.cli import _build, carregar_projeto, main
from pcbsim.sexpr import SExprError

EX = Path(__file__).resolve().parent.parent / "examples"


@pytest.fixture
def blink(tmp_path) -> Path:
    d = tmp_path / "blink"
    shutil.copytree(EX / "blink", d, ignore=shutil.ignore_patterns(".pcbsim"))
    return d


def _amb(alvo):
    cfg, sch, pcb, _, usar = carregar_projeto(alvo)
    nl = kicad.load(sch, use_kicad_cli=False)
    amb, _, _, _ = _build(nl, sch, usar, cfg, pcb)
    return amb


def _mensagens(amb, gravidade=None):
    return [a.mensagem for a in amb.avisos if gravidade is None or a.gravidade == gravidade]


# --- ficheiros KiCad estragados ---------------------------------------------------------


def test_kicad_cortado_ou_binario_da_mensagem_com_o_nome(blink, capsys):
    pcb = blink / "blink.kicad_pcb"
    pcb.write_text(pcb.read_text(encoding="utf-8")[:4000], encoding="utf-8")
    assert main(["validar", str(blink / "blink.pcb_sim"), "--sem-kicad-cli"]) == 1
    err = capsys.readouterr().err
    assert "Erro: blink.kicad_pcb:" in err and "cortado ou estragado" in err and "Traceback" not in err
    (blink / "blink.kicad_sch").write_bytes(bytes(range(128, 256)) * 20)
    assert main(["importar", str(blink / "blink.kicad_sch"), "--sem-kicad-cli"]) == 1
    assert "blink.kicad_sch: não é um ficheiro de texto do KiCad" in capsys.readouterr().err
    # Na janela (Início), a mensagem é a mesma, sem o nome da classe Python.
    assert inicio._mensagem(SExprError("x.kicad_pcb: S-expression incompleta")) == "x.kicad_pcb: S-expression incompleta"


# --- valores e fichas ---------------------------------------------------------------------


@pytest.mark.parametrize("valor", ["abc", "-330"])
def test_resistencia_com_valor_ilegivel_e_um_erro(blink, valor):
    for f in (blink / "blink.kicad_sch", blink / "blink.kicad_pcb"):
        f.write_text(f.read_text(encoding="utf-8").replace('"Value" "330"', f'"Value" "{valor}"'), encoding="utf-8")
    erros = _mensagens(_amb(blink / "blink.pcb_sim"), "erro")
    assert any(m.startswith(f"R1: não consigo ler o valor '{valor}'") for m in erros)


def test_ficha_termica_com_erros_aparece(blink, monkeypatch, tmp_path):
    casa = tmp_path / "casa"
    monkeypatch.setenv("PCBSIM_CASA", str(casa))
    pasta = casa / "biblioteca" / "termicos"
    pasta.mkdir(parents=True)
    (pasta / "minha.toml").write_text('[[termico]]\nid = "q"\nreconhecer.footprint = ["(["]\ntheta_ja_c_w = 10\nt_max_c = 155\n')
    avisos = _mensagens(_amb(blink / "blink.pcb_sim"), "aviso")
    assert any(m.startswith("Ficha térmica ignorada:") and "minha.toml" in m and "expressão regular" in m for m in avisos)


def test_aviso_termico_so_de_potencia_nao_diz_temperatura_acima():
    temps = {"D1": {"p_w": 0.0754, "t_c": 67.0, "t_max_c": 100.0, "p_max_w": 0.075, "margem_c": 33, "estado": "excesso", "ficha": "LED"}}
    m = termica.avisos(temps)[0].mensagem
    assert m.startswith("D1: dissipa 75,4 mW, acima do máximo (75,0 mW); chega a 67 °C (máx. 100 °C)")
    assert "acima do máximo (100" not in m


# --- .pcb_sim com tipos errados -------------------------------------------------------------


@pytest.mark.parametrize("texto, msg", [
    ('[externo]\nid = "B"\n', "[[externo]] (com dois parênteses retos)"),
    ('placa = "abc"\n', "placa tem de ser uma tabela"),
    ('[placa]\nesquematico = "x.kicad_sch"\n[firmware]\npasta = 42\n', "[firmware] pasta tem de ser texto"),
    ('nome = 5\n', "nome tem de ser texto"),
    ('[[externo]]\nid = "E"\ntipo = "entrada"\nconector = "J1.1"\n[externo.parametros]\nnivel = 7\n', "nivel tem de ser 0 ou 1"),
])
def test_pcb_sim_com_tipos_errados(texto, msg):
    with pytest.raises(projeto_sim.ErroPcbSim) as e:
        projeto_sim.de_dict(projeto_sim.tomllib.loads('formato = "pcb_sim"\nversao = 1\n' + texto))
    assert msg in str(e.value)


def test_pcb_sim_sem_esquematico_e_pasta_que_nao_existe(tmp_path):
    f = tmp_path / "vazio.pcb_sim"
    f.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="falta o esquemático"):
        carregar_projeto(f)
    with pytest.raises(SystemExit, match="nada não existe"):
        carregar_projeto(tmp_path / "nada")


def test_gpio_que_nao_existe_no_mcu(blink):
    f = blink / "blink.pcb_sim"
    cfg = projeto_sim.carregar(f)
    cfg.externos[0]["gpio"] = 500
    projeto_sim.guardar(cfg)
    with pytest.raises(projeto_sim.ErroPcbSim, match="GPIO500 não existe"):
        _amb(f)


def test_conector_que_nao_existe(blink):
    f = blink / "blink.pcb_sim"
    cfg = projeto_sim.carregar(f)
    cfg.externos.append({"id": "X", "tipo": "led", "conector": "J99.7"})
    projeto_sim.guardar(cfg)
    assert any(m.startswith("X: não há nenhum J99 na placa") for m in _mensagens(_amb(f)))


def test_escala_do_modelo_3d_tem_de_ser_positiva(tmp_path):
    step = tmp_path / "m.step"
    step.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n")
    for escala in (0, -1):
        with pytest.raises(modelos3d.ErroModelo, match="maior do que 0"):
            modelos3d.importar(str(step), footprint="R_0603", escala=escala)


# --- terminal ------------------------------------------------------------------------------


@pytest.mark.parametrize("args, msg", [
    (["--gpio", "abc"], "usa G=0, G=1 ou G=z"),
    (["--gpio", "2=x"], "usa G=0, G=1 ou G=z"),
    (["--gpio", "99=1"], "GPIO99 não é um pino do MCU"),
    (["--fechado", "NAOHA"], "não há nenhum NAOHA"),
    (["--aberto", "NAOHA"], "não há nenhum NAOHA"),
    (["--fechado", "R1"], "R1 não é um botão nem um interruptor"),
])
def test_spice_recusa_gpios_e_botoes_que_nao_existem(blink, args, msg):
    with pytest.raises(SystemExit, match=msg):
        main(["spice", str(blink / "blink.pcb_sim"), "--sem-kicad-cli", *args])


def test_entrada_depois_do_fim_e_negativa(capsys):
    from pcbsim.cli import agendar_entradas

    class Botao:
        nivel = 0
        p = board.Periferico("botao", "SW1", 4, "baixo", "N")

    class Sim:
        models = [Botao()]
        agenda: list = []

        def agendar(self, t, ref, v):
            self.agenda.append((t, ref, v))

    s = Sim()
    agendar_entradas(s, ["SW1=1@99"], duracao=0.3)
    assert "depois do fim da simulação" in capsys.readouterr().out and s.agenda == [(99.0, "SW1", True)]
    with pytest.raises(SystemExit, match="não pode ser negativo"):
        agendar_entradas(s, ["SW1=1@-5"])


# --- placa sem MCU ---------------------------------------------------------------------------


def test_sem_mcu_energia_osciloscopio_e_multimetro(capsys):
    assert main(["validar", str(EX / "sem-mcu" / "sem-mcu.pcb_sim")]) in (0, 1)
    linha = next(x for x in capsys.readouterr().out.splitlines() if "Energia: J1" in x)
    assert "J1: 0 mA em repouso, até 0 mA" not in linha and "com os botões e interruptores fechados" in linha

    from pcbsim.sim import Simulacao

    amb = _amb(EX / "sem-mcu" / "sem-mcu.pcb_sim")
    sim = Simulacao(amb, None, passo_s=0.01)
    disp = osciloscopio.pedido(sim, {"canais": "abc"})
    assert not any(c["id"] == osciloscopio.UART for c in disp["disponiveis"]) and disp["canais"] == {}
    assert multimetro.formatar(-4e-41, "A") == "0,0 µA"


# --- espaço de trabalho ----------------------------------------------------------------------


def test_espaco_json_que_nao_e_objeto_fica_guardado(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PCBSIM_CASA", str(tmp_path))
    (tmp_path / "espaco.json").write_text("[]")
    assert espaco.Espaco.carregar().projetos == []
    assert "estava ilegível" in capsys.readouterr().out and list(tmp_path.glob("espaco-estragado-*.json"))


def test_importar_a_mesma_pasta_avisa(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("PCBSIM_CASA", str(tmp_path / "casa"))
    monkeypatch.setenv("PCBSIM_ESPACO", str(tmp_path / "placas"))
    d = tmp_path / "kicad" / "blink"
    shutil.copytree(EX / "blink", d, ignore=shutil.ignore_patterns(".pcbsim", "*.pcb_sim"))
    assert main(["projetos", "--importar-kicad", str(d)]) == 0
    assert "já estava importada" not in capsys.readouterr().out
    assert main(["projetos", "--importar-kicad", str(d)]) == 0
    assert "Aviso: esta pasta já estava importada como blink" in capsys.readouterr().out
    # A janela Início pergunta antes de criar a cópia.
    httpd = inicio.servir(inicio.Estado())
    url = f"http://127.0.0.1:{httpd.server_address[1]}/importar-kicad"
    try:
        def pedir(corpo):
            req = urllib.request.Request(url, json.dumps(corpo).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())

        j = pedir({"pasta": str(d)})
        assert [p["id"] for p in j["duplicado"]] == ["blink", "blink-2"] and len(j["projetos"]) == 2
        j = pedir({"pasta": str(d), "duplicar": True})
        assert "duplicado" not in j and len(j["projetos"]) == 3
    finally:
        httpd.shutdown()


# --- servidores (janela e MCP) ------------------------------------------------------------


def test_janela_recusa_corpos_que_nao_sao_objetos():
    from pcbsim import janela, server

    app = janela.Aplicacao()
    app.abrir(EX / "sem-mcu" / "sem-mcu.pcb_sim")
    httpd = server.serve(app, port=0)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        def post(caminho, corpo):
            req = urllib.request.Request(base + caminho, json.dumps(corpo).encode(), {"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read())

        assert post("/entrada", [1, 2]) == (400, {"erro": "pedido inválido"})
        assert post("/medir", "texto") == (400, {"erro": "pedido inválido"})
        assert post("/config", {"externos": "x", "guardar": False})[0] == 400
    finally:
        httpd.shutdown()
        app.fechar()


def test_mcp_nunca_sai_com_systemexit_e_valida_o_ambiente(tmp_path):
    def chamar(nome, **args):
        r = servidor_mcp.tratar({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": nome, "arguments": args}})
        return r["result"]["isError"], r["result"]["content"][0]["text"]

    erro, t = chamar("netlist_spice", projeto=str(tmp_path / "nada"))
    assert erro and "não existe" in t
    erro, t = chamar("temperaturas", projeto=str(EX / "blink"), ambiente_c=-300)
    assert erro and "entre -60 e 200" in t
    erro, t = chamar("netlist_spice", projeto=str(EX / "blink"), gpios={"abc": 1})
    assert erro and "gpios é um objeto" in t
