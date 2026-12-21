"""Cifrado de los datos de cada cuenta.

Cada cuenta tiene su clave de datos (32 bytes al azar). Con ella se cifra, con AES-256-GCM, la clave
privada X25519 de la cuenta, que es la que abre sus imágenes. La clave de datos nunca se guarda en
claro; se guarda «envuelta» (cifrada) tres veces:

  · con la contraseña (PBKDF2-SHA256, sal propia): para entrar;
  · con la clave de recuperación que se enseña al crear la cuenta: por si olvida la contraseña;
  · con el token de cada sesión abierta: para leer la cuenta mientras dura la sesión. En la base
    solo está la huella del token, así que la base sola no basta para abrir nada.

Cada dato cifrado va atado (datos asociados de GCM) a su cuenta y a su sitio: no se puede copiar
una imagen de una cuenta a otra, ni sus datos a otra imagen, sin que falle al abrirla.

Las imágenes las genera una cola, sin la sesión de nadie: se «sellan» con la clave pública de la
cuenta (X25519 + HKDF-SHA256 + AES-GCM) y solo la cuenta, con su clave privada, las puede abrir.
"""

import base64
import hashlib
import hmac
import json
import os
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

VERSION = "r1"
ITERACIONES = 600_000
# La clave de recuperación: 24 letras y cifras sin las que se confunden (0/O, 1/I/L), en grupos de 4.
ALFABETO = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


class ClaveIncorrecta(Exception):
    """La clave no abre ese dato (o el dato se ha tocado)."""


def _b64(datos):
    return base64.urlsafe_b64encode(datos).decode("ascii").rstrip("=")


def _de_b64(texto):
    return base64.urlsafe_b64decode(texto + "=" * (-len(texto) % 4))


def nueva_clave():
    return secrets.token_bytes(32)


def cifrar(clave, datos, lugar):
    """bytes → «r1.<nonce+cifrado en base64>». `lugar` (texto) es el dato asociado."""
    nonce = os.urandom(12)
    return f"{VERSION}.{_b64(nonce + AESGCM(clave).encrypt(nonce, datos, lugar.encode()))}"


def descifrar(clave, texto, lugar):
    try:
        version, cuerpo = texto.split(".", 1)
        crudo = _de_b64(cuerpo)
        if version != VERSION or len(crudo) < 28:
            raise ValueError
        return AESGCM(clave).decrypt(crudo[:12], crudo[12:], lugar.encode())
    except (ValueError, InvalidTag, AttributeError):
        raise ClaveIncorrecta() from None


def cifrar_texto(clave, texto, lugar):
    return cifrar(clave, texto.encode("utf-8"), lugar)


def descifrar_texto(clave, texto, lugar):
    return descifrar(clave, texto, lugar).decode("utf-8")


def cifrar_json(clave, valor, lugar):
    return cifrar(clave, json.dumps(valor, ensure_ascii=False, separators=(",", ":")).encode("utf-8"), lugar)


def descifrar_json(clave, texto, lugar):
    return json.loads(descifrar(clave, texto, lugar))


# ── envolver la clave de datos ─────────────────────────────────────────

def envolver_con_secreto(clave_datos, secreto, lugar, iteraciones=None):
    """Para la contraseña y la clave de recuperación: «sal$iteraciones$envuelta»."""
    iteraciones = iteraciones or ITERACIONES
    sal = secrets.token_bytes(16)
    kek = hashlib.pbkdf2_hmac("sha256", secreto.encode("utf-8"), sal, iteraciones)
    return f"{_b64(sal)}${iteraciones}${cifrar(kek, clave_datos, lugar)}"


def abrir_con_secreto(envuelta, secreto, lugar):
    try:
        sal, iteraciones, cuerpo = envuelta.split("$", 2)
        kek = hashlib.pbkdf2_hmac("sha256", secreto.encode("utf-8"), _de_b64(sal), int(iteraciones))
    except (ValueError, AttributeError):
        raise ClaveIncorrecta() from None
    return descifrar(kek, cuerpo, lugar)


def _clave_de_token(token):
    # el token ya trae 256 bits al azar: basta con separar su uso del de la huella que se guarda
    return hmac.new(token.encode("utf-8"), b"simagen/clave-de-sesion", hashlib.sha256).digest()


def envolver_con_token(clave_datos, token, uid):
    return cifrar(_clave_de_token(token), clave_datos, f"sesion:{uid}")


def abrir_con_token(envuelta, token, uid):
    return descifrar(_clave_de_token(token), envuelta, f"sesion:{uid}")


# ── clave de recuperación ──────────────────────────────────────────────

def nueva_clave_rescate():
    letras = "".join(secrets.choice(ALFABETO) for _ in range(24))
    return "-".join(letras[i:i + 4] for i in range(0, 24, 4))


def normalizar_rescate(texto):
    """Acepta minúsculas, espacios y guiones: se queda con las letras y cifras, en grupos de 4."""
    limpio = "".join(c for c in str(texto or "").upper() if c.isascii() and c.isalnum())
    return "-".join(limpio[i:i + 4] for i in range(0, len(limpio), 4))


# ── la clave del servidor (no se usa en simagen; se queda por si hace falta) ─────────────────────────────────────────────

def clave_servidor(ruta):
    """La lee o, la primera vez, la crea (solo la puede leer el usuario del servicio)."""
    from pathlib import Path
    ruta = Path(ruta)
    try:
        clave = ruta.read_bytes()
        if len(clave) == 32:
            return clave
    except FileNotFoundError:
        pass
    clave = nueva_clave()
    fd = os.open(ruta, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(clave)
    return clave


# ── sellar para una cuenta (sin tener su clave) ───────────────────────

def nuevo_par():
    """(clave privada en bytes, clave pública en base64)."""
    privada = X25519PrivateKey.generate()
    from cryptography.hazmat.primitives.serialization import NoEncryption, PrivateFormat
    crudo = privada.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return crudo, _b64(privada.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))


def _clave_compartida(secreto, efimera, destino, lugar):
    return HKDF(hashes.SHA256(), 32, salt=efimera + destino, info=b"simagen-sello:" + lugar.encode()).derive(secreto)


def sellar(publica_b64, valor, lugar):
    """Cifra `valor` (JSON) para quien tiene la clave privada. Quien sella no puede volver a abrirlo."""
    destino = _de_b64(publica_b64)
    efimera = X25519PrivateKey.generate()
    pub_efimera = efimera.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    clave = _clave_compartida(efimera.exchange(X25519PublicKey.from_public_bytes(destino)), pub_efimera, destino, lugar)
    datos = json.dumps(valor, ensure_ascii=False, separators=(",", ":")).encode()
    nonce = os.urandom(12)
    return f"s1.{_b64(pub_efimera + nonce + AESGCM(clave).encrypt(nonce, datos, lugar.encode()))}"


def abrir_sellado(privada, texto, lugar):
    try:
        version, cuerpo = texto.split(".", 1)
        crudo = _de_b64(cuerpo)
        if version != "s1" or len(crudo) < 32 + 12 + 16:
            raise ValueError
        clave_priv = X25519PrivateKey.from_private_bytes(privada)
        destino = clave_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        pub_efimera, nonce, cifrado_ = crudo[:32], crudo[32:44], crudo[44:]
        clave = _clave_compartida(clave_priv.exchange(X25519PublicKey.from_public_bytes(pub_efimera)), pub_efimera, destino, lugar)
        return json.loads(AESGCM(clave).decrypt(nonce, cifrado_, lugar.encode()))
    except (ValueError, InvalidTag, TypeError) as err:
        raise ClaveIncorrecta() from err


def sellar_bytes(publica_b64, datos, lugar):
    """Como sellar, pero para un archivo (la imagen): bytes → bytes, sin base64."""
    destino = _de_b64(publica_b64)
    efimera = X25519PrivateKey.generate()
    pub_efimera = efimera.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    clave = _clave_compartida(efimera.exchange(X25519PublicKey.from_public_bytes(destino)), pub_efimera, destino, lugar)
    nonce = os.urandom(12)
    return b"S1" + pub_efimera + nonce + AESGCM(clave).encrypt(nonce, datos, lugar.encode())


def abrir_bytes(privada, crudo, lugar):
    try:
        if crudo[:2] != b"S1" or len(crudo) < 2 + 32 + 12 + 16:
            raise ValueError
        clave_priv = X25519PrivateKey.from_private_bytes(privada)
        destino = clave_priv.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        pub_efimera, nonce, cuerpo = crudo[2:34], crudo[34:46], crudo[46:]
        clave = _clave_compartida(clave_priv.exchange(X25519PublicKey.from_public_bytes(pub_efimera)), pub_efimera, destino, lugar)
        return AESGCM(clave).decrypt(nonce, cuerpo, lugar.encode())
    except (ValueError, InvalidTag, TypeError) as err:
        raise ClaveIncorrecta() from err
