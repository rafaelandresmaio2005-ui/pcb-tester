"""A porta série do ESP32-S3: a ROM escreve na UART0 e no USB, e cada linha mostra-se uma vez."""

from pcbsim import qemu


def _runner(usb):
    vistas = []
    r = qemu.QemuRunner("x.bin", familia="esp32s3", on_serial=vistas.append, qemu="/bin/true")
    r.usb = usb
    return r, vistas


def test_linhas_nas_duas_portas_mostram_se_uma_vez():
    r, vistas = _runner(True)
    for usb, linha in ((False, b"ESP-ROM\r"), (True, b"ESP-ROM\r"), (True, b"Build"), (False, b"Build"), (False, b"ola"), (False, b"ola"), (True, b"so usb"),
                       (False, b""), (True, b"")):
        r._linha(usb, linha)
    assert vistas == ["ESP-ROM", "Build", "ola", "ola", "so usb", "", ""]  # o firmware pode repetir a mesma linha


def test_sem_usb_nada_se_tira():
    r, vistas = _runner(False)
    for _ in range(2):
        r._linha(False, b"x")
    assert vistas == ["x", "x"]
