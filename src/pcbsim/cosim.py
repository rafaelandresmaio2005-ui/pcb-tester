"""Co-simulação com o ngspice: o circuito da placa anda no tempo junto com o firmware.

O ngspice corre o transitório (`.tran`) num fio de fundo da libngspice (`spice.py`) e
fica preso no início de cada passo de tempo até a `Simulacao` o deixar andar até ao fim
do passo seguinte (`avancar`). É a chamada `GetSyncData` da libngspice que o prende: não
há comandos por passo, por isso a memória não cresce com o tempo (só se guardam os
vetores pedidos, com `save none`).

Tudo o que muda durante a simulação entra por fontes `external` da netlist
(`netlist_spice.gerar(..., externo=True)`), a que a libngspice pede o valor em cada
ponto (`GetVSRCData`):
- os GPIO: tensão do nível de saída, puxada pela resistência do pino (`DESLIGADO_V`
  quando o pino é entrada); um PWM entra com os flancos dele;
- os botões e interruptores da placa;
- o que se liga nos conectores (fontes, botões externos).

O passo do ngspice é fino (`passo_max_s`) só durante `JANELA_FINA_S` depois de uma
fonte mudar; com tudo parado, o ngspice escolhe o passo pelo erro até `PASSO_GROSSO_S`
(a placa inteira a 10 µs fixos custava ~30 ms de cálculo por ms simulado).

O ngspice anda sempre um passo atrás do QEMU: quando calcula um, já se sabe o que o firmware
fez nele. Com o QEMU do pcbsim, o rasto traz o tempo de cada escrita nos GPIO e os flancos
entram no instante certo (`eventos`: um ponto em cada um e passos finos a seguir); com um
QEMU sem isso, mudam no início do passo. O que o circuito impõe às entradas só chega ao
firmware no fim do passo.

Uso:

    cs = CoSim(netlist, sondas=["/SAIDA", "/IO_21"])
    cs.pino(2, "1", 3.3); cs.iniciar()
    cs.avancar(0.001)              # até t = 1 ms (tempo da co-simulação, começa em 0)
    cs.amostras["/SAIDA"]          # [(t, V), ...] desde a última leitura (ler_amostras)
    cs.parar()

Com a ponte em C (`ponte/`, por omissão quando há compilador), as chamadas da
libngspice em cada ponto ficam em C e o fio do ngspice não entra no Python; sem ela
(`usar_ponte=False` ou `PCBSIM_PONTE=0`) faz-se o mesmo nos métodos `_fonte`, `_sinc` e
`_ponto` daqui. As regras do passo são as mesmas nos dois (o teste compara-os).

Não chama a IA.
"""

from __future__ import annotations

import ctypes
import math
import threading
from bisect import bisect_right
from collections import deque

from . import pwm
from .netlist_spice import DESLIGADO_V, NetlistSpice
from .spice import ErroSpice, Ngspice

PASSO_MAX_S = 10e-6  # passo máximo do transitório perto de uma mudança: 10 µs (100 pontos por ms)
# Tolerâncias do ngspice com a placa a ligar, por ordem: as dele (0,1 % e 1 pA) e, se ele não converge num CI a passar
# o limiar da alimentação, 0,3 % e 1 nA. Numa placa com ADC isolado e CAN, só com as segundas arrancava com qualquer
# tensão nas entradas.
TOLERANCIAS = ("", "abstol=1e-9 reltol=0.003")
PWM_MAX_HZ = 20e3  # até aqui um PWM entra no circuito com os flancos dele; acima, pela tensão média
PASSO_GROSSO_S = 1e-3  # passo máximo quando nada mudou há JANELA_FINA_S (o ngspice escolhe, pelo erro)
DEPOIS_S = 1e-7  # o primeiro ponto a seguir a uma fonte que muda no início de um passo do relógio
# O passo a seguir a um flanco: daí o ngspice cresce-o sozinho pelo erro dele. Num RC de 0,1 µs a 1 ms, com impulsos
# de 1 µs a 1 ms, o erro fica abaixo de 1 %; com uma fração do impulso (1/50), um RC de 0,1 µs saía 20 % ao lado.
PRIMEIRO_S = 1e-8
JANELA_FINA_S = 1e-4  # depois de uma fonte mudar, o passo fica <= PASSO_MAX_S durante este tempo (10 pontos)
MAX_AMOSTRAS = 400_000  # por sonda, até se lerem


class CoSim:
    def __init__(self, ns: NetlistSpice, sondas=(), passo_max_s: float = PASSO_MAX_S, sp: Ngspice | None = None,
                 usar_ponte: bool = True, uic: bool = False, max_amostras: int = 0, tolerancias: str = ""):
        self.ns = ns
        self.max_amostras = max_amostras or MAX_AMOSTRAS  # por sonda, até se lerem
        # Com `uic` o transitório começa com tudo a 0 V (a placa a ligar: condensadores
        # descarregados); sem ele, no ponto de funcionamento (como se a placa já estivesse ligada).
        self.uic = uic
        self.tolerancias = tolerancias
        self.usar_ponte = usar_ponte
        self._p = None  # a ponte em C, depois do iniciar (None = em Python)
        self._k_sonda: dict[str, int] = {}  # net -> índice da sonda na ponte
        self.passo_max_s = passo_max_s
        self.sp = sp
        self.sondas: list[str] = []  # nets da placa
        self._igual: dict[str, str] = {}  # sonda -> a primeira que lê o mesmo nó (guarda-se uma vez)
        self._no_de: dict[str, str] = {}  # net -> nó SPICE (minúsculas, como o ngspice os dá)
        for net in sondas:
            self.sondar(net)
        # fonte external (minúsculas) -> valor. As de alimentação e os interruptores começam como na netlist.
        self.valores: dict[str, float] = {f.lower(): v for f, v in ns.fontes.values()} if ns.externo else {}
        self.valores.update({f.lower(): 1.0 if ns.fechados.get(ref) else 0.0 for ref, f in ns.controlos.items()})
        # Corrente do MCU, pull-ups internos e sistema de tração: a zero até alguém os mandar.
        paradas = [ns.mcu, *ns.pulls.values(), ns.tracao.get("acumulador"), *ns.tracao.get("contactos", {}).values()]
        self.valores.update({f.lower(): 0.0 for f in paradas if f})
        self._ondas: dict[str, tuple[float, float, float]] = {}  # fonte com PWM -> (Hz, fração a 1, fase)
        # Sem a ponte: fonte -> (valor e PWM de antes, [(t, valor)]) das mudanças dentro do passo, as que se vão
        # lançar e as do que está a correr, os instantes destas por ordem, e quando foi a última antes delas.
        self._eventos: dict[str, tuple[float, tuple | None, list[tuple[float, float]]]] = {}
        self._no_passo: dict[str, tuple[float, tuple | None, list[tuple[float, float]]]] = {}
        self._t_eventos: list[float] = []
        self._t_ev = -1e9
        self._mudou: float | None = None  # quando mudou uma fonte no início de um passo
        self._nome_fonte: dict[int, str] = {}  # endereço do nome no ngspice -> nome (spice.Ngspice._fonte)
        self._ultimo: dict[str, float] = {}  # net -> última tensão
        self._ultimo_de: tuple | None = None  # (tempo, sondas) a que o `_ultimo` corresponde
        self._t = 0.0  # tempo do último ponto calculado (s)
        self.erro: str | None = None
        self._amostras: dict[str, deque] = {}
        self._indices: dict[int, str] | None = None  # posição no vetor do ngspice -> net
        self._i_tempo = -1
        self._limite = 0.0
        self._fino_ate = JANELA_FINA_S  # até quando o passo fica fino (s); começa fino
        self._cond = threading.Condition()
        self._chegou = threading.Event()
        self._parar = False
        self._a_correr = False

    # --- entradas ---------------------------------------------------------------------
    def sondar(self, net: str) -> None:
        """Passa a guardar as tensões desta net (o osciloscópio pede-a)."""
        self.sondar_no(net, self.ns.no(net))

    def sondar_no(self, chave: str, no: str) -> None:
        """Passa a guardar um vetor do ngspice pelo nome (um nó, ou a corrente de uma fonte:
        "vam_d1#branch"), com o nome `chave` nas amostras."""
        if chave in self._no_de:
            return
        no = no.lower()
        primeira = next((k for k, n in self._no_de.items() if n == no and k not in self._igual), None)
        self._no_de[chave] = no
        self.sondas.append(chave)
        if primeira is not None:
            self._igual[chave] = primeira
            return
        self._indices = None  # refazer o mapa na próxima chamada
        if self._p is not None:
            self._ponte_sonda(chave)

    def _ponte_sonda(self, chave: str) -> None:
        k = self._k_sonda[chave] = self._p.ponte_sonda(self._no_de[chave].encode())
        if k < 0:
            raise ErroSpice(f"sinais a mais para o circuito no tempo ({len(self.sondas)})")

    def _ponte_fonte(self, nome: str, valor: float) -> None:
        if self._p.ponte_fonte(nome.encode(), valor, *self._ondas.get(nome, (0.0, 0.0, 0.0))) < 0:
            raise ErroSpice(f"fontes a mais para o circuito no tempo ({len(self.valores)})")

    def fonte(self, nome: str, valor: float, onda: tuple[float, float, float] | None = None) -> None:
        """Muda uma fonte `external`. `onda` = (Hz, fração a 1, instante de uma subida): `valor` nessa fração
        de cada período e 0 V no resto."""
        nome, valor = nome.lower(), float(valor)
        if self.valores.get(nome) != valor or self._ondas.get(nome) != onda:
            self._fino_ate = max(self._fino_ate, self._limite + JANELA_FINA_S)
            if self._limite > 0:
                self._mudou = self._limite
        self.valores[nome] = valor
        if onda is None:
            self._ondas.pop(nome, None)
        else:
            self._ondas[nome] = onda
        if self._p is not None:
            self._ponte_fonte(nome, valor)

    def eventos(self, nome: str, mudancas: list[tuple[float, float]]) -> None:
        """Mudanças de uma fonte dentro do próximo passo, no instante certo: [(t, valor)], por ordem de tempo.
        O último fica a ser o valor dela."""
        nome, limite = nome.lower(), self._limite
        antes = [v for t, v in mudancas if t <= limite]
        if antes or nome not in self.valores:  # de antes deste passo: conta já
            self.fonte(nome, antes[-1] if antes else DESLIGADO_V)
        mudancas = [(t, v) for t, v in mudancas if t > limite]
        if not mudancas:
            return
        antes = self.valores[nome], self._ondas.pop(nome, None)
        self.valores[nome] = mudancas[-1][1]
        if self._p is None:
            self._eventos.setdefault(nome, (*antes, []))[2].extend(mudancas)
            return
        n = len(mudancas)
        ts, vs = (ctypes.c_double * n)(*(t for t, _ in mudancas)), (ctypes.c_double * n)(*(v for _, v in mudancas))
        if self._p.ponte_eventos(nome.encode(), ts, vs, n) < 0:
            raise ErroSpice(f"não consegui pôr {n} mudanças na fonte {nome}")

    @staticmethod
    def _tensao_do_nivel(nivel: str | int | None, v_io: float) -> float:
        n = str(nivel)
        f = pwm.fracao(n)
        return v_io if n == "1" else 0.0 if n == "0" else DESLIGADO_V if f is None else f * v_io

    def pino(self, gpio: int, nivel: str | int | None, v_io: float = 3.3, onda: pwm.Onda | None = None, pull: int = 0,
             flancos: list[tuple[float, str]] = ()) -> None:
        """Nível de um GPIO: "0"/"1" (saída), "0.25" (PWM: a tensão média) ou "z"/None (entrada: o pino solta-se).
        `onda`: o PWM com a fase no tempo da co-simulação, que até PWM_MAX_HZ entra com os flancos dele.
        `pull`: 1 com o pull-up interno ligado, -1 com o pull-down (só conta com o pino solto).
        `flancos`: como o pino mudou dentro do passo que se vai correr, [(t, nível)] até ao `nivel`."""
        fonte = self.ns.gpios.get(gpio)
        if fonte is None:
            return
        if gpio in self.ns.pulls:
            self.fonte(self.ns.pulls[gpio], pull)
        if onda is not None and onda.hz <= PWM_MAX_HZ:
            self.fonte(fonte, v_io, (onda.hz, onda.alto, onda.fase))
        elif flancos:
            self.eventos(fonte, [(t, self._tensao_do_nivel(n, v_io)) for t, n in flancos])
        else:
            self.fonte(fonte, self._tensao_do_nivel(nivel, v_io))

    def alimentacao(self, net: str, v: float) -> None:
        """Tensão de uma fonte de alimentação (`NetlistSpice.fontes`). Uma diferença de menos de um por mil
        (a bateria a descarregar) espera pela seguinte: cada mudança pede passos finos ao ngspice."""
        fonte = self.ns.fontes.get(net)
        if fonte is not None and abs(v - self.valores.get(fonte[0].lower(), 0.0)) > max(1e-3 * abs(v), 1e-3):
            self.fonte(fonte[0], v)

    def interruptor(self, ref: str, fechado: bool) -> None:
        fonte = self.ns.controlos.get(ref)
        if fonte is not None:
            self.fonte(fonte, 1.0 if fechado else 0.0)

    def externa(self, net: str, v: float | None) -> None:
        """Fonte de um conector nesta net (None = desligada)."""
        fonte = self.ns.externas.get(net)
        if fonte is not None:
            self.fonte(fonte, DESLIGADO_V if v is None else v)

    # --- correr -----------------------------------------------------------------------
    def iniciar(self, timeout: float = 30.0) -> None:
        """Carrega a netlist e calcula o ponto de funcionamento (t = 0)."""
        sp = self.sp or Ngspice.carregar()
        self.sp = sp
        with Ngspice._cadeado:
            if sp.cosim is not None:
                raise ErroSpice("o ngspice já está numa co-simulação")
            sp.cosim = self
        try:
            linhas = [x.rstrip() for x in self.ns.texto.strip().splitlines()]
            if linhas and linhas[-1].strip().lower() == ".end":
                linhas.pop()
            linhas = [x for x in linhas if (x.split() or [""])[0].lower() not in (".tran", ".op", ".dc", ".ac")]
            p = f"{self.passo_max_s:g}"
            # Gear e não trapezoidal: com um contacto a abrir num condensador, o trapezoidal fica a oscilar (o EN ia a -1,3 V).
            linhas += [f".option method=gear trtol=1 {self.tolerancias}".rstrip(), f".tran {p} 1e6 0 {max(PASSO_GROSSO_S, self.passo_max_s):g}{' uic' if self.uic else ''}", ".end"]
            sp._cmd("destroy all")
            sp._cmd("remcirc")
            sp._saida.clear()
            import ctypes

            arr = (ctypes.c_char_p * (len(linhas) + 1))(*[x.encode() for x in linhas], None)
            if sp.lib.ngSpice_Circ(arr) != 0 or sp._erro_carregar():
                raise ErroSpice("o ngspice não aceitou a netlist:\n" + sp._texto_erros())
            # Não guardar os pontos (o ngspice guardava todos os de todos os nós): as amostras
            # vêm pelo SendData (o `correr` também as junta por lá, por causa disto).
            sp._cmd("save none")
            self._limite = 0.0
            self._chegou.clear()
            self._a_correr = True
            if self.usar_ponte and sp.ponte is not None:
                p = sp.ponte
                p.ponte_iniciar(self.passo_max_s, JANELA_FINA_S, DESLIGADO_V, self.max_amostras)
                self._p = p
                for nome, v in self.valores.items():
                    self._ponte_fonte(nome, v)
                for net in (n for n in self.sondas if n not in self._igual):
                    self._ponte_sonda(net)
            sp._cmd("bg_run")
            if not self._esperar_chegada(timeout):
                raise ErroSpice("o ngspice não calculou o ponto de funcionamento a tempo")
            if self.erro:
                raise ErroSpice(self.erro)
        except Exception:
            self.parar()
            raise

    def avancar(self, t1: float, timeout: float = 30.0) -> bool:
        """Deixa o circuito andar até `t1` (s desde o início). False se o ngspice parou."""
        return self.lancar(t1) and self.esperar(timeout)

    def lancar(self, t1: float) -> bool:
        """Deixa o circuito andar até `t1` sem esperar (o ngspice calcula no fio dele).

        Até `esperar()` voltar não se mexe nas fontes nem nas sondas."""
        if not self._a_correr:
            return False
        if self._p is not None:
            self._limite = max(t1, self._limite)
            self._p.ponte_lancar(t1)
            return True
        self._chegou.clear()
        with self._cond:
            if self._t_eventos:
                self._t_ev = self._t_eventos[-1]
            self._no_passo, self._eventos = self._eventos, {}
            self._t_eventos = sorted(t for _, _, m in self._no_passo.values() for t, _ in m)
            self._limite = max(t1, self._limite)
            self._cond.notify_all()
        return True

    def esperar(self, timeout: float = 30.0) -> bool:
        """Espera que o ngspice chegue ao fim do passo lançado. False se parou."""
        if not self._a_correr:
            return False
        if not self._esperar_chegada(timeout):
            self.erro = "o ngspice não chegou ao fim do passo a tempo"
            return False
        return self._a_correr

    def _esperar_chegada(self, timeout: float) -> bool:
        if self._p is not None:
            return bool(self._p.ponte_esperar(timeout))  # sem o GIL (ctypes solta-o)
        return self._chegou.wait(timeout)

    def parar(self) -> None:
        sp = self.sp
        self._parar = True
        with self._cond:
            self._cond.notify_all()
        if self._p is not None:
            self._p.ponte_parar()
        if sp is None or sp.cosim is not self:
            return
        try:
            if sp.lib.ngSpice_running():
                sp._cmd("bg_halt")
                sp._parado.wait(5)
            sp._cmd("destroy all")
            sp._cmd("remcirc")
        finally:
            if self._p is not None:
                self._p.ponte_desativar()
                self._ler_ponte()  # o que ficou por ler continua disponível
                self._t = self._p.ponte_tempo()
                self._p = None
            self._a_correr = False
            sp.cosim = None

    # --- leitura ----------------------------------------------------------------------
    @property
    def t(self) -> float:
        """Tempo do último ponto calculado (s)."""
        return self._p.ponte_tempo() if self._p is not None else self._t

    @property
    def ultimo(self) -> dict[str, float]:
        """net -> última tensão calculada."""
        marca = (self.t, len(self.sondas))
        if self._ultimo_de != marca:
            if self._p is not None:
                v = ctypes.c_double()
                for net, k in self._k_sonda.items():
                    if self._p.ponte_ultimo(k, ctypes.byref(v)):
                        self._ultimo[net] = v.value
            self._ultimo.update({k: self._ultimo[p] for k, p in self._igual.items() if p in self._ultimo})
            self._ultimo_de = marca
        return self._ultimo

    def tensao(self, net: str) -> float | None:
        return self.ultimo.get(net)

    def _ler_ponte(self) -> None:
        """Passa as amostras da ponte para os deque daqui."""
        p = self._p
        for net, k in self._k_sonda.items():
            n = p.ponte_n_amostras(k)
            if n <= 0:
                continue
            ts, vs = (ctypes.c_double * n)(), (ctypes.c_double * n)()
            n = p.ponte_ler(k, ts, vs, n)
            d = self._amostras.get(net)
            if d is None:
                d = self._amostras[net] = deque(maxlen=self.max_amostras)
            d.extend(zip(ts[:n], vs[:n]))

    def ler_amostras(self) -> dict[str, list[tuple[float, float]]]:
        """As amostras de cada sonda desde a última leitura (e esquece-as)."""
        if self._p is not None:
            self._ler_ponte()
        with self._cond:
            out = {net: list(d) for net, d in self._amostras.items() if d}
            for d in self._amostras.values():
                d.clear()
        out.update({k: out[p] for k, p in self._igual.items() if p in out})
        return out

    # --- chamadas da libngspice (no fio de fundo dela) -----------------------------------
    def _fonte(self, nome: str, t: float) -> float:
        v, o = self.valores.get(nome, DESLIGADO_V), self._ondas.get(nome)
        if (m := self._no_passo.get(nome)) is not None:  # mudanças a meio do passo: a última antes de t, ou o que era
            v, o = next(((x, None) for te, x in reversed(m[2]) if te < t - 1e-12), m[:2])
        if o is None:
            return v
        x = (t - 1e-12 - o[2]) * o[0]  # no próprio flanco ainda é o valor de antes (o passo acaba lá)
        return v if x - math.floor(x) < o[1] else 0.0

    def _sinc(self, t: float, dt, refazer: int = 0, onde: int = 0) -> None:
        with self._cond:
            if t >= self._limite - 1e-12 and self.t < t - 1e-15 and not self._parar:
                # O ngspice chama isto duas vezes por ponto, e o ponto de `t` só chega (SendData)
                # entre as duas: parar na segunda, para o último ponto do passo já cá estar.
                return
            while t >= self._limite - 1e-12 and not self._parar:
                self._chegou.set()
                self._cond.wait()
            flanco = math.inf  # o próximo instante em que uma fonte salta
            if self._mudou is not None:  # mudaram no início deste passo: um ponto logo a seguir
                if t > self._mudou + 1e-15:
                    self._mudou = None
                else:
                    flanco = self._mudou + DEPOIS_S
            if t < self._fino_ate and dt[0] > self.passo_max_s:  # perto de uma mudança: passo fino
                dt[0] = self.passo_max_s
            for hz, alto, fase in self._ondas.values():  # PWM: um ponto em cada flanco e passos finos a seguir
                per = 1 / hz
                x = (t + 1e-12 - fase) / per
                f, sobe = (x - math.floor(x)) * per, alto * per
                falta, desde = (sobe if f < sobe else per) - f, f if f < sobe else f - sobe
                if desde < 2e-12:
                    dt[0] = min(dt[0], PRIMEIRO_S)
                if falta > 1e-12:
                    flanco = min(flanco, t + falta)
            if self._t_eventos or t - self._t_ev < JANELA_FINA_S:  # mudanças a meio: um ponto em cada uma e passos finos a seguir
                k = bisect_right(self._t_eventos, t + 1e-12)
                ult = self._t_eventos[k - 1] if k else self._t_ev
                prox = self._t_eventos[k] if k < len(self._t_eventos) else self._limite
                if t - ult < JANELA_FINA_S:
                    dt[0] = min(dt[0], self.passo_max_s)
                if t - ult < 1e-12:
                    dt[0] = min(dt[0], PRIMEIRO_S)
                if k < len(self._t_eventos):
                    flanco = min(flanco, prox)
            if t + dt[0] > self._limite:  # o último ponto do passo cai no fim dele
                dt[0] = max(self._limite - t, 1e-15)
            # Um ponto certo em cada salto. Com uma quebra já lá posta, o ngspice corta a meio o passo que lhe chega
            # (e outra vez a meio o seguinte, até ao passo mínimo): esse vai até ao salto.
            falta = flanco - t
            salta = flanco <= self._limite and (dt[0] >= falta - 1e-15 or abs(2 * dt[0] - falta) < 1e-9 * falta)
            if salta:
                dt[0] = falta
        if salta and (onde == 0 or refazer):  # o passo vai começar: na quebra o integrador esquece a derivada de antes
            self.sp.lib.ngSpice_SetBkpt(t + dt[0])

    def _ponto(self, v) -> None:
        if self._indices is None:
            nos = {no: net for net, no in self._no_de.items() if net not in self._igual}
            self._indices, self._i_tempo = {}, -1
            for k in range(v.veccount):
                nome = (v.vecsa[k].contents.name or b"").decode().lower()
                if nome == "time":
                    self._i_tempo = k
                elif nome in nos:
                    self._indices[k] = nos[nome]
        if self._i_tempo < 0:
            return
        t = v.vecsa[self._i_tempo].contents.creal
        self._t = t
        with self._cond:
            for k, net in self._indices.items():
                x = v.vecsa[k].contents.creal
                self._ultimo[net] = x
                d = self._amostras.get(net)
                if d is None:
                    d = self._amostras[net] = deque(maxlen=self.max_amostras)
                d.append((t, x))

    def _fim_fundo(self) -> None:
        """O transitório acabou (erro de convergência ou paragem)."""
        if self._a_correr and not self._parar:
            erros = self.sp._texto_erros() if self.sp is not None else ""
            self.erro = "o ngspice parou a simulação:\n" + erros
        self._a_correr = False
        self._chegou.set()
        if self._p is not None:
            self._p.ponte_fim()
