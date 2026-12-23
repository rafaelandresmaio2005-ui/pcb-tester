"""Placa sem MCU com o circuito no tempo (ngspice): 555, ampops, comparadores, portas lógicas.

Os testes da netlist correm sem a libngspice; os do ngspice são saltados sem ela."""

import itertools
import math
from pathlib import Path

import pytest

from pcbsim import cli, cosim, kicad, netlist_spice, projeto_sim, spice
from pcbsim.netlist import Component, Netlist, Pin
from pcbsim.sim import Simulacao

EX = Path(__file__).resolve().parent.parent / "examples"
PISCA = EX / "pisca-555" / "pisca-555.pcb_sim"
sem_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")

# Fichas só para os testes (na biblioteca do projeto, ao lado do esquemático): a biblioteca
# do pcbsim só cresce com peças de placas reais.
FICHAS = """
[[peca]]
id = "ampop-teste"
tipo = "ampop"
descricao = "Ampop duplo (teste)"
prioridade = 100
reconhecer.valor = ["^AMPOP2$"]
pinos = { vcc = ["V+"], vee = ["V-"] }
unidades = [ { mais = ["+A"], menos = ["-A"], saida = ["OA"] }, { mais = ["+B"], menos = ["-B"], saida = ["OB"] } ]
eletrico = { gbw_hz = 1e6, slew_v_us = 0.5, i_q_a = 1e-3 }

[[peca]]
id = "comparador-teste"
tipo = "comparador"
descricao = "Comparador de coletor aberto (teste)"
prioridade = 100
reconhecer.valor = ["^COMP_OC$"]
pinos = { vcc = ["V+"], gnd = ["GND"], mais = ["+"], menos = ["-"], saida = ["O"] }
eletrico = { saida = "coletor_aberto", r_on_ohm = 50 }

[[peca]]
id = "nand-teste"
tipo = "logica"
descricao = "Duas NAND de duas entradas (teste)"
prioridade = 100
reconhecer.valor = ["^NAND2$"]
pinos = { vcc = ["VCC"], gnd = ["GND"] }
unidades = [ { a = ["1A"], b = ["1B"], y = ["1Y"] }, { a = ["2A"], b = ["2B"], y = ["2Y"] } ]
eletrico = { funcao = "nand" }

[[peca]]
id = "inversor-st-teste"
tipo = "logica"
descricao = "Inversor Schmitt (teste)"
prioridade = 100
reconhecer.valor = ["^INV_ST$"]
pinos = { vcc = ["VCC"], gnd = ["GND"], a = ["A"], y = ["Y"] }
eletrico = { funcao = "not", schmitt = true, vt_mais_frac = 0.6, vt_menos_frac = 0.4 }

[[peca]]
id = "porta-estranha"
tipo = "logica"
descricao = "Porta com uma função que não existe (teste)"
prioridade = 100
reconhecer.valor = ["^PORTA_X$"]
pinos = { vcc = ["VCC"], gnd = ["GND"], a = ["A"], y = ["Y"] }
eletrico = { funcao = "talvez" }
"""


def _comp(ref, valor, lib, pinos):
    c = Component(ref, valor, lib, "")
    for num, (nome, net) in pinos.items():
        c.pins[num] = Pin(num, nome, net)
    return c


def _j1():
    return _comp("J1", "Power", "Connector:Conn_01x02", {"1": ("", "+5V"), "2": ("", "GND")})


def _r(ref, valor, a, b):
    return _comp(ref, valor, "Device:R", {"1": ("", a), "2": ("", b)})


def _amb(tmp_path, cs):
    (tmp_path / "pcbsim-biblioteca").mkdir(exist_ok=True)
    (tmp_path / "pcbsim-biblioteca" / "teste.toml").write_text(FICHAS)
    amb, *_ = cli._build(Netlist(components={c.ref: c for c in cs}), tmp_path / "placa.kicad_sch", False)
    return amb


def _amb_pisca(tensao=None):
    cfg, sch, pcb, _, cobre = cli.carregar_projeto(PISCA)
    if tensao is not None:
        cfg.externos = projeto_sim.externos_atuais(_amb_pisca())
        next(e for e in cfg.externos if e["tipo"] == "fonte").setdefault("parametros", {})["tensao_v"] = tensao
    amb, *_ = cli._build(kicad.load(sch, use_kicad_cli=False), sch, cobre, cfg=cfg, pcb=pcb)
    return amb


def _linha(ns, inicio):
    return next(x for x in ns.texto.splitlines() if x.startswith(inicio))


def _cards(sim):
    return {c["ref"]: c for c in sim.snapshot()["perifericos"]}


def _flancos(eventos, ref):
    """(t, aceso) de cada mudança da saída `ref`."""
    return [(e.t, e.dados["aceso"]) for e in eventos if e.tipo == "periferico" and e.dados.get("ref") == ref]


# --- netlist (sem a libngspice) ------------------------------------------------------


def test_netlist_do_555_usa_o_modelo_do_pcbsim():
    amb = _amb_pisca()
    assert amb.mcu is None
    ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails, externo=True, amperimetros=["D1"])
    assert "U1" not in ns.omitidos and ns.origem["U1"] == "ficha"
    x = _linha(ns, "XU1 ").split()
    # Portas do pcbsim_555: gnd trig out rst ctrl thr dis vcc (o TRIG e o THRES no mesmo nó).
    nets = ["GND", "/TEMPO", "/SAIDA", "/RESET", "Net-(U1-CV)", "/TEMPO", "/DESCARGA", "+5V"]
    assert x[1:9] == [ns.no(n) for n in nets] and x[9] == "pcbsim_555"
    assert f'.include "{netlist_spice.MODELOS_PCBSIM}"' in ns.texto.splitlines()
    assert netlist_spice.MODELOS_PCBSIM.is_file()
    # O amperímetro do LED: uma fonte de 0 V entre o díodo e o cátodo.
    assert ns.amperimetros == {"D1": "vam_d1#branch"}
    d1, vam = _linha(ns, "DD1 ").split(), _linha(ns, "VAM_D1 ").split()
    assert d1[2] == vam[1] == "D1_am" and vam[2] == ns.no("GND") and vam[3:] == ["DC", "0"]
    # A corrente da fonte de cada rail (para a energia): a fonte de 5 V no J1.
    assert ns.rails_fonte == {"+5V": "vj1#branch"} and _linha(ns, "VJ1 ").split()[1] == ns.no("+5V")


def test_netlist_dos_cis_comportamentais(tmp_path):
    cs = [
        _j1(),
        # Ampop duplo: só a unidade A tem a saída ligada; a B fica fora da netlist.
        _comp("U1", "AMPOP2", "x:AMPOP2", {"1": ("OA", "OUT"), "2": ("-A", "FB"), "3": ("+A", "IN"), "4": ("V-", "GND"),
                                           "8": ("V+", "+5V"), "5": ("+B", ""), "6": ("-B", ""), "7": ("OB", "")}),
        _comp("U2", "COMP_OC", "x:COMP", {"1": ("O", "CMP"), "2": ("-", "REF"), "3": ("+", "IN"), "4": ("GND", "GND"),
                                          "8": ("V+", "+5V")}),
        _comp("U3", "NAND2", "x:NAND", {"1": ("1A", "IN"), "2": ("1B", "CMP"), "3": ("1Y", "Y"), "7": ("GND", "GND"),
                                        "14": ("VCC", "+5V"), "4": ("2A", ""), "5": ("2B", ""), "6": ("2Y", "")}),
        _comp("U4", "INV_ST", "x:INV", {"1": ("A", "Y"), "2": ("Y", "Z"), "3": ("GND", "GND"), "5": ("VCC", "+5V")}),
        _comp("U5", "PORTA_X", "x:PX", {"1": ("A", "Y"), "2": ("Y", "W"), "3": ("GND", "GND"), "5": ("VCC", "+5V")}),
        _r("R1", "4k", "+5V", "IN"), _r("R2", "1k", "IN", "GND"), _r("R3", "10k", "OUT", "FB"), _r("R4", "10k", "FB", "GND"),
        _r("R5", "1k", "+5V", "REF"), _r("R6", "1k", "REF", "GND"), _r("R7", "10k", "+5V", "CMP"),
        _r("R8", "10k", "Z", "GND"), _r("R9", "10k", "W", "GND"),
    ]
    amb = _amb(tmp_path, cs)
    ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails)
    no = ns.no
    ampop = _linha(ns, "XU1_1 ").split()
    assert ampop[1:7] == [no("IN"), no("FB"), no("OUT"), no("+5V"), "0", "pcbsim_ampop"]
    assert "sr=500000" in ampop and "gbw=1e+06" in ampop
    assert "i_q=0.0005" in ampop  # a corrente da peça repartida pelas duas unidades
    assert not any(x.startswith("XU1_2 ") for x in ns.texto.splitlines())  # unidade B sem nada na saída
    comp = _linha(ns, "XU2 ").split()
    assert comp[1:7] == [no("IN"), no("REF"), no("CMP"), no("+5V"), "0", "pcbsim_comparador_oc"] and "r_on=50" in comp
    # NAND: um nível por entrada e a função dos dois (1 - a·b); a segunda porta não tem saída.
    assert _linha(ns, "XU3_1_e0 ").split()[1:6] == [no("IN"), "U3_1_l0", no("+5V"), "0", "pcbsim_nivel"]
    assert _linha(ns, "BU3_1_f ").endswith("V=1-V(U3_1_l0)*V(U3_1_l1)")
    assert _linha(ns, "XU3_1_y ").split()[1:6] == ["U3_1_f", no("Y"), no("+5V"), "0", "pcbsim_porta_saida"]
    assert not any(x.startswith("XU3_2") for x in ns.texto.splitlines())
    st = _linha(ns, "XU4_e0 ").split()
    assert st[5] == "pcbsim_nivel_st" and "vt_mais=0.6" in st and "vt_menos=0.4" in st
    assert _linha(ns, "BU4_f ").endswith("V=1-V(U4_l0)")
    # Uma função que não existe: a porta fica fora, com o motivo.
    assert "funcao talvez desconhecida" in ns.omitidos["U5"]
    assert ns.texto.count(".include") == 1


def test_555_sem_os_pinos_principais_fica_fora(tmp_path):
    (tmp_path / "pcbsim-biblioteca").mkdir()
    (tmp_path / "pcbsim-biblioteca" / "t.toml").write_text(
        '[[peca]]\nid = "t555"\ntipo = "temporizador"\ndescricao = "555 sem pinos (teste)"\nprioridade = 100\n'
        'reconhecer.valor = ["^T555$"]\npinos = { gnd = ["GND"], vcc = ["VCC"], saida = ["Q"] }\n')
    cs = [_j1(), _comp("U1", "T555", "x:T555", {"1": ("GND", "GND"), "3": ("Q", "Q"), "8": ("VCC", "+5V")}), _r("R1", "1k", "Q", "GND")]
    amb, *_ = cli._build(Netlist(components={c.ref: c for c in cs}), tmp_path / "placa.kicad_sch", False)
    ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails)
    assert "faltam pinos" in ns.omitidos["U1"] and "pcbsim_555" not in ns.texto


def test_ficha_dos_tipos_com_modelo_tem_de_ter_os_papeis():
    import tomllib

    from pcbsim import biblioteca

    fichas = {d["id"]: d for d in tomllib.loads(FICHAS)["peca"]}
    fichas |= {d["id"]: d for d in tomllib.loads((PISCA.parent / "pcbsim-biblioteca" / "ne555.toml").read_text())["peca"]}
    for fid, d in fichas.items():
        if fid != "porta-estranha":
            assert biblioteca.validar_ficha(d).tipo == d["tipo"]
    with pytest.raises(biblioteca.ErroFicha, match="funcao talvez desconhecida"):
        biblioteca.validar_ficha(fichas["porta-estranha"])
    sem_limiar = dict(fichas["NE555"], pinos={k: v for k, v in fichas["NE555"]["pinos"].items() if k != "limiar"})
    with pytest.raises(biblioteca.ErroFicha, match="precisa dos papéis limiar"):
        biblioteca.validar_ficha(sem_limiar)
    # Ampop duplo com a saída só na primeira unidade: falta na segunda.
    meio = dict(fichas["ampop-teste"], unidades=[{"mais": ["+A"], "menos": ["-A"], "saida": ["OA"]}, {"mais": ["+B"], "menos": ["-B"]}])
    with pytest.raises(biblioteca.ErroFicha, match="precisa dos papéis saida"):
        biblioteca.validar_ficha(meio)


# --- os modelos no ngspice ------------------------------------------------------------


@sem_ngspice
def test_modelos_no_ngspice(tmp_path):
    sp = spice.Ngspice.carregar()

    def correr(nome, cs, analise="op", **kw):
        pasta = tmp_path / nome
        pasta.mkdir()
        amb = _amb(pasta, cs)
        ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails, **kw)
        assert not ns.omitidos, ns.omitidos
        return ns, sp.correr(ns.texto, analise)

    # Ampop não inversor de ganho 2 (R3 = R4) com 1 V na entrada: 2 V na saída.
    ns, r = correr("ampop", [
        _j1(), _comp("U1", "AMPOP2", "x:AMPOP2", {"1": ("OA", "OUT"), "2": ("-A", "FB"), "3": ("+A", "IN"), "4": ("V-", "GND"),
                                                  "8": ("V+", "+5V")}),
        _r("R1", "4k", "+5V", "IN"), _r("R2", "1k", "IN", "GND"), _r("R3", "10k", "OUT", "FB"), _r("R4", "10k", "FB", "GND"),
        _r("R5", "10k", "OUT", "GND")])
    assert r[ns.no("OUT").lower()][0] == pytest.approx(2.0, abs=1e-3)

    # Comparador de coletor aberto com pull-up de 10 kΩ e r_on = 50 Ω; IN- a 2,5 V.
    def comparador(r1):
        ns, r = correr(f"comp{r1}", [
            _j1(), _comp("U2", "COMP_OC", "x:COMP", {"1": ("O", "OUT"), "2": ("-", "REF"), "3": ("+", "IN"),
                                                     "4": ("GND", "GND"), "8": ("V+", "+5V")}),
            _r("R1", r1, "+5V", "IN"), _r("R2", "1k", "IN", "GND"), _r("R3", "1k", "+5V", "REF"), _r("R4", "1k", "REF", "GND"),
            _r("R5", "10k", "+5V", "OUT")])
        return r[ns.no("OUT").lower()][0]

    assert comparador("4k") == pytest.approx(5 * 50 / 10050, abs=1e-3)  # IN+ = 1 V: saída baixa
    assert comparador("250") == pytest.approx(5.0, abs=1e-3)  # IN+ = 4 V: aberta, o pull-up leva-a a 5 V

    # NAND com as entradas por interruptores (fechado = 5 V, aberto = 10 kΩ à massa).
    def nand(a, b):
        ns, r = correr(f"nand{a:d}{b:d}", [
            _j1(), _comp("U3", "NAND2", "x:NAND", {"1": ("1A", "A"), "2": ("1B", "B"), "3": ("1Y", "Y"), "7": ("GND", "GND"),
                                                   "14": ("VCC", "+5V")}),
            _comp("SW1", "SW_Slide", "Switch:SW_Slide", {"1": ("1", "+5V"), "2": ("2", "A")}),
            _comp("SW2", "SW_Slide", "Switch:SW_Slide", {"1": ("1", "+5V"), "2": ("2", "B")}),
            _r("R1", "10k", "A", "GND"), _r("R2", "10k", "B", "GND"), _r("R3", "10k", "Y", "GND")],
            fechados={"SW1": a, "SW2": b})
        return r[ns.no("Y").lower()][0]

    alto = 5 * 10e3 / (10e3 + 50)  # r_saida = 50 Ω com 10 kΩ de carga
    for a in (False, True):
        for b in (False, True):
            assert nand(a, b) == pytest.approx(0.0 if a and b else alto, abs=2e-3), (a, b)

    # Inversor Schmitt com RC (10 kΩ da saída à entrada, 1 µF à massa): oscila entre 0,4 e
    # 0,6 de VCC; cada meio período é (R + r_saida)·C·ln(1,5).
    ns, r = correr("schmitt", [
        _j1(), _comp("U4", "INV_ST", "x:INV", {"1": ("A", "IN"), "2": ("Y", "OUT"), "3": ("GND", "GND"), "5": ("VCC", "+5V")}),
        _r("R1", "10k", "OUT", "IN"), _comp("C1", "1uF", "Device:C", {"1": ("", "IN"), "2": ("", "GND")})],
        analise="tran 10u 40m uic")
    t, v = r["time"], r[ns.no("OUT").lower()]
    flancos = [t[i] for i in range(1, len(t)) if (v[i - 1] < 2.5) != (v[i] < 2.5)]
    meios = [b - a for a, b in itertools.pairwise(flancos)]
    assert len(meios) >= 5
    assert all(m == pytest.approx(10050 * 1e-6 * math.log(1.5), rel=0.02) for m in meios), meios


# --- a simulação da placa (ngspice sempre a correr) -----------------------------------


@sem_ngspice
def test_555_pisca_com_os_tempos_da_formula():
    sim = Simulacao(_amb_pisca(), None, passo_s=0.005)
    ev = []
    sim.listeners.append(ev.append)
    sim.start()
    try:
        assert sim.relogio() == "circuito no tempo (ngspice), passos de 5 ms"
        assert sim.snapshot()["circuito_tempo"]
        sim.wait(0.3)
        d1 = _cards(sim)["D1"]
        assert d1["aceso"] and d1["eletrico"]["i_ma"] == pytest.approx(3.0, abs=0.5)  # (5 V − Vf) / 1 kΩ
        # A fonte dá o que o ngspice mede: o LED, o divisor interno do 555 (5 V / 15 kΩ) e a
        # carga do C1 por R1 + R2 (a solução DC não sabe nada do 555: dava 0 mA).
        v_c1 = 5 * (1 - math.exp(-0.3 / (57e3 * 10e-6)))
        assert sim.energia.fontes["J1"]["corrente_ma"] == pytest.approx(d1["eletrico"]["i_ma"] + 5 / 15 + (5 - v_c1) / 57, abs=0.05)
        sim.wait(0.8)  # saída baixa: o divisor e o R1 à massa pela descarga (5 V / 10 kΩ)
        assert not _cards(sim)["D1"]["aceso"]
        assert sim.energia.fontes["J1"]["corrente_ma"] == pytest.approx(5 / 15 + 5 / 10, abs=0.05)
        sim.wait(1.8)
    finally:
        sim.stop()
    r1, r2, c = 10e3, 47e3, 10e-6
    t_primeiro = (r1 + r2) * c * math.log(3)  # o C1 começa descarregado: de 0 a 2/3 de VCC
    t_baixo, t_alto = r2 * c * math.log(2), (r1 + r2) * c * math.log(2)
    esperado = [(0.0, True), (t_primeiro, False), (t_primeiro + t_baixo, True),
                (t_primeiro + t_baixo + t_alto, False), (t_primeiro + 2 * t_baixo + t_alto, True)]
    flancos = _flancos(ev, "D1")
    assert [a for _, a in flancos] == [a for _, a in esperado], flancos
    for (t, _), (te, _) in zip(flancos, esperado):
        assert t == pytest.approx(te, abs=0.012), flancos  # um passo (5 ms) e o erro do modelo


@sem_ngspice
def test_reset_do_555_para_o_pisca():
    sim = Simulacao(_amb_pisca(), None, passo_s=0.005)
    ev = []
    sim.listeners.append(ev.append)
    sim.agendar(0.3, "SW1", True)  # RESET à massa: saída baixa enquanto está premido
    sim.agendar(1.2, "SW1", False)
    sim.start()
    try:
        sim.wait(1.4)
    finally:
        sim.stop()
    flancos = _flancos(ev, "D1")
    assert flancos[0][1] and flancos[0][0] < 0.02
    assert not flancos[1][1] and flancos[1][0] == pytest.approx(0.3, abs=0.011)
    # Sem o reset apagava aos 0,63 s e voltava aos 0,95 s; com ele fica apagado até se largar.
    assert flancos[2][1] and flancos[2][0] == pytest.approx(1.2, abs=0.011), flancos


@sem_ngspice
def test_placa_mudada_na_janela_recomeca_o_ngspice():
    amb = _amb_pisca()
    sim = Simulacao(amb, None, passo_s=0.005)
    ev = []
    sim.listeners.append(ev.append)
    sim.start()
    try:
        sim.wait(0.2)
        cs = sim.cosim
        sim.reconfigurar(amb)  # a mesma placa: o ngspice continua
        sim.wait(0.25)
        assert sim.cosim is cs
        sim.reconfigurar(_amb_pisca(9.0))  # a fonte passou a 9 V: a placa é outra
        sim.wait(0.4)
        assert sim.cosim is not None and sim.cosim is not cs
        d1 = _cards(sim)["D1"]
        assert d1["aceso"] and d1["eletrico"]["i_ma"] > 6  # (9 V − Vf) / 1 kΩ
    finally:
        sim.stop()
    avisos = [e.dados["motivo"] for e in ev if e.tipo == "sistema" and e.dados.get("estado") == "circuito no tempo"]
    assert avisos == ["a placa mudou: o ngspice recomeçou do zero (condensadores descarregados)"]


def _placa_rele(tmp_path, a1="BOB", a2="GND", nc=""):
    """SW1 liga a bobina do K1 por 10 Ω, com 4700 µF em paralelo com a bobina (70 Ω):
    o relé demora a fechar e segura depois de o SW1 abrir; o D2 está no contacto NO."""
    return _amb(tmp_path, [
        _j1(),
        _comp("SW1", "SW_Slide", "Switch:SW_Slide", {"1": ("1", "+5V"), "2": ("2", "A")}),
        _r("R1", "10", "A", "BOB"),
        _comp("C1", "4700uF", "Device:C", {"1": ("", "BOB"), "2": ("", "GND")}),
        _comp("K1", "SRD-05VDC-SL-C", "Relay:SRD", {"1": ("A1", a1), "2": ("A2", a2), "3": ("COM", "+5V"), "4": ("NO", "C"),
                                                    "5": ("NC", nc)}),
        _r("R2", "1k", "C", "E"),
        _comp("D2", "LED_Green", "Device:LED", {"1": ("K", "GND"), "2": ("A", "E")}),
    ])


def _correr_rele(amb, circuito_spice):
    sim = Simulacao(amb, None, passo_s=0.005, circuito_spice=circuito_spice)
    ev = []
    sim.listeners.append(ev.append)
    sim.agendar(0.1, "SW1", True)
    sim.agendar(0.5, "SW1", False)
    sim.start()
    try:
        sim.wait(1.5)
    finally:
        sim.stop()
    return sim, ev


@sem_ngspice
def test_rele_segura_com_o_condensador(tmp_path):
    amb = _placa_rele(tmp_path)
    # Bobina do SRD-05VDC: 70 Ω, fecha a 0,75 × 5 V e abre a 0,10 × 5 V (ficha).
    v_fim = 5 * 70 / 80
    tau_carga, tau_descarga = (10 * 70 / 80) * 4700e-6, 70 * 4700e-6
    t_fecha = 0.1 + tau_carga * math.log(v_fim / (v_fim - 3.75))  # ≈ 0,18 s
    t_abre = 0.5 + tau_descarga * math.log(v_fim / 0.5)  # ≈ 1,21 s
    sim, ev = _correr_rele(amb, True)
    assert "circuito no tempo" in sim.relogio()
    k1, d2 = _flancos(ev, "K1"), _flancos(ev, "D2")
    assert [a for _, a in k1] == [True, False] and [a for _, a in d2] == [True, False], (k1, d2)
    assert k1[0][0] == pytest.approx(t_fecha, abs=0.011) and k1[1][0] == pytest.approx(t_abre, abs=0.011)
    assert d2[0][0] == pytest.approx(k1[0][0], abs=0.006) and d2[1][0] == pytest.approx(k1[1][0], abs=0.006)
    # Só com a solução DC o condensador não existe: o relé segue o SW1 no mesmo passo.
    sim, ev = _correr_rele(amb, False)
    assert "só o circuito" in sim.relogio()
    assert [(round(t, 3), a) for t, a in _flancos(ev, "K1")] == [(0.1, True), (0.5, False)]


@sem_ngspice
def test_rele_com_a_bobina_ao_contrario_fecha_na_mesma(tmp_path):
    """A bobina de um relé comum não tem polaridade: com o A1 na massa o relé tem de se portar
    da mesma forma, no circuito no tempo e na solução DC (e o contacto NC abre)."""
    direito = _correr_rele(_placa_rele(tmp_path), True)[1]
    sim, ev = _correr_rele(_placa_rele(tmp_path, a1="GND", a2="BOB"), True)
    assert "circuito no tempo" in sim.relogio()
    for ref in ("K1", "D2"):
        assert [a for _, a in _flancos(ev, ref)] == [True, False], (ref, _flancos(ev, ref))
        for (t, _), (te, _) in zip(_flancos(ev, ref), _flancos(direito, ref)):
            assert t == pytest.approx(te, abs=0.006)
    sim, ev = _correr_rele(_placa_rele(tmp_path, a1="GND", a2="BOB"), False)
    assert [(round(t, 3), a) for t, a in _flancos(ev, "K1")] == [(0.1, True), (0.5, False)]


@sem_ngspice
@pytest.mark.parametrize("ao_contrario", [False, True])
def test_contactos_do_rele_no_ngspice_nos_dois_sentidos_da_bobina(tmp_path, ao_contrario):
    a1, a2 = ("GND", "BOB") if ao_contrario else ("BOB", "GND")
    amb = _placa_rele(tmp_path, a1, a2, nc="REP")
    amb.dc.nl.components["R9"] = _r("R9", "1k", "REP", "GND")
    for sw1 in (True, False):
        ns = netlist_spice.gerar(amb.dc.nl, amb.bib, amb, amb.dc.rails, fechados={"SW1": sw1})
        v = {n: x[-1] for n, x in spice.Ngspice.carregar().correr(ns.texto, "op").vetores.items()}
        i_no, i_nc = (v["c"] - v["e"]) / 1000, v["rep"] / 1000  # no R2 (contacto NO) e no R9 (NC)
        assert (i_no > 2e-3) == sw1 and (i_nc > 4.9e-3) == (not sw1), (sw1, i_no, i_nc)
        assert min(i_no, i_nc) < 1e-6


def test_sem_a_libngspice_fica_a_solucao_dc(monkeypatch):
    monkeypatch.setattr(spice, "disponivel", lambda: False)
    sim = Simulacao(_amb_pisca(), None, passo_s=0.01)
    ev = []
    sim.listeners.append(ev.append)
    sim.start()
    try:
        sim.wait(1.0)
    finally:
        sim.stop()
    assert sim.relogio() == "só o circuito, passos de 10 ms" and not sim.snapshot()["circuito_tempo"]
    avisos = [e.dados for e in ev if e.tipo == "sistema" and e.dados.get("estado") == "circuito no tempo"]
    assert avisos and avisos[0]["aviso"] and "sem a libngspice" in avisos[0]["motivo"]
    # A solução DC não sabe o que o 555 faz: a saída fica solta e o D1 apagado.
    assert not _flancos(ev, "D1") and not _cards(sim)["D1"]["aceso"]


def test_ngspice_que_falha_volta_a_solucao_dc(tmp_path, monkeypatch):
    def falha(*a, **k):
        raise RuntimeError("o ngspice recusou a netlist")

    monkeypatch.setattr(spice, "disponivel", lambda: True)
    monkeypatch.setattr(cosim, "CoSim", falha)
    sim = Simulacao(_placa_rele(tmp_path), None, passo_s=0.005)
    ev = []
    sim.listeners.append(ev.append)
    sim.agendar(0.1, "SW1", True)
    sim.start()
    try:
        sim.wait(0.3)
    finally:
        sim.stop()
    avisos = [e.dados["motivo"] for e in ev if e.tipo == "sistema" and e.dados.get("estado") == "circuito no tempo"]
    assert avisos == ["o ngspice recusou a netlist; continua só com a solução DC"]
    assert not sim.snapshot()["circuito_tempo"]
    assert [(round(t, 3), a) for t, a in _flancos(ev, "K1")] == [(0.1, True)]  # pela solução DC


# --- placa com MCU sem firmware: os pinos à mão comandam o ngspice -------------------


def _amb_rc_com_mcu():
    """O blink com um RC entre dois pinos do ESP32: IO4 → R2 (10 kΩ) → IO5, com C1 (10 µF) à massa."""
    sch = EX / "blink" / "blink.kicad_sch"
    nl = kicad.load(sch, use_kicad_cli=False)
    u1 = nl.components["U1"]
    u1.pins["26"].net = "/A"  # IO4 (no blink ia para o LED externo)
    u1.pins["29"] = Pin("29", "IO5", "/B")
    del nl.components["J1"]
    nl.components["R2"] = _r("R2", "10k", "/A", "/B")
    nl.components["C1"] = _comp("C1", "10uF", "Device:C", {"1": ("", "/B"), "2": ("", "GND")})
    amb, *_ = cli._build(nl, sch, False)
    return amb


@sem_ngspice
def test_sem_firmware_o_pino_le_o_rc_no_tempo():
    sim = Simulacao(_amb_rc_com_mcu(), None, sem_firmware=True, passo_s=0.005)
    ev = []
    sim.listeners.append(ev.append)
    sim.agendar(0.1, "U1.GPIO4", "1")
    sim.agendar(0.1, "U1.GPIO2", "1")  # o LED D1 do blink, pelo ngspice
    sim.start()
    try:
        assert sim.relogio() == "sem firmware (pinos do MCU à mão), circuito no tempo (ngspice), passos de 5 ms"
        sim.wait(0.5)
    finally:
        sim.stop()
    lido = [(e.t, e.dados["lido"]) for e in ev if e.tipo == "periferico" and e.dados["ref"] == "U1.GPIO5"]
    mudancas = [lido[0]] + [b for a, b in itertools.pairwise(lido) if a[1] != b[1]]
    assert [x for _, x in mudancas] == [0, None, 1], mudancas  # 0, entre VIL e VIH, 1
    # τ = (10 kΩ + 25 Ω do pino) · 10 µF; lê 1 acima de 0,75 · 3,3 V. A entrada muda no passo dos
    # 0,1 s e a leitura é a do fim de cada passo: a resolução é o passo (5 ms).
    t1 = 0.1 + 10025 * 10e-6 * math.log(1 / (1 - 0.75))
    assert mudancas[2][0] == pytest.approx(t1, abs=0.011)
    assert _flancos(ev, "D1") == [(0.1, True)]
    # Só com a solução DC o condensador não existe: o pino lê 1 logo no passo da mudança.
    sim = Simulacao(_amb_rc_com_mcu(), None, sem_firmware=True, passo_s=0.005, circuito_spice=False)
    ev = []
    sim.listeners.append(ev.append)
    sim.agendar(0.1, "U1.GPIO4", "1")
    sim.start()
    try:
        sim.wait(0.2)
    finally:
        sim.stop()
    assert [(e.t, e.dados["lido"]) for e in ev if e.tipo == "periferico" and e.dados["ref"] == "U1.GPIO5"][-1] == (0.1, 1)


@sem_ngspice
def test_sem_firmware_os_reles_seguem_o_ngspice():
    sch = EX / "reles-4-canais" / "reles-4-canais.kicad_sch"
    amb, *_ = cli._build(kicad.load(sch, use_kicad_cli=False), sch, True)
    sim = Simulacao(amb, None, sem_firmware=True, passo_s=0.01)
    ev = []
    sim.listeners.append(ev.append)
    sim.agendar(0.2, "U4.GPIO5", "0")  # o opto e o transístor fecham o K4 (os 4 canais são ativos a 0)
    sim.agendar(0.5, "U4.GPIO5", "1")
    sim.start()
    try:
        assert {"i:D8", "bobina:K4:a", "pino:U4.GPIO5"} <= set(sim._internas)
        sim.wait(0.7)
    finally:
        sim.stop()
    assert _flancos(ev, "K4") == [(0.2, True), (0.5, False)]
    assert _flancos(ev, "D8") == [(0.2, True), (0.5, False)]
    assert _flancos(ev, "J4") == [(0.2, True), (0.5, False)]  # a carga segue o relé
    k4 = next(e.dados for e in ev if e.tipo == "periferico" and e.dados["ref"] == "K4" and e.dados["aceso"])
    assert k4["eletrico"]["i_bobina_ma"] == pytest.approx(5 / 70 * 1000, rel=0.1)  # quase 5 V na bobina de 70 Ω


def test_terminal_mostra_o_pino_so_quando_muda_o_que_le(capsys):
    from pcbsim.sim import Evento

    show = cli.mostrar_eventos()
    for t, v, lido in [(0.1, 0.1, 0), (0.2, 0.5, 0), (0.3, 1.2, None), (0.4, 2.6, 1), (0.5, 2.9, 1)]:
        show(Evento(t, "periferico", {"tipo": "pino", "ref": "U1.GPIO5", "estado": "z", "lido": lido,
                                     "acima_do_maximo": False, "texto": f"solto · {v} V"}))
    linhas = capsys.readouterr().out.splitlines()
    assert [x.split("]")[0].strip("[ s") for x in linhas] == ["0.100", "0.300", "0.400"]


# --- no terminal ------------------------------------------------------------------------


@sem_ngspice
def test_pisca_555_no_terminal(capsys):
    rc = cli.main(["simular", str(PISCA), "--sem-interface", "--duracao", "1.2"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "Relógio: circuito no tempo (ngspice), passos de 10 ms" in out
    assert "D1 aceso" in out and "D1 apagado" in out
    assert cli.main(["validar", str(PISCA)]) == 0


def test_pisca_555_so_com_a_solucao_dc(capsys):
    rc = cli.main(["simular", str(PISCA), "--sem-interface", "--duracao", "0.5", "--circuito-dc"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "Relógio: só o circuito, passos de 10 ms" in out and "D1 aceso" not in out
