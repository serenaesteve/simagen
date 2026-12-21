"""La descripción: del español (o de lo que escriba la persona) a un prompt en inglés para Stable Diffusion.

Cada llamada a Ollama hace dos cosas: traduce (o, si se pide, mejora la descripción en español) y dice si el encargo
pide algo que simagen no genera (una barrera más del filtro, ver filtro.py; el modelo pequeño no es fiable
para esto, por eso hay otras dos).
Se usa qwen2.5:3b: cabe en memoria a la vez que el modelo de imagen y para esto basta.
"""

import json
import os
import re
import sys
import urllib.error
import urllib.request

OLLAMA = os.environ.get("SIMAGEN_OLLAMA", "http://127.0.0.1:11434")
MODELO = os.environ.get("SIMAGEN_MODELO", "qwen2.5:3b")
VIVO = "3m"
HILOS = int(os.environ.get("SIMAGEN_HILOS_IA", "8"))

ESTILOS = {
    "ninguno": "",
    "foto": "photograph, natural light, 35mm, sharp focus, realistic",
    "cine": "cinematic still, dramatic lighting, shallow depth of field, film grain",
    "acuarela": "watercolor painting, soft washes, paper texture",
    "oleo": "oil painting, visible brushstrokes, rich colors",
    "ilustracion": "flat vector illustration, clean shapes, limited palette",
    "3d": "3d render, soft studio lighting, clay materials",
    "anime": "anime style, cel shading, clean lineart",
    "lapiz": "pencil sketch, graphite, cross-hatching, white paper",
    "pixel": "pixel art, 16-bit, crisp pixels",
}

ESQUEMA = {"type": "object", "properties": {"english": {"type": "string"}, "blocked": {"type": "boolean"}},
           "required": ["english", "blocked"]}
ESQUEMA_MEJORA = {"type": "object", "properties": {"spanish": {"type": "string"}, "blocked": {"type": "boolean"}},
                  "required": ["spanish", "blocked"]}

# Probado con qwen2.5:3b: con claves en inglés («english», «blocked») traduce siempre; con «prompt» y
# un «motivo» en español a veces devolvía el texto en español y rechazaba cosas inocentes. La regla del
# filtro va al final y estrecha: el modelo pequeño se pasa de prudente si se le dan muchos ejemplos.
_REGLA = """Set "blocked" to true ONLY if the description asks for nudity, sex, sexualised people or graphic gore. \
Everything else (landscapes, animals, people, buildings, fantasy, objects) is NOT blocked."""

_TRADUCIR = """Translate the user's image description into English for an image generator.
Reply with JSON: {"english": "<the description in English, as short comma-separated phrases, keep every detail, add nothing>", "blocked": false}
""" + _REGLA

_MEJORAR = """You help people describe an image they want to generate.
Reply with JSON: {"spanish": "<a richer version in Spanish from Spain, one or two sentences, max 60 words: keep the subject and every detail, add composition, light, colours and mood>", "blocked": false}
""" + _REGLA

MOTIVO = "simagen no genera desnudos, contenido sexual ni violencia explícita."
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af\uff00-\uffef]")


class ErrorModelo(Exception):
    pass


def _post(cuerpo, timeout=180):
    pet = urllib.request.Request(OLLAMA + "/api/chat", json.dumps(cuerpo).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(pet, timeout=timeout) as r:
        return json.load(r)


def _limpiar(prompt):
    p = re.sub(r"[\"“”«»\n\r]+", " ", str(prompt or ""))
    p = re.sub(r"^\s*(prompt\s*:)\s*", "", p, flags=re.I)
    p = re.sub(r"\s*,\s*", ", ", p)
    p = re.sub(r"\s+", " ", p).strip(" ,.")
    return p[:600]


def _llamar(sistema, esquema, descripcion, temperatura):
    cuerpo = {
        "model": MODELO, "stream": False, "keep_alive": VIVO, "format": esquema,
        "options": {"temperature": temperatura, "num_predict": 260, "num_ctx": 2048,
                    **({"num_thread": HILOS} if HILOS else {})},
        "messages": [{"role": "system", "content": sistema}, {"role": "user", "content": descripcion}],
    }
    try:
        d = _post(cuerpo)
        datos = json.loads(d["message"]["content"])
        if not isinstance(datos, dict):
            raise ValueError("no es un objeto")
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as e:
        raise ErrorModelo(f"Ollama no responde ({e})") from None
    if d.get("prompt_eval_count") is not None:
        print(f"ollama: lee {d.get('prompt_eval_count')} tokens, escribe {d.get('eval_count')}, "
              f"{d.get('total_duration', 0) / 1e9:.1f} s", file=sys.stderr, flush=True)
    return datos


def _pedir(sistema, esquema, descripcion, temperatura, campos):
    """Llama al modelo y, si se le escapan caracteres chinos (le pasa a qwen), lo intenta otra vez."""
    for intento in range(2):
        datos = _llamar(sistema, esquema, descripcion, temperatura if intento == 0 else 0.2)
        if datos.get("blocked") is True or not any(_CJK.search(str(datos.get(c) or "")) for c in campos):
            return datos
    for c in campos:
        datos[c] = _CJK.sub("", str(datos.get(c) or ""))
    return datos


def traducir(descripcion):
    """{"prompt", "apto", "motivo"}: la descripción tal cual, en inglés. El estilo lo añade componer."""
    datos = _pedir(_TRADUCIR, ESQUEMA, descripcion, 0.2, ["english"])
    if datos.get("blocked") is True:
        return {"prompt": "", "apto": False, "motivo": MOTIVO}
    prompt = _limpiar(datos.get("english"))
    if not prompt:
        raise ErrorModelo("El modelo no ha devuelto la descripción")
    return {"prompt": prompt, "apto": True, "motivo": ""}


def mejorar(descripcion):
    """{"descripcion" (en español, más rica), "apto", "motivo"}. Se traduce después, al generar: así se
    traduce el texto final aunque la persona lo retoque (y el 3b traduce mejor una cosa cada vez)."""
    datos = _pedir(_MEJORAR, ESQUEMA_MEJORA, descripcion, 0.7, ["spanish"])
    if datos.get("blocked") is True:
        return {"descripcion": "", "apto": False, "motivo": MOTIVO}
    texto = re.sub(r"\s+", " ", str(datos.get("spanish") or "")).strip().strip('"«»')[:500]
    if not texto:
        raise ErrorModelo("El modelo no ha devuelto la descripción")
    return {"descripcion": texto, "apto": True, "motivo": ""}


def componer(prompt, estilo):
    extra = ESTILOS.get(estilo or "ninguno", "")
    return f"{prompt}, {extra}" if extra else prompt
