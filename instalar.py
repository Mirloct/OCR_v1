"""Instala la app en un entorno propio (.venv). Uso: python instalar.py"""
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV = ROOT / ".venv"
VENV_PYTHON = VENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
MARKER = VENV / "instalado.txt"
SUPPORTED = "import sys; sys.exit(not (3, 10) <= sys.version_info[:2] <= (3, 13))"


def fingerprint():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    return hashlib.sha256("\n".join(text.split()).encode()).hexdigest()


def installed():
    """Falso también si cambió requirements.txt desde la última instalación."""
    return VENV_PYTHON.exists() and MARKER.exists() and MARKER.read_text(encoding="ascii").strip() == fingerprint()


def find_python():
    """El intérprete actual si sirve; si no, busca uno 3.10-3.13 (lanzador 'py', PATH o Anaconda)."""
    candidates = [[sys.executable]]
    candidates += [["py", f"-{v}"] for v in ("3.12", "3.11", "3.13", "3.10")]
    candidates += [["python"], ["python3"]]
    for base in ("USERPROFILE", "LOCALAPPDATA", "ProgramData"):
        if os.environ.get(base):
            candidates.append([os.path.join(os.environ[base], "anaconda3", "python.exe")])
    for cmd in candidates:
        if (shutil.which(cmd[0]) or os.path.isfile(cmd[0])) and \
                subprocess.run(cmd + ["-c", SUPPORTED], capture_output=True).returncode == 0:
            return cmd
    return None


def install():
    python = find_python()
    if python is None:
        print("No se encontró Python 3.10 a 3.13. Instálalo desde python.org y vuelve a ejecutar.")
        return False
    print("Usando", " ".join(python))
    try:
        if not VENV_PYTHON.exists():
            subprocess.check_call(python + ["-m", "venv", str(VENV)])
        pip = [str(VENV_PYTHON), "-m", "pip", "install"]
        subprocess.call(pip + ["--upgrade", "pip"])  # si falla, se sigue con el pip incluido
        subprocess.check_call(pip + ["-r", str(ROOT / "requirements.txt")])
    except (subprocess.CalledProcessError, OSError) as e:
        print(f"\nFalló la instalación: {e}\nSi estás tras un proxy corporativo, configura pip y reintenta.")
        return False
    print("Descargando los modelos (solo la primera vez)...")
    code = "import sys; from app.engines import download_models; sys.exit(bool(download_models()))"
    if subprocess.call([str(VENV_PYTHON), "-c", code], cwd=str(ROOT)):
        print("Aviso: faltan modelos. Revisa la conexión y vuelve a ejecutar: python instalar.py")
    else:
        MARKER.write_text(fingerprint() + "\n", encoding="ascii")
    print("\nInstalación terminada.")
    return True


def pause():
    """Mantiene visible la ventana cuando se abre con doble clic."""
    if sys.stdin and sys.stdin.isatty():
        try:
            input("Pulsa Enter para cerrar...")
        except (EOFError, KeyboardInterrupt):
            pass


if __name__ == "__main__":
    ok = install()
    pause()
    sys.exit(0 if ok else 1)
