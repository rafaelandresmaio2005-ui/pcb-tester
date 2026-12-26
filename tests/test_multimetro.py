"""Multímetro (multimetro.py): V, A, Ω, continuidade e díodo, na janela e no MCP."""

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from test_entradas import EX, _amb_pot, _RunnerFalso

from pcbsim import multimetro as mm
from pcbsim import servidor_mcp
from pcbsim.server import serve
from pcbsim.sim import Simulacao


@pytest.fixture(scope="module")
def reles():
    _, amb = _amb_pot(EX / "reles-4-canais")
    en, pl = amb.energia, amb.dc
    est = en.passo({g: "0" for g in en.consumo_gpio})  # ativos a 0: relés ligados
    return pl, pl.resolver({g: "0" for g in pl.gpio_net}, est.tensoes, est)


def test_tensao(reles):
    pl, sol = reles
    m = mm.medir(pl, sol, "v", "+5V")
    assert m.valor == pytest.approx(5.0) and m.texto == "5,000 V" and m.preta == "GND"
    # Bobina do relé ligada: o transístor satura e o coletor fica perto da massa.
    assert mm.medir(pl, sol, "v", "K1.A2").valor < 0.3
    # Entre as duas pontas da bobina: quase os 5 V.
    assert mm.medir(pl, sol, "v", "K1.A1", "K1.A2").valor == pytest.approx(4.9, abs=0.1)


def test_corrente(reles):
    pl, sol = reles
    m = mm.medir(pl, sol, "a", ref="K1")
    assert m.valor == pytest.approx(5 / 70, rel=0.05) and m.texto.endswith("mA")
    assert mm.medir(pl, sol, "a", ref="Q2").nota == "corrente de coletor"


def test_resistencia_continuidade_e_diodo(reles):
    pl, _ = reles
    assert mm.medir(pl, None, "ohm", "R9.1", "R9.2").valor == pytest.approx(1000, rel=1e-3)
    assert mm.medir(pl, None, "ohm", "K1.A1", "K1.A2").valor == pytest.approx(70, rel=1e-3)
    c = mm.medir(pl, None, "continuidade", "VCC", "+5V")  # pelo fusível
    assert c.bip and c.valor == pytest.approx(0.2, rel=0.01)
    assert not mm.medir(pl, None, "continuidade", "R9.1", "R9.2").bip
    direto, inverso = mm.medir(pl, None, "diodo", "D2.2", "D2.1"), mm.medir(pl, None, "diodo", "D2.1", "D2.2")
    assert 1.5 < direto.valor < 2.2 and inverso.texto == "OL"


def test_erros(reles):
    pl, sol = reles
    with pytest.raises(mm.ErroMedida):
        mm.medir(pl, sol, "v", "NAO.EXISTE")
    with pytest.raises(mm.ErroMedida):
        mm.medir(pl, sol, "kelvin", "+5V")
    with pytest.raises(mm.ErroMedida, match="não tem o pino"):
        mm.medir(pl, sol, "v", "R9.7")


def test_formatar():
    assert mm.formatar(0.0042, "A") == "4,20 mA"
    assert mm.formatar(12e-6, "A") == "12,0 µA"
    assert mm.formatar(4700, "Ω") == "4,70 kΩ"
    assert mm.formatar(None, "Ω") == "OL" and mm.formatar(None, "V") == "—"
    assert mm.formatar(0.0978, "V") == "97,8 mV"


def test_mcp_medir(tmp_path):
    r = servidor_mcp.tratar({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "medir", "arguments": {"projeto": str(EX / "blink" / "blink.pcb_sim"), "modo": "a", "ref": "D1", "gpios": {"GPIO2": "1"}}}})
    res = r["result"]
    assert not res["isError"]
    texto = res["content"][0]["text"]
    dados = json.loads(texto.splitlines()[-1])
    assert dados["valor"] == pytest.approx(0.0042, abs=3e-4) and "Corrente no D1" in texto
    r = servidor_mcp.tratar({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "medir", "arguments": {"projeto": str(EX / "blink" / "blink.pcb_sim"), "modo": "ohm", "vermelha": "R1.1", "preta": "R1.2"}}})
    assert "330" in r["result"]["content"][0]["text"]


def test_mcp_medir_com_interruptores():
    """`fechados` e `abertos` valem nos modos com e sem energia, e os nomes que não existem são recusados."""
    def medir(**k):
        r = servidor_mcp.tratar({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "medir", "arguments": {"projeto": str(EX / "sem-mcu" / "sem-mcu.pcb_sim"), **k}}})["result"]
        return r["isError"], r["content"][0]["text"]

    assert "· apita" in medir(modo="continuidade", vermelha="SW1.1", preta="SW1.2", fechados=["SW1"])[1]
    assert "não apita" in medir(modo="continuidade", vermelha="SW1.1", preta="SW1.2", abertos=["SW1"])[1]
    aberto, fechado = (medir(modo="v", vermelha="SW1.1", preta="SW1.2", **{k: ["SW1"]})[1] for k in ("abertos", "fechados"))
    assert aberto != fechado
    erro, texto = medir(modo="v", vermelha="+5V", fechados=["SW9"])
    assert erro and "não há nenhum SW9 na placa (há: SW1, SW2)" in texto
    erro, texto = medir(modo="v", vermelha="+5V", fechados="SW1")
    assert erro and "listas de referências" in texto


def test_janela_medir():
    _, amb = _amb_pot(EX / "blink" / "blink.pcb_sim")
    sim = Simulacao(amb, Path("/nao/existe.bin"), qemu="/bin/true")
    sim.runner = _RunnerFalso()
    st = sim.runner.tracker.state
    st.enable |= 1 << 2
    st.out |= 1 << 2
    httpd = serve(sim, port=0)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/medir"

    def post(corpo):
        req = urllib.request.Request(url, json.dumps(corpo).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read())

    try:
        d = post({"modo": "v", "vermelha": "R1.1"})
        assert d["valor"] == pytest.approx(3.2, abs=0.1) and d["vermelha"] == "/LED_STATUS"
        assert post({"modo": "a", "ref": "R1"})["valor"] > 3e-3
        with pytest.raises(urllib.error.HTTPError) as e:
            post({"modo": "v", "vermelha": "XPTO.1"})
        assert e.value.code == 400
    finally:
        httpd.shutdown()


def test_net_solta_contra_um_rail_nao_da_a_tensao_do_rail(reles):
    pl, sol = reles
    ngspice = {"/NC-2": 0.0, "+5V": 5.0, "GND": 0.0}  # uma net solta fica a 0 V no ngspice, pelas fugas
    ler = lambda ponto: ngspice.get(ponto.split("@")[0], 0.0)  # noqa: E731
    solta = next(p.net for p in pl.nl.components["K2"].pins.values() if sol.tensao(p.net) is None)
    m = mm.medir(pl, sol, "v", solta, "+5V", ler=ler)
    assert m.valor is None and "flutuante" in m.nota
    ngspice[solta] = 3.2  # com carga de verdade nessa net, o ngspice manda
    assert mm.medir(pl, sol, "v", solta, "+5V", ler=ler).valor == pytest.approx(-1.8)
