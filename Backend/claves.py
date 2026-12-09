import hashlib
import hmac
import secrets

ALGORITMO = "pbkdf2_sha256"
ITERACIONES = 200000


def hash_clave(clave: str) -> str:
    sal = secrets.token_bytes(16)
    resumen = hashlib.pbkdf2_hmac("sha256", clave.encode(), sal, ITERACIONES)
    return f"{ALGORITMO}${ITERACIONES}${sal.hex()}${resumen.hex()}"


def clave_correcta(clave: str, guardada: str) -> bool:
    try:
        algoritmo, iteraciones, sal, resumen = guardada.split("$")
        calculado = hashlib.pbkdf2_hmac("sha256", clave.encode(), bytes.fromhex(sal), int(iteraciones))
    except (AttributeError, ValueError):
        return False
    return algoritmo == ALGORITMO and hmac.compare_digest(calculado.hex(), resumen)


HASH_FALSO = hash_clave(secrets.token_hex(16))
