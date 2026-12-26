"""O que a resistência do cobre faz à placa: quedas de tensão nas pistas e o aquecimento delas.

O `pistas.py` dá a resistência entre os pads de cada net; a solução DC (`dc.py`) e a energia dão a
corrente de cada peça. Aqui juntam-se: a corrente que entra e sai por cada pad, a tensão a que cada
pad fica e a corrente de cada pista e via, com a placa em repouso, com as saídas do MCU a 0 e a 1, com
tudo o que gasta ligado e com os botões fechados. Serve para três coisas:

- a maior corrente de cada net (`Quedas.i_max`), que diz à netlist SPICE que pads têm de ser nós
  diferentes (`netlist_spice.gerar`);
- avisar quando uma peça recebe bastante menos tensão do que a fonte dá (`QUEDA_AVISO`);
- avisar quando uma pista ou via é fina para a corrente que leva (`AQUECE_AVISO_C`).

O aquecimento é o da IPC-2221: I = k·ΔT^0,44·A^0,725, com I em A, ΔT em °C, a secção A em mil² e
k = 0,048 nas camadas de fora ou 0,024 nas de dentro (https://resources.altium.com/p/ipc-2221-calculator-pcb-trace-current-and-heating).
É uma fórmula pessimista: a pista sozinha, sem planos por perto. Uma via conta como camada de dentro.

A solução DC não vê estas quedas: são a primeira correção a ela, boa enquanto forem pequenas ao pé das
tensões da placa. No ngspice as resistências estão no circuito e contam por inteiro. Os planos não se
verificam pela IPC-2221 (a corrente espalha-se).

Não chama a IA nem o QEMU.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from .biblioteca import _natural
from .board import Ambiente, Aviso
from .eletrico import BJT, R_CARGA_EXT, SAIDAS, Diode, Mosfet, Resistor, _Ctx, net_da_saida
from .energia import I_MODULO
from .nomes import e_massa
from .pistas import RedeNet, Troco
from .projeto_sim import ENTRADAS

QUEDA_AVISO = 0.03  # fração da tensão do rail que se pode perder no cobre sem aviso
AQUECE_AVISO_C, AQUECE_ERRO_C = 20.0, 100.0  # °C acima da placa (a 100 °C uma FR-4 comum está perto do Tg)
I_CONTA_A = 1e-4  # uma peça que tira menos do que isto não conta para a queda
K_FORA, K_DENTRO, B_IPC, C_IPC = 0.048, 0.024, 0.44, 0.725  # IPC-2221
MIL2_MM2 = 1550.0031  # mil² por mm²


def aquecimento(i_a: float, seccao_mm2: float, fora: bool) -> float:
    """°C a que uma pista fica acima da placa com esta corrente (IPC-2221)."""
    if i_a <= 0 or seccao_mm2 <= 0:
        return 0.0
    return (i_a / ((K_FORA if fora else K_DENTRO) * (seccao_mm2 * MIL2_MM2) ** C_IPC)) ** (1 / B_IPC)


@dataclass
class Queda:
    """O que uma peça perde no cobre, entre a fonte e ela."""

    ref: str
    net: str
    v: float  # V a menos entre os pinos de alimentação e de massa dela
    v_rail: float
    i_a: float  # a corrente que ela tira
    fonte: str  # quem alimenta a net ("J1", "U2")
    quando: str = ""


@dataclass
class Fio:
    """A pista ou via de uma net que mais aquece."""

    net: str
    i_a: float
    troco: Troco
    dt_c: float
    quando: str = ""


@dataclass
class Quedas:
    redes: dict[str, RedeNet]
    i_max: dict[str, float] = field(default_factory=dict)  # net -> a maior corrente que a atravessa (A)
    pecas: list[Queda] = field(default_factory=list)  # da maior queda para a menor
    fios: list[Fio] = field(default_factory=list)  # do que mais aquece para o que menos aquece, um por net

    def avisos(self) -> list[Aviso]:
        out = []
        por_net: dict[str, list[Queda]] = defaultdict(list)
        for q in self.pecas:
            if q.v > QUEDA_AVISO * q.v_rail:
                por_net[q.net].append(q)
        for net, qs in por_net.items():  # um aviso por net, com a peça que mais perde
            q, outras = qs[0], [x.ref for x in qs[1:]]
            out.append(Aviso("aviso", f"Queda nas pistas: o {q.ref} recebe menos {_v(q.v)} do que o {q.fonte} dá na {net.lstrip('/')} "
                             f"({_n(100 * q.v / q.v_rail, 0)} % dos {_v(q.v_rail)}), por causa da resistência do cobre{q.quando}"
                             f"{' (também ' + _lista(outras) + ')' if outras else ''}. "
                             "Alarga ou encurta a pista (e o caminho da massa), ou usa um plano.", [x.ref for x in qs], "cobre"))
        for f in self.fios:
            if f.dt_c <= AQUECE_AVISO_C:
                continue
            t = f.troco
            oque = (f"uma via com furo de {_n(t.largura, 2)} mm" if t.tipo == "via" else f"uma pista de {_n(t.largura, 2)} mm em {t.camada}")
            erro = f.dt_c > AQUECE_ERRO_C
            out.append(Aviso("erro" if erro else "aviso", f"Cobre fino: a net {f.net.lstrip('/')} leva {_i(f.i_a)} por {oque}{f.quando}; "
                             f"aquece {'mais de 100' if erro else 'cerca de ' + _n(f.dt_c, 0)} °C acima da placa (IPC-2221).", [], "cobre",
                             pontos=[[round((t.p[0] + t.p[2]) / 2, 3), round((t.p[1] + t.p[3]) / 2, 3)]],
                             linhas=[[round(x, 3) for x in t.p]] if t.tipo == "pista" else []))
        return out

    def resumo(self) -> str:
        """Uma linha para o `pcbsim validar`."""
        partes = []
        if self.pecas and self.pecas[0].v >= 1e-4:
            q = self.pecas[0]
            partes.append(f"queda de até {_v(q.v)} na alimentação ({q.ref}, {q.net.lstrip('/')}, {_i(q.i_a)})")
        if self.fios:
            f = self.fios[0]
            quanto = "menos de 1 °C" if f.dt_c < 1 else f"cerca de {_n(f.dt_c, 0)} °C"
            partes.append(f"a {'via' if f.troco.tipo == 'via' else 'pista'} que mais aquece, {quanto} ({f.net.lstrip('/')}, {_i(f.i_a)})")
        texto = "; ".join(partes)
        return texto[:1].upper() + texto[1:]


def _lista(refs: list[str], n: int = 4) -> str:
    return ", ".join(refs[:n]) + (f" e mais {len(refs) - n}" if len(refs) > n else "")


def _n(x: float, casas: int) -> str:
    return f"{x:.{casas}f}".replace(".", ",")


def _v(v: float) -> str:
    return f"{_n(v * 1e3, 1 if v < 0.01 else 0)} mV" if v < 0.95 else f"{v:.3g} V".replace(".", ",")


def _i(i: float) -> str:
    return f"{_n(i, 2)} A" if i >= 1 else f"{_n(i * 1e3, 1 if i < 0.01 else 0)} mA"


class _Placa:
    """Os pads de cada peça em cada net e o papel de cada um, para saber por onde passa cada corrente."""

    def __init__(self, amb: Ambiente, redes: dict[str, RedeNet]):
        self.amb, self.dc, self.redes = amb, amb.dc, redes
        self.pads: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)  # (ref, net) -> pads
        self.papel: dict[tuple[str, str], set[str]] = defaultdict(set)
        for comp in self.dc.nl.components.values():
            for num, p in comp.pins.items():
                if p.net:
                    self.pads[comp.ref, p.net].append((comp.ref, num))
            r = amb.bib.identificar(comp)
            for u in [*r.unidades(), {x: r.pino(x) for x in r.peca.pinos} if not r.peca.unidades else {}] if r is not None else []:
                for nome, p in u.items():
                    if p is not None:
                        self.papel[comp.ref, p.number].add(nome)
        self.massas = {n for _, n in self.pads if e_massa(n)}
        self.pos = {p: xy for rede in redes.values() for p, xy in rede.pos.items()}
        en = amb.energia
        dist = {f.net: 0 for f in en.fontes}  # quantas peças há entre a fonte e cada rail: dá o sentido das passagens
        for _ in en.ligacoes:
            for lig in en.ligacoes:
                if lig.entrada in dist and dist[lig.entrada] + 1 < dist.get(lig.saida, 1 << 30):
                    dist[lig.saida] = dist[lig.entrada] + 1
        self.passa = {lig.chave: lig for lig in en.ligacoes if dist.get(lig.entrada, 1 << 30) < dist.get(lig.saida, 1 << 30)}

    def massa_de(self, ref: str) -> tuple[str, tuple[str, str]] | None:
        """(net, pad) de massa de uma peça."""
        return next(((n, self.pads[ref, n][0]) for n in sorted(self.massas) if self.pads.get((ref, n))), None)

    def retorno(self, conector: str) -> tuple[str, tuple[str, str]] | None:
        """(net, pad) de massa por onde volta a corrente do que se liga neste pino de um conector."""
        from .netlist_spice import pino_de_retorno

        p = pino_de_retorno(self.dc.nl, self.amb.bib, conector, self.pos)
        return (p[1].net, (p[0].ref, p[1].number)) if p is not None else None

    def correntes(self, sol, est, fechados: dict[str, bool], externas: dict[str, tuple[float, float, str]]) -> dict[str, np.ndarray]:
        """net -> a corrente que entra nela por cada pino da rede (A), nesta solução DC."""
        dc, redes = self.dc, self.redes
        c = _Ctx({}, {n: v or 0.0 for n, v in sol.nets.items()}, [])
        out = {net: np.zeros(len(rede.pinos)) for net, rede in redes.items()}

        def pad(net: str, p: tuple[str, str], a: float) -> None:
            if net in redes and p in redes[net].indice:
                out[net][redes[net].indice[p]] += a

        def tira(ref: str, net: str, a: float, *papeis: str) -> None:
            """A peça tira `a` desta net, pelos pads que têm um destes papéis (ou por todos os que lá tem)."""
            todos = self.pads.get((ref, net), [])
            alvo = [p for p in todos if self.papel[p] & set(papeis)] or todos
            for p in alvo:
                pad(net, p, -a / len(alvo))

        for ref, els in dc.elementos.items():
            for el in els:
                if isinstance(el, Resistor):
                    i = el.corrente(c)
                    tira(ref, el.a, i, "a", "bobina_a")
                    tira(ref, el.b, -i, "b", "bobina_b")
                elif isinstance(el, Diode):
                    i = el.corrente(c)
                    tira(ref, el.a, i, "anodo")
                    tira(ref, el.k, -i, "catodo")
                elif isinstance(el, BJT):
                    ic, ib = el.correntes(c)
                    if el.inj is not None:  # a luz do opto: entra pelo coletor
                        ic += el.inj[1] / el.beta * max(el.inj[0].corrente(c), 0.0)
                    tira(ref, el.c, ic, "c", "coletor")
                    tira(ref, el.b, ib, "b")
                    tira(ref, el.e, -(ic + ib), "e", "emissor")
                elif isinstance(el, Mosfet):
                    i = el.corrente(c)
                    tira(ref, el.d, i, "d")
                    tira(ref, el.s, -i, "s")
        for el in dc._fechados(fechados, sol.reles):  # botões, interruptores e contactos de relé
            i, ref = el.corrente(c), el.ref.split(":")[0]
            tira(ref, el.a, i, "com", "com2", "no", "nc", "no2", "nc2")
            tira(ref, el.b, -i, "com", "com2", "no", "nc", "no2", "nc2")
        for chave, i in (est.passagens if est is not None else {}).items():  # em série na alimentação
            if (lig := self.passa.get(chave)) is not None:
                tira(lig.ref, lig.entrada, i, *_PAPEIS_SERIE)
                tira(lig.ref, lig.saida, -i, *_PAPEIS_SERIE)
        for ref, d in (est.reguladores if est is not None else {}).items():
            lig, i = self.passa.get(ref), d["corrente_ma"] / 1e3
            i_ent = (d["vout"] * i + d["potencia_w"]) / d["vin"] + (lig.iq if lig is not None else 0.0) if d["vin"] > 0 else 0.0
            tira(ref, d["entrada"], i_ent, "entrada")
            tira(ref, d["saida"], -i, "saida")
            if (m := self.massa_de(ref)) is not None:
                pad(*m, i_ent - i)
        mcu, massa = sol.componentes.get(dc.mcu_ref, {}), self.massa_de(dc.mcu_ref) if dc.mcu_ref else None
        dos_pinos = {int(k[4:]): x["i_a"] for k, x in (mcu.get("gpios") or {}).items()}
        num_de = {g: num for num, g in self.amb.mcu.gpio_por_pino.items()} if self.amb.mcu is not None else {}
        for g, i in dos_pinos.items():
            pad(dc.gpio_net[g], (dc.mcu_ref, num_de[g]), i)
        i_mcu = mcu.get("i_a", 0.0) if dc.mcu_rail and (sol.nets.get(dc.mcu_rail) or 0.0) > 0 else 0.0
        if dc.mcu_rail:
            tira(dc.mcu_ref, dc.mcu_rail, i_mcu + sum(max(i, 0.0) for i in dos_pinos.values()))
        if massa is not None:
            pad(*massa, i_mcu + sum(max(-i, 0.0) for i in dos_pinos.values()))
        for p in self.amb.perifericos:  # os módulos I2C ligados a um conector
            ref = p.conector.split(".")[0]
            if p.tipo in I_MODULO and not p.detalhes.get("avaria"):
                rail = next((n for r, n in self.pads if r == ref and n not in self.massas and dc.rails.get(n, 0.0) > 0), None)
                if rail and (m := self.massa_de(ref)) is not None:
                    tira(ref, rail, I_MODULO[p.tipo])
                    pad(*m, I_MODULO[p.tipo])
        for net, (v, r, con) in externas.items():  # sinais e cargas nos conectores
            i = (v - (sol.nets.get(net) or 0.0)) / max(r, 1e-3)
            pad(net, tuple(con.split(".", 1)), i)
            if (m := self.retorno(con)) is not None:
                pad(*m, -i)
        for f in self.amb.energia.fontes:  # as fontes dão o que falta em cada rail delas
            if f.conector and f.net in out:
                i = -float(out[f.net].sum())
                pad(f.net, tuple(f.conector.split(".", 1)), i)
                if (m := self.retorno(f.conector)) is not None:
                    pad(*m, -i)
        return out


_PAPEIS_SERIE = ("a", "b", "anodo", "catodo", "d", "s", "c", "e", "com", "com2", "no", "nc", "no2", "nc2")


def _estados(amb: Ambiente) -> list[tuple[str, dict[int, str], dict[str, bool], dict[str, tuple[float, float, str]]]]:
    """(como se diz, nível de cada GPIO, botões fechados, o que está nos conectores) das situações a ver."""
    from .dc import R_EXTERNA_OHM

    placa = amb.dc
    refs = {r: True for r in placa.refs_interruptores()}
    cargas: dict[str, tuple[float, float, str]] = {}
    sinais: dict[str, tuple[float, float, str]] = {}
    for p in amb.perifericos:
        if p.local != "externo" or "." not in p.conector:
            continue
        ref, _, num = p.conector.partition(".")
        pino = placa.nl.components[ref].pins.get(num) if ref in placa.nl.components else None
        if net := net_da_saida(placa.nl, p):
            cargas[net] = (SAIDAS[p.detalhes["saida"]], R_CARGA_EXT, p.conector)
        elif p.tipo == "analogico" and pino is not None and pino.net:
            sinais[pino.net] = (float(p.detalhes.get("tensao_max_v", 0.0)), R_EXTERNA_OHM, p.conector)
    # O nível que mais gasta em cada GPIO que não é uma entrada: o que não comanda um LED, um relé nem uma saída (um
    # transístor com uma carga na placa) vê-se na solução DC.
    entradas = {p.gpio for p in amb.perifericos if p.tipo in ENTRADAS}
    gasta = lambda d: sum(max(v, 0.0) for v in d.values())  # noqa: E731
    pior = {}
    for g in sorted(set(placa.gpio_net) - entradas):
        por_nivel = {n: d for n, d in amb.energia.consumo_gpio.get(g, {}).items()} or {n: placa.resolver({g: n}).i_rails for n in ("0", "1")}
        pior[g] = max(por_nivel, key=lambda n, d=por_nivel: gasta(d[n]))
    out = [("", {}, {}, cargas), (" com as saídas do MCU a 0", dict.fromkeys(pior, "0"), {}, cargas),
           (" com as saídas do MCU a 1", dict.fromkeys(pior, "1"), {}, cargas),
           (" com tudo o que gasta ligado", pior, {}, {**sinais, **cargas})]
    if refs:
        out.append((" com tudo ligado e os botões e interruptores fechados", pior, refs, {**sinais, **cargas}))
    return out


def analisar(amb: Ambiente, redes: dict[str, RedeNet]) -> Quedas:
    """As quedas e o aquecimento no pior dos estados de `_estados`."""
    q = Quedas(redes)
    if not redes or amb.dc is None or amb.energia is None or amb.bib is None:
        return q
    pl = _Placa(amb, redes)
    pecas: dict[tuple[str, str], Queda] = {}
    fios: dict[str, Fio] = {}
    reles, palpite = dict(amb.dc.reles), dict(amb.dc._palpite)
    try:
        for quando, niveis, fechados, externas in _estados(amb):
            ext = {n: (v, r) for n, (v, r, _) in externas.items() if n not in amb.dc.rails}
            est, sol = amb.energia.situacao(amb.dc, niveis, fechados, ext) if amb.energia.fontes else (
                None, amb.dc.resolver(niveis, None, None, fechados, ext))
            if not sol.convergiu:
                continue
            correntes = pl.correntes(sol, est, fechados, {n: x for n, x in externas.items() if n in ext})
            v = {}
            for net, i in correntes.items():
                total = float(np.maximum(i, 0.0).sum())
                if total > q.i_max.get(net, 0.0):
                    q.i_max[net] = total
                if total < 1e-9:
                    continue
                v[net] = redes[net].potenciais(i)
                for a, ts in redes[net].correntes(v[net]):
                    for t in ts:
                        dt = aquecimento(a, t.seccao, t.tipo == "pista" and t.camada in ("F.Cu", "B.Cu"))
                        if net not in fios or dt > fios[net].dt_c * 1.02:  # só conta outra situação se for claramente pior
                            fios[net] = Fio(net, a, t, dt, quando)
            _quedas_das_pecas(pl, est, sol, correntes, v, quando, pecas)
    finally:
        amb.dc.reles, amb.dc._palpite = reles, palpite
    q.pecas = sorted(pecas.values(), key=lambda x: (-x.v, _natural(x.ref)))
    q.fios = sorted(fios.values(), key=lambda f: -f.dt_c)
    return q


def _quedas_das_pecas(pl: _Placa, est, sol, correntes, v, quando: str, out: dict[tuple[str, str], Queda]) -> None:
    """O que cada peça que tira corrente de um rail perde no cobre, na ida e na volta. Conta desde a fonte ou o
    regulador que manda na tensão: o que se perde antes de um fusível ou de um díodo também chega a quem está a seguir."""
    if est is None:
        return

    def queda(net: str, de: tuple[str, str], ate: tuple[str, str]) -> float:
        i = pl.redes[net].indice if net in pl.redes and net in v else {}
        return float(v[net][i[de]] - v[net][i[ate]]) if de in i and ate in i else 0.0

    # rail -> (quem manda na tensão, o pad que alimenta a net, a massa de quem manda, o que se perdeu até lá)
    fontes: dict[str, tuple[str, tuple[str, str], tuple | None, float]] = {}
    for f in pl.amb.energia.fontes:
        if f.conector:
            fontes[f.net] = (f.conector.split(".")[0], tuple(f.conector.split(".", 1)), pl.retorno(f.conector), 0.0)
    for ref, d in est.reguladores.items():
        if pads := pl.pads.get((ref, d["saida"])):
            fontes.setdefault(d["saida"], (ref, pads[0], pl.massa_de(ref), 0.0))
    serie = [pl.passa[k] for k in est.passagens if k in pl.passa]
    for _ in serie:
        for lig in serie:
            ent, sai = pl.pads.get((lig.ref, lig.entrada)), pl.pads.get((lig.ref, lig.saida))
            if lig.entrada in fontes and lig.saida not in fontes and ent and sai:
                quem, pad, massa, antes = fontes[lig.entrada]
                fontes[lig.saida] = (quem, sai[0], massa, antes + queda(lig.entrada, pad, ent[0]))
    em_serie = {(lig.ref, lig.entrada) for lig in serie}
    for net, (quem, pad, massa, antes) in fontes.items():
        v_rail = sol.nets.get(net) or 0.0
        if net not in correntes or v_rail <= 0:
            continue
        for k, i in enumerate(correntes[net]):
            p = pl.redes[net].pinos[k]
            if i > -I_CONTA_A or p[0] == quem or (p[0], net) in em_serie:
                continue
            total, m = antes + queda(net, pad, p), pl.massa_de(p[0])
            if m is not None and massa is not None and m[0] == massa[0]:
                total += queda(m[0], m[1], massa[1])
            if (p[0], net) not in out or total > out[p[0], net].v * 1.02:
                out[p[0], net] = Queda(p[0], net, total, v_rail, -float(i), quem, quando)
