import sys

from . import app_mac
from .cli import main

# `PCBSim.app/Contents/MacOS/PCBSim -m pcbsim …` não passa pelo app_mac.main: sem isto, o PlatformIO
# do sistema herdava o PYTHONHOME do lançador e a compilação falhava.
if __name__ == "__main__":
    if app_mac.recursos() is not None:
        app_mac.preparar_ambiente()
    sys.exit(main())
