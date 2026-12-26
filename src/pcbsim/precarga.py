"""Sistema de alta tensão à volta de uma placa de pré-carga (carros elétricos).

Três peças, todas opcionais:

- ADC isolado (AMC131M03) na placa: o QEMU do pcbsim tem-no no GP-SPI2 do
  ESP32-S3. Daqui sai o pino /DRDY e, para cada canal, a net medida, a net de
  referência e o ganho do divisor da placa (resolvido com as resistências do
  cobre e a impedância de entrada do ADC).
- Nó CAN (`[[externo]]` tipo "can"): o resto do carro. Envia mensagens
  periódicas (ex.: o comando da placa Ready-to-Drive) e mostra as que o firmware
  envia.
- Sistema de tração (`[[externo]]` tipo "pre_carga"): acumulador, relé de
  pré-carga, AIR+ e AIR− fora da placa, com os contactos auxiliares, e o
  condensador do inversor que carrega pela resistência de pré-carga da placa. As
  bobinas são comandadas pelas saídas low-side da placa e alimentadas pelo SDC.

O modelo do sistema corre com a `Simulacao` (passo de 1 ms) e só fala com o
firmware pelas entradas da placa (aux, ADC isolado): nunca lê o firmware. Com a placa
inteira no ngspice, o acumulador, os contactos, as bobinas e o condensador estão no
mesmo circuito (`no_circuito`, `netlist_spice._tracao`): daqui sai só quando cada
contacto fecha (o atraso mecânico) e o ADC lê a tensão nos pinos dele.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field

from .biblioteca import so_montadas, valor_de
from .board import Aviso, Mcu, Periferico, _gpio_on_net, _is_resistor
from .netlist import Netlist
from .nomes import e_massa

R_CABOS_OHM = 0.05  # cabos e contactos do acumulador ao condensador do inversor (suposto)
R_BOBINA_OHM = 1000.0  # bobina de um relé de fora da placa, sem `r_bobina_ohm` (suposto: a carga de teste)
R_ENTRADA_AMC = 250e3  # impedância de entrada do AMC131M03 com f_MOD = 4,096 MHz (SBAS994)


# --- ADC isolado na placa -------------------------------------------------------------


def _resolve_divisor(nl: Netlist, fonte: str, ref: str, no: str, r_carga: float) -> float:
    """Fração de V(fonte) - V(ref) que chega a `no`, só com as resistências da placa
    (análise nodal), mais `r_carga` de `no` a `ref` (a entrada do ADC)."""
    nos: list[str] = []
    ramos: dict[str, tuple[str, str, float]] = {}  # ref -> (net, net, Ω)
    vistos, fila = {no}, [no]
    while fila:
        n = fila.pop()
        nos.append(n)
        for comp, pin in nl.members(n):
            if not _is_resistor(comp):
                continue
            outro = next((p for p in comp.pins.values() if p.number != pin.number), None)
            r = valor_de(comp, "R") or 0.0
            if outro is None or not outro.net or r <= 0:
                continue
            ramos[comp.ref] = (n, outro.net, r)
            if outro.net not in vistos and outro.net not in (fonte, ref) and not e_massa(outro.net):
                vistos.add(outro.net)
                fila.append(outro.net)
    idx = {n: i for i, n in enumerate(nos)}
    N = len(nos)
    G = [[0.0] * N for _ in range(N)]
    b = [0.0] * N
    for a, c, r in ramos.values():
        g = 1 / r
        for x, y in ((a, c), (c, a)):
            if x in idx:
                G[idx[x]][idx[x]] += g
                if y in idx:
                    G[idx[x]][idx[y]] -= g
                elif y == fonte:
                    b[idx[x]] += g * 1.0
    if r_carga > 0 and no in idx:
        G[idx[no]][idx[no]] += 1 / r_carga
    # Gauss simples (as redes aqui são pequenas)
    for k in range(N):
        piv = max(range(k, N), key=lambda i: abs(G[i][k]))
        if abs(G[piv][k]) < 1e-18:
            return 0.0
        G[k], G[piv], b[k], b[piv] = G[piv], G[k], b[piv], b[k]
        for i in range(k + 1, N):
            f = G[i][k] / G[k][k]
            for j in range(k, N):
                G[i][j] -= f * G[k][j]
            b[i] -= f * b[k]
    v = [0.0] * N
    for i in range(N - 1, -1, -1):
        v[i] = (b[i] - sum(G[i][j] * v[j] for j in range(i + 1, N))) / G[i][i]
    return v[idx[no]]


def _fonte_do_divisor(nl: Netlist, no: str, ref: str) -> str | None:
    """Net de onde vem a tensão medida: a ponta da cadeia de resistências que não é a referência
    (normalmente um conector)."""
    vistos, fila, pontas = {no}, [no], []
    while fila:
        n = fila.pop()
        for comp, pin in nl.members(n):
            if not _is_resistor(comp):
                continue
            outro = next((p for p in comp.pins.values() if p.number != pin.number), None)
            if outro is None or not outro.net or outro.net in vistos or outro.net == ref:
                continue
            vistos.add(outro.net)
            from .board import _is_connector

            if any(_is_connector(c) for c, _ in nl.members(outro.net)):
                pontas.append(outro.net)  # chegou a um conector: é daí que vem a tensão
            else:
                fila.append(outro.net)
    return pontas[0] if pontas else None


def adc_isolados(nl: Netlist, mcu: Mcu | None, bib) -> list[Periferico]:
    """AMC131M03 na placa (só o ESP32-S3 os tem no QEMU do pcbsim)."""
    if mcu is None or mcu.familia != "esp32s3":
        return []
    nl = so_montadas(nl)
    out = []
    for comp in sorted(nl.components.values(), key=lambda c: c.ref):
        if not re.search(r"AMC131M0[23]", f"{comp.value} {comp.lib_id}", re.I):
            continue
        pinos = {(p.name or "").upper().replace("~", "").replace("{", "").replace("}", ""): p for p in comp.pins.values()}
        drdy = next((p for n, p in pinos.items() if n in ("DRDY", "/DRDY")), None)
        g_drdy = _gpio_on_net(nl, mcu, drdy.net) if drdy is not None and drdy.net else None
        if g_drdy is None and drdy is not None and drdy.net:
            from .board import _trace_to_gpio

            g_drdy, _, _ = _trace_to_gpio(nl, mcu, drdy.net, comp.ref)
        canais = []
        for ch in range(3):
            p = next((q for n, q in pinos.items() if n.startswith(f"AIN{ch}P")), None)
            nref = next((q for n, q in pinos.items() if n.startswith(f"AIN{ch}N") or (ch > 0 and n.startswith("AIN12N"))), None)
            if p is None or nref is None or not p.net or not nref.net or p.net == nref.net:
                continue
            fonte = _fonte_do_divisor(nl, p.net, nref.net)
            if fonte is None:
                continue
            ganho = _resolve_divisor(nl, fonte, nref.net, p.net, R_ENTRADA_AMC)
            conectores = [f"{c.ref}.{q.number}" for c, q in nl.members(fonte) if c.ref.upper().startswith(("J", "P", "X", "CN"))]
            canais.append({"canal": ch, "net": fonte, "ref": nref.net, "no": p.net, "ganho": ganho, "conectores": conectores})
        det = {
            "nome": f"{comp.ref} {comp.value} (ADC isolado)",
            "drdy": g_drdy if g_drdy is not None else -1,
            "canais": canais,
        }
        out.append(Periferico("adc_isolado", comp.ref, -1, "", "", det, local="placa"))
    return out


# --- sistema de tração -------------------------------------------------------------------


def resistencia_entre(nl: Netlist, a: str, b: str, fusiveis_ok: bool = True) -> tuple[float, list[str]]:
    """Resistência de um caminho em série de `a` até `b` (resistências e fusíveis da placa)."""
    from .biblioteca import default

    bib = default()
    melhor: tuple[float, list[str]] = (0.0, [])
    pilha = [(a, 0.0, [], {a})]
    while pilha:
        n, r, refs, vistos = pilha.pop()
        if n == b:
            if not melhor[1] or r < melhor[0]:
                melhor = (r, refs)
            continue
        if len(refs) > 6:
            continue
        for comp, pin in nl.members(n):
            if len(comp.pins) != 2 and not (bib.tipo(comp) == "fusivel"):
                continue
            t = bib.tipo(comp)
            if not (_is_resistor(comp) or t == "fusivel"):
                continue
            outro = next((p for p in comp.pins.values() if p.net and p.net != n), None)
            if outro is None or outro.net in vistos:
                continue
            rr = (valor_de(comp, "R") or 0.0) if _is_resistor(comp) else 0.0
            pilha.append((outro.net, r + rr, refs + [comp.ref], vistos | {outro.net}))
    return melhor


@dataclass
class Rele:
    nome: str
    saida: str  # conector da saída low-side que comanda a bobina (ex.: "J1.6")
    aux: str  # conector do contacto auxiliar (ex.: "J1.13")
    fechado: bool = False
    t_mudanca: float = -1.0  # quando a bobina mudou e o contacto ainda não acompanhou
    bobina: bool = False


@dataclass
class SistemaTracao:
    """Acumulador, relés externos e condensador do inversor."""

    acumulador_v: float = 600.0
    c_uf: float = 200.0
    r_pre_ohm: float = 2000.0
    descarga_s: float = 2.0  # descarga do condensador com os AIR abertos (circuito do inversor)
    sdc_min_v: float = 8.0  # tensão mínima no SDC para as bobinas fecharem
    t_fecho_ms: float = 20.0
    t_abertura_ms: float = 8.0
    reles: dict[str, Rele] = field(default_factory=dict)  # "pre", "air_mais", "air_menos"
    colados: set[str] = field(default_factory=set)
    nao_fecham: set[str] = field(default_factory=set)
    aux_partidos: set[str] = field(default_factory=set)
    f2_aberto: bool = False
    r_bobina_ohm: float = R_BOBINA_OHM
    l_bobina_mh: float = 0.0
    v_cap: float = 0.0
    v_medida: float | None = None
    t: float = 0.0

    def passo(self, dt: float, saidas: dict[str, bool], sdc_v: float, bobinas: dict[str, float] | None = None, v_cap: float | None = None,
              v_medida: float | None = None) -> None:
        """Anda `dt`. Com o circuito no ngspice, `bobinas` é a tensão em cada bobina, `v_cap` a do condensador
        e `v_medida` a do lado do veículo contra o TS−."""
        self.t += dt
        self.v_medida = v_medida
        for nome, r in self.reles.items():
            if bobinas is not None and nome in bobinas:
                bobina = abs(bobinas[nome]) >= self.sdc_min_v and nome not in self.nao_fecham
            else:
                bobina = saidas.get(r.saida, False) and sdc_v >= self.sdc_min_v and nome not in self.nao_fecham
            if bobina != r.bobina:
                r.bobina = bobina
                r.t_mudanca = self.t
            alvo = bobina or nome in self.colados and r.fechado
            if alvo != r.fechado:
                espera = (self.t_fecho_ms if alvo else self.t_abertura_ms) / 1000
                if self.t - r.t_mudanca >= espera:
                    r.fechado = alvo
        if v_cap is not None:
            self.v_cap = v_cap
            return
        fechado = {n: r.fechado for n, r in self.reles.items()}
        c = max(self.c_uf, 1e-3) * 1e-6
        if fechado.get("air_menos") and fechado.get("air_mais"):
            tau = R_CABOS_OHM * c  # AIR+ fechado: só a resistência dos cabos (~50 mΩ)
            alvo = self.acumulador_v
        elif fechado.get("air_menos") and fechado.get("pre") and not self.f2_aberto:
            tau = self.r_pre_ohm * c
            alvo = self.acumulador_v
        else:
            tau = self.descarga_s
            alvo = 0.0
        self.v_cap = alvo + (self.v_cap - alvo) * math.exp(-dt / max(tau, 1e-9))

    def contactos(self) -> dict[str, bool]:
        """Os contactos no circuito: os dos relés (o F2 aberto corta o caminho da pré-carga) e a descarga do
        inversor, que só liga sem nenhum caminho até ao acumulador."""
        f = {n: r.fechado for n, r in self.reles.items()}
        pre = f.get("pre", False) and not self.f2_aberto
        mais, menos = f.get("air_mais", False), f.get("air_menos", False)
        return {"pre": pre, "air_mais": mais, "air_menos": menos, "descarga": not (menos and (mais or pre))}

    def aux(self, nome: str) -> bool:
        """Contacto auxiliar lido pela placa (1 = fechado; um fio partido lê-se aberto)."""
        r = self.reles.get(nome)
        return bool(r and r.fechado and nome not in self.aux_partidos)

    def v_veiculo(self) -> float:
        """Lado do veículo medido contra o TS− do acumulador: com o AIR− aberto, o
        barramento do veículo não está referido ao acumulador e lê-se ~0 V."""
        if self.v_medida is not None:
            return round(self.v_medida, 2) + 0.0  # sem "-0"
        r = self.reles.get("air_menos")
        return self.v_cap if r and r.fechado else 0.0


PARAMS_NUM = {"acumulador_v": "acumulador_v", "c_uf": "c_uf", "r_pre_ohm": "r_pre_ohm", "descarga_s": "descarga_s",
              "sdc_min_v": "sdc_min_v", "t_fecho_ms": "t_fecho_ms", "t_abertura_ms": "t_abertura_ms",
              "r_bobina_ohm": "r_bobina_ohm", "l_bobina_mh": "l_bobina_mh"}
# Valores de peças da netlist do ngspice: com ele a correr já não mudam (o condensador do inversor não se troca a meio).
PARAMS_NO_CIRCUITO = {"c_uf", "r_pre_ohm", "descarga_s", "r_bobina_ohm", "l_bobina_mh"}
NOMES_RELES = {"pre": "relé de pré-carga", "air_mais": "AIR+", "air_menos": "AIR−"}


def sistema_de(det: dict) -> SistemaTracao:
    s = SistemaTracao()
    for k in PARAMS_NUM:
        if det.get(k) is not None:
            setattr(s, k, float(det[k]))
    for nome in NOMES_RELES:
        saida, aux = det.get(f"saida_{nome}"), det.get(f"aux_{nome}")
        if saida:
            s.reles[nome] = Rele(nome, str(saida), str(aux or ""))
    aplicar_falhas(s, det)
    return s


def no_circuito(det: dict, sistema: SistemaTracao, nl: Netlist, canais: list[dict]) -> dict | None:
    """As nets da placa onde o sistema de tração liga e os valores dele, para a netlist do ngspice; None
    se falta alguma (o TS+ do acumulador, o TS− e o lado do veículo). O TS− é o `acumulador_menos` do
    ficheiro ou a referência do ADC isolado que mede o acumulador."""
    from .projeto_sim import _pino

    def net(con) -> str:
        p = _pino(nl, str(con))[1] if con else None
        return p.net if p is not None and p.net else ""

    mais, veiculo = net(det.get("acumulador")), net(det.get("veiculo"))
    menos = net(det.get("acumulador_menos")) or next((c["ref"] for c in canais if mais and c["net"] == mais), "")
    if not (mais and menos and veiculo):
        return None
    sdc, c_f = net(det.get("sdc")), max(sistema.c_uf, 1e-3) * 1e-6
    bobinas = {nome: (sdc, saida, max(sistema.r_bobina_ohm, 1.0), max(sistema.l_bobina_mh, 0.0) * 1e-3)
               for nome, r in sistema.reles.items() if sdc and (saida := net(r.saida))}
    onde = [*(det.get(k) for k in ("acumulador", "acumulador_menos", "veiculo", "entrada_pre", "sdc")), *(r.saida for r in sistema.reles.values())]
    return {"mais": mais, "menos": menos, "veiculo": veiculo, "entrada": net(det.get("entrada_pre")), "c_f": c_f,
            "r_cabos_ohm": R_CABOS_OHM, "r_descarga_ohm": max(sistema.descarga_s, 1e-6) / c_f, "bobinas": bobinas,
            "conectores": {n: str(con) for con in onde if con and (n := net(con))}}


def aplicar_falhas(s: SistemaTracao, det: dict) -> None:
    s.colados = set(det.get("colados") or [])
    s.nao_fecham = set(det.get("nao_fecham") or [])
    s.aux_partidos = set(det.get("aux_partidos") or [])
    s.f2_aberto = bool(det.get("f2_aberto", False))


def periferico_pre_carga(eid: str, conector: str, par: dict, det: dict, nl: Netlist, amb) -> Periferico:
    """`[[externo]]` tipo "pre_carga": valida os pinos e tira a resistência de pré-carga da placa."""
    ref = conector.split(".")[0]
    for k in PARAMS_NUM:
        if par.get(k) is not None:
            det[k] = float(par[k])
    for k in ("colados", "nao_fecham", "aux_partidos"):
        if par.get(k) is not None:
            det[k] = [str(x) for x in par[k]]
    det["f2_aberto"] = bool(par.get("f2_aberto", det.get("f2_aberto", False)))
    for nome in NOMES_RELES:
        for papel in ("saida", "aux"):
            v = par.get(f"{papel}_{nome}")
            if v:
                det[f"{papel}_{nome}"] = str(v)
    for k in ("acumulador", "acumulador_menos", "entrada_pre", "veiculo", "sdc"):
        if par.get(k):
            det[k] = str(par[k])
    # Resistência de pré-carga: o caminho na placa entre a saída do relé e o lado do veículo
    if par.get("r_pre_ohm") is None and det.get("entrada_pre") and det.get("veiculo"):
        from .projeto_sim import _pino

        a, b = _pino(nl, det["entrada_pre"])[1], _pino(nl, det["veiculo"])[1]
        if a is not None and b is not None and a.net and b.net:
            r, refs = resistencia_entre(nl, a.net, b.net)
            if refs and r > 0:
                det["r_pre_ohm"], det["r_pre_refs"] = r, refs
    if not det.get("r_pre_ohm"):
        amb.avisos.append(Aviso("aviso", f"{eid}: não encontrei a resistência de pré-carga na placa; uso 2 kΩ (põe r_pre_ohm).", [ref], "config"))
        det["r_pre_ohm"] = 2000.0
    for nome in NOMES_RELES:
        if not det.get(f"saida_{nome}"):
            amb.avisos.append(Aviso("aviso", f"{eid}: falta saida_{nome} (o pino low-side que comanda o {NOMES_RELES[nome]}).", [ref], "config"))
    det.setdefault("acumulador_v", 600.0)
    det.setdefault("c_uf", 200.0)
    return Periferico("pre_carga", eid, -1, "", "", det, local="externo", conector=conector)


def periferico_can(eid: str, conector: str, par: dict, det: dict, amb) -> Periferico:
    per = par.get("periodicos", det.get("periodicos", []))
    if isinstance(per, str):
        per = [x for x in per.split(";") if x]
    per = [str(x).strip() for x in per] if isinstance(per, list) else [str(per)]
    mal = [x for x in per if not valida_frame(x, True)]
    if mal:  # o QEMU recusava-as e a simulação não arrancava
        amb.avisos.append(Aviso("erro", f"{eid}: mensagens CAN mal escritas, que não se enviam: {', '.join(mal)}. Esperava "
                                "ID#dados@ms em hexadecimal, com o período em ms (ex.: \"100#01@50\"; um ID de 29 bits leva um x antes).",
                                [], "config"))
    det["periodicos"] = [x for x in per if x not in mal]
    if par.get("descodificar"):
        det["descodificar"] = dict(par["descodificar"])
    return Periferico("can", eid, -1, "", "", det, local="externo", conector=conector)


_FRAME = re.compile(r"^(x?[0-9A-Fa-f]{1,8})#([0-9A-Fa-f]{0,16})(?:@(\d+))?$")


def valida_frame(txt: str, periodo: bool) -> bool:
    """`ID#dados` (com "@ms" se `periodo`): o que o nó do QEMU (pcbsim_can.c) aceita. O ID é de 11 bits,
    ou de 29 com um "x" antes."""
    m = _FRAME.match(txt.strip())
    if not m or len(m.group(2)) % 2 or bool(m.group(3)) != periodo:
        return False
    ident = m.group(1)
    if int(ident.lstrip("x"), 16) > (0x1FFFFFFF if ident.startswith("x") else 0x7FF):
        return False
    return not periodo or 0 < int(m.group(3)) <= 3_600_000
