#!/usr/bin/env python3
"""Teste do STM32H745/H747 (dois núcleos: Cortex-M7 + Cortex-M4) no Renode, no Mac.

O Renode traz o `stm32h747.repl` só com o Cortex-M7. Este teste junta-lhe um Cortex-M4
com o seu NVIC e responde a:
  1. O Renode aceita a plataforma com os dois núcleos (e qual das variantes da .repl)?
  2. Os dois firmwares (um ELF por núcleo) arrancam? Cada um tem o seu SysTick (as
     contagens e o CPUID no registo de diagnóstico têm de ser diferentes)?
  3. Os LEDs dos dois (PB0 do M7, PE1 do M4) mudam a cada 250 ms virtuais?
  4. Quanto custa um passo de 1 ms com os dois núcleos?

    python3 scripts/teste-renode-h745/teste_h745.py
    python3 scripts/teste-renode-h745/teste_h745.py --sem-compilar --elf-cm7 <cm7.elf> --elf-cm4 <cm4.elf>

Escreve ~/.pcbsim/teste-renode-h745/relatorio.json. Não muda nada no pcbsim.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

AQUI = Path(__file__).resolve().parent
TRABALHO = Path(os.environ.get("PCBSIM_CASA") or Path.home() / ".pcbsim").expanduser() / "teste-renode-h745"

_spec = importlib.util.spec_from_file_location("teste_renode", AQUI.parent / "teste-renode" / "teste_renode.py")
tr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tr)

# O M4 com o seu NVIC, visível só para ele (registo por núcleo). O NVIC do M7 está
# registado para todos no stm32h7.repl, e um registo global tapa os por núcleo, por isso
# a variante "por_nucleo" muda também o do M7 para só o M7 o ver.
M4 = """
cpu2: CPU.CortexM @ sysbus
    cpuType: "cortex-m4"
    nvic: nvic2
    {id}: 1

nvic2: IRQControllers.NVIC @ sysbus new Bus.BusPointRegistration {{ address: 0xE000E000; cpu: cpu2 }}
    systickFrequency: 240000000
    -> cpu2@0
"""
NVIC_M7 = """
nvic: @ sysbus new Bus.BusPointRegistration { address: 0xE000E000; cpu: cpu }
"""
VARIANTES = {
    "por_nucleo": 'using "platforms/cpus/stm32h747.repl"\n' + NVIC_M7 + M4.format(id="cpuId"),
    "por_nucleo_id": 'using "platforms/cpus/stm32h747.repl"\n' + NVIC_M7 + M4.format(id="id"),
    "so_m4": 'using "platforms/cpus/stm32h747.repl"\n' + M4.format(id="cpuId"),
}
DIAG = {"cm7": 0x38000000, "cm4": 0x38000100}
LED = {"cm7": (0x58020400 + 0x14, 0), "cm4": (0x58021000 + 0x14, 1)}  # ODR, pino


def compilar() -> dict[str, Path]:
    pio = os.environ.get("PCBSIM_PIO") or shutil.which("pio") or shutil.which("platformio")
    if not pio:
        sys.exit("Falta o PlatformIO (pio). Instala-o ou dá PCBSIM_PIO=<caminho>.")
    env = dict(os.environ, PLATFORMIO_WORKSPACE_DIR=str(TRABALHO / "pio"))
    print("== a compilar os dois firmwares (cm7, cm4) sem framework")
    subprocess.run([pio, "run", "-d", str(AQUI / "firmware")], env=env, check=True)
    out = {n: TRABALHO / "pio" / "build" / n / "firmware.elf" for n in ("cm7", "cm4")}
    for n, p in out.items():
        if not p.exists():
            sys.exit(f"Não encontrei o {p}")
    return out


def _int(resp: str) -> int | None:
    for tok in resp.replace(",", " ").split():
        try:
            return int(tok, 0)
        except ValueError:
            continue
    return None


def ler_diag(mon) -> dict:
    out = {}
    for n, base in DIAG.items():
        v = [_int(mon.cmd(f"sysbus ReadDoubleWord {base + 4 * i:#x}")) for i in range(5)]
        out[n] = {"marca": hex(v[0]) if v[0] is not None else None, "cpuid": hex(v[1]) if v[1] is not None else None,
                  "systick": v[2], "voltas": v[3], "led_mudancas": v[4]}
    return out


def leds(mon) -> dict:
    out = {}
    for n, (odr, pino) in LED.items():
        v = _int(mon.cmd(f"sysbus ReadDoubleWord {odr:#x}"))
        out[n] = None if v is None else (v >> pino) & 1
    return out


def tentar(renode: list[str], ajuda: str, nome: str, repl: str, elfs: dict[str, Path], passos: int) -> dict:
    rel: dict = {"variante": nome}
    ficheiro = TRABALHO / f"{nome}.repl"
    ficheiro.write_text(repl)
    porta = tr.porta_livre()
    sem_janela = "--disable-gui" if "--disable-gui" in ajuda else "--disable-xwt"
    registo = open(TRABALHO / f"renode-{nome}.log", "w")
    proc = subprocess.Popen(renode + [sem_janela, "-P", str(porta)], stdout=registo, stderr=subprocess.STDOUT)
    try:
        mon = tr.Monitor(porta)
        mon.cmd("mach create")
        r = mon.cmd(f"machine LoadPlatformDescription @{ficheiro}")
        rel["plataforma"] = r[:400]
        if "error" in r.lower() or "could not" in r.lower() or "exception" in r.lower():
            rel["erro"] = "a plataforma não carregou"
            mon.cmd("quit")
            return rel
        rel["cpus"] = mon.cmd("sysbus GetCPUs")[:300]
        rel["carregar_cm7"] = mon.cmd(f"sysbus LoadELF @{elfs['cm7']}")[:300]
        # O LoadELF põe o PC/VTOR do CPU indicado (o 3.º argumento); se a forma não servir,
        # tenta-se a seguinte e fica registado o que respondeu.
        for forma in (f"sysbus LoadELF @{elfs['cm4']} false cpu2", f"sysbus LoadELF @{elfs['cm4']} false sysbus.cpu2"):
            r = mon.cmd(forma)
            rel.setdefault("carregar_cm4", []).append(f"{forma.split('@')[0]}… → {r[:200]}")
            if not ("error" in r.lower() or "could not" in r.lower() or "exception" in r.lower()):
                break
        rel["vtor_cm4"] = mon.cmd("cpu2 VectorTableOffset 0x08100000")[:200]
        rel["pc_inicial"] = {"cm7": mon.cmd("cpu PC")[:60], "cm4": mon.cmd("cpu2 PC")[:60]}
        rel["systick_freq"] = {"cm7": mon.cmd("sysbus.nvic Frequency 480000000")[:120], "cm4": mon.cmd("sysbus.nvic2 Frequency 240000000")[:120]}

        print(f"== [{nome}] {passos} passos de 1 ms")
        mudancas = {"cm7": [], "cm4": []}
        ultimo = {"cm7": None, "cm4": None}
        t_passos = []
        for k in range(passos):
            a = time.monotonic()
            mon.cmd('emulation RunFor "00:00:00.001"')
            estado = leds(mon)
            t_passos.append(time.monotonic() - a)
            for n, e in estado.items():
                if e != ultimo[n]:
                    mudancas[n].append(round((k + 1) * 1e-3, 3))
                    ultimo[n] = e
        rel["passo_medio_ms"] = round(1000 * sum(t_passos) / len(t_passos), 3)
        rel["passo_max_ms"] = round(1000 * max(t_passos), 3)
        rel["led_mudancas_s"] = {n: v[:12] for n, v in mudancas.items()}
        for n, v in mudancas.items():
            if len(v) >= 3:
                rel.setdefault("led_meio_periodo_ms", {})[n] = round(1000 * (v[-1] - v[1]) / (len(v) - 2), 1)
        rel["diag"] = ler_diag(mon)
        rel["pc_final"] = {"cm7": mon.cmd("cpu PC")[:60], "cm4": mon.cmd("cpu2 PC")[:60]}
        mon.cmd("quit")
    except Exception as e:  # noqa: BLE001 — o relatório guarda o que correu mal
        rel.setdefault("erro", f"{type(e).__name__}: {e}")
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        registo.close()
    return rel


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sem-compilar", action="store_true")
    ap.add_argument("--elf-cm7", type=Path)
    ap.add_argument("--elf-cm4", type=Path)
    ap.add_argument("--passos", type=int, default=1000)
    ap.add_argument("--variante", choices=list(VARIANTES), help="só esta variante da .repl")
    args = ap.parse_args()
    TRABALHO.mkdir(parents=True, exist_ok=True)
    rel: dict = {"mac": platform.platform(), "data": time.strftime("%Y-%m-%d %H:%M")}
    renode = tr.encontrar_renode()
    if renode is None:
        print("Não encontrei o Renode (ver scripts/teste-renode/LEIA-ME.md).")
        return 1
    ajuda = subprocess.run(renode + ["--help"], capture_output=True, text=True, timeout=120, check=False).stdout
    rel["versao"] = (subprocess.run(renode + ["--version"], capture_output=True, text=True, timeout=120, check=False).stdout.strip().splitlines() or ["?"])[0]
    if args.sem_compilar:
        if not (args.elf_cm7 and args.elf_cm4):
            sys.exit("Com --sem-compilar dá --elf-cm7 e --elf-cm4")
        elfs = {"cm7": args.elf_cm7, "cm4": args.elf_cm4}
    else:
        elfs = compilar()
    rel["variantes"] = []
    for nome, repl in VARIANTES.items():
        if args.variante and nome != args.variante:
            continue
        r = tentar(renode, ajuda, nome, repl, elfs, args.passos)
        rel["variantes"].append(r)
        d = r.get("diag", {})
        ok = all(d.get(n, {}).get("systick") for n in ("cm7", "cm4")) and d["cm7"].get("cpuid") != d["cm4"].get("cpuid")
        print(f"   {nome}: {'OS DOIS NÚCLEOS CORREM' if ok else r.get('erro') or 'não ficou bem (ver relatório)'}")
        if ok and not args.variante:
            break
    (TRABALHO / "relatorio.json").write_text(json.dumps(rel, ensure_ascii=False, indent=1))
    print(f"\nRelatório: {TRABALHO / 'relatorio.json'} (registos do Renode em {TRABALHO}/renode-*.log)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
