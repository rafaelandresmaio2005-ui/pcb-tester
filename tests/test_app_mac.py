"""Arranque de dentro do PCBSim.app (app_mac.py)."""

import os


def test_python_m_pcbsim_de_dentro_da_app_prepara_o_ambiente(monkeypatch, tmp_path):
    """No Terminal, `PCBSim -m pcbsim` tem de largar o PYTHONHOME e usar as ferramentas da app."""
    import runpy

    from pcbsim import app_mac, cli

    exe = tmp_path / "PCBSim.app" / "Contents" / "MacOS" / "PCBSim"
    pio = tmp_path / "PCBSim.app" / "Contents" / "Resources" / "ferramentas" / "bin" / "pio"
    for f in (exe, pio):
        f.parent.mkdir(parents=True)
        f.write_text("")
    monkeypatch.setattr(app_mac.sys, "executable", str(exe))
    monkeypatch.setenv("PYTHONHOME", "/app/python")
    monkeypatch.setenv("PCBSIM_PIO", "")
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(cli, "main", lambda: (_ for _ in ()).throw(SystemExit(7)))
    for v in ("PCBSIM_QEMU", "PCBSIM_ARDUINO_CLI", "PCBSIM_NGSPICE", "PCBSIM_NGSPICE_CM", "SPICE_SCRIPTS"):
        monkeypatch.setenv(v, os.environ.get(v, ""))
    try:
        runpy.run_module("pcbsim", run_name="__main__")
    except SystemExit as e:
        assert e.code == 7
    assert "PYTHONHOME" not in os.environ and os.environ["PCBSIM_PIO"] == str(pio.resolve())
