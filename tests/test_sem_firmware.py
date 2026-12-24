"""Placa com MCU mas sem firmware: o MCU não corre e os pinos põem-se à mão (0, 1, solto)."""

import shutil
import time
from pathlib import Path

import pytest

from pcbsim import cli, janela, kicad, qemu, spice
from pcbsim.board import Periferico
from pcbsim.sim import PinoModel, Simulacao, pinos_sem_firmware

EX = Path(__file__).resolve().parent.parent / "examples"
RELES = EX / "reles-4-canais"


@pytest.fixture(scope="module")
def amb():
    sch = RELES / "reles-4-canais.kicad_sch"
    a, *_ = cli._build(kicad.load(sch, use_kicad_cli=False), sch, True)
    return a


def _cards(s):
    return {c["ref"]: c for c in s.snapshot()["perifericos"]}


def _sem_a_pasta_do_firmware(f):
    texto = f.read_text(encoding="utf-8")
    assert '[firmware]\npasta = "firmware"\n' in texto
    f.write_text(texto.replace('[firmware]\npasta = "firmware"\n', ""), encoding="utf-8")


def _esperar(cond, t=3.0):
    fim = time.monotonic() + t
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_um_pino_por_gpio_ligado_a_outra_peca(amb):
    pinos = {m.p.gpio: m for m in pinos_sem_firmware(amb)}
    # Os GPIO dos relés (21, 19, 18, 5), o do botão (0) e os da série (1, 3); os soltos não.
    assert set(pinos) == {0, 1, 3, 5, 18, 19, 21}
    m = pinos[5]
    assert m.p.ref == "U4.GPIO5" and m.p.tipo == "pino" and m.estado == "z"
    assert m.v_max == pytest.approx(3.6)


def test_pino_a_0_liga_o_rele_e_solto_desliga(amb):
    s = Simulacao(amb, None, sem_firmware=True, passo_s=0.01)
    assert s.relogio().startswith("sem firmware")
    s.start()
    try:
        c = _cards(s)
        assert c["K4"]["texto"] == "desligado" and c["U4.GPIO5"]["estado"] == "z"
        assert s.entrada("U4.GPIO5", "0")
        assert _esperar(lambda: _cards(s)["K4"]["texto"] == "ligado")
        c = _cards(s)
        assert c["D8"]["aceso"] and c["J4"]["texto"] == "COM–NO fechado" and c["K1"]["texto"] == "desligado"
        assert c["U4.GPIO5"]["texto"].startswith("saída a 0")
        assert s.entrada("U4.GPIO5", "solto")
        assert _esperar(lambda: _cards(s)["K4"]["texto"] == "desligado")
        assert not s.entrada("U4.GPIO5", "talvez")  # estado desconhecido: recusado
        assert not s.entrada("U4.GPIO99", "1")
    finally:
        s.stop()


def test_pino_solto_mostra_a_tensao_do_circuito(amb):
    s = Simulacao(amb, None, sem_firmware=True, passo_s=0.01, circuito_spice=False)
    s.start()
    try:
        c = _cards(s)["U4.GPIO5"]
        # O LED e o transístor do relé puxam o pino solto para o lado dos 5 V: acima dos 3,6 V
        # que o ESP32 aguenta (o modelo DC não tem os díodos de proteção do pino).
        assert c["tensao"] > 3.6 and c["acima_do_maximo"]
        assert "acima do máximo do pino" in c["texto"] and "lê 1" in c["texto"]
        assert s.solucao_dc().tensao("/IO_5") == pytest.approx(c["tensao"], abs=1e-3)
    finally:
        s.stop()


@pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")
def test_pino_solto_pelo_ngspice(amb):
    s = Simulacao(amb, None, sem_firmware=True, passo_s=0.01)
    s.start()
    try:
        assert "circuito no tempo" in s.relogio()
        assert _esperar(lambda: _cards(s)["U4.GPIO5"]["tensao"] is not None)
        c = _cards(s)["U4.GPIO5"]
        # No ngspice os LEDs têm a curva exponencial do díodo: com os nA da fuga do pino conduzem
        # com menos tensão do que no modelo DC, e o pino fica abaixo dos 3,6 V (mas lê 1).
        assert 2.5 < c["tensao"] < 3.6 and c["lido"] == 1 and not c["acima_do_maximo"]
    finally:
        s.stop()


def test_pino_so_de_entrada_nao_vira_saida():
    p = Periferico("pino", "U1.GPIO34", 34, "", "X", {"nome": "GPIO34", "so_entrada": True}, local="placa")
    m = PinoModel(p)
    with pytest.raises(ValueError):
        m.set("1")
    assert not m.set("solto") and m.estado == "z"


def test_nivel_lido_pelos_limiares():
    m = PinoModel(Periferico("pino", "U1.GPIO2", 2, "", "X", {"nome": "GPIO2"}, local="placa"), vdd=3.3)
    assert m.nivel_lido() is None  # flutuante
    for v, n in [(3.2, 1), (0.1, 0), (1.6, None)]:
        m.tensao = v
        assert m.nivel_lido() == n
    m.set("1")
    assert m.nivel_lido() == 1 and m.card()["texto"].startswith("saída a 1")


def test_reconfigurar_guarda_o_estado_dos_pinos(amb):
    s = Simulacao(amb, None, sem_firmware=True, passo_s=0.01)
    s.start()
    try:
        s.entrada("U4.GPIO21", "0")
        assert _esperar(lambda: _cards(s)["U4.GPIO21"]["estado"] == "0")
        s.reconfigurar(amb)
        assert _esperar(lambda: any(isinstance(m, PinoModel) and m.p.gpio == 21 and m.estado == "0" for m in s.models))
    finally:
        s.stop()


def test_simular_no_terminal_sem_firmware(tmp_path, capsys):
    d = tmp_path / "reles"
    shutil.copytree(RELES, d, ignore=shutil.ignore_patterns(".pcbsim", "firmware"))
    _sem_a_pasta_do_firmware(d / "reles-4-canais.pcb_sim")
    assert cli.main([
        "simular", str(d / "reles-4-canais.pcb_sim"), "--sem-interface", "--sem-kicad-cli", "--duracao", "0.5",
        "--entrada", "U4.GPIO5=0@0.2",
    ]) == 0
    out = capsys.readouterr().out
    assert "Sem firmware" in out and "K4 ligado" in out
    # O relógio para no fim pedido (sem MCU nem QEMU corria muito à frente do Mac).
    assert "Ritmo: 0,50 s simulados" in out


def test_janela_sem_firmware_arranca_sem_compilar(tmp_path, monkeypatch):
    monkeypatch.setenv("PCBSIM_ESPACO", str(tmp_path / "placas"))
    d = tmp_path / "reles"
    shutil.copytree(RELES, d, ignore=shutil.ignore_patterns(".pcbsim", "firmware"))
    _sem_a_pasta_do_firmware(d / "reles-4-canais.pcb_sim")
    monkeypatch.setattr(qemu, "find_qemu", lambda: None)  # nem é preciso o QEMU
    monkeypatch.setattr(cli, "_build_flash", lambda *a, **k: pytest.fail("não devia compilar"))
    app = janela.Aplicacao(janela.Opcoes(sem_kicad_cli=True))
    app.abrir(d / "reles-4-canais.pcb_sim")
    app.simular()
    try:
        assert _esperar(lambda: app.fase == "simular", 10)
        assert app.sim.sem_firmware and any(isinstance(m, PinoModel) for m in app.sim.models)
        assert any("Sem firmware" in linha for linha in app.registo)
    finally:
        app.fechar()
