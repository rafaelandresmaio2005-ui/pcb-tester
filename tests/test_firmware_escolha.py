"""Que esquemático, que firmware e que env se usam (sem compilar), e com que código sai o `simular`."""

import shutil
from pathlib import Path

import pytest

from pcbsim import cli, espaco, firmware, kicad
from pcbsim.projeto_sim import ConfigSim

EX = Path(__file__).resolve().parent.parent / "examples"


def _ini(pasta: Path, texto: str = "[env:um]\n") -> Path:
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "platformio.ini").write_text(texto, encoding="utf-8")
    return pasta


@pytest.mark.parametrize("default_envs", ["dois", "dois, um", "\n    dois\n    um", "\n    dois ; a placa nova\n    um", "\n    ; comentário\n    dois"])
def test_default_envs(tmp_path, default_envs):
    p = _ini(tmp_path, f"[platformio]\ndefault_envs = {default_envs}\n[env:um]\n[env:dois]\n")
    assert firmware.default_env(p) == "dois"


def test_envs_do_extra_configs(tmp_path):
    p = _ini(tmp_path, "[platformio]\nextra_configs = placas/*.ini\n")
    (p / "placas").mkdir()
    (p / "placas" / "a.ini").write_text("[env:de_fora]\n", encoding="utf-8")
    assert firmware.default_env(p) == "de_fora"
    (p / "placas" / "a.ini").unlink()
    with pytest.raises(firmware.FirmwareError, match="nenhuma secção"):
        firmware.default_env(p)


def test_procurar_o_firmware_mais_provavel(tmp_path):
    (tmp_path / "placa.kicad_sch").write_text("(kicad_sch)", encoding="utf-8")
    _ini(tmp_path / "a_teste" / "bancada")
    _ini(tmp_path / "zz")
    _ini(tmp_path / "zz" / ".pio" / "libdeps" / "x")
    _ini(tmp_path / "lib" / "outra")
    assert firmware.procurar(tmp_path) == [tmp_path / "zz", tmp_path / "a_teste" / "bancada"]
    notas = []
    assert cli.find_project(tmp_path, notas=notas)[1] == tmp_path / "zz"
    assert len(notas) == 1 and "vários firmwares" in notas[0] and "a_teste/bancada" in notas[0]
    _ini(tmp_path / "firmware")  # o sítio habitual: não há dúvida
    notas = []
    assert cli.find_project(tmp_path, notas=notas)[1] == tmp_path / "firmware" and not notas


def test_folhas_do_esquematico(tmp_path):
    folha = lambda n: f'(sheet (property "Sheetfile" "{n}"))'  # noqa: E731
    (tmp_path / "z_raiz.kicad_sch").write_text(f"(kicad_sch {folha('a.kicad_sch')})", encoding="utf-8")
    (tmp_path / "a.kicad_sch").write_text(f"(kicad_sch {folha('sub/b.kicad_sch')} {folha('sub/../a.kicad_sch')})", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.kicad_sch").write_text('(kicad_sch (sheet (property "Sheet file" "nao-ha.kicad_sch")))', encoding="utf-8")
    nomes = [f.relative_to(tmp_path).as_posix() for f in kicad.folhas(tmp_path / "z_raiz.kicad_sch")]
    assert nomes == ["z_raiz.kicad_sch", "a.kicad_sch", "sub/b.kicad_sch", "sub/nao-ha.kicad_sch"]
    notas = []  # sem .kicad_pro: a raiz é a que não é folha de nenhuma
    assert cli.find_project(tmp_path, False, notas)[0].name == "z_raiz.kicad_sch" and not notas
    (tmp_path / "outro.kicad_sch").write_text("(kicad_sch)", encoding="utf-8")
    cli.find_project(tmp_path, False, notas)
    assert len(notas) == 1 and "vários esquemáticos" in notas[0]


def test_escolher_firmware(tmp_path):
    fw = _ini(tmp_path / "fw")
    cfg = ConfigSim(nome="x", caminho=tmp_path / "x.pcb_sim")
    assert cli.escolher_firmware(cfg, fw) == (None, fw)
    assert cli.escolher_firmware(cfg, None) == (None, None)
    cfg.flash = "nada.bin"
    with pytest.raises(firmware.FirmwareError, match="nada.bin"):
        cli.escolher_firmware(cfg, fw)
    with pytest.raises(firmware.FirmwareError, match="outra.bin"):
        cli.escolher_firmware(cfg, fw, "outra.bin")
    (tmp_path / "nada.bin").write_bytes(b"x")
    assert cli.escolher_firmware(cfg, fw) == (tmp_path / "nada.bin", None)
    cfg.flash, cfg.firmware = "", "nao-ha"
    with pytest.raises(firmware.FirmwareError, match="nao-ha"):
        cli.escolher_firmware(cfg, None)


def test_importar_diz_que_firmware_escolheu(tmp_path, monkeypatch):
    monkeypatch.setenv("PCBSIM_ESPACO", str(tmp_path / "placas"))
    d = tmp_path / "blink"
    shutil.copytree(EX / "blink", d, ignore=shutil.ignore_patterns(".pcbsim", "firmware", "*.pcb_sim"))
    _ini(d / "um")
    _ini(d / "dois")
    esp, notas = espaco.Espaco.carregar(), []
    p = esp.importar_kicad(d, analisar=False, notas=notas)
    assert len(notas) == 1 and "usei o dois" in notas[0]
    assert "vários firmwares" in Path(p["placas"][0]["pcb_sim"]).read_text(encoding="utf-8")
    notas = []
    esp.importar_kicad(d, firmware=d / "um", analisar=False, notas=notas)
    assert not notas


def test_simular_sai_com_erro_se_a_placa_nao_arranca(tmp_path, capsys):
    d = tmp_path / "blink"
    shutil.copytree(EX / "blink", d, ignore=shutil.ignore_patterns(".pcbsim"))
    pcb = next(d.glob("*.kicad_pcb"))
    texto = pcb.read_text(encoding="utf-8")
    pcb.write_text("\n".join(x for x in texto.splitlines() if not x.strip().startswith("(segment")), encoding="utf-8")
    codigo = cli.main(["simular", str(d), "--sem-interface", "--sem-kicad-cli", "--sem-firmware", "--duracao", "0.1"])
    err = capsys.readouterr().err
    assert codigo == 1 and "A placa não arranca" in err


def test_falha_da_compilacao_diz_o_erro_na_primeira_linha():
    saida = "Compiling a.o\n/x/src/main.cpp:57:1: error: 'isto' does not name a type\n" + "resto\n" * 40
    linhas = str(firmware._falha_compilacao(saida)).splitlines()
    assert linhas[0] == "a compilação falhou: main.cpp, linha 57: 'isto' does not name a type"
    assert linhas[-1] == "resto"
    assert "undefined reference to `f()'" in str(firmware._falha_compilacao("m.o: undefined reference to `f()'")).splitlines()[0]
