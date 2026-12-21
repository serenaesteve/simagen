#!/usr/bin/env python3
"""simagen: generador de imágenes con modelos locales (stable-diffusion.cpp) y una cola compartida.

    python3 servidor.py                          # http://127.0.0.1:8116, datos en ./datos
    python3 servidor.py --datos /srv/simagen/datos --modelos /srv/simagen/modelos --publico

Necesita Python 3.11+, «cryptography», «Pillow», «numpy» y «onnxruntime», SBD (copiado en ./sbd),
sd-cli compilado en ./motor/bin, los modelos en ./modelos (ver instalar.py) y Ollama con qwen2.5:3b.
"""

import argparse
import json
import mimetypes
import os
import re
import signal
import sys
import threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

RAIZ = Path(__file__).resolve().parent
WEB = RAIZ / "web"
sys.path.insert(0, str(RAIZ))

from api.bd import BaseDatos  # noqa: E402
from api.comun import ErrorApi  # noqa: E402
from api.motor import Motor  # noqa: E402
from api.simagen import Simagen  # noqa: E402
from sbd import SBDError  # noqa: E402

COOKIE = "simagen_sesion"
MAX_JSON = 64 * 1024
MAX_ENCARGO = 24 * 1024 * 1024          # con la imagen de partida y la máscara en base64
ITERACIONES = int(os.environ.get("SIMAGEN_ITERACIONES", "0")) or None
ESTATICOS = ("index.html", "css", "js", "fuentes", "estilos", "favicon.svg", "normas.html", "404.html", "og.png",
             "manifest.webmanifest", "icono-192.png", "icono-512.png")
VISTAS = ("/", "/galeria", "/cuenta")

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("application/manifest+json", ".webmanifest")


class Manejador(BaseHTTPRequestHandler):
    server_version = "simagen/1"
    app: Simagen = None
    publico = False
    protocol_version = "HTTP/1.1"

    def log_message(self, formato, *args):
        if os.environ.get("SIMAGEN_SILENCIO"):
            return
        sys.stderr.write(f"{self.log_date_time_string()} {formato % args}\n")

    def ip(self):
        if self.publico:
            reenviada = self.headers.get("X-Forwarded-For", "")
            if reenviada:
                return reenviada.split(",")[-1].strip()
        return self.client_address[0]

    def galleta(self, nombre):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:  # noqa: BLE001
            return None
        return cookie[nombre].value if nombre in cookie else None

    def cabeceras_seguridad(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
                         "font-src 'self'; connect-src 'self'; manifest-src 'self'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'self'")

    def responder(self, estado, datos, tipo, cookies=(), cache="no-store", extra=None):
        self.send_response(estado)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", cache)
        self.cabeceras_seguridad()
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        for c in cookies:
            self.send_header("Set-Cookie", c)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(datos)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True

    def json(self, estado, cuerpo, cookies=()):
        self.responder(estado, json.dumps(cuerpo, ensure_ascii=False, default=str).encode("utf-8"),
                       "application/json; charset=utf-8", cookies)

    def cookie_sesion(self, token):
        segura = "; Secure" if self.publico else ""
        if token is None:
            return f"{COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{segura}"
        return f"{COOKIE}={token}; Path=/; Max-Age={30 * 86400}; HttpOnly; SameSite=Lax{segura}"

    def _largo(self):
        try:
            return int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return 0

    def cuerpo(self, maximo=MAX_JSON):
        largo = self._largo()
        if largo > maximo:
            self.close_connection = True
            raise ErrorApi(413, "La petición es demasiado grande.")
        if largo <= 0:
            return {}
        try:
            datos = json.loads(self.rfile.read(largo).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ErrorApi(400, "La petición no trae un JSON válido.") from None
        if not isinstance(datos, dict):
            raise ErrorApi(400, "La petición no trae un JSON válido.")
        return datos

    # ── rutas ─────────────────────────────────────────────────────────

    def do_GET(self):
        if urlsplit(self.path).path.startswith("/api/"):
            return self.api("GET")
        return self.estatico(urlsplit(self.path).path)

    do_HEAD = do_GET

    def do_POST(self):
        return self.api("POST")

    def do_PUT(self):
        return self.api("PUT")

    def do_DELETE(self):
        return self.api("DELETE")

    def api(self, metodo):
        partes = urlsplit(self.path)
        ruta = partes.path
        try:
            if metodo == "GET":
                datos = {}
            elif self.headers.get("X-Simagen") != "1":
                # lo que cambia algo lleva una cabecera propia: un formulario de otra web no puede ponerla
                self.close_connection = True
                raise ErrorApi(403, "Petición rechazada.")
            else:
                datos = self.cuerpo(MAX_ENCARGO if ruta == "/api/generar" else MAX_JSON)
            consulta = {k: v[-1] for k, v in parse_qs(partes.query).items()}
            self._api(metodo, ruta, datos, consulta)
        except ErrorApi as err:
            self.json(err.estado, {"error": err.mensaje, **({"campo": err.campo} if err.campo else {})})
        except SBDError as err:
            self.log_message("SBD: %s", err)
            self.json(500, {"error": "La base de datos no ha podido hacer el cambio. No se ha guardado nada."})

    def _api(self, metodo, ruta, datos, consulta):
        app = self.app

        if ruta == "/api/estado" and metodo == "GET":
            return self.json(200, {"ok": True, "registro": app.registro, **app.estado()})

        # ---- cuentas ----
        if ruta == "/api/registro" and metodo == "POST":
            if not app.limite_registro.permitir(self.ip(), anotar=False):
                raise ErrorApi(429, "Se han creado varias cuentas desde aquí. Prueba dentro de un rato.")
            token, rescate = app.registrar(datos)
            app.limite_registro.anotar(self.ip())
            return self.json(200, {"ok": True, "rescate": rescate}, [self.cookie_sesion(token)])
        if ruta == "/api/entrar" and metodo == "POST":
            if not app.limite_acceso.permitir(self.ip()):
                raise ErrorApi(429, "Demasiados intentos. Espera unos minutos.")
            return self.json(200, {"ok": True}, [self.cookie_sesion(app.entrar(datos))])
        if ruta == "/api/recuperar" and metodo == "POST":
            if not app.limite_rescate.permitir(self.ip()):
                raise ErrorApi(429, "Demasiados intentos. Espera un rato.")
            return self.json(200, {"ok": True}, [self.cookie_sesion(app.recuperar(datos))])
        if ruta == "/api/salir" and metodo == "POST":
            app.salir(self.galleta(COOKIE))
            return self.json(200, {"ok": True}, [self.cookie_sesion(None)])

        token = self.galleta(COOKIE)
        yo = app.usuario_de(token)
        if ruta == "/api/yo" and metodo == "GET":
            if not yo:
                return self.json(200, {"usuario": None, "registro": app.registro})
            return self.json(200, {"usuario": app.publico(yo), "registro": app.registro, "uso": app.uso(yo)})
        if not yo:
            raise ErrorApi(401, "Tienes que entrar en tu cuenta.")
        if ruta == "/api/yo" and metodo == "PUT":
            return self.json(200, app.cambiar_cuenta(yo, datos, token))
        if ruta == "/api/yo" and metodo == "DELETE":
            return self.json(200, app.borrar_cuenta(yo, datos), [self.cookie_sesion(None)])
        if ruta == "/api/uso" and metodo == "GET":
            return self.json(200, app.uso(yo))
        if ruta == "/api/exportar" and metodo == "GET":
            return self.responder(200, app.exportar(yo), "application/zip",
                                  extra={"Content-Disposition": 'attachment; filename="simagen-mis-imagenes.zip"'})

        # ---- encargos ----
        if ruta == "/api/mejorar" and metodo == "POST":
            return self.json(200, app.mejorar(yo, datos))
        if ruta == "/api/generar" and metodo == "POST":
            return self.json(200, app.encargar(yo, datos))
        if ruta == "/api/trabajos" and metodo == "GET":
            return self.json(200, app.trabajos(yo))
        m = re.fullmatch(r"/api/trabajos/([\w-]{6,20})", ruta)
        if m:
            if metodo == "GET":
                return self.json(200, app.seguir(yo, m.group(1), consulta.get("desde")))
            if metodo == "DELETE":
                return self.json(200, app.cancelar(yo, m.group(1)))

        # ---- galería ----
        if ruta == "/api/imagenes" and metodo == "GET":
            return self.json(200, app.imagenes(yo, consulta.get("antes"), consulta.get("favoritas") == "1"))
        if ruta == "/api/imagenes/borrar" and metodo == "POST":
            return self.json(200, app.borrar_imagenes(yo, datos.get("ids")))
        m = re.fullmatch(r"/api/imagenes/(\d+)", ruta)
        if m:
            if metodo == "GET":
                return self.json(200, app.imagen(yo, m.group(1)))
            if metodo == "PUT":
                return self.json(200, app.cambiar_imagen(yo, m.group(1), datos))
            if metodo == "DELETE":
                return self.json(200, app.borrar_imagenes(yo, [m.group(1)]))
        m = re.fullmatch(r"/api/imagenes/(\d+)\.(png|webp)", ruta)
        if m and metodo == "GET":
            mini = m.group(2) == "webp"
            extra = {}
            if consulta.get("descargar"):
                extra["Content-Disposition"] = f'attachment; filename="simagen-{int(m.group(1)):05d}.png"'
            # la imagen de un id no cambia nunca: se puede guardar en la caché del navegador (solo en la suya)
            return self.responder(200, app.archivo(yo, m.group(1), mini), "image/webp" if mini else "image/png",
                                  cache="private, max-age=31536000, immutable", extra=extra)
        m = re.fullmatch(r"/api/imagenes/(\d+)/ampliar", ruta)
        if m and metodo == "POST":
            return self.json(200, app.ampliar(yo, m.group(1)))
        raise ErrorApi(404, "Esa dirección de la API no existe.")

    def estatico(self, ruta):
        if ruta in ("", *VISTAS):
            ruta = "/index.html"
        partes = [p for p in ruta.split("/") if p]
        destino = None
        if (partes and partes[0] in ESTATICOS and len(ruta) <= 300
                and not any(p in ("..", ".") or "\\" in p for p in partes)):
            try:
                destino = (WEB / Path(*partes)).resolve()
                if not destino.is_file():
                    destino = None
            except (OSError, ValueError):
                destino = None
        valido = destino is not None and WEB in destino.parents and destino.relative_to(WEB).parts[0] in ESTATICOS
        if not valido:
            pagina = WEB / "404.html"
            return self.responder(404, pagina.read_bytes() if pagina.exists() else b"No encontrado", "text/html; charset=utf-8")
        tipo = mimetypes.guess_type(destino.name)[0] or "application/octet-stream"
        if tipo.startswith("text/") or tipo in ("image/svg+xml", "application/manifest+json"):
            tipo += "; charset=utf-8"
        cache = "public, max-age=604800" if partes[0] in ("fuentes", "estilos") else "no-cache"
        self.responder(200, destino.read_bytes(), tipo, cache=cache)


def crear_servidor(dir_datos, host="127.0.0.1", puerto=8116, publico=False, motor=None, clasificador=None):
    Path(dir_datos).mkdir(parents=True, exist_ok=True)
    bd = BaseDatos(dir_datos)
    bd.preparar()
    app = Simagen(bd, dir_datos, motor=motor, iteraciones=ITERACIONES, clasificador=clasificador)
    manejador = type("ManejadorSimagen", (Manejador,), {"app": app, "publico": publico})
    servidor = ThreadingHTTPServer((host, puerto), manejador)
    servidor.daemon_threads = True
    return servidor, app, bd


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--puerto", type=int, default=8116)
    parser.add_argument("--datos", default=str(RAIZ / "datos"), help="carpeta de datos (la base SBD y las imágenes selladas)")
    parser.add_argument("--modelos", help="carpeta de los modelos (por defecto ./modelos)")
    parser.add_argument("--publico", action="store_true", help="detrás de un proxy con HTTPS: cookies Secure y X-Forwarded-For")
    parser.add_argument("--limite", type=int, help="imágenes al día por cuenta (60 por defecto)")
    parser.add_argument("--sin-registro", action="store_true", help="no deja crear cuentas nuevas desde la web")
    parser.add_argument("--sin-copias", action="store_true", help="no hace la copia diaria de la base")
    args = parser.parse_args()

    servidor, app, bd = crear_servidor(args.datos, args.host, args.puerto, args.publico, motor=Motor(args.modelos))
    app.registro = not args.sin_registro
    if args.limite:
        app.limite_diario = args.limite
    parar = threading.Event()

    def copias():
        while not parar.is_set():
            try:
                bd.copia_diaria(14)
            except Exception as err:  # noqa: BLE001
                print(f"No se pudo hacer la copia diaria: {err}", file=sys.stderr, flush=True)
            parar.wait(6 * 3600)

    if not args.sin_copias:
        threading.Thread(target=copias, daemon=True).start()

    def al_parar(*_):
        parar.set()
        app.cola.parar()
        threading.Thread(target=servidor.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, al_parar)
    signal.signal(signal.SIGINT, al_parar)
    modelos = ", ".join(m["nombre"] for m in app.motor.disponibles()) or "ninguno (ejecuta instalar.py)"
    print(f"simagen en http://{args.host}:{args.puerto} · {bd.descripcion} · modelos: {modelos}", flush=True)
    try:
        servidor.serve_forever()
    finally:
        bd.cerrar()


if __name__ == "__main__":
    main()
