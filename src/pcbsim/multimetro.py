"""Multímetro: V, A, Ω, continuidade e díodo, sobre a solução DC da placa (dc.py).

As pontas põem-se num pino ("R1.1", "U1.25") ou numa net ("+3V3", "/LED_STATUS").
A preta fica na massa se não for dada.

- V: diferença de tensão entre as pontas. Com a placa a correr no ngspice é a média das
  tensões dele nesses pads (com a queda nas pistas); senão, a da solução DC, com o estado dos
  GPIOs desse instante. Uma net flutuante dá «—».
- A: corrente que passa numa peça (como um multímetro em série com ela).
- Ω, continuidade e díodo: como um multímetro real, com a placa **sem energia**: o
  aparelho injeta uma corrente de teste entre as pontas e mede a tensão. Díodos e
  transístores conduzem (ou não) como na realidade; condensadores ficam abertos. Entre dois
  pads da mesma net, é a resistência do cobre (`pistas.py`).

Não precisa do QEMU nem da IA.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from .dc import PlacaDC, Solucao
from .eletrico import Source, solve
from .nomes import e_massa

OL_OHM = 40e6  # acima disto o visor mostra OL (escala máxima de um multímetro comum)
V_OHM = 0.5  # tensão em aberto da escala de Ω (não chega para acender díodos de silício)
R_OHM_INT = 1e3  # resistência interna da escala de Ω (só limita a corrente; a medida é V/I)
I_DIODO = 1e-3  # corrente de teste da escala de díodo
V_DIODO_MAX = 3.0  # tensão em aberto da escala de díodo
LIMIAR_BIP = 30.0  # continuidade: apita abaixo disto (Ω)
V_SOLTA = 1e-3  # abaixo disto, uma net que a solução DC dá como solta não tem carga nenhuma a segurá-la

MODOS = ("v", "a", "ohm", "continuidade", "diodo")


class ErroMedida(ValueError):
    pass


@dataclass
class Medida:
    modo: str
    valor: float | None  # None = sem leitura (flutuante ou OL)
    unidade: str
    texto: str  # o que o visor mostra (PT-PT, vírgula decimal)
    vermelha: str = ""  # net onde está a ponta vermelha
    preta: str = ""
    ref: str = ""
    bip: bool = False
    nota: str = ""

    def para_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("modo", "valor", "unidade", "texto", "vermelha", "preta", "ref", "bip", "nota")}


def net_de(placa: PlacaDC, alvo: str) -> str:
    """'R1.1' -> net do pino 1 do R1; '+3V3' -> '+3V3'. Erro se não existir."""
    alvo = (alvo or "").strip()
    if not alvo:
        raise ErroMedida("Falta dizer onde está a ponta.")
    nets = {p.net for c in placa.nl.components.values() for p in c.pins.values() if p.net}
    if alvo in nets:
        return alvo
    if "/" + alvo in nets:
        return "/" + alvo
    if "." in alvo:
        ref, pino = alvo.rsplit(".", 1)
        comp = placa.nl.components.get(ref)
        if comp is not None:
            p = comp.pins.get(pino) or comp.pin_by_name(pino)
            if p is None:
                raise ErroMedida(f"O {ref} não tem o pino {pino} no esquemático (um pad só de fixação não se mede).")
            if not p.net:
                raise ErroMedida(f"O pino {alvo} não está ligado a nada no cobre.")
            return p.net
    raise ErroMedida(f"Não encontro «{alvo}» na placa (usa REF.pino, ex.: R1.1, ou o nome de uma net).")


def massa(placa: PlacaDC) -> str:
    """A massa da placa; se houver mais do que uma (GND, GNDA), a que tem mais pinos."""
    pinos = Counter(p.net for c in placa.nl.components.values() for p in c.pins.values() if p.net and e_massa(p.net))
    if not pinos:
        raise ErroMedida("A placa não tem massa (GND) para a ponta preta.")
    return max(sorted(pinos), key=pinos.get)


def _num(x: float, casas: int) -> str:
    s = f"{x:.{casas}f}"
    if s.startswith("-") and float(s) == 0:  # -0,0 µA: um resto numérico, não um sinal
        s = s[1:]
    return s.replace(".", ",")


def formatar(valor: float | None, unidade: str) -> str:
    """Escala automática, como um multímetro: 4 algarismos."""
    if valor is None:
        return "OL" if unidade == "Ω" else "—"
    a = abs(valor)
    if unidade == "Ω":
        if 0 < a < 0.01:
            return f"{_num(valor * 1e3, 2)} mΩ"
        for lim, div, pre in ((999.5, 1, ""), (999.5e3, 1e3, "k"), (float("inf"), 1e6, "M")):
            if a < lim:
                v = valor / div
                return f"{_num(v, 3 if abs(v) < 1 and not pre else 2 if abs(v) < 10 else 1 if abs(v) < 100 else 0)} {pre}Ω"
    if unidade == "A":
        if a < 1e-3:
            return f"{_num(valor * 1e6, 1)} µA"
        if a < 1:
            return f"{_num(valor * 1e3, 2 if a < 0.1 else 1)} mA"
        return f"{_num(valor, 3)} A"
    if unidade == "V":
        if a < 1:
            return f"{_num(valor * 1e3, 1)} mV"
        return f"{_num(valor, 3 if a < 10 else 2)} V"
    return f"{_num(valor, 3)} {unidade}"


# --- V e A (placa com energia) --------------------------------------------------------


def _ponto(placa: PlacaDC, net: str, alvo: str | None) -> str:
    """A ponta para o ngspice: a net, ou o pad onde ela está ("+3V3@U2.2")."""
    ref, _, num = (alvo or "").strip().rpartition(".")
    comp = placa.nl.components.get(ref)
    p = (comp.pins.get(num) or comp.pin_by_name(num)) if comp is not None else None
    return f"{net}@{ref}.{p.number}" if p is not None and p.net == net else net


def tensao(sol: Solucao, placa: PlacaDC, vermelha: str, preta: str | None = None, ler=None) -> Medida:
    """`ler` (`Simulacao.tensao_no_ngspice`): a tensão de um pad com a placa a correr no ngspice, ou None."""
    nv = net_de(placa, vermelha)
    np_ = net_de(placa, preta) if preta else massa(placa)
    a, b = sol.tensao(nv), sol.tensao(np_)
    if ler is not None:
        x, y = ler(_ponto(placa, nv, vermelha)), ler(_ponto(placa, np_, preta))
        # Uma net solta fica a 0 V no ngspice (as fugas): aí vale a solução DC, que a dá como flutuante.
        # Só com uma das pontas solta, conta a tensão que essa net tem no ngspice: a diferença para
        # um rail era sempre a do rail (−5 V entre uma net solta e os +5 V).
        if x is not None and y is not None:
            soltas = [v for v, dc in ((x, a), (y, b)) if dc is None]
            segura = abs(x - y) if len(soltas) == 2 else abs(soltas[0]) if soltas else None
        else:
            segura = 0.0
        if segura is None or segura > V_SOLTA:
            return Medida("v", x - y, "V", formatar(x - y, "V"), nv, np_)
    if a is None or b is None:
        solta = nv if a is None else np_
        return Medida("v", None, "V", "—", nv, np_, nota=f"A net {solta.lstrip('/')} está flutuante (não liga a nenhuma alimentação nem a um pino com nível).")
    v = a - b
    return Medida("v", v, "V", formatar(v, "V"), nv, np_)


def corrente(sol: Solucao, ref: str) -> Medida:
    ref = (ref or "").strip().split(".")[0]
    c = sol.componentes.get(ref)
    if c is None:
        raise ErroMedida(f"Não há nenhuma peça {ref} na placa.")
    for chave in ("i_a", "ic_a", "id_a"):
        if chave in c:
            i = float(c[chave])
            nota = "corrente de coletor" if chave == "ic_a" else "corrente de dreno" if chave == "id_a" else ""
            return Medida("a", i, "A", formatar(i, "A"), ref=ref, nota=nota)
    return Medida("a", None, "A", "—", ref=ref, nota=f"O {ref} não entra na simulação elétrica (sem ficha ou sem modelo de corrente).")


# --- Ω, continuidade e díodo (placa sem energia) ----------------------------------------


def _sem_energia(placa: PlacaDC, nv: str, np_: str, fonte: Source, fechados: dict[str, bool] | None):
    """Resolve a placa desligada com o aparelho entre as pontas. Devolve (V entre as pontas, I)."""
    elementos = [*placa.sem_energia(fechados), fonte]
    fixos = {np_: 0.0}
    # Só o que está ligado à ponta vermelha conta (o resto não muda a medida).
    pai: dict[str, str] = {}

    def raiz(x):
        while pai.setdefault(x, x) != x:
            pai[x] = pai[pai[x]]
            x = pai[x]
        return x

    from .dc import _nets_de

    def nets(el):
        return _nets_de(el) + ([el.net] if isinstance(el, Source) else [])

    for el in elementos:
        ns = [n for n in nets(el) if n not in fixos]
        for n in ns[1:]:
            pai[raiz(n)] = raiz(ns[0])
        for n in ns:
            raiz(n)
    alvo = raiz(nv)
    usados = [el for el in elementos if any(n not in fixos and raiz(n) == alvo for n in nets(el))]
    nos = sorted({n for el in usados for n in nets(el) if n not in fixos})
    ctx, ok = solve(usados, nos, fixos)
    return ctx.v(nv), fonte.corrente(ctx), ok


def resistencia(placa: PlacaDC, vermelha: str, preta: str | None = None, modo: str = "ohm",
                fechados: dict[str, bool] | None = None, redes=None) -> Medida:
    """`redes` (`Quedas.redes`): a resistência do cobre de cada net, para dois pads da mesma."""
    nv = net_de(placa, vermelha)
    np_ = net_de(placa, preta) if preta else massa(placa)
    nota = "Medido com a placa sem energia."
    if nv == np_:
        r = 0.0
        rede = (redes or {}).get(nv)
        pads = [tuple(_ponto(placa, nv, x).rpartition("@")[2].rpartition(".")[::2]) for x in (vermelha, preta)]
        if rede is not None and all(p in rede.indice for p in pads):
            r, nota = rede.resistencia(*pads), "Resistência do cobre entre os dois pads."
    else:
        v, i, _ = _sem_energia(placa, nv, np_, Source("multimetro", nv, V_OHM, R_OHM_INT), fechados)
        r = v / i if i > 1e-15 else float("inf")
        if r > OL_OHM:
            r = None
    bip = r is not None and r < LIMIAR_BIP
    if modo == "continuidade":
        return Medida("continuidade", r, "Ω", formatar(r, "Ω") if r is not None and r < 1e3 else "OL", nv, np_, bip=bip, nota=nota)
    return Medida("ohm", r, "Ω", formatar(r, "Ω"), nv, np_, bip=False, nota=nota)


def diodo(placa: PlacaDC, vermelha: str, preta: str | None = None, fechados: dict[str, bool] | None = None) -> Medida:
    nv = net_de(placa, vermelha)
    np_ = net_de(placa, preta) if preta else massa(placa)
    if nv == np_:
        return Medida("diodo", 0.0, "V", formatar(0.0, "V"), nv, np_, bip=True)
    # Fonte de corrente de ~1 mA (tensão alta com resistência grande), limitada no fim a 3 V.
    v, _, _ = _sem_energia(placa, nv, np_, Source("multimetro", nv, 1000.0, 1000.0 / I_DIODO), fechados)
    v = min(v, V_DIODO_MAX)
    if v >= V_DIODO_MAX - 1e-3:
        return Medida("diodo", None, "V", "OL", nv, np_, nota="Não conduz no sentido da ponta vermelha para a preta.")
    return Medida("diodo", v, "V", formatar(v, "V"), nv, np_, bip=v < 0.05, nota="Queda de tensão com 1 mA, placa sem energia.")


def medir(placa: PlacaDC, sol: Solucao | None, modo: str, vermelha: str = "", preta: str | None = None, ref: str = "",
          fechados: dict[str, bool] | None = None, ler=None, redes=None) -> Medida:
    """`fechados`: botão/interruptor -> premido/ligado (em Ω, continuidade e díodo; em V e A já vêm na solução).
    `ler`: a tensão no ngspice (`tensao`); `redes`: a resistência das pistas (`resistencia`)."""
    modo = (modo or "v").lower()
    if modo not in MODOS:
        raise ErroMedida(f"Modo desconhecido: {modo} (usa {', '.join(MODOS)}).")
    if modo == "v":
        if sol is None:
            raise ErroMedida("Sem solução DC da placa.")
        return tensao(sol, placa, vermelha, preta, ler)
    if modo == "a":
        if sol is None:
            raise ErroMedida("Sem solução DC da placa.")
        return corrente(sol, ref or vermelha)
    if modo == "diodo":
        return diodo(placa, vermelha, preta, fechados)
    return resistencia(placa, vermelha, preta, modo, fechados, redes)
