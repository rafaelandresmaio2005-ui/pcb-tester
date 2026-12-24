"""Uma ficha do utilizador mal escrita dá um aviso; não impede de abrir as placas."""

import os
import shutil
from pathlib import Path

import pytest
from placas import ESP, J, ambiente, mensagens

from pcbsim import app_mac, biblioteca, componentes, espaco, modelos3d, perifericos, servidor_mcp, termica

TERMICO = '[[termico]]\nid = "x"\ntheta_ja_c_w = 50\nt_max_c = 125\nreconhecer = { footprint = "X" }\n'
PERIFERICO = '[[periferico]]\nid = "x"\nmotor = "led"\nnome = "n"\n'
PECA = '[[peca]]\nid = "x"\ntipo = "led"\nreconhecer = { valor = "X" }\n'


def _escreve(pasta: Path, texto: str) -> None:
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "a.toml").write_bytes(texto.encode("latin-1"))


def _uma(texto):  # [peca] em vez de [[peca]]
    return texto.replace("[[", "[").replace("]]", "]")


@pytest.mark.parametrize("texto", [TERMICO + 'p_max_w = "0,5"', TERMICO + 'prioridade = "alta"', TERMICO.replace('"X"', "5"), _uma(TERMICO),
                                   TERMICO + 'descricao = "é"'])
def test_termicas(texto):
    _escreve(termica.dir_utilizador(), texto)
    cat = termica.catalogo()
    assert len(cat.erros) == 1 and "x" not in cat.fichas and cat.fichas


@pytest.mark.parametrize("texto", [_uma(PERIFERICO), PERIFERICO + 'descricao = "é"', "periferico = 3"])
def test_perifericos(texto):
    _escreve(perifericos.dir_utilizador(), texto)
    cat = perifericos.catalogo()
    assert len(cat.erros) == 1 and "x" not in cat.fichas and cat.fichas


@pytest.mark.parametrize("texto", [_uma(PECA), PECA.replace('"X"', "5"), PECA.replace('"X"', '"("'), PECA + 'descricao = "é"', "isto não é TOML"])
def test_pecas(tmp_path, texto):
    _escreve(biblioteca.dir_utilizador(), texto)
    assert len(mensagens(ambiente(tmp_path, ESP({}), J("J1", "+3V3")), "aviso", "Fichas de peças ignoradas")) == 1


def test_modelo_oficial_do_kicad(monkeypatch):
    """A descarga usa a do índice de componentes (com o curl quando o Python não tem certificados), e uma falha não é para sempre."""
    pedidos = []

    def descarregar(url):
        pedidos.append(url)
        if len(pedidos) == 1:
            raise componentes.ErroComponentes("sem rede")
        return b"ISO-10303-21;"

    monkeypatch.setattr(componentes, "descarregar", descarregar)
    monkeypatch.setattr(modelos3d, "_falhou", {})
    rel = "${KICAD10_3DMODEL_DIR}/Teste.3dshapes/Nao_Existe_1x1.step"
    assert modelos3d.obter(rel, Path()) is None and modelos3d.obter(rel, Path()) is None and len(pedidos) == 1
    monkeypatch.setattr(modelos3d, "TENTAR_OUTRA_VEZ_S", 0.0)
    assert modelos3d.obter(rel, Path()) == (b"ISO-10303-21;", "step")
    assert (Path(os.environ["PCBSIM_CASA"]) / "modelos3d" / "Teste.3dshapes" / "Nao_Existe_1x1.step").is_file()


def test_formato_vai_no_pacote():
    doc = Path(servidor_mcp.__file__).with_name("docs") / "formato-pcb_sim.md"
    assert doc.read_text(encoding="utf-8").startswith("#") and "[[externo]]" in servidor_mcp.t_formato({})


def test_gpios_do_stm32_pelo_nome():
    assert servidor_mcp._niveis({"gpios": {"PA5": "1", "GPIO2": "0", "4": "z"}}) == {5: "1", 2: "0", 4: "z"}


def test_arrastar_a_mesma_pasta_abre_o_projeto_que_ja_existe(tmp_path, monkeypatch):
    monkeypatch.setattr(espaco, "raiz", lambda: tmp_path / "placas")
    pasta = tmp_path / "blink"
    shutil.copytree(Path(__file__).resolve().parent.parent / "examples" / "blink", pasta, ignore=shutil.ignore_patterns("*.pcb_sim"))
    a = app_mac._no_espaco(str(pasta))
    assert a.startswith(str(tmp_path / "placas")) and app_mac._no_espaco(str(pasta)) == a
