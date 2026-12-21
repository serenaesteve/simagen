"""Recorre la web en un navegador de verdad (Playwright) con el motor, el filtro y la IA falsos, y guarda
capturas. El motor falso va despacio a propósito, para poder ver el revelado a medias.

    python3 pruebas/navegador.py CARPETA_DE_CAPTURAS

Al final enseña los errores de la consola del navegador, si los hay.
"""

import io
import os
import sys
import tempfile
import threading
from pathlib import Path

os.environ.setdefault("SIMAGEN_ITERACIONES", "1000")
os.environ.setdefault("SIMAGEN_SILENCIO", "1")
RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

import servidor  # noqa: E402
from pruebas.falsos import ClasificadorFalso, MotorFalso, ia_falsa  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402


def foto():
    im = Image.new("RGB", (1200, 800), "#9cc3d5")
    d = ImageDraw.Draw(im)
    d.rectangle((0, 520, 1200, 800), fill="#4d7a3a")
    d.ellipse((860, 90, 1010, 240), fill="#f4d35e")
    d.polygon([(200, 520), (420, 230), (640, 520)], fill="#6b5b4b")
    salida = io.BytesIO()
    im.save(salida, "JPEG", quality=90)
    return salida.getvalue()


def main(destino):
    destino = Path(destino)
    destino.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.TemporaryDirectory()
    ia_falsa()
    motor = MotorFalso(retraso=0.9)
    srv, app, bd = servidor.crear_servidor(tmp.name, puerto=0, motor=motor, clasificador=ClasificadorFalso())
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    ruta_foto = Path(tmp.name) / "paisaje.jpg"
    ruta_foto.write_bytes(foto())
    errores = []

    with sync_playwright() as p:
        nav = p.chromium.launch()
        ctx = nav.new_context(viewport={"width": 1440, "height": 900}, bypass_csp=True)
        pag = ctx.new_page()
        pag.on("console", lambda m: errores.append(f"{m.type}: {m.text}")
               if m.type == "error" and "Failed to load resource" not in m.text else None)
        pag.on("pageerror", lambda e: errores.append(f"pageerror: {e}"))
        pag.on("response", lambda r: errores.append(f"{r.status} {r.request.method} {r.url}") if r.status >= 400 else None)
        pag.on("requestfailed", lambda r: print("✕", r.method, r.url, r.failure, flush=True))

        pag.goto(base + "/")
        pag.wait_for_selector("#acceso:not([hidden])")
        pag.screenshot(path=destino / "01-acceso.png")
        pag.click("[data-acceso=registro]")
        pag.fill("#f-registro [name=nombre]", "Serena Prueba")
        pag.fill("#f-registro [name=correo]", "serena@example.com")
        pag.fill("#f-registro [name=contrasena]", "contraseña-larga")
        pag.check("#f-registro [name=normas]")
        pag.click("#f-registro button[type=submit]")
        pag.wait_for_selector("#rescate[open]")
        pag.screenshot(path=destino / "02-clave.png")
        pag.click("#rescate [data-cerrar].boton")
        pag.screenshot(path=destino / "03-vacio.png")

        # crear dos
        pag.fill("#descripcion", "Un faro blanco en un acantilado al atardecer")
        pag.click("#mejorar")
        pag.wait_for_function("document.querySelector('#descripcion').value.includes('luz dorada')")
        pag.click("#estilos label:nth-child(2)")
        pag.select_option("#cantidad", "2")
        pag.click("#generar")
        pag.wait_for_selector(".lienzo-marco.trabajando:not(.esperando)", timeout=15000)
        pag.wait_for_timeout(1200)
        pag.screenshot(path=destino / "04-revelando.png")
        pag.wait_for_function("document.querySelectorAll('#tira .fotograma:not(.pendiente)').length >= 2", timeout=30000)
        pag.wait_for_timeout(500)
        pag.screenshot(path=destino / "05-hecha.png")
        pag.click("#a-favorita")
        pag.click(".ficha-prompt summary")
        pag.screenshot(path=destino / "06-ficha.png")

        # transformar una foto subida
        pag.click("#encargo .modos label:nth-child(2)")
        pag.set_input_files("#subir", str(ruta_foto))
        pag.fill("#descripcion", "La misma escena pintada al óleo")
        pag.screenshot(path=destino / "07-transformar.png")
        pag.click("#generar")
        pag.wait_for_function("document.querySelectorAll('#tira .fotograma:not(.pendiente)').length >= 4", timeout=60000)

        # retocar la última
        pag.click("#a-retocar")
        pag.wait_for_selector("#pincel:not([hidden])")
        pag.wait_for_timeout(300)
        caja = pag.locator("#pincel").bounding_box()
        pag.mouse.move(caja["x"] + caja["width"] * .3, caja["y"] + caja["height"] * .5)
        pag.mouse.down()
        for i in range(12):
            pag.mouse.move(caja["x"] + caja["width"] * (.3 + i * .03), caja["y"] + caja["height"] * (.5 + (i % 3) * .03))
        pag.mouse.up()
        pag.fill("#descripcion", "Un gato negro sentado en la roca")
        pag.screenshot(path=destino / "08-retocar.png")
        pag.click("#generar")
        pag.wait_for_function("document.querySelectorAll('#tira .fotograma:not(.pendiente)').length >= 6", timeout=60000)
        pag.wait_for_timeout(400)
        pag.screenshot(path=destino / "09-retocada.png")

        # ampliar
        pag.click("#encargo .modos label:nth-child(1)")
        pag.click("#a-ampliar")
        pag.wait_for_function("document.querySelectorAll('#tira .fotograma:not(.pendiente)').length >= 7"
                              " && !document.querySelector('#tira .pendiente')", timeout=60000)

        # galería y cuenta
        pag.click("a[data-vista=galeria]")
        pag.wait_for_selector("#hoja li")
        pag.wait_for_timeout(500)
        pag.screenshot(path=destino / "10-galeria.png")
        pag.click("#gal-elegir")
        pag.click("#hoja li:nth-child(2) button")
        pag.screenshot(path=destino / "11-galeria-elegir.png")
        pag.click("#gal-cancelar")
        pag.click("a[data-vista=cuenta]")
        pag.wait_for_timeout(400)
        pag.screenshot(path=destino / "12-cuenta.png", full_page=True)

        # móvil, con la misma sesión
        movil = nav.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True,
                                storage_state=ctx.storage_state())
        pm = movil.new_page()
        pm.on("pageerror", lambda e: errores.append(f"móvil: {e}"))
        pm.goto(base + "/")
        pm.wait_for_selector("#app:not([hidden])")
        pm.wait_for_timeout(800)
        pm.screenshot(path=destino / "13-movil.png")
        pm.screenshot(path=destino / "14-movil-entero.png", full_page=True)
        pm.goto(base + "/galeria")
        pm.wait_for_timeout(800)
        pm.screenshot(path=destino / "15-movil-galeria.png")
        nueva = nav.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, is_mobile=True).new_page()
        nueva.goto(base + "/")
        nueva.wait_for_selector("#acceso:not([hidden])")
        nueva.screenshot(path=destino / "16-movil-acceso.png")
        nav.close()

    app.cola.parar()
    srv.shutdown()
    bd.cerrar()
    tmp.cleanup()
    errores = [e for e in errores if "/estilos/" not in e]
    print("\n".join(errores) if errores else "Sin errores en la consola.")
    print(f"Capturas en {destino}")
    return 1 if errores else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "capturas"))
