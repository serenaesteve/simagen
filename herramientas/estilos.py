#!/usr/bin/env python3
"""Genera las miniaturas de los estilos (web/estilos/<estilo>.webp): el mismo zorro en cada estilo,
con el modelo local. Se lanza una vez, o al añadir un estilo.

    python3 herramientas/estilos.py [--modelo sd-turbo]
"""

import argparse
import io
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

from PIL import Image  # noqa: E402

from api import ia  # noqa: E402
from api.motor import Motor  # noqa: E402

TEMA = "a red fox sitting in a meadow with wildflowers, looking at the viewer"

if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--modelo", default="sd-turbo")
    p.add_argument("--solo", nargs="*")
    args = p.parse_args()
    destino = RAIZ / "web" / "estilos"
    destino.mkdir(exist_ok=True)
    motor = Motor()
    for estilo in args.solo or ia.ESTILOS:
        png = motor.generar(args.modelo, ia.componer(TEMA, estilo), 512, 512, 4, 11)
        im = Image.open(io.BytesIO(png)).convert("RGB").resize((160, 160), Image.LANCZOS)
        im.save(destino / f"{estilo}.webp", "WEBP", quality=82, method=6)
        print(f"✓ {estilo}", flush=True)
