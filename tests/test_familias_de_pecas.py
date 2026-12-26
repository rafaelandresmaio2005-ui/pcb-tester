"""Famílias de peças em qualquer placa: o que o símbolo diz e as fichas de datasheet, com o ngspice comparado com a
tabela de verdade ou com a conta à mão."""

from itertools import product

import pytest

from pcbsim import biblioteca, spice
from pcbsim.netlist import Component, Pin
from placas import J, LED, R, ambiente, mensagens, op, peca

ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")


def simbolo(ref, valor, lib, pinos, descricao="", palavras="", footprint=""):
    """Uma peça como vem do símbolo do KiCad. `pinos`: número -> (nome, net, tipo, unidade, desenho)."""
    c = Component(ref, valor, lib, footprint, {}, descricao=descricao, palavras=palavras)
    for n, p in pinos.items():
        nome, net, tipo, unidade, desenho = (*p, *("", None, "passive", 0, "")[len(p):])
        c.pins[n] = Pin(n, nome, net, tipo, unidade, desenho)
    return c


def porta(valor, nets, descricao="", n=2, vcc="+5V"):
    """Uma peça lógica com uma porta de `n` entradas: `nets` = entradas + saída."""
    p = {str(i + 1): ("", net, "input", 1) for i, net in enumerate(nets[:-1])}
    p[str(n + 1)] = ("", nets[-1], "output", 1)
    p["14"], p["7"] = ("VCC", vcc, "power_in", 2), ("GND", "GND", "power_in", 2)
    return simbolo("U1", valor, f"74xx:{valor}", p, descricao)


def ident(c):
    return biblioteca.Biblioteca.carregar().identificar(c)


# --- lógica --------------------------------------------------------------------------


@ngspice
@pytest.mark.parametrize("valor, f", [
    ("74HC00", lambda a, b: not (a and b)), ("74HC02", lambda a, b: not (a or b)), ("74HC08", lambda a, b: a and b),
    ("74HC32", lambda a, b: a or b), ("74HC86", lambda a, b: a != b),
])
def test_tabela_de_verdade(tmp_path, valor, f):
    for a, b in product((0, 1), repeat=2):
        _, ns, v = op(tmp_path, J("J1", "+5V"), porta(valor, ("A", "B", "Y")), R("R3", "10k", "Y", "GND"),
                      R("R1", "1k", "A", "+5V" if a else "GND"), R("R2", "1k", "B", "+5V" if b else "GND"))
        assert "U1" not in ns.omitidos
        assert v("Y") == pytest.approx(5.0 if f(a, b) else 0.0, abs=0.1), (valor, a, b)


@ngspice
def test_inversor(tmp_path):
    for a in (0, 1):
        _, _, v = op(tmp_path, J("J1", "+5V"), porta("74HC14", ("A", "Y"), n=1), R("R3", "10k", "Y", "GND"),
                     R("R1", "1k", "A", "+5V" if a else "GND"))
        assert v("Y") == pytest.approx(0.0 if a else 5.0, abs=0.1)


def test_a_familia_vem_do_numero_que_a_diz():
    c = simbolo("U1", "747266N", "x:SN74HCS7266QDRQ1", {
        "1": ("1A", "A", "input"), "2": ("1B", "B", "input"), "3": ("1Y", "Y", "output"),
        "14": ("VCC", "+5V", "power_in"), "7": ("GND", "GND", "power_in")})
    r = ident(c)
    assert r is not None and r.tipo == "logica" and r.peca.eletrico.get("schmitt")  # HCS tem entradas Schmitt; o 74F não


@ngspice
@pytest.mark.parametrize("d", [0, 1])
def test_flipflop_guarda_o_d_no_flanco(tmp_path, d):
    """74HC74 com o relógio a subir ao fim de 1 ms: Q começa a 0 e fica com o D."""
    from placas import spice_de

    ff = simbolo("U1", "74HC74", "74xx:74HC74", {
        "2": ("D", "DADO", "input", 1), "3": ("C", "CLK", "input", 1), "4": ("~{S}", "+5V", "input", 1), "1": ("~{R}", "+5V", "input", 1),
        "5": ("Q", "Q", "output", 1), "6": ("~{Q}", "NQ", "output", 1), "14": ("VCC", "+5V", "power_in", 3), "7": ("GND", "GND", "power_in", 3)})
    ps = [J("J1", "+5V"), ff, R("R1", "1k", "DADO", "+5V" if d else "GND"), R("R2", "10k", "CLK", "GND"), R("R3", "10k", "Q", "GND"), R("R4", "10k", "NQ", "GND")]
    ns = spice_de(ambiente(tmp_path, *ps), *ps)
    titulo, resto = ns.texto.split("\n", 1)
    texto = f"{titulo}\nVCLK {ns.nos['CLK']} 0 PULSE(0 5 1m 100n 100n 1m 10m)\n{resto}"
    r = spice.Ngspice.carregar().correr(texto, "tran 10u 3m")
    t, q, nq = r["time"], r[ns.nos["Q"].lower()], r[ns.nos["NQ"].lower()]
    antes = max(i for i, x in enumerate(t) if x < 0.9e-3)
    assert q[antes] == pytest.approx(0, abs=0.1)
    dentro = {k: x for k, x in r.vetores.items() if k.lower().startswith("xu1_ff.") or k.lower().startswith("u1_l")}
    passos = [i for i in range(len(t)) if i in (0, antes, len(t) - 1) or 0.9999e-3 < t[i] < 1.0004e-3 or 1.9999e-3 < t[i] < 2.0008e-3]
    quadro = "\n".join([" ".join(["t"] + [k.split(".")[-1] for k in dentro])] + [
        " ".join([f"{t[i] * 1e3:.6f}"] + [f"{x[i]:.3g}" for x in dentro.values()]) for i in passos])
    assert (q[-1], nq[-1]) == (pytest.approx(5.0 * d, abs=0.1), pytest.approx(5.0 * (1 - d), abs=0.1)), quadro


@ngspice
def test_flipflop_divide_por_dois(tmp_path):
    """Com o /Q ligado ao D, o Q troca em cada subida do relógio e não se mexe nas descidas."""
    from placas import spice_de

    ff = simbolo("U1", "74HC74", "74xx:74HC74", {
        "2": ("D", "NQ", "input", 1), "3": ("C", "CLK", "input", 1), "4": ("~{S}", "+5V", "input", 1), "1": ("~{R}", "+5V", "input", 1),
        "5": ("Q", "Q", "output", 1), "6": ("~{Q}", "NQ", "output", 1), "14": ("VCC", "+5V", "power_in", 3), "7": ("GND", "GND", "power_in", 3)})
    ps = [J("J1", "+5V"), ff, R("R2", "10k", "CLK", "GND"), R("R3", "10k", "Q", "GND")]
    ns = spice_de(ambiente(tmp_path, *ps), *ps)
    titulo, resto = ns.texto.split("\n", 1)
    # Um relógio rápido e um lento (a passagem devagar pelo meio não pode trocar duas vezes), com passos finos e
    # grossos: o estado não pode depender do passo que cada versão do ngspice escolhe.
    for subida, passo in (("100n", "10u"), ("50u", "10u"), ("50u", "1u"), ("50u", "100u"), ("5u", "100u"), ("10n", "50u")):
        r = spice.Ngspice.carregar().correr(f"{titulo}\nVCLK {ns.nos['CLK']} 0 PULSE(0 5 1m {subida} {subida} 0.4m 1m)\n{resto}", f"tran {passo} 5m")
        t, q = r["time"], r[ns.nos["Q"].lower()]
        em = lambda x: q[max(i for i, y in enumerate(t) if y <= x)]  # noqa: B023, E731
        assert [round(em(x * 1e-3) / 5) for x in (0.9, 1.2, 1.8, 2.2, 2.8, 3.2, 3.8, 4.2, 4.8)] == [0, 1, 1, 0, 0, 1, 1, 0, 0], (subida, passo)


# --- analógicos ----------------------------------------------------------------------


@ngspice
def test_seguidor_com_mcp602(tmp_path):
    u = peca("U1", "MCP602", "Amplifier_Operational:MCP602", {
        "1": ("", "OUT"), "2": ("-", "OUT"), "3": ("+", "MEIO"), "4": ("V-", "GND"), "5": ("+", "GND"), "6": ("-", "N"), "7": ("", "N"), "8": ("V+", "+5V")})
    _, _, v = op(tmp_path, J("J1", "+5V"), u, R("R1", "10k", "+5V", "MEIO"), R("R2", "10k", "MEIO", "GND"), R("R3", "10k", "OUT", "GND"))
    assert v("OUT") == pytest.approx(2.5, abs=0.005)


@ngspice
@pytest.mark.parametrize("r1, baixo", [("10k", True), ("100k", False)])
def test_comparador_de_coletor_aberto(tmp_path, r1, baixo):
    """LM393: IN- = 2,5 V; IN+ = 5·10/(R1 + 10). Saída a 0 pelos 32,5 Ω ou puxada pelos 10 kΩ."""
    u = peca("U1", "LM393", "Comparator:LM393", {
        "1": ("", "OUT"), "2": ("-", "REF"), "3": ("+", "SINAL"), "4": ("V-", "GND"), "5": ("+", "GND"), "6": ("-", "GND"), "7": ("", None), "8": ("V+", "+5V")})
    _, _, v = op(tmp_path, J("J1", "+5V"), u, R("R1", "10k", "+5V", "REF"), R("R2", "10k", "REF", "GND"),
                 R("R3", "3k" if baixo is False else r1, "+5V", "SINAL"), R("R4", "10k" if baixo is False else "1k", "SINAL", "GND"), R("R5", "10k", "+5V", "OUT"))
    assert v("OUT") == pytest.approx(5 * 32.5 / 10032.5 if baixo else 5.0, abs=0.02)


@ngspice
def test_potenciometro_e_um_divisor(tmp_path):
    rv = peca("RV1", "10k", "Device:R_Potentiometer", {"1": ("1", "+5V"), "2": ("2", "MEIO"), "3": ("3", "GND")})
    _, _, v = op(tmp_path, J("J1", "+5V"), rv, R("R1", "1Meg", "MEIO", "GND"))
    assert v("MEIO") == pytest.approx(2.5, abs=0.02)


# --- fonte de corrente ------------------------------------------------------------------


@ngspice
@pytest.mark.parametrize("numero, i", [("AL5809-20QP1-7", 0.020), ("AL5809-15P1-7", 0.015), ("AL5809-150P1-7", 0.150)])
def test_al5809_da_a_corrente_do_numero(tmp_path, numero, i):
    """12 V com 20 Ω em série: a corrente é a do número, no ngspice e na solução DC."""
    u = peca("U1", numero, "x:" + numero, {"1": ("IN", "+12V"), "2": ("OUT", "N1")})
    amb, _, v = op(tmp_path, J("J1", "+12V"), u, R("R1", "20", "N1", "GND"))
    assert v("N1") == pytest.approx(20 * i, rel=0.01)
    sol = amb.dc.resolver({})
    assert sol.nets["N1"] == pytest.approx(20 * i, rel=0.01)


@ngspice
def test_al5809_sem_tensao_que_chegue_da_menos(tmp_path):
    u = peca("U1", "AL5809-20", "x:AL5809", {"1": ("IN", "+5V"), "2": ("OUT", "N1")})
    _, _, v = op(tmp_path, J("J1", "+5V"), u, R("R1", "1k", "N1", "GND"))
    assert 3.5 < v("N1") < 5.0  # a 20 mA seriam 20 V


# --- conversores isolados ----------------------------------------------------------------


def isow(ina="+5V", inb="GND_ISO", valor="ISOW7721", sel="VISO", en="+5V", massa="GND_ISO"):
    return peca("U1", valor, "x:" + valor, {
        "1": ("VIO", "+5V"), "2": ("INA", ina), "3": ("OUTB", "OUTB"), "4": ("EN_IO1", "+5V"), "5": ("EN", en), "6": ("GNDIO", "GND"),
        "9": ("VDD", "+5V"), "10": ("GND1", "GND"), "11": ("GND2", massa), "12": ("VISOOUT", "VISO"), "13": ("VSEL", sel),
        "15": ("GISOIN", massa), "17": ("EN_IO2", "VISO"), "18": ("INB", inb), "19": ("OUTA", "OUTA"), "20": ("VISOIN", "VISO")})


def _cargas(massa="GND_ISO"):
    return R("R1", "1k", "VISO", massa), R("R2", "100k", "OUTA", massa), R("R3", "100k", "OUTB", "GND")


@ngspice
@pytest.mark.parametrize("sel, volts", [("VISO", 5.0), ("GND_ISO", 3.3)])
def test_conversor_isolado_pelo_pino_de_selecao(tmp_path, sel, volts):
    amb, _, v = op(tmp_path, J("J1", "+5V"), isow(sel=sel), *_cargas())
    assert amb.rails["VISO"] == pytest.approx(volts, abs=0.01)
    assert v("VISO") == pytest.approx(volts, abs=0.05)


@ngspice
@pytest.mark.parametrize("ina, inb", list(product((0, 1), repeat=2)))
def test_canais_digitais_do_conversor(tmp_path, ina, inb):
    _, _, v = op(tmp_path, J("J1", "+5V"), isow("+5V" if ina else "GND", "VISO" if inb else "GND_ISO"), *_cargas())
    assert (v("OUTA"), v("OUTB")) == (pytest.approx(5.0 * ina, abs=0.1), pytest.approx(5.0 * inb, abs=0.1))


@ngspice
@pytest.mark.parametrize("valor, alto", [("ISOW7721", True), ("ISOW7721F", False)])
def test_entrada_solta_vai_para_a_omissao(tmp_path, valor, alto):
    _, _, v = op(tmp_path, J("J1", "+5V"), isow(inb="SOLTA", valor=valor), *_cargas(), R("R9", "100Meg", "SOLTA", "OUTRA"))
    assert v("OUTB") == pytest.approx(5.0 if alto else 0.0, abs=0.1)


def test_conversor_desligado_pelo_en(tmp_path):
    amb = ambiente(tmp_path, J("J1", "+5V"), isow(en="GND"), *_cargas())
    assert not amb.rails.get("VISO")


@ngspice
def test_massa_isolada_sem_nome_de_massa(tmp_path):
    """TS-: o lado isolado fica referido à massa dele, que é o zero desse lado."""
    amb, _, v = op(tmp_path, J("J1", "+5V"), isow(massa="TS-", inb="VISO"), *_cargas("TS-"))
    assert amb.rails["TS-"] == 0.0 and v("TS-") == pytest.approx(0, abs=0.05)
    assert v("VISO") - v("TS-") == pytest.approx(5.0, abs=0.05) and v("OUTB") == pytest.approx(5.0, abs=0.1)


def adum(vdd):
    return peca("U1", "ADUM5202ARWZ", "x:ADUM5202", {
        "1": ("VDD1", vdd), "2": ("GND1", "GND"), "3": ("VOA", "OA"), "7": ("VE1", vdd), "8": ("GND1", "GND"), "9": ("GNDISO", "TS-"),
        "11": ("VSEL", "VISO"), "14": ("VIA", "VISO"), "15": ("GNDISO", "TS-"), "16": ("VISO", "VISO")})


def test_adum5202_a_12v_passa_do_maximo(tmp_path):
    assert any("U1" in m and "7" in m for m in mensagens(ambiente(tmp_path, J("J1", "+12V"), adum("+12V"), R("R1", "1k", "VISO", "TS-")), "erro"))
    assert not any("U1" in m for m in mensagens(ambiente(tmp_path, J("J1", "+5V"), adum("+5V"), R("R1", "1k", "VISO", "TS-")), "erro"))


# --- díodo ideal ---------------------------------------------------------------------------


def _ideal(en="LV_F"):
    return (peca("U1", "LM74700-Q1", "x:LM74700", {"1": ("VCAP", "VCAP"), "2": ("GND", "GND"), "3": ("EN", en), "4": ("CATHODE", "+12V"),
                                                  "5": ("GATE", "PORTA"), "6": ("ANODE", "LV_F")}),
            peca("Q1", "BUK7M15-60EX", "x:BUK7M15", {"1": ("S", "LV_F"), "2": ("S", "LV_F"), "3": ("S", "LV_F"), "4": ("G", "PORTA"), "5": ("D", "+12V")}),
            peca("C1", "220n", "Device:C", {"1": ("", "VCAP"), "2": ("", "LV_F")}),
            peca("F1", "1 A", "Device:Fuse", {"1": ("", "LV_IN"), "2": ("", "LV_F")}))


def test_entrada_reconhecida_pelo_que_vem_a_seguir(tmp_path):
    """O conector chama-se LV_IN: pelo fusível e pelo díodo ideal chega ao +12V, que mais nada alimenta."""
    amb = ambiente(tmp_path, J("J1", "LV_IN", valor="3-794618-8"), *_ideal(), R("R1", "120", "+12V", "GND"))
    assert amb.rails["+12V"] == pytest.approx(12.0, abs=0.1) and not mensagens(amb, "erro")


@ngspice
@pytest.mark.parametrize("en, queda", [("LV_F", (0.0, 0.05)), ("GND", (0.4, 1.0))])
def test_diodo_ideal_no_tempo(tmp_path, en, queda):
    """Com 0,1 A: a bomba de carga liga a porta e a queda desce para dezenas de mV; desligado, conduz o díodo do MOSFET."""
    from placas import spice_de

    ps = [J("J1", "LV_IN"), *_ideal(en), R("R1", "120", "+12V", "GND")]
    ns = spice_de(ambiente(tmp_path, *ps), *ps)
    r = spice.Ngspice.carregar().correr(ns.texto, "tran 20u 40m uic")
    v = {n: r[ns.nos[n].lower()][-1] for n in ("LV_F", "+12V")}
    assert queda[0] <= v["LV_F"] - v["+12V"] <= queda[1], v


# --- relés e transístores ---------------------------------------------------------------------


def test_rele_t92_pelos_numeros(tmp_path):
    k = peca("K1", "1393212-8", "x:1393212-8", {n: ("", net) for n, net in (("0", "+12V"), ("1", "GND"), ("2", "S1"), ("4", "+12V"), ("6", "S2"), ("8", "+12V"))})
    amb = ambiente(tmp_path, J("J1", "+12V"), k, R("R1", "1k", "S1", "GND"), R("R2", "1k", "S2", "GND"))
    sol = amb.dc.resolver({}, fechados={"K1": True})
    assert sol.nets["S1"] == pytest.approx(12, abs=0.05) and sol.nets["S2"] == pytest.approx(12, abs=0.05)


@pytest.mark.parametrize("valor, tipo, rds", [("IRLZ44N", "nmos", 0.025), ("IRF9Z34", "pmos", 0.14), ("SI2309CDS-T1-E3", "pmos", 0.45)])
def test_ficha_da_datasheet_ganha_ao_simbolo(valor, tipo, rds):
    r = ident(peca("Q1", valor, "Transistor_FET:" + valor, {"1": ("G", "A"), "2": ("D", "B"), "3": ("S", "C")}))
    assert r.tipo == tipo and r.limite("rds_on_ohm") == rds


def test_o_que_se_supoe_sai_como_aviso(tmp_path):
    amb = ambiente(tmp_path, J("J1", "LV_IN"), *_ideal(), R("R1", "120", "+12V", "GND"))
    assert any("Q1" in m and "Vgs(th)" in m for m in mensagens(amb, "aviso"))


# --- MCU cujo firmware o pcbsim não corre ---------------------------------------------------------


@ngspice
@pytest.mark.parametrize("valor, pino, nome", [("STM32G431RBT6", "PA5", "PA5"), ("ESP32-C3-MINI-1", "IO5", "GPIO5")])
def test_mcu_que_nao_corre_tem_os_pinos_a_mao(tmp_path, valor, pino, nome):
    from pcbsim.sim import Simulacao

    u = peca("U1", valor, "x:" + valor, {"1": ("VDD", "+3V3"), "2": ("VSS", "GND"), "3": (pino, "SAI")})
    amb = ambiente(tmp_path, J("J1", "+3V3"), u, R("R1", "330", "SAI", "N1"), LED("D1", "N1", "GND"))
    assert amb.mcu is not None and not amb.mcu.corre and not mensagens(amb, "erro")
    assert any("não corre o firmware do U1" in m for m in mensagens(amb, "aviso"))
    sim = Simulacao(amb, None, passo_s=0.005, sem_firmware=True)
    sim.agendar(0.05, f"U1.{nome}", "1")
    sim.limitar(0.1)
    sim.start()
    try:
        sim.wait(0.04)
        aceso = lambda: next(c for c in sim.snapshot()["perifericos"] if c["ref"] == "D1")["aceso"]  # noqa: E731
        assert not aceso()
        sim.wait(0.1)
        assert aceso()
    finally:
        sim.stop()
