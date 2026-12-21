"""Piezas comunes: errores de la API, límites por IP y el turno del modelo."""

import threading
import time
from collections import defaultdict, deque
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

ZONA = ZoneInfo("Europe/Madrid")


def ahora():
    return datetime.now(ZONA).strftime("%Y-%m-%d %H:%M:%S")


def hoy():
    return datetime.now(ZONA).date()


class ErrorApi(Exception):
    def __init__(self, estado, mensaje, campo=None):
        super().__init__(mensaje)
        self.estado, self.mensaje, self.campo = estado, mensaje, campo


class Desconectado(Exception):
    """Quien esperaba ha cerrado la página."""


class Limitador:
    def __init__(self, maximo, segundos):
        self.maximo, self.segundos = maximo, segundos
        self._golpes = defaultdict(deque)
        self._cerrojo = threading.Lock()

    def permitir(self, clave, anotar=True):
        limite = time.monotonic() - self.segundos
        with self._cerrojo:
            cola = self._golpes[clave]
            while cola and cola[0] < limite:
                cola.popleft()
            if len(cola) >= self.maximo:
                return False
            if anotar:
                cola.append(time.monotonic())
            return True

    def anotar(self, clave):
        with self._cerrojo:
            self._golpes[clave].append(time.monotonic())


class Turno:
    """El 7b atiende una cosa cada vez (lo comparten varias apps del servidor). Quien espera recibe
    su puesto en la cola."""

    def __init__(self):
        self._cond = threading.Condition()
        self._cola = []
        self._ocupado = False

    @contextmanager
    def esperar(self, al_evento=None):
        with self._cond:
            billete = object()
            self._cola.append(billete)
            try:
                puesto = None
                while self._ocupado or self._cola[0] is not billete:
                    nuevo = self._cola.index(billete) + (1 if self._ocupado else 0)
                    if nuevo != puesto and al_evento:
                        puesto = nuevo
                        al_evento({"tipo": "cola", "puesto": nuevo})
                    self._cond.wait(3)
            finally:
                self._cola.remove(billete)
                self._cond.notify_all()
            self._ocupado = True
        try:
            yield
        finally:
            with self._cond:
                self._ocupado = False
                self._cond.notify_all()
