"""O que falha durante a simulação diz-se (uma vez), e o osciloscópio analógico volta depois de uma falha."""

import time

import pytest
from placas import BOTAO, D, ESP, J, LED, R, ambiente, mensagens, simulacao

from pcbsim import cli, dc, servidor_mcp, spice
from pcbsim.sim import COSIM_SEM_PEDIDO_S, Simulacao

sem_ngspice = pytest.mark.skipif(not spice.disponivel(), reason="sem a libngspice")


def _sim(tmp_path):
    s = simulacao(ambiente(tmp_path, ESP({4: "SAIDA"}), J("J1", "+3V3"), R("R1", "330", "SAIDA", "MEIO"), LED("D1", "MEIO", "GND")))
    s.vistos = []
    s.listeners.append(lambda e: s.vistos.append(e.dados) if e.tipo == "sistema" else None)
    return s


def _motivos(s, texto):
    return [d["motivo"] for d in s.vistos if texto in d.get("motivo", "")]


def test_solucao_que_nao_converge(tmp_path, monkeypatch):
    s = _sim(tmp_path)
    s.passo_circuito()
    antes, resolver = s._ultima_sol, dc.PlacaDC.resolver

    def falha(self, *a, **k):
        sol = resolver(self, *a, **k)
        sol.convergiu = False
        return sol

    monkeypatch.setattr(dc.PlacaDC, "resolver", falha)
    s.ambiente.dc._cache.clear()
    for _ in range(3):
        s.passo_circuito()
    assert len(_motivos(s, "não convergiu")) == 1 and s._ultima_sol is antes
    assert mensagens(ambiente(tmp_path, ESP({}), J("J1", "+3V3")), "aviso", "não convergiu")


def test_palpite_so_de_solucoes_boas(tmp_path, monkeypatch):
    placa = ambiente(tmp_path, ESP({4: "SAIDA"}), J("J1", "+3V3"), R("R1", "330", "SAIDA", "MEIO"), LED("D1", "MEIO", "GND")).dc
    placa.resolver({4: "1"})
    antes = dict(placa._palpite)
    solve = dc.solve
    monkeypatch.setattr(dc, "solve", lambda *a, **k: (solve(*a, **k)[0], False))
    placa.resolver({4: "0"})
    assert placa._palpite == antes


def test_excecao_num_passo_diz_se_uma_vez(tmp_path, monkeypatch):
    s = _sim(tmp_path)
    monkeypatch.setattr(Simulacao, "solucao_dc", lambda self, *a: 1 / 0)
    for _ in range(3):
        s.passo_circuito()
    assert len(_motivos(s, "ZeroDivisionError")) == 1
    s._parar = True
    s._falhas.clear()
    s.passo_circuito()  # a fechar: não é uma falha
    assert len(_motivos(s, "ZeroDivisionError")) == 1


def test_termica_que_falha_avisa(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_temperaturas_pior", lambda amb: 1 / 0)
    assert mensagens(ambiente(tmp_path, ESP({}), J("J1", "+3V3")), "aviso", "Não consegui calcular as temperaturas")


class _CosimFalso:
    erro = "timestep too small"


def test_parar_nao_e_uma_falha_do_ngspice(tmp_path):
    s = _sim(tmp_path)
    s._parar = True
    s._cosim_falhou(_CosimFalso())
    assert not s.vistos and not s._cosim_erro


def test_osciloscopio_analogico_volta_depois_de_uma_falha(tmp_path, monkeypatch):
    from pcbsim import cosim

    s = _sim(tmp_path)
    s.runner.passos = True
    tentativas = []
    monkeypatch.setattr(cosim.CoSim, "iniciar", lambda self, *a: tentativas.append(1) or 1 / 0)
    s.pedir_analogico(["SAIDA"])
    for _ in range(3):
        s._passo_cosim(0.0)
    assert len(tentativas) == 1 and s.estado_analogico()["erro"]  # as mesmas pontas: não insiste a cada passo
    s.pedir_analogico(["SAIDA", "MEIO"])
    s._passo_cosim(0.0)
    assert len(tentativas) == 2
    s._cosim_pedido = time.monotonic() - COSIM_SEM_PEDIDO_S - 1  # fechou-se e voltou a abrir-se
    s.pedir_analogico(["SAIDA", "MEIO"])
    s._passo_cosim(0.0)
    assert len(tentativas) == 3


def test_mcp_caminho_com_til_e_niveis(monkeypatch):
    from pathlib import Path

    casa = Path(__file__).resolve().parent.parent
    monkeypatch.setenv("HOME", str(casa))
    projeto = "~/examples/blink/blink.pcb_sim"
    assert "* blink" in servidor_mcp.t_netlist_spice({"projeto": projeto}).lower()
    assert servidor_mcp.t_modelos_spice_em_falta({"projeto": projeto})
    for mau in ("2", 5, "alto", None):
        with pytest.raises(servidor_mcp.ErroFerramenta, match="nível"):
            servidor_mcp.t_netlist_spice({"projeto": projeto, "gpios": {"2": mau}})


@sem_ngspice
def test_placa_sem_mcu_com_muitos_leds(tmp_path):
    """Eram 24 sinais no máximo: do 25.º LED em diante ficavam apagados ou presos à solução DC."""
    n = 60
    pecas = [J("J1", "+5V"), BOTAO("SW1", "+5V", "LIGA")]
    for k in range(1, n + 1):
        pecas += [R(f"R{k}", "1k", "LIGA", f"M{k}"), LED(f"D{k}", f"M{k}", "GND")]
    s = Simulacao(ambiente(tmp_path, *pecas), None, passo_s=0.005)
    s.limitar(0.0)
    s.start()
    try:
        s.wait(s.tempo() + 0.05)
        assert s._tempo_spice and sum(x[0] == "led" for x in s._internas.values()) == n
        s.entrada("SW1", True)
        s.wait(s.tempo() + 0.05)
        assert sum(m.ativo for m in s.models if m.p.tipo == "led") == n
    finally:
        s.stop()
