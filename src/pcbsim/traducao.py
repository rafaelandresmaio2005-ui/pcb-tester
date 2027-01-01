"""Tradução opcional (PT -> EN) das mensagens dinâmicas enviadas para a janela.

Os módulos da simulação (`cobre.py`, `board.py`, `sim.py`, `testar_placa.py`...) mantêm
o texto original em português de Portugal (ver CONTRIBUTING.md). Este módulo só atua
na fronteira com a interface (`server.py`, `inicio.py`, `janela.py`) quando o idioma
escolhido nas preferências é `"en"`.
"""

from __future__ import annotations

import re
import subprocess
import sys

from . import estaticos

_VIRGULA_NUM = re.compile(r"(?<=\d),(?=\d)")

_TEXTOS_PERIF = {
    "aceso": "on",
    "apagado": "off",
    "ligado": "on",
    "desligado": "off",
    "ligada": "on",
    "desligada": "off",
    "COM–NO fechado": "COM–NO closed",
    "COM–NC fechado": "COM–NC closed",
    "nível alto": "high",
    "nível baixo": "low",
    "conduz (carga à massa)": "conducting (load to ground)",
    "aberta": "open",
    "dá tensão à carga": "supplying load",
    "premido": "pressed",
    "solto": "released",
    "não funciona": "does not work",
    "não responde": "not responding",
    "não responde (QEMU sem o ADC isolado)": "not responding (QEMU lacks isolated ADC)",
}

_AREAS = {
    "cobre": "Copper",
    "alimentacao": "Power",
    "tensao": "Voltages",
    "corrente": "Currents",
    "calor": "Heat",
    "circuito": "Circuit",
    "isolamento": "TS/LV Isolation",
    "emc": "Interference",
    "firmware": "Firmware",
    "modelo": "Parts and files",
}

_ESTADOS = {
    "falhou": "Failed",
    "ver": "Needs review",
    "nao_testado": "Not tested",
    "passou": "Passed",
}

_TITULOS_EXATOS = {
    "Ligação em falta": "Missing connection",
    "Curto-circuito": "Short circuit",
    "Pinos sem ligação": "Unconnected pins",
    "Peça ou pino em falta": "Missing part or pin",
    "Ponte de cobre": "Copper bridge",
    "Zonas de cobre": "Copper zones",
    "Não vai funcionar": "Will not work",
    "PCB diferente do esquemático": "PCB differs from schematic",
    "Pistas": "Traces",
    "Alimentação": "Power",
    "Consumo": "Power draw",
    "Sobretensão": "Overvoltage",
    "Tensão dos condensadores": "Capacitor voltage",
    "Tolerâncias": "Tolerances",
    "Temperatura": "Temperature",
    "Circuito": "Circuit",
    "Pino de arranque": "Strapping pin",
    "Firmware": "Firmware",
    "QEMU": "QEMU",
    "Ficha da peça": "Part entry",
    "Ficheiro do projeto": "Project file",
    "Descargas eletrostáticas": "Electrostatic discharge",
    "Retorno das pistas rápidas": "High-speed trace return",
    "LEDs e relés do circuito": "Circuit LEDs and relays",
    "Cenários": "Scenarios",
    "Isolamento TS/LV": "TS/LV isolation",
    "Distâncias de isolamento": "Isolation distances",
    "Tensão máxima": "Maximum voltage",
    "Peças sem corrente": "Parts with no current",
    "Calor dos CIs": "IC heat",
    "Ligações da PCB": "PCB connections",
    "Quedas nas pistas": "Trace voltage drops",
    "Tensão das bobinas": "Coil voltage",
    "Corrente máxima": "Maximum current",
    "Corrente das fontes": "Power supply current",
    "Corrente dos reguladores": "Regulator current",
    "Temperatura das peças": "Part temperature",
    "Descargas e retorno": "ESD and return path",
    "Emissões": "Emissions",
    "Descargas fora dos conectores": "ESD outside connectors",
    "Pinos de arranque": "Strapping pins",
    "Funcionamento": "Operation",
    "Peças sem ficha": "Parts without a library entry",
    "CIs que só correm no tempo": "ICs simulated only in time domain",
    "Circuito no tempo": "Time-domain circuit",
    "Peças fora do circuito": "Parts outside the circuit",
    "Wi-Fi e Bluetooth": "Wi-Fi and Bluetooth",
    "Footprints": "Footprints",
    "Furos de fixação": "Mounting holes",
    "Cobre sem net junto ao TS": "Unassigned copper near TS",
    "Entre polos do TS": "Between TS poles",
    "Marcação na serigrafia": "Silkscreen markings",
    "Tensão dos rails": "Rail voltages",
    "Pistas e vias": "Traces and vias",
    "Limite dos TVS": "TVS clamping limit",
    "TVS em funcionamento normal": "TVS normal operation",
    "Distâncias TS/LV": "TS/LV distances",
    "No ar (clearance)": "Air clearance",
    "Pela superfície (creepage)": "Surface creepage",
    "Dentro da placa": "Inside the board",
    "Ficheiro de cenários": "Scenarios file",
}

_TITULOS_PREFIXO = sorted(_TITULOS_EXATOS.items(), key=lambda kv: -len(kv[0]))

_DIALOGOS = {
    "Projeto KiCad (*.kicad_pro;*.kicad_sch)": "KiCad project (*.kicad_pro;*.kicad_sch)",
    "Todos os ficheiros (*.*)": "All files (*.*)",
    "Projeto NeoSim (*.pcb_sim)": "NeoSim project (*.pcb_sim)",
    "Firmware (*.hex;*.elf;*.bin)": "Firmware (*.hex;*.elf;*.bin)",
    "Modelos 3D (*.step;*.stp;*.wrl)": "3D models (*.step;*.stp;*.wrl)",
}

_PADROES_TITULO = (
    (re.compile(r"^Pinos do (.+) sem proteção$"), r"Unprotected pins on \1"),
    (re.compile(r"^Retorno da (.+)$"), r"Return path for \1"),
    (re.compile(r"^Cenário «(.+)»$"), r"Scenario “\1”"),
    (re.compile(r"^Limite do (.+)$"), r"Limit for \1"),
    (re.compile(r"^Descarga no (.+)$"), r"ESD on \1"),
    (re.compile(r"^(.+) sobre a barreira$"), r"\1 across the barrier"),
    (re.compile(r"^(.+) na alimentação \((.+)\)$"), r"\1 supply (\2)"),
    (re.compile(r"^(.+) na entrada \((.+)\)$"), r"\1 input (\2)"),
    (re.compile(r"^(.+) entre terminais$"), r"\1 across terminals"),
    (re.compile(r"^(.+), díodo$"), r"\1, diode"),
    (re.compile(r"^Fonte (.+)$"), r"Supply \1"),
    (re.compile(r"^Saída do (.+)$"), r"\1 output"),
    (re.compile(r"^Queda na (.+)$"), r"Drop on \1"),
    (re.compile(r"^Cobre fino na (.+)$"), r"Thin copper on \1"),
    (re.compile(r"^Ligação em falta na (.+)$"), r"Missing connection on \1"),
    (re.compile(r"^(.+) polaridade$"), r"\1 polarity"),
    (re.compile(r"^(.+) em funcionamento normal \((.+)\)$"), r"\1 in normal operation (\2)"),
    (re.compile(r"^(.+) liga os dois lados$"), r"\1 bridges both sides"),
    (re.compile(r"^Descargas no (.+) que as peças aguentam$"), r"ESD on \1 within part limits"),
    (re.compile(r"^(.+), coletor$"), r"\1, collector"),
    (re.compile(r"^(.+), dreno$"), r"\1, drain"),
)


def _num_en(texto: str) -> str:
    return _VIRGULA_NUM.sub(".", texto)


def _en() -> bool:
    return estaticos.idioma() == "en"


def filtros_dialogo(tipos: tuple[str, ...]) -> tuple[str, ...]:
    """Traduz os rótulos de filtro de ficheiros dos diálogos nativos."""
    if not _en():
        return tipos
    return tuple(_DIALOGOS.get(x, x) for x in tipos)


def aplicar_idioma_sistema(lang: str) -> None:
    """Alinha o idioma dos diálogos nativos do macOS (Finder) com a preferência da janela.

    O macOS lê `AppleLanguages` ao arrancar a app; a mudança fica completa no próximo arranque.
    """
    if sys.platform != "darwin":
        return
    valor = "en" if lang == "en" else "pt-PT"
    try:
        subprocess.run(
            ["defaults", "write", "pt.pcbsim.app", "AppleLanguages", "-array", valor],
            check=False,
            capture_output=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def _mais_sitios(s: str | None) -> str:
    if not s:
        return ""
    m = re.match(r" \(e mais (\d+) sítios?\)$", s)
    if not m:
        return s
    n = int(m.group(1))
    return f" (and {n} more {'location' if n == 1 else 'locations'})"


def texto_mensagem(msg: str) -> str:
    """Traduz avisos e motivos de provas quando o idioma ativo é inglês."""
    if not msg:
        return msg
    s = msg.strip()

    # Falta cobre na net GND: C5.2, C6.2 não chegam ao resto da net.
    if m := re.match(r"^Falta cobre na net ([^:]+): (.+) não cheg(?:a|am) ao resto da net\.$", s):
        return f"Missing copper on net {m.group(1)}: {m.group(2)} not connected to the rest of the net."

    # L1: ponte de cobre no próprio componente (jumper fechado) liga COIL_1 e TANK_NODE.
    if m := re.match(r"^([^:]+): ponte de cobre no próprio componente \(jumper fechado\) liga (.+)\.$", s):
        ligas = re.sub(r" e ([^,]+)$", r" and \1", m.group(2))
        return f"{m.group(1)}: copper bridge inside the component (closed jumper) connects {ligas}."

    # O pcbsim não corre o firmware do U2 (ESP32-C3_SuperMini): ...
    if m := re.match(
        r"^O pcbsim não corre o firmware do ([^(]+) \(([^)]+)\): os pinos dele põem-se à mão no painel "
        r"\(0, 1 ou solto\) e o resto da placa simula-se\. Corre o do (.+)\.$",
        s,
    ):
        sup = (
            m.group(3)
            .replace("ESP32 clássico", "classic ESP32")
            .replace(", do ESP32-S3", ", ESP32-S3")
            .replace(" e dos STM32 ", ", and STM32 ")
            .replace(" e ", " and ")
        )
        return (
            f"pcbsim does not run firmware for {m.group(1).strip()} ({m.group(2)}): its pins can be set "
            f"manually in the panel (0, 1, or floating) while the rest of the board is simulated. "
            f"Supported: {sup}."
        )

    # Peças sem ficha na biblioteca (não entram na simulação elétrica): ...
    if m := re.match(r"^Peças sem ficha na biblioteca \(não entram na simulação elétrica\): (.+)\.$", s):
        return f"Parts without a library entry (excluded from electrical simulation): {m.group(1)}."

    # U4 (LMV358): não há ficha desta peça na biblioteca. Pelo símbolo do KiCad é ...
    if m := re.match(
        r"^([^:]+): não há ficha desta peça na biblioteca\. Pelo símbolo do KiCad é ([^;]+); suponho (.+)\. Uma ficha com os valores da datasheet tira a dúvida\.$",
        s,
    ):
        papel = m.group(2).replace("amplificador operacional duplo", "dual op-amp").replace("amplificador operacional", "op-amp")
        sup = _num_en(m.group(3)).replace("ganho × largura de banda de", "gain-bandwidth of").replace(" e saída de ", " and output impedance ")
        return f"{m.group(1)}: no library entry for this part. From the KiCad symbol it looks like a {papel}; assuming {sup}. Add a datasheet entry to remove this assumption."

    # J1.2 (GROVE_5V): não tem TVS nem outra proteção contra descargas (nem condensador à massa).
    if m := re.match(r"^(.+): não tem TVS nem outra proteção contra descargas \(nem condensador à massa\)\.$", s):
        return f"{m.group(1)}: no TVS or other ESD protection (no capacitor to ground)."

    # J1.2 (GROVE_5V), ...: não têm TVS nem outra proteção contra descargas, e chegam até 30,00 A ao CI (os 2 kV HBM são 1,33 A).
    if m := re.match(r"^(.+): não (?:têm|tem) TVS nem outra proteção contra descargas, e chegam até ([0-9,]+ A) ao CI \(os 2 kV HBM são ([0-9,]+ A)\)\.$", s):
        return f"{m.group(1)}: no TVS or other ESD protection; up to {_num_en(m.group(2))} reaches the IC (2 kV HBM is {_num_en(m.group(3))})."

    # NRF_SCK (B.Cu) sai de cima do plano GND e anda 4,5 mm sem nenhum por baixo( (e mais N sítio(s)))?.
    if m := re.match(
        r"^(\S+) \(([^)]+)\) sai de cima do plano (\S+) e anda ([0-9,]+) mm sem nenhum por baixo( \(e mais \d+ sítios?\))?\.$",
        s,
    ):
        return f"{m.group(1)} ({m.group(2)}) leaves the {m.group(3)} reference plane for {_num_en(m.group(4))} mm{_mais_sitios(m.group(5))}."

    # NRF_MISO (F.Cu) cruza um corte no plano GND: a corrente de retorno anda mais [de ]15,0 mm para dar a volta( (e mais N sítio(s)))?.
    if m := re.match(
        r"^(\S+) \(([^)]+)\) cruza um corte no plano ([^:]+): a corrente de retorno anda mais (de )?([0-9,]+) mm para dar a volta( \(e mais \d+ sítios?\))?\.$",
        s,
    ):
        mais = "more than " if m.group(4) else ""
        return f"{m.group(1)} ({m.group(2)}) crosses a split in the {m.group(3)} plane: return current detours by {mais}{_num_en(m.group(5))} mm{_mais_sitios(m.group(6))}."

    # NRF_SCK (F.Cu) tem 12,3 mm de pista sem plano nenhum na camada ao lado( (e mais N sítio(s)))?.
    if m := re.match(
        r"^(\S+) \(([^)]+)\) tem ([0-9,]+) mm de pista sem plano nenhum na camada ao lado( \(e mais \d+ sítios?\))?\.$",
        s,
    ):
        return f"{m.group(1)} ({m.group(2)}) has {_num_en(m.group(3))} mm of trace with no reference plane on the adjacent layer{_mais_sitios(m.group(4))}."

    # Não se conseguiu montar o circuito da placa.
    if s == "Não se conseguiu montar o circuito da placa.":
        return "Could not build the board circuit."

    if s == "O NeoSim só mede as distâncias entre a alta tensão (TS) e a baixa tensão (LV): as outras, entre pistas (clearance), são do KiCad.":
        return "NeoSim only measures distances between high voltage (TS) and low voltage (LV): other trace-to-trace clearances are checked in KiCad."
    if s == "A ficha da peça não diz a tensão máxima absoluta.":
        return "The part entry does not specify the absolute maximum voltage."
    if s == "O esquemático não diz a tensão nominal: não se sabe se aguentam a que levam.":
        return "The schematic does not specify the voltage rating: it is unknown whether they can handle the applied voltage."
    if s == "Em nenhum dos estados experimentados passou corrente nelas: não se viu o que aguentam (um díodo de roda livre só conduz quando a bobina se desliga; uma saída de CI que não se simula conta como solta).":
        return "No current flowed through them in any tested state: their limits were not checked (a flyback diode only conducts when the coil turns off; an unsimulated IC output is treated as floating)."
    if s == "O consumo próprio destes CIs não está no modelo: contam como se não aquecessem.":
        return "The quiescent power dissipation of these ICs is not modeled: they are treated as generating no heat."

    # Not tested — cobre / tensao / corrente / calor / circuito / isolamento / emc / firmware / modelo
    _exatas = {
        "A simulação usa as ligações do esquemático: uma pista em falta ou um curto passavam sem se ver.": "The simulation uses the schematic connections: a missing trace or short circuit would go unnoticed.",
        "Não se calculou a resistência das pistas desta placa.": "Trace resistance was not calculated for this board.",
        "Quem lhe dá tensão é um interruptor ou outra peça, e não um rail: não se sabe quanto recebe.": "Supplied by a switch or another part rather than a rail: the received voltage is unknown.",
        "Sem alimentação no MCU não se calculam as tensões do circuito.": "Without power to the MCU, circuit voltages cannot be calculated.",
        "Não estão ligados à massa: não se sabe a que tensão deixam a linha.": "Not connected to ground: the clamping voltage on the line is unknown.",
        "São díodos às alimentações, e não um TVS: limitam à tensão delas mais a queda, e isso não se compara.": "These are clamping diodes to the supply rails, not a TVS: they clamp to the rail plus forward drop, which is not compared.",
        "A ficha não diz a tensão de rutura: não se sabe a que tensão limitam.": "The part entry does not specify the breakdown voltage: the clamping level is unknown.",
        "A solução DC não dá tensão à linha destes TVS: não se sabe se fica abaixo da tensão de trabalho deles.": "The DC solution does not assign a voltage to this TVS line: it is unknown whether it stays below the working voltage.",
        "A ficha não diz a tensão de trabalho (VRWM).": "The part entry does not specify the working voltage (VRWM).",
        "Na linha deles não há nenhum CI nem transístor: o que está atrás de uma resistência ou de um díodo recebe outra tensão,": "There is no IC or transistor on their line: parts behind a resistor or diode see a different voltage.",
        "A ficha da peça não diz a corrente máxima (é uma ficha genérica, ou falta-lhe o valor).": "The part entry does not specify the maximum current (generic entry or missing value).",
        "O .pcb_sim não diz quanto a fonte aguenta.": "The .pcb_sim file does not specify the supply current rating.",
        "A ficha não diz a corrente máxima do regulador.": "The part entry does not specify the regulator maximum current.",
        "Não se conseguiram calcular as temperaturas desta placa.": "Temperatures could not be calculated for this board.",
        "Sem ficha térmica para o encapsulamento, não se sabe a que temperatura chega.": "Without thermal data for the package, the operating temperature is unknown.",
        "Quem os liga é o circuito, e isso só se vê a simular a placa.": "They are driven by the circuit, which can only be seen while simulating the board.",
        "Sem a PCB não se medem.": "Cannot be measured without the PCB.",
        "O NeoSim não calcula o que a placa irradia (CISPR 32).": "NeoSim does not calculate radiated emissions (CISPR 32).",
        "A ficha da proteção não diz a tensão de rutura: não se sabe quanto deixa passar.": "The protection entry does not specify the breakdown voltage: pass-through voltage is unknown.",
        "A proteção não está ligada à massa: não se sabe para onde leva a descarga.": "The protection device is not connected to ground: the discharge path is unknown.",
        "Têm proteção, mas sem o cobre não se sabe a que distância ela está: é isso que decide se serve.": "Protected, but without the PCB copper layout the distance to the protection device is unknown.",
        "Só se veem os pinos dos conectores: botões, LEDs, antena e bordos da placa ficam de fora.": "Only connector pins are checked: buttons, LEDs, antennas, and board edges are excluded.",
        "Sem a PCB não se vê o plano por baixo das pistas.": "Without the PCB, the reference plane under the traces cannot be checked.",
        "Não se reconheceu nenhuma pista rápida pelo nome (relógio, SPI, USB, CAN, Ethernet, cristal).": "No high-speed trace was recognized by name (clock, SPI, USB, CAN, Ethernet, crystal).",
        "Não entram na simulação: nada do que fazem, gastam ou aguentam se verificou.": "Excluded from simulation: their function, power draw, and limits were not checked.",
        "As saídas deles contam aqui como soltas: o que comandam só se vê a simular a placa.": "Their outputs are treated as floating here: what they drive can only be seen while simulating the board.",
        "O QEMU não os simula.": "Not simulated by QEMU.",
        "O NeoSim não compara as medidas dos footprints com as das datasheets.": "NeoSim does not compare footprint dimensions against datasheets.",
        "O MCU não tem alimentação: não faz sentido medi-las antes de isso estar resolvido.": "The MCU has no power: measuring these does not make sense until power is fixed.",
        # Falta / dicas comuns
        "corrige primeiro a alimentação.": "fix the power supply first.",
        "mede-a com a simulação a correr, ou confirma-a à mão.": "measure it during simulation, or verify manually.",
        "confirma as ligações deles.": "check their connections.",
        "confirma as ligações dela.": "check its connections.",
        "põe v_rwm_v na ficha, com o valor da datasheet.": "add v_rwm_v to the part entry using the datasheet value.",
        "põe corrente_max_a no [[externo]] da fonte.": "add corrente_max_a to the supply [[externo]] entry.",
        "põe i_max_a na ficha.": "add i_max_a to the part entry.",
        "indica a .kicad_pcb em [placa].": "specify the .kicad_pcb file in [placa].",
        "mede num laboratório, ou com uma sonda de campo próximo.": "measure in a lab or with a near-field probe.",
        "espera que acabem.": "wait for them to finish.",
        "experimenta na placa real.": "test on the physical board.",
        "confirma-os no KiCad.": "verify them in KiCad.",
        "IEC 61000-4-2, 8 kV por contacto: 30 A de pico em 0,8 ns. Se o conector fica dentro da caixa e ninguém lhe toca, não conta.": "IEC 61000-4-2, 8 kV contact: 30 A peak in 0.8 ns. Does not apply if the connector is enclosed and inaccessible.",
        "cada pista rápida seguida de 0,25 em 0,25 mm sobre a camada de cobre ao lado; volta = caminho mais curto pelo plano menos a distância direta. Assinala-se a partir de 5 mm de volta ou 2 mm sem plano (supostos).": "each high-speed trace sampled every 0.25 mm against the adjacent copper layer; detour = shortest path on the plane minus direct distance. Flagged above 5 mm detour or 2 mm without a plane (assumed thresholds).",
        "corre o DRC do KiCad. Se a placa tem alta tensão e as nets não o dizem (TS_POS, HV-), escreve-as em ts = [...] no [isolamento] do .pcb_sim.": "run KiCad DRC. If the board has high voltage not indicated by net names (TS_POS, HV-), list them in ts = [...] under [isolamento] in .pcb_sim.",
        "escreve-a no valor (10uF 25V), num campo Voltage, ou põe o número do fabricante em MPN.": "specify it in the value (10uF 25V), a Voltage field, or set the manufacturer part number in MPN.",
        "corre a simulação com o circuito no tempo e mede-as com o osciloscópio.": "run the time-domain circuit simulation and measure with the oscilloscope.",
        "guarda uma ficha [[termico]] com o θJA da datasheet.": "add a [[termico]] entry with the datasheet θJA.",
        "ensaia a placa montada na caixa.": "test the board assembled in its enclosure.",
        "O firmware não correu neste teste: não se sabe se faz o que devia na placa.": "Firmware did not run in this test: its behavior on the board was not checked.",
        "escreve um cenarios.toml com o que se espera (docs/cenarios.md) e corre `pcbsim testar-placa --cenarios`.": "write a cenarios.toml with expected behavior (docs/cenarios.md) and run `pcbsim testar-placa --cenarios`.",
        "corre a simulação, ou escreve um cenário.": "run the simulation, or write a scenario.",
        "dá-lhes um modelo SPICE na ficha ([peca.spice]).": "add a SPICE model in the part entry ([peca.spice]).",
        "Cada net do esquemático está ligada no cobre, sem curtos entre nets.": "Every schematic net is connected in copper with no shorts between nets.",
        "solução DC com os rails da placa.": "DC solution with board power rails.",
        "tensão de cada rail sem carga, das fontes do .pcb_sim e dos reguladores.": "no-load voltage of each rail from .pcb_sim supplies and regulators.",
        "tensão da fonte ou do regulador sem carga contra o máximo absoluto da ficha.": "no-load supply or regulator voltage against the part absolute maximum.",
        "maior tensão da solução DC em repouso, entre todos os estados das saídas, dos botões e das entradas; os picos ao ligar não contam.": "highest steady-state DC voltage across all output, button, and input states; turn-on transients excluded.",
        "maior corrente da solução DC com a alimentação toda ligada, entre todos os estados das saídas e dos botões; máximo da ficha.": "highest DC current with all power on across all output and button states; part maximum.",
        "maior corrente da solução DC em repouso, entre todos os estados das saídas e dos botões; máximo da ficha.": "highest steady-state DC current across all output and button states; part maximum.",
        "soma dos consumos com todas as saídas ligadas (valores típicos das fichas).": "sum of loads with all outputs on (typical datasheet values).",
        "soma dos consumos do rail com todas as saídas ligadas (valores típicos das fichas).": "sum of rail loads with all outputs on (typical datasheet values).",
        "solução DC, com o pino 1 do símbolo como positivo.": "DC solution, with symbol pin 1 as positive.",
        "circuito resolvido com o pino a 0 e a 1, com valores típicos e com os do limite da datasheet.": "circuit solved with pin at 0 and 1, using typical and datasheet-limit values.",
        "solução DC com o pull interno de cada pino, os botões soltos e as saídas em entrada.": "DC solution with each pin's internal pull, buttons released, and outputs as inputs.",
        "simulação com o firmware e as ligações do cobre (pcbsim testar).": "simulation with firmware and PCB copper connections (pcbsim testar).",
        "simulação do circuito (pcbsim testar).": "circuit simulation (pcbsim testar).",
        "a direito, na mesma camada.": "straight-line distance on the same layer.",
        "textos da serigrafia dos dois lados; não se verifica se estão na zona certa nem se ela tem contorno (Formula Student Rules 2026).": "silkscreen text on both sides; placement inside the zone and outline are not checked (Formula Student Rules 2026).",
        "verificou-se e não havia este problema.": "checked and this issue was not present.",
        "verificou-se outra vez e já não há este problema.": "re-checked and this issue is gone.",
        "O .pcb_sim também mudou: parte das diferenças pode vir daí e não da placa.": "The .pcb_sim file also changed: some differences may come from it rather than the board.",
        "O resultado de antes não diz com que versão do NeoSim se fez: as diferenças podem vir do programa e não da placa.": "The previous result does not state which NeoSim version produced it: differences may come from the software rather than the board.",
        "Os dois resultados são de versões diferentes do NeoSim: as diferenças podem vir do programa e não da placa.": "The two results are from different NeoSim versions: differences may come from the software rather than the board.",
        "Placa sem microcontrolador: simula-se só o circuito (botões, interruptores, relés, LEDs e alimentação), sem firmware.": "Board without a microcontroller: only the circuit is simulated (buttons, switches, relays, LEDs, and power), with no firmware.",
    }
    if s in _exatas:
        return _exatas[s]

    if m := re.match(r"^R·I nas pistas entre o (\S+) e o (\S+) e na volta pela massa, com ([0-9,]+ (?:µA|mA|A))(.*); limite de ([0-9,]+ %) dos ([0-9,]+ V)\.$", s):
        quando = _quando_en(m.group(4))
        return f"I·R along traces between {m.group(1)} and {m.group(2)} plus ground return, at {_num_en(m.group(3))}{quando}; limit {_num_en(m.group(5))} of {_num_en(m.group(6))}."
    if m := re.match(r"^IPC-2221 na (via|pista) mais fina de cada net(.*); os planos não contam\.$", s):
        tipo = "via" if m.group(1) == "via" else "trace"
        quando = _quando_en(m.group(2))
        return f"IPC-2221 on the thinnest {tipo} of each net{quando}; copper planes excluded."
    if m := re.match(r"^T = ([0-9,]+ °C) \+ ([0-9,]+ (?:mW|W)) × ([0-9,]+ °C/W)(.*) = ([0-9,]+ °C), ([^()]+) \(ficha ([^)]+)\)\.$", s):
        viz = _num_en(m.group(4)).replace(" das vizinhas", " from neighbors")
        quando = _quando_en(" " + m.group(6)).strip()
        return f"T = {_num_en(m.group(1))} + {_num_en(m.group(2))} × {_num_en(m.group(3))}{viz} = {_num_en(m.group(5))}, {quando} (entry {m.group(7)})."
    if m := re.match(r"^circuito do pino resolvido a 0 e a 1, com ([0-9,]+ Ω) de saída\.$", s):
        return f"pin circuit solved at 0 and 1, with {_num_en(m.group(1))} output impedance."
    if m := re.match(r"^tensão da datasheet do (\S+) \(a solução DC não calcula esta net\)\.$", s):
        return f"datasheet voltage of {m.group(1)} (not calculated by DC solution)."
    if m := re.match(r"^As peças não são as mesmas \((.+)\)\. Uma peça que mudou de referência conta como duas diferentes\.$", s):
        partes = m.group(1).replace("só antes:", "before only:").replace("só agora:", "now only:")
        partes = re.sub(r" e mais (\d+)", r" and \1 more", partes)
        return f"Parts differ ({partes}). A part whose reference changed counts as two differences."
    if m := re.match(r"^O resultado de uma versão anterior da placa não se consegue ler, e não se compara com ela\. Podes apagar o ficheiro (.+)\.$", s):
        return f"Could not read a previous board version result, so it is skipped in comparisons. You can delete the file {m.group(1)}."
    if m := re.match(r"^Este resultado não ficou guardado para comparar mais tarde: (.+)\.$", s):
        return f"This result was not saved for later comparison: {m.group(1)}."

    if m := re.match(r"^ilhas de cobre da \.kicad_pcb contra as (\d+) nets do esquemático\.$", s):
        return f"copper islands from .kicad_pcb compared against the {m.group(1)} schematic nets."
    if m := re.match(r"^o (\S+) recebe menos ([0-9,]+ (?:mV|V)) do que o (\S+) dá\.$", s):
        return f"{m.group(1)} receives {_num_en(m.group(2))} less than {m.group(3)} supplies."
    if m := re.match(r"^das (\d+) nets com corrente, a que mais aquece é a (\S+): ([0-9,]+ °C) com ([0-9,]+ (?:mA|A))\.$", s):
        return f"of {m.group(1)} nets carrying current, the warmest is {m.group(2)}: {_num_en(m.group(3))} at {_num_en(m.group(4))}."
    if m := re.match(r"^([0-9,]+ (?:mV|V|mA|A)), com máximo de ([0-9,]+ (?:mV|V|mA|A))\.$", s):
        return f"{_num_en(m.group(1))}, max {_num_en(m.group(2))}."
    if m := re.match(r"^([0-9,]+ V), com nominal de ([0-9,]+ V) \(no campo (.+)\)\.$", s):
        return f"{_num_en(m.group(1))}, rated {_num_en(m.group(2))} ({m.group(3)} field)."
    if m := re.match(r"^a placa pede até ([0-9,]+ (?:mA|A)) e a fonte dá ([0-9,]+ (?:mA|A))\.(.*)$", s):
        resto = m.group(3).replace(" Falta o consumo de ", " Missing draw for ").replace(", que o modelo não tem.", " (not modeled).")
        return f"board draws up to {_num_en(m.group(1))}, supply provides {_num_en(m.group(2))}.{resto}"
    if m := re.match(r"^até ([0-9,]+ (?:mA|A)), com máximo de ([0-9,]+ (?:mA|A))\.(.*)$", s):
        resto = m.group(3).replace(" Falta o consumo de ", " Missing draw for ").replace(", que o modelo não tem.", " (not modeled).")
        return f"up to {_num_en(m.group(1))}, max {_num_en(m.group(2))}.{resto}"
    if m := re.match(r"^chega a ([0-9,]+) °C, com máximo de ([0-9,]+) °C\.$", s):
        return f"reaches {_num_en(m.group(1))} °C, max {_num_en(m.group(2))} °C."
    if m := re.match(r"^acende sempre que a placa tem energia \(([0-9,]+ (?:mA|A))\)\.$", s):
        return f"always on whenever the board is powered ({_num_en(m.group(1))})."

    if m := re.match(r"^Não se sabe a tensão: (.+)\.$", s):
        return f"Voltage unknown: {m.group(1)}."
    if m := re.match(r"^A conta falhou \((.+)\)\.$", s):
        return f"Calculation failed ({m.group(1)})."
    if m := re.match(r"^Não se conseguiu ler o cobre da placa \((.+)\)\.$", s):
        return f"Could not read the board copper ({m.group(1)})."
    if m := re.match(r"^O NeoSim não verifica os pinos de arranque do (.+)\.$", s):
        return f"NeoSim does not check strapping pins for {m.group(1)}."
    if m := re.match(r"^Ainda estão a correr: faltam? (\d+) de (\d+)\.$", s):
        return f"Still running: {m.group(1)} of {m.group(2)} remaining."
    if m := re.match(r"^Há (\d+) por correr: (.+)\.$", s):
        return f"{m.group(1)} left to run: {m.group(2)}."
    if m := re.match(r"^Não se conseguiu montar o circuito para o ngspice \((.+)\)\.$", s):
        return f"Could not build the circuit for ngspice ({m.group(1)})."
    if m := re.match(r"^O NeoSim não simula o que fazem: (.+)\.$", s):
        mot = m.group(1).replace("sem modelo SPICE", "no SPICE model")
        return f"NeoSim does not simulate their behavior: {mot}."

    # --- Avisos da verificação da placa (board.py, cobre.py, cli.py, dc.py, eletrico.py, alimentacao.py, quedas.py, termica.py, monitores.py, projeto_sim.py) ---
    # Curto-circuito / zonas / diferenças entre esquemático e PCB
    if m := re.match(r"^Curto entre as nets (.+) e (.+): (.+)\.$", s):
        return f"Short circuit between nets {m.group(1)} and {m.group(2)}: {m.group(3)}."
    if m := re.match(r"^Não (?:vão|vai) funcionar na placa: (.+)\. Causa: (.+)$", s):
        return f"Will not work on the board: {m.group(1)}. Cause: {texto_mensagem(m.group(2))}"
    if m := re.match(r"^(.+): no esquemático é o ([^ ]+) \(nível ([^)]+)\), mas na PCB ficou ([^ ]+) \(nível ([^)]+)\)\.$", s):
        return f"{m.group(1)}: in the schematic it is {m.group(2)} (active {m.group(3)}), but on the PCB it is {m.group(4)} (active {m.group(5)})."
    if m := re.match(r"^(.+): na PCB aparece como (\S+) no (\S+), o que não acontece no esquemático\.$", s):
        return f"{m.group(1)}: appears on the PCB as {m.group(2)} on {m.group(3)}, which is not in the schematic."
    if m := re.match(r"^(.+): o (\S+) está em curto com o (\S+)\. Os dois pinos ficam sempre ao mesmo nível e podem estragar-se se o firmware os puser em níveis diferentes\. A simulação segue o (\S+)\.$", s):
        return f"{m.group(1)}: {m.group(2)} is shorted to {m.group(3)}. Both pins stay at the same level and may be damaged if firmware drives them differently. Simulation follows {m.group(4)}."

    # MCU / múltiplos MCUs / pinos de strapping
    if m := re.match(r"^(.+) \(([^)]+)\): não reconheço nenhum pino como GPIO, e nada na placa fica ligado ao firmware\. Os pinos do símbolo chamam-se (.+); os GPIO têm de ter nomes como (.+)\.$", s):
        return f"{m.group(1)} ({m.group(2)}): no pin was recognized as a GPIO, so nothing on the board connects to the firmware. Symbol pins are named {m.group(3)}; GPIOs must be named like {m.group(4)}."
    if m := re.match(r"^A placa tem mais do que um microcontrolador: só (.+)\. Os pinos do (.+) ficam soltos\.$", s):
        quem = m.group(1).replace("o firmware do ", "firmware for ").replace(" corre", " runs").replace("os pinos do ", "pins of ").replace(" se põem à mão", " are set manually")
        return f"The board has more than one microcontroller: only {quem}. Pins of {m.group(2)} are left floating."
    if m := re.match(r"^Pino de strapping: (.+), entre o 0 e o 1: o modo de arranque fica ao acaso\.$", s):
        return f"Strapping pin: {m.group(1)}, between 0 and 1: boot mode is indeterminate."
    if m := re.match(r"^Pino de strapping: (.+): (.+)\.$", s):
        return f"Strapping pin: {m.group(1)}: {m.group(2)}."

    # Biblioteca / valores ilegíveis / resistências variáveis / .pcb_sim
    if m := re.match(r"^Fichas de peças ignoradas: (.+)$", s):
        return f"Ignored part entries: {m.group(1)}"
    if m := re.match(r"^(.+): não consigo ler o valor (.+) como resistência \(ex\.: 330, 4k7, 10k\); na simulação fica como circuito aberto\.$", s):
        return f"{m.group(1)}: cannot parse value {m.group(2)} as a resistance (e.g. 330, 4k7, 10k); treated as an open circuit."
    if m := re.match(r"^(.+) \(([^)]*)\): não sei a tensão deste zener e na simulação ele não segura nada; escreve-a no valor \(ex\.: 3V3\)\.$", s):
        return f"{m.group(1)} ({m.group(2)}): unknown zener voltage, so it does not clamp in simulation; write it in the value (e.g. 3V3)."
    if m := re.match(r"^(.+) \(([^)]*)\) é uma resistência variável: simula-se com o valor escrito, o máximo dela\.$", s):
        return f"{m.group(1)} ({m.group(2)}) is a variable resistor: simulated at its written maximum value."
    if m := re.match(r"^Retirados da simulação no \.pcb_sim: (.+)\.$", s):
        return f"Excluded from simulation in .pcb_sim: {m.group(1)}."

    # Simulação DC / térmica / pistas / PCB em falta
    if s == "A solução DC da placa não convergiu: as tensões e as correntes do circuito podem estar erradas.":
        return "The board DC solution did not converge: circuit voltages and currents may be inaccurate."
    if m := re.match(r"^Ficha térmica ignorada: (.+)$", s):
        return f"Ignored thermal entry: {m.group(1)}"
    if m := re.match(r"^Não consegui calcular as temperaturas \((.+)\)\.$", s):
        return f"Could not calculate temperatures ({m.group(1)})."
    if m := re.match(r"^Não consegui calcular a resistência das pistas \((.+)\): a simulação usa cobre sem resistência\.$", s):
        return f"Could not calculate trace resistance ({m.group(1)}): simulation uses zero-resistance copper."
    if m := re.match(r"^Peças que dissipam mais de 50 mW sem ficha térmica: (.+)\.$", s):
        return f"Parts dissipating more than 50 mW without thermal data: {m.group(1)}."
    if m := re.match(r"^Não encontrei a PCB \(\.kicad_pcb\) (.+): a simulação usa as ligações do esquemático e não verifica o cobre \(uma pista em falta passa sem erro\)\.(.*)$", s):
        return f"Could not find the PCB (.kicad_pcb) {m.group(1)}: simulation uses schematic connections and does not verify copper (missing traces go undetected).{m.group(2)}"

    # Queda nas pistas / cobre fino
    if m := re.match(r"^Queda nas pistas: o (\S+) recebe menos ([0-9,]+ (?:mV|V)) do que o (\S+) dá na ([^ ]+)(.*)$", s):
        return f"Trace drop: {m.group(1)} receives {_num_en(m.group(2))} less than {m.group(3)} supplies on {m.group(4)}{_num_en(m.group(5))}"
    if m := re.match(r"^Cobre fino: a net (\S+) leva ([0-9,]+ (?:mA|A)) por (.+)$", s):
        return f"Thin copper: net {m.group(1)} carries {_num_en(m.group(2))} through {_num_en(m.group(3))}"

    # LEDs, botões, relés, alimentações
    if m := re.match(r"^([^:]+): (\S+) sem duas ligações; não entra na simulação\.$", s, re.I):
        return f"{m.group(1)}: {m.group(2)} lacks two connections; excluded from simulation."
    if m := re.match(r"^([^:]+): (\S+) sem duas ligações; não entra no circuito\.$", s, re.I):
        return f"{m.group(1)}: {m.group(2)} lacks two connections; excluded from the circuit."
    if m := re.match(r"^(.+): LED com pinos por ligar\.$", s):
        return f"{m.group(1)}: LED has unconnected pins."
    if m := re.match(r"^(.+) está ligado ao (\S+) sem resistência em série\.$", s):
        return f"{m.group(1)} is connected to {m.group(2)} without a series resistor."
    if m := re.match(r"^(.+) \(LED de alimentação\) não acende: passam só (.+)\.$", s):
        return f"{m.group(1)} (power LED) does not light up: only {_num_en(m.group(2))} flows."
    if m := re.match(r"^(.+) fica sempre ligado, qualquer que seja o nível do (\S+)\.$", s):
        return f"{m.group(1)} stays always on regardless of {m.group(2)}."
    if m := re.match(r"^(.+) nunca acende: nada na placa lhe dá corrente \(passam no máximo (.+)\)\.$", s):
        return f"{m.group(1)} never lights up: nothing on the board supplies current (max {_num_en(m.group(2))})."
    if m := re.match(r"^(.+) nunca fecha: a bobina chega no máximo a (.+)\.$", s):
        return f"{m.group(1)} never closes: coil voltage reaches at most {_num_en(m.group(2))}."
    if m := re.match(r"^(.+) está ao contrário: o cátodo fica do lado da alimentação e o ânodo do lado da massa; nunca acende\.$", s):
        return f"{m.group(1)} is reversed: cathode faces the supply and anode faces ground; it never lights up."

    # Temperatura / monitores / alimentação / tolerâncias
    if m := re.match(r"^(.+): chega a ([0-9,]+) °C, perto do máximo \(([0-9,]+) °C\)(.*)\.$", s):
        ctx = m.group(4).replace(" (com todas as saídas ligadas)", " (with all outputs on)")
        return f"{m.group(1)}: reaches {_num_en(m.group(2))} °C, close to max ({_num_en(m.group(3))} °C){ctx}."
    if m := re.match(r"^Sobretensão: (.+) tem ([0-9,]+) V no (.+), com máximo absoluto de ([0-9,]+) V; na placa real fica destruído\.$", s):
        return f"Overvoltage: {m.group(1)} has {_num_en(m.group(2))} V on {m.group(3)}, absolute max {_num_en(m.group(4))} V; it will be damaged on the real board."
    if m := re.match(r"^Não encontrei a fonte da placa: suponho ([0-9,]+ V) em ([^ ]+) \(pelo nome da net\),(.*)$", s):
        return f"Board power supply not found: assuming {_num_en(m.group(1))} on {m.group(2)} (from net name),{_num_en(m.group(3))}"
    if m := re.match(r"^O (\S+) dá ([0-9,]+ V) em (\S+), e o nome da net diz ([0-9,]+ V): confirma (.+)\.$", s):
        return f"{m.group(1)} outputs {_num_en(m.group(2))} on {m.group(3)}, but the net name says {_num_en(m.group(4))}: check {m.group(5)}."
    if m := re.match(r"^O EN do (\S+) não tem pull-up: a datasheet manda não o deixar solto, e o chip pode não arrancar(.*)$", s):
        return f"EN on {m.group(1)} has no pull-up: the datasheet advises against leaving it floating, and the chip may fail to boot{m.group(2)}"
    if m := re.match(r"^O EN do (\S+) está solto e a ficha dele não diz o que isso faz: suponho-o ligado\.$", s):
        return f"EN on {m.group(1)} is floating and its entry does not specify behavior: assuming enabled."
    if m := re.match(r"^Tolerâncias: o (.+)$", s):
        return f"Tolerances: {_num_en(m.group(1))}"

    # alimentacao.py
    if m := re.match(r"^A alimentação entra pelo (.+), mas nenhum conector tem a massa da placa: sem ela não há caminho de retorno\.$", s):
        return f"Power enters through {m.group(1)}, but no connector has board ground: without it there is no return path."
    if m := re.match(r"^O (\S+) traz (\S+), um nome que não diz a tensão: suponho ([0-9,]+ V) \((.+)\)\. Se não é esta, muda-a na fonte\.$", s):
        return f"{m.group(1)} brings {m.group(2)}, whose name does not indicate voltage: assuming {_num_en(m.group(3))} ({m.group(4)}). If different, change it on the supply."
    if m := re.match(r"^O (\S+) dá tensão a (\S+) e é comandado por (.+), que não se simula: suponho-o ligado\.$", s):
        return f"{m.group(1)} supplies {m.group(2)} and is controlled by {m.group(3)}, which is not simulated: assuming enabled."
    if m := re.match(r"^A tensão que o (\S+) dá em (\S+) depende do (.+), que não se simula: suponho ([0-9,]+ V)\.$", s):
        return f"The voltage {m.group(1)} outputs on {m.group(2)} depends on {m.group(3)}, which is not simulated: assuming {_num_en(m.group(4))}."
    if m := re.match(r"^O (\S+) está em série na alimentação \((\S+) e (\S+)\): (.+)\. Abre-se e fecha-se na janela\.$", s):
        return f"{m.group(1)} is in series on the power rail ({m.group(2)} and {m.group(3)}): {m.group(4)}. Can be toggled in the window."
    if m := re.match(r"^O (\S+) só recebe tensão com (.+): a placa começa desligada\.$", s):
        return f"{m.group(1)} only receives power with {m.group(2)}: the board starts unpowered."
    if m := re.match(r"^O (\S+) só dá tensão a (\S+) com (.+): começa desligado\.$", s):
        return f"{m.group(1)} only supplies {m.group(2)} with {m.group(3)}: starts off."
    if m := re.match(r"^O (\S+) nunca conduz \((.+)\): a alimentação de (\S+) passa só pelo díodo interno dele, que lhe tira cerca de ([0-9,]+ V) e aquece com a corrente\.$", s):
        return f"{m.group(1)} never conducts ({m.group(2)}): power to {m.group(3)} passes only through its body diode, dropping about {_num_en(m.group(4))} and heating up."
    if m := re.match(r"^O EN do (\S+) fica a ([0-9,]+ V) \(([^)]+)\): a datasheet só garante que liga acima de ([0-9,]+ V)\.$", s):
        return f"EN on {m.group(1)} is at {_num_en(m.group(2))} ({m.group(3)}): the datasheet only guarantees turn-on above {_num_en(m.group(4))}."

    # board.py
    if m := re.match(r"^(\S+) é um (.+): o pcbsim corre firmware do (.+)\. O cobre e o circuito são verificados, mas o firmware não corre\.$", s):
        sup = (
            m.group(3)
            .replace("ESP32 clássico", "classic ESP32")
            .replace(", do ESP32-S3", ", ESP32-S3")
            .replace(" e dos STM32 ", ", and STM32 ")
            .replace("um núcleo", "single core")
            .replace(" e ", " and ")
        )
        return f"{m.group(1)} is a {m.group(2)}: pcbsim runs firmware for {sup}. Copper and circuit are checked, but firmware will not run."
    if m := re.match(r"^(.+) usa\(m\) o (\S+), que no (.+) só funciona como entrada\.$", s):
        return f"{m.group(1)} uses {m.group(2)}, which is input-only on {m.group(3)}."
    if m := re.match(r"^(\S+) \((.+)\) é um pino de strapping do (.+); confirma que este circuito não muda o modo de arranque\.$", s):
        return f"{m.group(1)} ({m.group(2)}) is a strapping pin on {m.group(3)}; verify this circuit does not alter the boot mode."
    if m := re.match(r"^([^:]+): o (\S+) não tem resistência de (\S+) na placa, nem (\S+) interno \(é só de entrada\): com o contacto aberto o pino fica solto e o firmware lê ruído\.$", s):
        return f"{m.group(1)}: {m.group(2)} has no {m.group(3)} resistor on the board and no internal {m.group(4)} (input-only): when open, the pin floats and firmware reads noise."
    if m := re.match(r"^([^:]+): o (\S+) não tem resistência de (\S+) na placa; o firmware tem de ligar o (\S+) interno\.$", s):
        return f"{m.group(1)}: {m.group(2)} has no {m.group(3)} resistor on the board; firmware must enable the internal {m.group(4)}."

    # cli.py
    if m := re.match(r"^Há um cristal no PF0 \(OSC_IN\) do (\S+) mas o valor dele não diz a frequência: a simulação supõe 8 MHz\. Se for outra, os tempos e as portas série do firmware saem errados\. Escreve-a no valor \(ex\.: 8MHz\)\.$", s):
        return f"There is a crystal on PF0 (OSC_IN) of {m.group(1)} without a frequency in its value: assuming 8 MHz. If different, firmware timing and serial ports will be wrong. Write it in the value (e.g. 8MHz)."
    if m := re.match(r'^O (\S+) não indica a PCB; usei (\S+), que está ao lado do esquemático\. Acrescenta pcb = "([^"]+)" em \[placa\] para não depender disto\.$', s):
        return f'{m.group(1)} does not specify the PCB; using {m.group(2)} found next to the schematic. Add pcb = "{m.group(3)}" under [placa] to make it explicit.'

    # dc.py
    if m := re.match(r"^Sobretensão: o (\S+) do (\S+) fica a ([0-9,]+ V) com o pino em entrada(.*) \(net ([^:]+): (.+)\), acima do máximo de um pino \(([0-9,]+ V)\); (.+)$", s):
        return f"Overvoltage: {m.group(1)} on {m.group(2)} reaches {_num_en(m.group(3))} as input{m.group(4)} (net {m.group(5)}: {m.group(6)}), above pin max ({_num_en(m.group(7))}); {m.group(8)}"
    if m := re.match(r"^([^:]+): a fonte de ([0-9.,]+ V) fica de fora da solução DC: os rails impõem ([0-9.,]+ V) entre (\S+) e (\S+)\.$", s):
        return f"{m.group(1)}: the {_num_en(m.group(2))} source is excluded from the DC solution: rails impose {_num_en(m.group(3))} between {m.group(4)} and {m.group(5)}."

    # eletrico.py
    if m := re.match(r"^([^:]+): fonte de ([^;]+) na net (\S+); o pcbsim só simula tensões positivas e não a usa\.$", s):
        return f"{m.group(1)}: {_num_en(m.group(2))} supply on net {m.group(3)}; pcbsim only simulates positive voltages and ignores it."
    if m := re.match(r"^(\S+) dá ([^ ]+ V) na net (.+): polaridade invertida\. As peças ligadas ficam com tensão inversa; a simulação trata a net como se estivesse a 0 V\.$", s):
        return f"{m.group(1)} supplies {_num_en(m.group(2))} on net {m.group(3)}: reversed polarity. Connected parts see reverse voltage; simulation treats the net as 0 V."
    if m := re.match(r"^(\S+) a ([^:]+): o pino (\S+) ([0-9,]+ (?:mA|A)), acima do máximo do ([^ (]+) \(([0-9,]+ (?:mA|A))\)\.$", s):
        return f"{m.group(1)} at {m.group(2)}: pin {m.group(3)} {_num_en(m.group(4))}, above {m.group(5)} maximum ({_num_en(m.group(6))})."
    if m := re.match(r"^(\S+) a ([^:]+): o pino (\S+) ([0-9,]+ (?:mA|A)), acima do recomendado \(([0-9,]+ (?:mA|A))\)\.$", s):
        return f"{m.group(1)} at {m.group(2)}: pin {m.group(3)} {_num_en(m.group(4))}, above recommended ({_num_en(m.group(5))})."
    if m := re.match(r"^([^:]+): comandado pelo (\S+) \(([^)]*)\), que não tem ficha na biblioteca\. Supõe-se que liga com o (\S+) a ([^;]+); não se verifica se a tensão e a corrente chegam\.$", s):
        return f"{m.group(1)}: driven by {m.group(2)} ({m.group(3)}), which has no library entry. Assumed to turn on with {m.group(4)} at {m.group(5)}; voltage and current are not verified."
    if m := re.match(r"^(\S+) \(([^)]*)\): o valor não diz a tensão da bobina\. Suponho um relé de ([^,]+), pela alimentação dele, com uma bobina de ([^.]+)\.$", s):
        return f"{m.group(1)} ({m.group(2)}): value does not state coil voltage. Assuming a {_num_en(m.group(3))} relay from its supply, with a {_num_en(m.group(4))} coil."
    if m := re.match(r"^(\S+) funciona com valores típicos, mas pode não (\S+) com peças no limite da datasheet \((.+)\)\.$", s):
        return f"{m.group(1)} works with typical values, but may fail to switch at datasheet limits ({m.group(3)})."
    if m := re.match(r"^(\S+) não (\S+) enquanto faltar a tensão em (.+)\.$", s):
        return f"{m.group(1)} will not operate while voltage is missing on {m.group(3)}."
    if m := re.match(r"^([^:]+): (.+) que nunca (?:fecha|acende): na ligação dele, (.+) não .+ \(DNP\)\.$", s):
        return f"{m.group(1)}: {m.group(2)} never activates: {m.group(3)} is not populated (DNP)."
    if m := re.match(r"^([^:]+): a saída nunca (.+), qualquer que seja o nível do (\S+)\. Confirma a ligação do transístor à (.+) e à porta ou base\.$", s):
        return f"{m.group(1)}: output never activates regardless of {m.group(3)}. Check the transistor connections to power/ground and gate/base."
    if m := re.match(r"^([^:]+): a saída fica sempre a conduzir, qualquer que seja o nível do (\S+)\.$", s):
        return f"{m.group(1)}: output stays always conducting regardless of {m.group(2)}."
    if m := re.match(r"^([^:]+): a saída conduz com o (\S+) solto; a carga liga-se logo que a placa arranca, antes do firmware, e com o chip em reset\. Se não é de propósito, falta uma resistência que mantenha o transístor cortado\.$", s):
        return f"{m.group(1)}: output conducts with {m.group(2)} floating; the load turns on at power-up before firmware runs and during reset. If unintended, add a resistor to keep the transistor off."

    # monitores.py e precarga.py
    if m := re.match(r"^([^:]+): o NeoSim só o simula com um ESP32; o firmware não o vai encontrar no I2C\.$", s):
        return f"{m.group(1)}: NeoSim only simulates this with an ESP32; firmware will not find it on I2C."
    if m := re.match(r"^([^:]+): o (\S+) \((\S+)\) não tem pull-up na placa\. O I2C só funciona com os pull-ups internos do ESP32, que são fracos\.$", s):
        return f"{m.group(1)}: {m.group(2)} ({m.group(3)}) has no pull-up on the board. I2C only works using the weak internal ESP32 pull-ups."
    if m := re.match(r"^([^:]+): o ALERT vai ao (\S+), mas o NeoSim não mexe nesse pino\. O firmware vê os alertas só ao ler o registo Mask/Enable\.$", s):
        return f"{m.group(1)}: ALERT goes to {m.group(2)}, which NeoSim does not drive. Firmware sees alerts only by reading the Mask/Enable register."
    if m := re.match(r"^([^:]+): (.+)\. O firmware não o vai encontrar no I2C\.$", s):
        return f"{m.group(1)}: {m.group(2)}. Firmware will not find it on I2C."
    if m := re.match(r"^([^:]+): não encontrei a resistência de pré-carga na placa; uso 2 kΩ \(põe r_pre_ohm\)\.$", s):
        return f"{m.group(1)}: pre-charge resistor not found on the board; using 2 kΩ (set r_pre_ohm)."
    if m := re.match(r"^([^:]+): falta (saida_\S+) \(o pino low-side que comanda o (.+)\)\.$", s):
        return f"{m.group(1)}: missing {m.group(2)} (low-side pin driving {m.group(3)})."
    if m := re.match(r"^([^:]+): mensagens CAN mal escritas, que não se enviam: ([^.]+)\. Esperava (.+)\.$", s):
        return f'{m.group(1)}: malformed CAN messages (not sent): {m.group(2)}. Expected ID#data@ms in hex with period in ms (e.g. "100#01@50"; 29-bit IDs start with x).'

    # projeto_sim.py
    if m := re.match(r"^([^:]+): o divisor da placa não chega a 1 com 3,3 V; suponho que o sinal de fora é de ([^,]+), como a alimentação \(muda-se com tensao_v nos parâmetros\)\.$", s):
        return f"{m.group(1)}: board divider does not reach logic 1 at 3.3 V; assuming external signal is {_num_en(m.group(2))} like the supply (override with tensao_v)."
    if m := re.match(r"^Biblioteca de periféricos: (.+)$", s):
        return f"Peripherals library: {m.group(1)}"
    if m := re.match(r"^([^:]+): o pino (\S+) não existe na placa; a (.+) não fica ligada\.$", s):
        return f"{m.group(1)}: pin {m.group(2)} does not exist on the board; {m.group(3)} is not connected."
    if m := re.match(r"^([^:]+): ([^;]+); o (.+) não vai mudar\.$", s):
        return f"{m.group(1)}: {m.group(2)}; {m.group(3)} will not change."
    if m := re.match(r"^([^:]+): escolheste o (\S+), mas na placa o pino (\S+) liga (.+)\. A simulação usa o (\S+)\.$", s):
        return f"{m.group(1)}: you selected {m.group(2)}, but on the board pin {m.group(3)} connects {m.group(4)}. Simulation uses {m.group(5)}."
    if m := re.match(r"^([^:]+): o ADC do (.+) ainda não chega ao firmware no Renode \(só os do STM32F4 e do STM32G4\); a tensão entra no circuito e no osciloscópio, mas o analogRead não a lê\.$", s):
        return f"{m.group(1)}: {m.group(2)} ADC is not yet wired to firmware in Renode (only STM32F4 and STM32G4); voltage appears in the circuit and oscilloscope, but analogRead will not read it."
    if m := re.match(r"^([^:]+): o (\S+) não tem ADC no ([^;(]+)(?: \(([^)]+)\))?; o analogRead não vai ler esta tensão\.$", s):
        extra = f" ({m.group(4)})" if m.group(4) else ""
        return f"{m.group(1)}: {m.group(2)} has no ADC on {m.group(3).strip()}{extra}; analogRead will not read this voltage."
    if m := re.match(r"^([^:]+): o (\S+) é do ADC2, que não funciona com o Wi-Fi ligado\. Se o firmware usar Wi-Fi, passa para um pino do ADC1 \((.+)\)\.$", s):
        return f"{m.group(1)}: {m.group(2)} is on ADC2, which does not work while Wi-Fi is active. If firmware uses Wi-Fi, move to an ADC1 pin ({m.group(3)})."
    if m := re.match(r"^([^:]+): não há nenhuma ficha de periférico (.+) \(pcbsim perifericos mostra o catálogo\); (.+)\.$", s):
        return f"{m.group(1)}: no peripheral entry {m.group(2)} (run pcbsim perifericos to list catalog); {m.group(3)}."
    if m := re.match(r"^([^:]+): a ficha (.+) é do tipo (\S+), não (\S+); uso o tipo (\S+) sem a ficha\.$", s):
        return f"{m.group(1)}: entry {m.group(2)} is of type {m.group(3)}, not {m.group(4)}; using type {m.group(5)} without the entry."
    if m := re.match(r"^([^:]+): o endereço I2C (0x[0-9A-Fa-f]+) não é válido\.$", s):
        return f"{m.group(1)}: I2C address {m.group(2)} is invalid."
    if m := re.match(r"^([^:]+): o (\S+) \(([^)]+)\) não tem pull-up na placa; confirma que o módulo ligado o tem\.$", s):
        return f"{m.group(1)}: {m.group(2)} ({m.group(3)}) has no pull-up on the board; verify the connected module has one."
    if m := re.match(r"^([^:]+): SDA no (\S+) e SCL no (\S+); o Wire usa 21/22 por omissão, por isso o firmware tem de chamar Wire\.begin\((\d+), (\d+)\)\.$", s):
        return f"{m.group(1)}: SDA on {m.group(2)} and SCL on {m.group(3)}; Wire defaults to 21/22, so firmware must call Wire.begin({m.group(4)}, {m.group(5)})."

    # simbolo.py e condensadores.py
    if m := re.match(r"^(.+): na ficha (\S+) há valores que não vêm da datasheet; suponho (.+)\.$", s):
        return f"{m.group(1)}: entry {m.group(2)} has assumed values not from the datasheet; assuming {_num_en(m.group(3))}."
    if m := re.match(r"^Reconhecidas pelo símbolo do KiCad, com os valores típicos da família: (.+)\.$", s):
        return f"Recognized from KiCad symbol using typical family values: {_num_en(m.group(1))}."
    if m := re.match(r"^(\S+): condensador polarizado ao contrário, com ([0-9,]+ V) inversos(.*)\. Na placa real pode rebentar\.$", s):
        return f"{m.group(1)}: polarized capacitor reversed, with {_num_en(m.group(2))} reverse voltage{_quando_en(m.group(3))}. May fail/burst on the real board."
    if m := re.match(r"^(.+), acima da tensão nominal dele \(([0-9,]+ V), ([^)]+)\)\. Na placa real pode entrar em curto\.$", s):
        return f"{_num_en(m.group(1))}, above its voltage rating ({_num_en(m.group(2))}, {m.group(3)}). May short on the real board."
    if m := re.match(r"^(.+), a mais de (\d+ %) da tensão nominal \(([0-9,]+ V), ([^)]+)\): sobra pouca folga para picos\.$", s):
        return f"{_num_en(m.group(1))}, over {m.group(2)} of its voltage rating ({_num_en(m.group(3))}, {m.group(4)}): little margin left for transients."

    # cobre.py
    if m := re.match(r"^Curto-circuito entre (.+)\.$", s):
        nets = re.sub(r" e ", " and ", m.group(1))
        return f"Short circuit between {nets}."
    if m := re.match(r"^(\S+) está no esquemático mas não na PCB(.*)\.$", s):
        sufixo = (
            m.group(2)
            .replace(" (no esquemático está marcada para não ir para a placa)", " (marked excluded from board in the schematic)")
            .replace(" (não se monta)", " (DNP)")
        )
        return f"{m.group(1)} is in the schematic but missing from the PCB{sufixo}."
    if m := re.match(r"^O pino (\S+) de (\S+) \(([^)]+)\) não tem pad na PCB\.$", s):
        return f"Pin {m.group(1)} of {m.group(2)} ({m.group(3)}) has no pad on the PCB."
    if m := re.match(r"^(\S+) está na PCB mas não no esquemático \(liga a ([^)]+)\): a peça não entra na simulação\.$", s):
        return f"{m.group(1)} is on the PCB but not in the schematic (connects {m.group(2)}): part excluded from simulation."
    if m := re.match(r"^(.+) \(([^)]+)\) não (?:estão ligados|está ligado) por cobre; só funcionam? porque a peça liga estes pinos por dentro\.$", s):
        return f"{m.group(1)} ({m.group(2)}) not connected by copper; only works because the part connects these pins internally."
    if m := re.match(r"^(\S+): no esquemático (?:os pinos|o pino) (.+) (?:estão|está) sem ligação, mas na PCB (?:ligam|liga) a (.+)\. O esquemático e a PCB não batem certo\.$", s):
        pinos = m.group(2).replace(" e ", " and ")
        nets = m.group(3).replace(" e ", " and ")
        return f"{m.group(1)}: pin(s) {pinos} unconnected in the schematic, but connected to {nets} on the PCB. Schematic and PCB do not match."
    if m := re.match(r"^A zona da net (\S+) está preenchida mas não tem cobre nenhum: não liga nada\.$", s):
        return f"Zone on net {m.group(1)} is filled but contains no copper: it connects nothing."
    if m := re.match(r"^A zona da net (\S+) não está preenchida no ficheiro: a simulação supõe que ela liga tudo o que é da net dentro do contorno, e um corte no cobre não se vê\. Preenche as zonas no KiCad \(tecla B\) e guarda\.$", s):
        return f"Zone on net {m.group(1)} is unfilled in the file: simulation assumes it connects everything on the net inside its outline, so copper splits go undetected. Fill zones in KiCad (key B) and save."
    if m := re.match(r'^O texto "([^"]*)" está em cobre \(([^)]+)\) por cima de cobre de (.+): pode fazer um curto, e a simulação não o tem em conta\.$', s):
        sob = m.group(3).replace("sem net", "no net").replace(" e ", " and ")
        return f'Text "{m.group(1)}" is on copper ({m.group(2)}) over copper of {sob}: may cause a short, not accounted for by simulation.'

    return msg


def _lista_en(s: str) -> str:
    return re.sub(r" e mais (\d+)$", r" and \1 more", s)


def _titulo(titulo: str) -> str:
    if titulo in _TITULOS_EXATOS:
        return _TITULOS_EXATOS[titulo]
    for padrao, sub in _PADROES_TITULO:
        if padrao.match(titulo):
            return padrao.sub(sub, titulo)
    for pt, en in _TITULOS_PREFIXO:
        if titulo.startswith(pt + " "):
            return f"{en} {_lista_en(titulo[len(pt) + 1:])}"
    return titulo


def _veredicto(texto: str) -> str:
    s = texto.rstrip(".")
    partes = []
    for p in s.split(", "):
        if p == "Sem falhas no que se testou":
            partes.append("No failures in what was tested")
        elif m := re.match(r"^(\d+) falhas?$", p):
            n = int(m.group(1))
            partes.append(f"{n} {'failure' if n == 1 else 'failures'}")
        elif m := re.match(r"^(\d+) pontos? a ver$", p):
            partes.append(f"{m.group(1)} to review")
        elif m := re.match(r"^(\d+) provas? (?:passou|passaram)$", p):
            partes.append(f"{m.group(1)} passed")
        elif m := re.match(r"^(\d+) (?:ficou|ficaram) por testar$", p):
            partes.append(f"{m.group(1)} not tested")
        else:
            partes.append(p)
    return ", ".join(partes) + "."


def _quando_en(s: str) -> str:
    return (
        s.replace(" com as saídas do MCU a 1", " with MCU outputs high")
        .replace(" com as saídas do MCU a 0", " with MCU outputs low")
        .replace(" com todas as saídas ligadas", " with all outputs on")
        .replace(" em repouso", " at idle")
    )


def texto_periferico(texto: str) -> str:
    """Traduz o texto curto do cartão de um periférico (ex.: 'aceso', 'nível baixo')."""
    if not texto:
        return texto
    partes = []
    for p in str(texto).split(" · "):
        if p == "flutuante":
            continue
        p = _TEXTOS_PERIF.get(p, p)
        if m := re.match(r"^lê (.+)$", p):
            p = f"reads {m.group(1)}"
        elif m := re.match(r"^pino a ([01])$", p):
            p = f"pin at {m.group(1)}"
        elif m := re.match(r"^envia (.+); recebe (.+)$", p):
            tx = "nothing" if m.group(1) == "nada" else m.group(1)
            rx = "nothing" if m.group(2) == "nada" else m.group(2)
            p = f"sends {tx}; receives {rx}"
        partes.append(_num_en(p))
    return " · ".join(partes)


def periferico(card: dict) -> dict:
    """Devolve uma cópia do cartão do periférico traduzida se o idioma for inglês."""
    if not _en() or not isinstance(card, dict):
        return card
    novo = {**card}
    if "texto" in novo and novo["texto"]:
        novo["texto"] = texto_periferico(novo["texto"])
    if "avaria" in novo and novo["avaria"]:
        novo["avaria"] = texto_mensagem(novo["avaria"])
    if isinstance(novo.get("detalhes"), dict) and isinstance(novo["detalhes"].get("desligada"), str) and novo["detalhes"]["desligada"]:
        novo["detalhes"] = {**novo["detalhes"], "desligada": texto_mensagem(novo["detalhes"]["desligada"])}
    return novo


def estado_app(estado: dict) -> dict:
    """Traduz avisos e cartões de periféricos no payload de `/estado`."""
    if not _en() or not isinstance(estado, dict):
        return estado
    novo = {**estado}
    if "avisos" in novo and isinstance(novo["avisos"], list):
        novo["avisos"] = [{**a, "mensagem": texto_mensagem(a.get("mensagem", ""))} for a in novo["avisos"]]
    if "perifericos" in novo and isinstance(novo["perifericos"], list):
        novo["perifericos"] = [periferico(p) for p in novo["perifericos"]]
    if "serie" in novo and isinstance(novo["serie"], list):
        novo["serie"] = [texto_mensagem(l) for l in novo["serie"]]
    return novo


_TIPOS_COMP = {
    "Pior": "Worse",
    "Resolvido": "Fixed",
    "Melhor": "Better",
    "Novo": "New",
    "Desapareceu": "Gone",
    "Mesmo estado, outro valor": "Same state, different value",
    "Cenários por correr": "Scenarios pending",
    "Continua por resolver": "Still unresolved",
}


def _comp_frase(s: str) -> str:
    if not s:
        return s
    t = s
    for pt, en in (
        ("não se testava", "was not tested"),
        ("não se testa", "not tested"),
        ("estava a ver", "needed review"),
        ("está a ver", "needs review"),
        ("falhava", "failed"),
        ("falha", "fails"),
        ("passava", "passed"),
        ("passa", "passes"),
        (" e já não aparece", " and is gone"),
        (", ainda não correu agora", ", not run yet"),
        (", agora ", ", now "),
        (", com a margem de ", ", margin from "),
        (" para ", " to "),
    ):
        t = t.replace(pt, en)
    return _num_en(t)


def _prova(p: dict) -> dict:
    if not isinstance(p, dict):
        return p
    return {
        **p,
        "titulo": _titulo(p.get("titulo", "")),
        "motivo": texto_mensagem(p.get("motivo", "")),
        "como": texto_mensagem(p.get("como", "")),
        "falta": texto_mensagem(p.get("falta", "")),
    }


def _comparacao(comp: dict) -> dict:
    novo = {**comp}
    if isinstance(novo.get("tipos"), dict):
        novo["tipos"] = {k: _TIPOS_COMP.get(v, v) for k, v in novo["tipos"].items()}
    if isinstance(novo.get("notas"), list):
        novo["notas"] = [texto_mensagem(n) for n in novo["notas"]]
    if isinstance(novo.get("diferencas"), list):
        difs = []
        for d in novo["diferencas"]:
            if not isinstance(d, dict):
                difs.append(d)
                continue
            antes_orig = d.get("antes")
            agora_orig = d.get("agora")
            nd = {**d}
            if nd.get("titulo"):
                prova_orig = antes_orig if antes_orig is not None and (agora_orig is None or d.get("tipo") in ("resolvido", "por_correr")) else agora_orig
                base_pt = prova_orig.get("titulo", "") if isinstance(prova_orig, dict) else ""
                if base_pt and nd["titulo"].startswith(base_pt + " "):
                    nd["titulo"] = f"{_titulo(base_pt)} {_lista_en(nd['titulo'][len(base_pt) + 1:])}"
                else:
                    nd["titulo"] = _titulo(nd["titulo"])
            if nd.get("frase"):
                nd["frase"] = _comp_frase(nd["frase"])
            if isinstance(nd.get("textos"), (list, tuple)):
                trad_textos = []
                for idx, x in enumerate(nd["textos"]):
                    lado = (antes_orig, agora_orig)[idx] if idx < 2 else None
                    lado_titulo = lado.get("titulo", "") if isinstance(lado, dict) else ""
                    if lado_titulo and isinstance(x, str) and x.startswith(lado_titulo + ": "):
                        trad_textos.append(f"{_titulo(lado_titulo)}: {texto_mensagem(x[len(lado_titulo) + 2:])}")
                    else:
                        trad_textos.append(texto_mensagem(x))
                nd["textos"] = trad_textos
            if isinstance(antes_orig, dict):
                nd["antes"] = _prova(antes_orig)
            if isinstance(agora_orig, dict):
                nd["agora"] = _prova(agora_orig)
            difs.append(nd)
        novo["diferencas"] = difs
    return novo


def resultado_testes(res: dict) -> dict:
    """Traduz a resposta de `POST /testar` quando o idioma é inglês."""
    if not _en() or not isinstance(res, dict) or "provas" not in res:
        return res
    novo = {**res}
    if "veredicto" in novo and novo["veredicto"]:
        novo["veredicto"] = _veredicto(novo["veredicto"])
    if "areas" in novo and isinstance(novo["areas"], dict):
        novo["areas"] = {k: _AREAS.get(k, v) for k, v in novo["areas"].items()}
    if "estados" in novo and isinstance(novo["estados"], dict):
        novo["estados"] = {k: _ESTADOS.get(k, v) for k, v in novo["estados"].items()}
    if "provas" in novo and isinstance(novo["provas"], list):
        novo["provas"] = [_prova(p) for p in novo["provas"]]
    if "notas" in novo and isinstance(novo["notas"], list):
        novo["notas"] = [texto_mensagem(n) for n in novo["notas"]]
    if isinstance(novo.get("comparacao"), dict):
        novo["comparacao"] = _comparacao(novo["comparacao"])
    if isinstance(novo.get("cenarios"), dict) and novo["cenarios"].get("erro"):
        novo["cenarios"] = {**novo["cenarios"], "erro": texto_erro(novo["cenarios"]["erro"])}
    return novo


_PAPEIS_FW = {
    "saída": "output",
    "entrada": "input",
    "interrupção": "interrupt",
    "analógica": "analog",
    "TX do CAN": "CAN TX",
    "RX do CAN": "CAN RX",
    "periférico": "peripheral",
    "TX da porta série": "Serial TX",
    "RX da porta série": "Serial RX",
}

_PROVA_FW = {
    "Alimentação do chip": "Chip power",
    "EN a 1, fora de reset": "EN high, out of reset",
    "Pinos de arranque": "Strapping pins",
    "Firmware": "Firmware",
}

_PROVA_VAL_FW = {
    "sem tensão": "no voltage",
    "ver os avisos": "see warnings",
    "no nível certo": "at the right level",
    "não está a correr": "not running",
}


def _fw_texto(s: str) -> str:
    if not s:
        return s
    if s in _PROVA_VAL_FW:
        return _PROVA_VAL_FW[s]
    exatas = {
        "Esta placa não tem MCU": "This board has no MCU",
        "Não há firmware: a simulação corre só o circuito.": "No firmware: simulation runs the circuit only.",
        "O firmware ainda não corre": "Firmware is not running yet",
        "Carrega em Simular placa para o arrancar.": "Click Simulate board to start it.",
        "Carrega em Simular placa para o compilar e arrancar.": "Click Simulate board to build and start it.",
        "A simulação parou": "Simulation stopped",
        "Carrega em Simular placa para arrancar outra vez.": "Click Simulate board to start it again.",
        "Os pinos dele põem-se à mão em Periféricos: 0, 1 ou solto.": "Its pins can be set manually in Peripherals: 0, 1, or floating.",
        "ainda não se escreve na porta série de um STM32": "writing to an STM32 serial port is not supported yet",
        "o firmware não está a correr": "firmware is not running",
    }
    if s in exatas:
        return exatas[s]
    if m := re.match(r"^O (.+) está sem firmware$", s):
        return f"{m.group(1)} has no firmware"
    if m := re.match(r"^O (.+) está parado$", s):
        return f"{m.group(1)} is stopped"
    if m := re.match(r"^O (.+) está a correr$", s):
        return f"{m.group(1)} is running"
    if m := re.match(r"^a correr há (\d+) s$", s):
        return f"running for {m.group(1)} s"
    if m := re.match(r"^([0-9,]+ V), mínimo ([0-9,]+ V)$", s):
        return f"{_num_en(m.group(1))}, min {_num_en(m.group(2))}"
    if m := re.match(r"^([0-9,]+ V), arranca acima de ([0-9,]+ V)$", s):
        return f"{_num_en(m.group(1))}, boots above {_num_en(m.group(2))}"
    if m := re.match(r"^(.+), (\d+) ficheiro\(s\) de código$", s):
        return f"{m.group(1)}, {m.group(2)} source file(s)"
    return s.replace("Para o correr, escolhe o .hex ou o .elf que compilaste.", "To run it, select the compiled .hex or .elf file.")


def estado_firmware(res: dict | None) -> dict | None:
    """Traduz o payload de `POST /firmware` quando o idioma é inglês."""
    if not _en() or not isinstance(res, dict):
        return res
    novo = {**res}
    for k in ("titulo", "motivo", "fonte", "serie"):
        if novo.get(k):
            novo[k] = _fw_texto(novo[k])
    if isinstance(novo.get("provas"), list):
        novo["provas"] = [
            {**p, "nome": _PROVA_FW.get(p.get("nome", ""), p.get("nome", "")), "valor": _fw_texto(p.get("valor", ""))}
            for p in novo["provas"]
        ]
    if isinstance(novo.get("pinos"), list):
        novo["pinos"] = [
            {
                **p,
                "codigo": [_PAPEIS_FW.get(c, c) for c in p.get("codigo", [])],
                "na_placa": [
                    {**x, "texto": texto_periferico(x.get("texto", ""))}
                    for x in p.get("na_placa", [])
                ],
            }
            for p in novo["pinos"]
        ]
    return novo


def texto_erro(msg: str) -> str:
    """Traduz mensagens de erro e notas curtas do servidor/instrumentos quando o idioma é inglês."""
    if not msg or not _en():
        return msg
    s = str(msg).strip()
    exatas = {
        "sem placa": "no board",
        "sem placa para medir": "no board to measure",
        "sem simulação": "no simulation",
        "sem o cobre da placa": "no PCB copper data",
        "nao encontrado": "not found",
        "externos tem de ser uma lista de periféricos": "externos must be a list of peripherals",
        "Falta dizer onde está a ponta.": "Specify where the probe is placed.",
        "A placa não tem massa (GND) para a ponta preta.": "The board has no ground (GND) for the black probe.",
        "Não conduz no sentido da ponta vermelha para a preta.": "Does not conduct from the red probe to the black probe.",
        "Queda de tensão com 1 mA, placa sem energia.": "Voltage drop at 1 mA, board unpowered.",
        "Sem solução DC da placa.": "No DC solution for the board.",
        "Sem placa para pôr a ponta.": "No board to probe.",
        "pedido inválido": "invalid request",
        "não há nenhum projeto aberto": "no project is open",
        "Escreve a altura em mm, só o número (ex.: 12,5).": "Enter the height in mm, number only (e.g. 12.5).",
        # sim.py (reiniciar / escrever_serie)
        "não há firmware a correr": "no firmware is running",
        "a simulação não está a correr": "simulation is not running",
        "ainda não se escreve na porta série de um STM32": "writing to an STM32 serial port is not supported yet",
        # assistente.py
        "sem assistente": "no assistant available",
        "pedido de fora da janela": "request from outside the window",
        "não encontrado": "not found",
        "não há nada à espera de autorização": "nothing is waiting for approval",
        "Não autorizado.": "Not authorized.",
        "Parado.": "Stopped.",
        # espaco.py
        "escolhe a pasta do projeto KiCad": "select the KiCad project folder",
        "o espaço de trabalho não pode ficar dentro da pasta do KiCad nem da do firmware": "workspace cannot be inside the KiCad or firmware folder",
        "importação cancelada": "import cancelled",
        "não é um objeto JSON": "not a JSON object",
        # janela.py
        "só se escolhe um firmware já compilado para um STM32 que o NeoSim corra": "precompiled firmware can only be selected for a supported STM32",
        "a placa não tem um MCU que o NeoSim simule (ESP32, ESP32-S3 ou STM32) nem um circuito com entradas e saídas": "the board has neither a supported MCU (ESP32, ESP32-S3, or STM32) nor a circuit with inputs and outputs",
        # projeto_sim.py
        "número inválido": "invalid number",
        'placa tem de ser uma tabela: [placa] com esquematico = "..."': 'placa must be a table: [placa] with esquematico = "..."',
        'firmware tem de ser uma tabela: [firmware] com pasta = "..."': 'firmware must be a table: [firmware] with pasta = "..."',
        # modelos3d.py / criar_modelos3d.py
        "falta pelo menos uma medida": "at least one dimension is required",
        "cada [[modelo]] tem de ser uma tabela": "each [[modelo]] must be a table",
        "cada [[modelo]] tem um (e só um) de footprint, mpn ou ref": "each [[modelo]] must specify exactly one of footprint, mpn, or ref",
        "indica um (e só um) de footprint, mpn ou ref": "specify exactly one of footprint, mpn, or ref",
        "num cilindro, largura_mm e comprimento_mm são o diâmetro: têm de ser iguais": "for a cylinder, largura_mm and comprimento_mm are the diameter and must be equal",
        "num cilindro, a largura e o comprimento são o diâmetro: têm de ser iguais": "for a cylinder, width and length are the diameter and must be equal",
        "uma associação a uma referência só vale num projeto: guarda-a na biblioteca do projeto": "associating by reference is only valid inside a project: save it in the project library",
        "largura_mm e comprimento_mm só servem com forma (um modelo criado pelo pcbsim)": "largura_mm and comprimento_mm are only used with forma (a generated model)",
        "o arquivo descarregado não tem qemu-system-xtensa": "downloaded archive does not contain qemu-system-xtensa",
        "a compilação terminou, mas não encontrei o qemu-system-xtensa": "build finished, but qemu-system-xtensa was not found",
        'a análise é uma linha só, ex.: "tran 1u 1m"': 'analysis must be a single line, e.g. "tran 1u 1m"',
        # firmware.py / qemu.py / kicad.py / kicad_pcb.py / spice.py / cosim.py
        "PlatformIO não encontrado. Instala com `pip install platformio` ou define PCBSIM_PIO com o caminho do executável `pio`.": "PlatformIO not found. Install with `pip install platformio` or set PCBSIM_PIO to the `pio` executable path.",
        "platformio.ini sem nenhuma secção [env:...]": "platformio.ini has no [env:...] section",
        "o PlatformIO não devolveu JSON": "PlatformIO did not return JSON",
        "QEMU da Espressif não encontrado. Corre `pcbsim instalar-qemu`.": "Espressif QEMU not found. Run `pcbsim instalar-qemu`.",
        "o QEMU não abriu a porta série a tempo": "QEMU did not open the serial port in time",
        "o QMP fechou a ligação": "QMP closed the connection",
        "o QMP não respondeu a tempo": "QMP did not respond in time",
        "kicad-cli não encontrado; instala o KiCad 7 ou superior": "kicad-cli not found; install KiCad 7 or newer",
        "não parece uma netlist KiCad (falta '(export')": "does not look like a KiCad netlist (missing '(export')",
        "não parece uma placa KiCad (falta '(kicad_pcb')": "does not look like a KiCad PCB (missing '(kicad_pcb')",
        "o ngspice está ocupado com o osciloscópio analógico da simulação; tenta depois de o fechar": "ngspice is busy with the analog oscilloscope; try again after closing it",
        "o ngspice já está numa co-simulação": "ngspice is already running a co-simulation",
        "o ngspice não calculou o ponto de funcionamento a tempo": "ngspice did not compute the operating point in time",
    }
    if s in exatas:
        return exatas[s]
    # assistente.py
    if m := re.match(r"^a mensagem é grande demais \(máximo (\d+) caracteres\)$", s):
        return f"message is too long (max {m.group(1)} characters)"
    if m := re.match(r"^Isto não se pode gravar aqui, nem com autorização: (.+)$", s):
        return f"Cannot save here, even with permission: {m.group(1)}"
    # espaco.py
    if m := re.match(r"^não há nenhum projeto (.+) na lista$", s):
        return f"project {m.group(1)} is not in the list"
    if m := re.match(r"^(.+) não é um índice do pcbsim$", s):
        return f"{m.group(1)} is not a pcbsim index"
    if m := re.match(r"^(.+) não é um ficheiro (.+)$", s):
        return f"{m.group(1)} is not a {m.group(2)} file"
    if m := re.match(r"^(.+): escolhe a pasta do projeto KiCad, o \.kicad_pro ou o \.kicad_sch$", s):
        return f"{m.group(1)}: select the KiCad project folder, .kicad_pro, or .kicad_sch"
    if m := re.match(r"^não encontrei (.+) ao lado de (.+)$", s):
        return f"could not find {m.group(1)} next to {m.group(2)}"
    if m := re.match(r"^(.+) não tem platformio\.ini nem é um sketch do Arduino \(pasta (.+) com (.+)\)$", s):
        return f"{m.group(1)} has no platformio.ini and is not an Arduino sketch (folder {m.group(2)} with {m.group(3)})"
    if m := re.match(r"^não consegui ler o projeto KiCad: (.+)$", s):
        return f"could not read KiCad project: {texto_erro(m.group(1))}"
    # janela.py
    if re.match(r"^falta o Renode, que corre o firmware dos STM32: (.+)$", s):
        return "Renode (required for STM32 firmware) is missing: download renode-<version>.osx-arm64-portable.dmg from https://github.com/renode/renode/releases and install it."
    if re.match(r"^falta o QEMU da Espressif: (.+)$", s):
        return "Espressif QEMU is missing: run `pcbsim instalar-qemu --compilar` in Terminal."
    # projeto_sim.py / isolamento.py / tvs.py
    if m := re.match(r"^o ficheiro é da versão (.+); este pcbsim só lê até à (.+)$", s):
        return f"file is version {m.group(1)}; this pcbsim supports up to version {m.group(2)}"
    if m := re.match(r"^(.+): o ficheiro não é TOML válido \((.+)\)$", s):
        return f"{m.group(1)}: file is not valid TOML ({m.group(2)})"
    if m := re.match(r"^(.+): o ficheiro tem de estar em UTF-8 \((.+)\)$", s):
        return f"{m.group(1)}: file must be UTF-8 encoded ({m.group(2)})"
    if m := re.match(r'^\[placa\] ligacoes tem de ser "cobre" ou "esquema", não (.+)$', s):
        return f'[placa] ligacoes must be "cobre" or "esquema", not {m.group(1)}'
    if m := re.match(r"^(.+) tem de ser uma lista de tabelas: escreve (.+) \(com dois parênteses retos\)$", s):
        return f"{m.group(1)} must be a list of tables: write {m.group(2)} (with double square brackets)"
    if m := re.match(r"^o \[\[externo\]\] n\.º (\d+) não tem id$", s):
        return f"[[externo]] #{m.group(1)} is missing an id"
    if m := re.match(r"^há dois \[\[externo\]\] com o id (.+)$", s):
        return f"duplicate [[externo]] id {m.group(1)}"
    if m := re.match(r"^(.+): o GPIO(\d+) não existe no (.+) \(vai de 0 a (\d+)\); tira o gpio para usar o do conector$", s):
        return f"{m.group(1)}: GPIO{m.group(2)} does not exist on {m.group(3)} (valid range 0–{m.group(4)}); remove gpio to use the connector pin"
    if m := re.match(r"^(.+): (\S+) tem de ser um número(.*)$", s):
        return f"{m.group(1)}: {m.group(2)} must be a number{m.group(3).replace('ex.:', 'e.g.')}"
    if m := re.match(r"^\[(\S+)\] (\S+) tem de ser texto entre aspas, não (.+)$", s):
        return f"[{m.group(1)}] {m.group(2)} must be a quoted string, not {m.group(3)}"
    if m := re.match(r"^\[isolamento\] acima de (.+) as regras não dão distâncias: escreve (.+)$", s):
        return f"[isolamento] above {m.group(1)} rules do not specify distances: set {m.group(2)}"
    if m := re.match(r"^\[isolamento\] (\S+) tem de ser um número maior do que 0$", s):
        return f"[isolamento] {m.group(1)} must be a number greater than 0"
    if m := re.match(r"^\[isolamento\] não tem o campo (.+) \((.+)\)$", s):
        return f"[isolamento] unknown field {m.group(1)} (allowed: {m.group(2).removeprefix('tem ')})"
    if m := re.match(r"^\[tvs\] não tem o campo (.+) \(só tem i_pico_a\)$", s):
        return f"[tvs] unknown field {m.group(1)} (only i_pico_a is supported)"
    if m := re.match(r"^\[tvs\] i_pico_a tem de ser um número maior do que 0 \(A\), ou um por TVS: (.+)$", s):
        return f"[tvs] i_pico_a must be a number > 0 (A), or per TVS: {m.group(1)}"
    # modelos3d.py / criar_modelos3d.py
    if m := re.match(r"^(.+) não é um modelo STEP \(ISO-10303-21\) nem VRML$", s):
        return f"{m.group(1)} is not a STEP (ISO-10303-21) or VRML model"
    if m := re.match(r"^(.+) é um \.zip: tira de lá o \.step e importa esse$", s):
        return f"{m.group(1)} is a .zip archive: extract the .step file and import it"
    if m := re.match(r"^(.+) deu uma página HTML, não um modelo \(o site pede sessão iniciada\?\)$", s):
        return f"{m.group(1)} returned an HTML page instead of a 3D model (does the site require login?)"
    if m := re.match(r"^(.+) tem de ser um número em mm \(deu (.+)\)$", s):
        return f"{m.group(1)} must be a number in mm (got {m.group(2)})"
    if m := re.match(r"^(.+) tem de ser maior do que 0 e no máximo (.+) \(deu (.+)\)$", s):
        return f"{m.group(1)} must be greater than 0 and at most {m.group(2)} (got {m.group(3)})"
    if m := re.match(r"^(.+): só modelos STEP \(\.step, \.stp\) ou VRML \(\.wrl\)$", s):
        return f"{m.group(1)}: only STEP (.step, .stp) or VRML (.wrl) models are supported"
    if m := re.match(r"^(.+) não é uma peça montada: não tem modelo 3D$", s):
        return f"{m.group(1)} is not a populated part: it has no 3D model"
    if m := re.match(r"^(.+) já tem um modelo 3D \((.+)\): só se confirma a altura$", s):
        return f"{m.group(1)} already has a 3D model ({m.group(2)}): only height can be confirmed"
    if re.match(r"^os modelos criados ficam ao lado do \.pcb_sim, e este projeto ainda não o tem(.*)$", s):
        return "generated models are stored next to .pcb_sim, which this project does not have yet (save the project in the window first)"
    if m := re.match(r"^não consigo ler (.+) \((.+)\); corrige-o primeiro$", s):
        return f"cannot read {m.group(1)} ({m.group(2)}); fix it first"
    if m := re.match(r"^valor não suportado em TOML: (.+)$", s):
        return f"unsupported TOML value type: {m.group(1)}"
    if m := re.match(r"^(.+): predefinicao tem de ser o id de uma ficha de periférico \(texto\)$", s):
        return f"{m.group(1)}: predefinicao must be a peripheral entry id (string)"
    if m := re.match(r"^forma = (.+): só conheço (.+)$", s):
        return f"forma = {m.group(1)}: supported shapes are {m.group(2)}"
    if m := re.match(r"^ref = (.+): as referências só valem na biblioteca do projeto$", s):
        return f"ref = {m.group(1)}: references are only valid in the project library"
    if m := re.match(r"^(.+): não conheço (.+) \(campos: (.+)\)$", s):
        return f"{m.group(1)}: unknown field {m.group(2)} (fields: {m.group(3)})"
    if m := re.match(r"^(.+): falta o ficheiro$", s):
        return f"{m.group(1)}: missing file"
    if m := re.match(r"^(.+): o ficheiro tem de estar na pasta do (.+)$", s):
        return f"{m.group(1)}: file must be inside the {m.group(2)} folder"
    if m := re.match(r"^(.+) não existe em (.+)$", s):
        return f"{m.group(1)} does not exist in {m.group(2)}"
    if m := re.match(r"^(.+) não é um endereço http\(s\) nem um ficheiro que exista$", s):
        return f"{m.group(1)} is neither an http(s) URL nor an existing file"
    if m := re.match(r"^a escala tem de ser maior do que 0 \(deu (.+)\); 1 é o tamanho do ficheiro$", s):
        return f"scale must be greater than 0 (got {m.group(1)}); 1 is the file size"
    if m := re.match(r"^(.+) é uma lista com nomes de medidas \((.+)\)$", s):
        return f"{m.group(1)} must be a list of dimension names ({m.group(2)})"
    if m := re.match(r"^um modelo com forma precisa de (.+)$", s):
        return f"a model with forma requires {m.group(1)}"
    if m := re.match(r"^(.+): as entradas são \[\[modelo\]\] \(com dois parênteses retos\); corrige-o primeiro$", s):
        return f"{m.group(1)}: entries must be [[modelo]] (with double square brackets); fix it first"
    if m := re.match(r"^já há um modelo para (.+) em (.+)$", s):
        return f"a model already exists for {m.group(1)} in {m.group(2)}"
    if m := re.match(r"^não conheço a medida (.+) \(são (.+)\)$", s):
        return f"unknown dimension {m.group(1)} (valid: {m.group(2)})"
    if m := re.match(r"^o \.pcb_sim está dentro de (.+), a pasta do KiCad ou do firmware, onde o pcbsim não escreve: (.+)$", s):
        return f".pcb_sim is inside {m.group(1)} (KiCad or firmware folder), where pcbsim does not write: create the project in the workspace instead"
    if m := re.match(r"^não consegui ler os metadados do PlatformIO: (.+)$", s):
        return f"could not read PlatformIO metadata: {m.group(1)}"
    if m := re.match(r"^não consigo ler o platformio\.ini de (.+): (.+)$", s):
        return f"cannot read platformio.ini in {m.group(1)}: {m.group(2)}"
    if m := re.match(r"^sistema não suportado: (.+)$", s):
        return f"unsupported operating system: {m.group(1)}"
    if m := re.match(r"^falta o (.+) para compilar o QEMU(.*)$", s):
        return f"missing {m.group(1)} required to build QEMU{m.group(2)}"
    if m := re.match(r"^não consegui carregar a libngspice em (.+): (.+)$", s):
        return f"could not load libngspice from {m.group(1)}: {m.group(2)}"
    if m := re.match(r"^não consegui pôr (\d+) mudanças na fonte (.+)$", s):
        return f"could not apply {m.group(1)} changes to source {m.group(2)}"
    if m := re.match(r"^firmware do Cortex-M4: (.+)$", s):
        return f"Cortex-M4 firmware: {texto_erro(m.group(1))}"
    # firmware.py / qemu.py / renode.py / kicad.py / spice.py
    if re.match(r"^arduino-cli não encontrado\. (.+)$", s):
        return "arduino-cli not found. Install with `brew install arduino-cli` and the esp32 core (`arduino-cli core install esp32:esp32`), or set PCBSIM_ARDUINO_CLI."
    if re.match(r"^não encontrei a libngspice \((.+)\)$", s):
        return "libngspice not found (on Mac: brew install libngspice; or set PCBSIM_NGSPICE=<path>)"
    if m := re.match(r"^o QEMU não arranca: (.+)$", s):
        return f"QEMU failed to start: {m.group(1)}"
    if m := re.match(r"^o QEMU terminou ao arrancar: (.+)$", s):
        return f"QEMU exited on startup: {m.group(1)}"
    if m := re.match(r"^não consegui falar com o QEMU \(QMP\): (.+)$", s):
        return f"could not talk to QEMU (QMP): {m.group(1)}"
    if m := re.match(r"^o pcbsim ainda não simula a família (.+)$", s):
        return f"pcbsim does not simulate the {m.group(1)} family yet"
    if re.match(r"^Renode não encontrado\. (.+)$", s):
        return "Renode not found. On Mac: download renode-<version>.osx-arm64-portable.dmg from https://github.com/renode/renode/releases and install it."
    if m := re.match(r"^(.+) não é firmware de um STM32: não começa por uma tabela de vetores na flash \(0x08000000\)$", s):
        return f"{m.group(1)} is not STM32 firmware: does not start with a vector table in flash (0x08000000)"
    if m := re.match(r"^(.+) está cortado: falta a linha de fim$", s):
        return f"{m.group(1)} is truncated: missing EOF record"
    if m := re.match(r"^(.+) não tem dados$", s):
        return f"{m.group(1)} contains no data"
    if m := re.match(r"^(.+) está estragado: a linha (\d+) não é Intel HEX válido$", s):
        return f"{m.group(1)} is corrupted: line {m.group(2)} is not valid Intel HEX"
    if m := re.match(r"^(.+) não tem platformio\.ini$", s):
        return f"{m.group(1)} has no platformio.ini"
    if m := re.match(r"^falta o ficheiro (.+) depois da compilação$", s):
        return f"missing output file {m.group(1)} after build"
    if m := re.match(r"^(.+) não cabe na flash de (.+)$", s):
        return f"{m.group(1)} does not fit in {m.group(2)} flash"
    if m := re.match(r"^ficheiro não encontrado: (.+)$", s):
        return f"file not found: {m.group(1)}"
    if m := re.match(r"^formato não suportado: (.+) \(esperado (.+)\)$", s):
        return f"unsupported format: {m.group(1)} (expected {m.group(2).replace(' ou ', ' or ')})"
    if m := re.match(r"^(.+): não parece um esquemático KiCad 6\+ \(falta '\(kicad_sch'\)$", s):
        return f"{m.group(1)}: does not look like a KiCad 6+ schematic (missing '(kicad_sch')"
    if m := re.match(r"^falta o ficheiro da folha «(.+)» do esquemático: (.+)$", s):
        return f"missing schematic sheet file “{m.group(1)}”: {m.group(2)}"
    if m := re.match(r"^a folha «(.+)» \((.+)\) está dentro dela própria$", s):
        return f"schematic sheet “{m.group(1)}” ({m.group(2)}) references itself"
    if m := re.match(r"^não há (.+) na placa$", s):
        return f"there is no {m.group(1)} on the board"
    if m := re.match(r"^o (.+) não tem footprint: guarda primeiro o projeto \(\.pcb_sim\) para associar o modelo à referência$", s):
        return f"{m.group(1)} has no footprint: save the project (.pcb_sim) first to associate the model with the reference"
    if m := re.match(r"^Não deu para abrir o projeto: (.+)$", s):
        return f"Could not open project: {texto_erro(m.group(1))}"
    if m := re.match(r"^mudou no disco, mas não deu para ler: (.+)$", s):
        return f"changed on disk, but could not be read: {texto_erro(m.group(1))}"
    if m := re.match(r"^(.+) já não existe \(foi movido ou apagado\?\)$", s):
        return f"{m.group(1)} no longer exists (was it moved or deleted?)"
    if m := re.match(r"^(\S+) parado: (.+)$", s):
        razao = m.group(2)
        if razao == "o botão de reset está premido (EN à massa).":
            razao = "reset button is pressed (EN pulled to ground)."
        elif razao == "sem tensão na alimentação.":
            razao = "no supply voltage."
        elif rm := re.match(r"^o EN \(([^)]+)\) está a ([0-9,]+ V) e só arranca acima de ([0-9,]+ V)\.$", razao):
            razao = f"EN ({rm.group(1)}) is at {_num_en(rm.group(2))} and only boots above {_num_en(rm.group(3))}."
        else:
            razao = texto_mensagem(razao)
        return f"{m.group(1)} stopped: {razao}"
    if m := re.match(r"^O (.+) não tem o pino (.+) no esquemático \(um pad só de fixação não se mede\)\.$", s):
        return f"{m.group(1)} has no pin {m.group(2)} in the schematic (mounting pads cannot be measured)."
    if m := re.match(r"^O pino (.+) não está ligado a nada no cobre\.$", s):
        return f"Pin {m.group(1)} is not connected to any copper."
    if m := re.match(r"^Não encontro «(.+)» na placa \(usa REF\.pino, ex\.: R1\.1, ou o nome de uma net\)\.$", s):
        return f"Cannot find “{m.group(1)}” on the board (use REF.pin, e.g. R1.1, or a net name)."
    if m := re.match(r"^A net (.+) está flutuante \(não liga a nenhuma alimentação nem a um pino com nível\)\.$", s):
        return f"Net {m.group(1)} is floating (not connected to any supply or driven pin)."
    if m := re.match(r"^Não há nenhuma peça (.+) na placa\.$", s):
        return f"There is no part {m.group(1)} on the board."
    if m := re.match(r"^O (.+) não entra na simulação elétrica \(sem ficha ou sem modelo de corrente\)\.$", s):
        return f"{m.group(1)} is excluded from electrical simulation (no entry or current model)."
    if m := re.match(r"^Modo desconhecido: (.+) \(usa (.+)\)\.$", s):
        return f"Unknown mode: {m.group(1)} (use {m.group(2)})."
    if m := re.match(r"^(.+) é a massa \(a referência do osciloscópio\)\.$", s):
        return f"{m.group(1)} is ground (oscilloscope reference)."
    if m := re.match(r"^Na net (.+) não há nenhum GPIO e o osciloscópio analógico não está disponível(.*)$", s):
        return f"Net {m.group(1)} has no GPIO and the analog oscilloscope is not available{m.group(2)}"
    # Genérico de existência (depois dos mais específicos)
    if m := re.match(r"^(.+) não existe$", s):
        return f"{m.group(1)} does not exist"
    return texto_mensagem(s)


def medida(m: dict) -> dict:
    """Traduz a nota devolvida por `/medir` quando o idioma é inglês."""
    if not _en() or not isinstance(m, dict):
        return m
    if m.get("nota"):
        return {**m, "nota": texto_erro(m["nota"])}
    return m


def _energia_nome(s: str) -> str:
    if not s:
        return s
    if s == "Outros consumos":
        return "Other loads"
    if m := re.match(r"^Outras (\d+) peças$", s):
        return f"{m.group(1)} other parts"
    if m := re.match(r"^(.+), (.+) e mais (\d+)$", s):
        return f"{m.group(1)}, {m.group(2)} and {m.group(3)} more"
    if m := re.match(r"^(\S+) e (\S+)$", s):
        return f"{m.group(1)} and {m.group(2)}"
    return s


def _energia_aviso(s: str) -> str:
    if m := re.match(r"^([^:]+): o circuito pede (\d+ mA) e a fonte só dá (\d+ mA)\.$", s):
        return f"{m.group(1)}: the circuit draws {m.group(2)} and the supply only provides {m.group(3)}."
    if m := re.match(r"^([^:]+): (\d+ mA) na saída, acima do máximo do regulador \((\d+ mA)\)\.$", s):
        return f"{m.group(1)}: {m.group(2)} output, above regulator maximum ({m.group(3)})."
    if m := re.match(r"^([^:]+): só tem ([0-9,]+ V) na entrada; a saída cai para ([0-9,]+ V)(.*)$", s):
        resto = _num_en(m.group(4)).replace("precisa de ", "needs ")
        return f"{m.group(1)}: only {_num_en(m.group(2))} at input; output drops to {_num_en(m.group(3))}{resto}"
    if m := re.match(r"^(.+) com ([0-9,]+ V), abaixo do mínimo \(([0-9,]+ V)\): o chip reinicia \(brownout\)\.(.*)$", s):
        return f"{m.group(1)} at {_num_en(m.group(2))}, below minimum ({_num_en(m.group(3))}): chip resets (brownout).{m.group(4)}"
    return texto_mensagem(s)


def energia(res: dict | None) -> dict | None:
    """Traduz os nós e avisos devolvidos por `/energia` quando o idioma é inglês."""
    if not _en() or not isinstance(res, dict):
        return res
    novo = {**res}
    if isinstance(novo.get("avisos"), list):
        novo["avisos"] = [_energia_aviso(a) for a in novo["avisos"]]
    if isinstance(novo.get("nos"), list):
        novo["nos"] = [
            {**n, "nome": _energia_nome(n.get("nome", ""))} if isinstance(n, dict) else n
            for n in novo["nos"]
        ]
    return novo


def _osc_motivo(s: str) -> str:
    if not s:
        return s
    exatas = {
        "precisa do relógio por passos (não funciona com --tempo-real)": "requires stepped clock (does not work with --tempo-real)",
        "sem placa": "no board",
        "é a massa do MCU, a referência do osciloscópio": "is MCU ground (oscilloscope reference)",
        "não liga a nenhuma peça com modelo SPICE": "not connected to any part with a SPICE model",
    }
    if s in exatas:
        return exatas[s]
    if s.startswith("só liga a peças sem modelo SPICE: "):
        return "only connected to parts without a SPICE model: " + s.removeprefix("só liga a peças sem modelo SPICE: ")
    return texto_erro(s)


def osciloscopio(res: dict) -> dict:
    """Traduz mensagens de estado e canais sem sinal devolvidas por `/osciloscopio`."""
    if not _en() or not isinstance(res, dict):
        return res
    novo = {**res}
    if isinstance(novo.get("canais"), list):
        novo["canais"] = [
            {**c, "fora": _osc_motivo(c["fora"])} if isinstance(c, dict) and c.get("fora") else c
            for c in novo["canais"]
        ]
    if isinstance(novo.get("analogico"), dict):
        an = {**novo["analogico"]}
        if an.get("motivo"):
            an["motivo"] = _osc_motivo(an["motivo"])
        if an.get("erro"):
            an["erro"] = texto_erro(an["erro"])
        if isinstance(an.get("fora"), dict):
            an["fora"] = {k: _osc_motivo(v) for k, v in an["fora"].items()}
        novo["analogico"] = an
    return novo


def assistente(res: dict) -> dict:
    """Traduz erros e notas do assistente (sem mexer nas mensagens da conversa) quando o idioma é inglês."""
    if not _en() or not isinstance(res, dict):
        return res
    novo = {**res}
    if novo.get("erro"):
        novo["erro"] = texto_erro(novo["erro"])
    if isinstance(novo.get("mensagens"), list):
        novo["mensagens"] = [
            {**m, "texto": texto_erro(m.get("texto", ""))}
            if isinstance(m, dict) and m.get("papel") in ("nota", "erro") and isinstance(m.get("texto"), str)
            else m
            for m in novo["mensagens"]
        ]
    return novo


def evento(tipo: str, dados: dict) -> dict:
    """Traduz eventos SSE enviados para a janela quando o idioma é inglês."""
    if not _en() or not isinstance(dados, dict):
        return dados
    if tipo == "periferico":
        return periferico(dados)
    if tipo == "serie" and "linha" in dados:
        return {**dados, "linha": texto_mensagem(str(dados["linha"]))}
    if tipo == "sistema":
        novo = {**dados}
        if novo.get("estado") == "a placa mudou no disco":
            novo["estado"] = "board changed on disk"
        if isinstance(novo.get("motivo"), str):
            if m := re.match(r"^(.+)\. Esta simulação corre com a versão anterior: Reiniciar usa a nova\.$", novo["motivo"]):
                novo["motivo"] = f"{m.group(1)}. This simulation is running the previous version: Restart uses the new one."
        return novo
    if tipo == "placa" and novo_erro(dados):
        return {**dados, "erro": texto_erro(dados["erro"])}
    return dados


def novo_erro(dados: dict) -> bool:
    return bool(isinstance(dados.get("erro"), str) and dados["erro"])
