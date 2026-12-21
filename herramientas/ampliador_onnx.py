#!/usr/bin/env python3
"""Convierte realesr-general-x4v3.pth (Real-ESRGAN, SRVGGNetCompact, BSD-3) en un modelo ONNX para
onnxruntime, sin PyTorch. Solo hace falta el paquete «onnx» para esta conversión (una vez).

    python3 herramientas/ampliador_onnx.py modelos/originales/realesr-general-x4v3.pth modelos/ampliador-x4.onnx

La red: conv 3→64 + PReLU, 32 × (conv 64→64 + PReLU), conv 64→48, pixel shuffle ×4 y, sumada,
la imagen de entrada ampliada ×4 por vecino más cercano (la red solo aprende el detalle que falta).
"""

import sys
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from api import pth  # noqa: E402


def construir(origen, destino):
    pesos = pth.cargar(origen)
    pesos = pesos.get("params_ema") or pesos.get("params") or pesos
    nodos, iniciales = [], []
    entrada = "x"
    capa = entrada
    indices = sorted({int(k.split(".")[1]) for k in pesos})
    for i in indices:
        w = pesos[f"body.{i}.weight"].astype(np.float32)
        if w.ndim == 4:                                   # convolución 3×3
            iniciales += [numpy_helper.from_array(w, f"w{i}"),
                          numpy_helper.from_array(pesos[f"body.{i}.bias"].astype(np.float32), f"b{i}")]
            nodos.append(helper.make_node("Conv", [capa, f"w{i}", f"b{i}"], [f"c{i}"], pads=[1, 1, 1, 1], kernel_shape=[3, 3]))
            capa = f"c{i}"
        else:                                             # PReLU por canal
            iniciales.append(numpy_helper.from_array(w.reshape(-1, 1, 1), f"p{i}"))
            nodos.append(helper.make_node("PRelu", [capa, f"p{i}"], [f"a{i}"]))
            capa = f"a{i}"
    nodos.append(helper.make_node("DepthToSpace", [capa], ["detalle"], blocksize=4, mode="CRD"))
    iniciales.append(numpy_helper.from_array(np.array([1, 1, 4, 4], dtype=np.float32), "escala"))
    nodos.append(helper.make_node("Resize", [entrada, "", "escala"], ["base"], mode="nearest"))
    nodos.append(helper.make_node("Add", ["detalle", "base"], ["y"]))
    grafo = helper.make_graph(
        nodos, "realesr-general-x4v3",
        [helper.make_tensor_value_info("x", TensorProto.FLOAT, [1, 3, "alto", "ancho"])],
        [helper.make_tensor_value_info("y", TensorProto.FLOAT, [1, 3, "alto4", "ancho4"])], iniciales)
    modelo = helper.make_model(grafo, opset_imports=[helper.make_opsetid("", 17)], producer_name="simagen")
    modelo.ir_version = 8
    onnx.checker.check_model(modelo)
    onnx.save(modelo, destino)


if __name__ == "__main__":
    construir(sys.argv[1], sys.argv[2])
    print(f"✓ {sys.argv[2]}")
