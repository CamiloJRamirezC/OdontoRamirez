"""Cifrado de los datos de pacientes y de los respaldos.

- Cada ficha, consulta, motivo de cita, nota y documento se guarda cifrado con AES-256-GCM.
  La clave está en instance/clave_datos: sin ese archivo, la base de datos no se puede leer.
- Los respaldos (.odr) van cifrados con la «clave de respaldo» que elige el consultorio
  (scrypt + AES-256-GCM) e incluyen la clave de datos, para poder restaurarlos en otra PC.
"""
import base64
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIA = b"ODONTO-RESPALDO-1\n"
_claves = {}


class ErrorDeCifrado(Exception):
    pass


def ruta_clave(carpeta):
    return Path(carpeta) / "clave_datos"


def _escribir_privado(ruta, texto):
    tmp = ruta.with_name(ruta.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(texto)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, ruta)


def preparar_clave(carpeta, hay_datos):
    """Crea la clave la primera vez. Si ya hay datos y falta la clave, no inventa una nueva."""
    ruta = ruta_clave(carpeta)
    if not ruta.exists():
        if hay_datos:
            raise ErrorDeCifrado(f"Falta el archivo {ruta}: sin él no se pueden leer las fichas. "
                                 "Restaurá un respaldo (.odr) o recuperá ese archivo.")
        _escribir_privado(ruta, base64.b64encode(os.urandom(32)).decode())
    _claves.pop(str(ruta), None)


def cambiar_clave(carpeta, clave):
    ruta = ruta_clave(carpeta)
    _escribir_privado(ruta, base64.b64encode(clave).decode())
    _claves.pop(str(ruta), None)


def clave_datos(carpeta):
    ruta = str(ruta_clave(carpeta))
    if ruta not in _claves:
        _claves[ruta] = base64.b64decode(Path(ruta).read_text(encoding="ascii"))
    return _claves[ruta]


def _carpeta():
    from flask import current_app
    return current_app.instance_path


def cifrar(valor, contexto):
    """valor (dict, lista o texto) -> texto cifrado. `contexto` ata el dato a su tabla."""
    nonce = os.urandom(12)
    claro = json.dumps(valor, ensure_ascii=False).encode("utf-8")
    return base64.b64encode(nonce + AESGCM(clave_datos(_carpeta())).encrypt(nonce, claro, contexto.encode())).decode()


def descifrar(texto, contexto):
    if not texto:
        return None
    crudo = base64.b64decode(texto)
    try:
        return json.loads(AESGCM(clave_datos(_carpeta())).decrypt(crudo[:12], crudo[12:], contexto.encode()))
    except InvalidTag as e:
        raise ErrorDeCifrado("Un dato no se pudo descifrar: la clave no corresponde a esta base "
                             "o el registro fue alterado.") from e


# ---------------------------------------------------------------- respaldos

def derivar(clave_respaldo, sal):
    return Scrypt(salt=sal, length=32, n=2 ** 16, r=8, p=1).derive(clave_respaldo.strip().encode("utf-8"))


def empaquetar(contenido, llave, sal):
    nonce = os.urandom(12)
    return MAGIA + sal + nonce + AESGCM(llave).encrypt(nonce, contenido, MAGIA)


def desempaquetar(paquete, clave_respaldo):
    if not paquete.startswith(MAGIA):
        raise ErrorDeCifrado("Ese archivo no es un respaldo de Odonto Ramírez (.odr).")
    resto = paquete[len(MAGIA):]
    sal, nonce, cifrado = resto[:16], resto[16:28], resto[28:]
    try:
        return AESGCM(derivar(clave_respaldo, sal)).decrypt(nonce, cifrado, MAGIA)
    except InvalidTag as e:
        raise ErrorDeCifrado("La clave de respaldo no es correcta o el archivo está dañado.") from e
