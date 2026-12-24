"""Importação de projetos KiCad (6 a 9) para o modelo interno.

Dois caminhos:

1. Se o `kicad-cli` estiver instalado, exporta a netlist oficial do KiCad e lê-a.
   É o caminho mais fiável (folhas hierárquicas, todas as regras do KiCad).
2. Sem KiCad instalado, um leitor próprio do `.kicad_sch` calcula a
   conectividade a partir de fios, etiquetas, junções e símbolos de
   alimentação. Cobre esquemáticos de uma folha, que é o caso da fase 0.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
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
        return export_with_kicad_cli(p, cli)
    return parse_schematic_file(p)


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

    libpart_pins: dict[tuple[str, str], dict[str, str]] = {}
    libparts = sx.child(root, "libparts")
    for lp in sx.children(libparts, "libpart") if libparts else []:
        key = (sx.value(lp, "lib", ""), sx.value(lp, "part", ""))
        pins = {}
        pins_node = sx.child(lp, "pins")
        for pin in sx.children(pins_node, "pin") if pins_node else []:
            name = sx.value(pin, "name", "") or ""
            pins[sx.value(pin, "num", "")] = "" if name == "~" else name
        libpart_pins[key] = pins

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
        )
        fields = sx.child(c, "fields")
        for f in sx.children(fields, "field") if fields else []:
            n = sx.value(f, "name")
            if n and len(f) >= 3 and isinstance(f[-1], str):
                comp.fields[n] = f[-1]
        # Os atributos do símbolo vêm como propriedades sem valor: (property (name "dnp")).
        atributos = {sx.value(p, "name") for p in sx.children(c, "property")}
        for nome in ("dnp", "exclude_from_board"):
            if nome in atributos:
                comp.fields[nome] = "yes"
        for num, name in libpart_pins.get((lib, part), {}).items():
            comp.pins[num] = Pin(number=num, name=name)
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
# Leitor próprio de .kicad_sch (uma folha)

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


@dataclass
class _LibSymbol:
    name: str
    pins: list[_LibPin]
    is_power: bool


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
            for pin in sx.children(body, "pin"):
                at = sx.child(pin, "at")
                num = sx.child(pin, "number")
                nm = sx.child(pin, "name")
                pname = nm[1] if nm else ""
                pins.append(
                    _LibPin(
                        number=num[1] if num else "",
                        name="" if pname == "~" else pname,
                        x=float(at[1]),
                        y=float(at[2]),
                        unit=unit,
                        style=style,
                        etype=pin[1] if len(pin) > 1 and isinstance(pin[1], str) else "",
                        hidden=sx.has_flag(pin, "hide"),
                    )
                )
        out[name] = _LibSymbol(name=name, pins=pins, is_power=sx.has_flag(sym, "power"))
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


def _on_segment(p, a, b) -> bool:
    (px, py), (ax, ay), (bx, by) = p, a, b
    if (bx - ax) * (py - ay) - (by - ay) * (px - ax) != 0:
        return False
    return min(ax, bx) <= px <= max(ax, bx) and min(ay, by) <= py <= max(ay, by)


def parse_schematic_file(path: Path) -> Netlist:
    root = sx.ler(path)
    if sx.head(root) != "kicad_sch":
        raise KicadError("não parece um esquemático KiCad 6+ (falta '(kicad_sch')")
    if sx.children(root, "sheet"):
        raise KicadError(
            "esquemático hierárquico: o leitor próprio só lê uma folha. "
            "Instala o KiCad (kicad-cli) para importar projetos com várias folhas."
        )
    return _parse_schematic(root, source=str(path))


def _parse_schematic(root, source: str) -> Netlist:
    libs = _parse_lib_symbols(root)
    uf = _UnionFind()
    # Pontos que interessam: pinos, etiquetas, junções, pontas de fios.
    names: dict[tuple, list[tuple[int, str]]] = {}  # nó -> [(prioridade, nome)]
    wires: list[tuple[tuple[int, int], tuple[int, int]]] = []
    attach_points: list[tuple[int, int]] = []

    for w in sx.children(root, "wire"):
        pts = sx.child(w, "pts")
        xy = sx.children(pts, "xy")
        for i in range(len(xy) - 1):
            a = _pt(float(xy[i][1]), float(xy[i][2]))
            b = _pt(float(xy[i + 1][1]), float(xy[i + 1][2]))
            wires.append((a, b))
            uf.union(("p", a), ("p", b))
            attach_points += [a, b]

    for j in sx.children(root, "junction"):
        at = sx.child(j, "at")
        attach_points.append(_pt(float(at[1]), float(at[2])))

    label_prio = {"global_label": 3, "hierarchical_label": 2, "label": 1}
    for kind, prio in label_prio.items():
        for lab in sx.children(root, kind):
            at = sx.child(lab, "at")
            p = _pt(float(at[1]), float(at[2]))
            attach_points.append(p)
            # Etiquetas com o mesmo nome ligam-se entre si (uma folha: todas).
            uf.union(("p", p), ("label", lab[1]))
            # Como o KiCad: etiquetas locais levam o caminho da folha ("/").
            shown = _esc(lab[1]) if kind == "global_label" else f"/{_esc(lab[1])}"
            names.setdefault(("label", lab[1]), []).append((prio, shown))

    nl = Netlist(source=source)
    pin_nodes: list[tuple[str, str, tuple]] = []  # (ref, número, nó)

    for inst in sx.children(root, "symbol"):
        lib_id = sx.value(inst, "lib_id", "")
        lib = libs.get(lib_id)
        if lib is None:
            continue
        at = sx.child(inst, "at")
        sx0, sy0 = float(at[1]), float(at[2])
        angle = float(at[3]) if len(at) > 3 else 0.0
        mir = sx.value(inst, "mirror")
        unit = int(sx.value(inst, "unit", "1") or 1)
        style = int(sx.value(inst, "convert", None) or sx.value(inst, "body_style", "1") or 1)
        props = sx.properties(inst)
        ref = _instance_reference(inst) or props.get("Reference", "?")
        value = props.get("Value", "")
        dnp = sx.value(inst, "dnp") == "yes"

        if lib.is_power:
            for lp in lib.pins:
                x, y = _transform(lp.x, lp.y, sx0, sy0, angle, mir)
                p = _pt(x, y)
                attach_points.append(p)
                uf.find(("p", p))
                # Só símbolos com pino power_in criam uma net global (o PWR_FLAG não).
                if lp.etype == "power_in":
                    uf.union(("p", p), ("label", value))
                    names.setdefault(("label", value), []).append((4, _esc(value)))
            continue

        comp = nl.components.get(ref)
        if comp is None:
            comp = Component(
                ref=ref,
                value=value,
                lib_id=lib_id,
                footprint=props.get("Footprint", ""),
                fields={k: v for k, v in props.items() if k not in ("Reference", "Value", "Footprint")},
            )
            if dnp:
                comp.fields["dnp"] = "yes"  # não montado: fica na netlist, como no KiCad
            if sx.value(inst, "on_board") == "no":
                comp.fields["exclude_from_board"] = "yes"
            nl.components[ref] = comp
        for lp in lib.pins:
            if lp.unit not in (0, unit) or lp.style not in (0, style):
                continue
            x, y = _transform(lp.x, lp.y, sx0, sy0, angle, mir)
            p = _pt(x, y)
            attach_points.append(p)
            comp.pins[lp.number] = Pin(number=lp.number, name=lp.name)
            node = ("p", p)
            if lp.hidden and lp.etype == "power_in" and lp.name:
                # Pinos de alimentação escondidos ligam-se à net com o nome do pino.
                uf.union(node, ("label", lp.name))
                names.setdefault(("label", lp.name), []).append((0, lp.name))
            pin_nodes.append((ref, lp.number, node))

    # Uma ponta de fio, pino, etiqueta ou junção a meio de um fio liga-se a esse fio.
    for p in set(attach_points):
        for a, b in wires:
            if p != a and p != b and _on_segment(p, a, b):
                uf.union(("p", p), ("p", a))

    # Nome de cada net: a etiqueta de maior prioridade; senão Net-(REF-PadN).
    best: dict = {}
    for node, cands in names.items():
        r = uf.find(node)
        for prio, nm in cands:
            if r not in best or (prio, nm) > best[r]:
                best[r] = (prio, nm)

    groups: dict = {}
    for ref, num, node in pin_nodes:
        groups.setdefault(uf.find(node), []).append((ref, num))
    for r, members in groups.items():
        if r in best:
            net = best[r][1]
        else:
            ref, num = min(members, key=lambda m: (_natural(m[0]), _natural(m[1])))
            pname = _esc(nl.components[ref].pins[num].name)
            tag = pname if pname else f"Pad{num}"  # como o KiCad 7+
            if len(members) == 1:
                net = f"unconnected-({ref}-{tag}-Pad{num})" if pname else f"unconnected-({ref}-Pad{num})"
            else:
                net = f"Net-({ref}-{tag})"
        for ref, num in members:
            nl.components[ref].pins[num].net = net
    return nl


def _instance_reference(inst) -> str | None:
    inst_node = sx.child(inst, "instances")
    if not inst_node:
        return None
    for proj in sx.children(inst_node, "project"):
        for path in sx.children(proj, "path"):
            ref = sx.value(path, "reference")
            if ref:
                return ref
    return None


def _esc(name: str) -> str:
    """O KiCad escapa '/' nos nomes das nets ('/' separa as folhas)."""
    return name.replace("/", "{slash}")


def _natural(s: str):
    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]
