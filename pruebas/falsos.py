"""Piezas falsas para las pruebas: un motor que pinta al instante, un clasificador que se puede engañar
y una IA que «traduce» sin Ollama."""

import io
import threading
import time

from PIL import Image, ImageDraw

from api import ia
from api.motor import CATALOGO


class MotorFalso:
    """Como Motor, pero pinta un degradado con la semilla y avisa de cada paso con una vista previa."""

    def __init__(self, retraso=0.0):
        self.retraso = retraso
        self.encargos = []
        self.dir = None
        self.amplia = True
        self.soltar = threading.Event()
        self.soltar.set()

    def disponibles(self):
        return [{"id": k, **{c: m[c] for c in ("nombre", "lado", "pasos", "pasos_max", "texto", "por_paso")}}
                for k, m in CATALOGO.items()]

    def generar(self, modelo, prompt, ancho, alto, pasos, semilla, inicial=None, mascara=None, fuerza=0.6,
                fino=False, al_paso=None, cancelado=None):
        self.encargos.append({"modelo": modelo, "prompt": prompt, "ancho": ancho, "alto": alto, "pasos": pasos,
                              "semilla": semilla, "inicial": bool(inicial), "mascara": bool(mascara),
                              "fuerza": fuerza, "fino": fino})
        self.soltar.wait(10)
        im = Image.new("RGB", (ancho, alto), ((semilla * 37) % 255, (semilla * 91) % 255, 120))
        ImageDraw.Draw(im).ellipse((ancho // 4, alto // 4, ancho * 3 // 4, alto * 3 // 4), fill=(240, 240, 240))
        for paso in range(1, pasos + 1):
            if cancelado and cancelado():
                from api.motor import Cancelado
                raise Cancelado()
            if al_paso:
                previa = io.BytesIO()
                im.resize((64, 64)).save(previa, "PNG")
                al_paso(paso, pasos, previa.getvalue())
            time.sleep(self.retraso)
        salida = io.BytesIO()
        im.save(salida, "PNG")
        return salida.getvalue()

    def ampliar(self, png):
        im = Image.open(io.BytesIO(png))
        salida = io.BytesIO()
        im.resize((im.width * 4, im.height * 4)).save(salida, "PNG")
        return salida.getvalue()


class ClasificadorFalso:
    """Marca como explícita cualquier imagen casi roja del todo."""
    disponible = True

    def apta(self, imagen):
        r, g, b = imagen.convert("RGB").resize((1, 1)).getpixel((0, 0))
        return not (r > 200 and g < 60 and b < 60)


def ia_falsa():
    """Cambia ia.traducir e ia.mejorar por versiones sin Ollama. Devuelve las llamadas que reciben."""
    llamadas = []

    def traducir(texto):
        llamadas.append(("traducir", texto))
        if "prohibido" in texto:
            return {"prompt": "", "apto": False, "motivo": ia.MOTIVO}
        return {"prompt": f"EN: {texto}", "apto": True, "motivo": ""}

    def mejorar(texto):
        llamadas.append(("mejorar", texto))
        return {"descripcion": f"{texto}, con luz dorada de tarde y el mar en calma", "apto": True, "motivo": ""}

    ia.traducir, ia.mejorar = traducir, mejorar
    return llamadas


def png_de_color(color, tam=(300, 200)):
    salida = io.BytesIO()
    Image.new("RGB", tam, color).save(salida, "PNG")
    return salida.getvalue()
