"""Guardar secretos cifrados con DPAPI, el almacén de Windows ligado a tu usuario.

POR QUÉ DPAPI

Jarvis guarda tres cosas que no deberían poder leerse copiando un fichero:

  - el permiso de Google (token): con él se lee tu Gmail y tu calendario
    sin saber tu contraseña;
  - la huella de tu voz: un dato biométrico;
  - la clave con la que se firma el registro de acciones.

DPAPI cifra con una clave que Windows deriva de tu sesión. Para quien copie
el fichero a otro equipo, o lo lea desde otra cuenta de usuario, es ruido.
No hay contraseña que inventar ni guardar: Windows ya la tiene.

LO QUE NO CUBRE

Un programa que corra con TU usuario, en TU sesión, puede pedirle a
Windows que lo descifre, igual que lo hace Jarvis. Es el límite de todo
cifrado en reposo: protege el fichero, no la sesión abierta. Contra
malware ya instalado no hay defensa desde dentro de la aplicación.

Fuera de Windows (el CI corre en Linux) no hay DPAPI: disponible() es
False y quien llama decide qué hacer, a la vista.

Stdlib pura salvo win32crypt, que se importa solo si existe.
"""

import secrets

import memoria


def _hay_dpapi():
    try:
        import win32crypt  # noqa: F401
        return True
    except Exception:
        return False


def _cifrar_dpapi(datos):
    import win32crypt
    return win32crypt.CryptProtectData(datos, "jarvis", None, None, None, 0)


def _descifrar_dpapi(datos):
    import win32crypt
    return win32crypt.CryptUnprotectData(datos, None, None, None, 0)[1]


# Sustituibles en los tests
cifrar = _cifrar_dpapi if _hay_dpapi() else None
descifrar = _descifrar_dpapi if _hay_dpapi() else None


def disponible():
    return cifrar is not None and descifrar is not None


# ---------------------------------------------------------------
# CLAVES: aleatorias, creadas la primera vez y guardadas cifradas
# ---------------------------------------------------------------

_cache = {}


def preparar():
    with memoria._conectar() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS secretos (
            nombre TEXT PRIMARY KEY,
            valor  BLOB NOT NULL)""")


def clave(nombre, largo=32):
    """La clave `nombre`: la crea la primera vez. None si no hay DPAPI.

    Se guarda en la base de datos, pero cifrada: tener la base no basta
    para tener la clave.
    """
    if not disponible():
        return None
    marca = (str(memoria.BASE), nombre)
    if marca in _cache:
        return _cache[marca]
    preparar()
    with memoria._conectar() as con:
        f = con.execute("SELECT valor FROM secretos WHERE nombre = ?", (nombre,)).fetchone()
        if f:
            valor = descifrar(bytes(f[0]))
        else:
            valor = secrets.token_bytes(largo)
            con.execute("INSERT INTO secretos (nombre, valor) VALUES (?, ?)",
                        (nombre, cifrar(valor)))
    _cache[marca] = valor
    return valor


def olvidar_cache():
    _cache.clear()
