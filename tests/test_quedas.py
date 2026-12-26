"""Quedas nas pistas e aquecimento (`quedas.py`), e a resistência do cobre dentro do ngspice."""

import pytest
from placas import CU_MM, ESP, LDO, NMOS, J, R, com_pcb, mensagens, netlist, peca, pista, r_pista

np = pytest.importorskip("numpy")

from pcbsim import biblioteca, multimetro, netlist_spice, osciloscopio, pistas, projeto_sim, quedas, spice  # noqa: E402

com_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem libngspice")


def _carga(tmp_path, r="10", larg=0.2, compr=101, **k):
    """J1 (5 V) -> pista -> R1 -> pista -> J1: a carga ao fundo de duas pistas iguais."""
    return com_pcb(tmp_path, [J("J1", "+5V"), R("R1", r, "+5V", "GND")],
                   {"J1": {"1": (0, 0), "2": (0, 10)}, "R1": {"1": (compr, 0), "2": (compr, 10)}},
                   pista("+5V", larg, (0, 0), (compr, 0)), pista("GND", larg, (0, 10), (compr, 10)), **k)


def test_ipc_2221():
    """1 A numa pista exterior de 35 µm: 0,30 mm aquecem 10 °C (o valor das tabelas); dentro da placa é preciso 2,6 vezes mais."""
    assert quedas.aquecimento(1.0, 0.30 * CU_MM, True) == pytest.approx(10, rel=0.01)
    assert quedas.aquecimento(1.0, 0.30 * 2 ** (1 / 0.725) * CU_MM, False) == pytest.approx(10, rel=0.01)
    assert quedas.aquecimento(0.0, 0.01, True) == 0.0


def test_queda_ate_a_carga(tmp_path):
    amb = _carga(tmp_path)
    q, i, rp = amb.quedas, 5 / 10, r_pista(100, 0.2)
    (x,) = q.pecas
    assert (x.ref, x.net, x.fonte) == ("R1", "+5V", "J1") and x.i_a == pytest.approx(i, rel=1e-3)
    assert x.v == pytest.approx(2 * i * rp, rel=1e-3)  # a ida e a volta
    assert q.i_max["+5V"] == pytest.approx(i, rel=1e-3) and q.i_max["GND"] == pytest.approx(i, rel=1e-3)
    f = q.fios[0]
    assert f.troco.largura == pytest.approx(0.2) and f.dt_c == pytest.approx(quedas.aquecimento(i, 0.2 * CU_MM, True), rel=1e-3)
    (m,) = mensagens(amb, "aviso", "Queda nas pistas")  # 0,25 V em 5 V
    assert "R1" in m and "J1" in m and "5 %" in m
    assert not mensagens(amb, None, "Cobre fino")  # 4 °C


def test_pista_larga_nao_avisa(tmp_path):
    amb = _carga(tmp_path, larg=1.0)
    assert amb.quedas.pecas[0].v == pytest.approx(2 * 0.5 * r_pista(100, 1.0), rel=0.01)
    assert not mensagens(amb, None, "Queda nas pistas") and not mensagens(amb, None, "Cobre fino")


def test_cobre_fino(tmp_path):
    amb = _carga(tmp_path, r="2.5", larg=0.3)  # 2 A em 0,3 mm: 48 °C
    assert "0,30 mm em F.Cu" in mensagens(amb, "aviso", "Cobre fino")[0]
    amb = _carga(tmp_path, r="2.5", larg=0.15)
    assert "mais de 100 °C" in mensagens(amb, "erro", "Cobre fino")[0]


@com_ngspice
def test_ngspice_com_a_resistencia_das_pistas(tmp_path):
    """O divisor J1 — pista — R1 — pista — J1 no ngspice, contra a conta à mão."""
    amb = _carga(tmp_path)
    nl = amb.dc.nl
    ns = netlist_spice.gerar(nl, amb.bib, amb, amb.dc.rails, pistas=amb.quedas.redes, i_max=amb.quedas.i_max)
    v = spice.Ngspice.carregar().correr(ns.texto, "op")
    rp, i = r_pista(100, 0.2), 5 / (10 + 2 * r_pista(100, 0.2))
    tensao = lambda ref, num, net: 0.0 if (n := ns.no_pino(ref, num, net)) == "0" else v[n.lower()][0]  # noqa: E731
    assert ns.no_pino("J1", "2", "GND") == "0"  # sem MCU, a referência é a massa do conector da fonte
    assert tensao("J1", "1", "+5V") == pytest.approx(5.0, rel=1e-6)
    assert tensao("R1", "1", "+5V") == pytest.approx(5 - i * rp, rel=1e-4)
    assert tensao("R1", "2", "GND") == pytest.approx(i * rp, rel=1e-4)


def _sensor(tmp_path, **k):
    """ESP32 com a massa ao fundo de uma pista fina; o sensor (J2) tem a massa junto à da fonte (J1)."""
    pecas = (J("J1", "+3V3"), ESP({34: "/SENS"}), R("R1", "10k", "+3V3", "EN"), R("R2", "10", "+3V3", "GND"),
             peca("J2", "Sensor", "Connector:Conn_01x02", {"1": ("", "/SENS"), "2": ("", "GND")}))
    cfg = projeto_sim.de_dict({"externo": [
        {"id": "J1", "tipo": "fonte", "conector": "J1.1", "ligado": True, "parametros": {"tensao_v": 3.3}},
        {"id": "SENS", "tipo": "analogico", "conector": "J2.1", "ligado": True, "parametros": {"tensao_v": 1.0}}]})
    onde = {"J1": {"1": (0, 0), "2": (0, 10)}, "J2": {"1": (0, 20), "2": (0, 12)},
            "U1": {"1": (101, 10), "2": (101, 0), "3": (101, 5), "10": (101, 20)},
            "R1": {"1": (96, 0), "2": (96, 5)}, "R2": {"1": (106, 0), "2": (106, 10)}}
    return com_pcb(tmp_path, pecas, onde, pista("+3V3", 1.0, (0, 0), (106, 0)), pista("GND", 0.2, (0, 10), (106, 10)), pista("GND", 1.0, (0, 10), (0, 12)),
                   pista("EN", 0.2, (96, 5), (101, 5)), pista("/SENS", 0.2, (0, 20), (101, 20)), cfg=cfg, **k)


@com_ngspice
def test_massa_partilhada_muda_o_que_o_mcu_le(tmp_path):
    """A corrente da carga passa pela pista de massa do MCU: a massa dele sobe e o ADC lê o sensor mais baixo."""
    from test_placa_no_ngspice import correr

    amb = _sensor(tmp_path)
    q = amb.quedas
    _, r = correr(amb, fim=0.02)
    massa = q.redes["GND"].resistencia(("J1", "2"), ("U1", "1"))
    assert massa == pytest.approx(r_pista(100, 0.2), rel=1e-3)
    i = 3.3 / (10 + massa + 5 * massa / 100 + r_pista(105, 1.0)) + amb.energia.i_mcu
    assert 1.0 - r.mv[-1][1][34] == pytest.approx(i * massa, rel=0.01)  # 93 mV
    _, r = correr(amb, fim=0.02, resistencia_pistas=False)
    assert r.mv[-1][1][34] == pytest.approx(1.0, abs=1e-3)
    (m,) = mensagens(amb, "aviso", "Queda nas pistas")  # um só aviso para a net toda
    assert "o R2 recebe" in m and "J1" in m and "também U1" in m


@com_ngspice
@pytest.mark.parametrize("larg,cai", [(0.15, True), (2.0, False)])
def test_carga_que_reinicia_o_mcu_por_causa_da_pista(tmp_path, larg, cai):
    """O firmware liga 1,1 A. Com os 3,3 V por uma pista fina, a alimentação do MCU cai abaixo do mínimo e ele reinicia."""
    from test_placa_no_ngspice import correr

    pecas = (J("J1", "+3V3"), ESP({4: "/G"}), R("R1", "10k", "+3V3", "EN"), NMOS("Q1", "AO3400A", "/D", "/G", "GND"), R("R2", "2.9", "+3V3", "/D"))
    onde = {"J1": {"1": (0, 0), "2": (0, 10)}, "U1": {"1": (101, 10), "2": (101, 0), "3": (101, 5), "10": (101, 20)},
            "R1": {"1": (96, 0), "2": (96, 5)}, "R2": {"1": (106, 0), "2": (106, 5)}, "Q1": {"3": (108, 5), "2": (108, 10), "1": (108, 20)}}
    amb = com_pcb(tmp_path, pecas, onde, pista("+3V3", larg, (0, 0), (106, 0)), pista("GND", 2.0, (0, 10), (108, 10)), pista("EN", 0.2, (96, 5), (101, 5)),
                  pista("/D", 1.0, (106, 5), (108, 5)), pista("/G", 0.2, (101, 20), (108, 20)))
    ev = []
    correr(amb, lambda t, fw: fw.saida(4, t >= 0.01), 0.02, eventos=ev)
    quedas_mcu = [d for _, d in ev if d.get("estado") == "brownout"]
    assert bool(quedas_mcu) == cai
    assert bool(mensagens(amb, "aviso", "Queda nas pistas")) == cai


def test_pads_que_sao_o_mesmo_metal():
    """A aba e o pino de saída de um AMS1117 são um terminal; os pinos de um conector e os GPIO são cada um o seu."""
    bib = biblioteca.Biblioteca.carregar()
    ldo, j = LDO(), peca("J1", "x", "Connector:Conn_01x04", {str(k): ("", "GND" if k > 2 else "/A") for k in range(1, 5)})
    ldo.pins["4"] = type(ldo.pins["2"])("4", "VO", "+3V3")
    m = pistas.metal(ldo, bib.identificar(ldo))
    assert m["2"] == m["4"] and len({m[k] for k in "123"}) == 3
    assert len(set(pistas.metal(j, bib.identificar(j)).values())) == 4
    esp = ESP({4: "/X", 5: "/X"})
    esp.pins["38"] = type(esp.pins["1"])("38", "GND", "GND")
    m = pistas.metal(esp, bib.identificar(esp), {"10", "11"})
    assert m["1"] == m["38"] and m["10"] != m["11"]
    assert netlist(ldo).components["U2"] is ldo


def test_ohm_entre_dois_pads_da_mesma_net(tmp_path):
    amb = _carga(tmp_path)
    m = multimetro.medir(amb.dc, None, "ohm", "J1.1", "R1.1", redes=amb.quedas.redes)
    assert m.valor == pytest.approx(r_pista(100, 0.2), rel=1e-6) and "cobre" in m.nota and m.texto == "0,251 Ω"
    assert multimetro.medir(amb.dc, None, "ohm", "J1.1", "R1.1").valor == 0.0  # sem a PCB, uma net é um só ponto
    assert multimetro.medir(amb.dc, None, "continuidade", "J1.1", "R1.1", redes=amb.quedas.redes).bip


@com_ngspice
def test_instrumentos_leem_no_pad(tmp_path):
    """A massa do conector fica abaixo da do MCU: o multímetro e o osciloscópio veem-no com a ponta nesse pad."""
    from test_placa_no_ngspice import correr

    amb, visto = _sensor(tmp_path), {}
    massa = amb.quedas.redes["GND"].resistencia(("J1", "2"), ("U1", "1"))

    def programa(t, fw):
        sim = fw.tracker.on_change.__self__
        if t < 0.005:
            return
        visto["canal"] = osciloscopio.ponta(sim, "J1.2")["canais"]["analogico"]
        sim.pedir_analogico([visto["canal"][2:]])
        visto["mm"] = multimetro.medir(amb.dc, sim.solucao_dc(), "v", "J1.2", "U1.1", ler=sim.tensao_no_ngspice)
        visto["fonte"] = multimetro.medir(amb.dc, sim.solucao_dc(), "v", "J1.1", "J1.2", ler=sim.tensao_no_ngspice)
        visto["osc"] = sim.osc.forma_analogica(visto["canal"], 0.0, t)["medidas"]
        with pytest.raises(osciloscopio.ErroPonta, match="massa"):
            osciloscopio.ponta(sim, "U1.1")

    correr(amb, programa, 0.02)
    i = 3.3 / (10 + massa + 5 * massa / 100 + r_pista(105, 1.0)) + amb.energia.i_mcu
    assert visto["canal"] == "V:GND@J1.2"
    assert visto["mm"].valor == pytest.approx(-i * massa, rel=0.01)
    assert visto["osc"]["v_media"] == pytest.approx(-i * massa, rel=0.05)
    assert visto["fonte"].valor == pytest.approx(3.3, abs=1e-3)
