"""Esquemáticos com várias folhas, lidos sem o KiCad instalado (`kicad.py`)."""

import pytest

from pcbsim import kicad

# Um símbolo de um pino só (em 0, 0) e o da massa: chegam para ver o que fica ligado a quê.
SIMBOLOS = """(lib_symbols
  (symbol "T:P" (property "Description" "um pino") (property "ki_keywords" "teste") (symbol "P_1_1" (pin passive line (at 0 0 0) (length 0) (name "~") (number "1"))))
  (symbol "T:DUPLO" (symbol "DUPLO_1_1" (pin input line (at 0 0 0) (length 0) (name "A") (number "1")))
                    (symbol "DUPLO_2_1" (pin output line (at 0 0 0) (length 0) (name "Y") (number "2"))))
  (symbol "T:CHEIO" (symbol "CHEIO_1_1" (pin passive line (at 0 0 0) (length 0) (name "S") (number "[1,3,5-7]"))))
  (symbol "power:GND" (power) (symbol "GND_1_1" (pin power_in line (at 0 0 0) (length 0) (name "GND") (number "1")))))"""


def peca(ref, x, y, instancias="", lib="T:P", extra="", unidade=1, uuid=""):
    return (f'(symbol (lib_id "{lib}") (at {x} {y} 0) (unit {unidade}) {extra} (uuid "{uuid or ref}") '
            f'(property "Reference" "{ref}") (property "Value" "{lib.split(":")[1]}") {instancias})')


def instancias(**por_caminho):
    return '(instances (project "p" ' + " ".join(
        f'(path "{c.replace("_", "/")}" (reference "{r}") (unit 1))' for c, r in por_caminho.items()) + "))"


def etiqueta(tipo, texto, x, y):
    return f'({tipo} "{texto}" (at {x} {y} 0))'


def folha(nome, ficheiro, uuid, *pinos, extra=""):
    return (f'(sheet (at 100 100) (size 20 20) {extra} (uuid "{uuid}") (property "Sheetname" "{nome}") (property "Sheetfile" "{ficheiro}") '
            + " ".join(f'(pin "{n}" input (at {x} {y} 180))' for n, x, y in pinos) + ")")


def escrever(pasta, nome, *itens, uuid="raiz", versao=20250114):
    p = pasta / f"{nome}.kicad_sch"
    p.write_text(f'(kicad_sch (version {versao}) (generator "eeschema") (uuid "{uuid}") {SIMBOLOS}\n' + "\n".join(itens) + ")", encoding="utf-8")
    return p


def grupos(nl):
    return {n: {r for r, _ in pinos} for n, pinos in nl.nets.items()}


def test_dois_canais_do_mesmo_ficheiro(tmp_path):
    """A mesma folha usada duas vezes: peças com referências próprias e a etiqueta local de cada uma à parte."""
    escrever(tmp_path, "canal", peca("R1", 10, 10, instancias(_raiz_a="R1", _raiz_b="R2")), peca("R9", 20, 10, instancias(_raiz_a="R11", _raiz_b="R12")),
             etiqueta("hierarchical_label", "SAIDA", 10, 10), etiqueta("label", "MEIO", 20, 10), peca("C1", 30, 10, instancias(_raiz_a="C1", _raiz_b="C2")),
             etiqueta("label", "MEIO", 30, 10), uuid="canal")
    raiz = escrever(tmp_path, "raiz", folha("Canal A", "canal.kicad_sch", "a", ("SAIDA", 50, 50)), folha("Canal/B", "canal.kicad_sch", "b", ("SAIDA", 60, 60)),
                    peca("J1", 40, 50), "(wire (pts (xy 40 50) (xy 50 50)))", etiqueta("label", "CARGA_A", 45, 50), peca("J2", 60, 60))
    g = grupos(kicad.load(raiz, use_kicad_cli=False))
    assert g == {"/CARGA_A": {"J1", "R1"}, "/Canal{slash}B/SAIDA": {"J2", "R2"}, "/Canal A/MEIO": {"R11", "C1"}, "/Canal{slash}B/MEIO": {"R12", "C2"}}


def test_o_que_e_global_liga_as_folhas_e_o_que_e_local_nao(tmp_path):
    escrever(tmp_path, "um", peca("R1", 10, 10), etiqueta("global_label", "BUS_EN", 10, 10), peca("R2", 20, 10), etiqueta("label", "X", 20, 10),
             peca("R3", 30, 10), peca("#PWR1", 30, 10, lib="power:GND"), peca("R7", 40, 10), etiqueta("label", "BUS_EN", 40, 10), uuid="um")
    escrever(tmp_path, "dois", peca("R4", 10, 10), etiqueta("global_label", "BUS_EN", 10, 10), peca("R5", 20, 10), etiqueta("label", "X", 20, 10),
             peca("R6", 30, 10), peca("#PWR2", 30, 10, lib="power:GND"), peca("R8", 40, 10), etiqueta("label", "BUS_EN", 40, 10), uuid="dois")
    raiz = escrever(tmp_path, "raiz", folha("Um", "um.kicad_sch", "1"), folha("Dois", "dois.kicad_sch", "2"))
    g = grupos(kicad.load(raiz, use_kicad_cli=False))
    # Numa folha, o mesmo texto é a mesma net, seja a etiqueta local ou global.
    assert g == {"BUS_EN": {"R1", "R4", "R7", "R8"}, "/Um/X": {"R2"}, "/Dois/X": {"R5"}, "GND": {"R3", "R6"}}


def test_barramento_entre_folhas(tmp_path):
    escrever(tmp_path, "filha", *(peca(f"R{n}", 10, 10 * (n + 1)) for n in range(3)), *(etiqueta("label", f"Q{n}", 10, 10 * (n + 1)) for n in range(3)),
             "(bus (pts (xy 80 0) (xy 80 50)))", etiqueta("hierarchical_label", "Q[0..2]", 80, 20),
             peca("R9", 30, 10), etiqueta("label", "SDA", 30, 10), etiqueta("hierarchical_label", "I2C{SDA SCL}", 90, 20), uuid="filha")
    raiz = escrever(tmp_path, "raiz", folha("Filha", "filha.kicad_sch", "f", ("Q[0..2]", 50, 50), ("I2C{SDA SCL}", 50, 70)),
                    "(bus (pts (xy 50 50) (xy 20 50)))", etiqueta("label", "D[0..2]", 30, 50), *(peca(f"J{n}", 5, 10 * (n + 1)) for n in range(3)),
                    *(etiqueta("label", f"D{n}", 5, 10 * (n + 1)) for n in range(3)), "(bus (pts (xy 50 70) (xy 20 70)))", peca("J9", 5, 90),
                    etiqueta("label", "I2C.SDA", 5, 90))
    g = grupos(kicad.load(raiz, use_kicad_cli=False))
    assert [g[f"/D{n}"] for n in range(3)] == [{f"J{n}", f"R{n}"} for n in range(3)]
    assert kicad._membros("I2C{SDA SCL}", {}) == ["I2C.SDA", "I2C.SCL"] and kicad._membros("{A B[1..0]}", {}) == ["A", "B0", "B1"]
    assert kicad._membros("USB_D+", {}) is None and kicad._membros("{X}", {"X": ["DP", "DM"]}) == ["DP", "DM"]


def test_unidades_da_mesma_peca_em_folhas_diferentes(tmp_path):
    escrever(tmp_path, "filha", peca("U1", 10, 10, lib="T:DUPLO", unidade=2, uuid="u1b"), etiqueta("global_label", "Y", 10, 10), uuid="filha")
    raiz = escrever(tmp_path, "raiz", folha("Filha", "filha.kicad_sch", "f"), peca("U1", 10, 10, lib="T:DUPLO"), peca("R1", 10, 10))
    nl = kicad.load(raiz, use_kicad_cli=False)
    u = nl.components["U1"]
    assert u.pins["1"].net == "Net-(U1A-A)" and u.pins["2"].net == "Y" and not nl.avisos  # como o KiCad: a unidade vai no nome
    assert (u.pins["1"].tipo, u.pins["1"].unidade, u.pins["2"].tipo, u.pins["2"].unidade) == ("input", 1, "output", 2)
    assert nl.components["R1"].descricao == "um pino" and nl.components["R1"].palavras == "teste"


def test_pecas_com_a_mesma_referencia_nao_se_juntam(tmp_path):
    raiz = escrever(tmp_path, "raiz", peca("R?", 10, 10, uuid="x"), peca("R?", 20, 10, uuid="y"), peca("J1", 10, 10), peca("J2", 20, 10))
    nl = kicad.load(raiz, use_kicad_cli=False)
    assert set(nl.components) == {"R?", "R?_2", "J1", "J2"} and len(nl.nets) == 2
    assert len(nl.avisos) == 1 and "R?" in nl.avisos[0] and "Annotate" in nl.avisos[0]


def test_referencias_do_kicad_6(tmp_path):
    """O KiCad 6 guarda as referências de todas as folhas na raiz, sem o uuid dela no caminho."""
    escrever(tmp_path, "canal", peca("R1", 10, 10, uuid="r"), etiqueta("global_label", "X", 10, 10), uuid="canal", versao=20211123)
    raiz = escrever(tmp_path, "raiz", folha("A", "canal.kicad_sch", "a"), folha("B", "canal.kicad_sch", "b"),
                    '(symbol_instances (path "/a/r" (reference "R1") (unit 1)) (path "/b/r" (reference "R2") (unit 1)))', versao=20211123)
    assert grupos(kicad.load(raiz, use_kicad_cli=False)) == {"X": {"R1", "R2"}}


def test_folha_que_nao_se_monta_e_pinos_empilhados(tmp_path):
    escrever(tmp_path, "filha", peca("Q1", 10, 10, lib="T:CHEIO"), uuid="filha")
    raiz = escrever(tmp_path, "raiz", folha("Opção", "filha.kicad_sch", "f", extra="(on_board no) (dnp yes)"))
    q = kicad.load(raiz, use_kicad_cli=False).components["Q1"]
    assert q.fields["dnp"] == "yes" and q.fields["exclude_from_board"] == "yes"
    assert list(q.pins) == ["1", "3", "5", "6", "7"] and len({p.net for p in q.pins.values()}) == 1


def test_simbolo_alterado_no_esquematico(tmp_path):
    """Um símbolo mudado no esquemático fica lá com outro nome (`lib_name`): são esses os pinos que valem."""
    raiz = escrever(tmp_path, "raiz", peca("R1", 10, 10, extra='(lib_name "P_1")'), peca("J1", 12, 10))
    raiz.write_text(raiz.read_text().replace('(symbol "power:GND"', '(symbol "P_1" (symbol "P_1_1_1" (pin passive line (at 2 0 0) (length 0) '
                                             '(name "~") (number "1")))) (symbol "power:GND"', 1))
    assert grupos(kicad.load(raiz, use_kicad_cli=False)) == {"Net-(J1-Pad1)": {"R1", "J1"}}


def test_folha_em_falta_e_folha_dentro_dela_propria(tmp_path):
    raiz = escrever(tmp_path, "raiz", folha("Saídas", "saidas.kicad_sch", "s"))
    with pytest.raises(kicad.KicadError, match="Saídas.*saidas.kicad_sch"):
        kicad.load(raiz, use_kicad_cli=False)
    escrever(tmp_path, "saidas", folha("Outra", "raiz.kicad_sch", "o"), uuid="saidas")
    with pytest.raises(kicad.KicadError, match="dentro dela própria"):
        kicad.load(raiz, use_kicad_cli=False)
