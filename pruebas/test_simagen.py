"""La API de punta a punta con el motor, el clasificador y la IA falsos (no hace falta ningún modelo).

    python3 -m unittest discover -s pruebas -t .
"""

import base64
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from http.cookiejar import CookieJar
from pathlib import Path

os.environ.setdefault("SIMAGEN_ITERACIONES", "1000")
os.environ.setdefault("SIMAGEN_SILENCIO", "1")

import servidor  # noqa: E402
from api import cifrado, filtro  # noqa: E402
from pruebas.falsos import ClasificadorFalso, MotorFalso, ia_falsa, png_de_color  # noqa: E402

from PIL import Image  # noqa: E402


class Cliente:
    def __init__(self, base):
        self.base = base
        self.abridor = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))

    def pedir(self, ruta, datos=None, metodo=None, cabecera=True, crudo=False):
        cuerpo = json.dumps(datos).encode() if datos is not None else None
        cabeceras = {"Content-Type": "application/json"}
        if cabecera:
            cabeceras["X-Simagen"] = "1"
        pet = urllib.request.Request(self.base + ruta, cuerpo, cabeceras, method=metodo or ("POST" if datos is not None else "GET"))
        try:
            with self.abridor.open(pet, timeout=30) as r:
                contenido = r.read()
                return r.status, contenido if crudo else json.loads(contenido or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def seguir(self, tid):
        desde, eventos = 0, []
        for _ in range(100):
            st, r = self.pedir(f"/api/trabajos/{tid}?desde={desde}")
            assert st == 200, r
            eventos += r["eventos"]
            desde = r["desde"]
            if r["fin"]:
                return eventos
        raise AssertionError("el trabajo no termina")


class PruebaSimagen(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.llamadas = ia_falsa()
        cls.motor = MotorFalso()
        cls.srv, cls.app, cls.bd = servidor.crear_servidor(cls.tmp.name, puerto=0, motor=cls.motor,
                                                           clasificador=ClasificadorFalso())
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        from api.comun import Limitador
        cls.app.limite_registro = Limitador(1000, 3600)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.app.cola.parar()
        cls.srv.shutdown()
        cls.bd.cerrar()
        cls.tmp.cleanup()

    def cuenta(self, correo):
        c = Cliente(self.base)
        st, r = c.pedir("/api/registro", {"nombre": "Ana Prueba", "correo": correo, "contrasena": "contraseña-1", "normas": True})
        self.assertEqual(st, 200, r)
        return c, r["rescate"]

    def generar(self, c, **datos):
        st, r = c.pedir("/api/generar", {"descripcion": "un faro en un acantilado", **datos})
        self.assertEqual(st, 200, r)
        fichas = []
        for t in r["trabajos"]:
            eventos = c.seguir(t["id"])
            self.assertEqual(eventos[-1]["tipo"], "hecho", eventos[-1])
            fichas.append(eventos[-1]["imagen"])
        return fichas, r

    # ── cuentas ───────────────────────────────────────────────────────

    def test_registro_entrar_y_recuperar(self):
        c, rescate = self.cuenta("cuentas@example.com")
        st, r = c.pedir("/api/registro", {"nombre": "Otra", "correo": "cuentas@example.com", "contrasena": "contraseña-1", "normas": True})
        self.assertEqual(st, 409)
        st, r = Cliente(self.base).pedir("/api/registro", {"nombre": "Sin normas", "correo": "n@example.com", "contrasena": "contraseña-1"})
        self.assertEqual((st, r.get("campo")), (400, "normas"))
        self.generar(c)
        nuevo = Cliente(self.base)
        st, _ = nuevo.pedir("/api/entrar", {"correo": "cuentas@example.com", "contrasena": "mal"})
        self.assertEqual(st, 401)
        st, _ = nuevo.pedir("/api/recuperar", {"correo": "cuentas@example.com", "rescate": rescate.lower().replace("-", " "),
                                                "nueva": "otra-contraseña"})
        self.assertEqual(st, 200)
        st, g = nuevo.pedir("/api/imagenes")
        self.assertEqual(len(g["imagenes"]), 1, "con la clave de recuperación se siguen abriendo las imágenes")
        st, _ = c.pedir("/api/imagenes")
        self.assertEqual(st, 401, "recuperar cierra las demás sesiones")

    def test_sin_cabecera_se_rechaza(self):
        c, _ = self.cuenta("cabecera@example.com")
        st, _ = c.pedir("/api/generar", {"descripcion": "un gato"}, cabecera=False)
        self.assertEqual(st, 403)

    # ── generar ───────────────────────────────────────────────────────

    def test_crear_varias_y_la_galeria(self):
        c, _ = self.cuenta("crear@example.com")
        fichas, r = self.generar(c, cantidad=3, estilo="acuarela", formato="horizontal", semilla=10, modelo="sdxl-turbo")
        self.assertEqual(r["uso"]["hoy"], 3)
        self.assertEqual([f["ancho"] for f in fichas], [640, 640, 640])
        ultimos = self.motor.encargos[-3:]
        self.assertEqual([e["semilla"] for e in ultimos], [10, 11, 12])
        self.assertTrue(all(e["prompt"].endswith("watercolor painting, soft washes, paper texture") for e in ultimos))
        self.assertTrue(all(e["modelo"] == "sdxl-turbo" for e in ultimos))
        st, g = c.pedir("/api/imagenes")
        self.assertEqual([i["semilla"] for i in g["imagenes"]], [12, 11, 10])
        self.assertEqual(g["imagenes"][0]["prompt"], "EN: un faro en un acantilado, watercolor painting, soft washes, paper texture")
        st, png = c.pedir(f"/api/imagenes/{fichas[0]['id']}.png", crudo=True)
        self.assertEqual(Image.open(io.BytesIO(png)).size, (640, 448))
        st, mini = c.pedir(f"/api/imagenes/{fichas[0]['id']}.webp", crudo=True)
        self.assertEqual(Image.open(io.BytesIO(mini)).format, "WEBP")
        # en disco no hay nada en claro
        crudo = (Path(self.tmp.name) / "archivos" / str(self.uid("crear@example.com")) / f"{fichas[0]['id']}.png").read_bytes()
        self.assertTrue(crudo.startswith(b"S1"))
        self.assertNotIn(b"PNG", crudo[:64])
        with self.bd.conexion() as con:
            datos = con.valor("buscar imagenes donde id = ? mostrar datos", [fichas[0]["id"]])
        self.assertNotIn("faro", datos)

    def uid(self, correo):
        with self.bd.conexion() as con:
            return con.valor("buscar usuarios donde correo = ? mostrar id", [correo])

    def test_traduccion_recordada(self):
        c, _ = self.cuenta("recordar@example.com")
        antes = len(self.llamadas)
        self.generar(c, descripcion="una barca en un lago", cantidad=2)
        self.generar(c, descripcion="una barca en un lago")
        self.assertEqual(len(self.llamadas) - antes, 1, "la misma descripción se traduce una sola vez")

    def test_otra_persona_no_ve_nada(self):
        a, _ = self.cuenta("dueña@example.com")
        b, _ = self.cuenta("otra@example.com")
        fichas, r = self.generar(a)
        iid = fichas[0]["id"]
        for ruta in (f"/api/imagenes/{iid}", f"/api/imagenes/{iid}.png", f"/api/imagenes/{iid}.webp"):
            st, _ = b.pedir(ruta)
            self.assertEqual(st, 404, ruta)
        st, _ = b.pedir(f"/api/imagenes/{iid}", {"favorita": True}, metodo="PUT")
        self.assertEqual(st, 404)
        st, _ = b.pedir(f"/api/imagenes/{iid}/ampliar", {})
        self.assertEqual(st, 404)
        st, _ = b.pedir("/api/generar", {"descripcion": "variación", "modo": "imagen", "origen": iid})
        self.assertEqual(st, 404)
        st, r = b.pedir("/api/imagenes/borrar", {"ids": [iid]})
        self.assertEqual(r["borradas"], 0)
        st, t = b.pedir(f"/api/trabajos/{r.get('x', 'abcdefgh')}")
        self.assertEqual(st, 404)

    def test_filtro_de_palabras_y_de_la_ia(self):
        c, _ = self.cuenta("filtro@example.com")
        st, r = c.pedir("/api/generar", {"descripcion": "una mujer desnuda"})
        self.assertEqual((st, r["campo"]), (400, "descripcion"))
        st, r = c.pedir("/api/generar", {"descripcion": "algo prohibido"})
        self.assertEqual(st, 200)
        eventos = c.seguir(r["trabajos"][0]["id"])
        self.assertEqual(eventos[-1]["tipo"], "rechazado")
        st, u = c.pedir("/api/uso")
        self.assertEqual(u["hoy"], 1, "lo que rechaza la IA cuenta para el límite")
        st, g = c.pedir("/api/imagenes")
        self.assertEqual(g["imagenes"], [])

    def test_filtro_de_imagenes(self):
        c, _ = self.cuenta("subida@example.com")
        roja = "data:image/png;base64," + base64.b64encode(png_de_color((230, 10, 10))).decode()
        st, r = c.pedir("/api/generar", {"descripcion": "en acuarela", "modo": "imagen", "imagen_b64": roja})
        self.assertEqual((st, r.get("campo")), (400, "imagen"))
        # la imagen que sale también se revisa: la semilla 7 da un rojo puro con MotorFalso
        original = self.motor.generar

        def rojo(*a, **k):
            k["al_paso"] = None
            png = original(*a, **k)
            return png_de_color((240, 0, 0), Image.open(io.BytesIO(png)).size)
        self.motor.generar = rojo
        try:
            st, r = c.pedir("/api/generar", {"descripcion": "una manzana"})
            eventos = c.seguir(r["trabajos"][0]["id"])
            self.assertEqual(eventos[-1]["tipo"], "rechazado")
        finally:
            self.motor.generar = original
        st, g = c.pedir("/api/imagenes")
        self.assertEqual(g["imagenes"], [])

    def test_transformar_retocar_y_ampliar(self):
        c, _ = self.cuenta("editar@example.com")
        foto = "data:image/png;base64," + base64.b64encode(png_de_color((20, 120, 200), (900, 600))).decode()
        fichas, _ = self.generar(c, descripcion="en acuarela", modo="imagen", imagen_b64=foto, fuerza=0.5)
        self.assertEqual((fichas[0]["ancho"], fichas[0]["alto"]), (640, 448), "se queda con la proporción de la foto")
        e = self.motor.encargos[-1]
        self.assertTrue(e["inicial"] and not e["mascara"])
        self.assertEqual(e["pasos"], 4)
        base = fichas[0]["id"]
        mascara = Image.new("RGBA", (640, 448), (0, 0, 0, 0))
        mascara.paste((194, 65, 12, 255), (100, 100, 300, 300))
        salida = io.BytesIO()
        mascara.save(salida, "PNG")
        m64 = "data:image/png;base64," + base64.b64encode(salida.getvalue()).decode()
        st, r = c.pedir("/api/generar", {"descripcion": "un gato", "modo": "retoque", "origen": base,
                                         "mascara_b64": "data:image/png;base64," + base64.b64encode(png_de_color((0, 0, 0))).decode()})
        self.assertEqual((st, r.get("campo")), (400, "mascara"), "una máscara vacía no vale")
        fichas, _ = self.generar(c, descripcion="un gato", modo="retoque", origen=base, mascara_b64=m64, modelo="sdxl-turbo",
                                 cantidad=4)
        self.assertEqual(len(fichas), 2, "el retoque hace dos como mucho")
        e = self.motor.encargos[-1]
        self.assertEqual((e["modelo"], e["fuerza"], e["mascara"]), ("sd-turbo", 1.0, True))
        st, f = c.pedir(f"/api/imagenes/{fichas[0]['id']}")
        self.assertEqual((f["modo"], f["origen"]), ("retoque", base))
        # fuera de la máscara, la imagen es la original
        st, png_base = c.pedir(f"/api/imagenes/{base}.png", crudo=True)
        st, png_ret = c.pedir(f"/api/imagenes/{fichas[0]['id']}.png", crudo=True)
        a, b = Image.open(io.BytesIO(png_base)).convert("RGB"), Image.open(io.BytesIO(png_ret)).convert("RGB")
        self.assertEqual(a.getpixel((600, 420)), b.getpixel((600, 420)))
        self.assertNotEqual(a.getpixel((110, 110)), b.getpixel((110, 110)))
        # ampliar
        st, r = c.pedir(f"/api/imagenes/{base}/ampliar", {})
        self.assertEqual(st, 200, r)
        eventos = c.seguir(r["trabajos"][0]["id"])
        grande = eventos[-1]["imagen"]
        self.assertEqual((grande["ancho"], grande["alto"], grande["modo"]), (2560, 1792, "ampliada"))
        st, r = c.pedir(f"/api/imagenes/{grande['id']}/ampliar", {})
        self.assertEqual(st, 400, "no se amplía dos veces")

    def test_mejorar(self):
        c, _ = self.cuenta("mejorar@example.com")
        st, r = c.pedir("/api/mejorar", {"descripcion": "un faro"})
        self.assertEqual(st, 200, r)
        eventos = c.seguir(r["trabajo"])
        self.assertEqual(eventos[-1], {"tipo": "hecho", "descripcion": "un faro, con luz dorada de tarde y el mar en calma"})
        st, r = c.pedir("/api/mejorar", {"descripcion": "porno"})
        self.assertEqual(st, 400)

    def test_limite_diario_y_cancelar(self):
        c, _ = self.cuenta("limite@example.com")
        self.app.limite_diario = 3
        try:
            self.motor.soltar.clear()          # el motor se queda esperando: da tiempo a cancelar
            st, r = c.pedir("/api/generar", {"descripcion": "un barco", "cantidad": 3})
            self.assertEqual(st, 200)
            st, r2 = c.pedir("/api/generar", {"descripcion": "otro barco"})
            self.assertEqual(st, 429)
            ultimo = r["trabajos"][-1]["id"]
            st, cancelado = c.pedir(f"/api/trabajos/{ultimo}", metodo="DELETE")
            self.assertEqual(st, 200)
            self.assertEqual(cancelado["uso"]["hoy"], 2, "lo cancelado no cuenta")
            self.motor.soltar.set()
            for t in r["trabajos"][:2]:
                c.seguir(t["id"])
            self.assertEqual(c.seguir(ultimo)[-1]["tipo"], "cancelado")
        finally:
            self.motor.soltar.set()
            self.app.limite_diario = 60

    def test_favoritas_borrar_exportar_y_baja(self):
        c, _ = self.cuenta("galeria@example.com")
        fichas, _ = self.generar(c, cantidad=3)
        ids = [f["id"] for f in fichas]
        st, f = c.pedir(f"/api/imagenes/{ids[0]}", {"favorita": True}, metodo="PUT")
        self.assertTrue(f["favorita"])
        st, g = c.pedir("/api/imagenes?favoritas=1")
        self.assertEqual([i["id"] for i in g["imagenes"]], [ids[0]])
        st, r = c.pedir("/api/imagenes/borrar", {"ids": [ids[1]]})
        self.assertEqual(r["borradas"], 1)
        st, z = c.pedir("/api/exportar", crudo=True)
        with zipfile.ZipFile(io.BytesIO(z)) as zf:
            nombres = zf.namelist()
            indice = json.loads(zf.read("simagen.json"))
        self.assertEqual(len([n for n in nombres if n.endswith(".png")]), 2)
        self.assertEqual(indice["imagenes"][0]["descripcion"], "un faro en un acantilado")
        uid = self.uid("galeria@example.com")
        st, _ = c.pedir("/api/yo", {"contrasena": "mal"}, metodo="DELETE")
        self.assertEqual(st, 401)
        st, _ = c.pedir("/api/yo", {"contrasena": "contraseña-1"}, metodo="DELETE")
        self.assertEqual(st, 200)
        self.assertFalse((Path(self.tmp.name) / "archivos" / str(uid)).exists())
        with self.bd.conexion() as con:
            self.assertEqual(con.valor("buscar imagenes donde usuario_id = ? mostrar contar()", [uid]), 0)


class PruebaPiezas(unittest.TestCase):
    def test_filtro_de_texto(self):
        for t in ("un vehículo rojo", "una tetera", "niños con una cámara", "cálculo en la pizarra", "a red fox"):
            self.assertIsNone(filtro.revisar_texto(t), t)
        for t in ("mujer desnuda", "a NUDE woman", "niña en bikini", "porn", "escena gore"):
            self.assertIsNotNone(filtro.revisar_texto(t), t)

    def test_sellar_bytes(self):
        privada, publica = cifrado.nuevo_par()
        sellado = cifrado.sellar_bytes(publica, b"hola", "archivo:1:x")
        self.assertEqual(cifrado.abrir_bytes(privada, sellado, "archivo:1:x"), b"hola")
        with self.assertRaises(cifrado.ClaveIncorrecta):
            cifrado.abrir_bytes(privada, sellado, "archivo:2:x")

    def test_medidas(self):
        from api.motor import medidas
        self.assertEqual(medidas("sd-turbo", "cuadrado"), (512, 512))
        self.assertEqual(medidas("sd-turbo", "panoramico"), (704, 384))
        self.assertEqual(medidas("sd-turbo", "retrato"), (384, 704))

    def test_pth_rechaza_clases_raras(self):
        import pickle
        from api import pth
        malo = io.BytesIO()
        with zipfile.ZipFile(malo, "w") as z:
            z.writestr("archive/data.pkl", pickle.dumps(os.system, protocol=2))
        ruta = Path(tempfile.mkdtemp()) / "malo.pth"
        ruta.write_bytes(malo.getvalue())
        with self.assertRaises(pickle.UnpicklingError):
            pth.cargar(ruta)


if __name__ == "__main__":
    unittest.main()
