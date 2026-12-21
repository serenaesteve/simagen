"""SBD embebido: la base «simagen» vive dentro de la carpeta de datos de la app, en el mismo proceso.

Las peticiones se atienden de una en una sobre la base (un cerrojo por proceso): cada orden y cada
transacción ven datos coherentes.
"""

import threading
from contextlib import contextmanager
from pathlib import Path

import sbd

BASE = "simagen"
DIR_MIGRACIONES = Path(__file__).with_name("migraciones")


def migraciones():
    return sorted((int(r.name[:3]), r) for r in DIR_MIGRACIONES.glob("[0-9][0-9][0-9]_*.sbd"))


class Conexion:
    """Lo que usa la app: ejecutar, consultar, una, valor y transaccion."""

    def __init__(self, ejecutor):
        self._e = ejecutor
        self._dentro = False

    def ejecutar(self, orden, params=()):
        return self._e(orden, list(params))

    def consultar(self, orden, params=()):
        return self.ejecutar(orden, params).dicts()

    def una(self, orden, params=()):
        filas = self.consultar(orden, params)
        return filas[0] if filas else None

    def valor(self, orden, params=()):
        return self.ejecutar(orden, params).scalar()

    @contextmanager
    def transaccion(self):
        if self._dentro:
            yield self
            return
        self.ejecutar("empezar")
        self._dentro = True
        try:
            yield self
        except BaseException:
            self._dentro = False
            self.ejecutar("deshacer")
            raise
        self._dentro = False
        self.ejecutar("confirmar")


class BaseDatos:
    def __init__(self, directorio):
        self.directorio = Path(directorio).resolve()
        self.directorio.mkdir(parents=True, exist_ok=True)
        self._cerrojo = threading.RLock()
        self._servidor = sbd.servidor(str(self.directorio))
        self.descripcion = f"SBD embebido en {self.directorio / (BASE + '.base')}"

    @contextmanager
    def conexion(self, quien="simagen"):
        with self._cerrojo:
            sesion = sbd.Sesion(self._servidor, BASE, etiqueta=quien)
            try:
                yield Conexion(sesion.ejecutar)
            finally:
                sesion.cerrar()

    def preparar(self):
        """Crea la base si no existe y aplica las migraciones pendientes, cada una en su transacción."""
        with self._cerrojo:
            if not self._servidor.existe(BASE):
                self._servidor.crear(BASE)
            with self.conexion("simagen · migraciones") as con:
                tablas = {fila[0] for fila in con.ejecutar("tablas").rows}
                version = 0
                if "ajustes" in tablas:
                    v = con.valor('buscar ajustes donde clave = "version_esquema" mostrar valor')
                    version = int(v) if v else 0
                for numero, ruta in migraciones():
                    if numero <= version:
                        continue
                    with con.transaccion():
                        con.ejecutar(ruta.read_text(encoding="utf-8"))
                        con.ejecutar('insertar o actualizar en ajustes { clave: "version_esquema", valor: ? }', [str(numero)])

    def copia_diaria(self, conservar=14):
        with self._cerrojo:
            return self._servidor.copia_diaria(conservar)

    def cerrar(self):
        with self._cerrojo:
            self._servidor.cerrar()
