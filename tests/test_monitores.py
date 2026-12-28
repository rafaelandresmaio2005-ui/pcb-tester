"""INA226 na placa: encontrá-lo, o endereço, a resistência de medida e as tensões que lhe chegam do circuito."""

import pytest

from pcbsim import cli, monitores, spice
from pcbsim.sim import Simulacao
from placas import ESP, J, LDO, R, ambiente, com_pcb, mensagens, modelo, op, peca, periferico, pista, r_pista, simulacao

com_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")


def INA(ref="U3", mais="+5V", menos="VLOAD", vbus="VLOAD", vs="+3V3", a0="GND", a1="GND", alerta="", sda="SDA", scl="SCL"):
    return peca(ref, "INA226AIDGSR", "Sensor_Energy:INA226", {
        "1": ("A1", a1), "2": ("A0", a0), "3": ("~{Alert}", alerta), "4": ("SDA", sda), "5": ("SCL", scl),
        "6": ("VS", vs), "7": ("GND", "GND"), "8": ("VBUS", vbus), "9": ("Vin-", menos), "10": ("Vin+", mais)})


def placa(*mais, io=None, shunt="10m", carga="50", ina=None):
    """5 V → shunt → VLOAD, com uma carga e o regulador do ESP32 a seguir."""
    return [J("J1", "+5V"), R("R1", shunt, "+5V", "VLOAD"), LDO(entrada="VLOAD"), ESP({21: "SDA", 22: "SCL", **(io or {})}, en="+3V3"),
            R("R2", "4k7", "+3V3", "SDA"), R("R3", "4k7", "+3V3", "SCL"), R("R4", carga, "VLOAD", "GND"), ina or INA(), *mais]


def test_encontra_o_ina226_e_a_resistencia_de_medida(tmp_path):
    amb = ambiente(tmp_path, *placa())
    d = periferico(amb, "U3").detalhes
    assert (d["endereco"], d["sda_gpio"], d["scl_gpio"], d["avaria"]) == (0x40, 21, 22, "")
    assert d["shunts"] == ["R1"] and d["shunt_ohm"] == pytest.approx(0.01)
    assert not mensagens(amb, "erro") and not mensagens(amb, "aviso", "INA226")
    assert monitores.resumo(periferico(amb, "U3")) == "U3 INA226 em 0x40, mede em R1 (10 mΩ, até 8,19 A)"
    assert cli.passo_automatico_ms(amb) == 1.0


@pytest.mark.parametrize("a1, a0, endereco", [("GND", "+3V3", 0x41), ("GND", "SDA", 0x42), ("GND", "SCL", 0x43), ("+3V3", "GND", 0x44),
                                              ("SDA", "GND", 0x48), ("SCL", "SCL", 0x4F)])
def test_endereco_pelos_pinos_a1_e_a0(tmp_path, a1, a0, endereco):
    amb = ambiente(tmp_path, *placa(ina=INA(a1=a1, a0=a0)))
    assert periferico(amb, "U3").detalhes["endereco"] == endereco


def test_endereco_por_uma_resistencia(tmp_path):
    amb = ambiente(tmp_path, *placa(R("R9", "10k", "MORADA", "+3V3"), ina=INA(a0="MORADA")))
    assert periferico(amb, "U3").detalhes["endereco"] == 0x41


def test_o_que_impede_o_firmware_de_o_encontrar(tmp_path):
    amb = ambiente(tmp_path, *placa(ina=INA(a0="", sda="OUTRA")))
    [m] = mensagens(amb, "erro", "INA226")
    assert "o SDA não chega a nenhum GPIO" in m and "o A0 não está ligado" in m
    amb = ambiente(tmp_path, *placa(INA("U4")))
    assert "mesmo endereço (0x40) do U3" in mensagens(amb, "erro", "INA226")[0]


def test_alerta_e_pull_ups_avisam(tmp_path):
    ps = [p for p in placa(io={4: "ALERTA"}, ina=INA(alerta="ALERTA")) if p.ref != "R3"]
    amb = ambiente(tmp_path, *ps)
    avisos = " ".join(mensagens(amb, "aviso", "INA226"))
    assert "ALERT vai ao GPIO4" in avisos and "o SCL (GPIO22) não tem pull-up" in avisos and "o SDA" not in avisos


def test_shunt_atras_dos_filtros_e_em_paralelo(tmp_path):
    ps = placa(R("R5", "10", "+5V", "F+"), R("R6", "10", "VLOAD", "F-"), R("R7", "10m", "+5V", "VLOAD"), ina=INA(mais="F+", menos="F-"))
    d = periferico(ambiente(tmp_path, *ps), "U3").detalhes
    assert d["shunts"] == ["R1", "R7"] and d["shunt_ohm"] == pytest.approx(0.005)


def test_entradas_acima_de_40_v(tmp_path):
    ps = [J("J1", "+48V"), R("R1", "10m", "+48V", "VLOAD"), R("R4", "1k", "VLOAD", "GND"), J("J2", "+3V3"), ESP({21: "SDA", 22: "SCL"}, en="+3V3"),
          R("R2", "4k7", "+3V3", "SDA"), R("R3", "4k7", "+3V3", "SCL"), INA(mais="+48V")]
    assert any("IN+" in m and "40 V" in m for m in mensagens(ambiente(tmp_path, *ps), "erro", "Sobretensão"))


def test_tensoes_pela_solucao_dc(tmp_path):
    """5 V / 50 Ω = 100 mA da carga, mais os 50 mA do ESP32 e o consumo do regulador, por 10 mΩ."""
    amb = ambiente(tmp_path, *placa())
    s = simulacao(amb)
    s._ligar_placa()
    m = modelo(s, "U3")
    s._passo_monitores(aplicar=False)
    esperado = s.solucao_dc().componentes["R1"]["i_a"]
    assert esperado > 0.15 and m.shunt_v == pytest.approx(esperado * 0.01) and m.bus_v == pytest.approx(5.0, abs=0.05) and m.alimentado
    assert m.card()["corrente_a"] == pytest.approx(esperado, rel=1e-3)
    # ao contrário (IN+ do lado da carga), a corrente é negativa
    s = simulacao(ambiente(tmp_path, *placa(ina=INA(mais="VLOAD", menos="+5V"))))
    s._ligar_placa()
    s._passo_monitores(aplicar=False)
    assert modelo(s, "U3").shunt_v == pytest.approx(-esperado * 0.01)


def test_shunt_do_lado_da_massa(tmp_path):
    ps = placa(R("R8", "100", "+5V", "RETORNO"), R("R9", "1", "RETORNO", "GND"), ina=INA(mais="RETORNO", menos="GND", vbus="+5V"))
    s = simulacao(ambiente(tmp_path, *ps))
    s._ligar_placa()
    s._passo_monitores(aplicar=False)
    assert modelo(s, "U3").shunt_v == pytest.approx(5 / 101, rel=0.01)


class _RunnerFalso:
    ina, passos, tracker = True, False, None

    def __init__(self):
        self.postos = []

    def running(self):
        return True

    def set_ina(self, i, **k):
        self.postos.append((i, k))


def test_so_manda_ao_qemu_o_que_mudou_e_avisa_do_fundo_de_escala(tmp_path):
    s = simulacao(ambiente(tmp_path, *placa()))
    r = s.runner = _RunnerFalso()
    s.tempo = lambda: 1.0
    v = [3.3, 0.0015, 5.0]
    s._tensoes_monitor_ngspice = lambda m: tuple(v)
    eventos = []
    s._emit = lambda tipo, dados: eventos.append((tipo, dados))
    s._passo_monitores()
    s._passo_monitores()
    assert r.postos == [(0, {"ativo": True, "shunt_v": 0.0015, "bus_v": 5.0})]
    v[1] += 0.5e-6  # menos de meio bit
    s._passo_monitores()
    assert len(r.postos) == 1
    v[1] = 0.1
    s._passo_monitores()
    s._passo_monitores()
    fora = [d for t, d in eventos if t == "sistema"]
    assert len(r.postos) == 2 and len(fora) == 1 and "100,0 mV" in fora[0]["motivo"]
    v[0] = 1.5  # o VS caiu abaixo do POR
    s._passo_monitores()
    assert r.postos[-1][1]["ativo"] is False


@com_ngspice
def test_queda_no_shunt_pelo_ngspice(tmp_path):
    _, _, v = op(tmp_path, *placa(), niveis={})
    i = v("VLOAD") / 50 + 0.005  # a carga e o consumo do regulador (sem o do MCU, que só entra na co-simulação)
    assert (v("+5V") - v("VLOAD")) / 0.01 == pytest.approx(i, rel=0.05)


@com_ngspice
def test_com_a_placa_no_ngspice_o_ina226_le_a_queda(tmp_path):
    from pathlib import Path

    s = Simulacao(ambiente(tmp_path, *placa()), Path("x.bin"), sem_firmware=True)
    s.limitar(0.05)
    s.start()
    try:
        s.wait(0.05)
        m = modelo(s, "U3")
        assert s._tempo_spice and s.cosim is not None
        assert m.bus_v == pytest.approx(5.0, abs=0.1) and m.shunt_v == pytest.approx(0.0015, rel=0.6) and m.shunt_v > 0.0009
    finally:
        s.stop()


@com_ngspice
def test_a_queda_das_pistas_ate_aos_pinos_entra_na_medida(tmp_path):
    """O IN+ apanhado no conector, e não na resistência: a pista entre os dois soma-se aos 10 mΩ."""
    from pathlib import Path

    pecas = [J("J1", "+5V"), R("R1", "10m", "+5V", "VLOAD"), R("R4", "50", "VLOAD", "GND"), J("J2", "+3V3"), ESP({21: "SDA", 22: "SCL"}, en="+3V3"), INA()]
    onde = {"J1": {"1": (0, 0), "2": (0, 40)}, "R1": {"1": (50, 0), "2": (54, 0)}, "R4": {"1": (60, 0), "2": (60, 40)},
            "J2": {"1": (0, 20), "2": (0, 44)}, "U1": {"1": (20, 40), "2": (20, 20), "3": (24, 20), "10": (30, 24), "11": (30, 28)},
            "U3": {"1": (44, 40), "2": (46, 40), "3": (48, 60), "4": (40, 24), "5": (40, 28), "6": (40, 20), "7": (42, 40), "8": (64, 0),
                   "9": (56, 0), "10": (0, -6)}}
    cobre = [pista("+5V", 0.5, (0, 0), (50, 0)), pista("+5V", 0.5, (0, 0), (0, -6)), pista("VLOAD", 2, (54, 0), (64, 0)),
             pista("+3V3", 1, (0, 20), (40, 20)), pista("SDA", 0.3, (30, 24), (40, 24)), pista("SCL", 0.3, (30, 28), (40, 28)),
             pista("GND", 3, (0, 40), (60, 40)), pista("GND", 3, (0, 40), (0, 44))]
    s = Simulacao(com_pcb(tmp_path, pecas, onde, *cobre), Path("x.bin"), sem_firmware=True)
    s.limitar(0.03)
    s.start()
    try:
        s.wait(0.03)
        assert s._tempo_spice and s.cosim is not None
        assert modelo(s, "U3").shunt_v / 0.1 == pytest.approx(0.010 + r_pista(49, 0.5), rel=0.05)
    finally:
        s.stop()
