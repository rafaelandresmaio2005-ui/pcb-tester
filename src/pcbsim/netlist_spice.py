"""Netlist SPICE da placa a partir do cobre, para o ngspice (`spice.py`).

As ligações são as que a simulação usa (as do cobre da PCB quando há .kicad_pcb), por
isso uma pista em falta também falta aqui. Cada peça entra assim, por esta ordem:

1. **Campos `Sim.*` do KiCad** no esquemático (`Sim.Device`, `Sim.Type`, `Sim.Params`,
   `Sim.Pins`, `Sim.Library`, `Sim.Name`; `Sim.Enable = 0` tira-a da simulação);
2. **Modelo do fabricante** na ficha da biblioteca (`[peca.spice]`: `ficheiro` com o
   `.lib`/`.mod`, `modelo` com o nome do `.model`/`.subckt`, `pinos` com os papéis da
   ficha pela ordem do modelo);
3. **Modelo pelo tipo** da ficha, com os números da datasheet que o resto do pcbsim já
   usa (Vf, hFE, Vgs(th), Rds(on), CTR, bobina e contactos do relé, regulador).

As peças que não se sabe simular (CIs sem modelo, cristais...) ficam de fora e são
listadas. O MCU entra pelos GPIO: cada saída é uma fonte com a resistência do pino
(`dc` com o nível, ou `external` para a co-simulação, em que a libngspice pede a tensão
a cada passo); as entradas são alta impedância (`.option rshunt` evita nós soltos). Na
co-simulação, o MCU também gasta: a corrente dele e a que os pinos a 1 dão saem da net que o
alimenta, e o nível alto de um pino é a tensão que essa net tem nesse instante.

O que está fora da placa e troca corrente com ela também cabe aqui (só na co-simulação):
as cargas das saídas com transístor (`cargas`) e o sistema de tração (`tracao`, `precarga.py`).

Não chama a IA. Formato do `[peca.spice]` em `biblioteca/LEIA-ME.md`.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import alimentacao
from .biblioteca import Biblioteca, Reconhecido, nao_montado, textos_valor, valor_de, valor_si
from .board import cor_do_led
from .energia import V_MASSA_MAX, Comando, Fonte, Ligacao
from .eletrico import _elements, zener
from .netlist import Component, Netlist
from .nomes import e_massa
from .pistas import RedeNet

VT = 0.025852
R_CONTACTO = 0.05
# Um contacto aberto e cada nó à massa: com 100 vezes mais no contacto, uma net que só chega a um
# contacto aberto fica perto de 0 V, e não à tensão do outro lado dele.
R_ABERTO = 1e12
RSHUNT = 1e10
T_BOBINA_S = 1e-3  # filtro da tensão na bobina de um relé (suposto: um relé pequeno leva 5 a 10 ms a fechar)
R_ISOL_TS = 1e11  # Ω: contacto de um relé de alta tensão aberto (suposto; com 1 GΩ o veículo via 0,9 V)
R_PULL_MCU = 45e3  # pull-up e pull-down internos (ESP32-S3 Datasheet v2.2, tabela 5-4: 45 kΩ típ.)
T_ARRANQUE_BUCK_S = 1e-3  # arranque suave de um regulador comutado cuja ficha não o diz (suposto)
R_FUGA = 1e9  # um GPIO em entrada ou um conector sem nada ligado, à massa
R_ENTRADA_REG = 1e7  # entrada e saída de um regulador à massa dele: sem tensão, não ficam soltas
R_ISOLADA = 1e6  # a massa de um lado isolado à da placa: é o zero desse lado, como na solução DC (sem malha não passa corrente)
R_EN = 1e8  # um EN solto vai para onde a datasheet diz, sem mexer num divisor que lá esteja
HISTERESE_EN_V = 0.01
R_BASE_OPTO = 1e8  # base do fototransístor ao emissor: às escuras fica desligado (fuga ~0)
TOL_PISTAS_V = 1e-4  # dois pads ficam no mesmo nó se a maior corrente da net faz cair menos do que isto entre eles
R_PISTA_MIN = 1e-5  # Ω
# Modelos comportamentais dos tipos temporizador, ampop, comparador, logica e flipflop (CIs sem
# modelo do fabricante): um .lib do pcbsim, incluído quando a placa tem uma destas peças.
MODELOS_PCBSIM = Path(__file__).resolve().parent / "biblioteca" / "modelos" / "pcbsim.lib"
FUNCOES_LOGICAS = {
    "nand": "1-{a}", "and": "{a}", "nor": "1-{o}", "or": "{o}", "xor": "{x}", "xnor": "1-{x}",
    "not": "1-V({e0})", "inversor": "1-V({e0})", "buf": "V({e0})", "buffer": "V({e0})",
}


@dataclass
class NetlistSpice:
    texto: str
    nos: dict[str, str]  # net da placa -> nó SPICE
    omitidos: dict[str, str] = field(default_factory=dict)  # ref -> porquê
    origem: dict[str, str] = field(default_factory=dict)  # ref -> "Sim.*" | "fabricante" | "ficha"
    controlos: dict[str, str] = field(default_factory=dict)  # botão/interruptor -> fonte que o comanda
    gpios: dict[int, str] = field(default_factory=dict)  # GPIO -> fonte do pino
    externas: dict[str, str] = field(default_factory=dict)  # net -> fonte de um conector (só com `externo`)
    avisos: list[str] = field(default_factory=list)
    no_circuito: set[str] | None = None  # nós (minúsculas) que aparecem nos elementos da netlist
    rigidas: set[str] = field(default_factory=set)  # nets com uma fonte de tensão ideal (rails, saídas de reguladores)
    recorte: set[str] | None = None  # só o pedaço ligado a estas nets (`recortar`); None = a placa inteira
    # Com `amperimetros`: LED -> vetor da corrente (fonte de 0 V em série com o LED, "vam_d1#branch").
    amperimetros: dict[str, str] = field(default_factory=dict)
    # Relé -> (nó do lado A da bobina, nó do lado B, tensão de operar, tensão de libertar) (V).
    bobinas: dict[str, tuple[str, str, float, float]] = field(default_factory=dict)
    comandos: dict[str, str] = field(default_factory=dict)  # relé -> nó com a tensão da bobina filtrada (com MCU)
    # Rail -> vetor da corrente da fonte ou do regulador que o alimenta ("vj1#branch", "bu2#branch":
    # negativa quando dá corrente). A corrente à entrada de um regulador não entra na da fonte dele.
    rails_fonte: dict[str, str] = field(default_factory=dict)
    fontes: dict[str, tuple[str, float]] = field(default_factory=dict)  # net -> (fonte de alimentação, V)
    fechados: dict[str, bool] = field(default_factory=dict)  # como começa cada botão/interruptor de `controlos`
    externo: bool = False  # o que muda são fontes `external` (co-simulação)
    # Nets em que manda a saída de um CI que só o ngspice corre -> resistência da saída (Ω).
    saidas_ci: dict[str, float] = field(default_factory=dict)
    mcu: str = ""  # fonte `external` da corrente que o MCU gasta (A), na net `mcu_net`
    mcu_net: str = ""
    pulls: dict[int, str] = field(default_factory=dict)  # GPIO -> fonte do pull interno (1 = up, -1 = down, 0 = nenhum)
    so_pull: set[int] = field(default_factory=set)  # GPIO em cuja net só há resistências a um rail ou à massa (`_so_pull`)
    cargas: dict[str, tuple[float, float]] = field(default_factory=dict)  # net de uma saída -> (V, Ω) da carga de fora
    tracao: dict = field(default_factory=dict)  # sistema de tração dentro do circuito (`_tracao`)
    # Com a resistência das pistas, uma net são vários nós: (ref, pad) -> nó. O `nos` tem o que a representa.
    nos_pino: dict[tuple[str, str], str] = field(default_factory=dict)

    def no(self, net: str) -> str:
        """O nó de uma net, ou o de um pad dela ("+3V3@U2.2", as pontas dos instrumentos)."""
        if net not in self.nos and "@" in net:
            base, _, pad = net.rpartition("@")
            ref, _, num = pad.rpartition(".")
            return self.nos_pino.get((ref, num)) or self.no(base)
        return self.nos.get(net, _no(net))

    def no_pino(self, ref: str, pad: str, net: str) -> str:
        """O nó do pad `pad` da peça `ref`, que está nesta net."""
        return self.nos_pino.get((ref, pad)) or self.no(net)

    def tem(self, net: str) -> bool:
        """A net está no circuito (alguma peça com modelo SPICE liga a ela)?

        Sem isto, uma net que só liga a peças omitidas não existe para o ngspice e o
        osciloscópio ficava sem amostras, sem dizer porquê."""
        no = self.no(net).lower()
        if no == "0":
            return True
        if self.no_circuito is None:
            self.no_circuito = _nos_usados(self.texto)
        return no in self.no_circuito


def _nos_usados(texto: str) -> set[str]:
    """Os nomes que aparecem nas linhas de elementos (por excesso: também apanha valores e
    nomes de modelos, o que só faz uma net parecer presente, como antes)."""
    out: set[str] = set()
    for linha in texto.splitlines():
        t = linha.split()
        if not t or t[0][0] in "*.+":
            continue
        out.update(x.lower() for x in t[1:])
    return out


def _no(net: str) -> str:
    """Nome de nó SPICE para uma net: a massa é 0, o resto só com letras, números e _."""
    if e_massa(net):
        return "0"
    n = re.sub(r"[^A-Za-z0-9_]+", "_", net.lstrip("/")).strip("_") or "n"
    return n if n[0].isalpha() else "n" + n


DESLIGADO_V = -1e4  # valor de uma fonte external de GPIO/conector desligada (pino em entrada)
# Na netlist ficam `DC 0 EXTERNAL`: a libngspice soma o valor da netlist ao que a função devolve.


def _puxar(nome: str, no: str, ctl: str, r_ohm: float, alvo: str = "", solto: str = "", massa: str = "0") -> str:
    """Fonte de corrente que puxa `no` para V(`ctl`) (ou para a expressão `alvo`) por `r_ohm`; com `ctl`
    desligado fica a corrente `solto`, ou só uma fuga de R_FUGA à massa (a net nunca fica sem caminho DC).
    `massa`: o nó por onde a corrente volta, a que a tensão se refere."""
    v = f"V({no})" if massa == "0" else f"V({no},{massa})"
    return (f"{nome} {no} {massa} I=(V({ctl}) > {DESLIGADO_V / 2:g}) ? ({v}-{alvo or f'V({ctl})'})/{_num(r_ohm)} : "
            f"{solto or f'{v}/{R_FUGA:g}'}")


_RE_V = re.compile(r"(?i)\bv\(\s*([^,()\s]+)\s*(?:,\s*([^,()\s]+)\s*)?\)")


_RE_CONSUMO = re.compile(r"BIMCU$|B\w+_in$")  # a corrente do MCU e a que um regulador tira da entrada


def _nos_do_elemento(t: list[str]) -> list[str] | None:
    """Os nós de uma linha de elemento (tokens), ou None se não sei ler esta letra."""
    letra = t[0][0].upper()
    pos = [x for x in t[1:] if "=" not in x and x.lower() != "params:"]
    if letra in "RCLVI":
        nos = pos[:2]
    elif letra in "SEG":
        nos = pos[:4]
    elif letra in "FH":
        nos = pos[:2]  # a fonte que a comanda junta-se pelo nome (abaixo)
    elif letra in "DMQJX":
        nos = pos[:-1]  # o último posicional é o modelo
    elif letra == "B":
        nos = pos[:2]
    else:
        return None
    resto = " ".join(t[1:])
    nos += [n for par in _RE_V.findall(resto) for n in par if n]
    return [n.lower() for n in nos]


def recortar(ns: NetlistSpice, nets: list[str] | set[str], fixas: dict[str, float]) -> NetlistSpice | None:
    """Só o pedaço da netlist ligado a `nets`, cortado nas nets rígidas (`ns.rigidas`).

    As nets rígidas que o pedaço toca (ou que se pediram) ficam fontes de tensão ideais com o
    valor de `fixas` (net -> V, da solução DC; na co-simulação, `external`: seguem-na). Menos nós
    e menos fontes: a co-simulação anda mais depressa. None se não houver nada a cortar ou se uma
    linha não se souber ler."""
    rigidos = {"0"} | {ns.no(n).lower() for n in ns.rigidas}
    linhas = ns.texto.splitlines()
    elementos: list[tuple[int, list[str]]] = []
    fonte_de: dict[str, list[str]] = {}
    for i, linha in enumerate(linhas):
        t = linha.split()
        if not t or t[0][0] in "*.+":
            continue
        if _RE_CONSUMO.match(t[0]):
            continue  # num recorte as alimentações são fontes ideais: o que se lhes tira não conta
        nos = _nos_do_elemento(t)
        if nos is None:
            return None
        elementos.append((i, nos))
        if t[0][0].upper() == "V":
            fonte_de[t[0].lower()] = nos
    for k, (i, nos) in enumerate(elementos):  # F/H: comandadas pela corrente de uma fonte V
        t = linhas[i].split()
        if t[0][0].upper() in "FH" and len(t) > 3:
            elementos[k] = (i, nos + fonte_de.get(t[3].lower(), []))
    por_no: dict[str, list[int]] = {}
    for k, (_, nos) in enumerate(elementos):
        for n in nos:
            por_no.setdefault(n, []).append(k)
    fila = [ns.no(n).lower() for n in nets if ns.no(n).lower() not in rigidos]
    vistos, dentro = set(fila), set()
    while fila:
        n = fila.pop()
        for k in por_no.get(n, []):
            if k in dentro:
                continue
            dentro.add(k)
            for m in elementos[k][1]:
                if m not in vistos and m not in rigidos:
                    vistos.add(m)
                    fila.append(m)
    if len(dentro) == len(elementos):
        return None
    usadas = {i for k, (i, _) in enumerate(elementos) if k in dentro}
    tocados = ({m for k in dentro for m in elementos[k][1]} | {ns.no(n).lower() for n in nets}) & rigidos - {"0"}
    net_de = {ns.no(n).lower(): n for n in ns.rigidas}
    corpo = [x for i, x in enumerate(linhas) if i in usadas or not x.split() or x.split()[0][0] in "*.+"]
    v_fixa = {m: float(fixas.get(net_de.get(m, ""), 0.0) or 0.0) for m in sorted(tocados)}
    fixos = [f"VFIXA_{m} {m} 0 {_valor(v, ns.externo)}" for m, v in v_fixa.items()]
    fim = next((k for k, x in enumerate(corpo) if x.lower().startswith(".model") or x.lower().startswith(".option")), len(corpo))
    corpo[fim:fim] = fixos
    fontes = {linhas[i].split()[0].lower() for i in usadas}
    r = NetlistSpice(texto="\n".join(corpo) + "\n", nos=dict(ns.nos), omitidos=dict(ns.omitidos), origem=dict(ns.origem),
                     controlos={k: v for k, v in ns.controlos.items() if v.lower() in fontes},
                     gpios={k: v for k, v in ns.gpios.items() if v.lower() in fontes},
                     externas={k: v for k, v in ns.externas.items() if v.lower() in fontes},
                     avisos=list(ns.avisos), rigidas=set(ns.rigidas), recorte=set(nets),
                     amperimetros={k: v for k, v in ns.amperimetros.items() if v.split("#")[0] in fontes},
                     bobinas=dict(ns.bobinas), saidas_ci=dict(ns.saidas_ci),
                     pulls={k: v for k, v in ns.pulls.items() if v.lower() in fontes}, so_pull=set(ns.so_pull),
                     rails_fonte={k: v for k, v in ns.rails_fonte.items() if v.split("#")[0] in fontes},
                     fontes={**{k: v for k, v in ns.fontes.items() if v[0].lower() in fontes},
                             **{net_de[m]: (f"VFIXA_{m}", v) for m, v in v_fixa.items()}},
                     fechados=dict(ns.fechados), externo=ns.externo)
    return r


def _valor(v: float, externo: bool) -> str:
    """O valor de uma fonte de alimentação: na co-simulação pede-se a cada passo (`NetlistSpice.fontes`)."""
    return "DC 0 EXTERNAL" if externo else f"DC {_num(v)}"


def _num(x: float) -> str:
    return f"{x:.6g}"


def _subckt_portas(ficheiro: Path, nome: str) -> list[str] | None:
    """As portas do `.subckt nome ...` (com as linhas `+` de continuação)."""
    try:
        linhas = ficheiro.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for i, linha in enumerate(linhas):
        t = linha.split()
        if len(t) >= 2 and t[0].lower() == ".subckt" and t[1].lower() == nome.lower():
            portas = t[2:]
            for seg in linhas[i + 1:]:
                if not seg.startswith("+"):
                    break
                portas += seg[1:].split()
            return [p for p in portas if "=" not in p and p.lower() != "params:"]
    return None


def validar_modelo(texto: str, modelo: str, elemento: str, papeis: list[str]) -> list[str]:
    """Erros de um modelo SPICE escrito para uma ficha ([peca.spice] + o texto do .lib).

    Confirma que o `.subckt`/`.model` existe com o nome da ficha, que as portas batem
    com os `pinos` da ficha e, com a libngspice, que o ngspice o aceita e resolve o
    ponto de funcionamento com cada porta à massa por 1 MΩ."""
    erros: list[str] = []
    letra = (elemento or "X").upper()
    linhas = texto.splitlines()
    if letra == "X":
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "m.lib"
            f.write_text(texto, encoding="utf-8")
            portas = _subckt_portas(f, modelo)
        if portas is None:
            return [f"o texto não tem `.subckt {modelo} ...` (o nome tem de ser o `modelo` da ficha)"]
        if len(portas) != len(papeis):
            erros.append(f".subckt {modelo} tem {len(portas)} portas ({' '.join(portas)}) e a ficha dá {len(papeis)} "
                         f"pinos ({', '.join(papeis)}): têm de ser os mesmos, pela mesma ordem")
        if not any((x.split() or [""])[0].lower() == ".ends" for x in linhas):
            erros.append("falta o `.ends` do subcircuito")
    elif not any(len(t := x.split()) >= 2 and t[0].lower() == ".model" and t[1].lower() == modelo.lower() for x in linhas):
        erros.append(f"o texto não tem `.model {modelo} ...` (o nome tem de ser o `modelo` da ficha)")
    if erros:
        return erros
    from . import spice

    if not spice.disponivel():
        return []
    nos = [f"p{i}" for i in range(len(papeis))]
    teste = ["* teste do modelo (pcbsim guardar_ficha)", *linhas,
             f"{letra}TESTE {' '.join(nos)} {modelo}", *[f"RT{i} {n} 0 1meg" for i, n in enumerate(nos)],
             f".option rshunt={RSHUNT:g}"]
    try:
        spice.Ngspice.carregar().correr("\n".join(teste), "op")
    except spice.ErroSpice as e:
        erros.append(f"o ngspice não o aceita: {e}")
    return erros


def pino_de_retorno(nl: Netlist, bib: Biblioteca, conector: str, pos: dict[tuple[str, str], tuple[float, float]]):
    """(peça, pino) de massa por onde volta a corrente do que se liga neste pino de um conector ("J1.4"): o do
    mesmo conector com o número mais perto ou, se ele não tem massa, o do conector mais perto na placa (`pos`,
    a posição de cada pad)."""
    ref, _, num = conector.partition(".")
    comp = nl.components.get(ref)
    n = lambda x: int(re.sub(r"\D", "", x) or 0)  # noqa: E731
    if comp is not None and (p := min((p for p in comp.pins.values() if p.net and e_massa(p.net)),
                                      key=lambda p: (abs(n(p.number) - n(num)), p.number), default=None)) is not None:
        return comp, p
    if (ref, num) not in pos:
        return None
    outros = [(math.dist(pos[ref, num], pos[c.ref, p.number]), c.ref, p.number) for c in nl.components.values()
              if bib.tipo(c) == "conector" for p in c.pins.values() if p.net and e_massa(p.net) and (c.ref, p.number) in pos]
    if not outros:
        return None
    _, ref, num = min(outros)
    return nl.components[ref], nl.components[ref].pins[num]


class _Gerador:
    def __init__(self, nl: Netlist, bib: Biblioteca, pasta: Path | None):
        self.nl, self.bib, self.pasta = nl, bib, pasta
        self.linhas: list[str] = []
        self.modelos: list[str] = []
        self.includes: list[str] = []
        self.r = NetlistSpice("", {})
        self.externo = False
        self.inercia = False  # os relés seguem a média da tensão na bobina (co-simulação com MCU)
        self.cobre = False  # as ligações são as da PCB (um jumper de solda está como o cobre o deixou)
        self.passagens: dict[str, Ligacao] = {}  # chave -> passagem da alimentação
        self.fechados: dict[str, bool] = {}
        self._usados: set[str] = set()  # nomes de nós já dados
        self.mcu_ref = ""
        self.retornos: set[tuple[str, str]] = set()  # pinos de massa por onde volta a corrente do que está fora
        self.pos: dict[tuple[str, str], tuple[float, float]] = {}  # pad -> onde está (mm)
        self.pistas: dict[str, list[tuple[str, str, float]]] = {}  # net -> cobre entre os nós dela (nó, nó, Ω)

    def _livre(self, base: str) -> str:
        n, k = base, 1
        while n in self._usados and n != "0":
            k += 1
            n = f"{base}_{k}"
        self._usados.add(n)
        return n

    def no(self, net: str | None) -> str | None:
        """O nó de uma net (com a resistência das pistas, o do pad que a representa)."""
        if not net:
            return None
        n = self.r.nos.get(net)
        if n is None:
            n = self.r.nos[net] = self._livre(_no(net))
        return n

    def partir(self, redes: dict[str, RedeNet], i_max: dict[str, float], tol_v: float, conectores: dict[str, str]) -> None:
        """Um nó por grupo de pads de cada net e, entre eles, a resistência do cobre (`pistas.py`).

        Ficam no mesmo nó os pads entre os quais a maior corrente da net (`i_max`) faz cair menos de `tol_v`. O nó 0
        é o pino de massa do MCU: é a ele que se referem as tensões que o firmware lê. Sem MCU, é o pino de massa
        por onde volta a alimentação."""
        mcu = self.mcu_ref
        self.pos = {p: xy for rede in redes.values() for p, xy in rede.pos.items()}
        self.retornos = {(p[0].ref, p[1].number) for con in conectores.values() if (p := self.retorno(con)) is not None}
        for net, rede in sorted(redes.items()):
            grupos, ligacoes = rede.partir(tol_v / max(i_max.get(net, 0.0), 1e-9))
            if len(grupos) < 2:
                continue
            massa = e_massa(net)
            onde = conectores.get(net, "").partition(".")
            quem = next((k for k, gr in enumerate(grupos) if any(ref == mcu for ref, _ in gr)), None)
            if quem is None and massa:
                quem = next((k for k, gr in enumerate(grupos) if self.retornos & set(gr)), None)
            if quem is None:
                quem = next((k for k, gr in enumerate(grupos) if (onde[0], onde[2]) in gr), None)
            if quem is None:
                quem = max(range(len(grupos)), key=lambda k: len(grupos[k]))
            base = self.no(net)
            nomes = []
            for k, gr in enumerate(grupos):
                ref, num = gr[0]
                nomes.append(base if k == quem else self._livre(re.sub(r"[^A-Za-z0-9_]", "_", f"{_no(net) if not massa else net.strip('/')}__{ref}_{num}")))
                self.r.nos_pino.update(dict.fromkeys(gr, nomes[-1]))
            self.pistas[net] = [(nomes[a], nomes[b], r) for a, b, r in ligacoes]

    def retorno(self, conector: str):
        return pino_de_retorno(self.nl, self.bib, conector, self.pos)

    def fora(self, net: str, conectores: dict[str, str]) -> tuple[str | None, str]:
        """(nó, nó da massa) onde se liga o que está fora da placa nesta net: o pino do conector e o de massa dele."""
        ref, _, num = conectores.get(net, "").partition(".")
        comp = self.nl.components.get(ref)
        if comp is None or num not in comp.pins or comp.pins[num].net != net:
            return self.no(net), "0"
        ret = self.retorno(conectores[net])
        return self.pad(comp, comp.pins[num]), self.pad(*ret) if ret is not None else "0"

    def pad(self, comp: Component, p) -> str | None:
        """O nó do pino `p` desta peça."""
        return self.r.nos_pino.get((comp.ref, p.number)) or self.no(p.net)

    def no_de(self, ref: str, net: str | None) -> str | None:
        """O nó onde a peça `ref` toca nesta net."""
        comp = self.nl.components.get(ref)
        pino = next((p for p in comp.pins.values() if p.net == net), None) if comp is not None and net else None
        return self.pad(comp, pino) if pino is not None else self.no(net)

    def incluir(self, ficheiro: Path) -> None:
        linha = f'.include "{ficheiro}"'
        if linha not in self.includes:
            self.includes.append(linha)

    # --- 1. campos Sim.* do KiCad -------------------------------------------------
    def sim_kicad(self, comp: Component) -> bool:
        f = comp.fields
        dev = (f.get("Sim.Device") or "").strip().upper()
        if not dev:
            return False
        tipo = (f.get("Sim.Type") or "").strip()
        params = re.sub(r"=(\d+(?:\.\d+)?)M(?=\s|$)", r"=\1Meg", (f.get("Sim.Params") or "").strip())  # M é mega no KiCad e mili no SPICE
        pinos = dict(re.findall(r"(\S+?)=(\S+)", f.get("Sim.Pins") or ""))  # pino do símbolo -> pino do modelo
        nets = {num: p.net for num, p in comp.pins.items()}
        lib, nome = (f.get("Sim.Library") or "").strip(), (f.get("Sim.Name") or "").strip()
        ref = comp.ref

        def ordem(nomes: list[str]) -> list[str | None]:
            por_modelo = {m.lower(): num for num, m in pinos.items()}
            nums = [por_modelo.get(n.lower()) for n in nomes]
            if not pinos:  # sem Sim.Pins: pela ordem dos números dos pinos
                nums = sorted(nets, key=lambda x: (len(x), x))[: len(nomes)]
            return [self.pad(comp, comp.pins[n]) if n in nets else None for n in nums]

        if lib:
            caminho = Path(lib) if Path(lib).is_absolute() or self.pasta is None else self.pasta / lib
            if not caminho.exists():
                self.r.avisos.append(f"{ref}: Sim.Library {lib} não existe; usa-se o modelo da ficha.")
                return False
            self.incluir(caminho)
        if dev in ("R", "C", "L"):
            a, b = ordem(["+", "-"])
            valor = re.search(r"(?i)(?:^|\s)[rcl]=(\S+)", params)
            v = valor.group(1) if valor else comp.value
            if a is None or b is None or not v:
                return False
            si = valor_si(v, {"R": "R", "C": "F", "L": "H"}[dev])  # para o SPICE, "1M" é um mili e "4k7" são 4k
            self.linhas.append(f"{dev}{ref} {a} {b} {v if si is None else _num(si)}")
        elif dev == "D":
            a, k = ordem(["A", "K"]) if pinos else ordem(["+", "-"])
            mod = nome or f"D_{ref}"
            if not nome:
                self.modelos.append(f".model {mod} D({params})")
            self.linhas.append(f"D{ref} {a} {k} {mod}")
        elif dev in ("NPN", "PNP"):
            c, b, e = ordem(["C", "B", "E"])
            mod = nome or f"Q_{ref}"
            if not nome:
                self.modelos.append(f".model {mod} {dev}({params})")
            self.linhas.append(f"Q{ref} {c} {b} {e} {mod}")
        elif dev in ("NMOS", "PMOS"):
            d, g, s = ordem(["D", "G", "S"])
            mod = nome or f"M_{ref}"
            if not nome:
                self.modelos.append(f".model {mod} {dev}({params or 'level=1'})")
            self.linhas.append(f"M{ref} {d} {g} {s} {s} {mod}")
        elif dev == "V" and tipo.upper() in ("", "DC"):
            a, b = ordem(["+", "-"])
            dc = re.search(r"(?i)dc=(\S+)", params)
            v = dc.group(1) if dc else comp.value
            si = valor_si(v, "V")
            self.linhas.append(f"V{ref} {a} {b} DC {v if si is None else _num(si)}")
        elif dev in ("SUBCKT", "SPICE") and nome and lib:
            portas = _subckt_portas(caminho, nome) or []
            nos = ordem(portas)
            if not portas or any(n is None for n in nos):
                self.r.avisos.append(f"{ref}: não consegui ligar os pinos ao .subckt {nome} (Sim.Pins).")
                return False
            self.linhas.append(f"X{ref} {' '.join(nos)} {nome}")
        else:
            self.r.avisos.append(f"{ref}: Sim.Device {dev} ainda não é lido pelo pcbsim; usa-se o modelo da ficha.")
            return False
        self.r.origem[ref] = "Sim.*"
        return True

    # --- 2. modelo do fabricante na ficha --------------------------------------
    def fabricante(self, comp: Component, r: Reconhecido) -> bool:
        sp = r.peca.spice
        if not sp or not sp.get("modelo"):
            return False
        papeis = sp.get("pinos", [])
        base_ref = re.sub(r"\W", "_", comp.ref)
        nos = [(self.pad(comp, p) or f"{base_ref}_{papel}") if (p := r.pino(papel)) is not None else None for papel in papeis]
        if not papeis or any(n is None for n in nos):
            self.r.avisos.append(f"{comp.ref}: a ficha {r.peca.id} tem modelo SPICE mas faltam pinos ({', '.join(papeis)}).")
            return False
        if sp.get("ficheiro"):
            base = Path(r.peca.origem).parent if r.peca.origem and Path(r.peca.origem).exists() else Path(".")
            if r.peca.origem.startswith("pcbsim/"):
                from importlib import resources

                base = Path(str(resources.files("pcbsim").joinpath("biblioteca")))
            f = (base / sp["ficheiro"]).resolve()
            if not f.exists():
                self.r.avisos.append(f"{comp.ref}: o modelo {sp['ficheiro']} da ficha {r.peca.id} não existe.")
                return False
            self.incluir(f)
        letra = (sp.get("elemento") or "X").upper()
        extra = " " + sp["extra"] if sp.get("extra") else ""
        self.linhas.append(f"{letra}{comp.ref} {' '.join(nos)} {sp['modelo']}{extra}")
        # Os modelos do pcbsim.lib são do pcbsim, com os números da ficha.
        self.r.origem[comp.ref] = "ficha" if sp.get("ficheiro") and f == MODELOS_PCBSIM.resolve() else "fabricante"
        for papel in sp.get("saidas", []):
            p = r.pino(papel)
            if p is not None and p.net:
                self.r.saidas_ci[p.net] = float(sp.get("r_saida_ohm", 100.0))
        return True

    # --- 3. modelo pelo tipo ---------------------------------------------------
    def ficha(self, comp: Component, r: Reconhecido) -> str | None:
        """Devolve None se entrou; senão, porque ficou de fora."""
        e, t, ref = r.peca.eletrico, r.tipo, comp.ref
        pins = list(comp.pins.values())
        lados = r.terminais() if t in ("resistencia", "bobine", "fusivel") else None
        no = lambda p: self.pad(comp, p)  # noqa: E731
        dois = [no(p) for p in lados] if lados is not None and all(p.net for p in lados) else None
        if t == "resistencia":
            v = valor_de(comp, "R")
            if v is None or dois is None:
                return "valor ou pinos em falta"
            self.linhas.append(f"R{ref} {dois[0]} {dois[1]} {_num(max(v, 1e-3))}")
        elif t == "potenciometro":
            els = _elements(comp, r, pior=False)
            if not els:
                return "valor ou pinos em falta"
            for el, papel in zip(els, [x for x in "ab" if r.pino(x) is not None and r.pino(x).net]):
                self.linhas.append(f"R{ref}_{papel} {no(r.pino(papel))} {no(r.pino('cursor'))} {_num(el.r)}")
        elif t == "condensador":
            a, b = r.pino("a"), r.pino("b")
            v = valor_de(comp, "F")
            if v is None:
                return "não consigo ler o valor (ex.: 100n, 10uF)"
            if not (a and b and a.net and b.net):
                return "pinos em falta"
            self.linhas.append(f"C{ref} {no(a)} {no(b)} {_num(v)}")
        elif t in ("bobine", "fusivel"):
            if dois is None:
                return "pinos em falta"
            h = valor_de(comp, "H")
            if t == "bobine" and h:
                self.linhas.append(f"L{ref} {dois[0]} {dois[1]} {_num(h)}")
            else:
                self.linhas.append(f"R{ref} {dois[0]} {dois[1]} {_num(e.get('r_ohm', 0.1))}")
        elif t in ("led", "diodo"):
            pares = [(u["anodo"], u["catodo"]) for u in r.unidades() if u.get("anodo") and u.get("catodo") and u["anodo"].net and u["catodo"].net]
            if not pares:
                return "pinos em falta"
            vf = e.get("vf_por_cor", {}).get(cor_do_led(comp), 2.0) if t == "led" else e.get("vf_v", 0.7)
            n, i_f = e.get("n", 1.9), e.get("if_a", 0.01)
            i_s = i_f / math.expm1(min(vf / (n * VT), 300))
            z = zener(comp, r) if e.get("zener") else None
            bv = f" BV={_num(z[0])} IBV={_num(z[1])} NBV=1" if z else ""
            self.modelos.append(f".model D_{ref} D(IS={_num(i_s)} N={_num(n)} RS=0.5{bv})")
            for i, (a, k) in enumerate(pares):
                self.linhas.append(f"D{ref}{f'_{i + 1}' if i else ''} {no(a)} {no(k)} D_{ref}")
        elif t in ("npn", "pnp"):
            ok = False
            for i, u in enumerate(r.unidades()):
                c, b, em = u.get("c"), u.get("b"), u.get("e")
                if c and b and em and c.net and b.net and em.net:
                    nome = ref if len(r.unidades()) == 1 else f"{ref}_{i + 1}"
                    vbe, beta = e.get("vbe_v", 0.65), e.get("hfe", 100)
                    i_s = 1e-3 / math.exp(vbe / VT)  # Vbe à corrente de 1 mA
                    self.modelos.append(f".model Q_{nome} {t.upper()}(BF={_num(beta)} IS={_num(i_s)})")
                    self.linhas.append(f"Q{nome} {no(c)} {no(b)} {no(em)} Q_{nome}")
                    ok = True
            if not ok:
                return "pinos em falta"
        elif t in ("nmos", "pmos"):
            canais = [u for u in r.unidades() if all(u.get(x) is not None and u[x].net for x in "dgs")]
            if not canais:
                return "pinos em falta"
            # Em módulo: as fichas dos PMOS dão Vgs(th) e Vgs(on) negativos (o sinal vai no VTO).
            vt, von, rds = abs(e.get("vgs_th_v", 2.0)), abs(e.get("vgs_on_v", 4.5)), e.get("rds_on_ohm", 0.5)
            kp = 1 / (rds * max(von - vt, 0.1))
            sinal = -1 if t == "pmos" else 1
            self.modelos.append(f".model M_{ref} {t.upper()}(LEVEL=1 VTO={_num(sinal * vt)} KP={_num(kp)})")
            self.linhas += [f"M{ref}{f'_{i + 1}' if i else ''} {no(u['d'])} {no(u['g'])} {no(u['s'])} {no(u['s'])} M_{ref}" for i, u in enumerate(canais)]
        elif t == "opto":
            a, k, c, em = r.pino("anodo"), r.pino("catodo"), r.pino("coletor"), r.pino("emissor")
            if not all(p is not None and p.net for p in (a, k, c, em)):
                return "pinos em falta"
            vf, n, i_f = e.get("vf_v", 1.2), e.get("n", 1.8), e.get("if_a", 0.02)
            i_s = i_f / math.expm1(min(vf / (n * VT), 300))
            beta, ctr = 300.0, e.get("ctr", 1.0)
            self.modelos.append(f".model D_{ref} D(IS={_num(i_s)} N={_num(n)})")
            self.modelos.append(f".model Q_{ref} NPN(BF={_num(beta)} IS=1e-14)")
            # LED -> sensor de corrente -> a luz põe CTR/β·If na base do fototransístor. A base
            # só tem a luz: sem R_BASE_OPTO para o emissor, às escuras ficava solta e a corrente
            # de fuga era a que o gmin/rshunt de cada versão do ngspice lhe desse.
            self.linhas += [
                f"D{ref}_led {no(a)} {ref}_k D_{ref}",
                f"V{ref}_sns {ref}_k {no(k)} DC 0",
                f"Q{ref} {no(c)} {ref}_b {no(em)} Q_{ref}",
                f"F{ref} {no(em)} {ref}_b V{ref}_sns {_num(ctr / beta)}",
                f"R{ref}_be {ref}_b {no(em)} {_num(R_BASE_OPTO)}",
            ]
        elif t == "rele":
            a, b = r.pino("bobina_a"), r.pino("bobina_b")
            if not (a and b and a.net and b.net):
                return "bobina por ligar"
            na, nb = no(a), no(b)
            vnom = e.get("v_bobina_v", 5.0)
            op, lib = e.get("operar", 0.75) * vnom, e.get("libertar", 0.10) * vnom
            self.linhas.append(f"R{ref}_bob {na} {nb} {_num(e.get('r_bobina_ohm', 70))}")
            self.r.bobinas[ref] = (na, nb, op, lib)
            vt, vh = (op + lib) / 2, (op - lib) / 2
            contactos = [(x, com, p) for x, com, p in r.contactos() if com.net and p.net]
            if self.inercia:
                # Com um PWM na bobina a armadura segue a média: um filtro de T_BOBINA_S antes dos contactos.
                self.linhas += [f"B{ref}_ctl {ref}_ctli 0 V=abs(V({na},{nb}))", f"R{ref}_ctl {ref}_ctli ctl_{ref} 1k",
                                f"C{ref}_ctl ctl_{ref} 0 {_num(T_BOBINA_S / 1e3)}"]
                self.r.comandos[ref] = f"ctl_{ref}"
            elif contactos:
                # A bobina não tem polaridade: os contactos seguem o módulo da tensão nela (ctl_<ref>).
                self.linhas.append(f"B{ref}_ctl ctl_{ref} 0 V=abs(V({na},{nb}))")
            for x, com, p in contactos:  # o NC abre quando o NO fecha: o mesmo limiar, com o comando ao contrário
                ctl, limiar = (f"ctl_{ref} 0", vt) if x.startswith("no") else (f"0 ctl_{ref}", -vt)
                self.modelos.append(f".model SW_{ref}_{x} SW(VT={_num(limiar)} VH={_num(vh)} RON={R_CONTACTO} ROFF={R_ABERTO:g})")
                self.linhas.append(f"S{ref}_{x} {no(com)} {no(p)} {ctl} SW_{ref}_{x}")
        elif t in ("botao", "interruptor", "jumper"):
            grupos = alimentacao.interruptores(comp, t)
            if not grupos:
                return "sem duas ligações"
            for sw, contactos in grupos.items():
                self.interruptor(comp, t, sw, contactos)
        elif t == "regulador":
            ent, sai = r.pino("entrada"), r.pino("saida")
            if not (ent and sai and ent.net and sai.net):
                return "pinos em falta"
            lig = self.passagens.get(ref)
            vout = lig.vout if lig is not None else e.get("vout_v")
            if not vout:
                return "sem vout_v na ficha"
            self.regulador(ref, ent.net, sai.net, vout, alimentacao.dropout_min(e), lig.comando if lig else None,
                           float(e.get("eficiencia", 0) or 0), float(e.get("iq_a", 0) or 0), self.arranque_suave(comp, r),
                           massa.net if (massa := r.pino("massa")) is not None and massa.net else "",
                           r.limite("v_min_entrada_v") or 0.0, isolada.net if (isolada := r.pino("massa_saida")) is not None and isolada.net else "")
            if any("y" in u for u in r.peca.unidades) and (porque := self.comportamental(comp, r, "logica")):
                return porque
        elif t == "fonte_corrente":
            els = _elements(comp, r, pior=False)
            if not els:
                return "corrente ou pinos em falta"
            a, b = no(r.pino("entrada")), no(r.pino("saida"))
            self.linhas.append(f"B{ref} {a} {b} I={_num(els[0].i)}*tanh({_num(3 / els[0].v_min)}*max(V({a},{b}),0))")
        elif t == "protecao" and (vbr := r.limite("vbr_v")):
            a, k = r.pino("anodo"), r.pino("catodo")
            if not (a and k and a.net and k.net):
                return "pinos em falta"
            rd, it = r.limite("r_din_ohm") or 0.5, e.get("it_a", 1e-3)
            na, nk = no(a), no(k)
            if (bi := e.get("bidirecional")) and (bi is True or any(re.search(bi, x, re.I) for x in textos_valor(comp) if x)):
                self.modelos.append(f".model D_{ref} D(IS=1e-12 N=1 RS={_num(rd / 2)} BV={_num(vbr - 0.6)} IBV={_num(it)} NBV=1)")
                self.linhas += [f"D{ref}_a {ref}_m {na} D_{ref}", f"D{ref}_b {ref}_m {nk} D_{ref}"]
            else:
                self.modelos.append(f".model D_{ref} D(IS=1e-12 N=1 RS={_num(rd)} BV={_num(vbr)} IBV={_num(it)} NBV=1)")
                self.linhas.append(f"D{ref} {na} {nk} D_{ref}")
        elif t in ("temporizador", "ampop", "comparador", "logica", "buffer", "flipflop"):
            porque = self.comportamental(comp, r)
            if porque:
                return porque
        else:
            return f"tipo {t} sem modelo SPICE"
        self.r.origem[ref] = "ficha"
        return None

    def interruptor(self, comp: Component, tipo: str | None, sw: str, contactos: list[tuple[str, str, str, bool]]) -> None:
        """Um botão, interruptor ou jumper (`alimentacao.interruptores`): num comutador, o segundo contacto
        fecha quando o primeiro abre. Um jumper que não se muda na janela fica como a placa o traz."""
        base = re.sub(r"\W", "_", sw)
        lig = self.passagens.get(contactos[0][0])
        if lig.fixa if lig is not None else tipo not in ("botao", "interruptor"):
            fechado = lig.fechada if lig is not None else alimentacao.sai_fechado(comp, self.cobre)
            self.linhas += [f"R{re.sub(r'[^A-Za-z0-9_]', '_', chave)} {self.no_de(comp.ref, a)} {self.no_de(comp.ref, b)} {R_CONTACTO}"
                            for chave, a, b, ligado in contactos if ligado == fechado]
            return
        self.r.controlos[sw] = f"VCTL_{base}"
        self.r.fechados[sw] = bool(self.fechados.get(sw, lig is not None and lig.fechada))
        self.linhas.append(f"VCTL_{base} ctl_{base} 0 " + ("DC 0 EXTERNAL" if self.externo else f"DC {{fechado_{base}}}"))
        for chave, a, b, ligado in contactos:
            nome = re.sub(r"\W", "_", chave)
            ctl, vt = (f"ctl_{base} 0", 0.5) if ligado else (f"0 ctl_{base}", -0.5)
            self.modelos.append(f".model SW_{nome} SW(VT={vt} VH=0.1 RON={R_CONTACTO} ROFF={R_ABERTO:g})")
            self.linhas.append(f"S{nome} {self.no_de(comp.ref, a)} {self.no_de(comp.ref, b)} {ctl} SW_{nome}")

    def arranque_suave(self, comp: Component, r: Reconhecido) -> float:
        """Tempo que a saída leva a subir (s): o condensador do pino SS (carregado com `i_ss_a` até ao
        `vref_v`), o `t_arranque_s` da ficha, ou o suposto para um comutado. 0 = sobe com a entrada."""
        e = r.peca.eletrico
        ss = r.pino("ss")
        if ss is not None and ss.net and e.get("i_ss_a") and e.get("vref_v"):
            c = sum(valor_de(c, "F") or 0.0 for c, _ in self.nl.members(ss.net)
                    if not nao_montado(c) and self.bib.tipo(c) == "condensador")
            if c > 0:
                return c * float(e["vref_v"]) / float(e["i_ss_a"])
        return float(e.get("t_arranque_s", 0) or 0) or (T_ARRANQUE_BUCK_S if e.get("eficiencia") else 0.0)

    def regulador(self, ref: str, entrada: str, saida: str, vout: float, queda: float, cmd: Comando | None,
                  eficiencia: float = 0.0, iq: float = 0.0, t_arranque: float = 0.0, massa: str = "",
                  vin_min: float = 0.0, massa_saida: str = "") -> None:
        """Fonte comandada: `vout` enquanto a entrada chega. Com um pino EN, ou com o de massa fora da massa
        da placa, há um interruptor em série para cada um, que abre quando o regulador se desliga na solução
        DC (`energia.Ligacao.conduz`). Na co-simulação tira da entrada a corrente que dá (num comutado, a
        potência a dividir pela `eficiencia`) e a saída sobe em `t_arranque` segundos. Com `vin_min` (conversor
        isolado ou elevador) dá `vout` com a entrada a partir daí; a saída refere-se à `massa_saida`, se for outra."""
        ni, no_ = self.no_de(ref, entrada), self.no_de(ref, saida)
        solta = cmd is not None and bool(cmd.massa)  # o pino de massa não está na massa da placa
        m = self.no_de(ref, cmd.massa if solta else massa) or "0"
        ms = self.no_de(ref, massa_saida) if massa_saida else m
        en = self.no_de(ref, cmd.net) if cmd is not None else None
        ref = re.sub(r"\W", "_", ref)
        vin = f"V({ni})" if m == "0" else f"V({ni},{m})"
        if cmd is not None and cmd.sem_fb:  # não regula: a simulação deixa a saída sem tensão
            self.linhas += [f"R{ref}_i {ni} {m} {R_ENTRADA_REG:g}", f"R{ref}_d {no_} {ms} {R_ENTRADA_REG:g}"]
            return
        com_en = cmd is not None and cmd.net and not cmd.suposto
        subida = ""
        if self.externo and t_arranque > 0:  # um nó de 0 a 1: sobe em t_arranque com a entrada (e o EN), cai logo sem ela
            liga = f"{vin} > {_num(vin_min or 1)}"
            if com_en:
                liga = f"({liga} && {f'V({en},{m})' if m != '0' else f'V({en})'} > {_num(cmd.v_desliga)})"
            self.linhas += [f"C{ref}_ss {ref}_ss 0 1u",
                            f"B{ref}_ss 0 {ref}_ss I=({liga}) ? 1e-6*max(min((1-V({ref}_ss))*1e5, {_num(1 / t_arranque)}), 0) : -1e-2*V({ref}_ss)"]
            subida = f"*V({ref}_ss)"
        # No tempo, quem corta um conversor isolado sem entrada é o arranque suave (100 µs): um corte instantâneo e a
        # corrente que ele próprio pede à entrada faziam uma malha sem atraso, que o ngspice não resolvia ao ligar.
        corte = "" if subida else f"*0.5*(1+tanh(20*({vin}-{_num(vin_min)})))"
        dada = f"{_num(vout)}{subida}{corte}" if vin_min else f"min({_num(vout)}{subida}, max({vin}-{_num(queda)}, 0))"
        if ms not in ("0", m) and (linha := f"RISOL_{ms} {ms} 0 {R_ISOLADA:g}") not in self.linhas:
            self.linhas.append(linha)
        self.linhas += [f"B{ref} {ref}_o {ms} V={dada}",
                        f"R{ref}_i {ni} {m} {R_ENTRADA_REG:g}"]
        ultimo = f"{ref}_o"
        if self.externo:
            self.linhas.append(f"V{ref}_am {ref}_o {ref}_a DC 0")
            ultimo = f"{ref}_a"
            dado = f"max(I(V{ref}_am), 0)"
            if eficiencia > 0:
                tensao = f"V({ref}_o)" if ms == "0" else f"V({ref}_o,{ms})"
                dado += f"*{tensao}/({_num(eficiencia)}*max({vin}, 1))"
            self.linhas.append(f"B{ref}_in {ni} {m} I={dado}+{_num(iq)}*min(max({vin}, 0), 1)")
        portas: list[tuple[str, str, float]] = []  # (nome, comando, a partir de que tensão fecha)
        if solta:  # o pino de massa acima disto não está na massa
            portas.append(("m", f"0 {m}", -V_MASSA_MAX))
        if com_en:
            self.linhas.append(f"R{ref}_en {en} {m if cmd.solto is False else ni} {R_EN:g}")
            portas.append(("en", f"{en} {m}", cmd.v_desliga + 2 * HISTERESE_EN_V))
        for nome, ctl, vt in portas:
            self.modelos.append(f".model SW_{ref}_{nome} SW(VT={_num(vt)} VH={HISTERESE_EN_V} RON={R_CONTACTO} ROFF={R_ABERTO:g})")
            self.linhas.append(f"S{ref}_{nome} {ultimo} {ref}_{nome}o {ctl} SW_{ref}_{nome}")
            ultimo = f"{ref}_{nome}o"
        if portas:
            self.linhas.append(f"R{ref}_d {no_} {ms} {R_ENTRADA_REG:g}")
        self.linhas.append(f"R{ref}_o {ultimo} {no_} 0.05")
        self.r.rails_fonte[saida] = f"b{ref}#branch".lower()

    # --- 3b. CIs com modelo comportamental do pcbsim (MODELOS_PCBSIM) -------------
    def _no_papel(self, r: Reconhecido, papel: str, u: int | None, livre: str) -> str | None:
        """Nó do pino com este papel (na unidade `u`, ou nos `pinos` comuns a todas); um pino
        que existe mas não liga a nada fica num nó só dele (`livre`); None se não existe."""
        p = r.pino(papel, u or 0)
        if p is None:
            return None
        return self.pad(r.comp, p) if p.net else livre

    @staticmethod
    def _consumo(base: str, vcc: str, gnd: str, i_q: float) -> list[str]:
        """A corrente parada de um CI lógico; a de um CMOS (µA) não muda nada e não vale um elemento."""
        return [f"B{base}_iq {vcc} {gnd} I={_num(i_q)}*min(max(V({vcc},{gnd}),0),1)"] if i_q >= 1e-4 else []

    def comportamental(self, comp: Component, r: Reconhecido, tipo: str = "") -> str | None:
        """555, ampop, comparador, porta lógica, flip-flop ou buffer pelo modelo do pcbsim com os números da ficha.
        `tipo`: "logica" nos canais digitais de um conversor isolado, que são buffers."""
        e, t, ref = r.peca.eletrico, tipo or r.tipo, comp.ref
        base = re.sub(r"\W", "_", ref)
        unidades = list(range(len(r.peca.unidades))) if r.peca.unidades else [None]
        linhas: list[str] = []

        def num(chave: str, omissao: float, escala: float = 1.0) -> str:
            v = e.get(chave, omissao)
            return _num(float(v) * escala) if isinstance(v, (int, float)) and not isinstance(v, bool) else _num(omissao * escala)

        def comum(papel: str) -> str | None:
            return self._no_papel(r, papel, unidades[0], f"{base}_{papel}")

        def manda(papel: str, u: int | None, r_ohm: str) -> None:
            p = r.pino(papel, u or 0)
            if p is not None and p.net:
                self.r.saidas_ci[p.net] = float(r_ohm)

        # Um buffer é uma porta lógica com outros nomes nos pinos.
        vcc, gnd, y, letras = ("alimentacao", "massa", "saida", ("entrada",)) if t == "buffer" else ("vcc", "gnd", "y", tuple("abcdefgh"))
        if t == "buffer" and not e.get("funcao"):
            return "tipo buffer sem valores elétricos na ficha"
        if t == "temporizador":
            manda("saida", None, num("r_saida_ohm", 10))
            nos = {papel: self._no_papel(r, papel, None, f"{base}_{papel}")
                   for papel in ("gnd", "disparo", "saida", "reset", "controlo", "limiar", "descarga", "vcc")}
            if not all(nos[x] for x in ("gnd", "vcc", "saida", "disparo", "limiar")):
                return "faltam pinos (gnd, vcc, saida, disparo e limiar)"
            nos["reset"] = nos["reset"] or nos["vcc"]  # sem pino de reset: nunca em reset
            nos["controlo"] = nos["controlo"] or f"{base}_controlo"
            nos["descarga"] = nos["descarga"] or f"{base}_descarga"
            ordem = ("gnd", "disparo", "saida", "reset", "controlo", "limiar", "descarga", "vcc")
            linhas.append(f"X{base} {' '.join(nos[x] for x in ordem)} pcbsim_555 queda_alta={num('queda_alta_v', 0)} "
                          f"v_baixo={num('v_saida_baixa_v', 0)} r_saida={num('r_saida_ohm', 10)} "
                          f"r_desc={num('r_descarga_ohm', 10)} i_q={num('i_q_a', 0)} v_reset={num('v_reset_v', 0.7)}")
        elif t in ("ampop", "comparador"):
            alto, baixo = ("vcc", "vee") if t == "ampop" else ("vcc", "gnd")
            n_alto, n_baixo = comum(alto), comum(baixo)
            if n_alto is None or n_baixo is None:
                return f"faltam os pinos {alto} e {baixo}"
            i_q = float(e.get("i_q_a", 0) or 0) / len(unidades)  # da peça inteira: repartida pelas unidades
            for i, u in enumerate(unidades):
                nome = f"{base}_{i + 1}" if len(unidades) > 1 else base
                mais, menos, saida = (self._no_papel(r, x, u, f"{nome}_{x}") for x in ("mais", "menos", "saida"))
                if saida is None or saida == f"{nome}_saida":
                    continue  # unidade fora do esquemático ou sem nada na saída: não muda o circuito
                manda("saida", u, num("r_saida_ohm" if t == "ampop" else "r_on_ohm", 50))
                if mais is None or menos is None:
                    return f"faltam os pinos mais e menos{f' na unidade {i + 1}' if len(unidades) > 1 else ''}"
                if t == "ampop":
                    sr = float(e.get("slew_v_us", 1.0)) * 1e6
                    linhas.append(f"X{nome} {mais} {menos} {saida} {n_alto} {n_baixo} pcbsim_ampop gbw={num('gbw_hz', 1e6)} "
                                  f"sr={_num(sr)} aol={num('ganho_malha_aberta', 1e5)} queda_alta={num('queda_alta_v', 0)} "
                                  f"queda_baixa={num('queda_baixa_v', 0)} r_saida={num('r_saida_ohm', 50)} i_q={_num(i_q)}")
                else:
                    pp = str(e.get("saida", "coletor_aberto")).lower().replace("-", "_") in ("push_pull", "pushpull")
                    linhas.append(f"X{nome} {mais} {menos} {saida} {n_alto} {n_baixo} "
                                  f"{'pcbsim_comparador_pp' if pp else 'pcbsim_comparador_oc'} r_on={num('r_on_ohm', 50)} "
                                  f"t_resposta={num('t_resposta_s', 1e-6)} i_q={_num(i_q)}"
                                  + (f" queda_alta={num('queda_alta_v', 0)}" if pp else ""))
        elif t == "flipflop":
            n_vcc, n_gnd = comum("vcc"), comum("gnd")
            if n_vcc is None or n_gnd is None:
                return "faltam os pinos vcc e gnd"
            baixo = str(e.get("sr_ativo", "baixo")).lower() == "baixo"
            for i, u in enumerate(unidades):
                nome = f"{base}_{i + 1}" if len(unidades) > 1 else base
                saidas = {x: n for x in ("q", "nq") if (n := self._no_papel(r, x, u, ""))}
                if not saidas:
                    continue  # nada ligado às saídas
                niveis = []
                for x in ("d", "relogio", "set", "reset"):
                    n = self._no_papel(r, x, u, f"{nome}_{x}")
                    if n is None and x in ("d", "relogio"):
                        return f"falta o pino {x}{f' na unidade {i + 1}' if len(unidades) > 1 else ''}"
                    niveis.append("0" if n is None else f"{nome}_l{x}")
                    if n is not None and x in ("set", "reset") and baixo:
                        linhas += [f"X{nome}_e{x} {n} {nome}_n{x} {n_vcc} {n_gnd} pcbsim_nivel vt={num('vt_frac', 0.5)}",
                                   f"B{nome}_{x} {nome}_l{x} 0 V=1-V({nome}_n{x})"]
                    elif n is not None:
                        linhas.append(f"X{nome}_e{x} {n} {nome}_l{x} {n_vcc} {n_gnd} pcbsim_nivel vt={num('vt_frac', 0.5)}")
                linhas.append(f"X{nome}_ff {' '.join(niveis)} {nome}_fq {nome}_fnq pcbsim_flipflop_d")
                for x, n in saidas.items():
                    manda(x, u, num("r_saida_ohm", 50))
                    linhas.append(f"X{nome}_s{x} {nome}_f{x} {n} {n_vcc} {n_gnd} pcbsim_porta_saida "
                                  f"r_saida={num('r_saida_ohm', 50)} t_atraso={num('t_atraso_s', 20e-9)} queda_alta={num('queda_alta_v', 0)}")
            linhas += self._consumo(base, n_vcc, n_gnd, float(e.get("i_q_a", 0) or 0))
        else:  # logica
            dita = e.get("funcao", "buf" if tipo else "")
            funcoes = [str(x).lower() for x in dita] if isinstance(dita, list) else [str(dita).lower()] * len(unidades)
            if len(funcoes) != len(unidades):
                return f"funcao tem {len(funcoes)} funções para {len(unidades)} unidades"
            if (ma := next((f for f in funcoes if f not in FUNCOES_LOGICAS), None)) is not None:
                return f"funcao {ma or '(em falta)'} desconhecida (uma de: {', '.join(sorted(FUNCOES_LOGICAS))})"
            schmitt = bool(e.get("schmitt"))
            aberta = str(e.get("saida", "")).lower().replace("-", "_") in ("coletor_aberto", "dreno_aberto")
            solta, sem_entrada = e.get("entrada_solta"), e.get("sem_entrada")
            alimentacoes: dict[tuple[str, str], None] = {}
            for i, u in enumerate(unidades):
                nome = f"{base}_{i + 1}" if len(unidades) > 1 else base
                saida = self._no_papel(r, y, u, f"{nome}_y")
                if saida is None or saida == f"{nome}_y":
                    continue  # porta fora do esquemático ou sem nada na saída
                n_vcc, n_gnd = (self._no_papel(r, x, u, f"{base}_{x}") for x in (vcc, gnd))
                if n_vcc is None or n_gnd is None:
                    return f"faltam os pinos {vcc} e {gnd}"
                alimentacoes[n_vcc, n_gnd] = None
                # Num isolador digital a entrada é alimentada do outro lado.
                e_vcc, e_gnd = self._no_papel(r, "vcc_e", u, f"{nome}_vcce") or n_vcc, self._no_papel(r, "gnd_e", u, f"{nome}_gnde") or n_gnd
                manda(y, u, num("r_saida_ohm", 50))
                entradas = [n for x in letras if (n := self._no_papel(r, x, u, f"{nome}_{x}")) is not None]
                if not entradas:
                    return f"falta o pino a{f' na unidade {i + 1}' if len(unidades) > 1 else ''}"
                niveis = []
                for k, n in enumerate(entradas):
                    lv = f"{nome}_l{k}"
                    if schmitt:
                        linhas.append(f"X{nome}_e{k} {n} {lv} {e_vcc} {e_gnd} pcbsim_nivel_st "
                                      f"vt_mais={num('vt_mais_frac', 0.6)} vt_menos={num('vt_menos_frac', 0.4)}")
                    else:
                        linhas.append(f"X{nome}_e{k} {n} {lv} {e_vcc} {e_gnd} pcbsim_nivel vt={num('vt_frac', 0.5)}")
                    if solta is not None:  # a entrada puxa-se sozinha para um lado (TTL, isoladores)
                        linhas.append(f"R{nome}_p{k} {n} {e_vcc if solta else e_gnd} {num('r_entrada_ohm', 1e6)}")
                    niveis.append(f"V({lv})")
                todas = "*".join(niveis)
                alguma = "(1-" + "*".join(f"(1-{x})" for x in niveis) + ")"
                impar = niveis[0]
                for x in niveis[1:]:
                    impar = f"({impar}+{x}-2*{impar}*{x})"
                expr = FUNCOES_LOGICAS[funcoes[i]].format(a=todas, o=alguma, x=impar, e0=f"{nome}_l0")
                if sem_entrada is not None:  # sem tensão do lado da entrada, a saída vai para onde a datasheet diz
                    ha = f"0.5*(1+tanh(10*(V({e_vcc},{e_gnd})-{num('v_min_canal_v', 1.6)})))"
                    expr = f"{ha}*({expr})+(1-{ha})*{1 if sem_entrada else 0}"
                modelo, extra = "pcbsim_porta_saida", f" queda_alta={num('queda_alta_v', 0)}"
                linhas.append(f"B{nome}_f {nome}_f 0 V={expr}")
                oe = self._no_papel(r, "oe", u, f"{nome}_oe")
                if aberta:
                    modelo, extra = "pcbsim_porta_aberta", ""
                elif oe is not None:
                    modelo = "pcbsim_porta_z"
                    ativo = "V({0})" if str(e.get("oe_ativo", "alto")).lower() == "alto" else "1-V({0})"
                    linhas += [f"X{nome}_oe {oe} {nome}_loe {n_vcc} {n_gnd} pcbsim_nivel vt={num('vt_frac', 0.5)}",
                               f"B{nome}_oe {nome}_on 0 V={ativo.format(f'{nome}_loe')}"]
                    if (oe_solto := e.get("oe_solto", solta)) is not None:
                        linhas.append(f"R{nome}_poe {oe} {n_vcc if oe_solto else n_gnd} {num('r_entrada_ohm', 1e6)}")
                linhas.append(f"X{nome}_y {nome}_f {f'{nome}_on ' if modelo == 'pcbsim_porta_z' else ''}{saida} {n_vcc} {n_gnd} {modelo} "
                              f"r_saida={num('r_saida_ohm', 50)} t_atraso={num('t_atraso_s', 5e-9)}{extra}")
            for k, (a, m) in enumerate(alimentacoes):
                linhas += self._consumo(f"{base}{f'_{k + 1}' if k else ''}", a, m, float(e.get("i_q_a", 0) or 0) / len(alimentacoes))
        self.incluir(MODELOS_PCBSIM)
        self.linhas += linhas
        return None


def gerar(nl: Netlist, bib: Biblioteca, amb, rails: dict[str, float] | None = None, niveis: dict[int, str] | None = None,
          fechados: dict[str, bool] | None = None, pasta: Path | None = None, externo: bool = False,
          titulo: str = "pcbsim", externas: dict[str, float] | None = None,
          amperimetros: set[str] | list[str] | None = None, cargas: dict[str, tuple[float, float]] | None = None,
          tracao: dict | None = None, pistas: dict[str, RedeNet] | None = None, i_max: dict[str, float] | None = None,
          conectores: dict[str, str] | None = None,
          resistencias: list[tuple[str, str, float]] | None = None) -> NetlistSpice:
    """Netlist SPICE da placa `nl` (as ligações usadas na simulação).

    `niveis`: GPIO -> "0", "1" ou "z" (z = entrada, alta impedância). `externo`: as saídas
    do MCU ficam `dc 0 external` (a libngspice pede-lhes a tensão a cada passo).
    `fechados`: botão/interruptor -> fechado (parâmetro `fechado_<ref>`, mudável com `alterparam`).

    Com `externo` (co-simulação, `cosim.py`) tudo o que muda durante a simulação é uma
    fonte `external`, a que a libngspice pede o valor a cada passo:
    - cada GPIO é a fonte `VGPIO<n>` e uma fonte de corrente `BGPIO<n>` que puxa a net
      para essa tensão pela resistência do pino; `VGPIO<n>` abaixo de `DESLIGADO_V`/2
      (`cosim.DESLIGADO`) é o pino em entrada, solto (uma só fonte por pino: a libngspice
      chama o Python por cada fonte em cada iteração, e isso era o grosso do tempo);
    - cada fonte de alimentação (`NetlistSpice.fontes`: uma bateria descarrega, a janela muda a
      tensão de uma fonte);
    - cada botão/interruptor é comandado por `VCTL_<ref>` (1 = fechado);
    - `externas` (net -> resistência da fonte, Ω): o que se liga nos conectores (fonte,
      botão externo) é a fonte `VEXT_<nó>`, da mesma forma (desligada = `DESLIGADO_V`).

    `amperimetros`: LEDs com uma fonte de 0 V em série (`VAM_<ref>`), para a co-simulação
    ler a corrente de cada um (`NetlistSpice.amperimetros`).

    `cargas` (net -> (V, Ω)): o que está ligado do lado de fora às saídas com transístor. `tracao`
    (`precarga.no_circuito`): acumulador, contactos, bobinas e condensador do sistema de tração.

    `pistas` (`pistas.da_placa`): a resistência do cobre de cada net. Com ela, uma net são vários nós, um por grupo de
    pads entre os quais a queda conta (`TOL_PISTAS_V` com a corrente `i_max` da net, em A; `NetlistSpice.nos_pino`).
    `conectores` (net -> "J1.4"): o pino onde se liga o que está fora da placa; a corrente volta pelo pino de
    massa do mesmo conector. `resistencias` [(net, net, Ω)]: o que há fora da placa entre duas nets (a terminação
    do barramento CAN)."""
    g = _Gerador(nl, bib, pasta)
    g.externo = g.r.externo = externo
    g.cobre = getattr(amb, "origem", "") == "cobre da PCB"
    g.fechados = dict(fechados or {})
    mcu_ref = amb.mcu.ref if getattr(amb, "mcu", None) else ""
    g.inercia = externo and bool(mcu_ref)
    g.mcu_ref = mcu_ref
    fontes_amb = alimentacao.fontes_de(amb)
    conectores = {**{f.net: f.conector for f in fontes_amb if f.conector}, **(conectores or {})}
    if pistas:
        g.partir(pistas, i_max or {}, TOL_PISTAS_V, conectores)
    rails = dict(rails if rails is not None else getattr(amb, "rails", {}) or {})
    en = getattr(amb, "energia", None)
    ligs = en.ligacoes if en is not None else alimentacao.arvore(nl, bib, amb).ligacoes
    g.passagens = {lig.chave: lig for lig in ligs}
    for comp in sorted(nl.components.values(), key=lambda c: c.ref):
        if comp.ref == mcu_ref:
            continue
        if nao_montado(comp) or (comp.fields.get("Sim.Enable") or "").strip() in ("0", "false", "no"):
            g.r.omitidos[comp.ref] = "não montado / Sim.Enable=0"
            continue
        if g.sim_kicad(comp):
            continue
        r = bib.identificar(comp)
        if r is None:
            g.r.omitidos[comp.ref] = "sem ficha na biblioteca"
            continue
        if r.tipo in ("conector", "mecanico", "mcu"):
            continue
        if g.fabricante(comp, r):
            continue
        porque = g.ficha(comp, r)
        if porque:
            g.r.omitidos[comp.ref] = porque
    if (kit := g.passagens.get(mcu_ref)) is not None and kit.tipo == "regulador":  # o de um DevKit
        g.regulador(mcu_ref, kit.entrada, kit.saida, kit.vout, kit.dropout_min, kit.comando, kit.eficiencia, kit.iq)
        g.r.origem[mcu_ref] = "ficha"
    # Alimentação: as fontes e baterias ligadas. Com várias na mesma net, ganha a de tensão mais alta.
    fontes: dict[str, Fonte] = {}
    for f in fontes_amb:
        if f.tensao > 0 and _no(f.net) != "0" and (f.net not in fontes or f.tensao_vazio() > fontes[f.net].tensao_vazio()):
            fontes[f.net] = f
    for net, f in fontes.items():
        nome, v = f"V{re.sub(r'[^A-Za-z0-9_]', '_', f.ref)}", f.tensao_vazio()
        no, ret = g.fora(net, conectores)
        if f.r_interna > 0 and not externo:  # na co-simulação, a tensão que se lhe dá já traz esta queda
            g.linhas += [f"{nome} {no}_oc {ret} {_valor(v, externo)}", f"R{nome[1:]}_int {no}_oc {no} {_num(f.r_interna)}"]
        else:
            g.linhas.append(f"{nome} {no} {ret} {_valor(v, externo)}")
        g.r.fontes[net] = (nome, v)
        g.r.rails_fonte[net] = f"{nome}#branch".lower()
    # Os outros rails chegam por peças que estão na netlist (reguladores, fusíveis, interruptores); os
    # que não têm nenhuma (a tensão vem do nome, ou a peça não tem modelo) são uma fonte ao valor deles.
    chegam = {lig.saida for lig in ligs if lig.ref in g.r.origem and rails.get(lig.entrada, 0.0) > 0}
    for net, v in sorted(rails.items()):
        if net in fontes or net in chegam or _no(net) == "0" or not v:
            continue
        nome = f"V_{g.no(net)}"
        g.linhas.append(f"{nome} {g.no(net)} 0 {_valor(v, externo)}")
        g.r.fontes[net] = (nome, v)
        g.r.rails_fonte[net] = f"{nome}#branch".lower()
    # Para o recorte, os rails contam como rígidos mesmo quando vêm de um regulador por uma
    # bobina (o ripple deles não se simula: o regulador é uma fonte ideal). Os que estão a seguir a
    # um interruptor, um transístor ou um EN mudam a meio: ficam no pedaço que se simula.
    mudam = alimentacao.variaveis(ligs, rails, set(fontes))
    g.r.rigidas = {net for net, v in rails.items() if v and _no(net) != "0" and net not in mudam}
    # MCU: cada GPIO de saída é uma fonte com a resistência do pino.
    if mcu_ref and mcu_ref in nl.components:
        from .eletrico import _gpio_drive

        drive = _gpio_drive(nl, bib, mcu_ref)
        mcu = nl.components[mcu_ref]
        usados: set[str] = set()
        rail = getattr(en, "mcu_rail", None) if externo else None
        vdd = g.no_de(mcu_ref, rail) if rail and _no(rail) != "0" else ""
        dos_pinos: list[str] = []  # a corrente que cada pino a 1 tira da alimentação do MCU
        if externo:
            # Um GPIO cuja net não chega a nenhuma peça (nem a um conector nem a outro GPIO)
            # não muda nada no circuito: sem as fontes dele, o ngspice chama menos o Python.
            usados = _nos_usados("\n".join(g.linhas))
            usados |= {g.no(n).lower() for n in externas or {}} | {a.lower() for ls in g.pistas.values() for a in _tocados(ls, usados)}
            por_net: dict[str, int] = {}
            for num in amb.mcu.gpio_por_pino:
                if (q := mcu.pins.get(num)) is not None and q.net:
                    por_net[q.net] = por_net.get(q.net, 0) + 1
            usados |= {g.no(n).lower() for n, k in por_net.items() if k > 1}
        for num, gp in sorted(amb.mcu.gpio_por_pino.items(), key=lambda x: x[1]):
            p = mcu.pins.get(num)
            if p is None or not p.net:
                continue
            if externo and g.pad(mcu, p).lower() not in usados:
                continue
            nivel = (niveis or {}).get(gp, "z")
            fonte = f"VGPIO{gp}"
            if externo:
                no, alvo, solto = g.pad(mcu, p), "", ""
                g.linhas.append(f"{fonte} gpio{gp} 0 DC 0 EXTERNAL")
                if vdd and no not in ("0", vdd):
                    alvo = f"V(gpio{gp})*V({vdd})/{_num(drive['v'])}"
                    solto = (f"(V(pull{gp}) > 0.5) ? (V({no})-V({vdd}))/{R_PULL_MCU:g} : "
                             f"((V(pull{gp}) < -0.5) ? V({no})/{R_PULL_MCU:g} : V({no})/{R_FUGA:g})")
                    g.linhas.append(f"VPULL{gp} pull{gp} 0 DC 0 EXTERNAL")
                    g.r.pulls[gp] = f"VPULL{gp}"
                    dos_pinos.append(f"((V(gpio{gp}) > 0) ? max({alvo}-V({no}), 0)/{_num(drive['r'])} : 0)")
                g.linhas.append(_puxar(f"BGPIO{gp}", no, f"gpio{gp}", drive["r"], alvo, solto))
                g.r.gpios[gp] = fonte
                continue
            if nivel not in ("0", "1"):
                continue
            valor = f"DC {_num(drive['v'] if nivel == '1' else 0.0)}"
            g.linhas += [f"{fonte} gpio{gp} 0 {valor}", f"RGPIO{gp} gpio{gp} {g.pad(mcu, p)} {_num(drive['r'])}"]
            g.r.gpios[gp] = fonte
        if vdd:
            g.linhas += ["VIMCU imcu 0 DC 0 EXTERNAL",
                         f"BIMCU {vdd} 0 I=V(imcu)*min(max(V({vdd}), 0), 1)" + "".join(f"+{x}" for x in dos_pinos)]
            g.r.mcu, g.r.mcu_net = "VIMCU", rail
    if externo:
        g.r.tracao = _tracao(g, tracao, conectores) if tracao else {}
        for k, (net, (v, r_ohm)) in enumerate(sorted((cargas or {}).items())):
            if net in g.r.tracao.get("nets", ()) or g.no(net) == "0":
                continue  # a bobina do sistema de tração já lá está
            no, ret = g.fora(net, conectores)
            g.linhas += [f"VCARGA{k} carga{k} {ret} DC {_num(v)}", f"RCARGA{k} carga{k} {no} {_num(r_ohm)}"]
            g.r.cargas[net] = (v, r_ohm)
        for net, r_ohm in sorted((externas or {}).items()):
            no, ret = g.fora(net, conectores)
            if no == "0":
                continue
            fonte = f"VEXT_{g.no(net)}"
            g.linhas += [f"{fonte} ext_{g.no(net)} 0 DC 0 EXTERNAL",
                         _puxar(f"BEXT_{g.no(net)}", no, f"ext_{g.no(net)}", max(r_ohm, 1e-3), massa=ret)]
            g.r.externas[net] = fonte
        g.linhas += [f"RFORA{k} {g.fora(a, conectores)[0]} {g.fora(b, conectores)[0]} {_num(r)}"
                     for k, (a, b, r) in enumerate(resistencias or ())]
    for ref in sorted(amperimetros or ()):
        _amperimetro(g, ref)
    usados = _nos_usados("\n".join(g.linhas))
    for net, ligacoes in g.pistas.items():
        if _tocados(ligacoes, usados):  # uma net que só chega a peças sem modelo não entra
            base = re.sub(r"[^A-Za-z0-9_]", "_", net.strip("/"))
            g.linhas += [f"RCU_{base}_{k} {a} {b} {_num(max(r, R_PISTA_MIN))}" for k, (a, b, r) in enumerate(ligacoes)]
    if externo and mcu_ref in nl.components:
        g.r.so_pull = _so_pull(g, {g.r.gpios[gp]: g.pad(nl.components[mcu_ref], nl.components[mcu_ref].pins[num]).lower()
                                   for num, gp in amb.mcu.gpio_por_pino.items() if gp in g.r.gpios}, rails)
    params = [] if externo else [f".param fechado_{re.sub(r'[^A-Za-z0-9_]', '_', ref)}={int(f)}" for ref, f in g.r.fechados.items()]
    corpo = [f"* {titulo} — netlist gerada pelo pcbsim a partir das ligações da simulação (cobre)",
             *g.includes, *params, *g.linhas, *sorted(set(g.modelos)), f".option rshunt={RSHUNT:g}"]
    if g.r.omitidos:
        corpo.insert(1, "* fora da simulação: " + ", ".join(f"{k} ({v})" for k, v in sorted(g.r.omitidos.items())))
    g.r.texto = "\n".join(corpo) + "\n"
    return g.r


def _so_pull(g: _Gerador, pinos: dict[str, str], rails: dict[str, float]) -> set[int]:
    """Os GPIO (fonte do pino -> nó) em cuja net só há resistências a uma alimentação ou à massa, como o chip select
    de um CI sem modelo: quando mudam, a tensão da net vai atrás e no resto da placa não se mexe nada."""
    fixos = {"0"} | {g.no(n).lower() for n in rails} | {x.lower() for n in rails for a, b, _ in g.pistas.get(n, ()) for x in (a, b)}
    por_no: dict[str, list[tuple[str, list[str]]]] = {}
    for linha in g.linhas:
        t = linha.split()
        if not t or t[0][0] in "*.+" or t[0].startswith("BIMCU"):  # a do MCU só tira da alimentação o que os pinos dão
            continue
        nos = _nos_do_elemento(t)
        if nos is None:
            return set()
        for n in set(nos):
            por_no.setdefault(n, []).append((t[0], nos))
    out = set()
    for fonte, no in pinos.items():
        fila, vistos = [no], {no}
        while fila:
            for nome, nos in por_no.get(fila.pop(), []):
                if nome.startswith("BGPIO"):
                    continue
                if nome[0].upper() != "R":
                    vistos = set()
                    break
                novos = {n for n in nos if n not in vistos and n not in fixos}
                vistos |= novos
                fila += novos
            if not vistos:
                break
        if vistos:
            out.add(int(fonte.removeprefix("VGPIO")))
    return out


def _tocados(ligacoes: list[tuple[str, str, float]], usados: set[str]) -> set[str]:
    """Os nós de uma net, se alguma peça toca num deles (`usados`, em minúsculas); senão, nenhum."""
    nos = {n for a, b, _ in ligacoes for n in (a, b)}
    return nos if any(n.lower() in usados for n in nos) else set()


def _tracao(g: _Gerador, t: dict, conectores: dict[str, str]) -> dict:
    """O sistema de tração nos nós da placa: o acumulador entre `mais` e `menos`, os contactos (o relé de
    pré-carga para `entrada`, o AIR+ para `veiculo`, o AIR− entre `menos` e o negativo do veículo), o
    condensador do inversor com a descarga dele, e a bobina de cada relé entre o SDC e a saída low-side.
    Quem fecha os contactos é o `precarga.SistemaTracao`, com a tensão que o ngspice dá em cada bobina."""
    no = lambda net: g.fora(net, conectores)[0]  # noqa: E731
    mais, menos, veiculo = no(t["mais"]), no(t["menos"]), no(t["veiculo"])
    g.linhas += ["VTS ts_acc_i " + menos + " DC 0 EXTERNAL", f"RTS ts_acc_i {mais} {_num(t['r_cabos_ohm'])}",
                 f"CTS {veiculo} ts_veic_menos {_num(t['c_f'])}", f"RTS_desc {veiculo} ts_desc {_num(t['r_descarga_ohm'])}",
                 f".model SW_TS SW(VT=0.5 VH=0.1 RON={R_CONTACTO} ROFF={R_ISOL_TS:g})"]
    contactos = {"air_mais": (mais, veiculo), "air_menos": ("ts_veic_menos", menos), "descarga": ("ts_desc", "ts_veic_menos")}
    if t.get("entrada"):
        contactos["pre"] = (mais, no(t["entrada"]))
    out = {"acumulador": "VTS", "contactos": {}, "bobinas": {}, "nets": set(), "nos": {"veic_mais": veiculo, "veic_menos": "ts_veic_menos", "menos": menos}}
    for nome, (a, b) in contactos.items():
        g.linhas += [f"VTSC_{nome} ctl_ts_{nome} 0 DC 0 EXTERNAL", f"STS_{nome} {a} {b} ctl_ts_{nome} 0 SW_TS"]
        out["contactos"][nome] = f"VTSC_{nome}"
    for nome, (net_a, net_b, r_ohm, l_h) in t["bobinas"].items():
        a, b = no(net_a), no(net_b)
        if l_h > 0:
            g.linhas += [f"RTSB_{nome} {a} tsb_{nome} {_num(r_ohm)}", f"LTSB_{nome} tsb_{nome} {b} {_num(l_h)}"]
        else:
            g.linhas.append(f"RTSB_{nome} {a} {b} {_num(r_ohm)}")
        out["bobinas"][nome] = (a, b)
        out["nets"].add(net_b)
    return out


def _amperimetro(g: _Gerador, ref: str) -> None:
    """Põe uma fonte de 0 V entre o díodo `D<ref>` e o cátodo: o ngspice dá a corrente dela."""
    for k, linha in enumerate(g.linhas):
        t = linha.split()
        if len(t) >= 4 and t[0].upper() == f"D{ref}".upper():
            base = re.sub(r"\W", "_", ref)
            no_am = f"{base}_am"
            g.linhas[k] = " ".join([t[0], t[1], no_am, *t[3:]])
            g.linhas.insert(k + 1, f"VAM_{base} {no_am} {t[2]} DC 0")
            g.r.amperimetros[ref] = f"vam_{base}#branch".lower()
            return
