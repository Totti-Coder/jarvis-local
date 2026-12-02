"""Quién decide si una acción se hace: un solo sitio, con reglas a la vista.

POR QUÉ

Hasta ahora cada barrera estaba donde hacía falta: la confirmación de
apagar en el servidor, la del correo en el popup, la del borrado por fecha
en otro método. Funcionaba, pero cada herramienta nueva tenía que acordarse
de poner la suya, y para dar más autonomía a Jarvis eso no escala: basta
un olvido.

Ahora toda acción pasa por ejecutar(), que decide con tres preguntas:

  1. ¿Qué riesgo tiene?        lectura · reversible · irreversible
  2. ¿De dónde sale la orden?  de tu voz, de una rutina tuya, de un botón...
                               o de algo de FUERA (una web, un correo)
  3. ¿Va demasiado deprisa?    un límite por herramienta y por minuto/hora

y la respuesta es una de tres: se hace, se pregunta antes, o no se hace.
Lo que no está en el catálogo, no se hace (denegar por defecto).

LAS REGLAS, EN ORDEN

  - Herramienta desconocida                    -> no
  - Viene de fuera y no es solo leer           -> no, nunca
  - Irreversible y sin tu confirmación         -> se pregunta
  - Pasa de su límite                          -> no, y se dice por qué
  - El resto                                   -> se hace

Esto es lo que el OWASP Top 10 para LLM llama controlar la "agencia
excesiva" (LLM06) y la inyección indirecta (LLM01): no basta con que el
modelo diga lo correcto, tiene que ser imposible que haga lo incorrecto.
Los límites cubren el consumo sin control (LLM10): un bucle o una
inyección no puede mandar cincuenta correos seguidos.

Y todo, se haga o no, queda en el registro (ver auditoria.py).

Stdlib pura y con el reloj inyectable: corre en el CI.
"""

import re
import time
import unicodedata
from collections import defaultdict, deque

import auditoria
import voz_propia

LECTURA, REVERSIBLE, IRREVERSIBLE = 0, 1, 2
NOMBRE_NIVEL = {LECTURA: "lectura", REVERSIBLE: "reversible", IRREVERSIBLE: "irreversible"}

# De dónde puede salir una orden. Solo "externo" es de fuera: lo que llega
# de una web, un correo o un documento, escrito por cualquiera
ORIGENES = {"voz", "rutina", "boton", "sistema", "externo", "programada"}


def _sin_tildes(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _control_sistema(args):
    accion = _sin_tildes((args or {}).get("accion", ""))
    # Apagar y reiniciar pierden lo que no esté guardado
    return IRREVERSIBLE if ("apagar" in accion or "reiniciar" in accion) else REVERSIBLE


# El catálogo: toda herramienta que exista tiene que estar aquí, con su
# riesgo. Un número, o una función si depende de los argumentos
CATALOGO = {
    # Solo miran
    "que_hora_es": LECTURA, "listar_tareas": LECTURA, "el_tiempo": LECTURA,
    "buscar_en_web": LECTURA, "leer_correos": LECTURA, "leer_documento": LECTURA,
    # Se deshacen: papelera, volver a abrir, pausar
    "anadir_tarea": REVERSIBLE, "completar_tarea": REVERSIBLE,
    "recordar_dato": REVERSIBLE, "abrir_programa": REVERSIBLE,
    # Cerrar es educado (sin /F): la aplicación pregunta si guardas
    "cerrar_programa": REVERSIBLE, "reproducir": REVERSIBLE,
    "borrar_eventos": REVERSIBLE,        # la papelera los vuelve a crear
    "borrar_sesion": REVERSIBLE,         # también a la papelera
    "cronometro": REVERSIBLE, "temporizador": REVERSIBLE, "horas": REVERSIBLE,
    # Un atajo es un comando tuyo: no se sabe qué hace, así que no se trata
    # como lectura. Los marcados como peligrosos ya piden repetirlo
    "ejecutar_atajo": REVERSIBLE,
    "control_sistema": _control_sistema,
    # Sale del equipo y no vuelve
    "enviar_correo": IRREVERSIBLE,
}

# (cuántas, en cuántos segundos). Generosos para una persona hablando;
# imposibles de alcanzar salvo con un bucle o algo que no eres tú
LIMITES = {
    "enviar_correo": (5, 3600),
    "control_sistema": (10, 60),
    "abrir_programa": (10, 60),
    "cerrar_programa": (10, 60),
    "ejecutar_atajo": (5, 60),
    "reproducir": (10, 60),
    "buscar_en_web": (15, 60),
    "anadir_tarea": (30, 60),
    "completar_tarea": (30, 60),
    "borrar_eventos": (5, 60),
}


class Denegado(Exception):
    """La acción no se hace. El mensaje es lo que dirá Jarvis."""


class Confirmar(Exception):
    """La acción necesita un "sí" antes. El mensaje explica por qué."""


class Politica:
    def __init__(self, reloj=time.monotonic, registrar=None):
        self.reloj = reloj
        self.registrar = registrar or auditoria.apuntar
        self._usos = defaultdict(deque)

    def nivel(self, herramienta, args=None):
        r = CATALOGO.get(herramienta)
        return r(args) if callable(r) else r

    def decidir(self, herramienta, args=None, origen="voz", confirmado=False,
                identidad=None):
        """("permitir" | "confirmar" | "denegar", motivo). No ejecuta nada.

        `identidad` es lo que dijo voz_propia.py de quien habla: "verificada",
        "no_verificada", "poca_voz", "sin_alta" (no le has enseñado tu voz)
        o None (no venía de la voz: un botón, una rutina).
        """
        if origen not in ORIGENES:
            return "denegar", f"origen desconocido: {origen}"
        nivel = self.nivel(herramienta, args)
        if nivel is None:
            return "denegar", f"{herramienta} no está en la lista de acciones permitidas"
        if origen == "externo" and nivel > LECTURA:
            # Una web o un correo pueden traer "manda esto a tal sitio".
            # Lo que sale de ahí solo se lee, jamás se ejecuta
            return "denegar", "la orden venía de un contenido de fuera, no de ti"
        if nivel == IRREVERSIBLE and origen == "programada":
            # Lo que hace solo, sin nadie delante, nunca es irreversible:
            # ni confirmado. programadas.py ya no deja guardarlo; esto es la
            # segunda cerradura
            return "denegar", "lo programado no hace nada sin vuelta atrás"
        if nivel == IRREVERSIBLE and not confirmado:
            return "confirmar", "no tiene vuelta atrás"
        if (nivel == IRREVERSIBLE and origen == "voz"
                and identidad in ("no_verificada", "poca_voz")):
            # Un "sí" confirma que ALGUIEN quiere hacerlo; esto, que eres tú.
            # Sin voz enseñada ("sin_alta") se sigue como antes: es opcional
            return "denegar", voz_propia.frase_denegado(identidad)
        limite = LIMITES.get(herramienta)
        if limite:
            cuantas, segundos = limite
            usos = self._usos[herramienta]
            ahora = self.reloj()
            while usos and ahora - usos[0] > segundos:
                usos.popleft()
            if len(usos) >= cuantas:
                cuando = "en una hora" if segundos >= 3600 else "en un minuto"
                return "denegar", f"van {len(usos)} seguidas {cuando}, y es demasiado"
        return "permitir", ""

    def ejecutar(self, herramienta, args, funcion, origen="voz", frase="",
                 confirmado=False, identidad=None):
        """Decide, apunta y, si toca, ejecuta. Devuelve lo que devuelva
        `funcion`; si no se puede, lanza Denegado o Confirmar."""
        decision, motivo = self.decidir(herramienta, args, origen, confirmado, identidad)
        if identidad and self.nivel(herramienta, args) == IRREVERSIBLE:
            args = dict(args or {}, _voz=identidad)      # que conste en el registro
        if decision != "permitir":
            self.registrar(herramienta, args, decision, motivo, "", origen, frase)
            print(f"[politica] {decision} {herramienta}: {motivo}")
            if decision == "confirmar":
                raise Confirmar(motivo)
            raise Denegado(motivo)
        self._usos[herramienta].append(self.reloj())
        try:
            resultado = funcion()
        except Exception as e:
            self.registrar(herramienta, args, "permitir", "", f"error: {e}", origen, frase)
            raise
        self.registrar(herramienta, args, "permitir", "", _resumen(resultado),
                       origen, frase)
        return resultado

    def olvidar_usos(self):
        self._usos.clear()


def _resumen(resultado):
    if isinstance(resultado, tuple):          # correo.enviar: (ok, frase)
        return " ".join(str(x) for x in resultado)
    return "" if resultado is None else str(resultado)


def frase_denegado(motivo):
    return f"No lo hago: {motivo}."


# La que usa todo Jarvis. Una sola para que los límites cuenten de verdad
POLITICA = Politica()
decidir = POLITICA.decidir
ejecutar = POLITICA.ejecutar


# ---------------------------------------------------------------
# "PARA TODO": el freno de mano
# ---------------------------------------------------------------

_PARAR_TODO = re.compile(
    r"^(?:jarvis |oye |vale |eh )*"
    r"(?:para(?:lo)? todo|detente|detenlo todo|deten todo|alto|quieto|"
    r"frena|frena todo|stop todo|emergencia|para ya(?: todo)?|parate)"
    r"(?: jarvis| ya| por favor)*$")


def es_parar_todo(frase):
    t = " ".join(re.sub(r"[^a-z0-9 ]+", " ", _sin_tildes(frase)).split())
    return bool(_PARAR_TODO.match(t))
