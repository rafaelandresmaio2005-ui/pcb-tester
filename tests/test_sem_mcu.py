"""Placas sem MCU: só o circuito (botões, interruptores, relés, LEDs), com o relógio do pcbsim."""

import time
from pathlib import Path

import pytest

from pcbsim import board, spice
from pcbsim.cli import _build
from pcbsim.netlist import Component, Netlist, Pin
from pcbsim.sim import Preparacao, Simulacao


def _comp(ref, valor, lib, pinos, fp=""):
    c = Component(ref, valor, lib, fp)
    for num, (nome, net) in pinos.items():
        c.pins[num] = Pin(num, nome, net)
    return c


def placa(com_pista_da_bobina=True) -> Netlist:
    """J1 (5 V) → SW1 (botão) → R1 → D1; SW2 (interruptor) → bobina do K1;
    K1 COM a +5V, NO → R2 → D2; D3 LED de alimentação com R3."""
    cs = [
        _comp("J1", "Power", "Connector:Conn_01x02", {"1": ("", "+5V"), "2": ("", "GND")}),
        _comp("SW1", "SW_Push", "Switch:SW_Push", {"1": ("1", "+5V"), "2": ("2", "A")}),
        _comp("R1", "1k", "Device:R", {"1": ("", "A"), "2": ("", "B")}),
        _comp("D1", "LED_Red", "Device:LED", {"1": ("K", "GND"), "2": ("A", "B")}),
        _comp("SW2", "SW_Slide", "Switch:SW_Slide", {"1": ("1", "+5V"), "2": ("2", "BOB" if com_pista_da_bobina else "BOB_SOLTA")}),
        _comp("K1", "SRD-05VDC-SL-C", "Relay:SRD", {"1": ("A1", "BOB"), "2": ("A2", "GND"), "3": ("COM", "+5V"), "4": ("NO", "C"), "5": ("NC", "")}),
        _comp("R2", "1k", "Device:R", {"1": ("", "C"), "2": ("", "E")}),
        _comp("D2", "LED_Green", "Device:LED", {"1": ("K", "GND"), "2": ("A", "E")}),
        _comp("R3", "2k2", "Device:R", {"1": ("", "+5V"), "2": ("", "F")}),
        _comp("D3", "LED_Green", "Device:LED", {"1": ("K", "GND"), "2": ("A", "F")}),
    ]
    return Netlist(components={c.ref: c for c in cs})


def _amb(tmp_path, nl=None):
    sch = tmp_path / "placa.kicad_sch"
    amb, _, _, _ = _build(nl or placa(), sch, False)
    return amb


def _cards(sim):
    return {c["ref"]: c for c in sim.snapshot()["perifericos"]}


def test_ambiente_sem_mcu_tem_entradas_e_saidas_do_circuito(tmp_path):
    amb = _amb(tmp_path)
    assert amb.mcu is None
    tipos = {p.ref: (p.tipo, p.ativo) for p in amb.perifericos}
    assert tipos["SW1"] == ("botao", "circuito") and tipos["SW2"] == ("interruptor", "circuito")
    assert tipos["D1"] == ("led", "circuito") and tipos["K1"] == ("rele", "circuito")
    assert tipos["J1"][0] == "fonte"
    assert not any(a.gravidade == "erro" for a in amb.avisos)
    assert any("sem microcontrolador" in a.mensagem for a in amb.avisos)


def test_dc_botao_fecha_o_led_e_o_rele_pela_bobina(tmp_path):
    amb = _amb(tmp_path)
    pl = amb.dc
    s = pl.resolver({}, None, None, {})
    assert s.componentes["D1"]["i_a"] == pytest.approx(0, abs=1e-6)
    assert s.componentes["D3"]["i_a"] > 1e-3  # alimentação: sempre aceso
    assert not s.reles["K1"] and s.componentes["D2"]["i_a"] == pytest.approx(0, abs=1e-6)
    s = pl.resolver({}, None, None, {"SW1": True, "SW2": True})
    assert s.componentes["D1"]["i_a"] == pytest.approx((5 - 1.9) / 1000, rel=0.15)
    assert s.componentes["SW1"]["i_a"] == pytest.approx(s.componentes["D1"]["i_a"], rel=1e-3)
    assert s.reles["K1"] and s.componentes["K1"]["i_a"] == pytest.approx(5 / 70, rel=0.01)
    assert s.componentes["D2"]["i_a"] > 2e-3 and s.componentes["K1"]["i_contacto_a"] > 2e-3
    # Histerese: o relé só abre abaixo da tensão de libertação.
    s = pl.resolver({}, None, None, {"SW2": False})
    assert not s.reles["K1"] and s.componentes["D2"]["i_a"] == pytest.approx(0, abs=1e-6)


def test_pista_em_falta_na_bobina_deixa_a_carga_desligada(tmp_path):
    amb = _amb(tmp_path, placa(com_pista_da_bobina=False))
    s = amb.dc.resolver({}, None, None, {"SW2": True})
    assert not s.reles["K1"] and s.componentes["D2"]["i_a"] == pytest.approx(0, abs=1e-6)


def test_preparar_mostra_o_circuito(tmp_path):
    prep = Preparacao(_amb(tmp_path), None)
    c = _cards(prep)
    assert c["D3"]["aceso"] and not c["D1"]["aceso"] and not c["K1"]["aceso"]
    prep.entrada("SW1", True)
    assert _cards(prep)["D1"]["aceso"]
    prep.entrada("SW2", True)
    c = _cards(prep)
    assert c["K1"]["aceso"] and c["D2"]["aceso"]
    assert prep.iniciais == [("SW1", True), ("SW2", True)]


def _relogio_sem_mcu(circuito_spice=True):
    """Com a libngspice o circuito anda no tempo (ngspice); sem ela, só a solução DC."""
    return "circuito no tempo (ngspice)" if circuito_spice and spice.disponivel() else "só o circuito"


@pytest.mark.parametrize("circuito_spice", [False, True])
def test_simulacao_corre_sem_qemu(tmp_path, circuito_spice):
    sim = Simulacao(_amb(tmp_path), None, passo_s=0.005, circuito_spice=circuito_spice)
    eventos = []
    sim.listeners.append(eventos.append)
    sim.agendar(0.05, "SW2", True)
    sim.start()
    try:
        assert _relogio_sem_mcu(circuito_spice) in sim.relogio()
        sim.wait(0.1)
        c = _cards(sim)
        assert c["K1"]["aceso"] and c["D2"]["aceso"] and not c["D1"]["aceso"]
        sim.entrada("SW1", True)
        sim.wait(0.2)  # o `wait` deixa o relógio parado nos 0,1 s: no ngspice só muda se o tempo andar
        fim = time.monotonic() + 2
        while not _cards(sim)["D1"]["aceso"] and time.monotonic() < fim:
            time.sleep(0.01)
        assert _cards(sim)["D1"]["aceso"]
        assert sim.tempo() >= 0.1
        assert any(e.tipo == "periferico" and e.dados["ref"] == "K1" for e in eventos)
    finally:
        sim.stop()


def test_mcu_nao_suportado_tambem_simula_o_circuito(tmp_path):
    nl = placa()
    nl.components["U2"] = _comp("U2", "ESP32-C3-MINI-1", "RF_Module:ESP32-C3-MINI-1", {"1": ("GND", "GND")})
    amb = board.analyse(nl)
    assert amb.mcu is None and any(p.ref == "D1" for p in amb.perifericos)
    assert any(a.gravidade == "erro" and "ESP32-C3" in a.mensagem for a in amb.avisos)




EX = Path(__file__).resolve().parent.parent / "examples"


def test_exemplo_no_terminal(capsys):
    from pcbsim import cli

    rc = cli.main(["simular", str(EX / "sem-mcu" / "sem-mcu.pcb_sim"), "--sem-interface", "--duracao", "0.6",
                   "--entrada", "SW2=1@0.2", "--entrada", "SW1=1@0.4", "--esperar-transicoes", "1"])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "Sem MCU" in out and "K1 ligado" in out and "D1 aceso" in out
    assert cli.main(["validar", str(EX / "sem-mcu" / "sem-mcu.pcb_sim")]) == 0


def test_janela_simula_sem_compilar(tmp_path, monkeypatch):
    import shutil

    from pcbsim import cli, janela

    monkeypatch.setenv("PCBSIM_ESPACO", str(tmp_path / "placas"))
    shutil.copytree(EX / "sem-mcu", tmp_path / "sem-mcu")
    monkeypatch.setattr(cli, "_build_flash", lambda *a, **k: pytest.fail("não há firmware para compilar"))
    app = janela.Aplicacao()
    app.abrir(tmp_path / "sem-mcu" / "sem-mcu.pcb_sim")
    assert app.sim.entrada("SW2", True)
    app.simular()
    fim = time.monotonic() + 5
    while app.fase != "simular" and time.monotonic() < fim:
        time.sleep(0.01)
    # A fase passa a "simular" antes do sim.start(), que corre com o lock da janela: só
    # depois de o largar é que o primeiro passo do circuito (K1, D2) já correu.
    with app.lock:
        pass
    try:
        assert app.fase == "simular" and not app.erro
        s = app.sim
        assert isinstance(s, Simulacao) and s.runner.running() and _relogio_sem_mcu() in s.relogio()
        # Com o ngspice, o K1 e o D2 seguem o circuito no tempo: acendem no primeiro passo dele.
        fim = time.monotonic() + 3
        while not (_cards(s)["K1"]["aceso"] and _cards(s)["D2"]["aceso"]) and time.monotonic() < fim:
            time.sleep(0.01)
        c = _cards(s)
        assert c["K1"]["aceso"] and c["D2"]["aceso"] and c["SW2"]["firmware"]
    finally:
        app.fechar()


@pytest.mark.parametrize("passo", [0.0, -0.001])
def test_passo_que_nao_anda_e_recusado(tmp_path, passo):
    """Um passo ≤ 0 nunca fazia andar o tempo: a simulação ficava presa para sempre."""
    with pytest.raises(ValueError, match="positivo"):
        Simulacao(_amb(tmp_path), None, passo_s=passo)


@pytest.mark.parametrize("valor", ["-1", "0", "abc"])
def test_passo_ms_do_terminal_tem_de_ser_positivo(valor, capsys):
    from pcbsim.cli import main

    with pytest.raises(SystemExit) as e:
        main(["simular", "x.pcb_sim", "--sem-interface", "--passo-ms", valor])
    assert e.value.code == 2 and "--passo-ms" in capsys.readouterr().err
