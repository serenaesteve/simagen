"""Lee los pesos de un .pth de PyTorch sin PyTorch y sin ejecutar nada del archivo.

Un .pth es un ZIP con un pickle (data.pkl) y los datos de cada tensor aparte. El pickle solo puede
pedir las cuatro clases de abajo; cualquier otra cosa se rechaza (un pickle normal podría ejecutar
código, este no).
"""

import pickle
import zipfile
from collections import OrderedDict

import numpy as np

_TIPOS = {"FloatStorage": np.float32, "HalfStorage": np.float16, "DoubleStorage": np.float64,
          "LongStorage": np.int64, "IntStorage": np.int32}


class _Almacen:
    def __init__(self, nombre):
        self.nombre = nombre


def _rehacer_tensor(almacen, desplazamiento, forma, pasos, *_):
    datos, tipo = almacen
    n = int(np.prod(forma)) if forma else 1
    plano = np.frombuffer(datos, dtype=tipo)
    if not forma:
        return plano[desplazamiento].copy()
    elemento = plano.itemsize
    return np.lib.stride_tricks.as_strided(plano[desplazamiento:], shape=forma,
                                           strides=[p * elemento for p in pasos]).copy() if n else np.zeros(forma, tipo)


class _Lector(pickle.Unpickler):
    def __init__(self, archivo, zipf, raiz):
        super().__init__(archivo)
        self.zipf, self.raiz = zipf, raiz

    def find_class(self, modulo, nombre):
        if modulo == "collections" and nombre == "OrderedDict":
            return OrderedDict
        if modulo == "torch._utils" and nombre == "_rebuild_tensor_v2":
            return _rehacer_tensor
        if modulo == "torch" and nombre in _TIPOS:
            return _Almacen(nombre)
        raise pickle.UnpicklingError(f"El archivo pide {modulo}.{nombre}, que no se permite")

    def persistent_load(self, pid):
        _, tipo, clave, _lugar, _n = pid
        datos = self.zipf.read(f"{self.raiz}/data/{clave}")
        return datos, _TIPOS[tipo.nombre]


def cargar(ruta):
    with zipfile.ZipFile(ruta) as z:
        pkl = next(n for n in z.namelist() if n.endswith("/data.pkl"))
        raiz = pkl.rsplit("/", 1)[0]
        with z.open(pkl) as f:
            return _Lector(f, z, raiz).load()
