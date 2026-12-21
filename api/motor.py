"""El motor: stable-diffusion.cpp (sd-cli) en un proceso aparte para cada imagen.

Un proceso por imagen libera toda la memoria al terminar (el servidor la comparte con otras apps)
y se puede cortar en seco si alguien cancela. Mientras genera, se lee lo que escribe sd-cli para
saber por qué paso va, y la vista previa de cada paso para que la imagen se vaya «revelando» en la web.

Medido en el servidor (EPYC de 8 núcleos, sin GPU, 512×512, 4 pasos):
  · SD-Turbo:   ~5 s por paso; ~28 s en total con acabado rápido, ~45 s con el fino. 2,4 GB de RAM.
  · SDXL-Turbo: ~8,5 s por paso; ~43 s rápido, ~57 s fino. 3,3-4 GB de RAM.
  · El decodificador VAE completo tarda ~19 s; TAESD (el «acabado rápido»), ~2 s y casi no se nota.
  · La vista previa por proyección del espacio latente (64×64) no cuesta nada; con TAESD costaría
    ~2,5 s por paso, así que se usa la proyección: una imagen borrosa que se va aclarando.
"""

import os
import re
import signal
import subprocess
import tempfile
import threading
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
HILOS = int(os.environ.get("SIMAGEN_HILOS", "0")) or max(1, (os.cpu_count() or 4) - 2)


class ErrorMotor(Exception):
    pass


class Cancelado(Exception):
    pass


# El catálogo: lo que se puede usar si su archivo está en la carpeta de modelos.
# «cfg» 1.0 y pocos pasos: los modelos turbo están destilados para eso (no usan el negativo).
# SD-Turbo va en f16 (en q8_0 ocupa más, porque deja partes en f32, y no va más rápido); SDXL en q8_0.
# «por_paso»: segundos medidos, para la primera estimación de la web (luego se usa la media real).
# El retoque se hace siempre con SD-Turbo: SDXL-Turbo, con máscara, deja una mancha en vez de un objeto.
CATALOGO = {
    "sd-turbo": {
        "nombre": "SD-Turbo", "archivo": "sd_turbo.f16.gguf", "tipo": "f16", "taesd": "taesd.safetensors",
        "lado": 512, "pasos": 4, "pasos_max": 6, "cfg": 1.0, "metodo": "euler_a", "por_paso": 5.0,
        "texto": "Rápido. Bueno para probar ideas.", "licencia": "Stability AI Community License",
    },
    "sdxl-turbo": {
        "nombre": "SDXL-Turbo", "archivo": "sd_xl_turbo_1.0.q8_0.gguf", "tipo": "q8_0", "taesd": "taesdxl.safetensors",
        "lado": 512, "pasos": 4, "pasos_max": 6, "cfg": 1.0, "metodo": "euler_a", "por_paso": 8.5,
        "texto": "Más detalle y mejor composición. Tarda el doble.", "licencia": "Stability AI Community License",
    },
}
# Ampliador ×4: Real-ESRGAN «general x4v3» (SRVGGNetCompact, 1,2 M de parámetros, BSD-3) pasado a ONNX
# con herramientas/ampliador_onnx.py. Con onnxruntime amplía 512 → 2048 en ~2 s; el Real-ESRGAN grande
# (RRDB, 16,7 M) por sd-cli tardaba 260 s en este servidor y el resultado era prácticamente el mismo.
AMPLIADOR = "ampliador-x4.onnx"
FORMATOS = {"cuadrado": (1, 1), "horizontal": (3, 2), "vertical": (2, 3), "panoramico": (16, 9), "retrato": (9, 16)}


def medidas(modelo, formato):
    """El lado nativo del modelo repartido en el formato, en múltiplos de 64 y sin pasarse de píxeles."""
    lado = CATALOGO[modelo]["lado"]
    a, b = FORMATOS.get(formato, (1, 1))
    pixeles = lado * lado
    ancho = (pixeles * a / b) ** 0.5
    alto = pixeles / ancho
    return max(256, int(round(ancho / 64)) * 64), max(256, int(round(alto / 64)) * 64)


class Motor:
    def __init__(self, dir_modelos=None, binario=None):
        self.dir = Path(dir_modelos or os.environ.get("SIMAGEN_MODELOS") or RAIZ / "modelos")
        self.binario = Path(binario or os.environ.get("SIMAGEN_SD") or RAIZ / "motor" / "bin" / "sd-cli")
        self._ampliador = None
        self._cerrojo_ampliador = threading.Lock()

    def disponibles(self):
        salida = []
        for clave, m in CATALOGO.items():
            if (self.dir / m["archivo"]).is_file():
                salida.append({"id": clave, **{k: m[k] for k in ("nombre", "lado", "pasos", "pasos_max", "texto", "por_paso")}})
        return salida

    @property
    def listo(self):
        return self.binario.is_file() and bool(self.disponibles())

    @property
    def amplia(self):
        return (self.dir / AMPLIADOR).is_file()

    # ── generar ───────────────────────────────────────────────────────

    def generar(self, modelo, prompt, ancho, alto, pasos, semilla, inicial=None, mascara=None, fuerza=0.6,
                fino=False, al_paso=None, cancelado=None):
        """Devuelve los bytes PNG. `inicial` y `mascara` son rutas a PNG (imagen → imagen y retoque).
        `al_paso(paso, total, png_previa_o_None)` se llama en cada paso. Lanza Cancelado si `cancelado()`.
        Con `fino`, la imagen final sale del VAE completo (~17 s más); si no, de TAESD."""
        m = CATALOGO[modelo]
        with tempfile.TemporaryDirectory(prefix="simagen-") as tmp:
            salida = Path(tmp) / "salida.png"
            previa = Path(tmp) / "previa.png"
            args = [str(self.binario), "--model", str(self.dir / m["archivo"]),
                    "--prompt", prompt, "--width", str(ancho), "--height", str(alto),
                    "--steps", str(pasos), "--cfg-scale", str(m["cfg"]), "--sampling-method", m["metodo"],
                    "--seed", str(semilla), "--threads", str(HILOS), "--output", str(salida),
                    "--disable-image-metadata", "--preview", "proj", "--preview-path", str(previa),
                    "--preview-interval", "1"]
            if not fino and (self.dir / m["taesd"]).is_file():
                args += ["--taesd", str(self.dir / m["taesd"])]
            if inicial:
                args += ["--init-img", str(inicial), "--strength", f"{fuerza:.2f}"]
            if mascara:
                args += ["--mask", str(mascara)]
            self._ejecutar(args, pasos, previa, al_paso, cancelado)
            if not salida.is_file():
                raise ErrorMotor("sd-cli no ha escrito la imagen")
            return salida.read_bytes()

    def ampliar(self, png):
        """PNG → PNG ×4 (en memoria)."""
        import io

        import numpy as np
        from PIL import Image
        with self._cerrojo_ampliador:
            if self._ampliador is None:
                import onnxruntime as ort
                opciones = ort.SessionOptions()
                opciones.intra_op_num_threads = HILOS
                opciones.log_severity_level = 3
                self._ampliador = ort.InferenceSession(str(self.dir / AMPLIADOR), opciones, providers=["CPUExecutionProvider"])
            im = np.asarray(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.float32) / 255.0
            y = self._ampliador.run(None, {"x": im.transpose(2, 0, 1)[None]})[0][0]
        salida = io.BytesIO()
        Image.fromarray((np.clip(y, 0, 1).transpose(1, 2, 0) * 255 + 0.5).astype(np.uint8)).save(salida, "PNG")
        return salida.getvalue()

    # ── el proceso ────────────────────────────────────────────────────

    _PASO = re.compile(r"\|\s*(\d+)/(\d+)\s*-\s*[\d.]+\s*(s/it|it/s)")
    _EMPIEZA = re.compile(r"sampling started:.*steps=(\d+)")

    def _ejecutar(self, args, total, previa, al_paso, cancelado):
        if not self.binario.is_file():
            raise ErrorMotor("Falta el ejecutable sd-cli")
        # sd-cli escribe el progreso con «\r»: se lee carácter a carácter para no esperar al salto de línea
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
        registro = []
        visto = {"paso": 0, "total": total, "mtime": 0}
        cerrojo = threading.Lock()

        def avisar(previa_png=None):
            if al_paso:
                with cerrojo:
                    al_paso(visto["paso"], visto["total"], previa_png)

        def mirar_previa():
            if previa is None or not al_paso:
                return
            try:
                mt = previa.stat().st_mtime_ns
            except FileNotFoundError:
                return
            if mt != visto["mtime"]:
                visto["mtime"] = mt
                try:
                    datos = previa.read_bytes()
                except OSError:
                    return
                if datos[:8] == b"\x89PNG\r\n\x1a\n" and datos[-8:-4] == b"IEND":
                    avisar(datos)

        def vigilar():
            while proc.poll() is None:
                if cancelado and cancelado():
                    _matar(proc)
                    return
                mirar_previa()
                time.sleep(0.25)

        hilo = threading.Thread(target=vigilar, daemon=True)
        hilo.start()
        linea = bytearray()
        for byte in iter(lambda: proc.stdout.read(1), b""):
            if byte not in (b"\r", b"\n"):
                linea += byte
                continue
            texto = linea.decode("utf-8", "replace")
            linea.clear()
            if not texto.strip():
                continue
            registro.append(texto)
            del registro[:-40]
            m = self._EMPIEZA.search(texto)
            if m:
                visto["total"] = int(m.group(1))       # con imagen de partida, sd-cli da menos pasos
                avisar()                               # paso 0: el modelo ya está cargado y empieza a muestrear
                continue
            m = self._PASO.search(texto)
            if m and int(m.group(1)) != visto["paso"]:
                visto["paso"] = int(m.group(1))
                avisar()
        proc.wait()
        hilo.join(1)
        if cancelado and cancelado():
            raise Cancelado()
        if proc.returncode != 0:
            raise ErrorMotor(f"sd-cli ha terminado con {proc.returncode}: " + " | ".join(registro[-6:]))


def _matar(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def convertir(binario, origen, destino, tipo="f16"):
    """safetensors → gguf cuantizado (la primera vez, al instalar los modelos)."""
    temporal = Path(str(destino) + ".tmp")
    subprocess.run([str(binario), "--mode", "convert", "--model", str(origen), "--output", str(temporal),
                    "--type", tipo], check=True)
    os.replace(temporal, destino)
