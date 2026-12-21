"""La lógica de simagen (sin HTTP): cuentas cifradas, encargos a la cola, la galería y la exportación."""

import base64
import hashlib
import io
import json
import math
import os
import random
import re
import shutil
import threading
import time
import tempfile
import unicodedata
import zipfile
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, ImageFilter, ImageOps

from . import cifrado, filtro, ia, seguridad
from .cifrado import ClaveIncorrecta
from .cola import Cola, ColaLlena, Trabajo
from .comun import ZONA, ErrorApi, Limitador, ahora, hoy
from .motor import CATALOGO, FORMATOS, ErrorMotor, Motor, medidas

DURACION_SESION = timedelta(days=30)
CORREO = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")
LIMITE_DIARIO = int(os.environ.get("SIMAGEN_LIMITE", "60"))
MAX_IMAGENES = 2000                 # por cuenta
MAX_SUBIDA = 8 * 1024 * 1024
MAX_DESCRIPCION = 500
MINI = 384                          # lado de las miniaturas de la galería
POR_PAGINA = 48
MODOS = ("texto", "imagen", "retoque")
EXTRA_RAPIDO, EXTRA_FINO = 9, 26     # segundos fijos de cada imagen además de los pasos (medidos)


class ErrorPublico(Exception):
    """Un fallo que se le puede contar tal cual a la persona."""

    def __init__(self, mensaje):
        super().__init__(mensaje)
        self.mensaje_publico = mensaje


def normalizar_correo(texto):
    return unicodedata.normalize("NFC", str(texto or "")).strip().lower()


def entero(valor, nombre="El número"):
    try:
        return int(valor)
    except (TypeError, ValueError):
        raise ErrorApi(400, f"{nombre} no es válido.") from None


def texto(valor, largo):
    t = re.sub(r"\s+", " ", str(valor or "")).strip()
    return t[:largo]


def _png(imagen):
    salida = io.BytesIO()
    imagen.save(salida, "PNG", optimize=False, compress_level=6)
    return salida.getvalue()


def _webp(imagen, lado=MINI, calidad=80):
    im = imagen.convert("RGB")
    im.thumbnail((lado, lado), Image.LANCZOS)
    salida = io.BytesIO()
    im.save(salida, "WEBP", quality=calidad, method=4)
    return salida.getvalue()


def abrir_imagen(datos, nombre="La imagen"):
    """Bytes subidos → imagen RGB, girada según su EXIF y sin metadatos."""
    if not datos:
        raise ErrorApi(400, f"{nombre} está vacía.")
    try:
        im = Image.open(io.BytesIO(datos))
        if im.width * im.height > 40_000_000:
            raise ErrorApi(400, f"{nombre} es demasiado grande (40 megapíxeles como mucho).")
        im.load()
        im = ImageOps.exif_transpose(im)
    except ErrorApi:
        raise
    except Exception:  # noqa: BLE001
        raise ErrorApi(400, f"{nombre} no se puede abrir: sube un PNG, JPG o WebP.") from None
    if im.mode in ("RGBA", "LA", "P"):
        fondo = Image.new("RGB", im.size, (255, 255, 255))
        im = im.convert("RGBA")
        fondo.paste(im, mask=im.split()[-1])
        return fondo
    return im.convert("RGB")


def encajar(im, ancho, alto):
    """Recorta al centro y escala para llenar ancho × alto (lo que necesita el modelo)."""
    return ImageOps.fit(im, (ancho, alto), Image.LANCZOS)


def formato_de(im):
    """El formato del catálogo más parecido a la proporción de una imagen."""
    r = im.width / im.height
    return min(FORMATOS, key=lambda f: abs(math.log(r / (FORMATOS[f][0] / FORMATOS[f][1]))))


class Simagen:
    def __init__(self, bd, dir_datos, motor=None, iteraciones=None, clasificador=None):
        self.bd = bd
        self.dir_archivos = Path(dir_datos).resolve() / "archivos"
        self.dir_archivos.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir_archivos, 0o700)
        self.motor = motor or Motor()
        self.filtro = clasificador or filtro.Clasificador(self.motor.dir / "nsfw" / "model.onnx")
        self.iteraciones = iteraciones
        self.registro = True
        self.limite_diario = LIMITE_DIARIO
        self.cola = Cola()
        self.limite_acceso = Limitador(10, 600)
        self.limite_registro = Limitador(5, 3600)
        self.limite_rescate = Limitador(5, 3600)
        self.limite_mejoras = Limitador(40, 3600)
        # (cuenta, descripción) → prompt en inglés ya revisado: las variaciones no vuelven a llamar al modelo
        self._traducciones = OrderedDict()
        self._cerrojo_trad = threading.Lock()
        self.medias = {}            # segundos que tarda cada modelo, para la estimación de la web

    # ================= archivos sellados =================

    def _carpeta(self, uid):
        carpeta = self.dir_archivos / str(int(uid))
        carpeta.mkdir(mode=0o700, exist_ok=True)
        return carpeta

    def _guardar(self, uid, publica, nombre, datos):
        ruta = self._carpeta(uid) / nombre
        temporal = ruta.with_name(ruta.name + ".tmp")
        fd = os.open(temporal, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(cifrado.sellar_bytes(publica, datos, f"archivo:{uid}:{nombre}"))
        os.replace(temporal, ruta)

    def _privada(self, yo):
        if "_privada" not in yo:
            with self.bd.conexion() as con:
                envuelta = con.valor("buscar usuarios donde id = ? mostrar clave_privada", [yo["id"]])
            yo["_privada"] = cifrado.descifrar(yo["_clave"], envuelta, f"privada:{yo['id']}")
        return yo["_privada"]

    def _leer(self, yo, nombre):
        try:
            crudo = (self._carpeta(yo["id"]) / nombre).read_bytes()
            return cifrado.abrir_bytes(self._privada(yo), crudo, f"archivo:{yo['id']}:{nombre}")
        except (OSError, ClaveIncorrecta):
            return None

    # ================= cuentas =================

    @staticmethod
    def _lugar(correo, uso):
        return f"usuario:{correo}:{uso}"

    def usuario_de(self, token):
        """La persona de la sesión, con su clave de datos abierta en `_clave` (nunca sale de aquí)."""
        if not token:
            return None
        with self.bd.conexion() as con:
            fila = con.una(
                """buscar sesiones como s unir usuarios como u en u.id = s.usuario_id
                   donde s.token_hash = ? y s.expira_en > ?
                   mostrar u.id como id, u.correo como correo, u.nombre como nombre,
                           u.clave_publica como publica, s.clave como clave""",
                [seguridad.huella_token(token), ahora()])
        if not fila:
            return None
        try:
            fila["_clave"] = cifrado.abrir_con_token(fila.pop("clave"), token, fila["id"])
        except ClaveIncorrecta:
            return None
        fila["_publica"] = fila.pop("publica")
        return fila

    @staticmethod
    def publico(yo):
        return {k: v for k, v in yo.items() if not k.startswith("_")} if yo else None

    def _abrir_sesion(self, con, uid, clave):
        token = seguridad.nuevo_token()
        limite = (datetime.now(ZONA) + DURACION_SESION).strftime("%Y-%m-%d %H:%M:%S")
        con.ejecutar("borrar de sesiones donde expira_en < ?", [ahora()])
        con.ejecutar("insertar en sesiones { token_hash: ?, usuario_id: ?, clave: ?, expira_en: ? }",
                     [seguridad.huella_token(token), uid, cifrado.envolver_con_token(clave, token, uid), limite])
        con.ejecutar("actualizar usuarios poner ultimo_acceso = ? donde id = ?", [ahora(), uid])
        return token

    @staticmethod
    def _comprobar_contrasena_nueva(contrasena, campo="contrasena"):
        if len(contrasena) < 8:
            raise ErrorApi(400, "La contraseña necesita 8 caracteres como mínimo.", campo)
        if len(contrasena) > 200:
            raise ErrorApi(400, "La contraseña es demasiado larga.", campo)

    def registrar(self, datos):
        """Devuelve (token, clave de recuperación). La clave de recuperación solo se ve esta vez."""
        if not self.registro:
            raise ErrorApi(403, "Ahora mismo no se pueden crear cuentas nuevas.")
        correo = normalizar_correo(datos.get("correo"))
        nombre = texto(datos.get("nombre"), 200)
        contrasena = str(datos.get("contrasena") or "")
        if not nombre:
            raise ErrorApi(400, "Dime cómo te llamas.", "nombre")
        if len(nombre) > 80:
            raise ErrorApi(400, "El nombre es demasiado largo (80 caracteres como mucho).", "nombre")
        if len(correo) > 120 or not CORREO.match(correo):
            raise ErrorApi(400, "Ese correo no parece válido: falta la @ o el dominio.", "correo")
        if not datos.get("normas"):
            raise ErrorApi(400, "Para crear la cuenta tienes que aceptar las normas de uso.", "normas")
        self._comprobar_contrasena_nueva(contrasena)
        clave = cifrado.nueva_clave()
        rescate = cifrado.nueva_clave_rescate()
        privada, publica = cifrado.nuevo_par()
        resumen = seguridad.cifrar_contrasena(contrasena, self.iteraciones)
        envuelta = cifrado.envolver_con_secreto(clave, contrasena, self._lugar(correo, "contrasena"), self.iteraciones)
        envuelta_rescate = cifrado.envolver_con_secreto(clave, rescate, self._lugar(correo, "rescate"), self.iteraciones)
        with self.bd.conexion("registro") as con:
            with con.transaccion():
                if con.una("buscar usuarios donde correo = ? mostrar id", [correo]):
                    raise ErrorApi(409, "Ya hay una cuenta con ese correo. Entra con tu contraseña.", "correo")
                uid = con.ejecutar(
                    """insertar en usuarios { correo: ?, nombre: ?, hash_contrasena: ?, clave_contrasena: ?,
                       clave_rescate: ?, clave_publica: ?, clave_privada: ?, creado_en: ? } devolver id""",
                    [correo, nombre, resumen, envuelta, envuelta_rescate, publica, "-", ahora()]).scalar()
                con.ejecutar("actualizar usuarios poner clave_privada = ? donde id = ?",
                             [cifrado.cifrar(clave, privada, f"privada:{uid}"), uid])
                return self._abrir_sesion(con, uid, clave), rescate

    def entrar(self, datos):
        correo = normalizar_correo(datos.get("correo"))
        contrasena = str(datos.get("contrasena") or "")
        with self.bd.conexion("acceso") as con:
            fila = con.una("buscar usuarios donde correo = ? mostrar id, hash_contrasena, clave_contrasena", [correo])
            ok = seguridad.comprobar_contrasena(contrasena, fila["hash_contrasena"] if fila else seguridad.hash_senuelo())
            if not fila or not ok:
                raise ErrorApi(401, "El correo o la contraseña no coinciden.")
            try:
                clave = cifrado.abrir_con_secreto(fila["clave_contrasena"], contrasena, self._lugar(correo, "contrasena"))
            except ClaveIncorrecta:
                raise ErrorApi(500, "No se ha podido abrir tu cuenta. No se ha cambiado nada.") from None
            with con.transaccion():
                return self._abrir_sesion(con, fila["id"], clave)

    def recuperar(self, datos):
        """Contraseña olvidada: con la clave de recuperación se pone una nueva y se cierran las demás sesiones."""
        correo = normalizar_correo(datos.get("correo"))
        rescate = cifrado.normalizar_rescate(datos.get("rescate"))
        nueva = str(datos.get("nueva") or "")
        self._comprobar_contrasena_nueva(nueva, "nueva")
        with self.bd.conexion("recuperar") as con:
            fila = con.una("buscar usuarios donde correo = ? mostrar id, clave_rescate", [correo])
            try:
                if not fila:
                    raise ClaveIncorrecta()
                clave = cifrado.abrir_con_secreto(fila["clave_rescate"], rescate, self._lugar(correo, "rescate"))
            except ClaveIncorrecta:
                raise ErrorApi(401, "El correo o la clave de recuperación no coinciden.", "rescate") from None
            with con.transaccion():
                con.ejecutar("actualizar usuarios poner hash_contrasena = ?, clave_contrasena = ? donde id = ?",
                             [seguridad.cifrar_contrasena(nueva, self.iteraciones),
                              cifrado.envolver_con_secreto(clave, nueva, self._lugar(correo, "contrasena"), self.iteraciones),
                              fila["id"]])
                con.ejecutar("borrar de sesiones donde usuario_id = ?", [fila["id"]])
                return self._abrir_sesion(con, fila["id"], clave)

    def salir(self, token):
        if token:
            with self.bd.conexion() as con:
                con.ejecutar("borrar de sesiones donde token_hash = ?", [seguridad.huella_token(token)])

    def _comprobar(self, con, yo, contrasena, campo="contrasena", mensaje="La contraseña no es correcta."):
        resumen = con.valor("buscar usuarios donde id = ? mostrar hash_contrasena", [yo["id"]])
        if not seguridad.comprobar_contrasena(str(contrasena or ""), resumen):
            raise ErrorApi(401, mensaje, campo)

    def cambiar_cuenta(self, yo, datos, token=None):
        resultado = {"ok": True}
        with self.bd.conexion("cuenta") as con:
            if "nombre" in datos:
                nombre = texto(datos.get("nombre"), 200)
                if not nombre or len(nombre) > 80:
                    raise ErrorApi(400, "El nombre lleva de 1 a 80 caracteres.", "nombre")
                con.ejecutar("actualizar usuarios poner nombre = ? donde id = ?", [nombre, yo["id"]])
            if datos.get("nueva"):
                self._comprobar(con, yo, datos.get("actual"), "actual", "La contraseña actual no es correcta.")
                nueva = str(datos["nueva"])
                self._comprobar_contrasena_nueva(nueva, "nueva")
                with con.transaccion():
                    con.ejecutar("actualizar usuarios poner hash_contrasena = ?, clave_contrasena = ? donde id = ?",
                                 [seguridad.cifrar_contrasena(nueva, self.iteraciones),
                                  cifrado.envolver_con_secreto(yo["_clave"], nueva, self._lugar(yo["correo"], "contrasena"),
                                                               self.iteraciones), yo["id"]])
                    con.ejecutar("borrar de sesiones donde usuario_id = ? y token_hash != ?",
                                 [yo["id"], seguridad.huella_token(token or "")])
            if datos.get("rescate_nueva"):
                self._comprobar(con, yo, datos.get("actual"), "actual", "La contraseña actual no es correcta.")
                rescate = cifrado.nueva_clave_rescate()
                con.ejecutar("actualizar usuarios poner clave_rescate = ? donde id = ?",
                             [cifrado.envolver_con_secreto(yo["_clave"], rescate, self._lugar(yo["correo"], "rescate"),
                                                           self.iteraciones), yo["id"]])
                resultado["rescate"] = rescate
        return resultado

    def borrar_cuenta(self, yo, datos):
        with self.bd.conexion("baja") as con:
            self._comprobar(con, yo, datos.get("contrasena"), mensaje="La contraseña no es correcta: no se ha borrado nada.")
        self.cola.cancelar_de(yo["id"])
        with self.bd.conexion("baja") as con:
            with con.transaccion():
                con.ejecutar("borrar de usuarios donde id = ?", [yo["id"]])
        shutil.rmtree(self.dir_archivos / str(int(yo["id"])), ignore_errors=True)
        return {"borrada": True}

    # ================= estado y uso =================

    def estado(self):
        return {"modelos": self.motor.disponibles(), "amplia": self.motor.amplia, "cola": self.cola.largo(),
                "estilos": list(ia.ESTILOS), "formatos": {k: list(v) for k, v in FORMATOS.items()},
                "limite": self.limite_diario, "medias": self.medias, "extra": [EXTRA_RAPIDO, EXTRA_FINO]}

    def _uso(self, con, uid):
        fila = con.una("buscar uso donde usuario_id = ? y dia = ?", [uid, hoy().isoformat()])
        return fila["encargos"] if fila else 0

    def uso(self, yo):
        with self.bd.conexion() as con:
            hechos = self._uso(con, yo["id"])
            total = con.valor("buscar imagenes donde usuario_id = ? mostrar contar()", [yo["id"]])
        return {"hoy": hechos, "limite": self.limite_diario, "quedan": max(0, self.limite_diario - hechos), "total": total}

    def _apuntar(self, uid, cuantos=1, rechazado=False):
        dia = hoy().isoformat()
        with self.bd.conexion("uso") as con:
            with con.transaccion():
                fila = con.una("buscar uso donde usuario_id = ? y dia = ?", [uid, dia])
                if fila:
                    con.ejecutar("actualizar uso poner encargos = encargos + ?, rechazados = rechazados + ? "
                                 "donde usuario_id = ? y dia = ?", [cuantos, 1 if rechazado else 0, uid, dia])
                else:
                    con.ejecutar("insertar en uso { usuario_id: ?, dia: ?, encargos: ?, rechazados: ? }",
                                 [uid, dia, cuantos, 1 if rechazado else 0])

    def _quitar_uso(self, uid):
        """Un encargo que no ha llegado a generarse (cancelado o fallo del motor) no cuenta."""
        with self.bd.conexion("uso") as con:
            con.ejecutar("actualizar uso poner encargos = encargos - 1 donde usuario_id = ? y dia = ? y encargos > 0",
                         [uid, hoy().isoformat()])

    def _reservar(self, yo, cuantos):
        with self.bd.conexion() as con:
            hechos = self._uso(con, yo["id"])
            guardadas = con.valor("buscar imagenes donde usuario_id = ? mostrar contar()", [yo["id"]])
        if hechos + cuantos > self.limite_diario:
            quedan = max(0, self.limite_diario - hechos)
            raise ErrorApi(429, f"Hoy te quedan {quedan} imágenes de {self.limite_diario}. Mañana se renueva."
                           if quedan else f"Ya has hecho tus {self.limite_diario} imágenes de hoy. Mañana se renueva.")
        if guardadas + cuantos > MAX_IMAGENES:
            raise ErrorApi(409, f"Tu galería está llena ({MAX_IMAGENES} imágenes). Borra alguna para hacer sitio.")
        self._apuntar(yo["id"], cuantos)

    # ================= la descripción =================

    def _clave_trad(self, uid, descripcion):
        return (uid, hashlib.sha256(descripcion.encode()).hexdigest())

    def _recordar(self, uid, descripcion, resultado):
        with self._cerrojo_trad:
            self._traducciones[self._clave_trad(uid, descripcion)] = (time.monotonic(), resultado)
            while len(self._traducciones) > 500:
                self._traducciones.popitem(last=False)

    def _recordada(self, uid, descripcion):
        with self._cerrojo_trad:
            par = self._traducciones.get(self._clave_trad(uid, descripcion))
        if par and time.monotonic() - par[0] < 6 * 3600:
            return par[1]
        return None

    def _traducir(self, uid, descripcion):
        r = self._recordada(uid, descripcion)
        if r is None:
            try:
                r = ia.traducir(descripcion)
            except ia.ErrorModelo as err:
                raise ErrorPublico("El modelo de lenguaje no responde ahora mismo. Vuelve a intentarlo en un momento.") from err
            self._recordar(uid, descripcion, r)
        return r

    def mejorar(self, yo, datos):
        descripcion = texto(datos.get("descripcion"), MAX_DESCRIPCION)
        if len(descripcion) < 3:
            raise ErrorApi(400, "Escribe primero una idea, aunque sea corta.", "descripcion")
        motivo = filtro.revisar_texto(descripcion)
        if motivo:
            raise ErrorApi(400, motivo, "descripcion")
        if not self.limite_mejoras.permitir(f"u{yo['id']}"):
            raise ErrorApi(429, "Has mejorado muchas descripciones seguidas. Espera un rato.")
        uid = yo["id"]

        def hacer(t):
            t.emitir({"tipo": "pensando"})
            try:
                r = ia.mejorar(descripcion)
            except ia.ErrorModelo as err:
                raise ErrorPublico("El modelo de lenguaje no responde ahora mismo. Vuelve a intentarlo.") from err
            motivo = r["motivo"] if not r["apto"] else filtro.revisar_texto(r["descripcion"])
            if motivo:
                return {"tipo": "rechazado", "motivo": motivo}
            return {"tipo": "hecho", "descripcion": r["descripcion"]}

        try:
            t = self.cola.poner(Trabajo(uid, "mejora", hacer))
        except ColaLlena as err:
            raise ErrorApi(429, str(err)) from None
        return {"trabajo": t.id}

    # ================= encargar imágenes =================

    def _ajustes(self, datos):
        modelos = {m["id"] for m in self.motor.disponibles()}
        if not modelos:
            raise ErrorApi(503, "Todavía no hay ningún modelo instalado en el servidor.")
        modelo = datos.get("modelo") if datos.get("modelo") in modelos else next(iter(CATALOGO.keys() & modelos))
        m = CATALOGO[modelo]
        pasos = entero(datos.get("pasos") or m["pasos"], "El número de pasos")
        pasos = max(1, min(m["pasos_max"], pasos))
        estilo = datos.get("estilo") if datos.get("estilo") in ia.ESTILOS else "ninguno"
        formato = datos.get("formato") if datos.get("formato") in FORMATOS else "cuadrado"
        semilla = datos.get("semilla")
        semilla = entero(semilla, "La semilla") % 2**31 if semilla not in (None, "", -1, "-1") else None
        cantidad = max(1, min(4, entero(datos.get("cantidad") or 1, "La cantidad")))
        fuerza = datos.get("fuerza")
        try:
            fuerza = min(0.95, max(0.2, float(fuerza))) if fuerza not in (None, "") else 0.5
        except (TypeError, ValueError):
            raise ErrorApi(400, "La intensidad no es válida.") from None
        return {"modelo": modelo, "pasos": pasos, "estilo": estilo, "formato": formato, "semilla": semilla,
                "cantidad": cantidad, "fuerza": round(fuerza, 2), "fino": datos.get("acabado") == "fino"}

    def _base(self, yo, datos, campo_id="origen", campo_subida="imagen_b64"):
        """La imagen de partida: una de la galería (por id) o una subida (en base64)."""
        if datos.get(campo_id):
            iid = entero(datos[campo_id], "La imagen")
            with self.bd.conexion() as con:
                fila = con.una("buscar imagenes donde id = ? y usuario_id = ? mostrar id", [iid, yo["id"]])
            png = self._leer(yo, f"{iid}.png") if fila else None
            if not png:
                raise ErrorApi(404, "Esa imagen no está en tu galería.")
            return Image.open(io.BytesIO(png)).convert("RGB"), iid
        crudo = datos.get(campo_subida)
        if not crudo:
            raise ErrorApi(400, "Elige una imagen de partida: sube una o escoge una de tu galería.", "imagen")
        try:
            binario = base64.b64decode(str(crudo).split(",", 1)[-1], validate=True)
        except ValueError:
            raise ErrorApi(400, "La imagen no ha llegado bien. Vuelve a subirla.", "imagen") from None
        if len(binario) > MAX_SUBIDA:
            raise ErrorApi(413, "La imagen pesa demasiado (8 MB como mucho).", "imagen")
        im = abrir_imagen(binario)
        try:
            if not self.filtro.apta(im):
                self._apuntar(yo["id"], 0, rechazado=True)
                raise ErrorApi(400, "Esa imagen no se puede usar: simagen no trabaja con desnudos ni contenido explícito.", "imagen")
        except RuntimeError:
            raise ErrorApi(503, "El filtro de imágenes no está disponible. Prueba más tarde.") from None
        return im, None

    def _mascara(self, datos, ancho, alto):
        crudo = datos.get("mascara_b64")
        if not crudo:
            raise ErrorApi(400, "Pinta encima la zona que quieres cambiar.", "mascara")
        try:
            m = Image.open(io.BytesIO(base64.b64decode(str(crudo).split(",", 1)[-1], validate=True)))
            m.load()
        except Exception:  # noqa: BLE001
            raise ErrorApi(400, "La zona pintada no ha llegado bien.", "mascara") from None
        if "A" in m.getbands():
            m = m.getchannel("A")
        m = m.convert("L").resize((ancho, alto), Image.NEAREST).point(lambda v: 255 if v > 40 else 0)
        if not m.getbbox():
            raise ErrorApi(400, "Pinta encima la zona que quieres cambiar.", "mascara")
        return m

    def encargar(self, yo, datos):
        """Pone en la cola una o varias imágenes. Devuelve los trabajos para seguirlos."""
        modo = datos.get("modo") if datos.get("modo") in MODOS else "texto"
        descripcion = texto(datos.get("descripcion"), MAX_DESCRIPCION)
        if len(descripcion) < 3:
            raise ErrorApi(400, "Describe la imagen que quieres.", "descripcion")
        motivo = filtro.revisar_texto(descripcion)
        if motivo:
            self._apuntar(yo["id"], 0, rechazado=True)
            raise ErrorApi(400, motivo, "descripcion")
        a = self._ajustes(datos)
        base = origen = mascara = None
        if modo in ("imagen", "retoque"):
            base, origen = self._base(yo, datos)
            if modo == "retoque" or datos.get("formato") in (None, "", "original"):
                a["formato"] = formato_de(base)
        ancho, alto = medidas(a["modelo"], a["formato"])
        if base is not None:
            base = encajar(base, ancho, alto)
        if modo == "retoque":
            mascara = self._mascara(datos, ancho, alto)
            a["cantidad"] = min(a["cantidad"], 2)
            # SD-Turbo, intensidad completa y la zona rellena con la imagen difuminada: así el modelo
            # dibuja un objeto nuevo en vez de oscurecer lo que había (medido: SDXL-Turbo deja una mancha)
            if any(m["id"] == "sd-turbo" for m in self.motor.disponibles()):
                a["modelo"] = "sd-turbo"
                ancho, alto = medidas("sd-turbo", a["formato"])
                base = encajar(base, ancho, alto)
                mascara = mascara.resize((ancho, alto), Image.NEAREST)
            a["fuerza"] = 1.0
        self._reservar(yo, a["cantidad"])
        semilla0 = a["semilla"] if a["semilla"] is not None else random.randrange(2**31)
        trabajos = []
        try:
            for n in range(a["cantidad"]):
                ajustes = {**a, "semilla": (semilla0 + n) % 2**31, "ancho": ancho, "alto": alto, "modo": modo}
                hacer = self._hacer_imagen(yo["id"], yo["_publica"], descripcion, ajustes, base, mascara, origen)
                resumen = {"modo": modo, "modelo": a["modelo"], "ancho": ancho, "alto": alto, "pasos": a["pasos"],
                           "descripcion": descripcion}
                trabajos.append(self.cola.poner(Trabajo(yo["id"], "imagen", hacer, resumen)))
        except ColaLlena as err:
            for _ in range(a["cantidad"] - len(trabajos)):
                self._quitar_uso(yo["id"])
            if not trabajos:
                raise ErrorApi(429, str(err)) from None
        return {"trabajos": [t.ficha() for t in trabajos], "uso": self.uso(yo)}

    def ampliar(self, yo, iid):
        if not self.motor.amplia:
            raise ErrorApi(503, "El ampliador no está instalado en este servidor.")
        iid = entero(iid, "La imagen")
        with self.bd.conexion() as con:
            fila = con.una("buscar imagenes donde id = ? y usuario_id = ?", [iid, yo["id"]])
        if not fila:
            raise ErrorApi(404, "Esa imagen no está en tu galería.")
        if fila["modo"] == "ampliada" or fila["ancho"] > 1024:
            raise ErrorApi(400, "Esta imagen ya está ampliada.")
        png = self._leer(yo, f"{iid}.png")
        datos = self._des_datos(yo, fila)
        if not png:
            raise ErrorApi(404, "No se ha podido abrir esa imagen.")
        self._reservar(yo, 1)
        uid, publica = yo["id"], yo["_publica"]
        ajustes = {**{k: datos.get(k) for k in ("estilo", "formato", "semilla", "pasos", "prompt")},
                   "modelo": "Real-ESRGAN", "modo": "ampliada", "ancho": fila["ancho"] * 4, "alto": fila["alto"] * 4}
        descripcion = datos.get("descripcion", "")

        def hacer(t):
            inicio = time.monotonic()
            t.emitir({"tipo": "generando", "paso": 0, "total": 1})
            try:
                salida = self.motor.ampliar(png)
            except Exception as err:  # noqa: BLE001
                self._quitar_uso(uid)
                raise ErrorPublico("No se ha podido ampliar la imagen.") from err
            im = Image.open(io.BytesIO(salida)).convert("RGB")
            return self._guardar_imagen(uid, publica, im, descripcion, ajustes, iid, time.monotonic() - inicio, "ampliada")

        resumen = {"modo": "ampliada", "modelo": "Real-ESRGAN", "ancho": fila["ancho"] * 4, "alto": fila["alto"] * 4,
                   "pasos": 1, "descripcion": descripcion}
        try:
            t = self.cola.poner(Trabajo(uid, "imagen", hacer, resumen))
        except ColaLlena as err:
            self._quitar_uso(uid)
            raise ErrorApi(429, str(err)) from None
        return {"trabajos": [t.ficha()], "uso": self.uso(yo)}

    def _hacer_imagen(self, uid, publica, descripcion, a, base, mascara, origen):
        """La función que ejecuta la cola para una imagen."""

        def hacer(t):
            inicio = time.monotonic()
            t.emitir({"tipo": "traduciendo"})
            r = self._traducir(uid, descripcion)
            if not r["apto"] or filtro.revisar_texto(r["prompt"]):
                self._apuntar(uid, 0, rechazado=True)
                return {"tipo": "rechazado", "motivo": r["motivo"] or "Eso no se puede generar aquí."}
            prompt = ia.componer(r["prompt"], a["estilo"])
            t.emitir({"tipo": "prompt", "prompt": prompt})
            pasos = a["pasos"]
            if base is not None and a["modo"] == "imagen":
                # con imagen de partida, el modelo solo da «fuerza × pasos» pasos: al menos dos
                pasos = min(CATALOGO[a["modelo"]]["pasos_max"] * 2, max(pasos, math.ceil(2 / a["fuerza"])))

            def al_paso(paso, total, previa):
                evento = {"tipo": "paso", "paso": paso, "total": total}
                if previa:
                    try:
                        evento["previa"] = "data:image/webp;base64," + base64.b64encode(
                            _webp(Image.open(io.BytesIO(previa)), 512, 70)).decode()
                    except Exception:  # noqa: BLE001
                        pass
                t.emitir(evento)

            with tempfile.TemporaryDirectory(prefix="simagen-") as tmp:
                inicial = ruta_mascara = None
                if base is not None:
                    inicial = Path(tmp) / "inicial.png"
                    if mascara is not None:
                        relleno = base.filter(ImageFilter.GaussianBlur(40))
                        Image.composite(relleno, base, mascara.filter(ImageFilter.GaussianBlur(6))).save(inicial)
                    else:
                        base.save(inicial)
                if mascara is not None:
                    ruta_mascara = Path(tmp) / "mascara.png"
                    mascara.save(ruta_mascara)
                t.emitir({"tipo": "generando", "paso": 0, "total": pasos})
                try:
                    png = self.motor.generar(a["modelo"], prompt, a["ancho"], a["alto"], pasos, a["semilla"],
                                             inicial=inicial, mascara=ruta_mascara, fuerza=a["fuerza"], fino=a["fino"],
                                             al_paso=al_paso, cancelado=lambda: t.cancelar)
                except ErrorMotor as err:
                    self._quitar_uso(uid)
                    raise ErrorPublico("El motor de imágenes ha fallado. Vuelve a intentarlo.") from err
            im = Image.open(io.BytesIO(png)).convert("RGB")
            if mascara is not None and base is not None:
                # fuera de la zona pintada se queda la imagen original, píxel a píxel
                suave = mascara.filter(ImageFilter.GaussianBlur(3))
                im = Image.composite(im, base, suave)
            t.emitir({"tipo": "revisando"})
            try:
                apta = self.filtro.apta(im)
            except RuntimeError as err:
                raise ErrorPublico("El filtro de imágenes no está disponible: no se guarda nada sin revisar.") from err
            if not apta:
                self._apuntar(uid, 0, rechazado=True)
                return {"tipo": "rechazado", "motivo": "La imagen ha salido con contenido que simagen no guarda. Prueba con otra descripción."}
            segundos = time.monotonic() - inicio
            self._media(a["modelo"], segundos, pasos, a["fino"])
            ajustes = {k: a[k] for k in ("modelo", "pasos", "estilo", "formato", "semilla", "fuerza", "ancho", "alto", "fino")}
            ajustes["pasos"] = pasos
            ajustes["prompt"] = prompt
            return self._guardar_imagen(uid, publica, im, descripcion, ajustes, origen, segundos, a["modo"])

        return hacer

    def _media(self, modelo, segundos, pasos, fino):
        """Segundos por paso de cada modelo, quitando lo fijo (cargar, traducir y decodificar)."""
        anterior = self.medias.get(modelo)
        por_paso = max(1.0, (segundos - (EXTRA_FINO if fino else EXTRA_RAPIDO)) / max(1, pasos))
        self.medias[modelo] = round(por_paso if anterior is None else anterior * 0.7 + por_paso * 0.3, 2)

    def _guardar_imagen(self, uid, publica, im, descripcion, ajustes, origen, segundos, modo):
        datos = {"descripcion": descripcion, **ajustes}
        sellado = base64.urlsafe_b64encode(
            cifrado.sellar_bytes(publica, json.dumps(datos, ensure_ascii=False).encode(), f"datos:{uid}")).decode()
        with self.bd.conexion("imagen") as con:
            iid = con.ejecutar(
                """insertar en imagenes { usuario_id: ?, modo: ?, modelo: ?, ancho: ?, alto: ?, segundos: ?,
                   origen_id: ?, datos: ?, creado_en: ? } devolver id""",
                [uid, modo, str(ajustes.get("modelo"))[:40], im.width, im.height, round(segundos, 1), origen,
                 sellado, ahora()]).scalar()
        self._guardar(uid, publica, f"{iid}.png", _png(im))
        self._guardar(uid, publica, f"{iid}.mini", _webp(im))
        return {"tipo": "hecho", "imagen": {"id": iid, "modo": modo, "ancho": im.width, "alto": im.height,
                                            "segundos": round(segundos, 1)}}

    # ================= trabajos =================

    def trabajos(self, yo):
        salida = []
        for t in self.cola.de(yo["id"]):
            ficha = t.ficha()
            ficha["puesto"] = self.cola.puesto(t)
            salida.append(ficha)
        return {"trabajos": salida, "cola": self.cola.largo()}

    def seguir(self, yo, tid, desde):
        t = self.cola.trabajo(yo["id"], tid)
        if not t:
            raise ErrorApi(404, "Ese trabajo ya no está en la cola.")
        eventos, fin = t.esperar(max(0, entero(desde or 0)))
        return {"eventos": eventos, "fin": fin, "desde": max(0, entero(desde or 0)) + len(eventos)}

    def cancelar(self, yo, tid):
        t = self.cola.trabajo(yo["id"], tid)
        if not t or not self.cola.cancelar(yo["id"], tid):
            raise ErrorApi(404, "Ese trabajo ya ha terminado.")
        if t.tipo == "imagen":
            self._quitar_uso(yo["id"])          # lo cancelado no cuenta para el límite del día
        return {"ok": True, "uso": self.uso(yo)}

    # ================= galería =================

    def _des_datos(self, yo, fila):
        try:
            crudo = base64.urlsafe_b64decode(fila["datos"])
            return json.loads(cifrado.abrir_bytes(self._privada(yo), crudo, f"datos:{yo['id']}"))
        except (ValueError, ClaveIncorrecta):
            return {}

    def _ficha(self, yo, fila):
        d = self._des_datos(yo, fila)
        return {"id": fila["id"], "modo": fila["modo"], "modelo": fila["modelo"], "ancho": fila["ancho"],
                "alto": fila["alto"], "segundos": fila.get("segundos"), "origen": fila.get("origen_id"),
                "favorita": bool(fila.get("favorita")), "creado_en": fila.get("creado_en"),
                "descripcion": d.get("descripcion", ""), "prompt": d.get("prompt", ""), "estilo": d.get("estilo"),
                "formato": d.get("formato"), "semilla": d.get("semilla"), "pasos": d.get("pasos"), "fuerza": d.get("fuerza"),
                "fino": bool(d.get("fino"))}

    def imagenes(self, yo, antes=None, favoritas=False):
        condiciones, params = ["usuario_id = ?"], [yo["id"]]
        if antes:
            condiciones.append("id < ?")
            params.append(entero(antes, "La página"))
        if favoritas:
            condiciones.append("favorita = verdadero")
        with self.bd.conexion() as con:
            filas = con.consultar(f"buscar imagenes donde {' y '.join(condiciones)} ordenar id desc limite {POR_PAGINA + 1}",
                                  params)
        mas = len(filas) > POR_PAGINA
        return {"imagenes": [self._ficha(yo, f) for f in filas[:POR_PAGINA]], "mas": mas}

    def imagen(self, yo, iid):
        with self.bd.conexion() as con:
            fila = con.una("buscar imagenes donde id = ? y usuario_id = ?", [entero(iid, "La imagen"), yo["id"]])
        if not fila:
            raise ErrorApi(404, "Esa imagen no está en tu galería.")
        return self._ficha(yo, fila)

    def archivo(self, yo, iid, mini=False):
        iid = entero(iid, "La imagen")
        datos = self._leer(yo, f"{iid}.{'mini' if mini else 'png'}")
        if datos is None:
            raise ErrorApi(404, "Esa imagen no está en tu galería.")
        return datos

    def cambiar_imagen(self, yo, iid, datos):
        iid = entero(iid, "La imagen")
        with self.bd.conexion() as con:
            if not con.una("buscar imagenes donde id = ? y usuario_id = ? mostrar id", [iid, yo["id"]]):
                raise ErrorApi(404, "Esa imagen no está en tu galería.")
            if "favorita" in datos:
                con.ejecutar("actualizar imagenes poner favorita = ? donde id = ?", [bool(datos["favorita"]), iid])
        return self.imagen(yo, iid)

    def borrar_imagenes(self, yo, ids):
        ids = [entero(i, "La imagen") for i in (ids or [])][:500]
        borradas = 0
        with self.bd.conexion("borrar") as con:
            with con.transaccion():
                for iid in ids:
                    if con.una("buscar imagenes donde id = ? y usuario_id = ? mostrar id", [iid, yo["id"]]):
                        con.ejecutar("borrar de imagenes donde id = ?", [iid])
                        borradas += 1
                    else:
                        ids = [i for i in ids if i != iid]
        for iid in ids:
            for nombre in (f"{iid}.png", f"{iid}.mini"):
                try:
                    (self._carpeta(yo["id"]) / nombre).unlink()
                except FileNotFoundError:
                    pass
        return {"borradas": borradas}

    def exportar(self, yo):
        """Un ZIP con todas las imágenes en PNG y un JSON con sus descripciones y ajustes."""
        salida = io.BytesIO()
        with self.bd.conexion() as con:
            filas = con.consultar("buscar imagenes donde usuario_id = ? ordenar id", [yo["id"]])
        fichas = []
        with zipfile.ZipFile(salida, "w", zipfile.ZIP_STORED) as z:
            for f in filas:
                png = self._leer(yo, f"{f['id']}.png")
                ficha = self._ficha(yo, f)
                if png:
                    nombre = f"simagen-{f['id']:05d}.png"
                    z.writestr(nombre, png)
                    ficha["archivo"] = nombre
                fichas.append(ficha)
            z.writestr("simagen.json", json.dumps({"cuenta": self.publico(yo), "exportado": ahora(), "imagenes": fichas},
                                                  ensure_ascii=False, indent=2, default=str))
        return salida.getvalue()
