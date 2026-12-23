"""O que o KiCad põe no cobre: jumpers, camadas removidas, zonas por preencher, texto, peças só da PCB."""

import pytest

from pcbsim import cobre
from pcbsim.netlist import Component, Netlist, Pin

CAMADAS = '(layers (0 "F.Cu" signal) (2 "In1.Cu" signal) (4 "B.Cu" signal))'


def _fp(ref, x, y, pads, extra="", attr="smd"):
    """pads: (número, x, y, net) de 1 x 1 mm no F.Cu, ou um texto já em formato KiCad."""
    ps = "".join(p if isinstance(p, str) else f'(pad "{p[0]}" smd rect (at {p[1]} {p[2]}) (size 1 1) (layers "F.Cu") (net "{p[3]}"))' for p in pads)
    return f'(footprint "X" (layer "F.Cu") (at {x} {y}) (attr {attr}) (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS")) {ps} {extra})'


def _pista(x1, y1, x2, y2, net, camada="F.Cu"):
    return f'(segment (start {x1} {y1}) (end {x2} {y2}) (width 0.2) (layer "{camada}") (net "{net}"))'


def _peca(ref, pinos, lib="Device:R", valor="10k", **campos):
    return Component(ref, valor, lib, pins={n: Pin(n, nome, net) for n, (nome, net) in pinos.items()}, fields=campos)


def _ver(tmp_path, pecas, *corpo):
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text(f'(kicad_pcb (version 20260101) {CAMADAS} {" ".join(corpo)})', encoding="utf-8")
    return cobre.verify(Netlist({c.ref: c for c in pecas}), cobre.load_copper(pcb))


def _tipos(ver):
    return [(e.tipo, e.gravidade) for e in ver.erros]


def _dois(lib="Device:R", ref="R1", valor="10k", mais=0):
    pinos = {"1": ("", "/A"), "2": ("", "/B"), **{str(3 + i): ("", "/A") for i in range(mais)}}
    return _peca(ref, pinos, lib, valor)


ENCOSTADOS = [("1", 0, 0, "/A"), ("2", 0.9, 0, "/B")]


def test_pads_da_mesma_peca_encostados(tmp_path):
    ver = _ver(tmp_path, [_dois()], _fp("R1", 10, 10, ENCOSTADOS))
    assert _tipos(ver) == [("curto", "erro")] and "/A" in ver.erros[0].nets
    ver = _ver(tmp_path, [_dois("Jumper:SolderJumper_2_Bridged", "JP1", "")], _fp("JP1", 10, 10, ENCOSTADOS))
    assert _tipos(ver) == [("ponte", "info")]


def test_cobre_desenhado_entre_pads(tmp_path):
    linha = '(fp_line (start 0 0) (end 3 0) (stroke (width 0.2) (type solid)) (layer "F.Cu"))'
    pads = [("1", 0, 0, "/A"), ("2", 3, 0, "/B")]
    assert _tipos(_ver(tmp_path, [_dois()], _fp("R1", 10, 10, pads, linha))) == [("ponte", "info")]
    ver = _ver(tmp_path, [_dois(ref="U1", lib="X:CI", mais=1)], _fp("U1", 10, 10, [*pads, ("3", 0, 0, "/A")], linha))
    assert ("curto", "erro") in _tipos(ver)


def test_peca_so_na_pcb(tmp_path):
    r = _dois()
    base = _fp("R1", 0, 0, [("1", 0, 0, "/A"), ("2", 3, 0, "/B")])
    ver = _ver(tmp_path, [r], base, _fp("R9", 20, 0, [("1", 0, 0, "/A"), ("2", 3, 0, "GND")]), _fp("H1", 40, 0, [("1", 0, 0, "GND")]))
    (e,) = ver.erros
    assert e.gravidade == "aviso" and e.refs == ["R9"] and "não no esquemático" in e.mensagem
    assert not _ver(tmp_path, [r], base, _fp("R9", 20, 0, [("1", 0, 0, "/A"), ("2", 3, 0, "GND")], attr="smd board_only")).erros


@pytest.mark.parametrize("campos, gravidade", [({}, "erro"), ({"exclude_from_board": "yes"}, "aviso"), ({"dnp": "yes"}, "aviso")])
def test_peca_que_nao_vai_para_a_placa(tmp_path, campos, gravidade):
    r = _peca("R1", {"1": ("", "/A"), "2": ("", "/B")}, **campos)
    assert _tipos(_ver(tmp_path, [r])) == [("falta", gravidade)]


@pytest.mark.parametrize("opcoes, curto", [("", True), ("(remove_unused_layers no)", True), ("(remove_unused_layers yes) (keep_end_layers yes)", False),
                                           ("(remove_unused_layers)", False)])
def test_via_sem_anel_nas_camadas_por_usar(tmp_path, opcoes, curto):
    """Uma pista de outra net a 0,45 mm do centro de uma via de 0,8/0,3 mm: só toca no anel, se ele lá estiver."""
    via = f'(via (at 0 0) (size 0.8) (drill 0.3) (layers "F.Cu" "B.Cu") {opcoes} (net "/A"))'
    pecas = [_dois()]
    pads = _fp("R1", 0, 0, [("1", 0, 0, "/A"), '(pad "2" thru_hole circle (at 5 0.45) (size 1 1) (drill 0.5) (layers "*.Cu") (net "/B"))'])
    ver = _ver(tmp_path, pecas, pads, via, _pista(-3, 0.45, 5, 0.45, "/B", "In1.Cu"))
    assert (("curto", "erro") in _tipos(ver)) is curto
    # Por cima do furo é sempre um curto; e o anel existe para a própria net.
    ver = _ver(tmp_path, pecas, pads, via, _pista(-3, 0.45, 5, 0.45, "/B", "In1.Cu"), _pista(-3, 0.45, 0, 0.1, "/B", "In1.Cu"))
    assert ("curto", "erro") in _tipos(ver)


ZONA = '(zone (net "/A") (net_name "/A") (layer "F.Cu") {} (polygon (pts (xy -5 -5) (xy 20 -5) (xy 20 5) (xy -5 5))))'


def test_zonas_sem_cobre_no_ficheiro(tmp_path):
    pecas = [_peca("R1", {"1": ("", "/A"), "2": ("", "/B")}), _peca("R2", {"1": ("", "/A"), "2": ("", "/C")})]
    pads = [_fp("R1", 0, 0, [("1", 0, 0, "/A"), ("2", 0, 10, "/B")]), _fp("R2", 10, 0, [("1", 0, 0, "/A"), ("2", 0, 10, "/C")])]
    ver = _ver(tmp_path, pecas, *pads, ZONA.format("(fill (thermal_gap 0.5))"))
    assert not ver.erros and "não está preenchida" in ver.notas[0] and "supõe" in ver.notas[0]
    ver = _ver(tmp_path, pecas, *pads, ZONA.format("(fill yes (thermal_gap 0.5))"))  # preenchida e sem cobre: não liga
    assert _tipos(ver) == [("aberto", "erro")] and "não tem cobre nenhum" in ver.notas[0]


@pytest.mark.parametrize("fill, liga", [("(fill no)", False), ("(fill none)", False), ("(fill yes)", True), ("", True)])
def test_poligono_so_com_contorno(tmp_path, fill, liga):
    pecas = [_peca("R1", {"1": ("", "/A"), "2": ("", "/A")})]
    pol = f'(gr_poly (pts (xy -5 -5) (xy 20 -5) (xy 20 5) (xy -5 5)) (stroke (width 0.1) (type solid)) {fill} (layer "F.Cu"))'
    ver = _ver(tmp_path, pecas, _fp("R1", 0, 0, [("1", 0, 0, "/A"), ("2", 10, 0, "/A")]), pol)
    assert (not ver.erros) is liga


def test_texto_em_cobre_por_cima_de_duas_nets(tmp_path):
    texto = '(gr_text "REV A" (at 1.5 0) (layer "{}") (effects (font (size 1.5 1.5) (thickness 0.3))))'
    pads = _fp("R1", 0, 0, [("1", 0, 0, "/A"), ("2", 3, 0, "/B")])
    assert any('"REV A"' in n and "curto" in n for n in _ver(tmp_path, [_dois()], pads, texto.format("F.Cu")).notas)
    for outra in ("B.Cu", "F.SilkS"):
        assert not _ver(tmp_path, [_dois()], pads, texto.format(outra)).notas


def test_pinos_com_o_mesmo_nome(tmp_path):
    """Num módulo, dois GND estão ligados por dentro; num conector, não."""
    pads = [_fp("U1", 0, 0, [("1", 0, 0, "GND"), ("2", 10, 0, "GND")]), _fp("R1", 0, 10, [("1", 0, 0, "GND"), ("2", 10, 0, "/B")]), _pista(0, 0, 0, 10, "GND")]
    r = _peca("R1", {"1": ("", "GND"), "2": ("", "/B")})
    for lib, gravidade in (("X:CI", "aviso"), ("Connector_Generic:Conn_01x02", "erro"), ("Connector:USB_C_Receptacle", "aviso")):
        ver = _ver(tmp_path, [_peca("U1", {"1": ("GND", "GND"), "2": ("GND", "GND")}, lib), r], *pads)
        assert _tipos(ver) == [("aberto", gravidade)], lib
