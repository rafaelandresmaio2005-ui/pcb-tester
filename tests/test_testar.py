"""`pcbsim testar`: o ficheiro de cenários, as esperas, as avarias em cópias e uma corrida sem firmware."""

import json
import shutil
from pathlib import Path

import pytest

from pcbsim import avarias as av
from pcbsim import cli, cobre, cosim, kicad, spice, testar

EXEMPLOS = Path(__file__).parent.parent / "examples"


def escrever(tmp_path, corpo, projeto="p.pcb_sim"):
    (tmp_path / projeto).touch()
    f = tmp_path / "cenarios.toml"
    f.write_text(f'formato = "cenarios"\nversao = 1\nprojeto = "{projeto}"\n{corpo}', encoding="utf-8")
    return f


ESPERA = '[[cenario.espera]]\nref = "D1"\nvalor = true\n'


def cen(extra="", espera=ESPERA):
    return f'[[cenario]]\nnome = "a"\nduracao_s = 2\n{extra}\n{espera}'


# --- o ficheiro --------------------------------------------------------------------------------------------


def test_le_um_ficheiro_e_junta_o_inicio_de_todos(tmp_path):
    f = testar.ler(escrever(tmp_path, 'inicio = ["J1=1"]\n' + cen('inicio = ["J2=0"]\nentradas = ["CAN=100#01@50@1.5"]')))
    c = f.cenarios[0]
    assert (c.inicio, c.duracao_s, c.simula) == (["J1=1", "J2=0"], 2.0, True)
    assert testar.separar_entrada(c.entradas[0]) == ("CAN", "100#01@50", 1.5)


@pytest.mark.parametrize("corpo, erro", [
    (cen("durcao = 3"), "durcao"),
    (cen(espera=""), "não verificava nada"),
    (cen('entradas = ["SW1=1@2"]'), "depois do fim"),
    (cen('entradas = ["SW1=1"]'), "REF=valor@segundos"),
    (cen('avarias = ["partir R1"]'), "partir R1"),
    (cen(espera=ESPERA + "aos_s = 5\n"), "fora dos 2 s"),
    (cen(espera=ESPERA + "durante_s = [1, 3]\n"), "caber nos 2 s"),
    (cen(espera=ESPERA + "nunca = false\n"), "nunca só pode ser true"),
    (cen(espera='[[cenario.espera]]\nref = "D1"\n'), "falta o que comparar"),
    (cen(espera='[[cenario.espera]]\ntensao = "+5V"\n'), "min_v ou max_v"),
    (cen(espera="[[cenario.espera]]\nserie = '('\n"), "expressão regular"),
    (cen(espera="[[cenario.espera]]\nserie = 'x'\nsequencia = ['a']\n"), "primeiro grupo"),
    (cen(espera="[[cenario.espera]]\nserie = 'x'\naos_s = 1\n"), "entre_s"),
    (cen(espera="[[cenario.espera]]\nserie = 'x'\ntensao = 'y'\n"), "um e um só"),
    (cen() + cen(), "dois com este nome"),
    ("", "nenhum [[cenario]]"),
])
def test_um_ficheiro_mal_escrito_e_um_erro(tmp_path, corpo, erro):
    with pytest.raises(testar.ErroCenario) as e:
        testar.ler(escrever(tmp_path, corpo))
    assert erro in str(e.value)


def test_encontra_os_cenarios_do_projeto(tmp_path):
    with pytest.raises(testar.ErroCenario, match="não há cenários"):
        testar.ficheiro_do_projeto(tmp_path)
    f = escrever(tmp_path, cen())
    assert testar.ficheiro_do_projeto(tmp_path) == testar.ficheiro_do_projeto(tmp_path / "p.pcb_sim") == f


# --- as esperas --------------------------------------------------------------------------------------------


def ver(e, valores):
    """O resultado da espera `e` com estes valores, um a cada 0,1 s."""
    agora = [None]
    v = testar.Vigia(testar._espera({"ref": "X", **e}, "x", 10), lambda: agora[0])
    for i, x in enumerate(valores, 1):
        agora[0] = x
        v.passo(i / 10)
    return v.resultado()


@pytest.mark.parametrize("e, valores, ok", [
    ({"valor": True}, [False, True, False], True),
    ({"valor": True}, [False, False], False),
    ({"valor": 1}, [True], False),  # um 1 não é um "ligado"
    ({"valor": True, "aos_s": 0.2}, [False, True, False], True),
    ({"valor": True, "aos_s": 0.2}, [True, False, True], False),
    ({"valor": True, "aos_s": 0.9}, [True, True], False),  # não chegou lá
    ({"min": 2, "max": 3, "durante_s": [0.2, 0.3]}, [0, 2, 3, 9], True),
    ({"min": 2, "max": 3, "durante_s": [0.2, 0.4]}, [0, 2, 3, 9], False),
    ({"min": 5, "entre_s": [0.1, 0.2]}, [0, 0, 9], False),
    ({"min": 5, "nunca": True}, [0, 0, 9], False),
    ({"min": 5, "nunca": True}, [0, 1], True),
    ({"min": 0}, [None, None], False),  # net a flutuar
    ({"contem": "lig"}, ["desligado"], True),
])
def test_vigia_de_valores(e, valores, ok):
    assert ver(e, valores)[0] is ok


@pytest.mark.parametrize("e, ok", [
    ({"serie": r"-> (\w+)", "sequencia": ["A", "B"]}, True),
    ({"serie": r"-> (\w+)", "sequencia": ["A"]}, False),
    ({"serie": "-> B", "entre_s": [1.5, 2]}, True),
    ({"serie": "-> B", "entre_s": [0, 1]}, False),
    ({"serie": "->", "vezes": 2}, True),
    ({"serie": "->", "vezes": 1}, False),
    ({"serie": "erro", "nunca": True}, True),
    ({"serie": "-> A", "nunca": True, "entre_s": [1.5, 2]}, True),
    ({"serie": "-> A", "nunca": True}, False),
])
def test_acontecimentos(e, ok):
    linhas = [(1.0, "[1] X -> A", ""), (1.6, "[2] A -> B", ""), (1.7, "outra", "")]
    assert testar.ver_eventos(testar._espera(e, "x", 2), linhas)[0] is ok


def test_can_compara_o_id_em_numero_e_os_dados():
    tramas = [(0.5, "00000101", "0600AB")]
    assert testar.ver_eventos({"can": "101", "dados": "^06"}, tramas)[0]
    assert not testar.ver_eventos({"can": "101", "dados": "^07"}, tramas)[0]
    assert not testar.ver_eventos({"can": "102"}, tramas)[0]


# --- as avarias --------------------------------------------------------------------------------------------


def placa(nome):
    cfg, sch, pcb, _, usar = cli.carregar_projeto(EXEMPLOS / nome)
    return cfg, sch, pcb, usar, kicad.load(sch, use_kicad_cli=False)


def estragar(tmp_path, nome, *avarias):
    cfg, sch, pcb, usar, nl = placa(nome)
    antes = {f: f.read_bytes() for f in sch.parent.iterdir() if f.is_file()}
    p, amb = testar._com_avarias(list(avarias), cfg, sch, pcb, usar, nl, tmp_path / "copia", True)
    assert {f: f.read_bytes() for f in sch.parent.iterdir() if f.is_file()} == antes, "os originais não se tocam"
    assert p.sch.is_relative_to(tmp_path)
    return p, [a.mensagem for a in amb.avisos if a.gravidade == "erro"]


def test_cortar_uma_pista_da_erro(tmp_path):
    p, erros = estragar(tmp_path, "blink", "cortar LED_STATUS")
    assert any("Falta cobre na net LED_STATUS" in e for e in erros)
    antes, depois = (len(cobre.read_copper(f)[0]) for f in (EXEMPLOS / "blink/blink.kicad_pcb", p.pcb))
    assert antes - depois == 1  # uma pista só


def test_valor_errado_e_sobretensao_dao_erro(tmp_path):
    assert any("D1 nunca acende" in e for e in estragar(tmp_path / "a", "blink", "valor R1 = 33k")[1])
    assert any("Sobretensão" in e for e in estragar(tmp_path / "b", "blink", "tensao J2 = 6")[1])


def test_uma_peca_uma_net_ou_uma_fonte_que_nao_ha(tmp_path):
    for a in ("cortar NADA", "valor R99 = 1k", "tensao J9 = 5"):
        with pytest.raises(av.ErroAvaria):
            estragar(tmp_path, "blink", a)
    with pytest.raises(av.ErroAvaria, match="não usa o cobre"):
        estragar(tmp_path, "sem-mcu", "cortar GND")


def test_cortar_nao_conta_o_que_passa_por_dentro_de_uma_peca():
    """O SW2 da placa de relés liga por dentro os dois pads do pino 2: a pista entre eles não separa nada."""
    _, _, pcb, _, nl = placa("reles-4-canais")
    cb = cobre.load_copper(pcb)
    corte = av.onde_cortar(nl, cb, "/IO_0")
    fora = {i for i, it in enumerate(cb.itens) if it.origem in corte.origens}
    resto = cobre.connect([it for i, it in enumerate(cb.itens) if i not in fora])
    assert any(e.gravidade == "erro" and "IO_0" in e.mensagem for e in cobre.verify(nl, resto).erros)


def test_trocar_valor_so_muda_a_peca_pedida():
    t = '(kicad_sch (symbol (lib_id "Device:R") (property "Reference" "R1") (property "Value" "1k (a)")) ' \
        '(symbol (property "Reference" "R10") (property "Value" "2k")))'
    assert av.trocar_valor(t, "R1", '3"3') == (t.replace("1k (a)", '3\\"3'), 1)
    assert av.trocar_valor(t, "R2", "1") == (t, 0)


def test_varrimento_do_blink_apanha_tudo(tmp_path):
    lista = testar.lista_de_avarias(EXEMPLOS / "blink", True)
    assert lista["erros"] == []
    assert {g["tipo"] for g in lista["grupos"]} == {"pista", "tensao", "valor"}
    assert {g["resultado"] for g in testar.provar_avarias(EXEMPLOS / "blink", lista["grupos"], True)} == {"erro"}


# --- corridas ----------------------------------------------------------------------------------------------


@pytest.fixture
def sem_mcu(tmp_path):
    shutil.copytree(EXEMPLOS / "sem-mcu", tmp_path / "p", ignore=shutil.ignore_patterns(".pcbsim"))
    return tmp_path / "p"


def test_o_exemplo_passa_e_o_json_diz_porque(sem_mcu, tmp_path, capsys):
    assert cli.main(["testar", str(sem_mcu), "--json", str(tmp_path / "r.json"), "-j", "2"]) == 0
    r = json.loads((tmp_path / "r.json").read_text(encoding="utf-8"))
    assert [c["passou"] for c in r["cenarios"]] == [True] * 3
    assert "3 de 3 passaram" in capsys.readouterr().out


@pytest.mark.parametrize("corpo, porque", [
    ('entradas = ["SW1=1@0.2"]\n[[cenario.espera]]\nref = "D1"\nvalor = false\ndurante_s = [0, 0.5]\n', "estava sim"),
    ('entradas = ["SW9=1@0.2"]\n' + ESPERA, "SW9"),
    ('entradas = ["SW1=2@0.2"]\n' + ESPERA, "0 ou 1"),
    ('[[cenario.espera]]\nref = "D9"\nvalor = true\n', "não há D9"),
    ('[[cenario.espera]]\nref = "D1"\ncampo = "cheiro"\nvalor = true\n', "cheiro"),
    ('[[cenario.espera]]\ntensao = "+9V"\nmin_v = 1\n', "não há a net +9V"),
    ("[[cenario.espera]]\ncan = '101'\n", "nó CAN"),
    ('[[cenario.espera]]\naviso = "Falta cobre"\n', "não deu erro nenhum"),
])
def test_falha_e_diz_porque(sem_mcu, corpo, porque, capsys):
    f = sem_mcu / "cenarios.toml"
    f.write_text('formato = "cenarios"\nprojeto = "sem-mcu.pcb_sim"\nduracao_s = 0.5\n[[cenario]]\nnome = "a"\n' + corpo, encoding="utf-8")
    assert cli.main(["testar", str(f)]) == 1
    assert porque in capsys.readouterr().out


def test_erro_da_placa_faz_falhar_ate_se_ignorar(sem_mcu):
    net = sem_mcu / "sem-mcu.net"
    net.write_text(av.trocar_valor(net.read_text(encoding="utf-8"), "R1", "10")[0], encoding="utf-8")
    c = testar.Cenario("a", 0.2, espera=[{"ref": "D3", "valor": True}])
    r = testar.correr_cenario(sem_mcu / "sem-mcu.pcb_sim", c, None, sem_cli=True)
    assert not r["passou"] and "D1: passam" in r["falhas"][0]
    c.ignorar_erros = ["^D1: passam"]
    assert testar.correr_cenario(sem_mcu / "sem-mcu.pcb_sim", c, None, sem_cli=True)["passou"]


# --- o que os cenários apanharam no resto do pcbsim ----------------------------------------------------------


def test_o_sistema_de_tracao_recusa_o_que_nao_conhece():
    from pcbsim.board import Periferico
    from pcbsim.sim import TracaoModel

    m = TracaoModel(Periferico("pre_carga", "TS", -1, "", "", {"c_uf": 200.0}, local="externo", conector="J5"))
    for mal in ("f2_abert=1", "colados=pree"):
        with pytest.raises(ValueError):
            m.set(mal)
    assert m.transicoes == 0 and m.set("colados=pre, air_mais") and m.sistema.colados == {"pre", "air_mais"}
    assert m.set("c_uf=10")
    m.no_circuito = True  # já na netlist do ngspice: o condensador não se troca a meio, e dizia-se que sim
    with pytest.raises(ValueError, match="antes de a simulação"):
        m.set("c_uf=20")
    assert m.set("acumulador_v=100") and m.sistema.c_uf == 10


def test_uma_entrada_agendada_que_nao_entra_diz_se(tmp_path):
    from placas import LED, SW, J, R, ambiente, simulacao

    sim = simulacao(ambiente(tmp_path, J("J1", "+5V"), SW("SW1", "+5V", "A"), R("R1", "1k", "A", "B"), LED("D1", "B", "GND")))
    ditos = []
    sim.listeners.append(lambda e: ditos.append(e.dados.get("motivo", "")) if e.dados.get("estado") == "entrada recusada" else None)
    sim.agendar(0.0, "NADA", 1)
    sim._aplicar_pendentes(0.0)
    assert len(ditos) == 1 and "NADA" in ditos[0]


def test_ci_acima_do_maximo_da_ficha(tmp_path):
    assert not estragar(tmp_path / "a", "pisca-555", "tensao J1 = 18")[1]
    assert any("Sobretensão: o U1" in e and "18" in e for e in estragar(tmp_path / "b", "pisca-555", "tensao J1 = 19")[1])


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
@pytest.mark.parametrize("ate_onde, fica", [(1, True), (9, False)])
def test_o_ngspice_volta_a_tentar_ligar_a_placa(tmp_path, monkeypatch, ate_onde, fica):
    from placas import LED, SW, J, R, ambiente
    from pcbsim.sim import Simulacao

    sim = Simulacao(ambiente(tmp_path, J("J1", "+5V"), SW("SW1", "+5V", "A"), R("R1", "1k", "A", "B"), LED("D1", "B", "GND")), None)
    tentativas, iniciar = [], cosim.CoSim.iniciar

    def falha(self, *a):
        tentativas.append(self.tolerancias)
        if len(tentativas) <= ate_onde:
            raise spice.ErroSpice("doAnalyses: TRAN:  Timestep too small; time = 0.001")
        return iniciar(self, *a)

    monkeypatch.setattr(cosim.CoSim, "iniciar", falha)
    sim._tempo_spice = True
    try:
        assert sim._iniciar_tempo(0.0) is fica
        assert tentativas == list(cosim.TOLERANCIAS) and sim._tempo_spice is fica
    finally:
        sim._parar_cosim()
