"""Abre la app (instala la primera vez). Uso: python iniciar.py [--carpeta RUTA --salida archivo.xlsx]"""
import subprocess
import sys
from pathlib import Path

import instalar


def main(args):
    if Path(sys.prefix).resolve() == instalar.VENV.resolve():  # ya dentro del entorno
        from app.server import main as serve
        serve(args)
        return 0
    if not instalar.installed() and not instalar.install():
        if not instalar.VENV_PYTHON.exists():
            return 1
        print("Se abre la app con lo que ya está instalado; algún motor puede salir apagado.")
    # no se cambia de carpeta: las rutas relativas de --carpeta y --salida siguen valiendo
    return subprocess.call([str(instalar.VENV_PYTHON), str(Path(__file__).resolve())] + args)


if __name__ == "__main__":
    inside = Path(sys.prefix).resolve() == instalar.VENV.resolve()
    try:
        code = main(sys.argv[1:])
    except KeyboardInterrupt:
        code = 0
    if code and not inside:
        instalar.pause()
    sys.exit(code)
