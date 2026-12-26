"""Modelo interno único da placa: componentes, pinos e nets.

Todos os importadores (KiCad hoje; Altium, Eagle, EasyEDA mais tarde)
convertem para isto. A simulação nunca lê formatos nativos.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Pin:
    number: str
    name: str = ""
    net: str | None = None
    tipo: str = ""  # o tipo elétrico no símbolo do KiCad: "input", "output", "open_collector", "power_in", "passive"...
    unidade: int = 0  # a unidade do símbolo a que pertence (a porta de um 74HC08); 0 é comum a todas, ou não se sabe
    # Num pino sem nome: a letra escrita ao lado dele no desenho do símbolo ("G", "S", "D") ou, sem ela, o lado
    # de onde sai ("<", ">", "^", "v"). Só serve para reconhecer a peça (`simbolo.py`), não dá nome a nets.
    desenho: str = ""


@dataclass
class Component:
    ref: str
    value: str = ""
    lib_id: str = ""
    footprint: str = ""
    fields: dict[str, str] = field(default_factory=dict)
    pins: dict[str, Pin] = field(default_factory=dict)  # por número de pino
    descricao: str = ""  # a descrição do símbolo ("40V Vds, 0.13A Id, N-Channel MOSFET, SOT-23")
    palavras: str = ""  # as palavras-chave do símbolo

    def pin_by_name(self, name: str) -> Pin | None:
        for p in self.pins.values():
            if p.name == name:
                return p
        return None

    def nets(self) -> set[str]:
        return {p.net for p in self.pins.values() if p.net}


@dataclass
class Netlist:
    components: dict[str, Component] = field(default_factory=dict)
    source: str = ""
    avisos: list[str] = field(default_factory=list)  # o que há a dizer sobre o esquemático (peças por numerar...)
    alimentacoes: set[str] = field(default_factory=set)  # os símbolos de alimentação do esquemático (GND, +5V)

    @property
    def nets(self) -> dict[str, list[tuple[str, str]]]:
        """net -> [(ref, número do pino), ...]"""
        out: dict[str, list[tuple[str, str]]] = {}
        for comp in self.components.values():
            for p in comp.pins.values():
                if p.net:
                    out.setdefault(p.net, []).append((comp.ref, p.number))
        for v in out.values():
            v.sort()
        return dict(sorted(out.items()))

    def members(self, net: str) -> list[tuple[Component, Pin]]:
        res = []
        for comp in self.components.values():
            for p in comp.pins.values():
                if p.net == net:
                    res.append((comp, p))
        return res

    def to_dict(self) -> dict:
        return {
            "fonte": self.source,
            "componentes": [
                {
                    "ref": c.ref,
                    "valor": c.value,
                    "lib_id": c.lib_id,
                    "footprint": c.footprint,
                    "pinos": {n: {"nome": p.name, "net": p.net} for n, p in sorted(c.pins.items())},
                }
                for c in sorted(self.components.values(), key=lambda c: _ref_key(c.ref))
            ],
            "nets": {k: [f"{r}.{n}" for r, n in v] for k, v in self.nets.items()},
        }


def _ref_key(ref: str):
    import re

    m = re.match(r"([A-Za-z_#]*)(\d*)", ref)
    prefix, num = (m.group(1), m.group(2)) if m else (ref, "")
    return (prefix, int(num) if num else 0, ref)
