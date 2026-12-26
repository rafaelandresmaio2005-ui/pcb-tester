"""Árvore de alimentação: por onde a tensão passa das fontes a cada net, pelo cobre da placa.

- `fontes`: o que alimenta a placa nos conectores (e o USB de um DevKit). Um conector com o
  3V3 que o regulador da placa gera é uma saída: fica desligado, para não esconder um regulador
  mal ligado.
- `ligacoes`: as passagens de uma net para outra (`energia.Ligacao`): reguladores, fusíveis,
  bobines, 0 Ω e díodos, e as que abrem e fecham: interruptores e jumpers em série, contactos de
  relé e transístores (P-MOSFET de proteção ou a comandar uma alimentação, PNP).
- `arvore`: junta-as e vê, com a solução DC da placa (`dc.py`), quais conduzem: a porta de um
  MOSFET, o EN e o pino de massa de um regulador. Dá a tensão nominal de cada rail (com ligado
  tudo o que se pode ligar), o estado em que a placa arranca e o que está mal.

Os rails são nós de tensão fixa na solução DC. Um interruptor ou um transístor só entra aqui
quando está mesmo na alimentação (entre duas nets de alimentação, ou a caminho da entrada de um
regulador ou do MCU); um P-MOSFET que comanda um LED ou um relé fica no circuito (`eletrico.py`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field, replace

from . import board, nomes
from .biblioteca import Biblioteca, _natural, ligado, so_montadas, valor_de
from .board import Aviso, Mcu, Periferico
from .energia import Comando, Energia, Fonte, Ligacao
from .netlist import Component, Netlist
from .nomes import e_massa

R_SERIE_MAX = 100.0  # Ω: uma resistência até aqui, antes de um regulador ou do MCU, está em série na alimentação
TENSOES_USUAIS = (3.3, 5.0, 9.0, 12.0, 24.0, 48.0)
V_EN_MCU_BAIXO = 0.6  # V: abaixo disto o CHIP_PU/EN do ESP32 está em reset (datasheet, VIL_nRST)
QUEDA_INTERNA = 0.7  # V: díodo interno de um MOSFET
# Peças que o pcbsim não simula e que podem comandar a porta de um transístor ou o EN de um regulador.
_ATIVAS = {None, "ci", "buffer", "temporizador", "ampop", "comparador", "logica", "flipflop", "conector"}


def dropout_min(e: dict) -> float:
    """Queda mínima do regulador (corrente quase nula). `dropout_v` é à corrente máxima."""
    return e.get("dropout_min_v", 0.3 * e.get("dropout_v", 0.0))


def _curto(net: str | None) -> str:
    return (net or "").lstrip("/")


def _v(x: float) -> str:
    """5.0 -> '5 V', 0.268 -> '0,27 V'."""
    return f"{round(x, 2):g} V".replace(".", ",")


_real = ligado


def _nets(comp: Component) -> list[str]:
    return sorted({p.net for p in comp.pins.values() if _real(p.net)})


# --- interruptores -----------------------------------------------------------------


def interruptores(comp: Component, tipo: str | None) -> dict[str, list[tuple[str, str, str, bool]]]:
    """Os interruptores independentes de um botão, interruptor ou jumper, com os contactos de cada um:
    ref -> [(chave, net, net, fechado com ele ligado?)].

    Num comutador (`SW_SPDT`, e as duas metades de um `SW_DPDT`) o comum é o pino do meio (2 e 5)
    e fica ligado ao 1 (4) com ele "ligado" e ao 3 (6) com ele "desligado". Um DIP de várias posições
    (`SW_DIP_x04`: 1–8, 2–7, 3–6, 4–5) é um interruptor por posição: SW1.1, SW1.2..."""
    if e_jumper(comp, tipo):
        tipo = "jumper"
    if tipo not in ("botao", "interruptor", "jumper"):
        return {}
    pinos = {n: p.net for n, p in comp.pins.items()}
    dip = re.search(r"SW_DIP_x(\d+)", comp.lib_id, re.I)
    if dip and int(dip.group(1)) > 1:
        n = int(dip.group(1))
        pares = {k: (pinos.get(str(k)), pinos.get(str(2 * n + 1 - k))) for k in range(1, n + 1)}
        return {f"{comp.ref}.{k}": [(f"{comp.ref}.{k}", a, b, True)] for k, (a, b) in pares.items() if _real(a) and _real(b) and a != b}
    if tipo != "botao" and set(pinos) in ({"1", "2", "3"}, {"1", "2", "3", "4", "5", "6"}):
        out = []
        for k, (a, com, b) in enumerate((("1", "2", "3"), ("4", "5", "6"))[: len(pinos) // 3]):
            polo = f":{k + 1}" if k else ""
            out += [(f"{comp.ref}{polo}{'' if ligado else ':nc'}", pinos[com], pinos[x], ligado)
                    for x, ligado in ((a, True), (b, False)) if _real(pinos[com]) and _real(pinos[x]) and pinos[com] != pinos[x]]
        if out and not any(ligado for *_, ligado in out):  # só um dos lados ligado: é o "ligado"
            out = [(chave.removesuffix(":nc"), a, b, True) for chave, a, b, _ in out]
        return {comp.ref: out} if out else {}
    nets = _nets(comp)
    return {comp.ref: [(comp.ref, nets[0], nets[1], True)]} if len(nets) == 2 else {}


def e_jumper(comp: Component, tipo: str | None) -> bool:
    """Um jumper: a peça do KiCad, ou uma barra de dois pinos com a referência JP."""
    return tipo == "jumper" or (tipo in ("conector", None) and bool(re.match(r"JP\d", comp.ref, re.I)) and len(comp.pins) == 2)


def _de_solda(comp: Component) -> bool:
    return bool(re.search(r"SolderJumper|:SJ", f"{comp.lib_id} {comp.footprint}", re.I))


def sai_fechado(comp: Component, cobre: bool) -> bool:
    """Um jumper que já vem fechado (`..._Bridged`). Num de solda quem o fecha é o cobre: com as ligações da
    PCB, se os dois lados são nets diferentes é porque está aberto."""
    return "bridged" in comp.lib_id.lower() and not (cobre and _de_solda(comp))


def de_pressao(comp: Component, tipo: str | None) -> bool:
    """Botão de pressão. O símbolo SW_SPST do KiCad serve para os dois: só com ele, na alimentação
    é um interruptor."""
    return tipo == "botao" and bool(re.search(
        r"push|tact|button|skqg|t1107|b3f|^ts-|pts\d|evq", f"{comp.value} {comp.lib_id.replace('SW_SPST', '')} {comp.footprint}", re.I))


# --- ligações ----------------------------------------------------------------------


@dataclass
class _Peca:
    """Uma peça que pode estar em série na alimentação, entre `a` e `b`."""

    a: str
    b: str
    ligacoes: list[Ligacao]


def _regulador(comp: Component, r, nl: Netlist, bib: Biblioteca) -> list[_Peca]:
    ent, sai, e = r.pino("entrada"), r.pino("saida"), r.peca.eletrico
    if not (ent and sai and _real(ent.net) and _real(sai.net)):
        return []
    cmd = Comando()
    massa, isolada = r.pino("massa"), r.pino("massa_saida")
    if massa is not None and not e_massa(massa.net):
        cmd.massa = massa.net or f"unconnected-({comp.ref}-massa)"
    if isolada is not None and not _real(isolada.net):  # sem a massa do lado isolado, a saída não tem retorno
        cmd.massa = isolada.net or f"unconnected-({comp.ref}-massa isolada)"
    en = r.pino("enable")
    if en is not None and r.limite("en_liga_v") is not None:
        cmd.net = en.net or f"unconnected-({comp.ref}-EN)"
        cmd.v_liga, cmd.v_desliga = r.limite("en_liga_v"), r.limite("en_desliga_v") or 0.0
        solto = r.limite("en_solto")
        cmd.solto = None if solto is None else bool(solto)
        cmd.livre = _comandantes(nl, bib, cmd.net, comp.ref)
    vout, divisor, suposta = e.get("vout_v", 0.0), (), ""
    if e.get("vref_v") and r.pino("fb") is not None:
        vout, cmd.sem_fb, divisor, suposta = _pelo_divisor(comp, r, nl, bib, vout)
    elif e.get("vout_pela_net"):  # reconhecido só pelo símbolo: não se sabe a referência dele
        vout, suposta = _pelo_nome(_depois_da_bobine(sai.net, nl, bib)) or 0.0, comp.ref
    elif e.get("vout_sel_v") and (sel := r.pino("sel")) is not None and sel.net in _depois_da_bobine(sai.net, nl, bib):
        vout = e["vout_sel_v"]  # o pino de seleção ligado à saída
    lig = Ligacao(comp.ref, "regulador", ent.net, sai.net, vout=vout, dropout=e.get("dropout_v", 0.0), vin_min=r.limite("v_min_entrada_v") or 0.0,
                  i_max=e.get("i_max_a", 0.0), iq=e.get("iq_a", 0.005), dropout_min=dropout_min(e),
                  eficiencia=float(e.get("eficiencia", 0.0)), comando=cmd if cmd.net or cmd.massa or cmd.sem_fb else None,
                  divisor=divisor, vout_suposta=suposta)
    return [_Peca(ent.net, sai.net, [lig])]


def _depois_da_bobine(saida: str, nl: Netlist, bib: Biblioteca) -> set[str]:
    """A saída de um regulador e o que fica depois da bobine, do fusível ou de um 0 Ω."""
    saidas, fila = {saida}, [saida]
    while fila:
        for c, p in nl.members(fila.pop()):
            t, rc = bib.tipo(c), bib.identificar(c)
            ohm = valor_de(c, "R") if t == "resistencia" else 0.0 if t in ("bobine", "fusivel") else None
            for q in (rc.terminais() or ()) if ohm is not None and ohm < 0.1 else ():
                if q.net and q.net not in saidas and not e_massa(q.net):
                    saidas.add(q.net)
                    fila.append(q.net)
    return saidas


def _pelo_nome(nets: set[str]) -> float | None:
    """A tensão que o nome de uma destas nets diz."""
    return next((v for n in sorted(nets) if (v := nomes.tensao(n))), None)


def _pelo_divisor(comp: Component, r, nl: Netlist, bib: Biblioteca, vout: float) -> tuple[float, str, tuple[str, ...], str]:
    """Regulador ajustável: a saída é a que põe o pino FB a `vref_v` com as resistências da placa.
    (V, porque é que não regula, peças do divisor, peça que não se simula e obriga a supor a tensão)."""
    from .eletrico import Resistor, solve

    fb, vref = r.pino("fb").net, r.peca.eletrico["vref_v"]
    if not _real(fb):
        return vout, "o FB não está ligado a nada", (), ""
    saidas = _depois_da_bobine(r.pino("saida").net, nl, bib)
    nome = _pelo_nome(saidas) or vout
    if fb in saidas:
        return vref, "", (), ""
    res: dict[str, Resistor] = {}
    nos, fixas, fila = {fb}, {}, [fb]
    while fila:
        for c, p in nl.members(fila.pop()):
            t, rc = bib.tipo(c), bib.identificar(c)
            if c.ref in res or c.ref == comp.ref or t in ("condensador", "mecanico", "conector", "mcu"):
                continue
            lados, valor = rc.terminais() if t == "resistencia" else None, valor_de(c, "R")
            if lados is None or valor is None:
                return nome, "", (*res, c.ref), c.ref
            res[c.ref] = Resistor(c.ref, *(q.net for q in lados), valor)
            for q in lados:
                if not _real(q.net) or q.net in nos or q.net in saidas:
                    continue
                if e_massa(q.net) or nomes.tensao(q.net) is not None:
                    fixas[q.net] = 0.0 if e_massa(q.net) else nomes.tensao(q.net)
                else:
                    nos.add(q.net)
                    fila.append(q.net)
    v0, v1 = (solve(list(res.values()), sorted(nos), {**fixas, **dict.fromkeys(saidas, x)})[0].v(fb) for x in (0.0, 1.0))
    if v1 - v0 < 1e-6:
        return vout, "o FB não recebe a tensão da saída (falta a resistência de cima do divisor)", tuple(res), ""
    return max(0.0, (vref - v0) / (v1 - v0)), "", tuple(sorted(res, key=_natural)), ""


def _comandantes(nl: Netlist, bib: Biblioteca, net: str, exceto: str, conectores: bool = True) -> tuple[str, ...]:
    """Peças ligadas à net que a podem comandar e que o pcbsim não simula (sem ficha, CI, conector)."""
    if not _real(net) or e_massa(net) or board._is_rail(net):
        return ()
    tipos = _ATIVAS if conectores else _ATIVAS - {"conector"}
    return tuple(sorted({c.ref for c, p in nl.members(net) if c.ref != exceto and (bib.tipo(c) in tipos or _saida_digital(bib, c, p))}, key=_natural))


def _saida_digital(bib: Biblioteca, comp: Component, pino) -> bool:
    """O pino é a saída de um canal digital de um conversor isolado?"""
    r = bib.identificar(comp)
    return r is not None and r.tipo == "regulador" and any(u.get("y") is pino for u in r.unidades())


def _diodo_ideal(nl: Netlist, bib: Biblioteca, porta: str, ref: str) -> float | None:
    """A queda de um MOSFET N comandado por um controlador de díodo ideal (LM74700), ou None se não é um deles."""
    for c, _ in nl.members(porta) if _real(porta) else ():
        r = bib.identificar(c) if c.ref != ref else None
        if r is not None and (queda := r.limite("queda_diodo_ideal_v")):
            en = r.pino("en")
            return queda if en is None or _real(en.net) and not e_massa(en.net) else QUEDA_INTERNA
    return None


def massas_isoladas(nl: Netlist, bib: Biblioteca) -> set[str]:
    """As massas do lado isolado dos conversores que não têm nome de massa (um «TS-»): são o zero do lado delas."""
    pinos = [r.pino("massa_saida") for c in nl.components.values() if (r := bib.identificar(c)) is not None and r.tipo == "regulador"]
    return {p.net for p in pinos if p is not None and _real(p.net) and not e_massa(p.net)}


def _transistor(comp: Component, r, nl: Netlist, bib: Biblioteca) -> list[_Peca]:
    """MOSFET ou PNP: o canal passa nos dois sentidos e o díodo interno num (dreno para a fonte num P)."""
    e, out = r.peca.eletrico, []
    for i, u in enumerate(r.unidades()):  # num duplo, o segundo é o "Q1:2" (`dc._chave`)
        chave = f"{comp.ref}:{i + 1}" if i else ""
        if r.tipo == "pnp":
            c, b, em = u.get("c"), u.get("b"), u.get("e")
            if not all(p is not None and _real(p.net) for p in (c, em)) or b is None:
                continue
            cmd = Comando(b.net, em.net, canal_p=True, bipolar=True, livre=_comandantes(nl, bib, b.net, comp.ref))
            out.append(_Peca(em.net, c.net, [Ligacao(comp.ref, "transistor", em.net, c.net, vsat=e.get("vce_sat_v", 0.2), comando=cmd, chave=chave)]))
            continue
        d, g, s = u.get("d"), u.get("g"), u.get("s")
        if not all(p is not None and _real(p.net) for p in (d, s)) or g is None or d.net == s.net:
            continue
        p = r.tipo == "pmos"
        if not p and (queda := _diodo_ideal(nl, bib, g.net, comp.ref)) is not None:
            out.append(_Peca(s.net, d.net, [Ligacao(comp.ref, "diodo", s.net, d.net, queda=queda, chave=chave)]))
            continue
        cmd = Comando(g.net, s.net, canal_p=p, vth=abs(e.get("vgs_th_v", 2.0)), von=abs(e.get("vgs_on_v", 4.5)),
                      livre=_comandantes(nl, bib, g.net, comp.ref))
        ds = Ligacao(comp.ref, "transistor", d.net, s.net, r=e.get("rds_on_ohm", 0.5), comando=cmd, queda=QUEDA_INTERNA if p else 0.0, chave=chave)
        out.append(_Peca(d.net, s.net, [ds, replace(ds, entrada=s.net, saida=d.net, queda=0.0 if p else QUEDA_INTERNA)]))
    return out


def _dois_sentidos(lig: Ligacao) -> list[Ligacao]:
    return [lig, replace(lig, entrada=lig.saida, saida=lig.entrada)]


def _em_serie(comp: Component, r, nl: Netlist, bib: Biblioteca, cobre: bool) -> list[_Peca]:
    """As passagens que esta peça pode ser."""
    t = r.tipo if r is not None else None
    if t == "regulador":
        return _regulador(comp, r, nl, bib)
    if t in ("pmos", "nmos", "pnp"):
        return _transistor(comp, r, nl, bib)
    if t in ("fusivel", "bobine", "resistencia"):
        lados = r.terminais()
        v = valor_de(comp, "R") if t == "resistencia" else 0.0
        if lados is None or v is None or v > R_SERIE_MAX:
            return []
        a, b = (p.net for p in lados)
        if not a or not b or a == b or e_massa(a) or e_massa(b):
            return []
        return [_Peca(a, b, _dois_sentidos(Ligacao(comp.ref, "passa", a, b, r=v if v >= 1 else 0.0)))]
    if t == "diodo":
        out = []
        for i, u in enumerate(r.unidades()):  # dois num BAT54C: "D1" e "D1:2", como no modelo elétrico
            an, ka = u.get("anodo"), u.get("catodo")
            if an and ka and an.net and ka.net and not e_massa(ka.net) and not e_massa(an.net):
                out.append(_Peca(an.net, ka.net, [Ligacao(comp.ref, "diodo", an.net, ka.net, queda=r.peca.eletrico.get("vf_v", 0.7),
                                                          chave=f"{comp.ref}:{i + 1}" if i else "")]))
        return out
    if t == "rele":
        return [_Peca(com.net, p.net, _dois_sentidos(
            Ligacao(comp.ref, "contacto", com.net, p.net, chave=f"{comp.ref}:{lado}", fecha_com=lado.startswith("no"))))
            for lado, com, p in r.contactos() if _real(com.net) and _real(p.net) and com.net != p.net]
    fechada, fixa = _comeca_fechado(comp, t, cobre), e_jumper(comp, t) and _de_solda(comp)
    return [_Peca(a, b, _dois_sentidos(Ligacao(ref, "interruptor", a, b, chave=chave, fecha_com=ligado, fechada=fechada, fixa=fixa)))
            for ref, contactos in interruptores(comp, t).items() for chave, a, b, ligado in contactos]


def _comeca_fechado(comp: Component, tipo: str | None, cobre: bool) -> bool:
    """Um interruptor ou jumper em série na alimentação começa fechado; um botão de pressão, aberto."""
    if e_jumper(comp, tipo) and _de_solda(comp):
        return sai_fechado(comp, cobre)
    return not de_pressao(comp, tipo)


def _kit(comp: Component | None, r) -> dict | None:
    """O regulador que um DevKit traz (`eletrico.regulador` da ficha do MCU), ou None."""
    return r.peca.eletrico.get("regulador") if comp is not None and r is not None and r.tipo == "mcu" else None


def _regulador_do_kit(comp: Component, r) -> list[_Peca]:
    e, ent, sai = _kit(comp, r), r.pino("entrada"), r.pino("alimentacao")
    if not e or ent is None or sai is None or not _real(ent.net) or not _real(sai.net):
        return []
    lig = Ligacao(comp.ref, "regulador", ent.net, sai.net, vout=e.get("vout_v", 3.3), dropout=e.get("dropout_v", 0.0),
                  i_max=e.get("i_max_a", 0.0), iq=e.get("iq_a", 0.005), dropout_min=dropout_min(e))
    return [_Peca(ent.net, sai.net, [lig])]


def ligacoes(nl: Netlist, bib: Biblioteca, mcu: Mcu | None = None, fontes_net: set[str] = frozenset(),
             cobre: bool = False) -> list[Ligacao]:
    """As passagens de alimentação da placa (`nl`: as ligações usadas na simulação).

    Um interruptor, um transístor ou um contacto só entra entre duas nets de alimentação: as que têm
    nome de alimentação, uma fonte (`fontes_net`) ou uma ponta de um regulador, a do MCU, e as que
    ficam entre elas. Uma resistência de 1 Ω ou mais só entra antes de um regulador ou do MCU: as
    outras são do circuito (a de um LED, um filtro). As nets com um GPIO nunca são alimentação."""
    nl = so_montadas(nl)
    pecas: list[_Peca] = []
    alim: set[str] = {n for n in fontes_net if not e_massa(n)}
    dao: set[str] = set(alim)  # nets com tensão própria: fontes e saídas de reguladores
    gastam: set[str] = set()  # entradas de reguladores e a alimentação do MCU
    gpio: set[str] = set()
    for comp in sorted(nl.components.values(), key=lambda c: _natural(c.ref)):
        r = bib.identificar(comp)
        if mcu is not None and comp.ref == mcu.ref:
            gpio = {p.net for num, p in comp.pins.items() if num in mcu.gpio_por_pino and p.net}
            sup = r.pino("alimentacao") if r is not None else None
            gastam |= {sup.net} if sup is not None and _real(sup.net) else set()
            novas = _regulador_do_kit(comp, r) if r is not None else []
        else:
            novas = _em_serie(comp, r, nl, bib, cobre)
        for p in novas:
            if p.ligacoes[0].tipo == "regulador":
                gastam.add(p.a)
                dao.add(p.b)
        pecas += novas
    alim |= gastam | dao
    alim |= {p.net for c in nl.components.values() for p in c.pins.values() if p.net and board._is_rail(p.net) and not e_massa(p.net)}
    alim -= gpio
    pecas = [p for p in pecas if p.a not in gpio and p.b not in gpio and (
        p.ligacoes[0].r < 1 or p.ligacoes[0].tipo != "passa" or _antes_do_consumo(p, pecas, dao, gastam))]
    caminho = _nets_de_passagem(pecas, alim)
    out: list[Ligacao] = []
    for p in pecas:
        if p.ligacoes[0].tipo in ("regulador", "diodo", "passa") or (p.a in caminho and p.b in caminho):
            out += p.ligacoes
    return out


def _antes_do_consumo(peca: _Peca, pecas: list[_Peca], dao: set[str], gastam: set[str]) -> bool:
    """Uma resistência em série na alimentação: de um lado há um regulador ou o MCU sem outra
    alimentação que não seja por ela."""
    for lado in (peca.a, peca.b):
        vistas, fila = {lado}, [lado]
        while fila:
            n = fila.pop()
            for p in pecas:
                if p is not peca and n in (p.a, p.b) and p.ligacoes[0].tipo != "regulador":
                    m = p.b if n == p.a else p.a
                    if m not in vistas and not e_massa(m):
                        vistas.add(m)
                        fila.append(m)
        if vistas & gastam and not vistas & dao:
            return True
    return False


def _nets_de_passagem(pecas: list[_Peca], alim: set[str]) -> set[str]:
    """As nets de alimentação e as que ficam pelo meio (ex.: entre o interruptor e o P-MOSFET): tiram-se
    as pontas que não levam a nenhuma (o coletor de um transístor com o díodo de um relé)."""
    viz: dict[str, set[str]] = defaultdict(set)
    for p in pecas:
        if p.a != p.b and not e_massa(p.a) and not e_massa(p.b):
            viz[p.a].add(p.b)
            viz[p.b].add(p.a)
    vivas = set(viz) | alim
    mudou = True
    while mudou:
        fora = {n for n in vivas - alim if len(viz[n] & vivas) < 2}
        vivas -= fora
        mudou = bool(fora)
    return vivas


# --- fontes ------------------------------------------------------------------------


def geradas(nl: Netlist, bib: Biblioteca) -> set[str]:
    """Nets que a própria placa alimenta: as saídas dos reguladores e o que vem a seguir a elas."""
    ligs = ligacoes(nl, bib, board.find_mcu(nl))
    out = {lig.saida for lig in ligs if lig.tipo == "regulador"}
    entradas = {lig.entrada for lig in ligs if lig.tipo == "regulador"}
    fila = list(out)
    while fila:
        net = fila.pop()
        for lig in ligs:
            if lig.entrada == net and lig.tipo != "regulador" and lig.saida not in out and lig.saida not in entradas:
                out.add(lig.saida)
                fila.append(lig.saida)
    return out


_NOTA_IN = re.compile(r"(?<![A-Z])(IN|INPUT|POWER|PWR|ALIM|SUPPLY|DC|BAT|BATT|ENTRADA|FONTE)(?![A-Z])", re.I)
_NOTA_OUT = re.compile(r"(?<![A-Z])(OUT|OUTPUT|SAIDA|LOAD|CARGA)(?![A-Z])", re.I)
_REFERENCIA = re.compile(r"V_?T?(REF|ARGET|GT)$", re.I)  # VTref: o programador só a mede


def fontes(nl: Netlist, bib: Biblioteca, mcu: Mcu | None, da_placa: set[str] | None = None,
           avisos: list[Aviso] | None = None) -> dict[str, list[Periferico]]:
    """O que alimenta a placa: conector -> fontes e baterias ligadas a ele.

    Uma por alimentação que a placa não gera (`da_placa`, por omissão `geradas(nl)`). Ficam
    desligadas (`detalhes["desligada"]`) as que são uma saída da placa e, das que estão na mesma
    alimentação, todas menos a que mais parece a entrada."""
    avisos = avisos if avisos is not None else []
    da_placa = geradas(nl, bib) if da_placa is None else da_placa
    conectores = [c for c in sorted(nl.components.values(), key=lambda c: board._natural_ref(c.ref)) if board._is_connector(c)]
    com_massa = {c.ref for c in conectores if any(e_massa(n) for n in _nets(c))}
    ligs = ligacoes(nl, bib, mcu)
    out: dict[str, list[Periferico]] = {}
    sem_massa: dict[str, list[Periferico]] = {}
    for comp in conectores:
        vistas: dict[str, str] = {}  # net -> pino
        for num, p in sorted(comp.pins.items(), key=lambda kv: board._natural_ref(kv[0])):
            if _real(p.net) and not e_massa(p.net) and not _REFERENCIA.search(p.name or "") and board._is_rail(p.net):
                vistas.setdefault(p.net, num)
        if e_jumper(comp, bib.tipo(comp)) and len(vistas) == 2:
            continue  # JP1 em série na alimentação, não uma fonte
        lista = [(net, num, board._supply_voltage(net)) for net, num in vistas.items() if not nomes.nome(net).startswith("-")]
        entram = [x for x in lista if x[0] not in da_placa]
        # Das que a placa gera basta uma, desligada: a saída que se pode querer alimentar de fora.
        for k, (net, num, volts) in enumerate(entram or lista[:1]):
            supostos = None
            if volts is None:
                volts, supostos = _tensao_suposta(nl, bib, ligs, mcu, net)
            tipo = "bateria" if "BAT" in f"{net} {comp.ref} {comp.lib_id}".upper() else "fonte"
            det = {"nome": comp.value or _curto(net), "net": net, "tensao_v": volts, "corrente_max_a": 1.0 if tipo == "fonte" else None}
            if supostos is not None:
                det["tensao_suposta"] = supostos
            if net in da_placa:
                det["desligada"] = "a placa gera esta tensão"
            ref = comp.ref if k == 0 else f"{comp.ref}.{num}"
            f = Periferico(tipo, ref, -1, "", net, det, local="externo", conector=f"{comp.ref}.{num}")
            (out if comp.ref in com_massa else sem_massa).setdefault(comp.ref, []).append(f)
    if not any(not f.detalhes.get("desligada") for fs in out.values() for f in fs) and sem_massa:
        # A alimentação e a massa em conectores separados (bananas, terminais de um pino).
        out.update(sem_massa)
        if not com_massa:
            quem = sorted(sem_massa, key=_natural)
            avisos.append(Aviso("aviso", f"A alimentação entra pelo {', '.join(quem)}, mas nenhum conector tem a massa da placa: "
                                "sem ela não há caminho de retorno.", quem, "alimentacao"))
    _so_uma_ligada([f for fs in out.values() for f in fs if not f.detalhes.get("desligada")], ligs, nl, bib)
    _usb_do_kit(nl, bib, mcu, ligs, out)
    return out


def _so_uma_ligada(todas: list[Periferico], ligs: list[Ligacao], nl: Netlist, bib: Biblioteca) -> None:
    """Na mesma alimentação (a mesma net, ou nets com um fusível ou um interruptor pelo meio) fica
    ligada só uma: as outras fichas são saídas (ou entradas alternativas), e com todas ligadas uma
    pista em falta a seguir à entrada não se via."""
    pai: dict[str, str] = {}

    def raiz(n: str) -> str:
        while pai.setdefault(n, n) != n:
            n = pai[n]
        return n

    for lig in ligs:
        if lig.tipo in ("passa", "interruptor", "contacto", "transistor") and lig.fecha_com:
            pai[raiz(lig.entrada)] = raiz(lig.saida)
    grupos: dict[str, list[Periferico]] = defaultdict(list)
    for f in todas:
        grupos[raiz(f.net)].append(f)
    for fs in grupos.values():
        if len(fs) < 2:
            continue

        def nota(f: Periferico) -> tuple:
            comp = nl.components[f.conector.split(".")[0]]
            r = bib.identificar(comp)
            texto = f"{comp.value} {nomes.nome(f.net)}"
            return (bool(r is not None and r.peca.eletrico.get("fonte")) + bool(_NOTA_IN.search(texto)) - 2 * bool(_NOTA_OUT.search(texto)),)

        melhor = max(fs, key=nota)  # em caso de empate, a primeira (J1 antes de J2)
        for f in fs:
            if f is not melhor:
                f.detalhes["desligada"] = f"a mesma alimentação entra pelo {melhor.ref}"


def _usb_do_kit(nl: Netlist, bib: Biblioteca, mcu: Mcu | None, ligs: list[Ligacao], out: dict[str, list[Periferico]]) -> None:
    """Um DevKit sem alimentação da placa vive do USB dele: 5 V no VIN, ou os 3,3 V que gera."""
    comp = nl.components.get(mcu.ref) if mcu is not None else None
    r = bib.identificar(comp) if comp is not None else None
    kit = _kit(comp, r)
    if not kit:
        return
    ent, sai = r.pino("entrada"), r.pino("alimentacao")
    alvo = ent if ent is not None and _real(ent.net) else sai
    if alvo is None or not _real(alvo.net):
        return
    if alvo.net in chega_a(ligs, {f.net for fs in out.values() for f in fs if not f.detalhes.get("desligada")}):
        return
    det = {"nome": f"USB do {comp.ref}", "net": alvo.net, "tensao_v": 5.0 if alvo is ent else kit.get("vout_v", 3.3),
           "corrente_max_a": 0.5, "usb_do_kit": True}
    out.setdefault(comp.ref, []).append(Periferico("fonte", f"{comp.ref}.{alvo.number}", -1, "", alvo.net, det,
                                                   local="externo", conector=f"{comp.ref}.{alvo.number}"))


def _tensao_suposta(nl: Netlist, bib: Biblioteca, ligs: list[Ligacao], mcu: Mcu | None, net: str) -> tuple[float, str]:
    """Tensão para uma entrada cujo nome não a diz (VIN, VCC): a mais baixa das usuais que chega ao que
    lá está ligado. Devolve (V, porquê)."""
    a_jusante, fila = {net}, [net]
    precisa, limite, porque = 0.0, float("inf"), ""
    while fila:
        n = fila.pop()
        for lig in ligs:
            if lig.entrada != n:
                continue
            if lig.tipo == "regulador":
                v = lig.vin_min or lig.vout + lig.dropout
                if v > precisa:
                    precisa, porque = v, f"chega ao {lig.ref}, que dá {_v(lig.vout)}"
                r = bib.identificar(nl.components[lig.ref])
                limite = min(limite, r.limite("v_max_entrada_v") or float("inf"))
            elif lig.saida not in a_jusante:
                a_jusante.add(lig.saida)
                fila.append(lig.saida)
    for comp in nl.components.values():
        r = bib.identificar(comp)
        if r is None:
            continue
        if r.tipo == "rele" and any(p is not None and p.net in a_jusante for p in (r.pino("bobina_a"), r.pino("bobina_b"))):
            v = r.peca.eletrico.get("v_bobina_v", 5.0)
            if v > precisa:
                precisa, porque = v, f"a bobina do {comp.ref} é de {_v(v)}"
        if mcu is not None and comp.ref == mcu.ref and (p := r.pino("alimentacao")) is not None and p.net in a_jusante and precisa < 3.3:
            precisa, porque = 3.3, f"alimenta o {comp.ref}"
    if not porque:
        return 5.0, "não há nada que diga qual é"
    v = next((x for x in TENSOES_USUAIS if x >= precisa - 1e-6), precisa)
    return (v if v <= limite else round(precisa, 1)), porque


# --- a árvore ------------------------------------------------------------------------


@dataclass
class Arvore:
    """Resultado de `arvore`: as tensões nominais e o que as liga."""

    ligacoes: list[Ligacao]
    rails: dict[str, float]  # net -> V, com ligado tudo o que se pode ligar
    avisos: list[Aviso] = field(default_factory=list)
    fontes: list[Fonte] = field(default_factory=list)
    nunca: set[str] = field(default_factory=set)  # passagens que nunca ligam
    arranque: set[str] = field(default_factory=set)  # passagens abertas quando a placa recebe energia
    supostas: list[Fonte] = field(default_factory=list)  # nets alimentadas por peças sem ficha, pela tensão do nome
    sem_tensao: set[str] = field(default_factory=set)  # nets com nome de alimentação sem tensão, já com o erro delas
    alimentacao: str = ""  # porque é que o MCU nunca recebe tensão
    em_reset: str = ""  # porque é que o MCU fica sempre em reset (o EN a 0 V)

    @property
    def ativas(self) -> list[Ligacao]:
        """As passagens que podem levar tensão (a entrada delas recebe-a de alguma fonte)."""
        return [lig for lig in self.ligacoes if self.rails.get(lig.entrada, 0.0) > 0]

    @property
    def variaveis(self) -> set[str]:
        return variaveis(self.ligacoes, self.rails, {f.net for f in self.fontes})


def variaveis(ligacoes: list[Ligacao], rails: dict[str, float], fontes_net: set[str]) -> set[str]:
    """Nets cuja tensão pode mudar a meio: a jusante de um interruptor, transístor, contacto ou EN."""
    ativas = [lig for lig in ligacoes if rails.get(lig.entrada, 0.0) > 0]
    out = {lig.saida for lig in ativas if lig.comandada and not lig.fixa} - fontes_net
    fila = list(out)
    while fila:
        net = fila.pop()
        for lig in ativas:
            if lig.entrada == net and lig.saida not in out and lig.saida not in fontes_net:
                out.add(lig.saida)
                fila.append(lig.saida)
    return out


def ligadas(amb) -> list[Periferico]:
    """As fontes e baterias que alimentam a placa: fora as desligadas (saídas da própria placa)."""
    return [p for p in amb.perifericos if p.tipo in ("fonte", "bateria") and p.net and not p.detalhes.get("desligada")
            and not p.detalhes.get("avaria")]


def alguma_desligada(amb) -> bool:
    """Há uma fonte desligada no .pcb_sim ou a 0 V: o que estiver apagado pode ser só por isso."""
    return bool(amb.sem_fonte_ok) or any(not p.detalhes.get("tensao_v") for p in ligadas(amb))


def fontes_de(amb) -> list[Fonte]:
    out = []
    for p in ligadas(amb):
        d = p.detalhes
        v = float(d.get("tensao_v") or 0)
        f = Fonte(p.ref, p.tipo, p.net, v, d.get("corrente_max_a"), conector=p.conector)
        if p.tipo == "bateria":
            f.capacidade_mah = float(d.get("capacidade_mah") or 1000)
            f.carga_pct = float(d.get("carga_pct", 100))
            f.r_interna = float(d.get("resistencia_ohm", 0.15))
            f.celulas = (v / 3.7) if v > 0 else 1.0
        out.append(f)
    return out


def _nominais(fs: list[Fonte]) -> list[Fonte]:
    """Para a árvore estática: cada fonte à tensão nominal (a bateria sem carga nem resistência)."""
    return [Fonte(f.ref, "fonte", f.net, f.tensao) for f in fs]


def arvore(nl: Netlist, bib: Biblioteca, amb) -> Arvore:
    """A árvore de alimentação da placa com as fontes de `amb.perifericos`."""
    with board.analise_de(so_montadas(nl), bib):
        return _arvore(nl, bib, amb)


def _arvore(nl: Netlist, bib: Biblioteca, amb) -> Arvore:
    montada = so_montadas(nl)
    fs = fontes_de(amb)
    mcu = amb.mcu if amb.mcu is not None and amb.mcu.ref in nl.components else None
    ligs = ligacoes(nl, bib, mcu, {f.net for f in fs}, cobre=getattr(amb, "origem", "") == "cobre da PCB")
    arv = Arvore(ligs, {}, fontes=fs)
    massas = {p.net for c in nl.components.values() for p in c.pins.values() if e_massa(p.net)}
    for p in ligadas(amb):
        if porque := p.detalhes.get("tensao_suposta"):
            arv.avisos.append(Aviso("aviso", f"O {p.ref} traz {_curto(p.net)}, um nome que não diz a tensão: suponho "
                                    f"{_v(p.detalhes['tensao_v'])} ({porque}). Se não é esta, muda-a na fonte.", [p.ref.split(".")[0]], "alimentacao"))
    if not any(f.tensao > 0 for f in fs):
        arv.supostas = _supostas(montada, bib, mcu, ligs, arv.avisos)
    en = Energia(_nominais([f for f in fs if f.tensao > 0] + arv.supostas), ligs, {}, {}, None, 0.0)
    fixas = {f.net: max(f.tensao, 0.0) for f in fs}
    alcance = chega_a(en.ligacoes, {f.net for f in en.fontes})  # as nets a que alguma fonte pode chegar
    en.rails = alcance | set(fixas)
    massas |= massas_isoladas(montada, bib) - en.rails
    en.abertas = {lig.chave for lig in ligs if lig.fixa and not lig.fechada}
    placa = None
    if en.comandadas:
        from . import dc

        placa = dc.PlacaDC.construir(montada, bib, amb, dict.fromkeys(en.rails | massas, 0.0), ligs)
        _ligar_o_possivel(en, placa)
    tens = en.passo({}).tensoes
    arv.rails = {**{n: tens.get(n, 0.0) for n in en.rails}, **dict.fromkeys(massas, 0.0)}
    arv.nunca = set(en.abertas)
    if placa is not None:
        en.arrancar(placa)
        arv.arranque = set(en.abertas)
        tens = en.passo({}).tensoes
    _explicar(arv, en, placa, montada, bib, amb, mcu, tens)
    return arv


def chega_a(ligs: list[Ligacao], nets: set[str]) -> set[str]:
    """As nets a que a energia pode chegar a partir de `nets` (elas também), com todas as passagens ligadas."""
    out = set(nets)
    fila = list(out)
    while fila:
        net = fila.pop()
        for lig in ligs:
            if lig.entrada == net and lig.saida not in out and not e_massa(lig.saida):
                out.add(lig.saida)
                fila.append(lig.saida)
    return out


def _ensaios(placa, lig: Ligacao) -> list[tuple[dict[int, str], dict[str, bool], str]]:
    """Em que condições experimentar uma passagem: em repouso, com cada GPIO que chega ao comando dela
    a 1 e a 0, e com cada botão de lá premido: (níveis, fechados, texto)."""
    comandos = placa.comandos([lig.comando.net]).lista
    out: list[tuple[dict[int, str], dict[str, bool], str]] = [({}, {}, "")]
    for g in sorted(c for c in comandos if isinstance(c, int)):
        out += [({g: "1"}, {}, f"o GPIO{g} a 1"), ({g: "0"}, {}, f"o GPIO{g} a 0")]
    out += [({}, {ref: True}, _ligado(placa, ref)) for ref in sorted((c for c in comandos if isinstance(c, str)), key=_natural)]
    return out


def _ligado(placa, ref: str) -> str:
    """'o SW1 premido' num botão de pressão, 'o SW1 ligado' num interruptor."""
    comp = placa.nl.components[ref.split(".")[0]]
    return f"o {ref} {'premido' if de_pressao(comp, board._tipo(comp)) else 'ligado'}"


def _ligar_o_possivel(en: Energia, placa) -> None:
    """Deixa em `en.abertas` só as passagens que nada na placa liga: começa com todas ligadas e junta
    as que não conduzem em nenhuma das condições de `_ensaios`. Uma dessas comandada por uma peça que
    não se simula (um CI sem ficha, um conector) supõe-se ligada (`Comando.suposto`)."""
    comandadas = {lig.chave: lig for lig in en.ligacoes if lig.comando is not None}
    for _ in range(len(comandadas) + 2):
        tens = en.passo({}).tensoes
        fora = set()
        for chave, lig in comandadas.items():
            if chave in en.abertas or tens.get(lig.entrada, 0.0) <= 0 or any(
                    lig.conduz(placa.resolver(n, tens, None, f).nets)[0] for n, f, _ in _ensaios(placa, lig)):
                continue
            if lig.comando.livre and not lig.comando.massa:
                lig.comando.suposto = True
            else:
                fora.add(chave)
        if not fora:
            break
        en.abertas |= fora


def _supostas(nl: Netlist, bib: Biblioteca, mcu: Mcu | None, ligs: list[Ligacao], avisos: list[Aviso]) -> list[Fonte]:
    """Sem nenhuma fonte: as nets que uma peça sem ficha pode estar a alimentar (um conversor, um módulo,
    um conector com símbolo próprio) ficam com a tensão do nome, com um aviso que diz qual é a peça."""
    geradas_aqui = {lig.saida for lig in ligs}
    out = []
    for net in sorted({p.net for c in nl.components.values() for p in c.pins.values() if p.net}):
        v = board._supply_voltage(net)
        if not v or net in geradas_aqui:
            continue
        quem = _podem_alimentar(nl, bib, net, qualquer=True)
        if not quem:
            continue
        out.append(Fonte(quem[0].ref, "fonte", net, v))
        lista = ", ".join(f"{c.ref} ({c.value})" if c.value else c.ref for c in quem[:4])
        avisos.append(Aviso("aviso", f"Não encontrei a fonte da placa: suponho {_v(v)} em {_curto(net)} (pelo nome da net), "
                            f"dados por {lista}, sem ficha na biblioteca.", [c.ref for c in quem], "alimentacao"))
    return out


def _podem_alimentar(nl: Netlist, bib: Biblioteca, net: str, qualquer: bool = False) -> list[Component]:
    """As peças sem ficha (e os pontos de teste) ligadas à net: pode ser uma delas a alimentá-la. Pelos nomes
    dos pinos: se alguma tem ali uma saída (VOUT, VISO) é essa; senão, as que não se sabe. As que ali só
    gastam (VCC, VDD) ou não alimentam nada (um potenciómetro) só com `qualquer`, e se não houver outras."""
    dao, talvez, gastam = {}, {}, {}
    for c, p in nl.members(net):
        t = bib.tipo(c)
        if t is not None and not (t == "mecanico" and re.search(r"test|tp\d", f"{c.lib_id} {c.value} {c.ref}", re.I)):
            continue
        if _PINO_SAIDA.search(p.name):
            dao[c.ref] = c
        elif _PINO_CONSUMO.match(p.name) or re.match(r"(R|RV|VR|C|TH|NTC)\d", c.ref) and re.search(r"(^|:)(R|C|NTC|Thermistor|Potentiometer)", c.lib_id):
            gastam[c.ref] = c
        else:
            talvez[c.ref] = c
    out = dao or talvez or (gastam if qualquer else {})
    return [out[r] for r in sorted(out, key=_natural)]


_PINO_SAIDA = re.compile(r"OUT|^\+?VO\d?$|^V?ISO$|^VREG|^SW\d?$|^LX\d?$", re.I)
_PINO_CONSUMO = re.compile(r"[AD]?V(CC|DD|BAT|IN|S|SEL|REF|PP|IO|LOGIC)|V\+|EN$|CE$|\+?IN|RST|RESET|N?SHDN", re.I)


# --- o que está mal, e porquê ----------------------------------------------------------


def _porque_nao(lig: Ligacao, nets: dict[str, float | None]) -> str:
    """Porque é que uma passagem comandada não liga, com as tensões da placa."""
    c = lig.comando
    if lig.tipo == "regulador":
        if c.sem_fb:
            return c.sem_fb
        if c.massa:
            v = nets.get(c.massa)
            if v is None or abs(v) > 0.3:
                onde = "não está ligado a nada" if v is None else f"está a {_v(v)} ({_curto(c.massa)})"
                return f"o pino de massa {onde}"
        v = nets.get(c.net)
        if v is None:
            return "o EN está solto, e nesta peça solto é desligado"
        return f"o EN está a {_v(v)} ({_curto(c.net)}), e só liga acima de {_v(c.v_liga)}"
    pino, ref = ("base", "emissor") if c.bipolar else ("porta", "fonte")
    v = nets.get(c.net)
    if v is None:
        return f"a {pino} está solta"
    vs = nets.get(c.fonte) or 0.0
    minimo = 0.55 if c.bipolar else c.vth
    return f"a {pino} está a {_v(v)} e {'o' if c.bipolar else 'a'} {ref} a {_v(vs)}: faltam-lhe {_v(minimo)} entre as duas para conduzir"


def _explicar(arv: Arvore, en: Energia, placa, nl: Netlist, bib: Biblioteca, amb, mcu: Mcu | None, frio: dict[str, float]) -> None:
    """Os erros e as notas da árvore."""
    avisos = arv.avisos
    sol = None
    if placa is not None:
        sol = placa.resolver({}, arv.rails)
    nets = sol.nets if sol is not None else dict(arv.rails)
    vivas = {n for n, v in arv.rails.items() if v > 0}
    feitas: set[str] = set()
    porque: dict[str, str] = {}  # net que fica sem tensão -> a razão
    for lig in arv.ligacoes:
        if lig.comando is None or lig.chave in feitas or lig.entrada not in vivas:
            continue
        c = lig.comando
        if lig.chave in arv.nunca:
            razao = _porque_nao(lig, nets)
            if lig.tipo == "regulador":
                feitas.add(lig.chave)
                onde = _curto(_nome_da_saida(arv, lig))
                msg = f"O {lig.ref} não dá tensão a {onde}: {razao}."
                if c.sem_fb:
                    msg = (f"O {lig.ref} não regula a tensão de {onde}: {razao}. Sem a realimentação, a saída pode subir até perto da "
                           f"entrada ({_v(arv.rails[lig.entrada])}) e estragar o que alimenta; a simulação deixa-a sem tensão.")
                elif razao.startswith("o pino de massa") and not lig.eficiencia:
                    # TI LM340 (SNOSBT0L), 8.1.3: sem massa, a saída aproxima-se da entrada.
                    msg = (f"O {lig.ref} não regula a tensão de {onde}: {razao}. Sem massa, a saída de um regulador "
                           f"linear pode subir até perto da entrada ({_v(arv.rails[lig.entrada])}) e estragar o que alimenta; "
                           "a simulação deixa-a sem tensão.")
                avisos.append(Aviso("erro", msg, [lig.ref], "alimentacao"))
                porque[lig.saida] = f"o {lig.ref} não a dá"
            elif arv.rails.get(lig.saida, 0.0) > 0 and lig.queda > 0 and abs(arv.rails[lig.entrada] - arv.rails[lig.saida] - lig.queda) < 0.01:
                feitas.add(lig.chave)
                avisos.append(Aviso("aviso", f"O {lig.ref} nunca conduz ({razao}): a alimentação de {_curto(lig.saida)} passa só pelo "
                                    f"díodo interno dele, que lhe tira cerca de {_v(lig.queda)} e aquece com a corrente.", [lig.ref], "alimentacao"))
            elif arv.rails.get(lig.saida, 0.0) <= 0:
                feitas.add(lig.chave)
                porque[lig.saida] = f"o {lig.ref} nunca conduz ({razao})"
            continue
        if lig.tipo == "regulador" and c.net and not c.suposto and not c.massa:
            v = nets.get(c.net)
            if v is None and c.solto is None:
                feitas.add(lig.chave)
                avisos.append(Aviso("aviso", f"O EN do {lig.ref} está solto e a ficha dele não diz o que isso faz: suponho-o ligado.", [lig.ref], "alimentacao"))
            elif v is not None and c.v_desliga < v < c.v_liga and lig.chave not in arv.arranque:
                feitas.add(lig.chave)
                avisos.append(Aviso("aviso", f"O EN do {lig.ref} fica a {_v(v)} ({_curto(c.net)}): a datasheet só garante que liga acima de "
                                    f"{_v(c.v_liga)}.", [lig.ref], "alimentacao"))
        if c.suposto and lig.chave not in feitas and arv.rails.get(lig.saida, 0.0) > 0:
            feitas.add(lig.chave)
            pecas = [f"{r} ({nl.components[r].value})" if nl.components[r].value else r for r in c.livre[:3]]
            avisos.append(Aviso("info", f"O {lig.ref} dá tensão a {_curto(lig.saida)} e é comandado por {', '.join(pecas)}, que não se simula: "
                                "suponho-o ligado.", [lig.ref, *c.livre], "alimentacao"))
    _tensao_dos_reguladores(arv, nl, vivas)
    _interruptores(arv, nl, bib, vivas, porque)
    _sem_tensao(arv, nl, bib, amb, nets, porque)
    if mcu is not None:
        _mcu(arv, en, placa, nl, bib, amb, mcu, nets, frio)
    _dependentes(arv, placa, nets, vivas, feitas, frio)


def _saidas_de(arv: Arvore, lig: Ligacao) -> list[str]:
    """A saída de um regulador e as nets a seguir à bobine, ao fusível ou à ferrite (sem díodos nem transístores)."""
    nets = [lig.saida]
    for n in nets:
        nets += [x.saida for x in arv.ligacoes if x.tipo == "passa" and x.entrada == n and x.saida not in nets]
    return nets


def _nome_da_saida(arv: Arvore, lig: Ligacao) -> str:
    """O nome por que se conhece a saída: «+3V3» em vez do «SW» antes da bobine."""
    return next((n for n in _saidas_de(arv, lig) if nomes.tensao(n)), lig.saida)


def _tensao_dos_reguladores(arv: Arvore, nl: Netlist, vivas: set[str]) -> None:
    """A tensão que cada regulador dá, contra a que o nome da net diz."""
    for lig in arv.ligacoes:
        if lig.tipo != "regulador" or lig.chave in arv.nunca or lig.entrada not in vivas:
            continue
        net = _nome_da_saida(arv, lig)
        valor = lambda r: f"{r} ({nl.components[r].value})" if nl.components[r].value else r  # noqa: E731
        if lig.vout_suposta == lig.ref:
            comp = nl.components[lig.ref]
            if lig.vout:
                texto = (f"Não sei que tensão o {valor(lig.ref)} dá: suponho {_v(lig.vout)}, pelo nome da net {_curto(net)}. "
                         "Uma ficha com o vout_v (ou o vref_v e o pino FB) da datasheet verifica o divisor.")
            else:
                texto = (f"Não sei que tensão o {valor(lig.ref)} dá em {_curto(net)}, nem pelo número da peça nem pelo nome da net: "
                         "a saída fica sem tensão. Falta uma ficha com o vout_v (ou o vref_v e o pino FB) da datasheet.")
            arv.avisos.append(Aviso("aviso" if lig.vout else "erro", texto, [comp.ref], "alimentacao"))
            continue
        if lig.vout_suposta:
            arv.avisos.append(Aviso("aviso", f"A tensão que o {lig.ref} dá em {_curto(net)} depende do {valor(lig.vout_suposta)}, que não se simula: "
                                    f"suponho {_v(lig.vout)}.", [lig.ref, lig.vout_suposta], "alimentacao"))
            continue
        v = nomes.tensao(net) if re.search(r"\d", net) else None
        if v and lig.vout and abs(lig.vout - v) > 0.05 * v:
            onde = f"o divisor do FB ({', '.join(valor(x) for x in lig.divisor)})" if lig.divisor else f"o regulador ({nl.components[lig.ref].value})"
            arv.avisos.append(Aviso("aviso", f"O {lig.ref} dá {_v(lig.vout)} em {_curto(net)}, e o nome da net diz {_v(v)}: confirma {onde}.",
                                    [lig.ref, *lig.divisor], "alimentacao"))


def _interruptores(arv: Arvore, nl: Netlist, bib: Biblioteca, vivas: set[str], porque: dict[str, str]) -> None:
    """Interruptores e jumpers em série na alimentação: como começam."""
    vistos: set[str] = set()
    for lig in arv.ligacoes:
        if lig.tipo != "interruptor" or lig.ref in vistos or lig.entrada not in vivas:
            continue
        vistos.add(lig.ref)
        comp = nl.components[lig.ref.split(".")[0]]
        jumper = e_jumper(comp, bib.tipo(comp))
        if jumper and _de_solda(comp):
            if not lig.fechada:
                porque[lig.saida] = f"o {lig.ref} é um jumper de solda aberto"
            continue
        if lig.fechada:
            como = "suponho o jumper posto" if jumper else "começa ligado"
            arv.avisos.append(Aviso("info", f"O {lig.ref} está em série na alimentação ({_curto(lig.entrada)} e {_curto(lig.saida)}): {como}. "
                                    "Abre-se e fecha-se na janela.", [lig.ref], "alimentacao"))


def _sem_tensao(arv: Arvore, nl: Netlist, bib: Biblioteca, amb, nets: dict[str, float | None], porque: dict[str, str]) -> None:
    """Nets com nome de alimentação a que não chega tensão."""
    com_nome = {p.net for c in nl.components.values() for p in c.pins.values() if p.net and board._supply_voltage(p.net) and not e_massa(p.net)}
    sem = {n for n in com_nome if arv.rails.get(n, 0.0) <= 0 and n not in amb.sem_fonte_ok
           and not (n in arv.rails and any(f.net == n for f in arv.fontes))}
    if sem and any(v > 0 for v in arv.rails.values()):
        # Uma net que vem de uma alimentação por uma resistência (filtro RC, LED) tem a tensão do circuito.
        sem = {n for n in sem if n in arv.rails or not _chega_por_resistencia(nl, bib, arv.rails, n)}
    arv.sem_tensao = sem
    cima = {n: _montante(arv, n) for n in sem}
    for net in sorted(sem):
        razao = porque.get(net, "")
        if not razao and net in arv.rails and net not in porque:
            montante = _primeira_razao(arv, porque, net)
            if montante is None:
                continue  # a causa já está noutra mensagem
            razao = montante
        if razao.endswith("não a dá"):
            continue  # o erro do regulador já o diz
        # As que vêm de outra sem tensão têm a mesma causa: diz-se uma vez, na primeira. Ligadas nos dois
        # sentidos (uma ferrite, um fusível), na que pode ter lá a fonte.
        grupo = sorted({net} | {u for u in cima[net] if u in sem and net in cima[u]})
        if not razao and any(u in sem and u not in grupo for u in cima[net]):
            continue
        quem = {n: _podem_alimentar(nl, bib, n) for n in grupo}
        if not razao and net != next((n for n in grupo if quem[n]), grupo[0]):
            continue
        msg = f"A net {_curto(net)} não recebe tensão de nenhuma fonte nem regulador"
        refs: list[str] = []
        if razao:
            msg += f": {razao}"
        elif quem := quem[net]:
            lista = ", ".join(f"{c.ref} ({c.value})" if c.value else c.ref for c in quem[:4])
            msg += f"; pode vir de {lista}, sem ficha na biblioteca"
            refs = [c.ref for c in quem]
        arv.avisos.append(Aviso("erro", msg + ".", refs, "alimentacao"))


def _montante(arv: Arvore, net: str) -> set[str]:
    """As nets por onde a tensão podia chegar a `net`."""
    vistas, fila = set(), [net]
    while fila:
        n = fila.pop()
        novas = {lig.entrada for lig in arv.ligacoes if lig.saida == n} - vistas
        vistas |= novas
        fila += novas
    return vistas - {net}


def _primeira_razao(arv: Arvore, porque: dict[str, str], net: str) -> str | None:
    """Sobe a árvore a partir de `net` até uma net com razão conhecida; None se a causa já foi dita."""
    vistas, fila = {net}, [net]
    while fila:
        n = fila.pop(0)
        for lig in arv.ligacoes:
            if lig.saida == n and lig.entrada not in vistas:
                if lig.entrada in porque:
                    return None
                vistas.add(lig.entrada)
                fila.append(lig.entrada)
    return ""


def _chega_por_resistencia(nl: Netlist, bib: Biblioteca, rails: dict[str, float], net: str) -> bool:
    """Há uma resistência entre a net e uma alimentação com tensão?"""
    for comp, pin in nl.members(net):
        if bib.tipo(comp) == "resistencia" and len(comp.pins) == 2:
            outro = next(p for p in comp.pins.values() if p.number != pin.number)
            if rails.get(outro.net, 0.0) > 0:
                return True
    return False


def _mcu(arv: Arvore, en: Energia, placa, nl: Netlist, bib: Biblioteca, amb, mcu: Mcu, nets: dict, frio: dict[str, float]) -> None:
    """O MCU recebe tensão quando a placa liga? E o EN dele deixa-o arrancar?"""
    comp = nl.components[mcu.ref] if mcu.ref in nl.components else None
    r = bib.identificar(comp) if comp is not None else None
    sup = r.pino("alimentacao") if r is not None else None
    if sup is None or not _real(sup.net):
        return
    vmin = r.peca.eletrico.get("v_min_alim_v") or 3.0
    if arv.rails.get(sup.net, 0.0) >= vmin and frio.get(sup.net, 0.0) < vmin and placa is not None:
        # Só com alguma coisa ligada: um botão que se carrega serve, um GPIO do próprio chip não.
        guardado = set(en.abertas), dict(en.r_canal)
        botoes, gpios = [], []
        for ref in sorted(placa.refs_interruptores(), key=_natural):
            en.arrancar(placa, fechados={ref: True})
            if en.passo({}).tensoes.get(sup.net, 0.0) >= vmin:
                botoes.append(ref)
        if not botoes:
            for g in sorted(placa.gpio_net):
                for n in ("1", "0"):
                    en.arrancar(placa, {g: n})
                    if en.passo({}).tensoes.get(sup.net, 0.0) >= vmin:
                        gpios.append(f"o GPIO{g} a {n}")
        en.abertas, en.r_canal = guardado
        if botoes:
            arv.avisos.append(Aviso("info", f"O {mcu.ref} só recebe tensão com {' ou '.join(_ligado(placa, x) for x in botoes)}: "
                                    "a placa começa desligada.", [mcu.ref, *botoes], "alimentacao"))
        elif gpios:
            arv.alimentacao = (f"O {mcu.ref} só recebe tensão com {' ou '.join(gpios)}, que é ele próprio que comanda: "
                               "sem energia não o pode fazer, e a placa nunca arranca.")
        else:
            arv.alimentacao = f"O {mcu.ref} não recebe tensão em {_curto(sup.net)} quando a placa liga."
    en_net = board._en_net(nl, mcu)
    if not en_net or r.peca.eletrico.get("regulador") or mcu.familia.startswith("stm32"):
        return  # o DevKit tem o pull-up dele; o NRST dos STM32 tem um interno
    v = arv.rails.get(en_net) if en_net in arv.rails or e_massa(en_net) else (
        nets.get(en_net) if placa is not None else _tensao_em(nl, bib, amb, arv, en_net))
    if v is None:
        if not _comandantes(nl, bib, en_net, mcu.ref, conectores=False):
            arv.avisos.append(Aviso("aviso", f"O EN do {mcu.ref} não tem pull-up: a datasheet manda não o deixar solto, e o chip pode não arrancar "
                                    "ou reiniciar com o ruído (10 kΩ à alimentação e 1 µF à massa).", [mcu.ref], "alimentacao"))
    elif v <= V_EN_MCU_BAIXO and not _comandantes(nl, bib, en_net, mcu.ref, conectores=False):
        arv.em_reset = f"O EN do {mcu.ref} está a {_v(v)} ({_curto(en_net)}): o chip fica sempre em reset e o firmware não corre."
        arv.avisos.append(Aviso("erro", arv.em_reset, [mcu.ref], "alimentacao"))


def _tensao_em(nl: Netlist, bib: Biblioteca, amb, arv: Arvore, net: str) -> float | None:
    from . import dc

    return dc.PlacaDC.construir(nl, bib, amb, arv.rails, arv.ligacoes).resolver({}).nets.get(net)


def _dependentes(arv: Arvore, placa, nets: dict, vivas: set[str], feitas: set[str], frio: dict[str, float]) -> None:
    """As alimentações que só ligam a meio: com um GPIO (o firmware) ou um botão."""
    if placa is None:
        return
    for lig in arv.ligacoes:
        if lig.comando is None or lig.chave in arv.nunca or lig.chave in feitas or lig.chave not in arv.arranque or lig.entrada not in vivas:
            continue
        if frio.get(lig.entrada, 0.0) <= 0 and arv.alimentacao:
            continue
        com = [txt for n, f, txt in _ensaios(placa, lig) if txt and lig.conduz(placa.resolver(n, arv.rails, None, f).nets)[0]]
        if com and arv.rails.get(lig.saida, 0.0) > 0:
            feitas.add(lig.chave)
            arv.avisos.append(Aviso("info", f"O {lig.ref} só dá tensão a {_curto(lig.saida)} com {' ou '.join(com)}: começa desligado.",
                                    [lig.ref], "alimentacao"))
