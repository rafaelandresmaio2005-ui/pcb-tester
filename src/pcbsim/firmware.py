"""Compilação do firmware do MCU (PlatformIO ou sketch do Arduino com o arduino-cli) e
preparação da imagem de flash."""

from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

FLASH_SIZE = 4 * 1024 * 1024


class FirmwareError(RuntimeError):
    pass


@dataclass
class Build:
    env: str
    elf: Path
    app_bin: Path
    images: list[tuple[int, Path]]  # (offset, ficheiro), incluindo a aplicação


def find_pio() -> str:
    env = os.environ.get("PCBSIM_PIO")
    if env and Path(env).exists():
        return env
    # Primeiro o pio do mesmo ambiente Python (venv), depois o do PATH.
    for name in ("pio", "platformio"):
        local = Path(sys.executable).parent / name
        if local.exists():
            return str(local)
    for name in ("pio", "platformio"):
        found = shutil.which(name)
        if found:
            return found
    home = Path.home() / ".platformio" / "penv" / "bin" / "pio"
    if home.exists():
        return str(home)
    raise FirmwareError(
        "PlatformIO não encontrado. Instala com `pip install platformio` "
        "ou define PCBSIM_PIO com o caminho do executável `pio`."
    )


def _lista(valor: str) -> list[str]:
    """Uma lista do platformio.ini: separada por vírgulas ou uma por linha, com comentários (`; ...`) no fim."""
    return [x.strip() for linha in valor.splitlines() for x in re.sub(r"(^|\s);.*$", "", linha).split(",") if x.strip()]


def _ler_ini(project: Path) -> configparser.ConfigParser:
    """O platformio.ini do projeto, com os ficheiros do `extra_configs` dele."""
    ini = project / "platformio.ini"
    if not ini.exists():
        raise FirmwareError(f"{project} não tem platformio.ini")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        cp.read(ini, encoding="utf-8")
        for padrao in _lista(cp.get("platformio", "extra_configs", fallback="")):
            cp.read(sorted(project.glob(padrao)) if not Path(padrao).is_absolute() else [padrao], encoding="utf-8")
    except (configparser.Error, UnicodeDecodeError, ValueError) as e:
        raise FirmwareError(f"não consigo ler o platformio.ini de {project}: {e}") from None
    return cp


def _envs(cp: configparser.ConfigParser) -> list[str]:
    return [s[4:] for s in cp.sections() if s.startswith("env:")]


RE_ERRO_COMPILADOR = re.compile(r"^(?P<f>[^\s:][^:]*):(?P<l>\d+):(?:\d+:)?\s*(?:fatal )?error:\s*(?P<m>.+)$", re.M)
RE_ERRO_LIGACAO = re.compile(r"undefined reference to .+$|multiple definition of .+$|^Error: .+$", re.M)


def _falha_compilacao(texto: str) -> FirmwareError:
    """O erro da compilação: na primeira linha (a que a janela mostra), o primeiro erro do
    compilador; a seguir, o fim da saída."""
    m = RE_ERRO_COMPILADOR.search(texto)
    if m:
        motivo = f"{Path(m['f']).name}, linha {m['l']}: {m['m'].strip()}"
    else:
        m = RE_ERRO_LIGACAO.search(texto)
        motivo = m.group(0).strip() if m else "vê a saída no monitor série"
    fim = "\n".join(texto.strip().splitlines()[-30:])
    return FirmwareError(f"a compilação falhou: {motivo}\n{fim}")


def default_env(project: Path) -> str:
    """O env que o PlatformIO compila por omissão: o primeiro do `default_envs` ou o primeiro do ficheiro."""
    cp = _ler_ini(project)
    escolhidos = _lista(cp.get("platformio", "default_envs", fallback=""))
    if not escolhidos and not _envs(cp):
        raise FirmwareError("platformio.ini sem nenhuma secção [env:...]")
    return (escolhidos or _envs(cp))[0]


def envs_por_nucleo(project: Path, env: str | None = None) -> tuple[str, str | None]:
    """Num projeto de dois núcleos (STM32H745/H747): (env do Cortex-M7, env do Cortex-M4).
    O do M4 é o [env:...] cujo nome acaba em cm4/m4 (cm4, nucleo_cm4, h745_CM4...); o do
    M7 é o `env` dado, o que acaba em cm7/m7 ou o primeiro dos outros. Sem env do M4: None."""
    envs = _envs(_ler_ini(project))
    m4 = [e for e in envs if re.search(r"(^|[_-])c?m4$", e, re.I)]
    resto = [e for e in envs if e not in m4]
    m7 = env or next((e for e in resto if re.search(r"(^|[_-])c?m7$", e, re.I)), None) or (resto[0] if resto else default_env(project))
    return m7, (m4[0] if m4 else None)


def _correr(cmd: list[str], saida=None, env: dict | None = None) -> tuple[int, str]:
    """Corre um comando e devolve (código, saída). Com `saida`, passa-lhe cada linha à
    medida que sai (a compilação aparece na janela); se `saida` levantar uma exceção
    (compilação cancelada), o comando é parado."""
    if saida is None:
        r = subprocess.run(cmd, capture_output=True, text=True, env=env)
        return r.returncode, r.stdout + r.stderr
    from collections import deque

    cauda: deque[str] = deque(maxlen=200)
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", env=env)
    try:
        for linha in p.stdout:
            linha = linha.rstrip("\n")
            cauda.append(linha)
            saida(linha)
        return p.wait(), "\n".join(cauda)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()


def build(project: str | os.PathLike, env: str | None = None, log=print, saida=None, pasta: str | os.PathLike | None = None) -> Build:
    """Compila com o PlatformIO. Com `pasta`, o PlatformIO trabalha lá (PLATFORMIO_WORKSPACE_DIR:
    compilação e bibliotecas) e não escreve o `.pio` na pasta do firmware, que pode ser só
    de leitura."""
    project = Path(project).resolve()
    env = env or default_env(project)
    pio = find_pio()
    ambiente = None
    if pasta is not None:
        pasta = Path(pasta).resolve()
        pasta.mkdir(parents=True, exist_ok=True)
        ambiente = {**os.environ, "PLATFORMIO_WORKSPACE_DIR": str(pasta)}
    log(f"A compilar {project.name} (env {env}) com o PlatformIO...")
    codigo, texto = _correr([pio, "run", "-d", str(project), "-e", env], saida, ambiente)
    if codigo != 0:
        raise _falha_compilacao(texto)

    r = subprocess.run(
        [pio, "project", "metadata", "-d", str(project), "-e", env, "--json-output"],
        capture_output=True,
        text=True,
        env=ambiente,
    )
    if r.returncode != 0:
        raise FirmwareError(f"não consegui ler os metadados do PlatformIO: {r.stderr.strip()}")
    return _build_from_metadata(_last_json(r.stdout), env)


def _last_json(text: str) -> dict:
    # O PlatformIO por vezes escreve avisos antes do JSON.
    start = text.find("{")
    if start < 0:
        raise FirmwareError("o PlatformIO não devolveu JSON")
    return json.loads(text[start:])


def _build_from_metadata(meta: dict, env: str) -> Build:
    data = meta.get(env) or next(iter(meta.values()))
    elf = Path(data["prog_path"])
    app_bin = elf.with_suffix(".bin")
    extra = data.get("extra", {})
    images = [(int(img["offset"], 0), Path(img["path"])) for img in extra.get("flash_images", [])]
    app_off = int(extra.get("application_offset", "0x10000"), 0)
    images.append((app_off, app_bin))
    for _, p in images:
        if not p.exists():
            raise FirmwareError(f"falta o ficheiro {p} depois da compilação")
    return Build(env=env, elf=elf, app_bin=app_bin, images=sorted(images))


def flash_size(images: list[tuple[int, Path]]) -> int:
    """Tamanho da flash escrito no cabeçalho do bootloader (o ESP-IDF recusa uma flash
    menor do que esse). Sem cabeçalho, 4 MB."""
    for _, path in sorted(images):
        head = Path(path).read_bytes()[:4]
        if len(head) == 4 and head[0] == 0xE9:
            return {0: 1, 1: 2, 2: 4, 3: 8, 4: 16}.get(head[3] >> 4, 4) * 1024 * 1024
    return FLASH_SIZE


def merge_flash(images: list[tuple[int, Path]], out: str | os.PathLike, size: int | None = None) -> Path:
    """Junta bootloader, tabela de partições e aplicação numa imagem de flash
    completa (o QEMU precisa de uma flash com 2, 4, 8 ou 16 MB)."""
    size = size or max(FLASH_SIZE, flash_size(images))
    flash = bytearray(b"\xff" * size)
    for off, path in sorted(images):
        data = Path(path).read_bytes()
        if off + len(data) > size:
            raise FirmwareError(f"{path.name} não cabe na flash de {size // 1024 // 1024} MB")
        flash[off : off + len(data)] = data
    out = Path(out)
    out.write_bytes(bytes(flash))
    return out


# --- sketches do Arduino (arduino-cli) -------------------------------------------------

# Placa por omissão de cada família. No ESP32-S3, com o USB CDC on boot como num
# ESP32-S3 com USB nativo (o QEMU do pcbsim tem o USB-Serial-JTAG).
FQBN_POR_FAMILIA = {
    "esp32": "esp32:esp32:esp32",
    "esp32s3": "esp32:esp32:esp32s3:CDCOnBoot=cdc,FlashSize=8M,PSRAM=disabled",
}


def e_sketch(pasta: str | os.PathLike) -> bool:
    """Pasta de um sketch do Arduino: tem um .ino com o nome da pasta."""
    p = Path(pasta)
    return p.is_dir() and (p / f"{p.name}.ino").exists()


def e_projeto(pasta: str | os.PathLike | None) -> bool:
    """Pasta com um firmware que o pcbsim sabe compilar: um projeto do PlatformIO ou um sketch do Arduino."""
    return pasta is not None and ((Path(pasta) / "platformio.ini").exists() or e_sketch(pasta))


_NAO_SAO_PROJETOS = {".pio", ".pcbsim", "libdeps", "lib", "libraries", "managed_components", "node_modules", "examples", "exemplos"}


def procurar(pasta: Path) -> list[Path]:
    """Os firmwares de uma pasta de projeto, o mais provável primeiro: `firmware/`, a própria pasta e depois os
    menos fundos (fora os das bibliotecas). Com um platformio.ini, os sketches do Arduino não contam."""
    def fora(p: Path) -> bool:
        return bool(_NAO_SAO_PROJETOS & set(p.relative_to(pasta).parts))

    def ordem(p: Path) -> tuple:
        return (p not in (pasta / "firmware", pasta), p == pasta, len(p.parts), str(p).lower())

    pio = {f.parent for f in pasta.rglob("platformio.ini") if not fora(f.parent)}
    if (pasta / "platformio.ini").exists():  # os outros são exemplos ou partes deste projeto
        pio = {p for p in pio if p in (pasta, pasta / "firmware")}
    return sorted(pio or {f.parent for f in pasta.rglob("*.ino") if f.stem == f.parent.name and not fora(f.parent)}, key=ordem)


def find_arduino_cli() -> str:
    env = os.environ.get("PCBSIM_ARDUINO_CLI")
    if env and Path(env).exists():
        return env
    for c in (shutil.which("arduino-cli"), "/opt/homebrew/bin/arduino-cli", "/usr/local/bin/arduino-cli"):
        if c and Path(c).exists():
            return c
    raise FirmwareError("arduino-cli não encontrado. Instala com `brew install arduino-cli` e o core esp32 "
                        "(`arduino-cli core install esp32:esp32`), ou define PCBSIM_ARDUINO_CLI.")


URL_CORE_ESP32 = "https://espressif.github.io/arduino-esp32/package_esp32_index.json"


def garantir_core_arduino(log=print, saida=None) -> None:
    """Instala o core esp32 do arduino-cli se faltar (só na primeira vez, uns minutos)."""
    cli = find_arduino_cli()
    r = subprocess.run([cli, "core", "list"], capture_output=True, text=True)
    if any(linha.split()[:1] == ["esp32:esp32"] for linha in r.stdout.splitlines()):
        return
    log("A instalar o core esp32 do Arduino (só da primeira vez; pode demorar alguns minutos)...")
    for passo in (["core", "update-index"], ["core", "install", "esp32:esp32"]):
        codigo, texto = _correr([cli, *passo, "--additional-urls", URL_CORE_ESP32], saida or log)
        if codigo != 0:
            raise FirmwareError("não consegui instalar o core esp32 do arduino-cli:\n" + "\n".join(texto.splitlines()[-15:]))


def fqbn_para_simular(fqbn: str | None, familia: str, usb: bool = False) -> tuple[str, list[str]]:
    """FQBN a usar (o do .pcb_sim ou o da família) e notas sobre o que se mudou. Sem o
    USB-Serial-JTAG no QEMU (`usb`), o Serial do S3 passa para a UART0."""
    notas = []
    fqbn = fqbn or FQBN_POR_FAMILIA.get(familia, FQBN_POR_FAMILIA["esp32"])
    if familia == "esp32s3" and "CDCOnBoot=cdc" in fqbn and not usb:
        fqbn = fqbn.replace("CDCOnBoot=cdc", "CDCOnBoot=default")
        notas.append("USB CDC on boot desligado para a simulação: este QEMU não tem o USB-Serial-JTAG "
                     "(pcbsim instalar-qemu --compilar), e o Serial passa para a UART0.")
    return fqbn, notas


def build_arduino(sketch: str | os.PathLike, fqbn: str, out_dir: str | os.PathLike, log=print, saida=None) -> Path:
    """Compila o sketch com o arduino-cli para `out_dir` (nada se escreve na pasta do sketch) e
    devolve a imagem de flash completa (.merged.bin)."""
    sketch, out = Path(sketch).resolve(), Path(out_dir).resolve()
    cli = find_arduino_cli()
    log(f"A compilar {sketch.name} ({fqbn}) com o arduino-cli...")
    codigo, texto = _correr([cli, "compile", "-b", fqbn, "--build-path", str(out), str(sketch)], saida)
    if codigo != 0:
        raise _falha_compilacao(texto)
    merged = out / f"{sketch.name}.ino.merged.bin"
    if merged.exists():
        return merged
    # Cores antigos sem .merged.bin: junta-se aqui (bootloader no 0x0 no S3, 0x1000 no ESP32).
    boot = out / f"{sketch.name}.ino.bootloader.bin"
    off_boot = 0x0 if "esp32s3" in fqbn else 0x1000
    imgs = [(off_boot, boot), (0x8000, out / f"{sketch.name}.ino.partitions.bin"), (0x10000, out / f"{sketch.name}.ino.bin")]
    if (out / "boot_app0.bin").exists():
        imgs.append((0xE000, out / "boot_app0.bin"))
    for _, p in imgs:
        if not p.exists():
            raise FirmwareError(f"falta o ficheiro {p} depois da compilação")
    return merge_flash(imgs, out / "flash.bin")
