"""Importação de projetos KiCad (6 a 10) para o modelo interno.

Dois caminhos:

1. Se o `kicad-cli` estiver instalado, exporta a netlist oficial do KiCad e lê-a.
2. Sem KiCad instalado, um leitor próprio do `.kicad_sch` calcula a conectividade a
   partir de fios, etiquetas, junções e símbolos de alimentação, com as folhas todas do
   projeto (hierárquicas ou soltas), o mesmo ficheiro usado em várias folhas e os
   barramentos que passam de uma folha para outra. Dá às nets os nomes que o KiCad dá,
   menos num caso: com um símbolo de alimentação e uma etiqueta global na mesma net,
   fica o nome do símbolo (GND, +5V), que é o que diz ao pcbsim o que a net é.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import sexpr as sx
from .netlist import Component, Netlist, Pin

KICAD_CLI_CANDIDATES = [
    "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
    "/Applications/KiCad.app/Contents/MacOS/kicad-cli",
]


class KicadError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# Ponto de entrada


def load(path: str | os.PathLike, use_kicad_cli: bool | None = None) -> Netlist:
    """Lê um .kicad_sch, .kicad_pro ou .net e devolve a Netlist.

    use_kicad_cli: None = usa se existir; True = obrigatório; False = nunca.
    """
    p = Path(path)
    if p.suffix == ".kicad_pro":
        p = p.with_suffix(".kicad_sch")
    if not p.exists():
        raise KicadError(f"ficheiro não encontrado: {p}")
    if p.suffix == ".net":
        return parse_netlist_file(p)
    if p.suffix != ".kicad_sch":
        raise KicadError(f"formato não suportado: {p.name} (esperado .kicad_sch, .kicad_pro ou .net)")

    cli = find_kicad_cli() if use_kicad_cli is not False else None
    if use_kicad_cli and not cli:
        raise KicadError("kicad-cli não encontrado; instala o KiCad 7 ou superior")
    if cli:
        nl = export_with_kicad_cli(p, cli)
        _completar(nl, p)
        return nl
    return parse_schematic_file(p)


def _completar(nl: Netlist, sch: Path) -> None:
    """O que a netlist do kicad-cli não traz e o leitor próprio sabe.

    Numa net com um símbolo de alimentação e uma etiqueta global, o KiCad fica com o nome da etiqueta. Fica aqui
    o do símbolo, como no leitor próprio: sem ele, uma massa com a etiqueta "AIR 1 aux -" não era massa. E, de
    cada pino, a unidade a que pertence (só vem na netlist a partir do KiCad 10) e o que o desenho diz dele."""
    try:
        nosso = parse_schematic_file(sch)
    except (KicadError, sx.SExprError, OSError, ValueError):
        return
    for c in nosso.components.values():
        if (d := nl.components.get(c.ref)) is None:
            continue
        d.palavras, d.descricao = d.palavras or c.palavras, d.descricao or c.descricao
        for num, p in c.pins.items():
            if (q := d.pins.get(num)) is not None:
                q.tipo, q.unidade, q.desenho = q.tipo or p.tipo, q.unidade or p.unidade, p.desenho
    novo: dict[str, str] = {}
    for c in nosso.components.values():
        for num, p in c.pins.items():
            q = nl.components[c.ref].pins.get(num) if c.ref in nl.components else None
            if p.net in nosso.alimentacoes and q is not None and q.net and q.net != p.net:
                novo[q.net] = p.net
    novo = {de: para for de, para in novo.items() if para not in nl.nets}
    for c in nl.components.values():
        for p in c.pins.values():
            p.net = novo.get(p.net, p.net)


_FOLHA = re.compile(r'\(property\s+"Sheet ?file"\s+"([^"]+)"')


def folhas(sch: str | os.PathLike) -> list[Path]:
    """O esquemático e as folhas dele (o ficheiro de cada folha, e as folhas dessas), sem repetir."""
    out: list[Path] = []
    fila = [Path(sch)]
    while fila:
        p = Path(os.path.normpath(fila.pop(0)))
        if p in out:
            continue
        out.append(p)
        try:
            texto = p.read_text(encoding="utf-8", errors="replace") if p.suffix == ".kicad_sch" else ""
        except OSError:
            continue
        fila += [p.parent / nome for nome in _FOLHA.findall(texto)]
    return out


def find_kicad_cli() -> str | None:
    env = os.environ.get("PCBSIM_KICAD_CLI")
    if env and Path(env).exists():
        return env
    found = shutil.which("kicad-cli")
    if found:
        return found
    for c in KICAD_CLI_CANDIDATES:
        if Path(c).exists():
            return c
    return None


def export_with_kicad_cli(sch: Path, cli: str) -> Netlist:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "board.net"
        cmd = [cli, "sch", "export", "netlist", "--format", "kicadsexpr", "-o", str(out), str(sch)]
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0 or not out.exists():
            raise KicadError(f"kicad-cli falhou: {r.stderr.strip() or r.stdout.strip()}")
        nl = parse_netlist_file(out)
    nl.source = f"{sch} (kicad-cli)"
    return nl


# ---------------------------------------------------------------------------
# Netlist exportada pelo KiCad (.net, formato kicadsexpr)


def parse_netlist_file(path: Path) -> Netlist:
    root = sx.ler(path)
    if sx.head(root) != "export":
        raise KicadError("não parece uma netlist KiCad (falta '(export')")
    nl = Netlist(source=str(path))

    libpart_pins: dict[tuple[str, str], dict[str, tuple[str, str]]] = {}  # número -> (nome, tipo elétrico)
    descricoes: dict[tuple[str, str], str] = {}
    libparts = sx.child(root, "libparts")
    for lp in sx.children(libparts, "libpart") if libparts else []:
        key = (sx.value(lp, "lib", ""), sx.value(lp, "part", ""))
        pins = {}
        for pin in sx.children(sx.child(lp, "pins"), "pin"):
            name = sx.value(pin, "name", "") or ""
            for num in _numeros(sx.value(pin, "num", "") or ""):
                pins[num] = "" if name == "~" else name, sx.value(pin, "type", "") or ""
        libpart_pins[key] = pins
        descricoes[key] = sx.value(lp, "description", "") or ""

    comps = sx.child(root, "components")
    for c in sx.children(comps, "comp") if comps else []:
        ref = sx.value(c, "ref", "")
        src = sx.child(c, "libsource")
        lib = sx.value(src, "lib", "") if src else ""
        part = sx.value(src, "part", "") if src else ""
        comp = Component(
            ref=ref,
            value=sx.value(c, "value", "") or "",
            lib_id=f"{lib}:{part}" if lib else part,
            footprint=sx.value(c, "footprint", "") or "",
            descricao=(sx.value(src, "description", "") if src else "") or descricoes.get((lib, part), ""),
        )
        fields = sx.child(c, "fields")
        for f in sx.children(fields, "field") if fields else []:
            n = sx.value(f, "name")
            if n and len(f) >= 3 and isinstance(f[-1], str):
                comp.fields[n] = f[-1]
        # Os atributos do símbolo vêm como propriedades sem valor: (property (name "dnp")).
        atributos = {sx.value(p, "name"): sx.value(p, "value", "") or "" for p in sx.children(c, "property")}
        comp.palavras = atributos.get("ki_keywords", "")
        comp.descricao = comp.descricao or comp.fields.get("Description", "") or atributos.get("ki_description", "")
        for nome in ("dnp", "exclude_from_board"):
            if nome in atributos:
                comp.fields[nome] = "yes"
        # A partir do KiCad 10, a netlist diz a que unidade pertence cada pino.
        unidades = {num: n for n, u in enumerate(sx.children(sx.child(c, "units"), "unit"), 1)
                    for p in sx.children(sx.child(u, "pins"), "pin") for num in _numeros(sx.value(p, "num", "") or "")}
        for num, (name, tipo) in libpart_pins.get((lib, part), {}).items():
            comp.pins[num] = Pin(number=num, name=name, tipo=tipo, unidade=unidades.get(num, 0))
        nl.components[ref] = comp

    nets = sx.child(root, "nets")
    for net in sx.children(nets, "net") if nets else []:
        name = sx.value(net, "name", "")
        for node in sx.children(net, "node"):
            ref = sx.value(node, "ref", "")
            num = sx.value(node, "pin", "")
            comp = nl.components.get(ref)
            if comp is None:
                continue
            pin = comp.pins.setdefault(num, Pin(number=num))
            func = sx.value(node, "pinfunction")
            if func and not pin.name:
                pin.name = func
            pin.net = name
    return nl


# ---------------------------------------------------------------------------
# Leitor próprio de .kicad_sch (com todas as folhas do projeto)

_SCALE = 10_000  # mm -> inteiros, para comparar pontos sem erros de vírgula flutuante


def _pt(x: float, y: float) -> tuple[int, int]:
    return (round(x * _SCALE), round(y * _SCALE))


@dataclass
class _LibPin:
    number: str
    name: str
    x: float
    y: float
    unit: int
    style: int
    etype: str
    hidden: bool
    desenho: str = ""  # `Pin.desenho`


@dataclass
class _LibSymbol:
    name: str
    pins: list[_LibPin]
    is_power: bool
    so_da_folha: bool = False  # símbolo de alimentação local (KiCad 9): só liga dentro da folha
    descricao: str = ""
    palavras: str = ""

    @property
    def unidades(self) -> int:
        return max((p.unit for p in self.pins), default=1)


def _numeros(numero: str) -> list[str]:
    """Os pads de um pino: '3' -> ['3']; '[1,3,5-7]' (pinos empilhados do KiCad 10) -> 1, 3, 5, 6 e 7."""
    if not (numero.startswith("[") and numero.endswith("]")):
        return [numero]
    out = []
    for parte in numero[1:-1].split(","):
        m = re.fullmatch(r"\s*(\D*)(\d+)\s*-\s*(\D*)(\d+)\s*", parte)
        if m and m[3] in ("", m[1]) and int(m[2]) <= int(m[4]):
            out += [f"{m[1]}{n}" for n in range(int(m[2]), int(m[4]) + 1)]
        elif parte.strip():
            out.append(parte.strip())
    return out or [numero]


_LADOS = {0: "<", 90: "v", 180: ">", 270: "^"}  # ângulo do pino no símbolo -> de que lado do corpo sai


def _desenho(pinos: list[tuple[_LibPin, float, float]], textos: list[tuple[str, float, float]]) -> None:
    """Muitos símbolos feitos por ferramentas (SnapEDA) não dão nome aos pinos e escrevem-no ao lado, como texto.
    Fica em `desenho` a letra mais perto de cada pino sem nome, ou o lado de onde ele sai se não as há para todos.

    `pinos`: cada pino com o ponto onde toca no corpo e o ângulo dele."""
    livres = [(p, ang, *corpo) for p, ang, corpo in pinos if not p.name]
    pares = sorted((math.dist((x, y), (tx, ty)), i, k) for i, (_, _, x, y) in enumerate(livres) for k, (_, tx, ty) in enumerate(textos))
    dados: dict[int, int] = {}
    for d, i, k in pares:
        if d <= 3.0 and i not in dados and k not in dados.values():
            dados[i] = k
    for i, (p, ang, _, _) in enumerate(livres):
        p.desenho = textos[dados[i]][0] if len(dados) == len(livres) else _LADOS.get(round(ang) % 360, "")


def _parse_lib_symbols(root) -> dict[str, _LibSymbol]:
    out: dict[str, _LibSymbol] = {}
    libs = sx.child(root, "lib_symbols")
    for sym in sx.children(libs, "symbol") if libs else []:
        name = sym[1]
        pins: list[_LibPin] = []
        bodies = [(0, 0, sym)] + [
            (int(m.group(1)), int(m.group(2)), sub)
            for sub in sx.children(sym, "symbol")
            if (m := re.search(r"_(\d+)_(\d+)$", sub[1]))
        ]
        for unit, style, body in bodies:
            lados: list[tuple[_LibPin, float, tuple[float, float]]] = []
            for pin in sx.children(body, "pin"):
                at = sx.child(pin, "at")
                ang, comp = float(at[3]) if len(at) > 3 else 0.0, float(sx.value(pin, "length", "0") or 0)
                num = sx.child(pin, "number")
                nm = sx.child(pin, "name")
                pname = nm[1] if nm else ""
                for numero in _numeros(num[1] if num else ""):
                    pins.append(
                        _LibPin(
                            number=numero,
                            name="" if pname == "~" else pname,
                            x=float(at[1]),
                            y=float(at[2]),
                            unit=unit,
                            style=style,
                            etype=pin[1] if len(pin) > 1 and isinstance(pin[1], str) else "",
                            hidden=sx.has_flag(pin, "hide"),
                        )
                    )
                    lados.append((pins[-1], ang, (float(at[1]) + comp * math.cos(math.radians(ang)), float(at[2]) + comp * math.sin(math.radians(ang)))))
            if any(not p.name for p, *_ in lados):
                _desenho(lados, [(t[1].upper(), float(a[1]), float(a[2])) for t in sx.children(body, "text")
                                 if (a := sx.child(t, "at")) and re.fullmatch(r"[A-Za-z0-9+\-]{1,3}", t[1])])
        props = sx.properties(sym)
        out[name] = _LibSymbol(name=name, pins=pins, is_power=sx.has_flag(sym, "power"), so_da_folha=sx.value(sym, "power") == "local",
                               descricao=props.get("Description") or props.get("ki_description", ""), palavras=props.get("ki_keywords", ""))
    return out


def _transform(px: float, py: float, sx_: float, sy_: float, angle: float, mirror: str | None):
    """Posição absoluta de um pino.

    As coordenadas da biblioteca têm Y para cima; o esquemático tem Y para baixo.
    Roda no sentido anti-horário visual e depois espelha (confirmado com o kicad-cli).
    """
    x, y = px, -py
    a = math.radians(angle)
    c, s = round(math.cos(a)), round(math.sin(a))
    rx = x * c + y * s
    ry = -x * s + y * c
    if mirror == "x":
        ry = -ry
    elif mirror == "y":
        rx = -rx
    return sx_ + rx, sy_ + ry


class _UnionFind:
    def __init__(self):
        self.parent: dict = {}

    def find(self, a):
        self.parent.setdefault(a, a)
        while self.parent[a] != a:
            self.parent[a] = self.parent[self.parent[a]]
            a = self.parent[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


class _Fios:
    """Os fios (ou os barramentos) de uma folha, para encontrar os que passam por um ponto."""

    def __init__(self, nos: list):
        self.segmentos: list[tuple[tuple[int, int], tuple[int, int]]] = []
        for w in nos:
            xy = [_pt(float(p[1]), float(p[2])) for p in sx.children(sx.child(w, "pts"), "xy")]
            self.segmentos += zip(xy, xy[1:])
        self._deitados: dict[int, list] = {}
        self._em_pe: dict[int, list] = {}
        self._outros: list = []
        for a, b in self.segmentos:
            if a[1] == b[1]:
                self._deitados.setdefault(a[1], []).append((min(a[0], b[0]), max(a[0], b[0]), a))
            elif a[0] == b[0]:
                self._em_pe.setdefault(a[0], []).append((min(a[1], b[1]), max(a[1], b[1]), a))
            else:
                self._outros.append((a, b))

    def em(self, p: tuple[int, int]) -> list[tuple[int, int]]:
        """Uma ponta de cada fio que passa por `p`."""
        x, y = p
        out = [a for i, f, a in self._deitados.get(y, ()) if i <= x <= f] + [a for i, f, a in self._em_pe.get(x, ()) if i <= y <= f]
        for a, b in self._outros:
            dentro = min(a[0], b[0]) <= x <= max(a[0], b[0]) and min(a[1], b[1]) <= y <= max(a[1], b[1])
            if dentro and (b[0] - a[0]) * (y - a[1]) == (b[1] - a[1]) * (x - a[0]):
                out.append(a)
        return out


@dataclass
class _Folha:
    """Uma folha como aparece no projeto. O mesmo ficheiro pode servir a várias (dois canais iguais)."""

    arvore: list
    caminho: tuple[str, ...]  # uuid da raiz e de cada folha até esta
    prefixo: str  # o que o KiCad põe antes das etiquetas da folha: "/" na raiz, "/Alimentação/" numa folha com esse nome
    dnp: bool = False
    fora_da_placa: bool = False
    filhas: list[tuple[list, int]] = field(default_factory=list)  # (nó `sheet`, índice da folha)


def _abrir_folhas(path: Path) -> list[_Folha]:
    """A folha raiz e todas as que estão dentro dela."""
    lidas: dict[Path, list] = {}
    out: list[_Folha] = []

    def abrir(p: Path, caminho: tuple[str, ...], prefixo: str, dnp: bool, fora: bool, acima: tuple[Path, ...]) -> int:
        chave = p.resolve()
        if chave not in lidas:
            lidas[chave] = sx.ler(p)
            if sx.head(lidas[chave]) != "kicad_sch":
                raise KicadError(f"{p.name}: não parece um esquemático KiCad 6+ (falta '(kicad_sch')")
        arvore = lidas[chave]
        f = _Folha(arvore, caminho or (sx.value(arvore, "uuid", "") or "",), prefixo, dnp, fora)
        out.append(f)
        este = len(out) - 1
        for s in sx.children(arvore, "sheet"):
            props = sx.properties(s)
            nome = props.get("Sheetname", props.get("Sheet name", ""))
            ficheiro = props.get("Sheetfile", props.get("Sheet file", "")).replace("\\", "/")
            alvo = Path(os.path.normpath(p.parent / ficheiro))
            if not ficheiro or not alvo.is_file():
                raise KicadError(f"falta o ficheiro da folha «{nome}» do esquemático: {alvo}")
            if alvo.resolve() in (*acima, chave):
                raise KicadError(f"a folha «{nome}» ({alvo.name}) está dentro dela própria")
            f.filhas.append((s, abrir(alvo, (*f.caminho, sx.value(s, "uuid", "") or ""), f"{prefixo}{_esc(nome)}/",
                                      dnp or sx.value(s, "dnp") == "yes", fora or sx.value(s, "on_board") == "no", (*acima, chave))))
        return este

    abrir(path, (), "/", False, False, ())
    return out


def parse_schematic_file(path: Path) -> Netlist:
    return _parse_schematic(_abrir_folhas(path), source=str(path))


# De onde vem o nome de uma net, do mais fraco para o mais forte. O KiCad põe a etiqueta global à frente do
# símbolo de alimentação; aqui é ao contrário: é o símbolo (GND, +5V) que diz o que é massa e que tensão tem a net.
_ESCONDIDO, _PINO_DA_FOLHA, _HIERARQUICA, _LOCAL, _GLOBAL, _ALIMENTACAO = range(6)
_ETIQUETAS = {"label": _LOCAL, "hierarchical_label": _HIERARQUICA, "global_label": _GLOBAL}


def _parse_schematic(folhas: list[_Folha], source: str) -> Netlist:
    uf = _UnionFind()
    # Nós: ("p", folha, ponto), ("l", folha, texto) as etiquetas de uma folha, ("h", folha, texto) as que saem dela
    # para o pino da folha de cima e ("g", texto) o que é global. Numa folha, o mesmo texto é a mesma net.
    names: dict[tuple, list[tuple[int, int, str]]] = {}  # nó -> [(prioridade, profundidade, nome)]
    nl = Netlist(source=source)
    pin_nodes: list[tuple[str, str, tuple, str, str]] = []  # (ref, número, nó, nome da net sem etiquetas, "U3A")
    da_v6 = _instancias_v6(folhas[0].arvore)
    postas: dict[tuple[str, int], int] = {}  # (referência, unidade) -> folha, para encontrar repetidas
    repetidas: dict[str, None] = {}

    for i, f in enumerate(folhas):
        root, fundo = f.arvore, len(f.caminho)
        libs = _parse_lib_symbols(root)
        fios = _Fios(sx.children(root, "wire"))
        barramentos = _Barramentos(root, folhas, i)
        pontos: set[tuple[int, int]] = set()
        for a, b in fios.segmentos:
            uf.union(("p", i, a), ("p", i, b))
            pontos |= {a, b}
        for j in sx.children(root, "junction"):
            at = sx.child(j, "at")
            pontos.add(_pt(float(at[1]), float(at[2])))

        for kind, prio in _ETIQUETAS.items():
            for lab in sx.children(root, kind):
                at = sx.child(lab, "at")
                p = _pt(float(at[1]), float(at[2]))
                if barramentos.etiqueta(p, kind, lab[1]):
                    continue
                pontos.add(p)
                uf.union(("p", i, p), ("l", i, lab[1]))
                if kind != "label":
                    uf.union(("l", i, lab[1]), ("g", lab[1]) if kind == "global_label" else ("h", i, lab[1]))
                # Como o KiCad: as etiquetas da folha levam o caminho dela ("/", "/Alimentação/").
                nome = _esc(lab[1]) if kind == "global_label" else f"{f.prefixo}{_esc(lab[1])}"
                names.setdefault(("l", i, lab[1]), []).append((prio, fundo, nome))

        for folha, filha in f.filhas:
            for pino in sx.children(folha, "pin"):
                at = sx.child(pino, "at")
                p = _pt(float(at[1]), float(at[2]))
                if barramentos.pino_da_folha(p, pino[1], filha):
                    continue
                pontos.add(p)
                uf.union(("p", i, p), ("h", filha, pino[1]))
                names.setdefault(("p", i, p), []).append((_PINO_DA_FOLHA, fundo, f"{f.prefixo}{_esc(pino[1])}"))
        for a, b in barramentos.ligacoes():
            uf.union(a, b)

        for inst in sx.children(root, "symbol"):
            lib_id = sx.value(inst, "lib_id", "")
            # Um símbolo que já não é igual ao da biblioteca guarda-se no esquemático com outro nome (`lib_name`).
            lib = libs.get(sx.value(inst, "lib_name", "") or lib_id) or libs.get(lib_id)
            if lib is None:
                continue
            at = sx.child(inst, "at")
            sx0, sy0 = float(at[1]), float(at[2])
            angle = float(at[3]) if len(at) > 3 else 0.0
            mir = sx.value(inst, "mirror")
            style = int(sx.value(inst, "convert", None) or sx.value(inst, "body_style", "1") or 1)
            props = sx.properties(inst)
            ref, unit = _instancia(inst, f.caminho, da_v6)
            ref = ref or props.get("Reference", "?")
            unit = unit or int(sx.value(inst, "unit", "1") or 1)
            value = props.get("Value", "")

            if lib.is_power:
                for lp in lib.pins:
                    x, y = _transform(lp.x, lp.y, sx0, sy0, angle, mir)
                    p = _pt(x, y)
                    pontos.add(p)
                    uf.find(("p", i, p))
                    # Só símbolos com pino power_in criam uma net global (o PWR_FLAG não).
                    if lp.etype == "power_in":
                        uf.union(("p", i, p), ("l", i, value))
                        if not lib.so_da_folha:
                            uf.union(("l", i, value), ("g", value))
                        nome = f"{f.prefixo}{_esc(value)}" if lib.so_da_folha else _esc(value)
                        nl.alimentacoes.add(nome)
                        names.setdefault(("l", i, value), []).append((_ALIMENTACAO, fundo, nome))
                continue

            if (ref, unit) in postas:  # duas peças com a mesma referência (ou por numerar, "R?") não são uma só
                repetidas[ref] = None
                n = 2
                while (f"{ref}_{n}", unit) in postas:
                    n += 1
                ref = f"{ref}_{n}"
            postas[(ref, unit)] = i
            comp = nl.components.get(ref)
            if comp is None:
                comp = Component(
                    ref=ref,
                    value=value,
                    lib_id=lib_id,
                    footprint=props.get("Footprint", ""),
                    fields={k: v for k, v in props.items() if k not in ("Reference", "Value", "Footprint")},
                    descricao=props.get("Description") or lib.descricao,
                    palavras=lib.palavras,
                )
                if f.dnp or sx.value(inst, "dnp") == "yes":
                    comp.fields["dnp"] = "yes"  # não montado: fica na netlist, como no KiCad
                if f.fora_da_placa or sx.value(inst, "on_board") == "no":
                    comp.fields["exclude_from_board"] = "yes"
                nl.components[ref] = comp
            da_unidade = [lp for lp in lib.pins if lp.unit in (0, unit) and lp.style in (0, style)]
            for lp in da_unidade:
                x, y = _transform(lp.x, lp.y, sx0, sy0, angle, mir)
                p = _pt(x, y)
                pontos.add(p)
                comp.pins[lp.number] = Pin(number=lp.number, name=lp.name, tipo=lp.etype, unidade=lp.unit, desenho=lp.desenho)
                node = ("p", i, p)
                if lp.hidden and lp.etype == "power_in" and lp.name:
                    # Pinos de alimentação escondidos ligam-se à net com o nome do pino.
                    uf.union(node, ("l", i, lp.name))
                    uf.union(("l", i, lp.name), ("g", lp.name))
                    names.setdefault(("l", i, lp.name), []).append((_ESCONDIDO, fundo, lp.name))
                quem = f"{ref}{_letra(unit)}" if lib.unidades > 1 else ref
                pin_nodes.append((ref, lp.number, node, _nome_do_pino(ref, quem, lp, da_unidade), quem))

        # Uma ponta de fio, pino, etiqueta ou junção a meio de um fio liga-se a esse fio.
        for p in pontos:
            for a in fios.em(p):
                uf.union(("p", i, p), ("p", i, a))

    # Nome de cada net, como o KiCad: a etiqueta mais forte; entre iguais, a da folha mais acima e a
    # primeira por ordem alfabética.
    best: dict = {}
    for node, cands in names.items():
        r = uf.find(node)
        for prio, fundo, nm in cands:
            chave = (-prio, fundo, nm)
            if r not in best or chave < best[r]:
                best[r] = chave

    groups: dict = {}
    for ref, num, node, nome, quem in pin_nodes:
        groups.setdefault(uf.find(node), []).append((ref, num, nome, quem))
    for r, members in groups.items():
        if r in best:
            net = best[r][2]
        elif len(members) == 1:
            ref, num, _, quem = members[0]
            pname = _esc(nl.components[ref].pins[num].name)
            net = f"unconnected-({quem}-{pname}-Pad{num})" if pname and pname != num else f"unconnected-({ref}-Pad{num})"
        else:  # sem etiqueta: o nome de um dos pinos, de preferência um com nome
            net = min((m[2] for m in members), key=lambda n: ("-Pad" in n, n))
        for ref, num, *_ in members:
            nl.components[ref].pins[num].net = net
    if repetidas:
        lista = ", ".join(sorted(repetidas, key=_natural)[:8])
        nl.avisos.append(f"Há peças diferentes com a mesma referência no esquemático ({lista}{'...' if len(repetidas) > 8 else ''}): "
                         "numera-as no KiCad (Tools, Annotate Schematic). Aqui a segunda fica com «_2» no nome.")
    return nl


def _nome_do_pino(ref: str, quem: str, pino: _LibPin, da_unidade: list[_LibPin]) -> str:
    """O nome que o KiCad 7+ dá a uma net sem etiquetas, tirado deste pino: Net-(U1-FB), Net-(R1-Pad2)."""
    if not pino.name or pino.name == pino.number:
        return f"Net-({ref}-Pad{pino.number})"
    ha_outro = any(q.name == pino.name and q.number != pino.number for q in da_unidade)
    return f"Net-({quem}-{_esc(pino.name)}{f'-Pad{pino.number}' if ha_outro else ''})"


def _letra(unidade: int) -> str:
    """A letra de uma unidade: 1 -> A, 26 -> Z, 27 -> AA."""
    out = ""
    while unidade > 0:
        unidade, r = divmod(unidade - 1, 26)
        out = chr(ord("A") + r) + out
    return out


def _instancias_v6(raiz) -> dict[str, tuple[str, int]]:
    """No KiCad 6 as referências estão todas na folha raiz: '/<uuid da folha>/<uuid do símbolo>' -> (R1, unidade)."""
    out = {}
    for p in sx.children(sx.child(raiz, "symbol_instances"), "path"):
        out[p[1]] = (sx.value(p, "reference", "") or "", int(sx.value(p, "unit", "1") or 1))
    return out


def _instancia(inst, caminho: tuple[str, ...], da_v6: dict[str, tuple[str, int]]) -> tuple[str | None, int | None]:
    """Referência e unidade de um símbolo nesta folha (o mesmo ficheiro em duas folhas tem uma de cada)."""
    if da_v6 and (achada := da_v6.get("/" + "/".join((*caminho[1:], sx.value(inst, "uuid", "") or "")))):
        return achada
    caminhos = [p for proj in sx.children(sx.child(inst, "instances"), "project") for p in sx.children(proj, "path")]
    # Num projeto copiado a raiz pode ter outro uuid: aí conta o resto do caminho.
    serve = ([p for p in caminhos if p[1] == "/" + "/".join(caminho)] or [p for p in caminhos if p[1].split("/")[2:] == list(caminho[1:])]
             or caminhos)
    for p in serve:
        if ref := sx.value(p, "reference"):
            return ref, int(sx.value(p, "unit", "0") or 0) or None
    return None, None


# --- barramentos -----------------------------------------------------------------


def _membros(nome: str, grupos: dict[str, list[str]]) -> list[str] | None:
    """As nets de um barramento: 'D[0..3]' -> D0 a D3, 'USB{DP DM}' -> USB.DP e USB.DM; None se não é um."""
    m = re.fullmatch(r"([^\[\]{}\s]*)\[(\d+)\.\.(\d+)\]([^\[\]{}\s]*)", nome)
    if m:
        a, b = sorted((int(m[2]), int(m[3])))
        return [f"{m[1]}{n}{m[4]}" for n in range(a, b + 1)]
    m = re.fullmatch(r"([^{}]*)\{(.*)\}", nome)
    if not m:
        return None
    out = []
    for parte in m[2].split():
        for x in grupos.get(parte, [parte]):
            out += [f"{m[1]}.{y}" if m[1] else y for y in (_membros(x, {}) or [x])]
    return out


class _Barramentos:
    """Os barramentos de uma folha. Dentro dela, quem liga as nets são as etiquetas dos fios; o barramento conta
    para levar as nets de uma folha para outra, pelos pinos das folhas."""

    def __init__(self, root, folhas: list[_Folha], i: int):
        self.i = i
        self.fios = _Fios(sx.children(root, "bus"))
        self.grupos = {a[1]: sx.child(a, "members")[1:] for f in folhas for a in sx.children(f.arvore, "bus_alias") if sx.child(a, "members")}
        self.uf = _UnionFind()
        for a, b in self.fios.segmentos:
            self.uf.union(a, b)
        self.pontas: list[tuple[tuple[int, int], str, int, list[str]]] = []  # (ponto, que etiqueta é, folha, nets)

    def _por(self, p, kind: str, folha: int, nome: str) -> bool:
        nets = _membros(nome, self.grupos)
        if nets is None:
            return False
        self.pontas.append((p, kind, folha, nets))
        return True

    def etiqueta(self, p, kind: str, nome: str) -> bool:
        return self._por(p, kind, self.i, nome)

    def pino_da_folha(self, p, nome: str, filha: int) -> bool:
        return self._por(p, "sheet", filha, nome)

    def ligacoes(self) -> list[tuple[tuple, tuple]]:
        for p in {p for p, *_ in self.pontas} | {x for s in self.fios.segmentos for x in s}:
            for a in self.fios.em(p):
                self.uf.union(p, a)
        juntas: dict = {}
        for p, kind, folha, nets in self.pontas:
            juntas.setdefault(self.uf.find(p), []).append((kind, folha, nets))
        out = []
        for lista in juntas.values():
            # Os nomes na folha são os da etiqueta do barramento ou, sem ela, os do pino da folha de baixo.
            aqui = next((n for k, _, n in lista if k != "sheet"), lista[0][2])
            for kind, folha, nets in lista:
                for x, y in zip(aqui, nets):
                    if kind != "sheet":
                        out.append((("l", self.i, x), ("l", self.i, y)))
                    if kind != "label":
                        out.append((("l", self.i, x), ("g", y) if kind == "global_label" else ("h", folha, y)))
        return out


def _esc(name: str) -> str:
    """O KiCad escapa '/' nos nomes das nets ('/' separa as folhas)."""
    return name.replace("/", "{slash}")


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]
