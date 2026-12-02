"""Secretos cifrados: el permiso de Google y la firma del registro.

DPAPI se sustituye por un cifrado de juguete: aquí se prueba que lo que
debe ir cifrado no queda en claro, que se migra lo de antes y que el
registro firmado no se puede rehacer sin la clave. Corre en el CI.

Uso:  python test_secreto.py
"""

import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import memoria

CARPETA = Path(tempfile.mkdtemp())
memoria.BASE = CARPETA / "secreto.db"
memoria.preparar()

import secreto  # noqa: E402

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


def con_dpapi():
    secreto.cifrar = lambda b: b"DPAPI" + bytes(x ^ 0x5A for x in b)
    secreto.descifrar = lambda b: bytes(x ^ 0x5A for x in b[5:])
    secreto.olvidar_cache()


def sin_dpapi():
    secreto.cifrar = secreto.descifrar = None
    secreto.olvidar_cache()


print("Claves")
sin_dpapi()
caso("sin DPAPI no hay clave (y se dice, no se inventa)", secreto.clave("registro"), None)
con_dpapi()
k1 = secreto.clave("registro")
secreto.olvidar_cache()
caso("se crea una vez y se vuelve a leer igual", secreto.clave("registro"), k1)
caso("de 32 bytes aleatorios", len(k1), 32)
with sqlite3.connect(memoria.BASE) as con:
    guardada = bytes(con.execute("SELECT valor FROM secretos").fetchone()[0])
caso("en la base va cifrada, no en claro", k1 in guardada, False)

print("\nEl permiso de Google")
import calendario  # noqa: E402

calendario.TOKEN_PLANO = CARPETA / "token.json"
calendario.TOKEN_CIFRADO = CARPETA / "token.cifrado"
calendario.TOKEN = calendario.TOKEN_CIFRADO
permiso = {"token": "ya29.SECRETO", "refresh_token": "1//OTRO", "scopes": ["calendar", "gmail"]}
calendario.TOKEN_PLANO.write_text(json.dumps(permiso), encoding="utf-8")
caso("el token.json de antes se lee", calendario.leer_token(), permiso)
caso("y al leerlo se cifra y se borra el de en claro",
     (calendario.TOKEN_CIFRADO.exists(), calendario.TOKEN_PLANO.exists()), (True, False))
caso("en el fichero cifrado no aparece el token",
     b"ya29.SECRETO" in calendario.TOKEN_CIFRADO.read_bytes(), False)
nuevo = dict(permiso, token="ya29.RENOVADO")
calendario.guardar_token(json.dumps(nuevo))
caso("renovarlo lo vuelve a guardar cifrado",
     (calendario.leer_token(), b"RENOVADO" in calendario.TOKEN_CIFRADO.read_bytes()),
     (nuevo, False))
secreto.descifrar = lambda b: (_ for _ in ()).throw(OSError("otra cuenta de Windows"))
caso("en otra cuenta no se descifra: como si no hubiera permiso",
     calendario.leer_token(), None)
con_dpapi()

print("\nEl registro, firmado")
import auditoria  # noqa: E402

# Primero, un registro de antes de la firma (sin DPAPI)
sin_dpapi()
auditoria._preparadas.clear()
for i in range(4):
    auditoria.apuntar("anadir_tarea", {"texto": f"tarea {i}"})
caso("sin clave: cadena de huellas, entera", auditoria.verificar(), (True, 4))

con_dpapi()
auditoria._preparadas.clear()
auditoria.preparar()                                  # aquí se firma
caso("con clave: se firma lo de antes y sigue cuadrando", auditoria.verificar(), (True, 4))
auditoria.apuntar("abrir_programa", {"programa": "spotify"})
caso("y lo nuevo se firma también", auditoria.verificar(), (True, 5))


def reescribir_sin_clave():
    """Lo que haría alguien con tu disco pero sin tu sesión: rehacer la
    cadena entera, cambiando una línea y recalculando todas las huellas."""
    with sqlite3.connect(memoria.BASE) as con:
        filas = con.execute("SELECT id, cuando, origen, frase, herramienta, args, decision, "
                            "motivo, resultado FROM auditoria ORDER BY id").fetchall()
        previa = ""
        for f in filas:
            campos = list(f[1:])
            if f[0] == filas[1][0]:
                campos[7] = "nada que ver aquí"
            h = auditoria._huella(previa, campos)          # SIN clave
            con.execute("UPDATE auditoria SET resultado = ?, previa = ?, huella = ? WHERE id = ?",
                        (campos[7], previa, h, f[0]))
            previa = h


reescribir_sin_clave()
caso("rehacer la cadena entera sin la clave: se nota", auditoria.verificar()[0], False)

print("\nUn registro antiguo ya manipulado no se firma")
memoria.BASE = CARPETA / "otro.db"
memoria.preparar()
sin_dpapi()
auditoria._preparadas.clear()
for i in range(3):
    auditoria.apuntar("anadir_tarea", {"texto": f"tarea {i}"})
with sqlite3.connect(memoria.BASE) as con:
    con.execute("UPDATE auditoria SET resultado = 'tocado' WHERE id = 2")
con_dpapi()
auditoria._preparadas.clear()
auditoria.preparar()
with sqlite3.connect(memoria.BASE) as con:
    modo = con.execute("SELECT valor FROM auditoria_meta WHERE clave = 'firma'").fetchone()
caso("no se da por bueno: se queda sin firmar", modo, None)
caso("y verificar sigue diciendo dónde no cuadra", auditoria.verificar(), (False, 2))

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
