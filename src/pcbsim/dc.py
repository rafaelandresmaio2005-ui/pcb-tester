"""Solução DC da placa inteira: tensão de cada net, corrente e potência de cada peça.

O `eletrico.analyse` resolve o circuito de cada GPIO à parte, com o pino a 0 e a 1,
para saber o estado dos periféricos. Aqui junta-se a placa toda num só circuito,
com o estado atual de cada GPIO (0, 1 ou solto) e as tensões dos rails que a energia
dá nesse instante. É o que o multímetro lê e de onde sai a potência para a térmica.

- Os rails (fontes, saídas dos reguladores, massa) são nós de tensão fixa. As peças que passam a
  alimentação de um para outro (fusível, interruptor, P-MOSFET, contacto de relé: as `ligacoes` do
  `alimentacao.py`) não entram no circuito: quem lhes dá a corrente é a energia.
- O resto parte-se em ilhas independentes (nets ligadas por peças, sem passar por um
  rail); cada ilha resolve-se sozinha, o que mantém as matrizes pequenas.
- Uma net que não chega a nenhum rail nem a um GPIO a 0/1 fica «flutuante» (None).
- Condensadores abertos, bobines e fusíveis curtos (como em `eletrico`).
- Botões, interruptores e contactos de relé são interruptores: fechados, uma
  resistência de contacto (`R_CONTACTO`); abertos, nada. O relé fecha pela tensão na
  bobina (`operar`/`libertar` da ficha, com histerese), por isso uma pista em falta na
  bobina deixa a carga desligada como na placa real.

Não chama a IA nem o QEMU: recebe os níveis dos GPIOs e as tensões dos rails.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

from . import pwm
from .biblioteca import Biblioteca, _natural, nao_montado
from .board import Ambiente, Aviso
from .eletrico import (
    _DESTRUIDO,
    _SIMULA,
    BJT,
    Diode,
    FonteCorrente,
    Mosfet,
    Resistor,
    Source,
    _Ctx,
    _elements,
    GMIN,
    _gauss,
    _gpio_drive,
    _vg,
    correntes_rails,
    solve,
)
from .netlist import Netlist

_TERMINAIS = ("a", "b", "k", "c", "e", "d", "g", "s")
R_CONTACTO = 0.05  # Ω: botão, interruptor ou contacto de relé fechado
CACHE_MAX = 256  # soluções guardadas por estado das entradas (PlacaDC.resolver)
MAX_ITER_RELES = 6  # um relé que fecha pode mudar a bobina de outro (cadeias de relés)


def _nets_de(el) -> list[str]:
    nets = [n for at in _TERMINAIS if isinstance(n := getattr(el, at, None), str) and n]
    inj = getattr(el, "inj", None)
    if inj is not None:  # opto: a luz do LED liga as duas metades no mesmo sistema
        nets += [inj[0].a, inj[0].k]
    return nets


@dataclass
class Solucao:
    """Uma fotografia DC da placa."""

    nets: dict[str, float | None]  # net -> V (None = flutuante)
    componentes: dict[str, dict]  # ref -> {"pinos": {num: V|None}, "i_a", "p_w", ...}
    rails: dict[str, float]  # rail -> V usado
    convergiu: bool = True
    reles: dict[str, bool] = field(default_factory=dict)  # relé -> fechado (COM–NO)
    i_rails: dict[str, float] = field(default_factory=dict)  # corrente que cada rail dá às peças simuladas (A)
    rth: dict[str, float] = field(default_factory=dict)  # net de GPIO -> resistência de Thévenin vista do pino (Ω)

    def tensao(self, net: str) -> float | None:
        return self.nets.get(net)

    def pino(self, ref: str, pino: str) -> float | None:
        return self.componentes.get(ref, {}).get("pinos", {}).get(pino)

    def potencia_total(self) -> float:
        return sum(c.get("p_w", 0.0) for c in self.componentes.values())

    def para_dict(self) -> dict:
        r = lambda x, n=4: None if x is None else round(x, n)
        return {
            "nets": {k: r(v) for k, v in sorted(self.nets.items())},
            "componentes": {
                ref: {k: ({p: r(v) for p, v in val.items()} if k == "pinos" else (r(val, 6) if isinstance(val, float) else val)) for k, val in c.items()}
                for ref, c in sorted(self.componentes.items())
            },
            "convergiu": self.convergiu,
            "reles": dict(sorted(self.reles.items())),
        }


def _rth(elementos, nos: list[str], fixos: dict[str, float], ctx: _Ctx, alvos: list[str]) -> dict[str, float]:
    """Resistência de Thévenin (Ω) vista de cada net de `alvos`, no ponto de funcionamento
    resolvido: a inversa da condutância incremental (jacobiano do Newton-Raphson). Uma net
    só ligada a um LED apagado vê megaohms; uma com pull-up de 10 kΩ, 10 kΩ."""
    idx = {n: i for i, n in enumerate(nos)}
    c = _Ctx(idx, fixos, [ctx.v(n) for n in nos])
    n = len(nos)
    F = [0.0] * n
    J = [[0.0] * n for _ in range(n)]
    for i in range(n):
        J[i][i] += GMIN
    for el in elementos:
        el.stamp(c, F, J)
    out = {}
    for a in alvos:
        e = [0.0] * n
        e[idx[a]] = 1.0
        x = _gauss([linha[:] for linha in J], e)
        out[a] = abs(x[idx[a]]) if x is not None else float("inf")
    return out


@dataclass
class _Ilha:
    nos: list[str]
    elementos: list
    gpios: list[int] = field(default_factory=list)  # GPIOs cuja net está nesta ilha


@dataclass
class Comandos:
    """O que manda numa parte do circuito (`PlacaDC.comandos`)."""

    lista: list[int | str]  # GPIO e botões ou interruptores, dos mais perto para os mais longe
    nets: set[str]  # nets por onde se passou


def _media(partes: list[tuple[float, Solucao]]) -> Solucao:
    """A média no tempo de várias soluções (peso, solução): tensões, correntes e potências."""
    if len(partes) == 1:
        return partes[0][1]
    sols = [s for _, s in partes]

    def media(xs: list):
        """`xs`: um valor por parte. Uma net solta numa das situações conta só pelas outras."""
        com = [(w, x) for (w, _), x in zip(partes, xs) if x is not None]
        if not com:
            return None
        if all(isinstance(x, dict) for _, x in com):
            return {k: media([x.get(k) if isinstance(x, dict) else None for x in xs]) for k in {k: 0 for _, x in com for k in x}}
        if any(isinstance(x, bool) or not isinstance(x, (int, float)) for _, x in com):
            return max(com, key=lambda p: p[0])[1]
        return sum(w * x for w, x in com) / sum(w for w, _ in com)

    return Solucao(media([s.nets for s in sols]), media([s.componentes for s in sols]), sols[0].rails, all(s.convergiu for s in sols),
                   i_rails={n: sum(w * s.i_rails.get(n, 0.0) for w, s in partes) for n in {n for s in sols for n in s.i_rails}},
                   rth={n: max(s.rth.get(n, float("inf")) for s in sols) for n in {n for s in sols for n in s.rth}})


def _chave(ref: str, el) -> str:
    """A chave da passagem de alimentação (`energia.Ligacao`) que este elemento de uma peça pode ser: o ref, ou
    «D1:2» para a segunda unidade (que nos BJT se chama «Q1.2»)."""
    m = re.fullmatch(r"[.:](\d+)", el.ref[len(ref):])
    return ref if m is None or m[1] == "1" else f"{ref}:{m[1]}"


def _congelar(d: dict) -> tuple:
    return tuple(sorted(d.items(), key=lambda kv: str(kv[0])))


@dataclass
class PlacaDC:
    """O circuito da placa inteira, montado uma vez e resolvido a cada pedido."""

    nl: Netlist
    rails: dict[str, float]  # tensões nominais (árvore de alimentação)
    elementos: dict[str, list] = field(default_factory=dict)  # ref -> elementos
    gpio_net: dict[int, str] = field(default_factory=dict)
    drive: dict = field(default_factory=dict)
    mcu_ref: str = ""
    mcu_rail: str | None = None
    i_mcu: float = 0.0
    ligacoes: list = field(default_factory=list)  # passagens da alimentação (energia.Ligacao)
    passa: dict[str, tuple[str, str, float]] = field(default_factory=dict)  # em série na alimentação: chave -> (a, b, R da peça)
    originais: dict[str, list] = field(default_factory=dict)  # os elementos dessas peças (o multímetro mede-as sem energia)
    reguladores: set[str] = field(default_factory=set)
    interruptores: dict[str, tuple[str, str]] = field(default_factory=dict)  # botão/interruptor: (net, net)
    comutados: dict[str, tuple[str, str]] = field(default_factory=dict)  # o outro lado de um comutador: fechado com ele desligado
    ligados: list[Resistor] = field(default_factory=list)  # jumpers que saem fechados
    contactos: dict[str, dict] = field(default_factory=dict)  # relé -> {"lados": {"no": (comum, net)...}, "operar_v", "libertar_v"}
    reles: dict[str, bool] = field(default_factory=dict)  # estado atual de cada relé (fechado = COM–NO)
    _palpite: dict[str, float] = field(default_factory=dict)
    # Soluções já calculadas, pelas entradas do resolver e o estado dos relés: um firmware que
    # mexe muito num GPIO alterna entre poucos estados, e a mesma entrada dá a mesma solução.
    _cache: dict = field(default_factory=dict, repr=False)
    _cache_energia: object = field(default=None, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)  # o ciclo e a janela resolvem ao mesmo tempo

    def __getstate__(self) -> dict:  # a janela copia o ambiente (deepcopy): o lock não se copia
        d = dict(self.__dict__)
        d.pop("_lock", None)
        d["_cache"], d["_cache_energia"] = {}, None
        return d

    def __setstate__(self, d: dict) -> None:
        self.__dict__.update(d)
        self._lock = threading.Lock()

    @classmethod
    def construir(cls, nl: Netlist, bib: Biblioteca, amb: Ambiente, rails: dict[str, float], ligacoes: list | None = None) -> PlacaDC:
        """`ligacoes`: as passagens da alimentação (`energia.Ligacao`); por omissão, as de `amb.energia`."""
        from . import alimentacao

        placa = cls(nl, dict(rails))
        en = getattr(amb, "energia", None)
        if ligacoes is None:
            ligacoes = en.ligacoes if en is not None else []
        placa.ligacoes = list(ligacoes)
        cobre = getattr(amb, "origem", "") == "cobre da PCB"
        na_alimentacao = {lig.chave: lig for lig in ligacoes if lig.entrada in rails and lig.saida in rails}
        for comp in nl.components.values():
            if nao_montado(comp):
                continue
            r = bib.identificar(comp)
            if r is None:
                continue
            if r.tipo == "regulador":
                placa.reguladores.add(comp.ref)
            contactos = [c for cs in alimentacao.interruptores(comp, r.tipo).values() for c in cs]
            for chave, a, b, ligado in contactos:
                if chave in na_alimentacao:
                    placa.passa[chave] = (a, b, R_CONTACTO)
                elif r.tipo in ("botao", "interruptor"):
                    (placa.interruptores if ligado else placa.comutados)[chave] = (a, b)
                elif alimentacao.sai_fechado(comp, cobre):
                    placa.ligados.append(Resistor(comp.ref, a, b, R_CONTACTO))
            if contactos:
                continue
            if r.tipo == "rele":
                e = r.peca.eletrico
                vnom = e.get("v_bobina_v", 5.0)
                lados = {lado: (com.net, p.net) for lado, com, p in r.contactos() if com.net and p.net}
                for lado in [x for x in lados if f"{comp.ref}:{x}" in na_alimentacao]:
                    placa.passa[f"{comp.ref}:{lado}"] = (*lados.pop(lado), R_CONTACTO)
                # Mesmo só com contactos na alimentação: é o estado da bobina que os fecha.
                placa.contactos[comp.ref] = {"lados": lados, "operar_v": e.get("operar", 0.75) * vnom, "libertar_v": e.get("libertar", 0.10) * vnom}
                placa.reles[comp.ref] = False
            if r.tipo not in _SIMULA:
                continue
            els = _elements(comp, r, pior=False)
            if r.tipo in ("diodo", "nmos", "pmos", "npn", "pnp"):
                # Um par pode ter um díodo (ou um transístor) em série na alimentação e o outro não.
                em_serie = [el for el in els if _chave(comp.ref, el) in na_alimentacao]
                if em_serie:
                    placa.originais[comp.ref] = els
                    els = [el for el in els if not any(el is x for x in em_serie)]
                for el in em_serie:
                    chave = _chave(comp.ref, el)
                    if isinstance(el, BJT):  # do PNP em série fica a junção emissor-base, que a base tem de aguentar
                        placa.passa[chave] = (el.e, el.c, 0.0)
                        els.append(Diode(chave, el.e, el.b, el.vbe, 0.01 / el.beta, 1.0))
                    else:
                        placa.passa[chave] = (el.d, el.s, 0.0) if isinstance(el, Mosfet) else (el.a, el.k, 0.0)
            elif comp.ref in na_alimentacao and r.tipo != "rele" and els:
                placa.originais[comp.ref] = els
                placa.passa[comp.ref] = (els[0].a, els[0].b, els[0].r)
                continue
            if els:
                placa.elementos[comp.ref] = els
        if amb.mcu is not None:
            placa.mcu_ref = amb.mcu.ref
            mcu = nl.components.get(amb.mcu.ref)
            if mcu is not None:
                placa.gpio_net = {g: mcu.pins[num].net for num, g in amb.mcu.gpio_por_pino.items() if num in mcu.pins and mcu.pins[num].net}
                placa.drive = _gpio_drive(nl, bib, amb.mcu.ref)
        if en is not None:
            placa.mcu_rail, placa.i_mcu = en.mcu_rail, en.i_mcu
        return placa

    # --- quem manda em quê ---------------------------------------------------------
    def refs_interruptores(self) -> dict[str, list[tuple[str, str]]]:
        """Botão ou interruptor da placa -> os pares de nets que ele junta, nas duas posições."""
        out: dict[str, list[tuple[str, str]]] = {}
        for chave, nets in (*self.interruptores.items(), *self.comutados.items()):
            out.setdefault(chave.split(":")[0], []).append(nets)
        return out

    def interruptor_desconhecido(self, refs) -> str:
        """O que está mal nestes nomes de botões e interruptores ("" se existem todos na placa)."""
        ha = self.refs_interruptores()
        for ref in refs:
            if ref not in ha:
                oque = f"{ref} não é um botão nem um interruptor" if ref in self.nl.components else f"não há nenhum {ref} na placa"
                return oque + (f" (há: {', '.join(sorted(ha, key=_natural))})" if ha else "")
        return ""

    def _do_mcu(self) -> set[str]:
        """As passagens a caminho da alimentação do MCU: sem elas a placa está desligada, e os GPIO também."""
        out: set[str] = set()
        comp = self.nl.components.get(self.mcu_ref)
        fila = [p.net for p in comp.pins.values() if p.net in self.rails and self.rails[p.net] > 0] if comp is not None else []
        vistas = set(fila)
        while fila:
            n = fila.pop()
            for lig in self.ligacoes:
                if lig.saida == n and lig.entrada in self.rails:
                    out.add(lig.chave)
                    if lig.entrada not in vistas:
                        vistas.add(lig.entrada)
                        fila.append(lig.entrada)
        return out

    def comandos(self, inicio: list[str], rails: bool = False) -> Comandos:
        """Os GPIO e os botões ou interruptores da placa que podem mexer nestas nets, através das peças e
        dos contactos (e das bobinas deles). Com `rails`, também os que ligam a alimentação a que elas
        chegam, fora a do próprio MCU."""
        lista: list[int | str] = []
        por_net: dict[str, list[int]] = {}
        for g, n in self.gpio_net.items():
            por_net.setdefault(n, []).append(g)
        grupos: list[tuple[str, tuple[str, ...], tuple[str, ...]]] = []  # (interruptor, nets que junta, outras nets que mandam nele)
        grupos += [("", tuple(_nets_de(el)), ()) for els in self.elementos.values() for el in els]
        grupos += [("", (r.a, r.b), ()) for r in self.ligados]
        grupos += [(ref, par, ()) for ref, pares in self.refs_interruptores().items() for par in pares]
        for ref, c in self.contactos.items():
            bobina = tuple(n for el in self.elementos.get(ref, []) for n in _nets_de(el))
            grupos += [("", nets, bobina) for nets in c["lados"].values()]
        de: dict[str, list[int]] = {}
        for k, (_, nets, _) in enumerate(grupos):
            for n in nets:
                de.setdefault(n, []).append(k)
        do_mcu = self._do_mcu() if rails else set()
        vistas: set[str] = set()
        fila = list(dict.fromkeys(n for n in inicio if n))
        while fila:
            n = fila.pop(0)
            if n in vistas:
                continue
            vistas.add(n)
            if n in self.rails:
                for lig in self.ligacoes if rails else ():
                    if lig.saida != n or lig.entrada not in self.rails:
                        continue
                    fila.append(lig.entrada)
                    if lig.chave in do_mcu:
                        continue
                    if lig.tipo == "interruptor" and not lig.fixa and lig.ref not in lista:
                        lista.append(lig.ref)
                    if lig.tipo == "contacto":
                        fila += [m for el in self.elementos.get(lig.ref, []) for m in _nets_de(el)]
                    if lig.comando is not None:
                        fila += [m for m in (lig.comando.net, lig.comando.massa) if m]
                continue
            lista += [g for g in sorted(por_net.get(n, [])) if g not in lista]
            for k in de.get(n, []):
                ref, nets, bobina = grupos[k]
                if ref and ref not in lista:
                    lista.append(ref)
                fila += [m for m in (*nets, *bobina) if m not in vistas]
        return Comandos(lista, vistas)

    def consumo(self, sol: Solucao) -> dict[str, float] | None:
        """A corrente que o circuito tira a cada rail (A), com a que os pinos do MCU a 1 dão tirada da
        alimentação dele; None se a solução não convergiu."""
        if not sol.convergiu:
            return None
        out = {n: i for n, i in sol.i_rails.items() if i > 0}
        i_pinos = sol.componentes.get(self.mcu_ref, {}).get("i_pinos_a", 0.0) if self.mcu_ref else 0.0
        if i_pinos > 0 and self.mcu_rail:
            out[self.mcu_rail] = out.get(self.mcu_rail, 0.0) + i_pinos
        return out

    # --- ilhas -------------------------------------------------------------------
    def _ilhas(self, fixos: dict[str, float], fontes: list[Source], extra: list | None = None) -> list[_Ilha]:
        pai: dict[str, str] = {}

        def raiz(x: str) -> str:
            while pai.setdefault(x, x) != x:
                pai[x] = pai[pai[x]]
                x = pai[x]
            return x

        todos = [el for els in self.elementos.values() for el in els] + fontes + list(extra or [])
        for el in todos:
            ns = [n for n in _nets_de(el) + ([el.net] if isinstance(el, Source) else []) if n not in fixos]
            for n in ns:
                raiz(n)
            for n in ns[1:]:
                pai[raiz(n)] = raiz(ns[0])
        grupos: dict[str, _Ilha] = {}
        for el in todos:
            ns = [n for n in _nets_de(el) + ([el.net] if isinstance(el, Source) else []) if n not in fixos]
            if not ns:
                continue  # só entre rails (ex.: LED entre +3V3 e GND, sem nós livres)
            ilha = grupos.setdefault(raiz(ns[0]), _Ilha([], []))
            ilha.elementos.append(el)
        for n in list(pai):
            if raiz(n) in grupos:
                grupos[raiz(n)].nos.append(n)
        return list(grupos.values())

    # --- resolver ----------------------------------------------------------------
    def _fechados(self, fechados: dict[str, bool], reles: dict[str, bool] | None = None) -> list[Resistor]:
        """Os interruptores fechados (botões, interruptores, contactos dos relés) como resistências."""
        reles = self.reles if reles is None else reles
        ligado = lambda chave: bool(fechados.get(chave.split(":")[0]))  # noqa: E731 — "SW1:2": o segundo polo
        out = [Resistor(ref, a, b, R_CONTACTO) for ref, (a, b) in self.interruptores.items() if ligado(ref)]
        out += [Resistor(ref, a, b, R_CONTACTO) for ref, (a, b) in self.comutados.items() if not ligado(ref)]
        out += self.ligados
        for ref, c in self.contactos.items():
            out += [Resistor(f"{ref}:{lado}", com, net, R_CONTACTO) for lado, (com, net) in c["lados"].items()
                    if lado.startswith("no") == bool(reles.get(ref))]
        return out

    def sem_energia(self, fechados: dict[str, bool] | None = None) -> list:
        """As peças como um multímetro as vê, com a placa desligada: também as que estão em série na
        alimentação, os relés em repouso (o contacto NC fechado) e os interruptores como estiverem."""
        out = [el for ref, els in self.elementos.items() if ref not in self.originais for el in els]
        out += [el for els in self.originais.values() for el in els]
        out += self._fechados(fechados or {}, {})
        feitas: set[str] = set()
        for lig in self.ligacoes:
            if lig.chave in feitas or lig.chave not in self.passa or lig.tipo not in ("interruptor", "contacto"):
                continue
            feitas.add(lig.chave)
            if lig.interruptor_fechado(fechados) if lig.tipo == "interruptor" else not lig.fecha_com:
                out.append(Resistor(lig.chave, *self.passa[lig.chave]))
        return out

    def _bobinas(self, comps: dict[str, dict]) -> bool:
        """Atualiza o estado dos relés pela tensão na bobina; True se algum mudou."""
        mudou = False
        for ref, c in self.contactos.items():
            v = abs(comps.get(ref, {}).get("i_a") or 0.0) * self._r_bobina(ref)
            antes = self.reles.get(ref, False)
            novo = v >= c["operar_v"] if not antes else v > c["libertar_v"]
            if novo != antes:
                self.reles[ref] = novo
                mudou = True
        return mudou

    def _r_bobina(self, ref: str) -> float:
        el = next((e for e in self.elementos.get(ref, []) if isinstance(e, Resistor)), None)
        return el.r if el is not None else 0.0

    def resolver(self, niveis: dict[int, str | int] | None = None, tensoes: dict[str, float] | None = None,
                 energia=None, fechados: dict[str, bool] | None = None,
                 externas: dict[str, tuple[float, float]] | None = None) -> Solucao:
        """`niveis`: GPIO -> "0", "1" ou "z" (o que faltar fica solto).
        `tensoes`: tensões dos rails neste instante (energia.Estado.tensoes); as que
        faltarem ficam as nominais. `energia`: o energia.Estado, para as correntes dos
        reguladores, fusíveis e do MCU. `fechados`: botão/interruptor -> premido/ligado.
        `externas`: o que está ligado aos conectores e impõe tensão (sinal, potenciómetro,
        botão externo premido): net -> (V, resistência da fonte em Ω).

        Um GPIO com PWM tem a fração do tempo a 1 ("0.25"): a solução é a média das
        situações de cada período (`pwm.situacoes`), que é o que um multímetro mostra.

        Os relés guardam o estado entre chamadas (histerese); quando um muda, a placa
        volta a resolver-se com os contactos novos."""
        partes = pwm.situacoes({g: str(v) for g, v in (niveis or {}).items()})
        with self._lock:
            if energia is not self._cache_energia:  # outro estado da energia: as correntes mudam
                self._cache.clear()
                self._cache_energia = energia
            chave = (_congelar({g: str(v) for g, v in (niveis or {}).items()}), _congelar(tensoes or {}),
                     _congelar(fechados or {}), _congelar(externas or {}), _congelar(self.reles),
                     # As peças só mudam no `construir`; tirar uma à mão (testes) muda a contagem.
                     len(self.elementos), len(self.contactos), len(self.interruptores), len(self.comutados), len(self.gpio_net))
            sol = self._cache.get(chave)
            if sol is not None:
                self.reles = dict(sol.reles)
                return sol
            um = lambda: _media([(w, self._resolver(n, tensoes, energia, fechados or {}, externas or {})) for w, n in partes])  # noqa: E731
            sol = um()
            for _ in range(MAX_ITER_RELES):
                if not self._bobinas(sol.componentes):
                    break
                sol = um()
            sol.reles = dict(self.reles)
            if len(self._cache) >= CACHE_MAX:
                self._cache.clear()
            self._cache[chave] = sol
            return sol

    def _resolver(self, niveis, tensoes, energia, fechados: dict[str, bool], externas: dict) -> Solucao:
        niveis = {g: str(v) for g, v in (niveis or {}).items()}
        fixos = dict(self.rails)
        if tensoes:
            fixos.update({k: v for k, v in tensoes.items() if v is not None})
        v_io = self.drive.get("v", 3.3)
        if self.mcu_rail and self.mcu_rail in fixos:  # o pino a 1 dá a tensão da alimentação do MCU
            v_io = min(v_io, fixos[self.mcu_rail])
        fontes = [Source(f"GPIO{g}", net, v_io * (1 if niveis[g] == "1" else 0), self.drive.get("r", 25.0))
                  for g, net in sorted(self.gpio_net.items()) if niveis.get(g) in ("0", "1") and net not in fixos]
        nets: dict[str, float | None] = {}
        ok_total = True
        ctxs: list[_Ctx] = []
        contactos = self._fechados(fechados)
        de_fora = [Source(f"EXT:{net}", net, v, max(r, 1e-3)) for net, (v, r) in sorted(externas.items()) if net not in fixos]
        gpio_nets = set(self.gpio_net.values())
        rth: dict[str, float] = {}
        for ilha in self._ilhas(fixos, fontes, contactos + de_fora):
            tem_ancora = any(isinstance(el, Source) for el in ilha.elementos) or any(
                n in fixos for el in ilha.elementos for n in _nets_de(el))
            nos = sorted(ilha.nos)
            ctx, ok = solve(ilha.elementos, nos, fixos, {n: self._palpite.get(n, 0.0) for n in ilha.nos})
            ctxs.append(ctx)
            ok_total &= ok
            for n in ilha.nos:
                nets[n] = ctx.v(n) if tem_ancora else None
            alvos = [n for n in nos if n in gpio_nets]
            if alvos and tem_ancora:
                rth.update(_rth(ilha.elementos, nos, fixos, ctx, alvos))
        # Nets que só ligam a peças que não se simulam (condensadores, CIs, pinos de entrada).
        for comp in self.nl.components.values():
            for p in comp.pins.values():
                if p.net and p.net not in nets:
                    nets[p.net] = fixos.get(p.net)
        for n, v in fixos.items():
            nets[n] = v
        rth.update({n: 0.0 for n in gpio_nets if n in fixos})
        if ok_total:  # um palpite de uma solução que não convergiu estragava as seguintes
            self._palpite.update({n: v for n, v in nets.items() if v is not None})
        ctx_global = _Ctx({}, {**{n: (v or 0.0) for n, v in nets.items()}}, [])
        comps = self._componentes(nets, ctx_global, fontes, energia)
        for el in contactos:  # corrente no botão/interruptor/contacto fechado
            ref = el.ref.split(":")[0]
            d = comps.setdefault(ref, {"pinos": {}})
            i = el.corrente(ctx_global)
            if ref in self.contactos:
                d["i_contacto_a"] = max(i, d.get("i_contacto_a", 0.0), key=abs)  # com dois polos, o que leva mais
                d["p_w"] = d.get("p_w", 0.0) + i * i * el.r
            else:
                d.update(i_a=i, p_w=i * i * el.r)
        todos = [el for els in self.elementos.values() for el in els] + contactos
        i_rails = {n: i for n, i in correntes_rails(todos, ctx_global).items() if n in fixos}
        return Solucao(nets, comps, fixos, ok_total, i_rails=i_rails, rth=rth)

    def _componentes(self, nets, c: _Ctx, fontes: list[Source], energia) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for comp in self.nl.components.values():
            out[comp.ref] = {"pinos": {num: nets.get(p.net) if p.net else None for num, p in comp.pins.items()}}
        for ref, els in self.elementos.items():
            d = out.setdefault(ref, {"pinos": {}})
            p_w, i_a = 0.0, None
            if diodos := [abs(el.corrente(c)) for el in els if isinstance(el, Diode)]:
                d["i_diodo_a"] = max(diodos)
            for el in els:
                if isinstance(el, Resistor):
                    i = el.corrente(c)
                    p_w += i * i * el.r
                    i_a = i
                elif isinstance(el, FonteCorrente):
                    i_a = el.corrente(c)
                    p_w += i_a * (c.v(el.a) - c.v(el.b))
                elif isinstance(el, Diode):
                    i = el.corrente(c)
                    p_w += max(i * (c.v(el.a) - c.v(el.k)), 0.0)
                    i_a = i if i_a is None else i_a
                elif isinstance(el, BJT):
                    ic, ib = el.correntes(c)
                    if el.inj is not None:  # a corrente que a luz põe no coletor (Ic = CTR·If)
                        ic += el.inj[1] / el.beta * max(el.inj[0].corrente(c), 0.0)
                    vce, vbe = c.v(el.c) - c.v(el.e), c.v(el.b) - c.v(el.e)
                    p_w += abs(ic * vce) + (abs(ib * vbe) if el.inj is None else 0.0)
                    nome = el.ref.split(":")[-1] if ":" in el.ref else None
                    if nome == "q":
                        d["ic_a"] = abs(ic)
                    else:
                        d.setdefault("unidades", {})[el.ref] = {"ic_a": abs(ic), "ib_a": abs(ib), "vce_v": abs(vce)}
                        if len(els) == 1:
                            d.update(ic_a=abs(ic), ib_a=abs(ib), vce_v=abs(vce))
                elif isinstance(el, Mosfet):
                    i = el.corrente(c)
                    p_w += abs(i * (c.v(el.d) - c.v(el.s)))
                    d["id_a"] = max(abs(i), d.get("id_a", 0.0))
            if i_a is not None:
                d["i_a"] = i_a
            d["p_w"] = p_w
        # As peças em série na alimentação: a corrente é a que passa para o rail a jusante.
        passagens = getattr(energia, "passagens", None) or {}
        for chave, (a, b, r) in self.passa.items():
            ref = chave.split(":")[0]
            i, d = passagens.get(chave, 0.0), out.setdefault(ref, {"pinos": {}})
            # Sem resistência na ficha (díodo, transístor), a queda é a que há entre os dois lados.
            p = i * i * r if r else i * abs(c.v(a) - c.v(b))
            campo = "i_contacto_a" if ref in self.contactos else "i_a"  # num relé, a bobina conta à parte
            if i or campo not in d:  # um comutador tem dois lados: a corrente é a do que está fechado
                d[campo] = i
            d["p_w"] = d.get("p_w", 0.0) + p
        regs = getattr(energia, "reguladores", None) or {}
        for ref in self.reguladores:
            if ref in regs:
                g = regs[ref]
                out.setdefault(ref, {"pinos": {}}).update(i_a=g["corrente_ma"] / 1000, p_w=g["potencia_w"])
        if self.mcu_ref:
            d = out.setdefault(self.mcu_ref, {"pinos": {}})
            v = c.v(self.mcu_rail) if self.mcu_rail else 0.0
            i_pinos = sum(max(f.corrente(c), 0.0) for f in fontes)
            i_mcu = self.i_mcu if not getattr(energia, "brownout", False) else 0.0
            # O chip dissipa o seu consumo; a corrente que os pinos dão às cargas só a queda no driver.
            d.update(i_a=i_mcu, p_w=v * i_mcu + sum(f.corrente(c) ** 2 * f.r for f in fontes), i_pinos_a=i_pinos)
            d["gpios"] = {f.ref: {"i_a": f.corrente(c), "v": c.v(f.net)} for f in fontes}
        return out


def construir(nl: Netlist, bib: Biblioteca, amb: Ambiente, rails: dict[str, float]) -> PlacaDC:
    return PlacaDC.construir(nl, bib, amb, rails)


# --- pinos do MCU acima do máximo --------------------------------------------------

# Corrente que o circuito mete num pino acima do máximo: a partir de quanto é um erro ou só um
# aviso. Menos do que isto é a fuga de um LED ou de uma junção (o pino solto nem chega lá).
I_PINO_ERRO_A, I_PINO_AVISO_A = 100e-6, 10e-6
R_PINO_OHM = 10.0  # do pino preso ao máximo, para medir a corrente que lá entra
R_EXTERNA_OHM = 100.0  # sinal analógico num conector (sim.R_FONTE_EXTERNA_OHM)


def _ma(i: float) -> str:
    """0.0014 -> '1,4 mA', 14e-6 -> '14 µA'."""
    return (f"{i * 1e3:.2g} mA" if i >= 0.95e-4 else f"{i * 1e6:.2g} µA").replace(".", ",")


# Pinos de strapping no arranque: pull interno do chip (1 para cima, 0 para baixo), o nível que estraga o arranque,
# a gravidade e o que acontece (datasheets do ESP32 e do ESP32-S3, "Strapping Pins"; R_PU/R_PD = 45 kΩ típ.).
R_PULL_STRAP_OHM = 45e3
_PROGRAMACAO = "o chip fica no modo de programação e o firmware não corre"
_STRAPPING = {
    "esp32": {0: (1, 0, "erro", _PROGRAMACAO),
              12: (0, 1, "erro", "o chip dá 1,8 V à flash (MTDI) e um módulo com flash de 3,3 V, como o WROOM-32, não arranca (a não "
                                 "ser que tenha a tensão gravada no eFuse)"),
              15: (1, 0, "info", "o arranque da ROM não escreve na porta série")},
    "esp32s3": {0: (1, 0, "erro", _PROGRAMACAO),
                45: (0, 1, "aviso", "o chip dá 1,8 V à flash e, se o módulo não tiver a tensão gravada no eFuse, uma flash de 3,3 V não arranca")},
}


def avisos_strapping(placa: PlacaDC, amb: Ambiente) -> list[Aviso]:
    """Pinos de strapping que o circuito da placa põe no nível errado quando o chip sai do reset (com o pull
    interno do pino, os botões soltos e as saídas em entrada). O QEMU não lê estes pinos: arranca sempre."""
    out = []
    regras = _STRAPPING.get(amb.mcu.familia, {}) if amb.mcu is not None else {}
    reles, palpite = dict(placa.reles), dict(placa._palpite)
    try:
        for g, (pull, mau, gravidade, efeito) in regras.items():
            net, vio = placa.gpio_net.get(g), placa.drive.get("v", 3.3)
            if not net:
                continue
            externas = {} if net in placa.rails else {net: (vio * pull, R_PULL_STRAP_OHM)}
            v = placa.resolver({}, externas=externas).nets.get(net)
            if v is None:
                continue
            nivel = 1 if v >= 0.75 * vio else 0 if v <= 0.25 * vio else None
            if nivel == 1 - mau:
                continue
            pecas = sorted({c.ref for c, _ in placa.nl.members(net)} - {placa.mcu_ref}, key=_natural)
            onde = f"o GPIO{g} do {placa.mcu_ref} fica a {_vg(round(v, 2))} no arranque ({', '.join(pecas[:5])})"
            if nivel is None:
                if gravidade != "info":
                    out.append(Aviso("aviso", f"Pino de strapping: {onde}, entre o 0 e o 1: o modo de arranque fica ao acaso.", [placa.mcu_ref, *pecas], "strapping"))
            else:
                out.append(Aviso(gravidade, f"Pino de strapping: {onde}: {efeito}.", [placa.mcu_ref, *pecas], "strapping"))
    finally:
        placa.reles, placa._palpite = reles, palpite
    return out


# O que se compara com o máximo da ficha: (campo da solução, máximo no `eletrico`, como se diz).
_MAXIMOS = (("i_diodo_a", "if_max_a", "no {}"), ("ic_a", "ic_max_a", "no coletor"), ("id_a", "id_max_a", "no dreno"))


def avisos_correntes(placa: PlacaDC, amb: Ambiente, bib: Biblioteca, comandos: dict | None = None) -> list[Aviso]:
    """LEDs, díodos e transístores com mais corrente do que o máximo da ficha: a placa em repouso, com cada saída
    do MCU a 0 e a 1, com cada botão ou interruptor fechado e com todas as saídas ligadas. Uma ficha sem o máximo
    (as genéricas) não se verifica."""
    limites = {}
    for ref in {k.split(":")[0] for k in (*placa.elementos, *placa.originais)}:
        r = bib.identificar(placa.nl.components[ref])
        for campo, chave, onde in _MAXIMOS:
            if r is not None and (maximo := r.limite(chave)):
                limites.setdefault(ref, []).append((campo, maximo, onde.format("LED" if r.tipo in ("led", "opto") else "díodo")))
    if not limites:
        return []
    gpios = {p.gpio for p in amb.perifericos if p.gpio >= 0 and p.tipo in ("led", "rele", "carga", "sinal")}
    gpios |= {c for cs in (comandos or {}).values() for c in cs if isinstance(c, int)}
    gpios = sorted(gpios & set(placa.gpio_net))
    estados = [("", {}, {})] + [(f" com o GPIO{g} a {n}", {g: str(n)}, {}) for g in gpios for n in (0, 1)]
    estados += [(f" com o {ref} fechado", {}, {ref: True}) for ref in placa.refs_interruptores()]
    piores: dict[tuple[str, str], tuple] = {}
    reles, palpite = dict(placa.reles), dict(placa._palpite)

    def ver(quando: str, niveis: dict, fechados: dict, est=None) -> None:
        sol = placa.resolver(niveis, est.tensoes if est else None, est, fechados)
        for ref, lista in limites.items():
            d = sol.componentes.get(ref, {})
            for campo, maximo, onde in lista:
                valores = [(ref, d.get(campo))] + [(n, u.get(campo)) for n, u in (d.get("unidades") or {}).items()]
                if campo != "ic_a" and ref in {k.split(":")[0] for k in placa.passa}:  # em série na alimentação
                    valores.append((ref, d.get("i_a")))
                for nome, i in valores:
                    # Só conta outra situação se for claramente pior: a primeira diz-se sem mais nada.
                    if i is not None and abs(i) > maximo * 1.001 and abs(i) > 1.05 * piores.get((nome.split(".")[0], campo), (0, 0))[1]:
                        piores[nome.split(".")[0], campo] = (nome, abs(i), maximo, onde, quando)

    try:
        for quando, niveis, fechados in estados:
            placa.reles, placa._palpite = dict(reles), dict(palpite)
            ver(quando, niveis, fechados)
        if amb.energia is not None:
            with amb.energia.tudo_ligado():
                est = amb.energia.passo({})
            ver(" com a alimentação toda ligada", {}, {}, est)
    finally:
        placa.reles, placa._palpite = reles, palpite
    return [Aviso("erro", f"{nome}: passam {_ma3(i)} {onde}{quando}, acima do máximo ({_ma3(maximo)}).", [nome.split(".")[0]], "eletrico")
            for (_, _), (nome, i, maximo, onde, quando) in sorted(piores.items(), key=lambda x: _natural(x[0][0]))]


def _ma3(i: float) -> str:
    return (f"{i:.2f} A" if i >= 1 else f"{i * 1e3:.1f} mA").replace(".", ",")


def avisos_pinos(placa: PlacaDC, amb: Ambiente) -> list[Aviso]:
    """GPIOs que o circuito leva acima do máximo do pino (`v_max_pino_v` da ficha) com o pino em
    entrada, como fica no arranque: pull-up a 5 V, divisor sem a resistência de baixo, botão ao +5V.

    Acima desse máximo o díodo de proteção do pino conduz para a alimentação do chip: o que conta
    é a corrente que o circuito lá mete com o pino preso ao máximo. Experimenta-se a placa em
    repouso, com cada botão ou interruptor fechado e com cada entrada analógica no máximo dela.
    Os pinos ligados diretamente a um rail são do `eletrico.sobretensoes`."""
    v_max = placa.drive.get("v_max")
    if amb.mcu is None or not v_max:
        return []
    estados: list[tuple[str, dict, dict]] = [("", {}, {})]
    estados += [(f" com o {ref} fechado", {ref: True}, {}) for ref in placa.refs_interruptores()]
    for p in amb.perifericos:
        ref, _, num = (p.conector or "").partition(".")
        pino = placa.nl.components[ref].pins.get(num) if ref in placa.nl.components else None
        if p.tipo == "analogico" and pino is not None and pino.net:
            v = float(p.detalhes.get("tensao_max_v", 0.0))
            estados.append((f" com {_vg(v)} no {p.conector}", {}, {pino.net: (v, R_EXTERNA_OHM)}))
    guardado = dict(placa.reles), dict(placa._palpite)
    out: dict[int, Aviso] = {}
    try:
        for quando, fechados, externas in estados:
            sol = placa.resolver({}, fechados=fechados, externas=externas)
            for g, net in sorted(placa.gpio_net.items()):
                v = sol.nets.get(net)
                if net in placa.rails or v is None or v <= v_max + 1e-6 or (g in out and out[g].gravidade == "erro"):
                    continue
                if net in externas:
                    i = (externas[net][0] - v_max) / R_EXTERNA_OHM
                else:
                    preso = placa.resolver({}, fechados=fechados, externas={**externas, net: (v_max, R_PINO_OHM)})
                    i = ((preso.nets.get(net) or v_max) - v_max) / R_PINO_OHM
                if i < I_PINO_AVISO_A or (g in out and i < I_PINO_ERRO_A):
                    continue
                pecas = sorted({c.ref for c, _ in placa.nl.members(net)} - {placa.mcu_ref})
                destroi = i > placa.drive.get("i_max", 0.04)
                quanto = "sem nada que limite a corrente no pino." + _DESTRUIDO if destroi else (
                    f"entram {_ma(i)} pelo díodo de proteção do pino, que o chip não admite. "
                    "Pode estragar o pino; a simulação continua como se aguentasse.")
                out[g] = Aviso(
                    "erro" if i >= I_PINO_ERRO_A else "aviso",
                    f"Sobretensão: o GPIO{g} do {placa.mcu_ref} fica a {_vg(round(v, 2))} com o pino em entrada{quando} "
                    f"(net {net.lstrip('/')}: {', '.join(pecas)}), acima do máximo de um pino ({_vg(v_max)}); {quanto}",
                    [placa.mcu_ref, *pecas], "sobretensao")
    finally:
        placa.reles, placa._palpite = guardado
    return [out[g] for g in sorted(out)]
