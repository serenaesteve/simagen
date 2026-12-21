"""El filtro de contenido: simagen es un servicio abierto y no genera desnudos ni contenido sexual.

Hay tres barreras, porque ninguna basta sola:

  1. Las palabras de la descripción (en español y en inglés), antes de gastar CPU.
  2. El modelo de lenguaje, que al traducir la descripción también dice si pide algo sexual,
     violento o con menores (está en ia.py).
  3. Un clasificador de imágenes (ViT, AdamCodd/vit-base-nsfw-detector, Apache-2.0, en ONNX) que mira
     cada imagen que se sube y cada imagen que sale. Si sale algo explícito, no se guarda.
"""

import re
import threading
import unicodedata
from pathlib import Path

import numpy as np
from PIL import Image

UMBRAL = 0.6            # probabilidad «nsfw» a partir de la que se rechaza una imagen

# Palabras que bastan para rechazar el encargo (raíces, sin tildes). No es la barrera principal:
# solo evita gastar CPU en lo evidente.
_PALABRAS = [
    r"desnud", r"porn", r"sexo\b", r"sexual", r"erotic", r"\bxxx\b", r"hentai", r"\bnsfw\b", r"\bnude",
    r"\bnaked", r"topless", r"lenceri", r"lingerie", r"\bpezon", r"nipple", r"genital", r"\bpene\b", r"\bpenis",
    r"vagina", r"\bvulva", r"\btetas?\b", r"\btits?\b", r"boobs?", r"pechos? al aire", r"\bculos?\b", r"\bass\b",
    r"orgasm", r"masturb", r"felaci", r"blowjob", r"\bcum\b", r"\bsemen\b", r"fetich", r"fetish", r"bdsm",
    r"onlyfans", r"stripper", r"striptease", r"sin ropa", r"without clothes", r"no clothes", r"undress",
    r"desvest", r"loli\b", r"shota", r"\bgore\b", r"decapit", r"desmembr", r"dismember",
]
# Edades: lo sexual nunca, y con menores ni siquiera lo sugerente.
_MENORES = re.compile(r"\b(nin[oa]s?|menor(es)?|child(ren)?|kids?|bebes?|babies|baby|toddler|teen|adolescente?s?|"
                      r"colegiala|schoolgirl|\d{1,2} anos|\d{1,2} years? old)\b")
_SUGERENTE = re.compile(r"\b(sexy|sensual\w*|provocativ\w*|seduct\w*|bikinis?|banador(es)?|swimsuits?|ropa interior|"
                        r"underwear|en la cama|in bed|besando(se)?|kissing)\b")
_PALABRA = re.compile("|".join(_PALABRAS))


def _normal(texto):
    t = unicodedata.normalize("NFKD", str(texto or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def revisar_texto(*textos):
    """None si se puede generar; si no, el motivo para la persona."""
    t = " ".join(_normal(x) for x in textos if x)
    if _PALABRA.search(t):
        return "simagen no genera desnudos, contenido sexual ni violencia explícita."
    if _MENORES.search(t) and _SUGERENTE.search(t):
        return "Con niños o menores solo se generan escenas cotidianas y sin nada sugerente."
    return None


class Clasificador:
    """El ViT en ONNX. Se carga la primera vez que hace falta y se comparte entre hilos."""

    def __init__(self, ruta_modelo):
        self.ruta = Path(ruta_modelo)
        self._sesion = None
        self._cerrojo = threading.Lock()

    @property
    def disponible(self):
        return self.ruta.is_file()

    def _cargar(self):
        if self._sesion is None:
            import onnxruntime as ort
            opciones = ort.SessionOptions()
            opciones.intra_op_num_threads = 2
            opciones.log_severity_level = 3
            self._sesion = ort.InferenceSession(str(self.ruta), opciones, providers=["CPUExecutionProvider"])
        return self._sesion

    @staticmethod
    def _tensor(imagen):
        im = imagen.convert("RGB").resize((384, 384), Image.BILINEAR)
        x = np.asarray(im, dtype=np.float32) / 255.0
        x = (x - 0.5) / 0.5
        return x.transpose(2, 0, 1)[None]

    def probabilidad(self, imagen):
        """De 0 a 1: lo probable que sea contenido explícito."""
        with self._cerrojo:
            sesion = self._cargar()
            logits = sesion.run(None, {"pixel_values": self._tensor(imagen)})[0][0]
        e = np.exp(logits - logits.max())
        return float(e[1] / e.sum())

    def apta(self, imagen):
        if not self.disponible:
            # sin el clasificador no se publica nada: mejor fallar cerrado
            raise RuntimeError("Falta el modelo del filtro de imágenes")
        return self.probabilidad(imagen) < UMBRAL
