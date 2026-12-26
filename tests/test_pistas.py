"""Resistência do cobre (`pistas.py`): pistas, vias e planos contra as fórmulas."""

import math

import pytest

np = pytest.importorskip("numpy")

from pcbsim import cobre, pistas  # noqa: E402
from pcbsim import sexpr as sx  # noqa: E402
from pcbsim.netlist import Component, Netlist, Pin  # noqa: E402

T_CU, T_DIEL = 0.035, 1.53
EMPILHAMENTO = (f'(setup (stackup (layer "F.Cu" (type "copper") (thickness {T_CU})) (layer "dielectric 1" (type "core") (thickness {T_DIEL})) '
                f'(layer "B.Cu" (type "copper") (thickness {T_CU}))))')
FOLHA = pistas.rho() / T_CU  # Ω por quadrado


def pad(ref, x, y, forma="rect", w=1.0, h=1.0, num="1", camadas='"F.Cu"', tipo="smd", furo=""):
    return (f'(footprint "X" (layer "F.Cu") (at {x} {y}) (property "Reference" "{ref}") '
            f'(pad "{num}" {tipo} {forma} (at 0 0) (size {w} {h}) {furo} (layers {camadas}) (net 1 "/A")))')


def pista(x1, y1, x2, y2, w=0.25, camada="F.Cu"):
    return f'(segment (start {x1} {y1}) (end {x2} {y2}) (width {w}) (layer "{camada}") (net 1))'


def via(x, y, broca=0.3, d=0.6):
    return f'(via (at {x} {y}) (size {d}) (drill {broca}) (layers "F.Cu" "B.Cu") (net 1))'


def zona(pts, camada="F.Cu"):
    return (f'(zone (net 1) (net_name "/A") (layer "{camada}") (fill yes) (filled_polygon (layer "{camada}") '
            f'(pts {" ".join(f"(xy {x} {y})" for x, y in pts)})))')


def rede(tmp_path, *corpo, empilhamento=EMPILHAMENTO):
    p = tmp_path / "p.kicad_pcb"
    p.write_text(f'(kicad_pcb (version 20221018) (general (thickness 1.6)) (layers (0 "F.Cu" signal) (31 "B.Cu" signal)) {empilhamento} '
                 f'(net 0 "") (net 1 "/A") {" ".join(corpo)})', encoding="utf-8")
    c = cobre.load_copper(p)
    refs = {(i.ref, i.pad) for i in c.itens if i.tipo == "pad"}
    nl = Netlist({r: Component(r, "", "Device:R", pins={n: Pin(n, "", "/A") for q, n in refs if q == r}) for r, _ in refs})
    ver = cobre.verify(nl, c)
    assert not [e for e in ver.erros if e.gravidade == "erro"], ver.erros
    (r,) = pistas.construir(c, ver.netlist, sx.ler(p)).values()
    return r


def ohm(r, a, b):
    return r.resistencia((a, "1"), (b, "1"))


def test_uma_pista(tmp_path):
    """R = ρ·L/(w·t), de bordo a bordo dos pads: dentro deles o cobre está todo à mesma tensão."""
    r = rede(tmp_path, pad("R1", 0, 0), pad("R2", 20, 0), pista(0, 0, 20, 0))
    assert ohm(r, "R1", "R2") == pytest.approx(pistas.rho() * 19 / (0.25 * T_CU), rel=1e-6)
    v = r.tensoes({("R1", "1"): 0.5, ("R2", "1"): -0.5})
    assert v[0] - v[1] == pytest.approx(0.5 * ohm(r, "R1", "R2"))
    (i, trocos), = r.correntes(v)
    assert i == pytest.approx(0.5) and sum(t.compr for t in trocos) == pytest.approx(19)


def test_derivacao_e_paralelo(tmp_path):
    """Um T: a derivação só conta para quem lá está; duas pistas iguais em paralelo têm metade."""
    r = rede(tmp_path, pad("R1", 0, 0), pad("R2", 20, 0), pad("R3", 10, 10), pista(0, 0, 20, 0), pista(10, 0, 10, 10))
    q = FOLHA / 0.25
    assert ohm(r, "R1", "R2") == pytest.approx(19 * q, rel=1e-6)
    assert ohm(r, "R1", "R3") == pytest.approx((9.5 + 9.5) * q, rel=1e-6)
    d = rede(tmp_path, pad("R1", 0, 0, h=4), pad("R2", 20, 0, h=4), pista(0, 1, 20, 1), pista(0, -1, 20, -1))
    assert ohm(d, "R1", "R2") == pytest.approx(9.5 * q, rel=1e-6)


def test_arco_e_larguras_diferentes(tmp_path):
    arco = '(arc (start 10 0) (mid 17.0710678 2.9289322) (end 20 10) (width 0.5) (layer "F.Cu") (net 1))'
    r = rede(tmp_path, pad("R1", 0, 0), pad("R2", 20, 20), pista(0, 0, 10, 0), arco, pista(20, 10, 20, 20, 0.5))
    esperado = FOLHA * (9.5 / 0.25 + (10 * math.pi / 2 + 9.5) / 0.5)
    assert ohm(r, "R1", "R2") == pytest.approx(esperado, rel=0.01)


def test_via(tmp_path):
    """O cilindro metalizado: ρ·L/(π·(d + t)·t), com L entre os meios das duas camadas de cobre."""
    r = rede(tmp_path, pad("R1", 0, 0), pad("R2", 20, 0, camadas='"B.Cu"'), pista(0, 0, 10, 0), via(10, 0), pista(10, 0, 20, 0, camada="B.Cu"))
    cilindro = pistas.rho() * (T_DIEL + T_CU) / (math.pi * (0.3 + pistas.T_FURO_MM) * pistas.T_FURO_MM)
    assert ohm(r, "R1", "R2") == pytest.approx(FOLHA / 0.25 * (2 * (10 - 0.5 - 0.3)) + cilindro, rel=1e-6)
    assert cilindro == pytest.approx(1.37e-3, rel=0.03)
    # Um pad furado já junta as duas camadas (o terminal da peça e a solda enchem-no).
    f = rede(tmp_path, pad("J1", 0, 0, tipo="thru_hole", camadas='"*.Cu"', furo="(drill 0.8)"), pad("R2", 20, 0, camadas='"B.Cu"'),
             pista(0, 0, 20, 0, camada="B.Cu"))
    assert ohm(f, "J1", "R2") == pytest.approx(FOLHA / 0.25 * 19, rel=1e-6)


def test_tira_de_zona(tmp_path):
    """Uma zona de 40 x 4 mm com um pad da largura toda em cada ponta: 38 mm / 4 mm = 9,5 quadrados."""
    r = rede(tmp_path, pad("R1", 0.5, 2, w=1, h=4), pad("R2", 39.5, 2, w=1, h=4), zona([(0, 0), (40, 0), (40, 4), (0, 4)]))
    assert ohm(r, "R1", "R2") == pytest.approx(FOLHA * 9.5, rel=0.03)


def test_dois_pontos_num_plano(tmp_path):
    """Dois pads redondos de raio a, à distância D num plano grande: Rs/π · acosh(D/2a)."""
    r = rede(tmp_path, pad("R1", 40, 50, "circle"), pad("R2", 60, 50, "circle"), zona([(0, 0), (100, 0), (100, 100), (0, 100)]))
    assert ohm(r, "R1", "R2") == pytest.approx(FOLHA / math.pi * math.acosh(20 / (2 * 0.5)), rel=0.08)


def test_fenda_no_plano(tmp_path):
    """Uma fenda de 0,4 mm quase até ao fundo: a corrente tem de lhe dar a volta por um istmo de 1 mm."""
    inteiro = [(0, 0), (40, 0), (40, 20), (0, 20)]
    com_fenda = [(0, 0), (19.8, 0), (19.8, 19), (20.2, 19), (20.2, 0), (40, 0), (40, 20), (0, 20)]
    pads = pad("R1", 5, 2), pad("R2", 35, 2)
    a, b = rede(tmp_path, *pads, zona(inteiro)), rede(tmp_path, *pads, zona(com_fenda))
    assert ohm(b, "R1", "R2") > 1.5 * ohm(a, "R1", "R2")


def test_dois_planos_cosidos_com_vias(tmp_path):
    """Duas zonas iguais nas duas faces, com muitas vias: perto de metade da resistência de uma."""
    tira = [(0, 0), (40, 0), (40, 4), (0, 4)]
    furados = [pad(n, x, 2, "oval", 1, 4, tipo="thru_hole", camadas='"*.Cu"', furo="(drill oval 0.6 3)") for n, x in (("J1", 0.5), ("J2", 39.5))]
    uma, duas = rede(tmp_path, *furados, zona(tira)), rede(tmp_path, *furados, zona(tira), zona(tira, "B.Cu"), *[via(x, 2) for x in range(4, 38, 2)])
    assert ohm(duas, "J1", "J2") == pytest.approx(ohm(uma, "J1", "J2") / 2, rel=0.02)
    # Uma zona que só chega ao resto por uma via leva a resistência dela.
    so = rede(tmp_path, pad("R1", 0, 2), pad("R2", 30, 2, camadas='"B.Cu"'), pista(0, 2, 10, 2), via(10, 2), zona([(9, 0), (32, 0), (32, 4), (9, 4)], "B.Cu"))
    assert ohm(so, "R1", "R2") > FOLHA / 0.25 * (10 - 0.5 - 0.3) + 1.3e-3


def test_pista_que_entra_numa_zona(tmp_path):
    """O pedaço da pista por cima da zona não conta: a zona leva a corrente."""
    r = rede(tmp_path, pad("R1", 0, 2), pad("R2", 39.5, 2, w=1, h=4), pista(0, 2, 25, 2), zona([(10, 0), (40, 0), (40, 4), (10, 4)]))
    fora = FOLHA / 0.25 * (10 - 0.5)
    assert fora < ohm(r, "R1", "R2") < fora + FOLHA * (29 / 4 + 1.5)


def test_pads_que_se_tocam_e_pinos_sem_pista(tmp_path):
    """Dois pinos no mesmo cobre, sem pista pelo meio, ficam juntos."""
    r = rede(tmp_path, pad("R1", 0, 0), pad("R2", 0.9, 0), pad("R3", 10, 0), pista(0.9, 0, 10, 0))
    assert ohm(r, "R1", "R2") < 1e-5
    assert ohm(r, "R1", "R3") == pytest.approx(FOLHA / 0.25 * (10 - 0.9 - 1), rel=1e-3)


def test_sem_empilhamento(tmp_path):
    """Sem o empilhamento no ficheiro: 1 oz em cada camada e a espessura da placa entre as duas faces."""
    r = rede(tmp_path, pad("R1", 0, 0), pad("R2", 20, 0), pista(0, 0, 20, 0), empilhamento="")
    assert ohm(r, "R1", "R2") == pytest.approx(pistas.rho() * 19 / (0.25 * 0.035), rel=1e-6)
    e = pistas.empilhamento(sx.parse('(kicad_pcb (general (thickness 1.2)))'), ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"])
    assert e.suposto and e.z["B.Cu"] == pytest.approx(1.2) and e.z["In1.Cu"] == pytest.approx(0.4)
