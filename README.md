# simagen

simagen es un generador de imágenes con modelos que funcionan en el propio servidor, sin GPU y sin mandar nada a otras empresas. Escribes en español lo que quieres ver y la imagen aparece en el lienzo paso a paso, como una foto que se revela en la cubeta.

- **Crear** desde una descripción, con diez estilos (foto, cine, acuarela, óleo, ilustración, 3D, anime, lápiz, píxel o ninguno) y cinco formatos.
- **Mejorar la descripción**: un modelo de lenguaje amplía tu idea con luz, composición y ambiente, en español, para que la retoques antes de generar.
- **Transformar** una foto o un boceto tuyo, eligiendo cuánto cambia.
- **Retocar** solo la zona que pintas con el pincel.
- **Ampliar ×4** cualquier imagen de la galería.
- **Galería** con favoritas, búsqueda, borrado en bloque y descarga de todo en un ZIP.

Es una web con cuentas (registro abierto) y una cola compartida: todas las imágenes salen de la misma CPU, una detrás de otra, y cada cuenta tiene un límite diario.

## Cómo lo he planteado

- **Motor en C++.** Las imágenes las genera [stable-diffusion.cpp](https://github.com/leejet/stable-diffusion.cpp) con SD-Turbo y SDXL-Turbo, dos modelos destilados para dar una imagen buena en 1-4 pasos. Cada imagen es un proceso aparte: al terminar se libera toda la memoria y, si cancelas, se corta en seco.
- **Medido, no supuesto.** En un servidor de 8 núcleos sin GPU, una imagen de 512×512 tarda unos 28 s con SD-Turbo y unos 45 s con SDXL-Turbo. Lo que más tardaba era el decodificador final (19 s): por defecto uso TAESD, que tarda 2 s y casi no se distingue. El decodificador completo queda como «acabado fino».
- **El revelado es gratis.** La vista previa de cada paso sale de proyectar el espacio latente (64×64), que no cuesta nada. En la web se ve desenfocada y se va aclarando paso a paso. Con TAESD costaba 2,5 s por paso.
- **Un ampliador cien veces más rápido.** El Real-ESRGAN grande tardaba 260 s en ampliar una imagen. Uso su versión general ligera (1,2 M de parámetros): leo sus pesos sin PyTorch (con un lector de pickle que no ejecuta nada del archivo), reconstruyo la red en ONNX y la ejecuto con onnxruntime. Tarda 2 s y el resultado es prácticamente el mismo.
- **Retocar sin un modelo de retoque.** Los modelos turbo no están entrenados para repintar zonas. Para que dibujen un objeto y no una mancha, relleno antes la zona con la imagen difuminada, la regenero entera con SD-Turbo y luego vuelvo a pegar, píxel a píxel, todo lo que queda fuera de la máscara.
- **Traducir con un modelo pequeño.** Los modelos de imagen entienden inglés. qwen2.5:3b (en Ollama, en el mismo servidor) traduce la descripción en 2-4 s. Probé el 7b, pero era cuatro veces más lento y a veces se le escapaba texto en chino. El 3b solo traduce bien si las claves del JSON están en inglés, así que el encargo está escrito así.
- **La CPU es una.** El modelo de lenguaje y el de imagen nunca trabajan a la vez, porque si se pisan los núcleos van los dos muchísimo más lentos. Un solo trabajador hace la cola por turnos; las mejoras de texto pasan delante, pero nunca interrumpen una imagen.
- **Tres filtros.** No se generan desnudos, contenido sexual ni violencia explícita. Hay una lista de palabras antes de empezar, el modelo de lenguaje al traducir y un clasificador de imágenes (ViT en ONNX) que revisa cada imagen que se sube y cada imagen que sale. Lo que no pasa no se guarda.
- **Imágenes selladas.** Cada cuenta tiene un par de claves X25519. La cola sella cada imagen y su descripción con la clave pública (X25519 + HKDF + AES-256-GCM) sin necesitar tu sesión, y solo tu clave privada, guardada cifrada con tu contraseña, las puede abrir. En disco y en la base no hay nada en claro.
- **Base de datos propia.** Uso SBD, un motor de base de datos que he hecho yo, con su propio lenguaje de consultas en español, embebido en la aplicación.

## Arrancarlo en local

Hace falta Python 3.11 o más nuevo con `cryptography`, `Pillow`, `numpy` y `onnxruntime`, CMake y un compilador de C++, y Ollama con el modelo de lenguaje:

```bash
bash motor/compilar.sh          # descarga y compila stable-diffusion.cpp (con -DSD_CUDA=ON usa una GPU NVIDIA)
pip install onnx                # solo para preparar el ampliador, una vez
python3 instalar.py             # descarga y convierte los modelos (~7 GB) en ./modelos
ollama pull qwen2.5:3b
python3 servidor.py             # http://127.0.0.1:8116
```

Opciones útiles: `--datos CARPETA` (la base y las imágenes), `--modelos CARPETA`, `--limite N` (imágenes al día por cuenta, 60 por defecto) y `--sin-registro`. `SIMAGEN_HILOS` fija los núcleos que usa el motor.

Las miniaturas de los estilos se generan con el propio modelo: `python3 herramientas/estilos.py`.

## Pruebas

```bash
python3 -m unittest discover -s pruebas -t .
```

Las pruebas usan un motor, un clasificador y un modelo de lenguaje falsos, así que no hace falta ningún modelo. Recorren la API de punta a punta: cuentas y recuperación, crear varias con semillas seguidas, la traducción recordada, que otra cuenta no pueda ver ni tocar nada, los tres filtros, transformar, retocar (fuera de la máscara la imagen no cambia), ampliar, mejorar, el límite diario y cancelar, favoritas, exportar y borrar la cuenta. Comprueban también que en disco y en la base no hay nada en claro y que el lector de `.pth` rechaza un pickle malicioso.

`pruebas/navegador.py` recorre la web en un navegador de verdad con Playwright y guarda capturas en escritorio y en móvil.

## Estructura

```
servidor.py        servidor HTTP: rutas, sesiones, cabeceras de seguridad y la web
instalar.py        descarga y convierte los modelos
api/
  simagen.py       cuentas, encargos, galería y exportación
  cola.py          la cola: un trabajador, eventos que la web sigue con sondeo largo
  motor.py         sd-cli por dentro (pasos, vista previa, cancelar) y el ampliador ONNX
  ia.py            traducir y mejorar la descripción con Ollama
  filtro.py        las palabras y el clasificador de imágenes
  pth.py           leer pesos de PyTorch sin PyTorch y sin ejecutar nada
  cifrado.py       claves de cada cuenta y sellado X25519
  migraciones/     el esquema de la base
herramientas/      el ampliador a ONNX y las miniaturas de los estilos
motor/             compilar.sh (stable-diffusion.cpp se descarga en motor/src)
sbd/               el motor de base de datos
web/               la aplicación (HTML, CSS y JavaScript sin dependencias)
despliegue/        servicio de systemd, Apache y el guion para publicarlo
```

## Licencias de los modelos

SD-Turbo y SDXL-Turbo (Stability AI Community License), TAESD (MIT), Real-ESRGAN (BSD-3) y el clasificador [AdamCodd/vit-base-nsfw-detector](https://huggingface.co/AdamCodd/vit-base-nsfw-detector) (Apache-2.0). stable-diffusion.cpp tiene licencia MIT.
