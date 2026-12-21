#!/bin/bash
# Descarga y compila stable-diffusion.cpp (solo CPU; con -DSD_CUDA=ON usaría una GPU NVIDIA) y deja sd-cli en motor/bin.
#   bash motor/compilar.sh            # o: bash motor/compilar.sh -DSD_CUDA=ON
set -euo pipefail
cd "$(dirname "$0")"
[ -d src ] || git clone --recursive --depth 1 https://github.com/leejet/stable-diffusion.cpp src
cmake -S src -B src/build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=ON -DSD_BUILD_SHARED_LIBS=OFF "$@"
cmake --build src/build -j"$(nproc)" --config Release --target sd-cli
install -D -m 755 src/build/bin/sd-cli bin/sd-cli
echo "sd-cli listo: $(bin/sd-cli --version 2>&1 | head -1)"
