from pathlib import Path

import pytest

from pcbsim import kicad, sexpr

EXAMPLE = Path(__file__).parent.parent / "examples" / "blink" / "blink.kicad_sch"


def test_sexpr_basico():
    t = sexpr.parse('(a "b c" (d 1 2) (e "x\\"y"))')
    assert t == ["a", "b c", ["d", "1", "2"], ["e", 'x"y']]
    assert sexpr.value(t, "d") == "1"


def test_transform_rotacao():
    # pino em (0, 3.81) de uma resistência rodada 90 graus fica à esquerda
    assert kicad._transform(0, 3.81, 100, 100, 90, None) == pytest.approx((96.19, 100))
    assert kicad._transform(0, 3.81, 100, 100, 0, None) == pytest.approx((100, 96.19))
    assert kicad._transform(3.81, 0, 100, 100, 0, "y") == pytest.approx((96.19, 100))


def test_exemplo_blink_leitor_proprio():
    nl = kicad.load(EXAMPLE, use_kicad_cli=False)
    assert set(nl.components) == {"U1", "R1", "D1", "J1", "J2"}
    u1 = nl.components["U1"]
    assert nl.components["J1"].pins["1"].net == "/LED_EXT"
    assert u1.pins["26"].net == "/LED_EXT"
    assert u1.pins["24"].name == "IO2"
    assert u1.pins["24"].net == "/LED_STATUS"
    assert nl.components["R1"].pins["1"].net == "/LED_STATUS"
    # resistência -> ânodo do LED
    assert nl.components["R1"].pins["2"].net == nl.components["D1"].pins["2"].net
    assert nl.components["D1"].pins["1"].net == "GND"
    assert u1.pins["1"].net == "GND"
    assert u1.pins["2"].net == "+3V3"


@pytest.mark.skipif(kicad.find_kicad_cli() is None, reason="kicad-cli não instalado")
def test_leitor_proprio_igual_ao_kicad_cli():
    ours = kicad.load(EXAMPLE, use_kicad_cli=False)
    theirs = kicad.load(EXAMPLE, use_kicad_cli=True)

    def groups(nl):
        return sorted(sorted(f"{r}.{p}" for r, p in m) for m in nl.nets.values())

    assert groups(ours) == groups(theirs)
    named = {n for n in ours.nets if not n.startswith(("Net-", "unconnected-"))}
    assert named <= set(theirs.nets)


def test_flags_hide():
    assert sexpr.has_flag(sexpr.parse("(pin hide)"), "hide")
    assert sexpr.has_flag(sexpr.parse("(pin (hide yes))"), "hide")
    assert not sexpr.has_flag(sexpr.parse("(pin (hide no))"), "hide")


def _rotated_example(tmp_path, ang, mir):
    """Exemplo com o D1 rodado/espelhado e os fios ligados onde o KiCad põe os pinos."""
    import re

    s = re.sub(
        r'\(symbol \(lib_id "Device:LED"\) \(at [\d.]+ [\d.]+ \d+\)',
        f'(symbol (lib_id "Device:LED") (at 140 140 {ang}){" (mirror " + mir + ")" if mir else ""}',
        EXAMPLE.read_text(),
    )
    a = kicad._transform(3.81, 0, 140, 140, ang, mir)
    k = kicad._transform(-3.81, 0, 140, 140, ang, mir)
    s = s.replace("(wire (pts (xy 129.54 100) (xy 129.54 102.87))", f"(wire (pts (xy 129.54 100) (xy {a[0]:.2f} {a[1]:.2f}))")
    s = s.replace("(wire (pts (xy 129.54 110.49) (xy 129.54 114.3))", f"(wire (pts (xy {k[0]:.2f} {k[1]:.2f}) (xy 129.54 114.3))")
    p = tmp_path / f"r{ang}{mir}.kicad_sch"
    p.write_text(s)
    return p


@pytest.mark.skipif(kicad.find_kicad_cli() is None, reason="kicad-cli não instalado")
@pytest.mark.parametrize("ang", [0, 90, 180, 270])
@pytest.mark.parametrize("mir", [None, "x", "y"])
def test_rotacao_espelho_igual_ao_kicad(tmp_path, ang, mir):
    nl = kicad.load(_rotated_example(tmp_path, ang, mir), use_kicad_cli=True)
    assert nl.components["D1"].pins["1"].net == "GND"
    assert nl.components["D1"].pins["2"].net == nl.components["R1"].pins["2"].net


def test_contorno_com_cantos_bezier(tmp_path):
    # Edge.Cuts com cantos arredondados em gr_curve (Bézier), como desenha o KiCad 10,
    # e um rasgo interno: o contorno é o retângulo de 100 mm, não o rasgo.
    from pcbsim.kicad_pcb import parse_pcb

    k = 2.761424
    linhas = [
        (5, 0, 95, 0), (100, 5, 100, 95), (95, 100, 5, 100), (0, 95, 0, 5),
    ]
    curvas = [
        ((95, 0), (95 + k, 0), (100, 5 - k), (100, 5)),
        ((100, 95), (100, 95 + k), (95 + k, 100), (95, 100)),
        ((5, 100), (5 - k, 100), (0, 95 + k), (0, 95)),
        ((0, 5), (0, 5 - k), (5 - k, 0), (5, 0)),
    ]
    g = []
    for x1, y1, x2, y2 in linhas:
        g.append(f'(gr_line (start {x1} {y1}) (end {x2} {y2}) (layer "Edge.Cuts"))')
    for c in curvas:
        pts = " ".join(f"(xy {x} {y})" for x, y in c)
        g.append(f'(gr_curve (pts {pts}) (layer "Edge.Cuts"))')
    g.append('(gr_rect (start 60 40) (end 98 43) (layer "Edge.Cuts"))')
    pcb = tmp_path / "p.kicad_pcb"
    pcb.write_text('(kicad_pcb (version 20240108) (general (thickness 1.6))\n' + "\n".join(g) + ")\n")
    d = parse_pcb(pcb)
    xs = [p[0] for p in d["contorno"]]
    ys = [p[1] for p in d["contorno"]]
    assert (min(xs), max(xs), min(ys), max(ys)) == pytest.approx((0, 100, 0, 100), abs=1e-6)
    assert len(d["recortes"]) == 1


@pytest.mark.parametrize("com_juncao", [False, True], ids=["sem-juncao", "com-juncao"])
def test_fios_cruzados_no_leitor_proprio(tmp_path, com_juncao):
    # Os fios cruzam-se a meio, longe dos pinos. Só a junção os deve ligar.
    simbolos = "\n".join(
        f'(symbol (lib_id "Test:Terminal") (at {x} {y} 0) (unit 1)'
        f' (property "Reference" "J{i}") (property "Value" "Terminal"))'
        for i, (x, y) in enumerate(((10, 20), (30, 20), (20, 10), (20, 30)), start=1)
    )
    juncao = "(junction (at 20 20) (diameter 0) (color 0 0 0 0))" if com_juncao else ""
    ficheiro = tmp_path / "cruzamento.kicad_sch"
    ficheiro.write_text(f"""(kicad_sch (version 20231120) (generator eeschema)
      (lib_symbols (symbol "Test:Terminal" (symbol "Terminal_1_1"
        (pin passive line (at 0 0 0) (length 2.54) (name "~") (number "1")))))
      (wire (pts (xy 10 20) (xy 30 20)))
      (wire (pts (xy 20 10) (xy 20 30)))
      {juncao}
      {simbolos}
    )""", encoding="utf-8")

    nl = kicad.load(ficheiro, use_kicad_cli=False)
    grupos = {frozenset(pinos) for pinos in nl.nets.values()}
    horizontal = frozenset({("J1", "1"), ("J2", "1")})
    vertical = frozenset({("J3", "1"), ("J4", "1")})
    assert grupos == ({horizontal | vertical} if com_juncao else {horizontal, vertical})


@pytest.mark.parametrize("lado, angulo, centro", [("F", 90, (10, 20)), ("B", -90, (12, 26))])
def test_pad_fora_do_centro_num_footprint_rodado(tmp_path, lado, angulo, centro):
    from pcbsim.kicad_pcb import parse_pcb

    # A posição do pad é local. O ângulo que o KiCad guarda no pad já é absoluto.
    pcb = tmp_path / "rodado.kicad_pcb"
    pcb.write_text(f"""(kicad_pcb (version 20240108)
      (net 1 "SDA")
      (footprint "Teste:Sensor" (layer "{lado}.Cu") (at 11 23 {angulo})
        (property "Reference" "U1")
        (pad "1" smd rect (at 3 -1 30) (size 2 1)
          (layers "{lado}.Cu" "{lado}.Paste" "{lado}.Mask") (net 1 "SDA")))
    )""", encoding="utf-8")

    componente, = parse_pcb(pcb)["componentes"]
    assert componente["lado"] == lado
    pad, = componente["pads"]
    assert (pad["x"], pad["y"]) == pytest.approx(centro)
    assert pad["rot"] == 30
    assert pad["camadas"] == [f"{lado}.Cu", f"{lado}.Paste", f"{lado}.Mask"]
    assert pad["net"] == "SDA"


def test_zona_sem_preenchimento_nao_acrescenta_cobre(tmp_path):
    from pcbsim.kicad_pcb import parse_pcb

    # Na frente há só o contorno. No verso o cobre ocupa menos do que o contorno.
    pcb = tmp_path / "zonas.kicad_pcb"
    pcb.write_text("""(kicad_pcb (version 20240108)
      (zone (net 0) (layer "F.Cu")
        (polygon (pts (xy 0 0) (xy 8 0) (xy 0 8))))
      (zone (net 0) (layer "B.Cu")
        (polygon (pts (xy 0 0) (xy 8 0) (xy 0 8)))
        (filled_polygon (layer "B.Cu") (pts (xy 1 1) (xy 5 1) (xy 1 5))))
    )""", encoding="utf-8")

    assert parse_pcb(pcb)["zonas"] == [{"camada": "B.Cu", "pontos": [[1, 1], [5, 1], [1, 5]]}]


def test_led_smd_com_pads_em_mm_nao_e_um_led_de_5mm():
    # "Pad1.05x0.95mm" acaba em "5mm": punha a luz do LED 7 mm acima da placa na vista 3D.
    from pcbsim.kicad_pcb import classify

    for smd in ("LED_SMD:LED_0603_1608Metric_Pad1.05x0.95mm_HandSolder", "LED_SMD:LED_0603_1608Metric",
                "LED_SMD:LED_0805_2012Metric_Pad1.15x1.40mm_HandSolder", "LED_SMD:LED_WS2812B_PLCC4_5.0x5.0mm_P3.2mm"):
        assert classify(smd, "D1") == (0.8, "led"), smd
    for tht in ("LED_THT:LED_D5.0mm", "LED_THT:LED_D5.0mm_Clear", "minha:LED-5mm", "minha:LED5MM"):
        assert classify(tht, "D1") == (8.6, "led5"), tht
