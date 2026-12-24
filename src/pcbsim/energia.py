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

As passagens da árvore (`Ligacao`, montadas no `alimentacao.py`) podem abrir e fechar: um
interruptor em série, o contacto de um relé, um MOSFET ou o EN de um regulador. `Energia.comandar`
põe-nas pelo que a solução DC da placa dá nesse instante; o que fica a jusante de uma
passagem aberta fica a 0 V.

Não chama a IA e não precisa do QEMU (os testes usam um estado de GPIO falso).
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from . import pwm
from .biblioteca import Biblioteca
from .board import Ambiente, Aviso, _is_rail
from .netlist import Netlist
from .nomes import e_massa

# Tensão em vazio de uma célula de lítio pela carga (%), de 3,0 a 4,2 V.
OCV_LITIO = [(0, 3.0), (5, 3.3), (10, 3.45), (20, 3.6), (40, 3.7), (60, 3.8), (80, 3.95), (100, 4.2)]
I_MCU_PADRAO = 0.05  # ESP32 a correr, sem Wi-Fi nem BT (datasheet: 20-68 mA)
I_MODULO = {"ecra": 0.015, "sensor": 0.001}  # OLED com metade dos píxeis acesos; SHT3x a medir
V_MASSA_MAX = 0.3  # V: o pino de massa de um regulador acima disto não está na massa
VBE_LIGA = 0.55  # V: a partir daqui um PNP em série na alimentação conduz
MAX_ITER = 12  # um transístor que liga muda as tensões, que podem ligar outro
I_MINIMA = 1e-6  # A: abaixo disto é fuga ou erro de arredondamento


def _interp(tab, x):
    x = max(tab[0][0], min(tab[-1][0], x))
    for (x0, y0), (x1, y1) in zip(tab, tab[1:]):
        if x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y1
    return tab[-1][1]


@dataclass
class Comando:
    """O que liga e desliga uma passagem: a porta de um MOSFET, a base de um PNP, ou o EN e o
    pino de massa de um regulador. As tensões vêm da solução DC da placa."""

    net: str = ""  # porta, base ou EN ("": não tem)
    fonte: str = ""  # transístor: a net da fonte (ou do emissor), a que a tensão de comando se refere
    canal_p: bool = False
    bipolar: bool = False
    vth: float = 0.0  # MOSFET: |Vgs(th)| e |Vgs| a que a ficha dá o Rds(on)
    von: float = 0.0
    v_desliga: float = 0.0  # EN: até aqui o regulador está desligado
    v_liga: float = 0.0  # EN: a partir daqui está ligado (pelo meio, a datasheet não garante)
    solto: bool | None = None  # EN solto: ligado, desligado, ou a ficha não diz (None)
    massa: str = ""  # regulador: a net do pino de massa, se não é a massa da placa
    sem_fb: str = ""  # regulador ajustável: porque é que o FB não segue a saída (não regula)
    livre: tuple[str, ...] = ()  # peças ligadas à net que a podem comandar e não se simulam
    suposto: bool = False  # só uma dessas peças o pode ligar: supõe-se ligado

    def valor(self, nets: dict[str, float | None]) -> float | None:
        """A tensão de comando (Vgs ou Veb em módulo, tensão no EN); None = net solta."""
        v = nets.get(self.net)
        if v is None or not self.fonte:
            return v
        vs = nets.get(self.fonte) or 0.0
        return vs - v if self.canal_p else v - vs


@dataclass
class Ligacao:
    """Passagem de energia de um rail para outro: regulador, fusível, bobine, díodo, interruptor,
    contacto de relé ou transístor em série."""

    ref: str
    tipo: str  # "regulador" | "passa" | "diodo" | "interruptor" | "contacto" | "transistor"
    entrada: str
    saida: str
    vout: float = 0.0
    dropout: float = 0.0
    i_max: float = 0.0
    iq: float = 0.0  # corrente de repouso do regulador
    dropout_min: float = 0.0  # queda com corrente quase nula
    queda: float = 0.0  # díodo; num transístor, a do díodo interno que passa neste sentido mesmo desligado
    eficiencia: float = 0.0  # regulador comutado (buck): 0 = linear (corrente de entrada = de saída)
    vin_nominal: float = 0.0  # tensão de entrada do buck, para passar a corrente para a entrada
    vin_min: float = 0.0  # conversor isolado ou elevador: dá `vout` com a entrada a partir daqui (0: LDO ou buck)
    r: float = 0.0  # resistência em série; num MOSFET, o Rds(on)
    vsat: float = 0.0  # PNP a conduzir: Vce(sat)
    chave: str = ""  # a mesma nos dois sentidos de uma peça ("SW1", "K1:no")
    comando: Comando | None = None  # transístor ou regulador que se liga e desliga
    fecha_com: bool = True  # interruptor ou contacto: fechado com a peça ligada (True) ou desligada (o outro lado)
    fechada: bool = True  # interruptor: como começa
    fixa: bool = False  # jumper de solda: fica como está (não se muda na janela)
    divisor: tuple[str, ...] = ()  # regulador ajustável: as peças ligadas ao FB que dão a tensão da saída
    # Regulador cuja tensão é a do nome da net: a peça do divisor que não se simula, ou ele próprio se a ficha não a sabe.
    vout_suposta: str = ""

    def __post_init__(self):
        self.chave = self.chave or self.ref

    @property
    def comandada(self) -> bool:
        return self.comando is not None or self.tipo in ("interruptor", "contacto")

    def interruptor_fechado(self, fechados: dict[str, bool] | None) -> bool:
        """Este contacto do interruptor está fechado, com os botões e interruptores assim (os que faltam
        ficam como começam)?"""
        return (self.fechada if self.fixa else (fechados or {}).get(self.ref, self.fechada)) == self.fecha_com

    def conduz(self, nets: dict[str, float | None]) -> tuple[bool, float]:
        """(liga?, resistência do canal) com as tensões da solução DC; só para as que têm `comando`."""
        c = self.comando
        if c is None:
            return True, self.r
        if self.tipo == "regulador":
            if c.sem_fb:
                return False, 0.0
            if c.massa:
                v = nets.get(c.massa)
                if v is None or abs(v) > V_MASSA_MAX:
                    return False, 0.0
            if not c.net or c.suposto:
                return True, 0.0
            v = c.valor(nets)
            return (c.solto is not False, 0.0) if v is None else (v > c.v_desliga, 0.0)
        if c.suposto:
            return True, self.r
        v = c.valor(nets)
        if v is None:
            return False, 0.0
        if c.bipolar:
            return v >= VBE_LIGA, 0.0
        if v <= c.vth:
            return False, 0.0
        return True, self.r * max(c.von - c.vth, 0.1) / (v - c.vth)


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
    conector: str = ""  # o pino do conector onde liga ("J1.1")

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
    passagens: dict[str, float] = field(default_factory=dict)  # chave da peça em série na alimentação ("SW1", "K1:no") -> A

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
    rails: set[str] = field(default_factory=set)  # nets da árvore: as que nada alimenta agora ficam a 0 V
    abertas: set[str] = field(default_factory=set)  # chaves das passagens abertas agora
    arranque: set[str] = field(default_factory=set)  # as que estão abertas quando a placa recebe energia
    nunca: set[str] = field(default_factory=set)  # as que nada na placa fecha
    r_canal: dict[str, float] = field(default_factory=dict)  # MOSFET -> resistência do canal agora
    fixo_circuito: dict[str, float] = field(default_factory=dict)  # a parte de `fixo` que a solução DC também dá (LEDs de alimentação...)

    # --- passagens que abrem e fecham --------------------------------------------
    @property
    def comandadas(self) -> bool:
        return any(lig.comandada for lig in self.ligacoes)

    def comandar(self, sol, fechados: dict[str, bool] | None = None) -> bool:
        """Abre e fecha as passagens pela solução DC `sol` e pelos interruptores (`fechados`);
        True se alguma mudou (as tensões mudam: é preciso outro `passo` e outra solução)."""
        abertas: set[str] = set()
        r_canal: dict[str, float] = {}
        for lig in self.ligacoes:
            if lig.tipo == "interruptor":
                ligado = lig.interruptor_fechado(fechados)
            elif lig.tipo == "contacto":
                ligado = bool(sol.reles.get(lig.ref)) == lig.fecha_com
            elif lig.comando is not None:
                ligado, r = lig.conduz(sol.nets)
                if ligado and r:
                    r_canal[lig.chave] = r
            else:
                continue
            if not ligado:
                abertas.add(lig.chave)
        mudou = abertas != self.abertas or any(
            abs(r - self.r_canal.get(k, 0.0)) > 0.1 * r for k, r in r_canal.items())
        self.abertas, self.r_canal = abertas, r_canal
        return mudou

    def arrancar(self, placa, niveis: dict[int, str] | None = None, fechados: dict[str, bool] | None = None, externas: dict | None = None):
        """A placa a receber energia: começa com tudo o que é comandado desligado e liga o que o
        circuito manda ligar, até estabilizar. Devolve a solução DC (`dc.Solucao`) com que ficou."""
        self.abertas = {lig.chave for lig in self.ligacoes if lig.comandada}
        self.r_canal = {}
        for _ in range(MAX_ITER):
            est = self.passo(niveis or {})
            sol = placa.resolver(niveis or {}, est.tensoes, est, fechados, externas)
            if not self.comandar(sol, fechados):
                break
        return sol

    def ensaiar(self, placa, niveis: dict[int, str] | None = None, fechados: dict[str, bool] | None = None, externas: dict | None = None):
        """A solução DC com a placa a arrancar nestas condições, sem mudar o estado da energia nem o dos relés."""
        guardado = self.abertas, self.r_canal, dict(placa.reles)
        placa.reles = dict.fromkeys(placa.reles, False)
        try:
            if not self.comandadas:  # as tensões são sempre as nominais
                return placa.resolver(niveis, None, None, fechados, externas)
            return self.arrancar(placa, niveis, fechados, externas)
        finally:
            self.abertas, self.r_canal, placa.reles = guardado

    def situacao(self, placa, niveis: dict[int, str] | None = None, fechados: dict[str, bool] | None = None,
                 externas: dict | None = None) -> tuple[Estado, object]:
        """(Estado, `dc.Solucao`) da placa alimentada com os GPIO e os interruptores assim, sem mudar o estado
        da energia nem o dos relés."""
        guardado = self.abertas, self.r_canal, dict(placa.reles)
        placa.reles = dict.fromkeys(placa.reles, False)
        try:
            sol = self.arrancar(placa, niveis, fechados, externas)
            est = self.passo(niveis or {}, circuito=placa.consumo(sol))
            return est, placa.resolver(niveis, est.tensoes, est, fechados, externas)
        finally:
            self.abertas, self.r_canal, placa.reles = guardado

    @contextmanager
    def tudo_ligado(self):
        """Com ligado tudo o que se pode ligar na alimentação (para o consumo máximo)."""
        guardado = self.abertas, self.r_canal
        self.abertas, self.r_canal = set(self.nunca), {}
        try:
            yield
        finally:
            self.abertas, self.r_canal = guardado

    def manter(self, antes: Energia) -> None:
        """A janela mudou um externo com a placa ligada: as passagens da alimentação ficam como estavam."""
        novas, velhas = ({lig.chave for lig in e.ligacoes} for e in (self, antes))
        self.abertas = antes.abertas & novas | self.abertas - velhas
        self.r_canal = {k: r for k, r in antes.r_canal.items() if k in novas}

    def _saida(self, lig: Ligacao, vin: float, i: float) -> float:
        """Tensão à saída de uma passagem com `vin` à entrada e a corrente `i`."""
        aberta = lig.chave in self.abertas
        if lig.tipo == "regulador":
            if aberta:
                return 0.0
            if lig.vin_min:
                return lig.vout if vin >= lig.vin_min else 0.0
            # Queda do LDO cresce com a corrente (o valor da ficha é à corrente máxima).
            drop = lig.dropout_min + (lig.dropout - lig.dropout_min) * min(i / lig.i_max, 1.5) if lig.i_max and i > 0 else (
                lig.dropout if i > 0 else lig.dropout_min)
            return max(0.0, min(lig.vout, vin - drop))
        if lig.tipo == "diodo":
            return max(0.0, vin - lig.queda)
        interno = vin - lig.queda if lig.queda > 0 else 0.0  # o díodo interno do MOSFET
        if aberta:
            return max(0.0, interno)
        return max(0.0, interno, vin - lig.vsat - i * self.r_canal.get(lig.chave, lig.r))

    # --- correntes -------------------------------------------------------------
    def correntes(self, niveis: dict[int, str], circuito: dict[str, float] | None = None) -> dict[str, float]:
        """Corrente tirada de cada rail pelos circuitos, com o nível de cada GPIO ("0", "1", "z").

        `circuito`: a que a solução DC da placa dá neste instante (`dc.PlacaDC.consumo`), em vez da
        das tabelas por GPIO: conta também o que os botões, os relés e as outras peças gastam."""
        out = dict(self.fixo)
        if self.em_reset and self.mcu_rail:
            out[self.mcu_rail] = out.get(self.mcu_rail, 0.0) - self.i_mcu + self.i_mcu_reset
        if circuito is not None:
            for net, i in self.fixo_circuito.items():
                out[net] = max(out.get(net, 0.0) - i, 0.0)
            for net, i in circuito.items():
                out[net] = out.get(net, 0.0) + max(i, 0.0)
            return out
        for g, por_nivel in self.consumo_gpio.items():
            n = niveis.get(g, "z")
            f = pwm.fracao(n)
            if f is None:
                d = por_nivel.get(n) or por_nivel.get("z") or {}
            else:  # PWM: a média no tempo
                a, b = por_nivel.get("0") or {}, por_nivel.get("1") or {}
                d = {k: (1 - f) * max(a.get(k, 0.0), 0.0) + f * max(b.get(k, 0.0), 0.0) for k in {**a, **b}}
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
                if lig.chave in self.abertas and not lig.queda:
                    continue
                out = self._saida(lig, v[lig.entrada], 0.0)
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
    def passo(self, niveis: dict[int, str], dt_s: float = 0.0, circuito: dict[str, float] | None = None,
              medidas: dict[str, float] | None = None) -> Estado:
        """`circuito`: corrente (A) que a solução DC da placa tira a cada rail, em vez das tabelas por
        GPIO (ver `correntes`). `medidas`: a corrente total da fonte ou do regulador de cada rail (do
        ngspice, com o MCU e o que os reguladores tiram da entrada), em vez da soma pela árvore."""
        cargas = self.correntes(niveis, circuito)
        total = self._subir(cargas)
        if medidas:
            total.update({net: max(i, 0.0) for net, i in medidas.items()})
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
        passagens: dict[str, float] = {}
        for lig in self._ordem():
            vin = tensoes.get(lig.entrada)
            if vin is None:
                continue
            i = total.get(lig.saida, 0.0)
            vout = self._saida(lig, vin, i)
            if lig.tipo != "regulador":
                passagens[lig.chave] = i
            else:
                reguladores[lig.ref] = {
                    "entrada": lig.entrada, "saida": lig.saida, "vin": round(vin, 3), "vout": round(vout, 3),
                    "corrente_ma": round(i * 1000, 2), "potencia_w": round(vout * i * (1 / lig.eficiencia - 1) if lig.eficiencia > 0 else max(vin - vout, 0) * i, 3),
                    "fora_de_regulacao": vout < lig.vout - 0.02,
                }
                if lig.i_max and i > lig.i_max:
                    avisos.append(f"{lig.ref}: {i * 1000:.0f} mA na saída, acima do máximo do regulador ({lig.i_max * 1000:.0f} mA).")
                if vout < lig.vout - 0.02 and vin > 0.5:
                    n = lambda x: f"{x:.2f}".replace(".", ",")  # noqa: E731
                    avisos.append(f"{lig.ref}: só tem {n(vin)} V na entrada; a saída cai para {n(vout)} V (precisa de {n(lig.vin_min or lig.vout + vin - vout)} V).")
            if vout > tensoes.get(lig.saida, -1):
                tensoes[lig.saida] = vout
        for net in self.rails:  # a jusante de uma passagem aberta: sem tensão
            tensoes.setdefault(net, 0.0)
        mcu_v = tensoes.get(self.mcu_rail) if self.mcu_rail else None
        brown = mcu_v is not None and mcu_v < self.mcu_v_min
        if brown:
            n = lambda x: f"{x:.2f}".replace(".", ",")  # noqa: E731
            avisos.append(f"{self.mcu_ref or 'MCU'} com {n(mcu_v)} V, abaixo do mínimo ({n(self.mcu_v_min)} V): o chip reinicia (brownout)."
                          if mcu_v > 0.5 else f"{self.mcu_ref or 'MCU'} sem tensão na alimentação: o chip está desligado.")
        return Estado(cargas, tensoes, fontes, reguladores, mcu_v, brown, avisos, total, passagens)

    def resumo(self, circuito_base: dict[str, float] | None = None, circuito_max: dict[str, float] | None = None,
               maximo: str = "com as saídas ligadas") -> str:
        """Consumo típico e máximo, para o `pcbsim validar`. `circuito_base`/`circuito_max`: corrente
        por rail que vem do circuito (placa sem MCU: a solução DC em repouso e no pior caso)."""
        gpios = list(self.consumo_gpio)
        base = self.passo({g: "z" for g in gpios}, circuito=circuito_base)
        # Máximo: cada GPIO no nível que mais consome.
        pior = {}
        for g in gpios:
            def soma(n, g=g):
                return sum(max(v, 0) for k, v in self.consumo_gpio[g].get(n, {}).items())
            pior[g] = max(("0", "1", "z"), key=soma)
        with self.tudo_ligado():
            maxi = self.passo(pior, circuito=circuito_max)
        linhas = []
        for ref, f in base.fontes.items():
            fm = maxi.fontes.get(ref, f)
            linhas.append(f"{ref}: {f['corrente_ma']:.0f} mA em repouso, até {fm['corrente_ma']:.0f} mA {maximo}"
                          + (f" (autonomia {fm['autonomia_h']:.1f} h no pior caso)" if fm.get("autonomia_h") else ""))
        for ref, r in maxi.reguladores.items():
            linhas.append(f"{ref}: {r['vin']:.2f} V → {r['vout']:.2f} V, até {r['corrente_ma']:.0f} mA, {r['potencia_w']:.2f} W")
        return "\n".join(x.replace(".", ",") for x in linhas)


def construir(nl: Netlist, bib: Biblioteca, amb: Ambiente, res) -> Energia:
    """Junta a árvore de alimentação (`alimentacao.arvore`, em `res.arvore`) e os consumos que o modelo
    elétrico calculou."""
    arv = res.arvore
    ligacoes = [replace(lig, vin_nominal=float(arv.rails.get(lig.entrada, 0.0))) for lig in arv.ligacoes]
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
    en = Energia(list(arv.fontes) + arv.supostas, ligacoes, {g: dict(c) for g, c in res.consumo.items()}, fixo, mcu_rail, v_min,
                 mcu_ref, i_mcu=i_mcu)
    en.fixo_circuito = dict(res.consumo_fixo)
    if en.fontes:
        en.rails = {n for n in arv.rails if not e_massa(n)}
    en.abertas = {k for k in arv.arranque if k in {lig.chave for lig in ligacoes}}
    en.arranque, en.nunca = set(en.abertas), set(arv.nunca)
    return en


def juntar_circuito(en: Energia, placa) -> None:
    """Junta ao consumo fixo o das peças que nenhum GPIO comanda e que não são LEDs de alimentação (uma
    resistência entre um rail e a massa, o divisor de uma realimentação): o que a solução DC da placa, com
    os pinos soltos, gasta a mais do que as tabelas dizem."""
    sol = placa.resolver({}, energia=None)
    total = placa.consumo(sol)
    if total is None:
        return
    tabelas = dict(en.fixo_circuito)
    for por_nivel in en.consumo_gpio.values():
        for net, i in por_nivel.get("z", {}).items():
            if net != "_gpio" and i > 0:
                tabelas[net] = tabelas.get(net, 0.0) + i
    for net, i in total.items():
        a_mais = i - tabelas.get(net, 0.0)
        if a_mais > I_MINIMA and not e_massa(net):
            en.fixo[net] = en.fixo.get(net, 0.0) + a_mais
            en.fixo_circuito[net] = en.fixo_circuito.get(net, 0.0) + a_mais


def avisos_estaticos(en: Energia) -> list[Aviso]:
    """Avisos do consumo máximo: fonte ou regulador que não aguentam todas as saídas ligadas."""
    gpios = list(en.consumo_gpio)
    pior = {}
    for g in gpios:
        pior[g] = max(("0", "1", "z"), key=lambda n, g=g: sum(max(v, 0) for v in en.consumo_gpio[g].get(n, {}).values()))
    with en.tudo_ligado():
        est = en.passo(pior)
    out = []
    for txt in est.avisos:
        ref = txt.split(":")[0]
        out.append(Aviso("aviso", txt + " (com todas as saídas ligadas)", [ref], "energia"))
    return out
