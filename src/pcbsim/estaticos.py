"""Ficheiros da interface servidos às janelas (Início e simulação).

Só se servem ficheiros do pacote que estão nesta lista (nunca um caminho qualquer):
os nomeados à mão por cada servidor, tudo o que está em `ui/orca/` (código e
imagens do OrcaSlicer, ver ui/orca/ORIGEM.md) e os ícones de `ui/icones/` (os `.svg`
que não começam por `_`; regras em ui/icones/LEIA-ME.md).
"""

from __future__ import annotations

import mimetypes
from importlib import resources

COMUNS = {
    "/barra.css": "ui/barra.css",
    "/i18n.js": "ui/i18n.js",
    "/sem-placa.svg": "ui/sem-placa.svg",
    "/logotipo.svg": "ui/logotipo.svg",
}

IDIOMAS_HTML = {"pt": "pt-PT", "en": "en"}

TEXTO = ("text/", "application/javascript", "image/svg+xml", "application/json")


def _orca() -> dict[str, str]:
    out: dict[str, str] = {}
    raiz = resources.files("pcbsim").joinpath("ui/orca")

    def andar(pasta, prefixo: str) -> None:
        for f in pasta.iterdir():
            if f.name.startswith(".") or f.name == "__pycache__":
                continue
            if f.is_dir():
                andar(f, f"{prefixo}{f.name}/")
            else:
                out[f"/orca/{prefixo}{f.name}"] = f"ui/orca/{prefixo}{f.name}"

    if raiz.is_dir():
        andar(raiz, "")
    return out


def icones() -> dict[str, str]:
    """Os ícones do pcbsim: `/icones/<nome>.svg` (o modelo `_modelo.svg` fica de fora)."""
    raiz = resources.files("pcbsim").joinpath("ui/icones")
    if not raiz.is_dir():
        return {}
    return {
        f"/icones/{f.name}": f"ui/icones/{f.name}"
        for f in raiz.iterdir()
        if f.name.endswith(".svg") and not f.name.startswith(("_", "."))
    }


def tabela(proprios: dict[str, str]) -> dict[str, str]:
    """URL -> ficheiro do pacote: os do servidor, os comuns, os ícones e os do OrcaSlicer."""
    return {**COMUNS, **icones(), **_orca(), **proprios}


def tipo(rel: str) -> str:
    if rel.endswith(".js"):
        return "text/javascript; charset=utf-8"
    if rel.endswith(".wasm"):
        return "application/wasm"
    t = mimetypes.guess_type(rel)[0] or "application/octet-stream"
    return f"{t}; charset=utf-8" if t.startswith(TEXTO) else t


def ler(rel: str) -> bytes:
    return resources.files("pcbsim").joinpath(rel).read_bytes()


def tema() -> str:
    """O tema escolhido no Início (escuro por omissão)."""
    from . import espaco

    try:
        t = espaco.Espaco.carregar().preferencias.get("tema", "escuro")
    except Exception:  # noqa: BLE001 — um índice estragado não pode impedir a janela de abrir
        t = "escuro"
    return t if t in espaco.TEMAS else "escuro"


def idioma() -> str:
    """O idioma escolhido na janela (português por omissão)."""
    from . import espaco

    try:
        lang = espaco.Espaco.carregar().preferencias.get("idioma", "pt")
    except Exception:  # noqa: BLE001 — um índice estragado não pode impedir a janela de abrir
        lang = "pt"
    return lang if lang in espaco.IDIOMAS else "pt"


def textos_idioma(lang: str | None = None) -> dict[str, str]:
    """Dicionário de tradução da interface para o idioma pedido."""
    import json

    from . import espaco

    escolhido = lang if lang in espaco.IDIOMAS else idioma()
    return json.loads(ler(f"ui/i18n/{escolhido}.json").decode("utf-8"))


def com_tema(html: bytes) -> bytes:
    """Põe o tema e o idioma no <html> e injeta os textos antes de a página aparecer (sem piscar)."""
    import json

    lang = idioma()
    tag = IDIOMAS_HTML[lang]
    html = html.replace(
        b'<html lang="pt-PT">',
        f'<html lang="{tag}" data-tema="{tema()}" data-idioma="{lang}">'.encode(),
        1,
    )
    try:
        dados = json.dumps(textos_idioma(lang), ensure_ascii=False).replace("</", "<\\/")
        script = f"<script>window.PCBSIM_I18N_DADOS={dados};</script>".encode()
        if b"<head>" in html:
            html = html.replace(b"<head>", b"<head>\n" + script, 1)
    except Exception:  # noqa: BLE001 — se faltar um catálogo, a página abre com o texto de origem
        pass
    return html
