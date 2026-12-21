#!/usr/bin/env python3
"""Instala los modelos de simagen: los descarga de Hugging Face (si no están ya) y los convierte a GGUF
(SD-Turbo en f16 y SDXL-Turbo en q8_0, que ocupan menos y cargan más rápido).

    python3 instalar.py                       # todo en ./modelos
    python3 instalar.py --modelos /srv/simagen/modelos --solo sd-turbo

Lo descargado se queda en <modelos>/originales por si hay que volver a convertirlo; se puede borrar.
"""

import argparse
import shutil
import sys
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parent
sys.path.insert(0, str(RAIZ))

from api.motor import AMPLIADOR, CATALOGO, convertir  # noqa: E402


HF = "https://huggingface.co"
ORIGENES = {
    "sd-turbo": f"{HF}/stabilityai/sd-turbo/resolve/main/sd_turbo.safetensors",
    "sdxl-turbo": f"{HF}/stabilityai/sdxl-turbo/resolve/main/sd_xl_turbo_1.0_fp16.safetensors",
}
PESOS_AMPLIADOR = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesr-general-x4v3.pth"
EXTRAS = {
    "taesd.safetensors": f"{HF}/madebyollin/taesd/resolve/main/diffusion_pytorch_model.safetensors",
    "taesdxl.safetensors": f"{HF}/madebyollin/taesdxl/resolve/main/diffusion_pytorch_model.safetensors",
    "nsfw/model.onnx": f"{HF}/AdamCodd/vit-base-nsfw-detector/resolve/main/onnx/model_quantized.onnx",
}


def descargar(url, destino):
    destino.parent.mkdir(parents=True, exist_ok=True)
    if destino.is_file() and destino.stat().st_size > 0:
        return
    print(f"↓ {destino.name}", flush=True)
    temporal = destino.with_name(destino.name + ".parte")
    with urllib.request.urlopen(url, timeout=60) as r, open(temporal, "wb") as f:
        shutil.copyfileobj(r, f, 1 << 20)
    temporal.replace(destino)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--modelos", default=str(RAIZ / "modelos"))
    p.add_argument("--sd", default=str(RAIZ / "motor" / "bin" / "sd-cli"), help="el ejecutable sd-cli")
    p.add_argument("--solo", choices=list(CATALOGO), action="append", help="instala solo este modelo (se puede repetir)")
    args = p.parse_args()
    dir_modelos = Path(args.modelos)
    originales = dir_modelos / "originales"
    if not Path(args.sd).is_file():
        sys.exit(f"Falta sd-cli en {args.sd}: compila el motor primero (motor/compilar.sh).")

    for destino, url in EXTRAS.items():
        local = originales / destino
        descargar(url, local)
        final = dir_modelos / destino
        final.parent.mkdir(parents=True, exist_ok=True)
        if not final.is_file():
            shutil.copy2(local, final)

    if not (dir_modelos / AMPLIADOR).is_file():
        pesos = originales / "realesr-general-x4v3.pth"
        descargar(PESOS_AMPLIADOR, pesos)
        try:
            from herramientas.ampliador_onnx import construir
        except ImportError:
            sys.exit("Para preparar el ampliador hace falta el paquete «onnx» (solo esta vez): pip install onnx")
        construir(pesos, dir_modelos / AMPLIADOR)
        print("✓ ampliador ×4 (ONNX)", flush=True)

    for clave in args.solo or CATALOGO:
        m = CATALOGO[clave]
        final = dir_modelos / m["archivo"]
        if final.is_file():
            print(f"✓ {m['nombre']} ya está", flush=True)
            continue
        origen = originales / ORIGENES[clave].rsplit("/", 1)[1]
        descargar(ORIGENES[clave], origen)
        print(f"⚙ {m['nombre']}: convirtiendo a {m['tipo']}…", flush=True)
        convertir(args.sd, origen, final, m["tipo"])
        print(f"✓ {m['nombre']} → {final.name} ({final.stat().st_size / 2**30:.1f} GB)", flush=True)
    print("Listo.")


if __name__ == "__main__":
    main()
