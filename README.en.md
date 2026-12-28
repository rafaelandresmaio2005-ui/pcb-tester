# pcb-tester

[![tests](https://github.com/rafaelandresmaio2005-ui/pcb-tester/actions/workflows/testes.yml/badge.svg)](https://github.com/rafaelandresmaio2005-ui/pcb-tester/actions/workflows/testes.yml)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue.svg)](LICENSE)
[![Platform: macOS Apple Silicon](https://img.shields.io/badge/platform-macOS%20Apple%20Silicon-lightgrey.svg)](docs/app-mac.md)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)

**English** | [Português](README.md)

The app is called **NeoSim**; the command and the Python package are called `pcbsim`.

> **Currently macOS only (Apple Silicon).** Tests that do not require QEMU also
> run on Linux (where CI runs), but the app and patched QEMU are prepared only
> for Mac. Linux support is on the [ROADMAP](ROADMAP.md).

pcb-tester (`pcbsim`) is a PCB simulator that runs the *real* ESP32 / ESP32-S3
firmware of a board on Espressif's QEMU, before you order it. It imports a KiCad
project, builds the firmware with PlatformIO, and shows the physical board in 3D
in a native window, with off-board peripherals in a side panel. Connectivity
comes from the copper of the PCB (not the schematic), and each part has a DC
electrical model, so a missing trace or a wrong resistor makes the simulated
board fail. An AI assistant can set up the simulation through an MCP server, but
the simulation itself never calls the AI.

![The 4-relay board on the Simular tab with the multimeter](docs/imagens/simular-multimetro.png)

A PCB simulator with the MCU's real firmware, for checking a board before ordering
it. It imports the KiCad project, builds the microcontroller project, runs it on
Espressif QEMU, and shows the physical board in 3D in its own window, with
external peripherals in a panel. Connections come from the PCB copper and every
component has a DC electrical model: a missing trace or an incorrect value makes
the board fail. AI only prepares the environment (through MCP); the simulation
runs without AI.

The next steps are in the [ROADMAP](ROADMAP.md). To contribute, see
[CONTRIBUTING.md](CONTRIBUTING.md).

## Status

Under development, macOS only (Apple Silicon). It simulates boards with **ESP32**
and **ESP32-S3** and already runs the real firmware of the ELP Precharge (EV02)
precharge board. AI only prepares the `.pcb_sim` through the MCP server; the
simulation runs without it.

| In firmware | ESP32 | ESP32-S3 |
| --- | --- | --- |
| GPIO outputs | yes | yes |
| GPIO inputs (buttons, switches, reset) | yes¹ | yes¹ |
| GPIO interrupts (`attachInterrupt`) | yes¹ | yes¹ |
| PWM (LEDC: `ledcWrite`, `analogWrite`) | yes¹ | yes¹ |
| ADC (`analogRead`, RTC mode) | yes¹ | yes¹, with eFuse calibration |
| I2C: SSD1306 display and SHT3x sensor | yes¹ | yes¹ (I2C0) |
| I2C: on-board INA226 current monitor | yes¹ (I2C0) | yes¹ (I2C0) |
| SPI: isolated AMC131M03 ADC on GP-SPI2 | no | yes¹ |
| CAN (TWAI) with one pcbsim node | no | yes¹ |
| `Serial` over USB-Serial-JTAG (USB CDC on boot) | not applicable | yes¹ |
| Wi-Fi, Bluetooth | no | no |

¹ Requires QEMU with the pcbsim patch (`pcbsim instalar-qemu --compilar`).

## The app

**NeoSim.app** opens with a double click and needs no venv; Terminal is only needed
[the first time](#opening-the-app-for-the-first-time) (the `.dmg` is on the [Releases](https://github.com/rafaelandresmaio2005-ui/pcb-tester/releases);
build and installation instructions are in [docs/app-mac.md](docs/app-mac.md)).
It is a single window with three tabs, like OrcaSlicer:

![The board's 3D view with KiCad models and the peripherals panel](docs/imagens/vista-3d.png)

- **Início (Home)**: the list of projects in the workspace, with a thumbnail and
  a summary of each board (MCU, components, verification errors and warnings);
  - **importar do KiCad (import from KiCad)**: choose the KiCad project folder and,
    if it lives elsewhere, the firmware folder. The `.pcb_sim` and builds are
    stored in `~/Documents/pcbsim-placas/<id>/`; pcbsim **never writes** to the
    KiCad or firmware folders (PlatformIO also builds there, in `.pcbsim/pio`);
  - **abrir ficheiro (open file)**: adds an existing `.pcb_sim` without copying it;
- **Preparar (Prepare)**: the selected project opens here. It shows the PCB in 3D,
  copper verification, and peripherals without building or starting QEMU. Edit
  external peripherals, import 3D models, and choose the initial state of inputs
  (switches, potentiometers, battery charge, sensors, etc.);
- **Simular (Simulate)**: builds the firmware (output appears in the serial
  monitor) and runs it in QEMU with the inputs configured in Preparar. Return to
  **Preparar** to change the simulation.

Going to Início does not close the project: the Preparar and Simular tabs return
to it. Opening another project closes the previous one. A KiCad folder dragged
onto the app icon is imported first, and a `.pcb_sim` opens in Preparar when
double-clicked. Details: [docs/app-projetos.md](docs/app-projetos.md).

The same operations are available on the command line:

```sh
pcbsim inicio                                     # window at Início
pcbsim simular PROJETO --preparar                 # window at the project's Preparar tab
pcbsim projetos                                   # list in the terminal
pcbsim projetos --importar-kicad PASTA [--firmware PASTA_FW] [--nome NOME]
pcbsim projetos --importar FICHEIRO.pcb_sim
pcbsim projetos --remover ID                      # only removes it from the list, not from disk
```

### Opening the app for the first time

The app only has an ad hoc signature, with no Apple developer account, so macOS
cannot verify it and blocks it when it comes from the Internet. Before opening it:

1. Open the `.dmg` and drag NeoSim to the Applications folder. **Do not open it yet.**
2. In Terminal, remove the quarantine mark that macOS puts on downloads:

   ```sh
   xattr -dr com.apple.quarantine /Applications/NeoSim.app
   ```

3. Open NeoSim with a double click. From then on it opens like any other app; after
   installing a new version, repeat step 2.

This command skips the macOS check for this app only: use it only with the `.dmg`
from this repository's Releases.

If you already opened it before step 2 and it kept bouncing in the Dock without
opening a window, step 2 is no longer enough: follow
[these steps](docs/app-mac.md#descarregar-do-github) (in Portuguese).

## Architecture

| Part | Location | How it works |
| --- | --- | --- |
| KiCad import | `src/pcbsim/kicad.py`, `sexpr.py` | Uses `kicad-cli` if KiCad is installed; otherwise, its own reader for `.kicad_sch` files (one or more sheets) calculates nets from wires, labels, and power symbols |
| Internal model | `src/pcbsim/netlist.py` | Components, pins, and nets; every format converts to this model |
| Physical board | `src/pcbsim/kicad_pcb.py` | Reads `.kicad_pcb`: outline, holes, components, pads, traces, vias, zones, and silkscreen |
| Copper connections | `src/pcbsim/cobre.py` | Calculates real connections from copper (pads, traces, vias, filled zones, copper drawings), layer by layer, without trusting the file's nets. Compares them with the schematic (missing traces, shorts, missing parts or pins, pins that should be unconnected) and generates the "as manufactured" netlist used by the simulation |
| Board analysis | `src/pcbsim/board.py` | Finds the MCU (family in `board.FAMILIAS`), maps pins to GPIO, finds LEDs (direct, with resistor, or through an optocoupler or transistor), relays, low-side drivers, and peripherals attached to connectors, and generates warnings (input-only GPIO, strapping pins) |
| Parts and electrical model | `src/pcbsim/biblioteca/`, `biblioteca.py`, `eletrico.py` | TOML datasheet entries per part and DC model (see below) |
| Power | `src/pcbsim/energia.py` | Consumption per rail, regulator drops, batteries, brownout |
| Firmware | `src/pcbsim/firmware.py` | PlatformIO (`pio run`) or, for Arduino sketches, arduino-cli; combines bootloader, partitions, and application into a 4 MB (ESP32) or 8 MB (ESP32-S3) flash image |
| Emulator | `src/pcbsim/qemu.py`, `qemu_patches/` | Espressif QEMU (`-machine esp32` / `esp32s3`) with the pcbsim patch. On classic ESP32, GPIO outputs come from the MMIO write trace (`-trace memory_region_ops_write`); inputs, ADC, and simulated peripherals are changed through QMP |
| Precharge system | `src/pcbsim/precarga.py` | Accumulator, precharge relays, AIR+ and AIR− with auxiliary contacts, inverter capacitor, and isolated ADC dividers |
| Simulation | `src/pcbsim/sim.py` | Connects GPIO to models (LED, relay, load, signal, source/battery, I2C, CAN, precharge) and emits events |
| Simulation project | `src/pcbsim/projeto_sim.py` | `.pcb_sim` file (see below) |
| AI (MCP) | `src/pcbsim/servidor_mcp.py` | `pcbsim mcp`: the only path for AI (see below) |
| Window | `src/pcbsim/janela.py`, `server.py`, `inicio.py`, `espaco.py`, `ui/` | Single native window (pywebview) with Início, Preparar, and Simular tabs; 3D PCB (three.js) and KiCad 3D models; external peripherals only in the side panel; workspace (`~/.pcbsim/espaco.json`). Does not open a browser |
| macOS app | `src/pcbsim/app_mac.py`, `empacotar/mac/` | NeoSim.app and .dmg containing Python, patched QEMU, and arduino-cli |

Examples:

- `examples/reles-4-canais/`: real 4-relay board with ESP32 (open project by
  leomanangka, CERN-OHL-P; see `ORIGEM.md`) and firmware that switches the relays
  in sequence; the SW2 button (IO0) triggers an interrupt that pauses the sequence.
- `examples/blink/`: minimal board (ESP32-WROOM-32, LED on GPIO2 and an external
  LED on connector J1).
- `examples/potenciometro/`: blink with a potentiometer on connector J3 (GPIO34,
  ADC1); the LED blinks faster as voltage increases (`analogRead`).
- `examples/estacao/`: the same with an I2C connector (J4) for an SSD1306 OLED
  display and SHT31 sensor (Adafruit libraries); the display appears in the panel
  and temperature is changed with a slider.

## Install on Mac

Shortcut: `./scripts/instalar-mac.sh` performs the steps below. To run them
manually in the repository folder (the block has no `#` comments because zsh
does not accept them in pasted commands):

```sh
brew install libgcrypt glib pixman sdl2 libslirp ninja pkg-config
python3 -m venv ~/.venvs/pcb-tester && source ~/.venvs/pcb-tester/bin/activate
pip install -e '.[firmware,dev]'
pcbsim instalar-qemu
pcbsim instalar-qemu --compilar
pcbsim verificar
```

- `brew install …`: QEMU libraries, plus `ninja` and `pkg-config` to build it.
- `pip install -e '.[firmware,dev]'`: pcbsim, pywebview, PlatformIO, pytest, and graphify.
- `pcbsim instalar-qemu`: official Espressif QEMU in `~/.pcbsim/qemu`.
- `pcbsim instalar-qemu --compilar`: QEMU with the pcbsim patch (inputs, ADC,
  I2C, SPI, CAN, etc.) in `~/.pcbsim/qemu-pcbsim`. It takes a few minutes.

Build and install the app (NeoSim.app) next, as described in
[docs/app-mac.md](docs/app-mac.md).

The venv is intentionally kept outside the project folder: inside `~/Documents`
(with iCloud), macOS marks `.pth` files as hidden and Python 3.13+ ignores them,
causing `No module named 'pcbsim'`. If you already have a `.venv` in the project,
fix it with `chflags nohidden .venv/lib/python3*/site-packages/*.pth`.

KiCad 7+ is optional: if it is in `/Applications/KiCad`, `kicad-cli` is used
automatically.

**After `git pull`**, if the QEMU patch (`src/pcbsim/qemu_patches/`) changed,
rebuild with `pcbsim instalar-qemu --compilar`. pcbsim records the patch SHA-256
next to the compiled QEMU (`~/.pcbsim/qemu-pcbsim/share/pcbsim-patch.sha256`), and
`pcbsim verificar` and `pcbsim simular` warn when QEMU does not match this
version's patch.

## The simulation uses the board as it will be manufactured

When a `.kicad_pcb` exists next to the schematic, connections come from the
copper rather than the schematic. If a trace is missing, the peripheral on that
trace does not work in the simulation; if power and ground are shorted, the
ESP32 does not boot. Problems appear in "Verificação da placa" (board
verification), and clicking one moves the 3D view to its location (the dashed
line is the missing connection). Use `--so-esquema` to use only the schematic.

Copper bridges inside a component (closed solder jumper, 0 Ω resistor drawn in
copper) count as intentional connections. Saved zones without filling are
approximated by their outline; fill them in KiCad (B key).

## Parts library and electrical model

`src/pcbsim/biblioteca/*.toml` contains one entry per part: how to recognize it
(value, symbol, footprint, reference), the role of each pin, and datasheet
electrical values (LED Vf, hFE, optocoupler CTR, relay coil, regulator, ESP32
drive). There are generic entries (resistor, LED, NPN, etc.) and specific ones
(BC547, PC817, SRD-05VDC-SL-C, AMS1117-3.3, etc.). Custom entries go in
`<project>/pcbsim-biblioteca/` or `~/.pcbsim/biblioteca/` and take precedence over
pcbsim entries. The format is documented in
`src/pcbsim/biblioteca/LEIA-ME.md`.

Using those entries, `src/pcbsim/eletrico.py`:

- builds the power tree (connector source, regulator, fuse) and reports the
  voltage on each rail; if the ESP32 has no voltage, it does not boot;
- solves each GPIO circuit with the pin at 0 and 1 (Newton-Raphson, diode models,
  Ebers-Moll for transistors, optocoupler CTR, coil as resistance). The relay
  closes only when its coil reaches the operating voltage;
- checks LED and GPIO current, maximum transistor current, and the worst case
  (minimum datasheet hFE and CTR).

Parts without an entry appear in verification; in phase 1, AI writes their entry
once and it is saved.

### Components and datasheets

pcbsim keeps a local index of parts from imported or opened projects in
`~/.pcbsim/componentes/`: MPN, manufacturer, description, LCSC, and datasheet
address, taken from schematic fields (`Datasheet`, `MPN`, `Manufacturer`, `LCSC`,
`Description`). Datasheets are downloaded there (PDFs go to
`datasheets/<manufacturer>/`) and each page's text enters a search index
(SQLite). This is how AI reads a part's values before writing its entry (MCP
tools `procurar_componente` and `ler_datasheet`). The simulation never uses this
index, and no data comes from commercial APIs (Octopart and Mouser terms do not
allow storing their data).

```sh
pcbsim componentes ~/Documents/pcbsim-placas/minha-placa
pcbsim componentes ~/Documents/pcbsim-placas/minha-placa --descarregar
pcbsim componentes --procurar "dropout voltage"
```

- the first command adds the project's parts to the index and displays them;
- `--descarregar` fetches missing datasheets (PDFs requiring login or HTML pages
  fail: download them in a browser and give the file to AI);
- `--procurar` searches MPN, manufacturer, and datasheet text.

## Usage

```sh
pcbsim importar examples/reles-4-canais/reles-4-canais.kicad_sch   # see what was recognized
pcbsim simular examples/reles-4-canais             # opens the window, builds, and runs
pcbsim simular examples/blink --sem-interface --duracao 10 --esperar-transicoes 4
```

The first build takes a while (PlatformIO downloads the ESP32 toolchain); in the
window, compiler output appears in the serial monitor.

### Simulation timing

With patched QEMU, the simulation runs in **virtual time steps**: QEMU stops
itself at the end of each step, pcbsim runs the off-chip models (precharge system,
CAN node, power), applies inputs, and tells it to continue. Firmware and models
use the same clock, so a slow or busy Mac does not change what the firmware sees.
The step is 1 ms when the board has a precharge system, isolated ADC, or CAN, and
5 ms otherwise. An input such as `--entrada SW2=1@3` enters at the end of the
step where it occurs (3.000 s with 1 ms steps).

```sh
pcbsim simular pasta --passo-ms 2          # another step size
pcbsim simular pasta --deterministico      # bit-for-bit identical on every run
pcbsim simular pasta --tempo-real          # old mode: QEMU runs without stopping
```

Without `--deterministico`, firmware runs at Mac speed within each step: how many
instructions fit in a virtual millisecond varies between runs. With
`--deterministico`, QEMU uses `-icount` (4 ns per instruction, distributed across
both cores), and two runs with the same inputs give exactly the same result. It
is slower: in the cloud, with the S3 ROM writing continuously to the serial port,
0.5 s of virtual time took 9 real seconds; without `--deterministico`, 0.59 s took
0.9 s. The difference with real firmware remains to be measured.

### Scenarios and faults

`pcbsim testar` runs scenarios with the real firmware and reports which ones pass: how the board starts, what changes
midway and what to expect on the serial port, CAN, peripherals and voltages. With `--avarias` it cuts tracks, changes
supply voltages and swaps values in copies of the board and reports what the checks miss. The format is described in
[docs/cenarios.md](docs/cenarios.md) (in Portuguese).

```sh
pcbsim testar examples/sem-mcu
pcbsim testar examples/blink --avarias
```

## `.pcb_sim` simulation project

Everything the simulation needs is in one `.pcb_sim` file (TOML text): the board,
firmware, inputs and outputs attached to connectors, and entries for new parts.
AI can generate it and pcbsim opens it ready to run; edits made in the window
(**Editar** button in the peripherals panel) are saved to the same file, so it is
possible to simulate without AI. Format:
[docs/formato-pcb_sim.md](docs/formato-pcb_sim.md).

```sh
pcbsim criar examples/reles-4-canais        # writes reles-4-canais.pcb_sim
pcbsim validar examples/reles-4-canais/reles-4-canais.pcb_sim
pcbsim simular examples/reles-4-canais/reles-4-canais.pcb_sim
```

### Peripheral catalog

Common external peripherals have entries: bench power supplies (5, 12, and
24 V), USB 2.0 port and USB charger, 18650 cell and LiPo 1S, button, switch,
potentiometer, LED, lamp or fan on a relay, SSD1306 OLED, and SHT31. In an
`[[externo]]`, `predefinicao = "fonte-bancada-24v"` uses the entry, and parameters
in the file override it. In the window: **Editar** → **+ Do catálogo**. Custom
entries go to `~/.pcbsim/biblioteca/perifericos/` or
`<project>/pcbsim-biblioteca/perifericos/` (format in
`src/pcbsim/biblioteca/perifericos/LEIA-ME.md`).

```sh
pcbsim perifericos                          # catalog by category
```

## Development

To prepare the environment, run tests, and open a PR:
[CONTRIBUTING.md](CONTRIBUTING.md).

```sh
pytest                       # tests
graphify update .            # code graph in graphify-out/ (without AI)
graphify god-nodes           # most connected modules
```

`graphify-out/` is not committed; it is generated locally.

QEMU and `kicad-cli` tests are skipped when those tools are absent; to run the
patched-QEMU tests:
`PCBSIM_QEMU_ENTRADAS=~/.pcbsim/qemu-pcbsim/bin/qemu-system-xtensa pytest`.
GitHub Actions (`.github/workflows/testes.yml`) runs the others on every push and
pull request on Linux with Python 3.11 and 3.14.

## Known limitations

- Inputs, ADC, and simulated peripherals reach firmware only with QEMU built
  with the pcbsim patch (`pcbsim instalar-qemu --compilar`); with official QEMU,
  inputs remain only in the window.
- ADC is read in RTC mode (used by `analogRead`); DMA/I2S mode is not simulated,
  and the result is ideal (no noise or nonlinearity). eFuse calibration exists
  only on ESP32-S3.
- ESP32-S3 I2C is a pcbsim model (Espressif QEMU does not have it): controller
  mode only, and each transaction is instantaneous (bus timing is not counted).
- With official QEMU or `--tempo-real`, time for external models (precharge
  system, CAN node, power) follows the Mac clock rather than QEMU's virtual
  clock: timing with little margin can vary between runs.
- With `--deterministico`, when both ESP32 cores are busy, each runs at roughly
  half the speed of a real 240 MHz core.
- Currents, power and temperatures use the DC solution (steady state). Transients and
  analog signals come from ngspice (analog oscilloscope, and the circuit of boards
  without an MCU or without firmware), only for parts with a SPICE model.
- macOS only (Apple Silicon); the app is ad hoc signed (see
  [docs/app-mac.md](docs/app-mac.md)).

## Power: consumption, regulators, and batteries

Using the currents calculated by the electrical model for each GPIO (at 0, at 1,
or floating), plus MCU and module consumption, pcbsim sums what each rail uses
and works up the power tree: an LDO draws output current from its input and drops
voltage according to current (`dropout_min_v` to `dropout_v` in the entry).
`pcbsim validar` displays idle consumption and consumption with all outputs on,
and warns if the source (`corrente_max_a`) or regulator (`i_max_a`) cannot handle
it.

During simulation, the source card shows voltage and current in real time, and
the battery card shows charge, autonomy, and a slider to change it (with ×60,
×3600, etc. to discharge faster). If the MCU falls below its minimum voltage, the
chip enters reset (brownout, drawing only ~2 mA) until voltage returns. Without
the window: `--acelerar-bateria 3600`, `--falhar-com-brownout` (exit code 3), and
`--entrada BAT1=10@5` (charge in %).

## I2C display and sensor

An `ecra` (SSD1306 128x64 OLED) or `sensor` (SHT3x) connected to a connector with
SDA and SCL appears in the panel: the display shows what firmware draws, and the
sensor has temperature and humidity sliders. Both are models in the pcbsim QEMU
patch, on I2C0 of classic ESP32 and ESP32-S3. Without the window:
`--entrada SHT1=30/70@4` (°C/%), and at the end the display is written to the
terminal.

## AI preparing the simulation (MCP)

`pcbsim mcp` is an MCP server: the Claude desktop app uses it to inspect the
board and write the `.pcb_sim`, while the simulation continues to run without AI.
Tools: `inspecionar_placa` (MCU, connectors with each pin's GPIO, found
peripherals, parts needing descriptions), `formato`, `listar_perifericos`
(peripheral catalog), `procurar_componente` and `ler_datasheet` (local component
and datasheet index), `modelos3d_em_falta` and `associar_modelo3d` (parts without
3D models and importing a STEP file), `testar_placa`, `simular`,
`escrever_cenarios` and `correr_cenarios` (test the board and run the firmware
without the window), `criar_pcb_sim`, `ler_pcb_sim`,
`validar_pcb_sim`, and `escrever_pcb_sim` (validates before writing and returns
errors for AI to correct).

```sh
pcbsim mcp --instalar        # adds it to Claude Desktop (saves a copy of the configuration)
claude mcp add pcbsim -- "$(which python)" -m pcbsim mcp   # in Claude Code
```

Then, in the conversation: "prepare the simulation for the board in
~/projetos/minha-placa".

## 3D models

The window shows the same 3D models as KiCad (STEP or WRL specified for each
footprint), in this order: project folder (`${KIPRJMOD}`), KiCad installation
(or `KICADn_3DMODEL_DIR` variables), cache in `~/.pcbsim/modelos3d`, and finally
the official KiCad library, which is downloaded once and cached. STEP files are
read in the window itself with occt-import-js (`src/pcbsim/modelos3d.py`,
`ui/occt-worker.js`).

For parts without a model (custom footprints or unavailable models), there is a
library of manually associated models. In the window, **N sem modelo** (bottom
right) lists them by footprint, with **Importar STEP…**. The model is stored in
`~/.pcbsim/biblioteca/modelos3d/` and serves every board with the same footprint.
It can also be associated by MPN or by reference in the project library. Parts
without a model keep the simple generated shape for their type.

```sh
pcbsim modelos3d pasta                                   # where each model comes from and which are missing
pcbsim modelos3d pasta --importar rele.step --para K1    # associate it with K1's footprint
```

`modelos3d.toml` format and options: [docs/modelos3d.md](docs/modelos3d.md).

## Inputs (buttons and analog signals)

Buttons on the board itself (for example SW2 on IO0) are pressed in the 3D view,
and those attached to connectors are pressed in the panel. The level reaches
firmware through the ESP32 GPIO_IN register thanks to a patch to Espressif QEMU
(`src/pcbsim/qemu_patches/entradas-gpio.patch`). A button on EN resets the chip.
On classic ESP32, GPIO interrupts (`attachInterrupt`: edges and levels) also work;
they work on both classic ESP32 and ESP32-S3.

An `analogico` signal on a connector (potentiometer, sensor) has a slider in the
panel card; voltage reaches `analogRead` through ADC1 or ADC2 (ESP32: GPIO32-39
and 10 other pins; ESP32-S3: GPIO1-20), with the attenuation and resolution
chosen by firmware.

Without the window, for tests:
`pcbsim simular pasta --sem-interface --entrada SW2=1@3 --entrada SW2=0@5`, or
for an analog input, `--entrada J3.1=2.5@2` (volts).

## Third-party code

- The interface uses code from
  [OrcaSlicer](https://github.com/SoftFever/OrcaSlicer) (**AGPL-3.0**) in
  `src/pcbsim/ui/orca/`: the list and license are in
  `src/pcbsim/ui/orca/ORIGEM.md`. Therefore all of pcbsim is
  AGPL-3.0-or-later: anyone distributing the app must also provide the source
  code.
- three.js, occt-import-js, and OCCT in `src/pcbsim/ui/vendor/` (licenses in the
  same folder).
- The QEMU patch (`src/pcbsim/qemu_patches/`) modifies QEMU and is distributed
  under QEMU's license, **GPL-2.0-or-later**.
- `examples/reles-4-canais/` is an open third-party project (CERN-OHL-P; see
  `ORIGEM.md` and `LICENSE` in that folder).

## License

pcbsim is free software under the **GNU Affero General Public License v3.0 or
later** ([LICENSE](LICENSE)), because it includes OrcaSlicer code (AGPL-3.0).
Exceptions are listed under [Third-party code](#third-party-code).
