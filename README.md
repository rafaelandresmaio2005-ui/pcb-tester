# pcb-tester

[![testes](https://github.com/rafaelandresmaio2005-ui/pcb-tester/actions/workflows/testes.yml/badge.svg)](https://github.com/rafaelandresmaio2005-ui/pcb-tester/actions/workflows/testes.yml)
[![Licença: AGPL-3.0](https://img.shields.io/badge/licen%C3%A7a-AGPL--3.0-blue.svg)](LICENSE)
[![Plataforma: macOS Apple Silicon](https://img.shields.io/badge/plataforma-macOS%20Apple%20Silicon-lightgrey.svg)](docs/app-mac.md)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**Português** | [English](README.en.md)

A app chama-se **NeoSim**; o comando e o pacote Python chamam-se `pcbsim`.

> **Atualmente só macOS (Apple Silicon).** Os testes que não precisam do QEMU
> também correm em Linux (é onde corre o CI), mas a app e o QEMU com o patch só
> estão preparados para o Mac. Suporte a Linux está no [ROADMAP](ROADMAP.md).

**In English.** pcb-tester (`pcbsim`) is a PCB simulator that runs the *real*
ESP32 / ESP32-S3 firmware of a board on Espressif's QEMU, before you order it. It
imports a KiCad project, builds the firmware with PlatformIO, and shows the
physical board in 3D in a native window, with off-board peripherals in a side
panel. Connectivity comes from the copper of the PCB (not the schematic) and each
part has a DC electrical model, so a missing trace or a wrong resistor makes the
simulated board fail. An AI assistant can set up the simulation through an MCP
server, but the simulation itself never calls the AI. The complete README is
also available in [English](README.en.md); command names and UI labels remain in
Portuguese where that matches the application.

![A placa de 4 relés no separador Simular, com o multímetro](docs/imagens/simular-multimetro.png)

Simulador de PCBs com o firmware real do MCU, para verificar uma placa antes de a
encomendar. Importa o projeto KiCad, compila o projeto do microcontrolador, corre-o
no QEMU da Espressif e mostra a placa física em 3D numa janela própria, com os
periféricos externos num painel. As ligações vêm do cobre da PCB e cada componente
tem um modelo elétrico DC: uma pista em falta ou um valor errado fazem a placa
falhar. A IA só prepara o ambiente (via MCP); a simulação corre sem IA.

O que vem a seguir está no [ROADMAP](ROADMAP.md). Para contribuir, ver
[CONTRIBUTING.md](CONTRIBUTING.md).

## Estado

Em desenvolvimento, só macOS (Apple Silicon). Simula placas com **ESP32** e
**ESP32-S3** e já corre o firmware real da placa de pré-carga ELP Precharge
(EV02). A IA só prepara o `.pcb_sim` pelo servidor MCP; a simulação corre sem ela.

| No firmware | ESP32 | ESP32-S3 |
| --- | --- | --- |
| Saídas GPIO | sim | sim |
| Entradas GPIO (botões, interruptores, reset) | sim¹ | sim¹ |
| Interrupções de GPIO (`attachInterrupt`) | sim¹ | sim¹ |
| PWM (LEDC: `ledcWrite`, `analogWrite`) | sim¹ | sim¹ |
| ADC (`analogRead`, modo RTC) | sim¹ | sim¹, com a calibração do eFuse |
| I2C: ecrã SSD1306 e sensor SHT3x | sim¹ | sim¹ (I2C0) |
| I2C: monitor de corrente INA226 na placa | sim¹ (I2C0) | sim¹ (I2C0) |
| SPI: ADC isolado AMC131M03 no GP-SPI2 | não | sim¹ |
| CAN (TWAI) com um nó do pcbsim | não | sim¹ |
| `Serial` pelo USB-Serial-JTAG (USB CDC on boot) | não se aplica | sim¹ |
| Wi-Fi, Bluetooth | não | não |

¹ Precisa do QEMU com o patch do pcbsim (`pcbsim instalar-qemu --compilar`).

## A app

O **NeoSim.app** abre-se com duplo clique e não precisa de venv; o Terminal só faz
falta [na primeira vez](#abrir-a-app-na-primeira-vez) (o `.dmg` está nas [Releases](https://github.com/rafaelandresmaio2005-ui/pcb-tester/releases); construção e instalação em [docs/app-mac.md](docs/app-mac.md)).
É uma janela só, com três separadores, como no OrcaSlicer:

![A vista 3D da placa com os modelos do KiCad e o painel dos periféricos](docs/imagens/vista-3d.png)


- **Início**: a lista dos projetos do espaço de trabalho, com uma miniatura e o resumo
  de cada placa (MCU, componentes, erros e avisos da verificação);
  - **importar do KiCad**: escolhe-se a pasta do projeto KiCad e, se estiver noutro
    sítio, a do firmware. O `.pcb_sim` e os builds ficam em
    `~/Documents/pcbsim-placas/<id>/`; o pcbsim **nunca escreve** na pasta do KiCad
    nem na do firmware (o PlatformIO também compila lá, em `.pcbsim/pio`);
  - **abrir ficheiro**: acrescenta um `.pcb_sim` que já exista, sem o copiar;
- **Preparar**: o projeto escolhido abre aqui. Mostra a PCB em 3D, a verificação do
  cobre e os periféricos, sem compilar nem arrancar o QEMU. Editam-se os periféricos
  externos, importam-se modelos 3D e escolhe-se o estado das entradas no arranque
  (interruptores, potenciómetros, carga da bateria, sensores...);
- **Simular**: compila o firmware (a saída aparece no Monitor série) e corre-o no
  QEMU, com as entradas como ficaram no Preparar. Voltar ao **Preparar** para a
  simulação.

Ir ao Início não fecha o projeto: os separadores Preparar e Simular voltam a ele.
Abrir outro projeto fecha o anterior. Uma pasta do KiCad arrastada para o ícone da
app é importada primeiro, e um `.pcb_sim` abre-se no Preparar com duplo clique.
Pormenores em [docs/app-projetos.md](docs/app-projetos.md).

Na linha de comandos, o mesmo:

```sh
pcbsim inicio                                     # a janela, no Início
pcbsim simular PROJETO --preparar                 # a janela, no Preparar do projeto
pcbsim projetos                                   # lista no terminal
pcbsim projetos --importar-kicad PASTA [--firmware PASTA_FW] [--nome NOME]
pcbsim projetos --importar FICHEIRO.pcb_sim
pcbsim projetos --remover ID                      # só tira da lista, não apaga ficheiros
```

### Abrir a app na primeira vez

A app só tem assinatura ad hoc, sem conta de programador da Apple, por isso o macOS
não a consegue verificar e bloqueia-a quando vem da Internet. Antes de a abrires:

1. Abre o `.dmg` e arrasta o NeoSim para a pasta Aplicações. **Não o abras ainda.**
2. No Terminal, tira a marca de quarentena, que o macOS põe no que se descarrega:

   ```sh
   xattr -dr com.apple.quarantine /Applications/NeoSim.app
   ```

3. Abre o NeoSim com duplo clique. Daí em diante abre-se como qualquer outra app;
   ao instalar uma versão nova, repete o passo 2.

Este comando dispensa a verificação do macOS só para esta app: usa-o apenas com o
`.dmg` das Releases deste repositório.

Se já a abriste antes do passo 2 e ficou a saltar na Dock sem abrir janela, o passo 2
já não chega: segue [estes passos](docs/app-mac.md#descarregar-do-github).

## Arquitetura

| Peça | Onde está | Como funciona |
| --- | --- | --- |
| Importação KiCad | `src/pcbsim/kicad.py`, `sexpr.py` | Usa o `kicad-cli` se o KiCad estiver instalado; senão, um leitor próprio do `.kicad_sch` (uma ou mais folhas) calcula as nets a partir de fios, etiquetas e símbolos de alimentação |
| Modelo interno | `src/pcbsim/netlist.py` | Componentes, pinos e nets; todos os formatos convertem para isto |
| Placa física | `src/pcbsim/kicad_pcb.py` | Lê o `.kicad_pcb`: contorno, furos, componentes, pads, pistas, vias, zonas e serigrafia |
| Ligações do cobre | `src/pcbsim/cobre.py` | Calcula as ligações reais a partir do cobre (pads, pistas, vias, zonas preenchidas, desenhos em cobre), camada a camada, sem confiar nas nets do ficheiro. Compara com o esquemático (pistas em falta, curtos, peças ou pinos em falta, pinos que deviam estar soltos) e gera a netlist "como fabricada", que é a que a simulação usa |
| Análise da placa | `src/pcbsim/board.py` | Encontra o MCU (família em `board.FAMILIAS`), mapeia pinos para GPIO, encontra LEDs (diretos, com resistência, via optoacoplador ou transístor), relés, drivers low-side e os periféricos ligados aos conectores, e gera avisos (GPIO só-entrada, pinos de strapping) |
| Peças e modelo elétrico | `src/pcbsim/biblioteca/`, `biblioteca.py`, `eletrico.py` | Fichas TOML por peça e modelo DC (ver abaixo) |
| Energia | `src/pcbsim/energia.py` | Consumo por rail, quedas nos reguladores, baterias, brownout |
| Firmware | `src/pcbsim/firmware.py` | PlatformIO (`pio run`) ou, para sketches do Arduino, arduino-cli; junta bootloader, partições e aplicação numa flash de 4 MB (ESP32) ou 8 MB (ESP32-S3) |
| Emulador | `src/pcbsim/qemu.py`, `qemu_patches/` | QEMU da Espressif (`-machine esp32` / `esp32s3`) com o patch do pcbsim. No ESP32 clássico as saídas GPIO vêm do rasto de escritas MMIO (`-trace memory_region_ops_write`); as entradas, o ADC e os periféricos simulados mudam-se por QMP |
| Sistema de tração | `src/pcbsim/precarga.py` | Acumulador, relés de pré-carga, AIR+ e AIR− com contactos auxiliares, condensador do inversor e divisores do ADC isolado |
| Simulação | `src/pcbsim/sim.py` | Liga os GPIO aos modelos (LED, relé, carga, sinal, fonte/bateria, I2C, CAN, tração) e emite eventos |
| Projeto de simulação | `src/pcbsim/projeto_sim.py` | Ficheiro `.pcb_sim` (ver abaixo) |
| IA (MCP) | `src/pcbsim/servidor_mcp.py` | `pcbsim mcp`: a única via da IA (ver abaixo) |
| Janela | `src/pcbsim/janela.py`, `server.py`, `inicio.py`, `espaco.py`, `ui/` | Janela nativa única (pywebview) com os separadores Início, Preparar e Simular; PCB em 3D (three.js) e os modelos 3D do KiCad; periféricos externos só no painel lateral; espaço de trabalho (`~/.pcbsim/espaco.json`). Não abre o browser |
| App do macOS | `src/pcbsim/app_mac.py`, `empacotar/mac/` | NeoSim.app e .dmg com Python, QEMU com o patch e arduino-cli lá dentro |

Exemplos:

- `examples/reles-4-canais/`: placa real de 4 relés com ESP32 (projeto aberto de
  leomanangka, licença CERN-OHL-P, ver `ORIGEM.md`) e um firmware que liga os
  relés em sequência; o botão SW2 (IO0) dispara uma interrupção que a pausa.
- `examples/blink/`: placa mínima (ESP32-WROOM-32, LED no GPIO2 e um LED
  externo no conector J1).
- `examples/potenciometro/`: o blink com um potenciómetro no conector J3 (GPIO34,
  ADC1); o LED pisca mais depressa quanto maior a tensão (`analogRead`).
- `examples/estacao/`: o mesmo com um conector I2C (J4) onde ligam um ecrã OLED
  SSD1306 e um sensor SHT31 (bibliotecas da Adafruit); o ecrã aparece no painel e a
  temperatura muda-se com um cursor.
- `examples/sem-mcu/`: placa sem microcontrolador (botão, interruptor, relé e LEDs):
  simula-se só o circuito.
- `examples/pisca-555/`: placa sem microcontrolador com um 555 astável que faz piscar
  um LED; com a libngspice o circuito anda no tempo (`pcbsim simular
  examples/pisca-555/pisca-555.pcb_sim --sem-interface --duracao 3`).

## A placa inteira em SPICE com o firmware

Com a libngspice (`brew install libngspice`), a placa toda corre no ngspice a par do
firmware no QEMU, passo a passo: os pinos do MCU comandam o circuito, e o que o firmware
lê (níveis, ADC, reset pelo EN, queda da alimentação) é a tensão que o ngspice dá no pino.
As peças sem modelo aparecem numa mensagem ao arrancar. Ficam de fora os parasitas das
pistas, a ondulação dos conversores comutados e os bits dos barramentos (CAN, SPI, I2C,
UART). `--circuito-dc` volta à solução DC.

## Instalar no Mac

Atalho: `./scripts/instalar-mac.sh` faz os passos abaixo. À mão, na pasta do
repositório (o bloco não tem comentários `#` porque o zsh não os aceita em
comandos colados):

```sh
brew install libgcrypt glib pixman sdl2 libslirp ninja pkg-config
python3 -m venv ~/.venvs/pcb-tester && source ~/.venvs/pcb-tester/bin/activate
pip install -e '.[firmware,dev]'
pcbsim instalar-qemu
pcbsim instalar-qemu --compilar
pcbsim verificar
```

- `brew install …`: as bibliotecas do QEMU, e o `ninja` e o `pkg-config` para o compilar.
- `pip install -e '.[firmware,dev]'`: pcbsim, pywebview, PlatformIO, pytest e graphify.
- `pcbsim instalar-qemu`: o QEMU oficial da Espressif, em `~/.pcbsim/qemu`.
- `pcbsim instalar-qemu --compilar`: o QEMU com o patch do pcbsim (entradas, ADC,
  I2C, SPI, CAN…), em `~/.pcbsim/qemu-pcbsim`. Demora uns minutos.

A app (NeoSim.app) constrói-se e instala-se a seguir, como em
[docs/app-mac.md](docs/app-mac.md).

O venv fica fora da pasta do projeto de propósito: dentro de `~/Documents` (com
o iCloud) o macOS marca os ficheiros `.pth` como ocultos e o Python 3.13+
ignora-os, o que dá `No module named 'pcbsim'`. Se já tiveres um `.venv` no
projeto, corrige com `chflags nohidden .venv/lib/python3*/site-packages/*.pth`.

O KiCad 7+ é opcional: se estiver em `/Applications/KiCad`, o `kicad-cli` é
usado automaticamente.

**Depois de um `git pull`**, se o patch do QEMU (`src/pcbsim/qemu_patches/`) mudou,
recompila com `pcbsim instalar-qemu --compilar`. O pcbsim grava o SHA-256 do patch ao
lado do QEMU compilado (`~/.pcbsim/qemu-pcbsim/share/pcbsim-patch.sha256`) e o
`pcbsim verificar` e o `pcbsim simular` avisam quando o QEMU não corresponde ao
patch desta versão.

## A simulação usa a placa como vai ser fabricada

Quando há um `.kicad_pcb` ao lado do esquemático, as ligações vêm do cobre e não
do esquemático. Se faltar uma pista, o periférico dessa pista não funciona na
simulação; se houver um curto entre a alimentação e a massa, o ESP32 não
arranca. Os problemas aparecem em "Verificação da placa", e um clique leva a
vista 3D ao sítio (a linha tracejada é a ligação que falta). Com `--so-esquema`
usa-se só o esquemático.

Pontes de cobre dentro de um componente (jumper de solda fechado, resistência de
0 Ω desenhada em cobre) contam como ligação intencional. Zonas guardadas sem
preenchimento são aproximadas pelo contorno; preenche-as no KiCad (tecla B).

## Biblioteca de peças e modelo elétrico

`src/pcbsim/biblioteca/*.toml` tem uma ficha por peça: como a reconhecer (valor,
símbolo, footprint, referência), o papel de cada pino e os valores elétricos da
datasheet (Vf dos LEDs, hFE, CTR do opto, bobina do relé, regulador, drive do
ESP32). Há fichas genéricas (resistência, LED, NPN, ...) e concretas (BC547,
PC817, SRD-05VDC-SL-C, AMS1117-3.3, ...). Fichas próprias vão para
`<projeto>/pcbsim-biblioteca/` ou `~/.pcbsim/biblioteca/` e ganham às do pcbsim.
O formato está em `src/pcbsim/biblioteca/LEIA-ME.md`.

Uma peça sem ficha reconhece-se, sempre que possível, pelo próprio símbolo do KiCad (`simbolo.py`: portas
lógicas, flip-flops, 555, ampops, comparadores, reguladores, transístores, relés, proteções...). O que não
está escrito no símbolo fica com um valor usual, e o `pcbsim validar` diz qual; uma ficha tira a dúvida.
Num MCU cujo firmware o pcbsim não corre (STM32G4, ESP32-C3...), os pinos põem-se à mão no painel e o resto
da placa simula-se.

**O que ainda só foi testado numa placa** (a ELP Precharge): o firmware real no ESP32-S3, o nó CAN, o ADC
isolado AMC131M03 e o sistema de tração. O resto foi ensaiado em 24 placas e exemplos.

**Tolerâncias**: o `pcbsim validar` avisa quando uma entrada do MCU, ou a saída de um regulador ajustável, deixa de
estar bem com as resistências nos extremos (a tolerância lê-se do valor, `10k 1%`, ou do campo Tolerance; sem ela, 5 %).
Não conta a tolerância das referências, dos condensadores nem dos limiares dos comparadores.

**Limites**: só tensões positivas; as massas isoladas contam como 0 V (uma ligação errada entre os dois lados
não se nota); a resistência das pistas conta, a indutância e a capacidade não; o potenciómetro da placa fica
a meio e um flip-flop começa com Q a 0; os bits do SPI e do I2C não entram no circuito,
e os da porta série e do CAN só entram com uma ponta analógica do osciloscópio nessas nets ou até duas peças adiante
(a simulação fica mais lenta enquanto ela lá estiver: na ELP, de cerca de 2 para 7 a 8,5 s reais por s simulado). O baud
é sempre 115200 e a força do nó CAN no barramento é a nominal da ISO 11898-2, não a de um nó concreto.

Com as fichas, `src/pcbsim/eletrico.py`:

- monta a árvore de alimentação (fonte no conector, regulador, fusível) e diz
  que tensão tem cada rail; se o ESP32 não tiver tensão, não arranca;
- resolve o circuito de cada GPIO com o pino a 0 e a 1 (Newton-Raphson, modelos
  de díodo, Ebers-Moll para transístores, opto com CTR, bobina como resistência).
  O relé só fecha se a bobina chegar à tensão de operar;
- verifica a corrente nos LEDs, díodos, transístores e GPIO contra os máximos das fichas,
  e o pior caso (hFE e CTR mínimos da datasheet);
- diz se o circuito põe um pino de strapping no nível errado no arranque.

Peças sem ficha aparecem na verificação; na fase 1 é a IA que lhes escreve a
ficha, uma vez, e fica guardada.

### Componentes e datasheets

O pcbsim guarda um índice local das peças dos projetos que se importam ou abrem, em
`~/.pcbsim/componentes/`: MPN, fabricante, descrição, LCSC e o endereço da
datasheet, tirados dos campos do esquemático (`Datasheet`, `MPN`, `Manufacturer`,
`LCSC`, `Description`). As datasheets descarregam-se para lá (os PDFs ficam em
`datasheets/<fabricante>/`) e o texto de cada página entra num índice de pesquisa
(SQLite). É assim que a IA lê os valores de uma peça antes de lhe escrever a ficha
(ferramentas MCP `procurar_componente` e `ler_datasheet`). A simulação nunca usa
este índice, e nada vem de APIs comerciais (os termos do Octopart e da Mouser não
deixam guardar os dados).

```sh
pcbsim componentes ~/Documents/pcbsim-placas/minha-placa
pcbsim componentes ~/Documents/pcbsim-placas/minha-placa --descarregar
pcbsim componentes --procurar "dropout voltage"
```

- o primeiro comando põe as peças do projeto no índice e mostra-as;
- `--descarregar` vai buscar as datasheets que faltam (PDFs com login ou páginas
  HTML falham: descarrega-os no browser e dá o ficheiro à IA);
- `--procurar` procura no MPN, no fabricante e no texto das datasheets.

## Usar

```sh
pcbsim importar examples/reles-4-canais/reles-4-canais.kicad_sch   # ver o que foi reconhecido
pcbsim simular examples/reles-4-canais             # abre a janela, compila e corre
pcbsim simular examples/blink --sem-interface --duracao 10 --esperar-transicoes 4
```

Com `--sem-interface`, o código de saída é 0 se correu bem, 1 se a placa não arranca ou a
simulação falhou, 2 se faltaram mudanças (`--esperar-transicoes`) e 3 se o MCU ficou sem
tensão (`--falhar-com-brownout`).

A primeira compilação demora (o PlatformIO descarrega o toolchain do ESP32); na
janela, a saída do compilador aparece no Monitor série.

### Tempo da simulação

Com o QEMU do patch, a simulação corre em **passos de tempo virtual**: o QEMU para
sozinho no fim de cada passo, o pcbsim corre os modelos de fora do chip (sistema de
tração, nó CAN, energia), aplica as entradas e manda continuar. O firmware e os
modelos andam no mesmo relógio, por isso um Mac lento ou ocupado não muda o que o
firmware vê. O passo é de 1 ms quando a placa tem sistema de tração, ADC isolado ou
CAN, e de 5 ms nos outros casos. Uma entrada como `--entrada SW2=1@3` entra no fim
do passo em que cai (3,000 s com passos de 1 ms).

```sh
pcbsim simular pasta --passo-ms 2          # outro passo
pcbsim simular pasta --deterministico      # igual bit a bit em todas as corridas
pcbsim simular pasta --tempo-real          # o modo antigo: o QEMU corre sem parar
```

Sem `--deterministico`, dentro de cada passo o firmware corre à velocidade do Mac:
quantas instruções cabem num milissegundo virtual varia de corrida para corrida.
Com `--deterministico` o QEMU usa `-icount` (4 ns por instrução, repartidos pelos
dois núcleos) e duas corridas com as mesmas entradas dão exatamente o mesmo
resultado. É mais lento: na cloud, com a ROM do S3 a escrever na porta série sem
parar, 0,5 s de tempo virtual levaram 9 s reais; sem `--deterministico`, 0,59 s
levaram 0,9 s. Com firmware real a diferença ainda está por medir.

### Testar a placa

O `pcbsim testar-placa` diz o que passou, o que falhou e o que ficou por testar, com a conta de cada valor
(`docs/testar-placa.md`):

```sh
pcbsim testar-placa examples/reles-4-canais
```

### Cenários e avarias

O `pcbsim testar` corre cenários com o firmware real e diz quais passam: como a placa arranca, o que muda a meio e o
que se espera na porta série, no CAN, nos periféricos e nas tensões. Com `--avarias` corta pistas, muda tensões e
troca valores em cópias da placa e diz o que a verificação não apanha. O formato está em [docs/cenarios.md](docs/cenarios.md).

```sh
pcbsim testar examples/sem-mcu
pcbsim testar examples/blink --avarias
```

## Projeto de simulação `.pcb_sim`

Tudo o que a simulação precisa fica num ficheiro `.pcb_sim` (texto TOML): a placa,
o firmware, as entradas e saídas ligadas aos conectores e as fichas de peças novas.
A IA pode gerá-lo e o pcbsim abre-o já pronto; o que se edita na janela (botão
**Editar** no painel dos periféricos) fica guardado no mesmo ficheiro, por isso dá
para simular sem a IA. Formato em [docs/formato-pcb_sim.md](docs/formato-pcb_sim.md).

```sh
pcbsim criar examples/reles-4-canais        # escreve o .pcb_sim no espaço de trabalho (-o para outro sítio)
pcbsim validar examples/reles-4-canais/reles-4-canais.pcb_sim
pcbsim simular examples/reles-4-canais/reles-4-canais.pcb_sim
```

### Catálogo de periféricos

Os periféricos externos mais comuns têm ficha: fontes de bancada (5, 12 e 24 V),
porta USB 2.0 e carregador USB, célula 18650 e LiPo 1S, botão, interruptor,
potenciómetro, LED, lâmpada ou ventoinha num relé, OLED SSD1306 e SHT31. Num
`[[externo]]`, `predefinicao = "fonte-bancada-24v"` usa a ficha, e os parâmetros do
ficheiro sobrepõem-se aos dela. Na janela: **Editar** → **+ Do catálogo**. Fichas
próprias vão para `~/.pcbsim/biblioteca/perifericos/` ou
`<projeto>/pcbsim-biblioteca/perifericos/` (formato em
`src/pcbsim/biblioteca/perifericos/LEIA-ME.md`).

```sh
pcbsim perifericos                          # o catálogo, por categoria
```

## Desenvolvimento

Como preparar o ambiente, correr os testes e abrir um PR: [CONTRIBUTING.md](CONTRIBUTING.md).

```sh
pytest                       # testes
graphify update .            # grafo do código em graphify-out/ (sem IA)
graphify god-nodes           # módulos mais ligados
```

`graphify-out/` não vai para o git; gera-se localmente.

Os testes de QEMU e do `kicad-cli` são saltados quando as ferramentas não existem;
para correr os do patch: `PCBSIM_QEMU_ENTRADAS=~/.pcbsim/qemu-pcbsim/bin/qemu-system-xtensa pytest`.
O GitHub Actions (`.github/workflows/testes.yml`) corre os outros em cada push e
pull request, em Linux, com Python 3.11 e 3.14.

## Limitações conhecidas

- Entradas, ADC e periféricos simulados só chegam ao firmware com o QEMU compilado
  com o patch do pcbsim (`pcbsim instalar-qemu --compilar`); com o QEMU oficial as
  entradas ficam só na janela.
- O ADC é lido em modo RTC (o que o `analogRead` usa); o modo DMA/I2S não está
  simulado e o resultado é ideal (sem ruído nem não-linearidade). A calibração por
  eFuse só existe no ESP32-S3.
- O I2C do ESP32-S3 é um modelo do pcbsim (o QEMU da Espressif não o tem): só modo
  mestre, e cada transação é instantânea (os tempos do barramento não contam).
- Com o QEMU oficial ou com `--tempo-real`, o tempo dos modelos externos (sistema
  de tração, nó CAN, energia) segue o relógio do Mac, não o relógio virtual do QEMU:
  tempos com pouca margem podem variar entre corridas.
- Com `--deterministico`, quando os dois núcleos do ESP32 estão ocupados cada um
  corre a cerca de metade da velocidade de um núcleo real de 240 MHz.
- As correntes, a energia e a térmica usam a solução DC (regime estável). Os
  transitórios e os sinais analógicos vêm do ngspice (osciloscópio analógico, e o
  circuito das placas sem MCU ou sem firmware), só para as peças com modelo SPICE.
- O PWM entra no circuito pela média (LEDs, relés, correntes); no osciloscópio veem-se os
  flancos.
- Só macOS (Apple Silicon); a app é assinada ad hoc (ver [docs/app-mac.md](docs/app-mac.md)).

## Energia: consumos, reguladores e baterias

Com as correntes que o modelo elétrico calcula para cada GPIO (a 0, a 1 ou solto),
mais o consumo do MCU e dos módulos, o pcbsim soma o que cada rail gasta e sobe pela
árvore de alimentação: um LDO tira da entrada a corrente da saída e perde tensão com a
corrente (`dropout_min_v` a `dropout_v` na ficha). O `pcbsim validar` mostra o consumo
em repouso e com as saídas todas ligadas, e avisa se a fonte (`corrente_max_a`) ou o
regulador (`i_max_a`) não aguentam.

Durante a simulação, o cartão da fonte mostra tensão e corrente em tempo real, e o
da bateria a carga, a autonomia e um cursor para a mudar (com ×60, ×3600... para a
descarregar mais depressa). Se o MCU ficar abaixo da tensão mínima, o chip fica em
reset (brownout, a gastar só ~2 mA) até a tensão voltar. Sem janela: `--acelerar-bateria 3600`, `--falhar-com-brownout` (código 3) e
`--entrada BAT1=10@5` (carga em %).

## Ecrã e sensor I2C

Um `ecra` (OLED SSD1306 128x64) ou `sensor` (SHT3x) ligado a um conector com SDA e
SCL aparece no painel: o ecrã mostra o que o firmware desenha e o sensor tem cursores
de temperatura e humidade. Os dois são modelos do patch do pcbsim ao QEMU, no I2C0
do ESP32 clássico e do ESP32-S3. Sem janela: `--entrada SHT1=30/70@4` (°C/%) e, no fim, o ecrã é escrito no
terminal.

## INA226 (corrente e tensão)

Um INA226 na placa é encontrado sozinho: o pcbsim lê o endereço pelos pinos A0 e A1 e procura
a resistência de medida entre o IN+ e o IN−. O firmware lê pelo I2C a queda real nessa
resistência e a tensão no VBUS. Com a placa no ngspice, a queda inclui a das pistas até aos
pinos do INA226, por isso uma ligação mal feita à resistência aparece no valor lido. Sem o
ngspice, a tensão é a corrente da solução DC vezes a resistência.

O modelo tem os registos todos, os tempos de conversão, as médias, os disparos e os alertas
(só pelo registo Mask/Enable). Fora do modelo: o pino ALERT, os erros de offset e de ganho do
chip, e placas com mais de quatro INA226 ou com eles noutro controlador que não o I2C0.
As tensões chegam ao chip no fim de cada passo do relógio (1 ms). Precisa do QEMU
recompilado (`pcbsim instalar-qemu --compilar`).

## A IA a preparar e a correr a simulação (MCP)

O `pcbsim mcp` é um servidor MCP: a app do Claude usa-o para ver a placa e escrever
o `.pcb_sim`, e a simulação continua a correr sem IA. Ferramentas: `inspecionar_placa`
(MCU, conectores com o GPIO de cada pino, periféricos encontrados, peças por
descrever), `formato`, `listar_perifericos` (o catálogo de periféricos),
`procurar_componente` e `ler_datasheet` (índice local de componentes e datasheets),
`modelos3d_em_falta` e `associar_modelo3d` (peças sem modelo 3D e importar um STEP),
`guardar_ficha` (guarda na biblioteca uma ficha `[[peca]]` ou `[[termico]]` escrita
pela IA, para servir nas próximas placas),
`testar_placa`, `simular`, `escrever_cenarios` e `correr_cenarios` (testar a placa e
correr o firmware, sem a janela),
`criar_pcb_sim`, `ler_pcb_sim`, `validar_pcb_sim` e `escrever_pcb_sim` (valida
antes de escrever e devolve os erros para a IA corrigir; com erros não grava, a não
ser com `forcar = true`). Nenhuma ferramenta escreve dentro da pasta do KiCad nem na
do firmware: o `.pcb_sim` e a biblioteca do projeto ficam no espaço de trabalho.

Na app do Mac, o botão **Ligar ao Claude Desktop** do Início faz o mesmo com o Python
da app (ver `docs/app-mac.md`). No terminal:

```sh
pcbsim mcp --instalar        # acrescenta-o ao Claude Desktop (guarda uma cópia da configuração)
claude mcp add pcbsim -- "$(which python)" -m pcbsim mcp   # no Claude Code
```

Depois, na conversa: "prepara a simulação da placa em ~/projetos/minha-placa".

## Modelos 3D

A janela mostra os mesmos modelos 3D que o KiCad (STEP ou WRL indicados em cada
footprint), por esta ordem: pasta do projeto (`${KIPRJMOD}`), instalação do KiCad
(ou as variáveis `KICADn_3DMODEL_DIR`), cache em `~/.pcbsim/modelos3d` e, por fim,
a biblioteca oficial do KiCad, que é descarregada uma vez e fica na cache. O STEP é
lido na própria janela com o occt-import-js (`src/pcbsim/modelos3d.py`,
`ui/occt-worker.js`).

Para as peças que ficam sem modelo (footprints próprios, ou modelos que não existem),
há uma biblioteca de modelos associados à mão. Na janela, **N sem modelo** (canto
inferior direito) lista-as por footprint, com **Importar STEP…**. O modelo fica em
`~/.pcbsim/biblioteca/modelos3d/` e serve a todas as placas com o mesmo footprint.
Também se pode associar por MPN, ou por referência na biblioteca do projeto. As peças
sem modelo continuam com a forma simples gerada por tipo.

```sh
pcbsim modelos3d pasta                                   # de onde vem cada modelo e os que faltam
pcbsim modelos3d pasta --importar rele.step --para K1    # associa ao footprint do K1
```

Formato do `modelos3d.toml` e opções em [docs/modelos3d.md](docs/modelos3d.md).

## Entradas (botões e sinais analógicos)

Os botões da própria placa (ex.: SW2 no IO0) premem-se na vista 3D, e os que
estão ligados aos conectores premem-se no painel. O nível chega ao firmware pelo
registo GPIO_IN do ESP32, graças a um patch ao QEMU da Espressif
(`src/pcbsim/qemu_patches/entradas-gpio.patch`). Um botão no EN faz reset ao
chip. No ESP32 clássico as interrupções de GPIO (`attachInterrupt`: flancos e
níveis) também funcionam, no ESP32 clássico e no ESP32-S3.

Um sinal `analogico` num conector (potenciómetro, sensor) tem um cursor no cartão
do painel; a tensão chega ao `analogRead` pelo ADC1 ou ADC2 (ESP32: GPIO32-39 e
outros 10 pinos; ESP32-S3: GPIO1-20), com a atenuação e a resolução que o firmware
escolher.

Sem janela, para testes: `pcbsim simular pasta --sem-interface --entrada SW2=1@3 --entrada SW2=0@5`
ou, para um analógico, `--entrada J3.1=2.5@2` (volts).

## Código de terceiros

- A interface usa código do [OrcaSlicer](https://github.com/SoftFever/OrcaSlicer)
  (**AGPL-3.0**) em `src/pcbsim/ui/orca/`: a lista e a licença estão em
  `src/pcbsim/ui/orca/ORIGEM.md`. Por isso o pcbsim inteiro é
  AGPL-3.0-or-later: quem distribuir a app tem de dar também o código-fonte.
- three.js, occt-import-js e OCCT em `src/pcbsim/ui/vendor/` (licenças na mesma pasta).
- O patch ao QEMU (`src/pcbsim/qemu_patches/`) é uma alteração ao QEMU e fica sob a
  licença do QEMU, **GPL-2.0-or-later**.
- `examples/reles-4-canais/` é um projeto aberto de terceiros (CERN-OHL-P, ver
  `ORIGEM.md` e `LICENSE` nessa pasta).

## Licença

O pcbsim é software livre sob a **GNU Affero General Public License v3.0 ou
posterior** ([LICENSE](LICENSE)), porque inclui código do OrcaSlicer (AGPL-3.0). As
exceções estão em [Código de terceiros](#código-de-terceiros).
