"""Con el permiso de Google caducado, no se pregunta a Google en cada frase.

EL FALLO

Google caduca el permiso a los 7 días en modo Testing. A partir de ahí,
cada "¿qué tengo?", cada tarea nueva y cada vuelta del vigilante de avisos
volvía a pedir la renovación, esperaba a que Google dijera que no y dejaba
otro invalid_grant en jarvis.log. Mismo resultado, pagado cada vez.

Aquí se comprueba que tras un fallo se contesta "no" sin salir a la red,
que se vuelve a probar pasado un rato y que, si token.json cambia (has
vuelto a dar el permiso), se reintenta en el acto.

Sin red ni librerías de Google: corre en el CI.

Uso:  python test_espera_google.py
"""

import sys

sys.stdout.reconfigure(encoding="utf-8")

import calendario
import correo

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"  -> {obtenido!r}, esperaba {esperado!r}"))


# Reloj y token de mentira
reloj = [1000.0]
huella = [1.0]


def nueva_espera():
    return calendario.Espera(reloj=lambda: reloj[0], huella=lambda: huella[0])


print("Espera: cuándo se vuelve a preguntar a Google")
e = nueva_espera()
caso("sin fallos, se pregunta", e.activa(), False)
e.fallo()
caso("recién fallado, no se pregunta", e.activa(), True)
reloj[0] += calendario.REINTENTO_S - 1
caso("antes de la pausa, sigue sin preguntar", e.activa(), True)
reloj[0] += 2
caso("pasada la pausa, se vuelve a probar", e.activa(), False)

e.fallo()
huella[0] = 2.0
caso("token.json nuevo: se prueba ya", e.activa(), False)

e.fallo()
e.bien()
caso("tras conectar bien, se olvida el fallo", e.activa(), False)

huella[0] = None
e.fallo()
caso("sin token.json tampoco se insiste", e.activa(), True)
huella[0] = 3.0
caso("y en cuanto aparece, se prueba", e.activa(), False)


def contador():
    """Sustituye config_oauth para contar cuántas veces se intenta conectar."""
    veces = [0]

    def config():
        veces[0] += 1
        return None             # como si fallara: no hay credenciales
    calendario.config_oauth = config
    return veces


original = calendario.config_oauth

print("\nCalendario: conectar() no insiste tras un fallo")
huella[0] = 1.0
reloj[0] = 1000.0
calendario._servicio = None
calendario._espera = nueva_espera()
veces = contador()
caso("primera vez: lo intenta", (calendario.conectar(), veces[0]), (None, 1))
caso("segunda vez: no lo intenta", (calendario.conectar(), veces[0]), (None, 1))
caso("el motivo sigue disponible para estado()",
     "credenciales" in (calendario._fallo or ""), True)
caso("interactivo (python calendario.py) siempre lo intenta",
     (calendario.conectar(interactivo=True), veces[0]), (None, 2))
reloj[0] += calendario.REINTENTO_S + 1
caso("pasada la pausa: lo intenta otra vez", (calendario.conectar(), veces[0]), (None, 3))

print("\nCorreo: lo mismo, con su propia espera")
correo._servicio = None
correo._espera = nueva_espera()
veces = contador()
caso("primera vez: lo intenta", (correo.conectar(), veces[0]), (None, 1))
caso("segunda vez: no lo intenta", (correo.conectar(), veces[0]), (None, 1))
huella[0] = 9.0
caso("token nuevo: lo intenta", (correo.conectar(), veces[0]), (None, 2))

calendario.config_oauth = original

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
