"""Energia: consumo de cada rail, reguladores, fontes e baterias que descarregam.

Na preparação (`construir`), junta o que o modelo elétrico DC já calculou: a
corrente que cada circuito de GPIO tira de cada rail com o pino a 0, a 1 ou solto,
o consumo do MCU e dos LEDs de alimentação, e a árvore de alimentação (fontes ->
reguladores/fusíveis/díodos -> rails).

Durante a simulação (`Energia.passo`), com o estado dos GPIOs do firmware:
1. soma as correntes de cada rail e sobe-as pela árvore até às fontes (um LDO tira
   da entrada a corrente da saída mais a sua corrente de repouso);
2. desce as tensões: bateria (tensão em vazio pela carga, menos a queda na
   resistência interna), queda dos reguladores com a corrente, díodos;
3. descarrega as baterias e diz se o MCU fica abaixo da tensão mínima (brownout).

Não chama a IA e não precisa do QEMU (os testes usam um estado de GPIO falso).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .biblioteca import Biblioteca, nao_montado, valor_si
from .eletrico import dropout_min
from .board import Ambiente, Aviso, _is_rail
from .netlist import Netlist
from .nomes import e_massa

# Tensão em vazio de uma célula de lítio pela carga (%), de 3,0 a 4,2 V.
OCV_LITIO = [(0, 3.0), (5, 3.3), (10, 3.45), (20, 3.6), (40, 3.7), (60, 3.8), (80, 3.95), (100, 4.2)]
I_MCU_PADRAO = 0.05  # ESP32 a correr, sem Wi-Fi nem BT (datasheet: 20-68 mA)
I_MODULO = {"ecra": 0.015, "sensor": 0.001}  # OLED com metade dos píxeis acesos; SHT3x a medir


def _interp(tab, x):
    x = max(tab[0][0], min(tab[-1][0], x))
    for (x0, y0), (x1, y1) in zip(tab, tab[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y1
    return tab[-1][1]


@dataclass
class Ligacao:
    """Passagem de energia de um rail para outro: regulador, fusível, bobine ou díodo."""

    ref: str
    tipo: str  # "regulador" | "passa" | "diodo"
    entrada: str
    saida: str
    vout: float = 0.0
    dropout: float = 0.0
    i_max: float = 0.0
    iq: float = 0.0  # corrente de repouso do regulador
    dropout_min: float = 0.0  # queda com corrente quase nula
    queda: float = 0.0  # díodo
    eficiencia: float = 0.0  # regulador comutado (buck): 0 = linear (corrente de entrada = de saída)
    vin_nominal: float = 0.0  # tensão de entrada do buck, para passar a corrente para a entrada


@dataclass
class Fonte:
    ref: str
    tipo: str  # "fonte" | "bateria"
    net: str
    tensao: float
    corrente_max: float | None = None
    # bateria
    capacidade_mah: float = 0.0
    carga_pct: float = 100.0
    r_interna: float = 0.0
    celulas: float = 1.0  # tensão nominal / 3,7 V

    def tensao_vazio(self) -> float:
        if self.tipo != "bateria":
            return self.tensao
        return _interp(OCV_LITIO, self.carga_pct) * self.celulas


@dataclass
class Estado:
    """Uma fotografia da energia num instante."""

    correntes: dict[str, float]  # rail -> A (o que os circuitos ligados ao rail tiram)
    tensoes: dict[str, float]  # rail -> V
    fontes: dict[str, dict]  # ref -> {tensao, corrente, carga_pct, autonomia_h, ...}
    reguladores: dict[str, dict]  # ref -> {vin, vout, i, potencia, ...}
    mcu_v: float | None
    brownout: bool
    avisos: list[str] = field(default_factory=list)
    totais: dict[str, float] = field(default_factory=dict)  # rail -> A, com o que os rails a jusante tiram

    def para_dict(self) -> dict:
        return {
            "correntes_ma": {k: round(v * 1000, 2) for k, v in self.correntes.items()},
            "tensoes": {k: round(v, 3) for k, v in self.tensoes.items()},
            "fontes": self.fontes,
            "reguladores": self.reguladores,
            "mcu_v": round(self.mcu_v, 3) if self.mcu_v is not None else None,
            "brownout": self.brownout,
            "avisos": self.avisos,
        }


@dataclass
class Energia:
    fontes: list[Fonte]
    ligacoes: list[Ligacao]
    consumo_gpio: dict[int, dict[str, dict[str, float]]]
    fixo: dict[str, float]  # rail -> A sempre (MCU, LEDs de alimentação, módulos I2C)
    mcu_rail: str | None
    mcu_v_min: float
    mcu_ref: str = ""
    acelerar: float = 1.0  # a bateria descarrega N vezes mais depressa que o tempo real
    i_mcu: float = 0.0  # consumo do MCU a correr (já somado em `fixo`)
    i_mcu_reset: float = 0.002  # em reset (EN a 0 ou brownout) o ESP32 gasta poucos mA
    em_reset: bool = False

    # --- correntes -------------------------------------------------------------
    def correntes(self, niveis: dict[int, str]) -> dict[str, float]:
        """Corrente tirada de cada rail pelos circuitos, com o nível de cada GPIO ("0", "1", "z")."""
        out = dict(self.fixo)
        if self.em_reset and self.mcu_rail:
            out[self.mcu_rail] = out.get(self.mcu_rail, 0.0) - self.i_mcu + self.i_mcu_reset
        for g, por_nivel in self.consumo_gpio.items():
            d = por_nivel.get(niveis.get(g, "z")) or por_nivel.get("z") or {}
            for rail, i in d.items():
                if rail == "_gpio":
                    if i > 0 and self.mcu_rail:  # o pino a 1 dá corrente tirada da alimentação do MCU
                        out[self.mcu_rail] = out.get(self.mcu_rail, 0.0) + i
                elif i > 0:
                    out[rail] = out.get(rail, 0.0) + i
        return out

    def _subir(self, cargas: dict[str, float]) -> dict[str, float]:
        """Soma em cada rail o que os rails a jusante lhe tiram (pela árvore)."""
        total = dict(cargas)
        # Das folhas para a raiz: repete até estabilizar (a árvore é pequena).
        ordem = self._ordem()
        for lig in reversed(ordem):
            i = total.get(lig.saida, 0.0)
            if i <= 0 and lig.tipo != "regulador":
                continue
            if lig.tipo == "regulador" and lig.eficiencia > 0 and lig.vin_nominal > 0:
                # Buck: a potência passa (com perdas), não a corrente.
                extra = i * lig.vout / (lig.vin_nominal * lig.eficiencia) + lig.iq
            else:
                extra = i + (lig.iq if lig.tipo == "regulador" else 0.0)
            total[lig.entrada] = total.get(lig.entrada, 0.0) + extra
        return total

    def _ordem(self) -> list[Ligacao]:
        """Ligações das fontes para as folhas. Um rail que pode ser alimentado por vários
        caminhos (ex.: 12 V e USB ligados por díodos em OR) fica com o de tensão mais alta."""
        v = {f.net: f.tensao_vazio() for f in self.fontes}
        escolhida: dict[str, Ligacao] = {}
        for _ in range(len(self.ligacoes) + 1):
            mudou = False
            for lig in self.ligacoes:
                if lig.entrada not in v or lig.saida in v and lig.saida not in escolhida and lig.saida in {f.net for f in self.fontes}:
                    continue
                vin = v[lig.entrada]
                if lig.tipo == "regulador":
                    out = max(0.0, min(lig.vout, vin - lig.dropout_min))
                elif lig.tipo == "diodo":
                    out = vin - lig.queda
                else:
                    out = vin
                if out > v.get(lig.saida, float("-inf")) + 1e-6:
                    v[lig.saida] = out
                    escolhida[lig.saida] = lig
                    mudou = True
            if not mudou:
                break
        # Ordem: cada ligação depois da que alimenta a sua entrada.
        ordem, feitas = [], {f.net for f in self.fontes}
        resto = list(escolhida.values())
        while resto:
            prontas = [lig for lig in resto if lig.entrada in feitas]
            if not prontas:
                break
            for lig in prontas:
                ordem.append(lig)
                feitas.add(lig.saida)
                resto.remove(lig)
        return ordem

    # --- passo -----------------------------------------------------------------
    def passo(self, niveis: dict[int, str], dt_s: float = 0.0, extra: dict[str, float] | None = None) -> Estado:
        """`extra`: corrente (A) por rail que vem de fora das tabelas por GPIO — numa placa
        sem MCU, a que a solução DC do circuito tira a cada rail."""
        cargas = self.correntes(niveis)
        for net, i in (extra or {}).items():
            cargas[net] = cargas.get(net, 0.0) + max(i, 0.0)
        total = self._subir(cargas)
        tensoes: dict[str, float] = {}
        fontes: dict[str, dict] = {}
        avisos: list[str] = []
        por_net: dict[str, list[Fonte]] = {}
        for f in self.fontes:
            por_net.setdefault(f.net, []).append(f)
        for net, fs in por_net.items():
            i = total.get(net, 0.0)
            # Várias fontes no mesmo rail: ganha a de tensão mais alta (como com díodos).
            f = max(fs, key=lambda x: x.tensao_vazio())
            v = max(0.0, f.tensao_vazio() - i * f.r_interna)
            if f.tipo == "bateria" and dt_s > 0 and f.capacidade_mah > 0:
                gasto = i * 1000 * dt_s * self.acelerar / 3600  # mAh
                f.carga_pct = max(0.0, f.carga_pct - 100 * gasto / f.capacidade_mah)
                v = max(0.0, f.tensao_vazio() - i * f.r_interna)
            tensoes[net] = v
            info = {"tensao": round(v, 3), "corrente_ma": round(i * 1000, 2), "tipo": f.tipo}
            if f.tipo == "bateria":
                info["carga_pct"] = round(f.carga_pct, 2)
                info["autonomia_h"] = round(f.capacidade_mah * f.carga_pct / 100 / (i * 1000), 2) if i > 1e-6 else None
                info["acelerar"] = self.acelerar
            if f.corrente_max and i > f.corrente_max:
                info["excesso"] = True
                avisos.append(f"{f.ref}: o circuito pede {i * 1000:.0f} mA e a fonte só dá {f.corrente_max * 1000:.0f} mA.")
            fontes[f.ref] = info
        reguladores: dict[str, dict] = {}
        for lig in self._ordem():
            vin = tensoes.get(lig.entrada)
            if vin is None:
                continue
            i = total.get(lig.saida, 0.0)
            if lig.tipo == "regulador":
                # Queda do LDO cresce com a corrente (o valor da ficha é à corrente máxima).
                drop = lig.dropout_min + (lig.dropout - lig.dropout_min) * min(i / lig.i_max, 1.5) if lig.i_max else lig.dropout
                vout = max(0.0, min(lig.vout, vin - drop))
                reguladores[lig.ref] = {
                    "entrada": lig.entrada, "saida": lig.saida, "vin": round(vin, 3), "vout": round(vout, 3),
                    "corrente_ma": round(i * 1000, 2), "potencia_w": round(vout * i * (1 / lig.eficiencia - 1) if lig.eficiencia > 0 else max(vin - vout, 0) * i, 3),
                    "fora_de_regulacao": vout < lig.vout - 0.02,
                }
                if lig.i_max and i > lig.i_max:
                    avisos.append(f"{lig.ref}: {i * 1000:.0f} mA na saída, acima do máximo do regulador ({lig.i_max * 1000:.0f} mA).")
                if vout < lig.vout - 0.02 and vin > 0.5:
                    n = lambda x: f"{x:.2f}".replace(".", ",")  # noqa: E731
                    avisos.append(f"{lig.ref}: só tem {n(vin)} V na entrada; a saída cai para {n(vout)} V (precisa de {n(lig.vout + drop)} V).")
            elif lig.tipo == "diodo":
                vout = max(0.0, vin - lig.queda)
            else:
                vout = vin
            if vout > tensoes.get(lig.saida, -1):
                tensoes[lig.saida] = vout
        mcu_v = tensoes.get(self.mcu_rail) if self.mcu_rail else None
        brown = mcu_v is not None and mcu_v < self.mcu_v_min
        if brown:
            n = lambda x: f"{x:.2f}".replace(".", ",")  # noqa: E731
            avisos.append(f"{self.mcu_ref or 'MCU'} com {n(mcu_v)} V, abaixo do mínimo ({n(self.mcu_v_min)} V): o chip reinicia (brownout).")
        return Estado(cargas, tensoes, fontes, reguladores, mcu_v, brown, avisos, total)

    def resumo(self, extra_base: dict[str, float] | None = None, extra_max: dict[str, float] | None = None,
               maximo: str = "com as saídas ligadas") -> str:
        """Consumo típico e máximo, para o `pcbsim validar`. `extra_base`/`extra_max`: corrente
        por rail que vem do circuito (placa sem MCU: a solução DC em repouso e no pior caso)."""
        gpios = list(self.consumo_gpio)
        base = self.passo({g: "z" for g in gpios}, extra=extra_base)
        # Máximo: cada GPIO no nível que mais consome.
        pior = {}
        for g in gpios:
            def soma(n, g=g):
                return sum(max(v, 0) for k, v in self.consumo_gpio[g].get(n, {}).items())
            pior[g] = max(("0", "1", "z"), key=soma)
        maxi = self.passo(pior, extra=extra_max)
        linhas = []
        for ref, f in base.fontes.items():
            fm = maxi.fontes.get(ref, f)
            linhas.append(f"{ref}: {f['corrente_ma']:.0f} mA em repouso, até {fm['corrente_ma']:.0f} mA {maximo}"
                          + (f" (autonomia {fm['autonomia_h']:.1f} h no pior caso)" if fm.get("autonomia_h") else ""))
        for ref, r in maxi.reguladores.items():
            linhas.append(f"{ref}: {r['vin']:.2f} V → {r['vout']:.2f} V, até {r['corrente_ma']:.0f} mA, {r['potencia_w']:.2f} W")
        return "\n".join(x.replace(".", ",") for x in linhas)


def construir(nl: Netlist, bib: Biblioteca, amb: Ambiente, res) -> Energia:
    """Junta a árvore de alimentação e os consumos que o modelo elétrico calculou."""
    fontes = []
    for p in amb.perifericos:
        if p.tipo not in ("fonte", "bateria") or not p.net or p.detalhes.get("avaria"):
            continue
        d = p.detalhes
        v = float(d.get("tensao_v") or 0)
        f = Fonte(p.ref, p.tipo, p.net, v, d.get("corrente_max_a"))
        if p.tipo == "bateria":
            f.capacidade_mah = float(d.get("capacidade_mah") or 1000)
            f.carga_pct = float(d.get("carga_pct", 100))
            f.r_interna = float(d.get("resistencia_ohm", 0.15))
            f.celulas = (v / 3.7) if v > 0 else 1.0
        fontes.append(f)
    ligacoes = []
    for comp in nl.components.values():
        if nao_montado(comp):
            continue
        r = bib.identificar(comp)
        if r is None:
            continue
        e = r.peca.eletrico
        if r.tipo == "regulador":
            pi, po = r.pino("entrada"), r.pino("saida")
            if pi and po and pi.net and po.net:
                ligacoes.append(Ligacao(comp.ref, "regulador", pi.net, po.net, e.get("vout_v", 0.0), e.get("dropout_v", 0.0),
                                        e.get("i_max_a", 0.0), e.get("iq_a", 0.005), dropout_min(e),
                                        eficiencia=float(e.get("eficiencia", 0.0)), vin_nominal=float(amb.rails.get(pi.net, 0.0))))
        elif r.tipo in ("fusivel", "bobine") or (r.tipo == "resistencia" and (valor_si(comp.value) or 1) < 1):
            pins = list(comp.pins.values())
            if len(pins) >= 2 and pins[0].net and pins[1].net:
                ligacoes.append(Ligacao(comp.ref, "passa", pins[0].net, pins[1].net))
                ligacoes.append(Ligacao(comp.ref, "passa", pins[1].net, pins[0].net))
        elif r.tipo == "diodo":
            an, ka = r.pino("anodo"), r.pino("catodo")
            if an and ka and an.net and ka.net and not e_massa(ka.net):
                ligacoes.append(Ligacao(comp.ref, "diodo", an.net, ka.net, queda=e.get("vf_v", 0.7)))
    fixo = dict(res.consumo_fixo)
    mcu_rail, v_min, mcu_ref, i_mcu = None, 3.0, "", 0.0
    if amb.mcu is not None:
        mcu_ref = amb.mcu.ref
        comp = nl.components.get(mcu_ref)
        r = bib.identificar(comp) if comp else None
        sup = r.pino("alimentacao") if r else None
        if sup is not None and sup.net:
            mcu_rail = sup.net
            i_mcu = (r.peca.eletrico.get("i_ativo_a") if r else None) or I_MCU_PADRAO
            fixo[mcu_rail] = fixo.get(mcu_rail, 0.0) + i_mcu
            v_min = (r.peca.eletrico.get("v_min_alim_v") if r else None) or 3.0
    # Módulos I2C: tiram do rail que chega ao conector (se houver um), senão do MCU.
    for p in amb.perifericos:
        if p.tipo in I_MODULO and not p.detalhes.get("avaria"):
            comp = nl.components.get(p.conector.split(".")[0])
            rail = next((q.net for q in (comp.pins.values() if comp else []) if q.net and _is_rail(q.net) and q.net in amb.rails and amb.rails[q.net] > 0), mcu_rail)
            if rail:
                fixo[rail] = fixo.get(rail, 0.0) + I_MODULO[p.tipo]
    # Rails que só têm consumo mas nenhuma fonte a montante não contam (placa sem fonte).
    return Energia(fontes, ligacoes, {g: dict(c) for g, c in res.consumo.items()}, fixo, mcu_rail, v_min, mcu_ref, i_mcu=i_mcu)


def avisos_estaticos(en: Energia) -> list[Aviso]:
    """Avisos do consumo máximo: fonte ou regulador que não aguentam todas as saídas ligadas."""
    gpios = list(en.consumo_gpio)
    pior = {}
    for g in gpios:
        pior[g] = max(("0", "1", "z"), key=lambda n, g=g: sum(max(v, 0) for v in en.consumo_gpio[g].get(n, {}).values()))
    est = en.passo(pior)
    out = []
    for txt in est.avisos:
        ref = txt.split(":")[0]
        out.append(Aviso("aviso", txt + " (com todas as saídas ligadas)", [ref], "energia"))
    return out
