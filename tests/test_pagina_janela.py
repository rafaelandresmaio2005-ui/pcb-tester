"""A página da janela (ui/app.html) tem os elementos que o app.js usa, e cada id uma só vez."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

UI = Path(__file__).resolve().parents[1] / "src" / "pcbsim" / "ui"


def test_ids_do_app_js_existem_no_app_html():
    html, js = (UI / "app.html").read_text(encoding="utf-8"), (UI / "app.js").read_text(encoding="utf-8")
    ids = Counter(re.findall(r'\sid="([^"]+)"', html))
    assert not [i for i, n in ids.items() if n > 1], "ids repetidos no app.html"
    usados = set(re.findall(r'\$\("([\w-]+)"\)', js))
    assert usados and not usados - set(ids), f"o app.js usa ids que não existem: {sorted(usados - set(ids))}"


def test_instrumentos_usam_o_mesmo_painel():
    html = (UI / "app.html").read_text(encoding="utf-8")
    for i in ("multimetro", "osc"):
        m = re.search(rf'<\w+ class="Instrumento" id="{i}" hidden>\s*<div class="TituloInst"><b[^>]*>[^<]+</b><button class="fechar"', html)
        assert m, f"#{i} sem o título e o botão de fechar comuns (.Instrumento)"


def test_instrumentos_nao_acumulam_pedidos():
    """Os pedidos repetidos dos instrumentos esperam pela resposta anterior (aCada), senão enchem o servidor."""
    js = (UI / "app.js").read_text(encoding="utf-8")
    assert all(re.search(rf"\b{x}\.t = aCada\(", js) for x in ("mm", "ter", "en", "osc"))


def test_cada_aba_registada_existe():
    """As abas do app.js são das que o abas.js conhece, e cada aba de página tem a sua secção no app.html."""
    html, js, abas = ((UI / f).read_text(encoding="utf-8") for f in ("app.html", "app.js", "abas.js"))
    ordem = re.findall(r'"(\w+)"', re.search(r"const ORDEM = \[(.*?)\]", abas).group(1))
    registadas = re.findall(r'^registarAba\(\{ id: "(\w+)"', js, re.M)
    assert registadas and set(registadas) <= set(ordem)
    paginas = set(re.findall(r'^registarAba\(\{ id: "(\w+)".*pagina: true', js, re.M))
    assert paginas == set(re.findall(r'<section class="Pagina" id="aba-(\w+)" hidden>', html))


def test_modulos_da_janela_sao_servidos():
    """O app.js só importa módulos que o servidor serve."""
    from pcbsim import server

    js = (UI / "app.js").read_text(encoding="utf-8")
    assert set(re.findall(r'from "(/[\w.-]+)"', js)) <= set(server.STATIC)


def test_relogio_anda_sem_eventos():
    """Com a placa quieta não há eventos: a janela lê o tempo do servidor (GET /tempo), e só com uma simulação."""
    import json
    import urllib.request
    from types import SimpleNamespace

    from pcbsim import server

    agora = {"sim": None}
    ctx = SimpleNamespace(atual=lambda: agora["sim"], estado=dict, placa=dict, editor=None, assistente=None, ouvir=lambda f: None, modelos=lambda: ([], None))
    httpd = server.serve(ctx, port=0)
    try:
        def ler():
            with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_address[1]}/tempo", timeout=5) as r:
                return json.load(r)

        assert ler() == {"t": None}
        agora["sim"] = SimpleNamespace(tempo=lambda: 12.5)
        assert ler() == {"t": 12.5}
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert re.search(r'aCada\(1000, .*?fetch\("/tempo"\)', (UI / "app.js").read_text(encoding="utf-8"), re.S)


def _luminancia(cor: str) -> float:
    canais = [int(cor[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in canais)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contraste(a: str, b: str) -> float:
    x, y = sorted((_luminancia(a), _luminancia(b)), reverse=True)
    return (x + 0.05) / (y + 0.05)


def test_textos_de_estado_leem_se_nos_dois_temas():
    """Verde, laranja, vermelho e azul como texto, e o branco dos botões principais: 4,5:1 (WCAG AA)."""
    barra, orca = (re.sub(r"/\*.*?\*/", "", (UI / f).read_text(encoding="utf-8"), flags=re.S) for f in ("barra.css", "orca/global.css"))
    for tema in ("claro", "escuro"):
        def cor(css, nome):
            for bloco in re.findall(rf'\[data-tema="{tema}"\]\s*\{{(.*?)\}}', css, re.S):
                m = re.search(rf"{nome}\s*:\s*(#[0-9A-Fa-f]{{6}})", bloco)
                if m:
                    return m.group(1)
            raise AssertionError(f"{nome} em falta no tema {tema}")

        fundo = cor(orca, "--bg-color")
        for nome in ("--ok-texto", "--warn-texto", "--erro-texto", "--link-texto"):
            assert _contraste(cor(barra, nome), fundo) >= 4.5, (tema, nome)
        for css, nome in ((orca, "--main-color"), (barra, "--barra-sel"), (barra, "--acao-bg")):
            assert _contraste("#FFFFFF", cor(css, nome)) >= 4.5, (tema, nome)


def test_inicio_usa_se_com_o_teclado():
    """Tudo o que se carrega no Início é um botão a sério (o menu de contexto repete o que os cartões têm)."""
    html, js = ((UI / f).read_text(encoding="utf-8") for f in ("inicio.html", "orca/home.js"))
    fora = [(tag, a) for tag, a in re.findall(r"<(\w+)([^>]*\bon[cC]lick=[^>]*)>", html) if tag != "button" and "CT_Item" not in a and "BtnItem" not in a]
    assert not fora
    for classe in ("FileName", "FileActionsReveal", "FileActionsRemove"):
        assert re.search(rf'<button type="button" class="{classe}\b', js), classe


def test_abas_medem_se_a_si_proprias():
    """O editor e o assistente também tiram lugar às abas: não chega olhar para a largura da janela."""
    html, ass = ((UI / f).read_text(encoding="utf-8") for f in ("app.html", "assistente.css"))
    assert "container: abas / inline-size" in html and html.count("@container abas") == 2
    assert "#Abas" not in ass
