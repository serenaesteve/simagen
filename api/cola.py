"""La cola: un solo trabajador para toda la web, porque la CPU es una.

Hace las cosas de una en una y sin solaparlas: si el modelo de lenguaje y el de imagen se pisan los
núcleos, los dos van muchísimo más lentos. Las mejoras de texto (cortas) pasan delante de las imágenes,
pero nunca interrumpen una que ya se está generando.

Cada trabajo guarda sus eventos en orden. La web los lee desde el último que vio, así que si se
recarga la página, se vuelve a enganchar al trabajo sin perder nada. Los trabajos acabados se
olvidan a los 15 minutos; lo que importa (la imagen) ya está guardado.
"""

import secrets
import sys
import threading
import time
import traceback
from collections import deque

OLVIDAR = 15 * 60
MAX_COLA = 40
MAX_POR_PERSONA = 4


class ColaLlena(Exception):
    pass


class Trabajo:
    def __init__(self, uid, tipo, hacer, resumen=None):
        self.id = secrets.token_urlsafe(9)
        self.uid = uid
        self.tipo = tipo                  # «mejora» o «imagen»
        self.hacer = hacer                # hacer(trabajo) → evento final (dict)
        self.resumen = resumen or {}      # lo que la web necesita para pintarlo en la cola (sin datos privados en el registro)
        self.eventos = []
        self.estado = "cola"
        self.cancelar = False
        self.creado = time.monotonic()
        self.terminado = None
        self._cond = threading.Condition()

    def emitir(self, evento):
        with self._cond:
            self.eventos.append(evento)
            self._cond.notify_all()

    def esperar(self, desde, segundos=25):
        """Los eventos a partir de `desde`; si no hay ninguno nuevo, espera un rato a que llegue."""
        with self._cond:
            if len(self.eventos) <= desde and self.terminado is None:
                self._cond.wait(segundos)
            return self.eventos[desde:], self.terminado is not None

    def acabar(self, estado):
        with self._cond:
            self.estado = estado
            self.terminado = time.monotonic()
            self._cond.notify_all()

    def ficha(self):
        return {"id": self.id, "tipo": self.tipo, "estado": self.estado, **self.resumen}


class Cola:
    def __init__(self):
        self._cond = threading.Condition()
        self._rapidos = deque()
        self._imagenes = deque()
        self._todos = {}
        self.actual = None
        self._parar = False
        self._hilo = threading.Thread(target=self._trabajar, name="simagen-cola", daemon=True)
        self._hilo.start()

    # ── poner y quitar ────────────────────────────────────────────────

    def poner(self, trabajo):
        with self._cond:
            self._limpiar()
            pendientes = [t for t in self._pendientes() if t.uid == trabajo.uid and t.tipo == trabajo.tipo]
            if trabajo.tipo == "imagen" and len(pendientes) >= MAX_POR_PERSONA:
                raise ColaLlena("Ya tienes varias imágenes en la cola. Espera a que salga alguna.")
            if trabajo.tipo == "mejora" and pendientes:
                raise ColaLlena("Ya se está mejorando una descripción tuya.")
            if len(self._imagenes) >= MAX_COLA and trabajo.tipo == "imagen":
                raise ColaLlena("La cola está llena ahora mismo. Prueba dentro de un rato.")
            (self._rapidos if trabajo.tipo == "mejora" else self._imagenes).append(trabajo)
            self._todos[trabajo.id] = trabajo
            self._avisar_puestos()
            self._cond.notify_all()
        return trabajo

    def trabajo(self, uid, tid):
        with self._cond:
            t = self._todos.get(tid)
            return t if t and t.uid == uid else None

    def de(self, uid):
        """Los trabajos de una persona que aún no han terminado (o que acaban de terminar)."""
        with self._cond:
            self._limpiar()
            return [t for t in self._todos.values() if t.uid == uid and t.tipo == "imagen"]

    def cancelar(self, uid, tid):
        with self._cond:
            t = self._todos.get(tid)
            if not t or t.uid != uid or t.terminado is not None:
                return False
            t.cancelar = True
            for fila in (self._rapidos, self._imagenes):
                if t in fila:
                    fila.remove(t)
                    t.emitir({"tipo": "cancelado"})
                    t.acabar("cancelado")
                    self._avisar_puestos()
            return True

    def cancelar_de(self, uid):
        for t in self.de(uid):
            self.cancelar(uid, t.id)

    def puesto(self, trabajo):
        with self._cond:
            return self._puesto(trabajo)

    def largo(self):
        with self._cond:
            return len(self._imagenes) + (1 if self.actual and self.actual.tipo == "imagen" else 0)

    def parar(self):
        with self._cond:
            self._parar = True
            self._cond.notify_all()
            if self.actual:
                self.actual.cancelar = True

    # ── por dentro ────────────────────────────────────────────────────

    def _pendientes(self):
        return list(self._rapidos) + list(self._imagenes) + ([self.actual] if self.actual else [])

    def _puesto(self, t):
        """Cuántos trabajos tiene delante (0: es el siguiente o ya va)."""
        if t is self.actual:
            return 0
        delante = 1 if self.actual else 0
        if t in self._rapidos:
            return delante + list(self._rapidos).index(t)
        if t in self._imagenes:
            return delante + len(self._rapidos) + list(self._imagenes).index(t)
        return 0

    def _avisar_puestos(self):
        for t in list(self._rapidos) + list(self._imagenes):
            puesto = self._puesto(t)
            if t.eventos and t.eventos[-1].get("tipo") == "cola" and t.eventos[-1].get("puesto") == puesto:
                continue
            t.emitir({"tipo": "cola", "puesto": puesto})

    def _limpiar(self):
        ahora = time.monotonic()
        for tid, t in list(self._todos.items()):
            if t.terminado is not None and ahora - t.terminado > OLVIDAR:
                del self._todos[tid]

    def _siguiente(self):
        with self._cond:
            while not self._parar and not self._rapidos and not self._imagenes:
                self._cond.wait(30)
                self._limpiar()
            if self._parar:
                return None
            t = (self._rapidos or self._imagenes).popleft()
            self.actual = t
            t.estado = "en marcha"
            self._avisar_puestos()
            return t

    def _trabajar(self):
        while True:
            t = self._siguiente()
            if t is None:
                return
            try:
                final = t.hacer(t)
                if t.cancelar:
                    t.emitir({"tipo": "cancelado"})
                    t.acabar("cancelado")
                else:
                    t.emitir(final)
                    t.acabar(final.get("tipo", "hecho"))
            except Exception as err:  # noqa: BLE001
                from .motor import Cancelado
                if isinstance(err, Cancelado) or t.cancelar:
                    t.emitir({"tipo": "cancelado"})
                    t.acabar("cancelado")
                else:
                    mensaje = getattr(err, "mensaje_publico", None) or "No se ha podido generar. Vuelve a intentarlo."
                    print(f"cola: el trabajo {t.tipo} ha fallado: {err!r}", file=sys.stderr, flush=True)
                    if not getattr(err, "mensaje_publico", None):
                        traceback.print_exc(file=sys.stderr)
                    t.emitir({"tipo": "error", "error": mensaje})
                    t.acabar("error")
            finally:
                with self._cond:
                    self.actual = None
                    self._avisar_puestos()
