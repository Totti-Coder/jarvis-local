"""Servidor del asistente de voz.

Python captura el micro, transcribe, piensa y habla. El navegador es solo
la pantalla: se comunican por WebSocket.

Aqui vive UNA cosa: la conversacion. Todo lo demas esta en su modulo —
ajustes, audio, voz, escucha, router, redactor— y este fichero solo los
coordina.

Arrancar:  python servidor.py
Abrir:     http://localhost:8000
"""

import asyncio
import hashlib
import json
import re
import struct
import sys
import threading
import time
from collections import Counter, deque
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import llm
import uvicorn
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import buscar
import calendario
import correo
import actas
import auditoria
import aviso_escritorio
import contexto
import cronometro
import diario
import estado
import guardia
import horas
import memoria
import multimedia
import ordenes
import papelera
import perfil
import correo_riesgo
import documentos
import planificador
import politica
import programadas
import respaldo
import rutinas
import temporizador
import sistema
import voz_propia
from ajustes import (CORTE_POR_SILENCIO, FRECUENCIA, MAX_GRABACION_S,
                     MAX_TURNOS, MIN_HABLA_S, MODELO_LLM, MS_PARCIAL,
                     NUM_CTX, PROMPT_SISTEMA, SILENCIO_CORTE_S,
                     TEMPERATURA, VAD_VENTANA_S, VENTANA_PARCIAL_S)
from audio import Microfono, MicrofonoRemoto
from escucha import (OPCIONES_VAD, get_speech_timestamps, stt_bueno,
                     stt_rapido, transcribir)
from redactor import redactar_correo
from router import (CMDS_BORRADOR, destinatario_inventado, ejecutar, enrutar,
                    es_afirmacion, momento_en, pide_dejarlo, prompt_con_fecha)
from voz import (cortar_voz, frase_terminada, hablar, permitir_voz,
                 salida_voz_a)

AQUI = Path(__file__).parent

memoria.preparar()
horas.preparar()
# Lo que se borra se guarda antes, para poder deshacerlo (ver papelera.py).
# Va enganchado aqui y no dentro de memoria: asi los tests de memoria no
# escriben en la papelera y siguen dando lo mismo.
papelera.preparar()
# Lo que Jarvis no entiende se apunta para poder arreglarlo (ver diario.py)
diario.preparar()
# El registro de todo lo que hace (ver auditoria.py). Si al arrancar la
# cadena no cuadra, se dice: alguien ha tocado la base de datos
auditoria.preparar()
auditoria.limpiar()
voz_propia.preparar()
programadas.preparar()
print(f"  voz propia: {'aprendida' if voz_propia.alta() else 'sin aprender (opcional)'}"
      f"{'' if voz_propia.disponible() else ', falta el modelo'}")
_ok, _donde = auditoria.verificar()
if not _ok:
    print(f"  AVISO: el registro de acciones no cuadra desde la entrada {_donde}")
# Los pocos datos que Jarvis USA (ciudad, nombre, horario) van aparte de las
# frases sueltas, y lo que ya se contara antes se rescata una vez
perfil.preparar()
if perfil.migrar_de_datos():
    print(f"  perfil: {', '.join(f'{k}={v}' for k, v in perfil.todo().items())}")
memoria.al_borrar = papelera.apuntar_tareas
horas.al_borrar = papelera.apuntar_sesion
# Una copia al día de la base de datos: ahí están las tareas y las horas
# facturables, y no hay ninguna nube detrás que las guarde (ver respaldo.py)
try:
    _copia = respaldo.hacer(memoria.BASE)
    if _copia:
        print(f"  copia de seguridad: {_copia.name}")
except Exception as _e:
    print(f"  aviso: no se pudo hacer la copia de seguridad ({_e})")
# La agenda tambien lee Google Calendar. Se engancha aqui, en el servidor,
# y no dentro de memoria: asi los tests de memoria siguen sacando la lista
# solo de SQLite y dan lo mismo tengas lo que tengas en tu calendario.
if calendario.disponible():
    memoria.fuente_externa = calendario.eventos_para_agenda
    memoria.crear_externo = calendario.crear_evento
    memoria.borrar_externo = calendario.borrar_evento
    # Un evento borrado en Google NO se recupera: se vuelve a crear
    papelera.crear_externo = calendario.crear_evento
print("Listo.")
print(f"  {calendario.estado()}")
print(f"  {correo.estado()}")


# Pausa entre los pasos de una rutina. Abrir un programa tarda milisegundos,
# y sin ella el panel pasaba de vacío a todo hecho sin que se viera nada.
# No retrasa ningún paso respecto a lo que se enseña: cada marca sale
# cuando ese paso ha terminado de verdad.
PAUSA_PASO_S = 0.18

# ---------------------------------------------------------------
# LO QUE ES DEL SERVIDOR, NO DE LA PESTAÑA
#
# El cronometro y el temporizador vivian dentro de la conexion: uno por
# pestaña, y los dos se perdian al cerrar la ventana o reiniciar. Un
# pomodoro que desaparece al cerrar la pestaña no sirve para concentrarse.
# Ahora son unicos y se guardan en la base de datos (ver estado.py).
# ---------------------------------------------------------------

def ahora_servidor():
    """La hora del servidor, en un solo sitio.

    El cronometro y el temporizador cuentan con hora de pared porque se
    guardan en la base de datos. Pasa por aqui para que los tests puedan
    fijarla y no dependan de cuando se ejecuten.
    """
    return datetime.now()


estado.preparar()
CRONO = estado.cargar_crono()
TEMPORIZADOR = None          # {"fin": datetime, "segundos": int}
TAREA_TEMPORIZADOR = None
CONEXIONES = set()           # las pestañas abiertas ahora mismo


# Cada cuanto se mira si toca avisar de algo. Mas a menudo no aporta: los
# avisos van con diez minutos de antelacion.
AVISO_CADA_S = 20


def _solo_habla(audio):
    """Los tramos donde hay voz, sin los silencios: la huella de voz sale
    mejor, y los segundos que cuentan son los de habla de verdad."""
    try:
        tramos = get_speech_timestamps(audio, OPCIONES_VAD)
    except Exception:
        return audio
    if not tramos:
        return audio[:0]
    return np.concatenate([audio[t["start"]:t["end"]] for t in tramos])


def _enrutar_trozo(trozo):
    """El router para un trozo de un plan. Un atasco del modelo se avisa
    con "__atasco__" en vez de colgar el plan entero."""
    try:
        return enrutar(trozo)
    except llm.SeAtasco:
        return "__atasco__", None
    except Exception as e:
        print(f"[plan] router en {trozo!r}: {e}")
        return None, None


def recortar_historial(historial):
    """Quita los turnos viejos, dejando siempre el prompt de sistema."""
    if len(historial) > MAX_TURNOS + 1:
        del historial[1:3]


# ---------------------------------------------------------------
# SERVIDOR
# ---------------------------------------------------------------

app = FastAPI()
AQUI = Path(__file__).parent


# Three.js se sirve desde aquí, no desde un CDN: el asistente tiene que
# funcionar sin conexión, y una etiqueta <script src="https://..."> lo
# convertiría en mentira.
app.mount("/static", StaticFiles(directory=AQUI / "static"), name="static")


def version_interfaz():
    """Huella de los ficheros que se envían al navegador.

    Se calcula en cada conexión, no al arrancar: así vale también si se
    toca el HTML con el servidor ya en marcha.
    """
    huella = hashlib.sha1()
    for f in (AQUI / "index.html", AQUI / "static" / "nucleo.js"):
        try:
            huella.update(f.read_bytes())
        except OSError:
            pass
    return huella.hexdigest()[:12]


@app.middleware("http")
async def solo_hosts_conocidos(peticion, siguiente):
    # La misma lista que el WebSocket (ver guardia.py). Contra el DNS
    # rebinding: una web que se hace pasar por localhost llega con su
    # propio nombre en Host, y aquí se queda.
    if guardia._nombre_de(peticion.headers.get("host")) not in guardia.HOSTS:
        return PlainTextResponse("Host no permitido", status_code=400)
    respuesta = await siguiente(peticion)
    # Sin cabecera de caché, el navegador reutilizaba nucleo.js a su criterio:
    # tras actualizarlo, la página se recargaba sola (huella de versión) pero
    # con el .js viejo. "no-cache" no es "no guardar": guarda, pero pregunta
    # cada vez, y si no ha cambiado la respuesta es un 304 casi vacío.
    if peticion.url.path.startswith("/static/"):
        respuesta.headers["Cache-Control"] = "no-cache"
    return respuesta


@app.get("/")
async def raiz():
    # Sin no-cache, tras editar el HTML el navegador seguía sirviendo el
    # de su caché aunque se recargara, y parecía que el cambio no existía.
    return FileResponse(AQUI / "index.html",
                        headers={"Cache-Control": "no-store"})


async def guardar_y_pintar_crono():
    """El cronometro cambio: se guarda y se pinta en TODAS las pestañas."""
    await asyncio.to_thread(estado.guardar_crono, CRONO)
    for c in list(CONEXIONES):
        await c.enviar(tipo="crono", **CRONO.estado())


async def pintar_temporizador():
    for c in list(CONEXIONES):
        await c.enviar_temporizador()


async def poner_temporizador(segundos, ahora=None):
    """Uno solo para todo el servidor, y guardado: sobrevive a reiniciar."""
    global TEMPORIZADOR, TAREA_TEMPORIZADOR
    ahora = ahora or ahora_servidor()
    if TAREA_TEMPORIZADOR:
        TAREA_TEMPORIZADOR.cancel()
    TEMPORIZADOR = {"fin": ahora + timedelta(seconds=segundos),
                    "segundos": int(segundos)}
    await asyncio.to_thread(estado.guardar_temporizador,
                            TEMPORIZADOR["fin"], TEMPORIZADOR["segundos"])
    TAREA_TEMPORIZADOR = asyncio.create_task(_esperar_temporizador())


async def cancelar_temporizador():
    global TEMPORIZADOR, TAREA_TEMPORIZADOR
    if TAREA_TEMPORIZADOR:
        TAREA_TEMPORIZADOR.cancel()
    TEMPORIZADOR = TAREA_TEMPORIZADOR = None
    await asyncio.to_thread(estado.guardar_temporizador, None, 0)


async def _esperar_temporizador():
    """Espera a que acabe y lo dice, haya pestañas abiertas o no."""
    global TEMPORIZADOR, TAREA_TEMPORIZADOR
    while TEMPORIZADOR:
        queda = (TEMPORIZADOR["fin"] - ahora_servidor()).total_seconds()
        if queda <= 0:
            break
        await asyncio.sleep(min(queda, 30))
    if not TEMPORIZADOR:
        return
    total = TEMPORIZADOR["segundos"]
    TEMPORIZADOR = TAREA_TEMPORIZADOR = None
    await asyncio.to_thread(estado.guardar_temporizador, None, 0)
    await pintar_temporizador()
    # Si justo entonces estabas hablando, se espera a que quede libre: una
    # alarma que suena a destiempo molesta, pero una que no suena no sirve
    frase = temporizador.frase_acabado(total)
    while not await entregar(frase, "temporizador"):
        await asyncio.sleep(0.3)
    # "Cuando acabe el pomodoro, pon música"
    for p in await asyncio.to_thread(programadas.de_evento, "temporizador"):
        asyncio.create_task(_disparar_programada(p))


def _pestaña_libre():
    """Una pestaña que pueda hablar ahora mismo, o None.

    Libre es: ni grabando, ni pensando, ni hablando, y sin una pregunta en
    el aire. Un aviso que pise un "¿apago el ordenador?" se traga el "si".
    """
    for c in CONEXIONES:
        if not c.grabando and c.estado == "inactivo" and not c.pendiente["tipo"]:
            return c
    return None


async def entregar(frase, etiqueta="recordatorio"):
    """Hace llegar un aviso. Devuelve True si se entrego.

    Con una pestaña libre, por ahi: se ve escrito y se oye.
    Con las pestañas ocupadas, se espera a la siguiente vuelta.
    SIN pestañas, que es lo normal cuando no estas delante del navegador,
    se dice por los altavoces y se deja un aviso en la esquina de la
    pantalla. Si solo avisara con la pagina abierta, no serviria para
    acordarse de nada.
    """
    libre = _pestaña_libre()
    if libre:
        await libre.decir_suelto(frase, etiqueta)
        return True
    if CONEXIONES:
        return False                  # ocupadas: en la siguiente vuelta
    print(f"[aviso] sin pestañas abiertas: {frase}")
    await asyncio.to_thread(hablar, frase)
    await asyncio.to_thread(aviso_escritorio.mostrar, frase)
    return True


async def una_vuelta_de_avisos(ahora=None):
    """Mira si toca avisar de algo. Separada del bucle para poder probarla."""
    ahora = ahora or ahora_servidor()
    try:
        avisos = await asyncio.to_thread(memoria.pendientes_de_aviso)
    except Exception as e:
        print(f"[avisos] no se pudo mirar la agenda: {e}")
        return False

    for clave, texto, momento in avisos:
        # marcar_avisado es atomico: con dos servidores o dos pestañas,
        # solo uno se lo queda
        if not await asyncio.to_thread(memoria.marcar_avisado, clave):
            continue
        frase = memoria.frase_de_aviso(texto, momento, ahora)
        print(f"[avisos] {frase}")
        if await entregar(frase):
            return True
        # No se pudo entregar: se desmarca para no perderlo
        await asyncio.to_thread(memoria.desmarcar_avisado, clave)
        return False

    # Y la sesion de horas que lleva abierta demasiado
    try:
        fin = (perfil.horario() or (None, None))[1]
        r = await asyncio.to_thread(horas.recordatorio, ahora, fin)
    except Exception as e:
        print(f"[horas] no se pudo mirar la sesion: {e}")
        return False
    if r and await asyncio.to_thread(memoria.marcar_avisado, r[0]):
        print(f"[horas] {r[1]}")
        if await entregar(r[1], "horas"):
            return True
        await asyncio.to_thread(memoria.desmarcar_avisado, r[0])
    return False


async def _correr_programada(p):
    """Hace los pasos guardados de una programada y devuelve qué decir.

    Se ejecuta lo que se guardó al crearla, tal cual: no se vuelve a
    preguntar al modelo. Cada herramienta pasa por la política con origen
    "programada" (que nunca deja pasar nada irreversible) y queda en el
    registro.
    """
    frases = []
    for paso in p.pasos:
        tipo, nombre, args = paso["tipo"], paso["nombre"], paso.get("args") or {}
        try:
            if tipo == "decir":
                f = f"Te recuerdo: {args.get('texto', '')}."
            elif tipo == "correo":
                correos, fallo = await asyncio.to_thread(correo.leer_nuevos, True)
                f = (f"No he podido mirar el correo: {fallo}." if fallo
                     else correo.resumen_breve(correos))
            elif tipo == "orden":
                dato = args.get("dato")
                if nombre == "cronometro":
                    f = CRONO.aplicar(dato)
                    await guardar_y_pintar_crono()
                elif nombre == "temporizador":
                    accion, segundos = dato
                    if accion in ("poner", "poner_crono") and segundos:
                        await poner_temporizador(segundos)
                        await pintar_temporizador()
                        f = temporizador.frase_puesto(segundos)
                    else:
                        f = ""
                else:
                    f = await asyncio.to_thread(multimedia.pulsar, dato)
            else:
                f = await asyncio.to_thread(ejecutar, nombre, args, paso["trozo"],
                                            "programada")
            if tipo != "herramienta":
                await asyncio.to_thread(auditoria.apuntar, f"programada:{nombre}",
                                        {"paso": paso["trozo"]}, "permitir", "", f or "",
                                        "programada", p.frase)
        except Exception as e:
            print(f"[programada] {paso['trozo']!r}: {e}")
            f = f"No he podido: {paso['trozo']}."
        if f:
            frases.append(f)
    return " ".join(frases)


async def _disparar_programada(p):
    frase = await _correr_programada(p)
    print(f"[programada] {programadas.cuando_hablado(p)}: {frase}")
    if frase:
        # Como el temporizador: si estás hablando, se espera a que acabes
        while not await entregar(frase, "programada"):
            await asyncio.sleep(0.5)


async def vuelta_de_programadas(ahora=None):
    """Lanza las programadas a las que les toca. Separada para probarla."""
    ahora = ahora or ahora_servidor()
    lanzadas = []
    for p in await asyncio.to_thread(programadas.todas):
        if programadas.toca(p, ahora) and await asyncio.to_thread(programadas.marcar,
                                                                   p.id, ahora):
            lanzadas.append(asyncio.create_task(_disparar_programada(p)))
    return lanzadas


# ---------------------------------------------------------------
# ACTAS: una para todo el servidor, con el micrófono del PC
# ---------------------------------------------------------------

ACTA = None                 # actas.Acta en marcha
GRABADORA = None            # el micrófono que la escucha, aparte del de hablarle
TAREA_ACTA = None


def _chat_sin_herramientas(mensajes):
    r = llm.chat(model=MODELO_LLM, messages=mensajes,
                 options={"num_ctx": NUM_CTX, "temperature": 0.2})
    return r["message"]["content"]


async def _pintar_acta():
    for c in list(CONEXIONES):
        await c.enviar(tipo="acta", activa=ACTA is not None,
                       segundos=ACTA.segundos() if ACTA else 0)


async def empezar_acta():
    global ACTA, GRABADORA, TAREA_ACTA
    ACTA = actas.Acta(ahora_servidor())
    GRABADORA = Microfono()
    GRABADORA.empezar()
    TAREA_ACTA = asyncio.create_task(_bucle_acta())
    await asyncio.to_thread(auditoria.apuntar, "acta", {"accion": "empezar"}, "permitir",
                            "", str(ACTA.ruta.name), "voz", "")
    await _pintar_acta()


async def _transcribir_trozo():
    """Lo grabado desde la última vez, a texto. El audio se tira aquí."""
    audio = GRABADORA.sacar() if GRABADORA else None
    if audio is None or len(audio) < FRECUENCIA:
        return
    texto = await asyncio.to_thread(transcribir, audio, stt_bueno, "acta")
    del audio
    if ACTA is not None:
        await asyncio.to_thread(ACTA.anadir, texto)


async def _bucle_acta():
    """Cada 30 s, lo grabado a texto. A las 2 horas se para solo."""
    while ACTA is not None:
        await asyncio.sleep(actas.TROZO_S)
        try:
            await _transcribir_trozo()
        except Exception as e:
            print(f"[acta] no se pudo transcribir un trozo: {e}")
        if ACTA is not None and ACTA.segundos() > actas.MAX_S:
            ruta, resumen, tareas = await cerrar_acta()
            await entregar(f"Llevaba dos horas grabando y he parado el acta. "
                           f"La tienes en Documentos, carpeta Jarvis.", "acta")


def _soltar_grabadora():
    global GRABADORA, TAREA_ACTA
    if GRABADORA:
        GRABADORA.parar()
    GRABADORA = None
    if TAREA_ACTA and TAREA_ACTA is not asyncio.current_task():
        TAREA_ACTA.cancel()
    TAREA_ACTA = None


async def cerrar_acta(resumir=True):
    """Para de grabar, transcribe lo último y escribe el acta. Devuelve
    (ruta, resumen, tareas). Sin resumir (el freno de mano), lo grabado
    queda en el acta parcial, sin pasar por el modelo."""
    global ACTA
    acta = ACTA
    if acta is None:
        return None, "", []
    try:
        await _transcribir_trozo()
    except Exception as e:
        print(f"[acta] último trozo: {e}")
    _soltar_grabadora()
    ACTA = None
    await _pintar_acta()
    if not resumir:
        return acta.ruta.with_suffix(".parcial.md"), "", []
    resumen, decisiones, tareas = await asyncio.to_thread(
        actas.resumir, acta, _chat_sin_herramientas)
    ruta = await asyncio.to_thread(acta.guardar, resumen, decisiones, tareas,
                                   ahora_servidor())
    await asyncio.to_thread(auditoria.apuntar, "acta", {"accion": "terminar",
                            "tareas": len(tareas)}, "permitir", "", ruta.name, "voz", "")
    print(f"[acta] {ruta}  ({len(tareas)} tareas)")
    return ruta, resumen, tareas


async def vigilante():
    """El unico reloj del servidor: avisa haya pestañas o no."""
    while True:
        await asyncio.sleep(AVISO_CADA_S)
        try:
            await vuelta_de_programadas()
            await una_vuelta_de_avisos()
            for c in list(CONEXIONES):
                await c.enviar_horas()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            print(f"[vigilante] {e}")


@app.on_event("startup")
async def arrancar_vigilante():
    """Un solo vigilante para todo el servidor, abierto o no el navegador."""
    asyncio.create_task(vigilante())

    # Un temporizador que estaba en marcha al apagar: si aun no ha vencido
    # se reanuda, y si vencio con el servidor parado se dice al volver en
    # vez de tragarselo
    global TEMPORIZADOR, TAREA_TEMPORIZADOR
    guardado = await asyncio.to_thread(estado.cargar_temporizador, ahora_servidor())
    if not guardado:
        return
    fin, segundos, vencido = guardado
    if vencido:
        await asyncio.to_thread(estado.guardar_temporizador, None, 0)
        await entregar(estado.frase_vencido(segundos, fin), "temporizador")
        return
    TEMPORIZADOR = {"fin": fin, "segundos": segundos}
    TAREA_TEMPORIZADOR = asyncio.create_task(_esperar_temporizador())
    print(f"[temporizador] reanudado: quedan "
          f"{(fin - ahora_servidor()).total_seconds():.0f} s")


class Conversacion:
    """Una conexion del navegador: un microfono, un historial, un turno.

    Antes esto era una funcion de 795 lineas con trece funciones anidadas
    dentro. Funcionaba, pero para saber que tocaba el "pendiente" habia
    que leerla entera. Como clase, cada pieza tiene nombre y el estado que
    comparten esta declarado arriba en vez de escondido en un closure.

    Va POR CONEXION a proposito: dos pestanas abiertas son dos
    conversaciones independientes. Cuando era global se pisaban los turnos.
    """

    def __init__(self, sock):
        self.sock = sock
        self.micro = Microfono()
        # Una memoria por conexión. Antes era global, así que dos pestañas
        # abiertas compartían conversación y se pisaban los turnos.
        self.historial = [{"role": "system", "content": PROMPT_SISTEMA}]
        # Lo irreversible no se hace a la primera: se pregunta y se espera un
        # "sí". Aquí se recuerda qué quedó pendiente. Va por conexión, como el
        # historial: cada pestaña lleva su propia pregunta en el aire.
        #   tipo "sistema" -> apagar o reiniciar
        #   tipo "correo"  -> un email escrito y sin enviar
        self.pendiente = {"tipo": None, "datos": None}
        self.comandos = asyncio.Queue()
        self.tarea_receptor = None
        self.grabando = False
        self.tarea_medidor = None
        self.tarea_parciales = None
        self.tarea_limite = None
        self.tarea_silencio = None

        self.estado = "inactivo"
        # El reloj se inyecta, como en memoria: "lo del 1 de septiembre" es
        # de este año o del siguiente segun el dia en que se diga, y un test
        # que dependa del calendario de verdad cambia solo de resultado.
        self.ahora = ahora_servidor
        # Uno por pestaña, como el historial: el panel lo pinta esta página
        # El cronometro y el temporizador NO son de esta pestaña: son del
        # servidor. Aqui solo se enseñan y se manejan (ver estado.py)
        # Lo último que se mandó del fichaje: solo se reenvía si cambia. No
        # empieza en None porque None es "sin sesión": la primera vez no se
        # mandaría, y tras reiniciar el servidor la pestaña seguiría
        # enseñando una sesión que ya no existe
        self.horas_enviadas = "sin enviar"
        # De qué se estaba hablando, para entender "bórralo" o "cámbialo"
        self.hilo = contexto.Hilo()
        # La voz (solo los tramos con habla) de los dos últimos turnos: la
        # petición y el "sí". Es lo que se compara con la tuya antes de algo
        # irreversible (ver voz_propia.py). Solo en memoria, nunca en disco
        self.audios = deque(maxlen=2)

        # Se fija en correr(), que es cuando hay bucle de asyncio
        self.bucle_principal = None

    # El cronometro y el temporizador son del servidor. Se exponen como
    # atributos para no reescribir todo lo que ya los usaba, y porque los
    # tests los sustituyen por uno controlado.
    @property
    def crono(self):
        return CRONO

    @crono.setter
    def crono(self, valor):
        global CRONO
        CRONO = valor

    @property
    def temporizador(self):
        return TEMPORIZADOR

    @temporizador.setter
    def temporizador(self, valor):
        global TEMPORIZADOR
        TEMPORIZADOR = valor

    @property
    def tarea_temporizador(self):
        return TAREA_TEMPORIZADOR

    @tarea_temporizador.setter
    def tarea_temporizador(self, valor):
        global TAREA_TEMPORIZADOR
        TAREA_TEMPORIZADOR = valor

    async def correr(self):
        """Atiende la conexion hasta que el navegador se va."""
        await self.sock.accept()
        CONEXIONES.add(self)
        self.bucle_principal = asyncio.get_running_loop()
        try:
            # La huella de la interfaz va lo primero. Al reiniciar el servidor,
            # la página NO se recarga: el WebSocket se cae, reconecta solo, y la
            # pestaña sigue con el JavaScript de antes. Todo parece funcionar
            # —el servidor manda bien sus mensajes— pero los nuevos los ignora
            # sin dar ningún error. Pasó con el popup del correo: el servidor
            # decía "¿a quién se lo mando?" y el popup no salía por ningún lado.
            await self.enviar(tipo="version", valor=version_interfaz())
            # Tras reiniciar el servidor la pestaña sigue enseñando el panel
            # de antes, contando un tiempo que ya no existe: se le corrige
            await self.enviar(tipo="crono", **self.crono.estado())
            await self.enviar_horas()
            await self.enviar_temporizador()      # lo que ya estuviera en marcha
            await self.enviar(tipo="acta", activa=ACTA is not None,
                              segundos=ACTA.segundos() if ACTA else 0)

            await self.enviar(tipo="estado", valor="inactivo")

            # Nada más entrar, cuenta lo que hay para hoy. Es la diferencia entre
            # una libreta (hay que ir a mirarla) y algo que de verdad te recuerda
            # las cosas. Si no hay nada apuntado, no dice nada.
            resumen = await asyncio.to_thread(memoria.resumen_del_dia)
            # Una sesión de horas olvidada desde otro día va delante de todo:
            # cada hora que pasa sin cerrarla es una hora mal facturada
            olvido = await asyncio.to_thread(horas.aviso_al_entrar)
            if olvido:
                resumen = f"{olvido} {resumen}" if resumen else olvido
            if resumen:
                await self.enviar(tipo="saludo", texto=resumen)
                await self.enviar(tipo="estado", valor="hablando")
                await asyncio.to_thread(hablar, resumen)
                await self.enviar(tipo="fin_respuesta")
                await self.enviar(tipo="estado", valor="inactivo")

            # Una tarea aparte no deja NUNCA de leer el socket. Antes el bucle
            # principal hacía el receive él mismo, así que mientras el asistente
            # pensaba o hablaba nadie leía: las pulsaciones se acumulaban y se
            # ejecutaban al terminar, provocando grabaciones fantasma.
            FIN = object()

            async def receptor():
                try:
                    while True:
                        mensaje = await self.sock.receive()
                        if mensaje.get("type") == "websocket.disconnect":
                            break
                        crudo = mensaje.get("bytes")
                        if crudo is not None:
                            # El audio NO pasa por la cola de comandos: llegan
                            # decenas de trozos por segundo y taparían las
                            # pulsaciones, que es justo lo que hay que atender
                            # rápido para poder interrumpirle. Va directo.
                            if isinstance(self.micro, MicrofonoRemoto):
                                self.micro.alimentar(crudo)
                            continue
                        texto = mensaje.get("text")
                        if texto is not None:
                            await self.comandos.put(json.loads(texto))
                except Exception:
                    pass
                await self.comandos.put(FIN)

            self.tarea_receptor = asyncio.create_task(receptor())

            while True:
                mensaje = await self.comandos.get()
                if mensaje is FIN:
                    break
                # El navegador avisa de que tiene micrófono propio (móvil, o
                # cualquier pestaña servida por https). A partir de aquí el
                # audio entra y sale por él, no por la tarjeta de sonido.
                if mensaje.get("cmd") == "micro_navegador":
                    if not isinstance(self.micro, MicrofonoRemoto):
                        self.micro.parar()
                        self.micro = MicrofonoRemoto()
                    salida_voz_a(self.poner_voz_en_cola)
                    # Se imprime lo que el navegador ha negociado de verdad. Sin
                    # esto, "desde el móvil se entiende mal" solo se puede
                    # investigar adivinando.
                    print(f"[audio] micrófono y voz por el navegador "
                          f"| contexto {mensaje.get('contexto_hz')} Hz "
                          f"| pista {mensaje.get('ajustes')}")
                    print(f"[audio] {mensaje.get('agente', '')}")
                    await self.enviar(tipo="audio_navegador", valor=True)
                    continue

                if mensaje.get("cmd") in CMDS_BORRADOR:
                    await self.resolver_borrador(mensaje)
                    continue
                if mensaje.get("cmd") == "crono":
                    await self.boton_cronometro(mensaje)
                    continue
                if mensaje.get("cmd") == "detener":
                    await self.detener_todo()
                    continue
                if mensaje.get("cmd") != "alternar":
                    continue

                if not self.grabando:
                    self.grabando = True
                    # Con los avisos, Jarvis puede estar hablando SOLO cuando
                    # pulsas. Si no se le calla, el micro graba su voz y se
                    # transcribe encima de la tuya. La pausa deja al hilo de
                    # voz ver el corte antes de volver a permitirle hablar.
                    if self.estado == "hablando":
                        cortar_voz()
                        await self.enviar(tipo="voz_corta")
                        await asyncio.sleep(0.1)
                    permitir_voz()
                    self.micro.empezar()
                    await self.enviar(tipo="estado", valor="escuchando")
                    self.tarea_medidor = asyncio.create_task(self.medidor())
                    self.tarea_parciales = asyncio.create_task(self.parciales())
                    self.tarea_limite = asyncio.create_task(self.vigilar_limite())
                    self.tarea_silencio = asyncio.create_task(self.vigilar_silencio())
                    continue

                # Se procesa el turno como tarea, vigilando a la vez si llega
                # otra pulsación: eso es lo que permite interrumpirle.
                self.grabando = False
                tarea_turno = asyncio.create_task(self.parar_grabacion())
                while True:
                    tarea_cmd = asyncio.create_task(self.comandos.get())
                    hechas, _ = await asyncio.wait(
                        {tarea_turno, tarea_cmd},
                        return_when=asyncio.FIRST_COMPLETED)
                    # Los botones del cronómetro van en el acto, sin cortarle
                    # ni esperar a que acabe: una pausa que llega tres
                    # segundos tarde ya no mide lo que tenía que medir.
                    llegado = tarea_cmd.result() if tarea_cmd in hechas else None
                    if isinstance(llegado, dict) and llegado.get("cmd") == "crono":
                        await self.boton_cronometro(llegado)
                        if tarea_turno.done():
                            hechas = set()      # atendido: no es interrupción
                            break
                        continue
                    break

                if not hechas:
                    continue
                if tarea_cmd in hechas:
                    llegado = tarea_cmd.result()
                    # Los botones del borrador no son una interrupción: si se
                    # pulsan mientras aún está diciendo "te lo he preparado",
                    # se le deja acabar y se atienden después. Tratarlos como
                    # una pulsación de micro habría descartado el correo.
                    if (llegado is not FIN and isinstance(llegado, dict)
                            and llegado.get("cmd") in CMDS_BORRADOR):
                        await tarea_turno
                        await self.resolver_borrador(llegado)
                        continue
                    # Pulsó mientras pensaba o hablaba: se le calla en el acto
                    cortar_voz()
                    # Y el navegador tira lo que le quede en el buffer: si no,
                    # seguiria oyendose la frase por el movil despues de callarle
                    await self.enviar(tipo="voz_corta")
                    tarea_turno.cancel()
                    try:
                        await tarea_turno
                    except asyncio.CancelledError:
                        pass
                    await self.enviar(tipo="fin_respuesta")
                    await self.enviar(tipo="estado", valor="inactivo")
                    print("[voz] interrumpido por el usuario")
                    # Callarle ya es la acción: esa pulsación no graba nada más.
                    if tarea_cmd.result() is FIN:
                        break
                    # El botón Detener a mitad de turno: además de cortar el
                    # turno (una rutina a medias se queda ahí), el freno entero
                    if isinstance(llegado, dict) and llegado.get("cmd") == "detener":
                        await self.detener_todo()
                else:
                    tarea_cmd.cancel()
                    try:
                        await tarea_cmd
                    except asyncio.CancelledError:
                        pass

        except WebSocketDisconnect:
            pass
        finally:
            CONEXIONES.discard(self)
            for t in (self.tarea_medidor, self.tarea_parciales, self.tarea_limite,
                      self.tarea_silencio, self.tarea_receptor):
                if t:
                    t.cancel()
            cortar_voz()          # si se va con el asistente hablando, que calle
            permitir_voz()        # y que la próxima conexión pueda hablar
            # La salida de voz es global: si esta conexion la habia desviado al
            # navegador, hay que devolverla o la siguiente se quedaria muda.
            salida_voz_a(None)
            self.micro.parar()


    async def enviar(self, **datos):
        # El estado se apunta al pasar: es la unica fuente fiable de si
        # Jarvis esta libre. Todo cambio de estado sale por aqui, asi que
        # lo que ve la interfaz y lo que cree el servidor no se separan.
        if datos.get("tipo") == "estado":
            self.estado = datos.get("valor")
        try:
            await self.sock.send_text(json.dumps(datos))
        except Exception:
            pass

    def poner_voz_en_cola(self, muestras, frecuencia):
        """Manda un trozo de voz al navegador. Lo llama el hilo de voz.

        El hilo de voz no es asíncrono y no puede tocar el socket, así que
        el envío se programa en el bucle principal. Va en int16 con una
        cabecera de 4 bytes con la frecuencia: Piper sintetiza a 22050 y
        el navegador tiene que saberlo para no reproducirlo agudo.
        """
        pcm = (np.clip(muestras, -1.0, 1.0) * 32767).astype(np.int16).tobytes()
        paquete = struct.pack("<I", int(frecuencia)) + pcm
        try:
            asyncio.run_coroutine_threadsafe(self.sock.send_bytes(paquete),
                                             self.bucle_principal)
        except RuntimeError:
            pass          # el bucle ya no existe: la conexión se cerró

    async def decir_suelto(self, frase, etiqueta=None):
        """Dice algo que no contesta a nada hablado: los botones del panel."""
        await self.enviar(tipo="dicho", texto=frase, etiqueta=etiqueta)
        await self.enviar(tipo="estado", valor="hablando")
        await asyncio.to_thread(hablar, frase)
        # Si mientras hablaba se pulso el micro, el estado ya es otro.
        # Devolverlo a "inactivo" dejaria la interfaz en reposo con el
        # microfono grabando, y el movil —que solo manda audio mientras
        # el estado es "escuchando"— dejaria de enviar a media frase.
        if not self.grabando and self.estado == "hablando":
            await self.enviar(tipo="estado", valor="inactivo")

    async def decir_turno(self, frase, etiqueta=None, pregunta=None):
        """Dice una frase corta y cierra el turno, sin pasar por el modelo.

        Con `pregunta` cierra un turno de voz (y lo apunta en el historial).
        Sin ella la frase va suelta: es lo que hace falta cuando quien ha
        hablado es un botón del popup y no el micrófono.
        """
        if pregunta is None:
            await self.decir_suelto(frase, etiqueta)
            return
        if etiqueta:
            await self.enviar(tipo="herramienta", nombre=etiqueta)
        await self.enviar(tipo="token", texto=frase)
        await self.enviar(tipo="estado", valor="hablando")
        await asyncio.to_thread(hablar, frase)
        self.historial.append({"role": "user", "content": pregunta})
        self.historial.append({"role": "assistant", "content": frase})
        recortar_historial(self.historial)
        await self.enviar(tipo="fin_respuesta")
        await self.enviar(tipo="estado", valor="inactivo")

        # Si la respuesta fue "no encuentro eso" o "no te he entendido", se
        # apunta la frase: es materia prima para los evals, y hasta ahora
        # solo se recogia si alguien estaba delante para contarlo
        if diario.parece_fallo(frase):
            await asyncio.to_thread(diario.apuntar, pregunta, frase, self.ahora())

    async def avanzar_correo(self, borrador, pregunta=None):
        """Pide lo que le falte al correo, y abre el popup cuando esté.

        El orden no es capricho. Primero A QUIÉN, y eso se teclea en el
        popup: una dirección dictada que Whisper oye mal no se puede
        arreglar repitiéndola, porque la vuelve a oír mal. El asunto y el
        texto van por voz, que para eso sí acierta.

        Lo que ya venga dicho no se vuelve a preguntar: "mándale un correo
        a Ana diciéndole que llego tarde" no pasa por ningún paso.
        """
        agenda = [{"nombre": c["nombre"], "email": c["email"]}
                  for c in correo.cargar_contactos()]

        if not borrador.get("email"):
            self.pendiente["tipo"] = "correo_paso"
            self.pendiente["datos"] = dict(borrador, paso="destinatario")
            await self.enviar(tipo="borrador", modo="destinatario", contactos=agenda,
                         destinatario="", asunto=borrador.get("asunto", ""),
                         mensaje=borrador.get("mensaje", ""))
            await self.decir_turno("¿A quién se lo mando?", "correo", pregunta)
            return

        if not borrador.get("asunto"):
            self.pendiente["tipo"] = "correo_paso"
            self.pendiente["datos"] = dict(borrador, paso="asunto")
            await self.decir_turno(f"Vale, para {borrador['nombre']}. "
                              "¿De qué se trata?", "correo", pregunta)
            return

        if not borrador.get("mensaje"):
            self.pendiente["tipo"] = "correo_paso"
            self.pendiente["datos"] = dict(borrador, paso="mensaje")
            await self.decir_turno("¿Y qué le digo?", "correo", pregunta)
            return

        # Ya está entero: se abre para revisarlo con el teclado antes de
        # mandarlo. Un correo enviado a quien no era no se recupera.
        self.pendiente["tipo"] = "correo"
        self.pendiente["datos"] = dict(borrador)
        await self.enviar(tipo="borrador", modo="completo", contactos=agenda,
                     destinatario=borrador["nombre"], email=borrador["email"],
                     asunto=borrador["asunto"], mensaje=borrador["mensaje"])
        await self.decir_turno("Te lo he preparado. Míralo y dime si lo mando.",
                          "borrador", pregunta)

    def resolver_destino(self, escrito):
        """Convierte lo tecleado en (dirección, nombre para decir).

        El destinatario NO se coge tal cual de lo que manda el navegador:
        o es alguien de la agenda, o es algo con forma de dirección.
        Devuelve (None, None) si no es ni una cosa ni la otra.
        """
        escrito = (escrito or "").strip()
        contacto = correo.buscar_contacto(escrito)
        if contacto:
            return contacto["email"], contacto["nombre"]
        if correo.es_direccion(escrito):
            return escrito, escrito
        return None, None

    async def resolver_borrador(self, mensaje):
        """Botones del popup: elegir destinatario, enviar, o descartar.

        Solo hace algo si ESTA conexión tiene un correo a medias, y eso
        es lo que impide que alguien de la red se monte uno desde cero:
        el servidor escucha en 0.0.0.0, pero `pendiente` va por conexión,
        así que otra pestaña o otro equipo tiene el suyo vacío y estos
        comandos le caen en saco roto.
        """
        if self.pendiente["tipo"] not in ("correo", "correo_paso"):
            return
        tipo, datos = self.pendiente["tipo"], self.pendiente["datos"]
        self.pendiente["tipo"], self.pendiente["datos"] = None, None
        cmd = mensaje.get("cmd")

        def dejar_abierto():
            """Devuelve el borrador a su sitio: lo escrito no se pierde."""
            self.pendiente["tipo"], self.pendiente["datos"] = tipo, datos

        if cmd == "borrador_cancelar":
            print("[correo] descartado desde el popup")
            await self.enviar(tipo="borrador_cerrar")
            await self.decir_suelto("Vale, lo dejo.", "correo")
            return

        # Primer paso: solo el destinatario. Se cierra el popup y se sigue
        # preguntando por voz, que es lo cómodo para el asunto y el texto.
        if cmd == "borrador_destinatario":
            destino, visible = self.resolver_destino(mensaje.get("destinatario"))
            if not destino:
                dejar_abierto()
                await self.enviar(tipo="borrador_error",
                             texto="Elige a alguien de la agenda, o escribe "
                                   "una dirección entera.")
                return
            datos.pop("paso", None)
            datos["email"], datos["nombre"] = destino, visible
            await self.enviar(tipo="borrador_cerrar")
            await self.avanzar_correo(datos)
            return

        # Último paso: mandar lo que hay escrito en el popup
        asunto = (mensaje.get("asunto") or "").strip() or datos.get("asunto") or "Sin asunto"
        cuerpo = (mensaje.get("mensaje") or "").strip()
        if not cuerpo:
            dejar_abierto()
            await self.enviar(tipo="borrador_error", texto="El correo está vacío.")
            return

        destino, visible = self.resolver_destino(mensaje.get("destinatario"))
        if not destino:
            dejar_abierto()
            await self.enviar(tipo="borrador_error",
                         texto="Elige a quién va, o escribe una dirección entera.")
            return

        print(f"[correo] enviado desde el popup -> {destino}")
        # Pulsar "Enviar" en el popup, con el correo delante, ES la confirmación
        hecho, r = await self._accion(
            "enviar_correo", {"destinatario": destino, "asunto": asunto, "mensaje": cuerpo},
            lambda: correo.enviar(destino, asunto, cuerpo), origen="boton", confirmado=True)
        ok, frase = r if hecho else (False, r)
        if not ok:
            dejar_abierto()
            await self.enviar(tipo="borrador_error", texto=frase)
            return
        await self.enviar(tipo="borrador_cerrar")
        await self.decir_suelto(frase, f"correo a {visible}")

    async def medidor(self):
        """Manda nivel y espectro para que el anillo reaccione al micro."""
        while True:
            await self.enviar(tipo="nivel",
                         valor=round(self.micro.nivel, 3),
                         bandas=self.micro.espectro())
            await asyncio.sleep(0.05)

    async def parciales(self):
        """Re-transcribe solo los últimos VENTANA_PARCIAL_S segundos.

        Si se re-transcribiera el audio entero cada vez, cada vuelta costaría
        más que la anterior (crece con la duración de la grabación al cuadrado
        contando el total de trabajo). Con la ventana fija el coste por vuelta
        es constante.
        """
        while True:
            await asyncio.sleep(MS_PARCIAL / 1000)
            audio = self.micro.audio_reciente(VENTANA_PARCIAL_S)
            if audio is None or len(audio) < FRECUENCIA * 0.4:
                continue
            try:
                texto = await asyncio.to_thread(transcribir, audio, stt_rapido, "parcial")
            except Exception as e:
                # Sin esto, una excepción aquí mataba la tarea en silencio
                # (asyncio se traga el error de una tarea que nadie espera)
                # y el texto en vivo dejaba de aparecer sin explicación.
                print(f"Error en transcripción parcial: {e}")
                return
            if texto:
                await self.enviar(tipo="parcial", texto=texto)

    async def responder(self, pregunta):
        """Un turno entero. Esto solo decide el camino; cada uno va aparte.

        El ORDEN importa y es el de siempre:

          1. Si se le acababa de preguntar algo, esto es la respuesta y no
             pasa por el router: el modelo enrutaria un "si" suelto como
             charla y se perderia.
          2. La web y el correo no devuelven una respuesta, sino material
             que hay que leer. Van al conversador, no vuelven de aqui.
          3. Lo irreversible (apagar, enviar) se confirma antes de hacerse.
          4. El resto de herramientas contestan ellas, con texto exacto.
          5. Y si no hubo herramienta, se conversa.
        """
        await self.enviar(tipo="estado", valor="pensando")

        # "Para todo" va antes que nada, también antes de una pregunta en el
        # aire: es el freno de mano, no una respuesta a "¿lo mando?"
        if politica.es_parar_todo(pregunta):
            await self.detener_todo(pregunta)
            return

        if self.pendiente["tipo"]:
            await self._resolver_pendiente(pregunta)
            return

        # Programar va ANTES que las órdenes fijas: en "cada lunes a las 9
        # pon el pomodoro", el pomodoro es para los lunes, no para ahora
        gestion = programadas.orden(pregunta)
        if gestion:
            await self._gestionar_programadas(*gestion, pregunta)
            return
        programa = programadas.interpretar(pregunta)
        if programa:
            await self._crear_programada(*programa, pregunta)
            return

        # Cronómetro, temporizador, horas y rutinas: frases fijas, sin el
        # modelo. Qué orden es lo decide ordenes.detectar (la misma función
        # que mide eval_ordenes.py); aquí solo se ejecuta
        abierta = await asyncio.to_thread(horas.abierta)
        conocidos = await asyncio.to_thread(horas.clientes)
        estado = ordenes.Estado(crono_visible=self.crono.visible,
                                hilo=self.hilo, ahora=self.ahora(),
                                temporizador_activo=self.temporizador is not None,
                                sesion_abierta=abierta is not None,
                                clientes=conocidos)
        orden = await asyncio.to_thread(ordenes.detectar, pregunta, estado)
        if orden:
            await self._ejecutar_orden(*orden, pregunta, conocidos)
            return

        # Varias órdenes en una frase ("abre Chrome y sube el volumen"): se
        # trocea y cada trozo se entiende como si se hubiera dicho solo.
        # Solo llama al modelo si de verdad hay varios trozos con verbo
        plan = await asyncio.to_thread(
            planificador.construir, pregunta, _enrutar_trozo,
            lambda t: ordenes.detectar(t, estado), politica.POLITICA.nivel)
        if plan:
            await self._usar_plan(plan, pregunta)
            return

        nombre, args = await self._enrutar(pregunta)
        if nombre == "__atasco__":
            await self.decir_turno("El modelo ha tardado demasiado. "
                                   "Dímelo otra vez.", None, pregunta)
            return

        # Si el modelo quiere APUNTAR una tarea que habla del cronómetro o
        # del temporizador, es una orden que no se ha entendido (Whisper
        # oyó "en 100" por "enciende"). Apuntarla ensucia la agenda con
        # tareas como "cronómetro": mejor pedir que se repita
        if nombre == "anadir_tarea" and cronometro.es_orden_sin_contenido(
                (args or {}).get("texto") or pregunta):
            print("[router] tarea descartada: era una orden al cronómetro mal entendida")
            await self.decir_turno(
                "No te he entendido bien. Prueba con: empieza el cronómetro, "
                "o avísame en veinticinco minutos.", None, pregunta)
            return

        material = None
        if nombre == "buscar_en_web":
            material = await self._material_de_la_web(args, pregunta)
            if material is None:
                return                      # ya se le ha contestado
            nombre = None                   # sigue por la via conversacional
        elif nombre == "leer_correos":
            material = await self._material_del_correo(args, pregunta)
            if material is None:
                return
            nombre = None
        elif nombre == "leer_documento":
            material = await self._material_del_documento(args, pregunta)
            if material is None:
                return
            nombre = None

        if nombre == "control_sistema":
            if await self._confirmar_accion(args, pregunta):
                return
        elif nombre == "recordar_dato":
            # Lo que Jarvis puede USAR (ciudad, nombre, horario) va al perfil
            # además de guardarse como frase: así "¿qué tiempo hace?" deja
            # de preguntar la ciudad cada vez
            detectado = await asyncio.to_thread(perfil.detectar, pregunta)
            if detectado:
                await self._guardar_perfil(detectado, args, pregunta)
                return
        elif nombre == "enviar_correo":
            await self._preparar_correo(args, pregunta)
            return
        elif nombre == "completar_tarea":
            # La fecha va antes que los grupos: "borra todo lo que tenia el
            # 31 de agosto" contiene "todo", y sin este orden se entendia
            # como "borra todo" y proponia vaciar la agenda entera.
            if await self._confirmar_borrado_por_fecha(pregunta):
                return
            if await self._confirmar_borrado(args, pregunta):
                return
            if await self._buscar_en_el_calendario(args, pregunta):
                return

        if nombre and await self._contestar_con_herramienta(nombre, args, pregunta):
            return

        await self._conversar(pregunta, material)

    async def _ejecutar_orden(self, tipo, dato, pregunta, conocidos):
        """Hace la orden que ordenes.detectar ha reconocido."""
        # Las órdenes fijas no pasan por el modelo, pero sí por el registro:
        # "¿quién pausó el cronómetro?" también tiene que tener respuesta
        detalle = dato["nombre"] if isinstance(dato, dict) and "nombre" in dato else dato
        await asyncio.to_thread(auditoria.apuntar, f"orden:{tipo}",
                                {"dato": repr(detalle)}, "permitir", "", "",
                                "voz", pregunta)
        if tipo == "registro":
            frase = await asyncio.to_thread(
                auditoria.frase_verificacion if dato == "verificar"
                else auditoria.frase_resumen)
            await self.decir_turno(frase, "registro", pregunta)
            return
        if tipo == "parciales":
            # Se hace lo que se entiende, se dice, y la otra mitad de la
            # frase se atiende como si se hubiera dicho sola
            plan, resto = dato
            frases = []
            for sub, orden_ in plan:
                if sub == "cronometro":
                    frases.append(await self._hacer_cronometro(orden_))
                else:
                    frases.append(await self._hacer_temporizador(*orden_))
            print(f"[ordenes] {len(plan)} hechas, sigue con {resto!r}")
            await self.decir_suelto(" ".join(frases), "cronómetro")
            await self.responder(resto)
        elif tipo == "encadenadas":
            frases = []
            for sub, orden_ in dato:
                if sub == "cronometro":
                    frases.append(await self._hacer_cronometro(orden_))
                else:
                    frases.append(await self._hacer_temporizador(*orden_))
            print(f"[ordenes] {len(dato)} en una frase: {dato}")
            await self.decir_turno(" ".join(frases), "cronómetro", pregunta)
        elif tipo == "temporizador":
            await self._usar_temporizador(*dato, pregunta)
        elif tipo == "cronometro":
            await self._usar_cronometro(dato, pregunta)
        elif tipo == "horas":
            await self._usar_horas(*dato, pregunta, conocidos)
        elif tipo == "quitar_rutina":
            await self._quitar_rutina(dato, pregunta)
        elif tipo == "rutina":
            await self._correr_rutina(dato, pregunta)
        elif tipo == "multimedia":
            frase = await asyncio.to_thread(multimedia.pulsar, dato)
            await self.decir_turno(frase, "música", pregunta)
        elif tipo == "voz":
            await self._usar_voz(dato, pregunta)
        elif tipo == "acta":
            await self._usar_acta(dato, pregunta)
        elif tipo == "deshacer":
            await self._deshacer(pregunta)
        elif tipo == "contexto":
            await self._usar_contexto(*dato, pregunta)
        elif tipo == "perfil":
            frase = await asyncio.to_thread(perfil.frase_resumen)
            await self.decir_turno(frase, "perfil", pregunta)
        elif tipo == "diario":
            frase = await asyncio.to_thread(diario.frase_resumen, 7, self.ahora())
            await self.decir_turno(frase, "diario", pregunta)

    async def _hacer_cronometro(self, accion):
        """Hace la orden y devuelve la frase, SIN decirla: así una frase con
        dos órdenes ("empieza el cronómetro y avísame en 25 minutos") se
        contesta de una vez."""
        frase = self.crono.aplicar(accion)
        await guardar_y_pintar_crono()
        return frase

    async def _usar_cronometro(self, accion, pregunta):
        """Una orden de voz al cronómetro: se hace, se pinta y se cuenta."""
        frase = await self._hacer_cronometro(accion)
        await self.decir_turno(frase, "cronómetro", pregunta)

    async def enviar_horas(self, forzar=False):
        """El fichaje en marcha, para el indicador de la barra. La página
        sigue contando sola; esto solo se manda cuando algo cambia."""
        s = await asyncio.to_thread(horas.abierta)
        estado = (s["id"], s["cliente"]) if s else None
        if estado == self.horas_enviadas and not forzar:
            return
        self.horas_enviadas = estado
        if s:
            await self.enviar(tipo="horas", cliente=s["cliente"],
                              segundos=(self.ahora() - s["inicio"]).total_seconds())
        else:
            await self.enviar(tipo="horas", cliente=None, segundos=0)

    async def _usar_horas(self, accion, dato, pregunta, conocidos=None):
        if accion == "borrar_ultima":
            # Borrar no tiene vuelta atrás: se pregunta enseñando CUÁL es
            s = await asyncio.to_thread(horas.ultima)
            if not s:
                await self.decir_turno("No hay ninguna sesión que borrar.", "horas", pregunta)
                return
            self.pendiente["tipo"], self.pendiente["datos"] = "borrar_sesion", s["id"]
            await self.decir_turno(
                f"La última es {horas.describir(s, self.ahora())}. ¿La borro?",
                "confirmar", pregunta)
            return
        if accion in ("anadir", "restar"):
            # Mismo nombre, mismo arreglo que al empezar: "Akme" es Acme
            dicho = dato[0]
            conocido = horas.cliente_parecido(dicho, conocidos or {})
            if conocido is None and accion == "anadir":
                nombre = horas.nombre_bonito(dicho)
                self.pendiente["tipo"] = "cliente_nuevo"
                self.pendiente["datos"] = {"nombre": nombre, "anadir": dato[1:]}
                await self.decir_turno(
                    f"No tengo ningún cliente llamado {nombre}. ¿Lo creo y le "
                    f"apunto {horas.duracion_hablada(dato[1])}?", "horas", pregunta)
                return
            dato = (conocido or horas.clave_de(dicho),) + tuple(dato[1:])
        if accion == "empezar":
            # "Akme" es Acme: Whisper no escribe igual un nombre dos veces.
            # Y uno que no se parece a ninguno se confirma antes de crearlo:
            # "empiezo con el informe" no debe abrir un cliente "Informe".
            conocido = horas.cliente_parecido(dato, conocidos or {})
            if conocido is None:
                nombre = horas.nombre_bonito(dato)
                self.pendiente["tipo"], self.pendiente["datos"] = "cliente_nuevo", nombre
                await self.decir_turno(
                    f"No tengo ningún cliente llamado {nombre}. "
                    f"¿Lo creo y empiezo a contar?", "horas", pregunta)
                return
            dato = conocido
        frase = await asyncio.to_thread(horas.responder, accion, dato,
                                        pregunta, self.ahora())
        print(f"[horas] {accion} {dato or ''}".rstrip())
        await self.enviar_horas()
        await self.decir_turno(frase, "horas", pregunta)

    async def _crear_cliente(self, datos, pregunta):
        # Llega el nombre (al empezar) o el nombre y lo que había que apuntar
        nombre = datos["nombre"] if isinstance(datos, dict) else datos
        if not es_afirmacion(pregunta):
            print(f"[horas] cliente nuevo descartado: {nombre}")
            await self.decir_turno("Vale, no apunto nada.", None, pregunta)
            return
        if isinstance(datos, dict) and datos.get("anadir"):
            segundos, dicho = datos["anadir"]
            dia = horas.dia_pasado_en(dicho, self.ahora()) or self.ahora().date()
            # Con el nombre como se dijo ("BBVA"), no la clave en minúsculas
            frase = await asyncio.to_thread(
                horas.anadir, horas.clave_de(nombre), segundos, dia,
                self.ahora(), nombre)
            print(f"[horas] cliente nuevo con horas a mano: {nombre}")
            await self.decir_turno(frase, "horas", pregunta)
            return
        frase = await asyncio.to_thread(horas.empezar, nombre, self.ahora())
        print(f"[horas] cliente nuevo: {nombre}")
        await self.enviar_horas()
        await self.decir_turno(frase, "horas", pregunta)

    async def _borrar_sesion(self, id_, pregunta):
        if not es_afirmacion(pregunta):
            await self.decir_turno("Vale, la dejo.", None, pregunta)
            return
        hecho, ok = await self._accion("borrar_sesion", {"id": id_},
                                       lambda: horas.borrar_sesion(id_), pregunta,
                                       confirmado=True)
        if not hecho:
            await self.decir_turno(ok, None, pregunta)
            return
        print(f"[horas] sesión {id_} borrada: {ok}")
        await self.enviar_horas()
        await self.decir_turno("Borrada." if ok else "Ya no estaba.", "horas", pregunta)

    async def _quitar_rutina(self, rutina, pregunta):
        """Deshace lo que se puede deshacer sin riesgo, y nada más.

        El pomodoro se cancela, el cronómetro se para y se deja de contar
        horas. Lo que NO se deshace, a propósito: los programas que la
        rutina cerró no se vuelven a abrir (reabrir Roblox al salir del
        modo trabajo no lo quiere nadie), y los que abrió no se cierran,
        porque puede que estés trabajando en ellos.
        """
        hecho = []
        for tipo, valor in rutina["pasos"]:
            if tipo == "temporizador" and self.temporizador:
                await cancelar_temporizador()
                await self.enviar_temporizador()
                hecho.append("pomodoro cancelado" if valor == "25" else "temporizador cancelado")
            elif (tipo == "cronometro" and valor in ("empezar", "reanudar")
                    and self.crono.corriendo):
                self.crono.aplicar("pausar")
                await guardar_y_pintar_crono()
                hecho.append("cronómetro parado")
            elif tipo == "horas" and valor.lower() not in ("parar", "terminar"):
                s = await asyncio.to_thread(horas.abierta)
                if s and s["clave"] == horas.clave_de(valor):
                    await asyncio.to_thread(horas.parar, self.ahora())
                    await self.enviar_horas()
                    hecho.append(f"dejo de contar horas para {s['cliente']}")
        frase = f"Rutina {rutina['nombre']} desactivada"
        frase += f": {', '.join(hecho)}." if hecho else "."
        print(f"[rutina] quitada {rutina['nombre']}: {hecho or 'nada que deshacer'}")
        await self.decir_turno(frase, "rutina", pregunta)

    async def _usar_contexto(self, accion, cuando, pregunta):
        """"Bórralo", "cámbialo a las 6": sobre lo último de lo que se habló."""
        tarea = self.hilo.tarea_reciente(self.ahora())
        if not tarea:
            await self._conversar(pregunta)
            return

        if accion == "cuando":
            frase = memoria.en_palabras(tarea["cuando_iso"], tarea["tiene_hora"],
                                        self.ahora())
            frase = (f"{tarea['texto']}, {frase}." if frase
                     else f"{tarea['texto']} no tiene hora puesta.")
        elif accion == "quitar":
            frase = await asyncio.to_thread(memoria.completar_tarea, tarea["texto"])
            self.hilo.olvidar()
        else:                                   # cambiar de hora
            frase = await asyncio.to_thread(memoria.cambiar_cuando, tarea["id"],
                                            cuando, self.ahora())
            if frase is None:
                # Lo que dijo no era una hora ("ponlo en marcha"): que lo
                # resuelva quien toque, en vez de inventarse un cambio
                await self._conversar(pregunta)
                return
            # Sigue siendo la tarea de la que se habla, ya con su hora nueva
            fresca = await asyncio.to_thread(memoria.tareas_por_ids, [tarea["id"]])
            self.hilo.apuntar_tarea(dict(fresca[0]) if fresca else tarea, self.ahora())
        print(f"[hilo] {accion} sobre {tarea['texto']!r}")
        await self.decir_turno(frase, "agenda", pregunta)

    async def _guardar_perfil(self, detectado, args, pregunta):
        """Un dato del perfil, y la frase suelta también: sirve para charlar."""
        frase = await asyncio.to_thread(perfil.guardar_detectado, *detectado,
                                        self.ahora())
        await asyncio.to_thread(memoria.recordar_dato, (args or {}).get("dato") or pregunta)
        print(f"[perfil] {detectado[0]} = {detectado[1]}")
        await self.decir_turno(frase, "perfil", pregunta)

    async def _deshacer(self, pregunta):
        """Devuelve a su sitio lo último que se borró."""
        frase = await asyncio.to_thread(papelera.deshacer, self.ahora())
        print(f"[papelera] {frase}")
        await self.enviar_horas()
        await self.decir_turno(frase, "deshacer", pregunta)

    async def _correr_rutina(self, rutina, pregunta):
        """Los pasos en orden. Si uno falla, los demás siguen y se dice
        cuál falló: que no se abra Spotify no es motivo para no empezar
        a contar horas."""
        fallos = []
        await self.enviar(tipo="rutina", fase="inicio", nombre=rutina["nombre"],
                          pasos=[rutinas.etiqueta(t, v) for t, v in rutina["pasos"]])
        for i, (tipo, valor) in enumerate(rutina["pasos"]):
            antes = len(fallos)
            try:
                # Abrir, cerrar y lanzar pasan por la política como cualquier
                # otra acción, con origen "rutina": quedan en el registro y
                # cuentan para los límites
                if tipo == "abrir":
                    hecho, r = await self._accion(
                        "abrir_programa", {"programa": valor},
                        lambda v=valor: sistema.abrir_programa(v), pregunta, "rutina")
                    if not hecho or not r.startswith("Abriendo"):
                        fallos.append(f"abrir {valor}")
                elif tipo == "cerrar":
                    # Si ya estaba cerrado, mejor: no es un fallo. Pero si
                    # Windows se niega a cerrarlo, sí: antes salía ✓ en el
                    # panel con el juego todavía abierto
                    hecho, r = await self._accion(
                        "cerrar_programa", {"programa": valor},
                        lambda v=valor: sistema.cerrar_programa(v), pregunta, "rutina")
                    if not hecho or r.startswith(("No he podido", "No voy a")):
                        fallos.append(f"cerrar {valor}")
                elif tipo == "atajo":
                    hecho, r = await self._accion(
                        "ejecutar_atajo", {"nombre": valor},
                        lambda v=valor: sistema.ejecutar_atajo(v), pregunta, "rutina")
                    if not hecho or r.startswith(("No conozco", "No encuentro",
                                                  "No he podido", "No tienes")):
                        fallos.append(f"lanzar {valor}")
                elif tipo == "cronometro":
                    if valor not in cronometro.ACCIONES:
                        fallos.append(f"el cronómetro ({valor})")
                    else:
                        self.crono.aplicar(valor)
                        await guardar_y_pintar_crono()
                elif tipo == "temporizador":
                    await self.poner_temporizador(int(valor) * 60)
                elif tipo == "horas":
                    if valor.lower() in ("parar", "terminar"):
                        await asyncio.to_thread(horas.parar, self.ahora())
                    else:
                        await asyncio.to_thread(horas.empezar, valor, self.ahora())
            except Exception as e:
                print(f"[rutina] {rutina['nombre']}: {tipo} {valor!r} -> {e}")
                fallos.append(f"{tipo} {valor}")
            await self.enviar(tipo="rutina", fase="paso", i=i, ok=len(fallos) == antes)
            await asyncio.sleep(PAUSA_PASO_S)
        await self.enviar(tipo="rutina", fase="fin", fallos=len(fallos))

        await self.enviar_horas()
        frase = rutina["dice"]
        if fallos:
            frase += f" No he podido: {', '.join(fallos)}."
        print(f"[rutina] {rutina['nombre']}: {len(rutina['pasos'])} pasos, "
              f"{len(fallos)} fallidos")
        await self.decir_turno(frase, "rutina", pregunta)

    # ---------------------------------------------------------------
    # TEMPORIZADOR
    # ---------------------------------------------------------------

    def _queda(self):
        return max(0.0, (self.temporizador["fin"] - self.ahora()).total_seconds())

    async def enviar_temporizador(self):
        if self.temporizador:
            await self.enviar(tipo="temporizador", queda=round(self._queda()),
                              total=self.temporizador["segundos"])
        else:
            await self.enviar(tipo="temporizador", queda=None, total=None)

    async def poner_temporizador(self, segundos):
        """Uno solo para todo el servidor: poner otro sustituye al anterior."""
        await poner_temporizador(segundos, self.ahora())
        await self.enviar_temporizador()

    async def _usar_temporizador(self, accion, segundos, pregunta):
        frase = await self._hacer_temporizador(accion, segundos)
        await self.decir_turno(frase, "temporizador", pregunta)

    async def _hacer_temporizador(self, accion, segundos):
        if accion == "poner_crono":
            # "Avísame a los 25 minutos del cronómetro": cuenta desde lo que
            # el cronómetro YA lleva. Con 0:22 en marcha son 24:38, no 25
            lleva = self.crono.transcurrido()
            if self.crono.corriendo or lleva:
                queda = segundos - lleva
                if queda <= 0:
                    return (f"El cronómetro ya ha pasado de "
                            f"{cronometro.tiempo_hablado(segundos)}.")
                await self.poner_temporizador(queda)
                return (f"Te aviso cuando el cronómetro llegue a "
                        f"{cronometro.tiempo_hablado(segundos)}: dentro de "
                        f"{cronometro.tiempo_hablado(queda)}.")
            accion = "poner"               # sin cronómetro, es un aviso normal
        if accion == "poner":
            await self.poner_temporizador(segundos)
            frase = temporizador.frase_puesto(segundos)
        elif accion == "sin_duracion":
            frase = "¿De cuánto tiempo? Por ejemplo: temporizador de 10 minutos."
        elif accion == "consultar":
            frase = (temporizador.frase_queda(self._queda()) if self.temporizador
                     else "No hay ningún temporizador en marcha.")
        else:                                           # cancelar
            if self.temporizador:
                await cancelar_temporizador()
                await self.enviar_temporizador()
                frase = "Temporizador cancelado."
            else:
                frase = "No había ningún temporizador."
        print(f"[temporizador] {accion}")
        return frase

    async def boton_cronometro(self, mensaje):
        """Un botón del panel. Sin voz: ya lo estás viendo."""
        accion = mensaje.get("accion")
        if accion in cronometro.ACCIONES:
            self.crono.aplicar(accion)
        await guardar_y_pintar_crono()

    async def _enrutar(self, pregunta):
        """¿Hace falta una herramienta? (None, None) si es charla."""
        try:
            t0 = time.monotonic()
            nombre, args = await asyncio.to_thread(enrutar, pregunta)
            print(f"[router] {time.monotonic()-t0:.1f}s -> "
                  f"{nombre or 'conversación'}")
            return nombre, args
        except llm.SeAtasco as e:
            # Si el router se atasca, el conversador se atascaría igual:
            # otra espera larga para acabar diciendo lo mismo
            print(f"[router] {e}")
            return "__atasco__", None
        except Exception as e:
            print(f"Error en el router: {e}")
            return None, None

    # ---------------------------------------------------------------
    # 1. LO QUE SE LE ACABABA DE PREGUNTAR
    # ---------------------------------------------------------------

    async def _resolver_pendiente(self, pregunta):
        """Este turno contesta a una pregunta de Jarvis, no es una orden nueva."""
        tipo, datos = self.pendiente["tipo"], self.pendiente["datos"]
        self.pendiente["tipo"], self.pendiente["datos"] = None, None

        if tipo == "sistema":
            await self._confirmar_apagado(datos, pregunta)
        elif tipo == "borrado":
            await self._quitar_grupo(datos, pregunta)
        elif tipo == "borrado_calendario":
            await self._quitar_del_calendario(datos, pregunta)
        elif tipo == "borrado_dia":
            await self._quitar_del_dia(datos, pregunta)
        elif tipo == "correo_paso":
            await self._seguir_correo(datos, pregunta)
        elif tipo == "correo":
            await self._confirmar_envio(datos, pregunta)
        elif tipo == "cliente_nuevo":
            await self._crear_cliente(datos, pregunta)
        elif tipo == "borrar_sesion":
            await self._borrar_sesion(datos, pregunta)
        elif tipo == "voz_alta":
            await self._muestra_de_voz(datos, pregunta)
        elif tipo == "programada":
            await self._guardar_programada(datos, pregunta)
        elif tipo == "acta_tareas":
            await self._apuntar_tareas_acta(datos, pregunta)
        elif tipo == "quitar_programadas":
            if es_afirmacion(pregunta):
                n = await asyncio.to_thread(programadas.quitar, datos)
                await asyncio.to_thread(auditoria.apuntar, "desprogramar", {"cuantas": n},
                                        "permitir", "", "", "voz", pregunta)
                await self.decir_turno(f"Quitadas {n}.", "programadas", pregunta)
            else:
                await self.decir_turno("Vale, las dejo.", None, pregunta)
        elif tipo == "plan":
            if es_afirmacion(pregunta):
                await self._ejecutar_plan(datos, pregunta, confirmado=True)
            else:
                await self.decir_turno("Vale, no hago nada.", None, pregunta)

    async def _identidad(self):
        """¿Eres tú quien habla? Se mira la voz de la petición y del "sí".

        Devuelve lo que dice voz_propia.py ("verificada", "no_verificada",
        "poca_voz", "sin_alta"). Si algo falla al comprobarlo, cuenta como
        no verificada: ante la duda, lo irreversible no se hace.
        """
        try:
            if not await asyncio.to_thread(voz_propia.alta):
                return "sin_alta"
            audio = np.concatenate(list(self.audios)) if self.audios else None
            veredicto, nota = await asyncio.to_thread(voz_propia.comprobar, audio)
        except Exception as e:
            print(f"[voz] no se pudo comprobar quién habla: {e}")
            return "no_verificada"
        print(f"[voz] {veredicto}" + (f" (parecido {nota})" if nota is not None else ""))
        return veredicto

    async def _usar_voz(self, accion, pregunta):
        """"Aprende mi voz", "olvida mi voz", "¿me reconoces?"."""
        if accion == "olvidar":
            n = await asyncio.to_thread(voz_propia.olvidar)
            frase = ("Olvidada: ya no guardo nada de tu voz." if n
                     else "No tenía guardada tu voz.")
        elif accion == "probar":
            if not await asyncio.to_thread(voz_propia.alta):
                frase = "Todavía no conozco tu voz. Dime: aprende mi voz."
            else:
                ultimo = self.audios[-1] if self.audios else None
                veredicto, nota = await asyncio.to_thread(voz_propia.comprobar, ultimo)
                frase = {
                    "verificada": f"Sí, eres tú. Parecido {nota}.",
                    "no_verificada": f"No estoy seguro de que seas tú: parecido {nota}, "
                                     f"y pido {voz_propia.UMBRAL}. Si eres tú, dime "
                                     f"aprende mi voz y lo afino.",
                    "poca_voz": "Dímelo con una frase un poco más larga.",
                }.get(veredicto, "No he podido comprobarlo.")
        else:                                           # aprender
            if not voz_propia.disponible():
                frase = ("Me falta el modelo de voz. Se baja una vez con: "
                         "python voz_propia.py --descargar.")
            else:
                self.pendiente["tipo"] = "voz_alta"
                self.pendiente["datos"] = {"faltan": voz_propia.MUESTRAS_ALTA}
                frase = ("Vale, voy a aprender tu voz. Dime una frase cualquiera, "
                         "de unos segundos. Solo guardo una huella, cifrada, nunca el audio.")
        await self.decir_turno(frase, "voz", pregunta)

    async def _muestra_de_voz(self, datos, pregunta):
        """Uno de los turnos de "aprende mi voz": lo dicho es la muestra."""
        if pide_dejarlo(pregunta):
            await self.decir_turno("Vale, lo dejo.", None, pregunta)
            return
        audio = self.audios[-1] if self.audios else None
        segundos = 0 if audio is None else len(audio) / FRECUENCIA
        if segundos < voz_propia.MIN_MUESTRA_S:
            self.pendiente["tipo"], self.pendiente["datos"] = "voz_alta", datos
            await self.decir_turno("Un poco más larga, por favor: unos segundos hablando.",
                                   "voz", pregunta)
            return
        vector = await asyncio.to_thread(voz_propia.huella, audio)
        total = await asyncio.to_thread(voz_propia.guardar_muestra, vector)
        faltan = datos["faltan"] - 1
        await asyncio.to_thread(auditoria.apuntar, "aprender_voz", {"muestras": total},
                                "permitir", "", "", "voz", "")
        if faltan > 0:
            self.pendiente["tipo"], self.pendiente["datos"] = "voz_alta", {"faltan": faltan}
            await self.decir_turno("Bien. Otra más." if faltan > 1 else "Bien. La última.",
                                   "voz", pregunta)
            return
        await self.decir_turno(
            "Listo. A partir de ahora, antes de algo sin vuelta atrás, compruebo "
            "que eres tú quien lo pide.", "voz", pregunta)

    async def _accion(self, herramienta, args, funcion, pregunta="",
                      origen="voz", confirmado=False, identidad=None):
        """Una acción que hace el servidor directamente, por la política.

        Devuelve (True, resultado) si se hizo, o (False, frase que decir)
        si la política la frenó. Todas las acciones con efecto pasan por
        aquí o por router.ejecutar: no hay otra puerta (ver politica.py).
        """
        try:
            r = await asyncio.to_thread(politica.ejecutar, herramienta, args, funcion,
                                        origen, pregunta or "", confirmado, identidad)
            return True, r
        except politica.Denegado as e:
            return False, politica.frase_denegado(e)
        except politica.Confirmar as e:
            return False, f"Eso necesita tu confirmación: {e}."

    async def _usar_plan(self, plan, pregunta):
        """Un plan de varios pasos: se hace, o se pregunta antes si hace falta."""
        if plan.motivo:
            await self.decir_turno(f"No lo hago así: {plan.motivo}.", None, pregunta)
            return
        await asyncio.to_thread(auditoria.apuntar, "plan",
                                {"pasos": planificador.describir(plan)},
                                "permitir", "", "", "voz", pregunta)
        if plan.irreversible:
            # Se pregunta por el plan ENTERO y antes de empezar: preguntar a
            # mitad dejaría hecha la mitad sin que lo hayas visto entero
            self.pendiente["tipo"], self.pendiente["datos"] = "plan", plan
            await self.decir_turno(
                f"Voy a: {planificador.describir(plan)}. Hay algo que no tiene "
                f"vuelta atrás. ¿Lo hago todo?", "confirmar", pregunta)
            return
        await self._ejecutar_plan(plan, pregunta)

    async def _ejecutar_plan(self, plan, pregunta, confirmado=False):
        """Los pasos en orden, enseñándolos en el panel según terminan.

        Cada paso pasa por la política como si se hubiera pedido solo: si
        uno se frena (un límite, por ejemplo), se dice y los demás siguen.
        """
        pasos = plan.ejecutables
        print(f"[plan] {len(pasos)} pasos: {planificador.describir(plan)}")
        # Con algo irreversible confirmado, se mira UNA vez quién lo pide
        identidad = (await self._identidad()
                     if confirmado and plan.irreversible else None)
        await self.enviar(tipo="rutina", fase="inicio", titulo="Plan",
                          nombre=f"{len(pasos)} pasos",
                          pasos=[planificador.etiqueta(p) for p in pasos])
        frases, fallos = [], 0
        for i, p in enumerate(pasos):
            try:
                if p.tipo == "orden":
                    dato = p.args["dato"]
                    if p.nombre == "cronometro":
                        f = await self._hacer_cronometro(dato)
                    elif p.nombre == "temporizador":
                        f = await self._hacer_temporizador(*dato)
                    else:
                        f = await asyncio.to_thread(multimedia.pulsar, dato)
                    await asyncio.to_thread(auditoria.apuntar, f"orden:{p.nombre}",
                                            {"dato": repr(dato)}, "permitir", "", f,
                                            "voz", p.trozo)
                else:
                    f = await asyncio.to_thread(ejecutar, p.nombre, p.args, p.trozo,
                                                "voz", confirmado, identidad)
                    if p.nombre == "anadir_tarea" and f:
                        self.hilo.apuntar_tarea(
                            await asyncio.to_thread(memoria.ultima_apuntada), self.ahora())
            except Exception as e:
                print(f"[plan] {p.trozo!r}: {e}")
                f = None
            f = f or f"No he podido: {p.trozo}."
            ok = not diario.parece_fallo(f)
            fallos += not ok
            frases.append(f)
            await self.enviar(tipo="rutina", fase="paso", i=i, ok=ok)
            await asyncio.sleep(PAUSA_PASO_S)
        await self.enviar(tipo="rutina", fase="fin", fallos=fallos)
        await self.enviar_horas()

        frase = " ".join(frases)
        if plan.conversar:
            # Lo hecho se dice, y la pregunta del final se atiende como si
            # se hubiera hecho sola (buscar, leer el correo, charlar)
            await self.decir_suelto(frase, "plan")
            await self.responder(plan.conversar.trozo)
        else:
            await self.decir_turno(frase, "plan", pregunta)

    async def _usar_acta(self, accion, pregunta):
        """"Graba la reunión", "termina el acta", "¿estás grabando?"."""
        if accion == "estado":
            frase = (f"Sí, llevo {round(ACTA.segundos() / 60)} minutos grabando el acta."
                     if ACTA else "No, no estoy grabando ninguna reunión.")
            await self.decir_turno(frase, "acta", pregunta)
            return
        if accion == "empezar":
            if ACTA:
                await self.decir_turno(f"Ya estoy grabando el acta desde hace "
                                       f"{round(ACTA.segundos() / 60)} minutos.",
                                       "acta", pregunta)
                return
            await empezar_acta()
            # En voz alta y para todos: quien está en la reunión tiene que saberlo
            await self.decir_turno(actas.ANUNCIO, "acta", pregunta)
            return
        if not ACTA:
            await self.decir_turno("No estaba grabando ninguna reunión.", None, pregunta)
            return
        await self.decir_suelto("Paro de grabar. Un momento, que preparo el acta.", "acta")
        await self.enviar(tipo="estado", valor="pensando")
        ruta, resumen, tareas = await cerrar_acta()
        if tareas:
            self.pendiente["tipo"], self.pendiente["datos"] = "acta_tareas", tareas
        await self.decir_turno(actas.frase_final(ruta, resumen, tareas), "acta", pregunta)

    async def _apuntar_tareas_acta(self, tareas, pregunta):
        if not es_afirmacion(pregunta):
            await self.decir_turno("Vale, no apunto nada. Están en el acta.", None, pregunta)
            return
        hechas = 0
        for t in tareas:
            r = await asyncio.to_thread(ejecutar, "anadir_tarea",
                                        {"texto": t["texto"], "cuando": t.get("cuando", "")},
                                        pregunta, "voz")
            hechas += bool(r) and not diario.parece_fallo(r)
        await self.decir_turno(f"Apuntadas {hechas} de {len(tareas)}.", "agenda", pregunta)

    async def _crear_programada(self, p, resto, pregunta):
        """Entiende QUÉ hacer ahora, contigo delante, y pregunta antes de
        guardarlo: algo que Jarvis hará solo cada día merece un "sí"."""
        await self.enviar(tipo="estado", valor="pensando")
        pasos, motivo = await asyncio.to_thread(
            programadas.montar_pasos, resto, planificador.trocear,
            lambda t: ordenes.detectar(t), _enrutar_trozo, politica.POLITICA.nivel)
        if motivo:
            await self.decir_turno(f"No lo programo: {motivo}.", None, pregunta)
            return
        if len(await asyncio.to_thread(programadas.todas)) >= programadas.MAX_PROGRAMADAS:
            await self.decir_turno(
                f"Ya tienes {programadas.MAX_PROGRAMADAS} cosas programadas, que es el "
                f"máximo. Quita alguna antes.", None, pregunta)
            return
        p.pasos = pasos
        self.pendiente["tipo"], self.pendiente["datos"] = "programada", p
        await self.decir_turno(
            f"Lo dejo programado así: {programadas.cuando_hablado(p)}, "
            f"{programadas.que_hablado(p)}. ¿Lo guardo?", "confirmar", pregunta)

    async def _guardar_programada(self, p, pregunta):
        if not es_afirmacion(pregunta):
            await self.decir_turno("Vale, no programo nada.", None, pregunta)
            return
        id_ = await asyncio.to_thread(programadas.guardar, p)
        await asyncio.to_thread(auditoria.apuntar, "programar",
                                {"cuando": programadas.cuando_hablado(p),
                                 "que": programadas.que_hablado(p)},
                                "permitir", "", f"id {id_}", "voz", pregunta)
        frase = ("Guardado. Puedes preguntarme qué tienes programado, o decirme "
                 "quita lo programado." if id_ else
                 "No he podido guardarlo: ya tienes el máximo de cosas programadas.")
        await self.decir_turno(frase, "programada", pregunta)

    async def _gestionar_programadas(self, accion, que, pregunta):
        if accion == "listar":
            frase = await asyncio.to_thread(programadas.frase_lista)
            await self.decir_turno(frase, "programadas", pregunta)
            return
        cuales = programadas.cuales_quitar(que, await asyncio.to_thread(programadas.todas))
        if not cuales:
            await self.decir_turno("No encuentro nada programado así.", None, pregunta)
            return
        if len(cuales) == 1:
            await asyncio.to_thread(programadas.quitar, [cuales[0].id])
            await asyncio.to_thread(auditoria.apuntar, "desprogramar",
                                    {"que": programadas.que_hablado(cuales[0])},
                                    "permitir", "", "", "voz", pregunta)
            await self.decir_turno(
                f"Quitado: {programadas.cuando_hablado(cuales[0])}, "
                f"{programadas.que_hablado(cuales[0])}.", "programadas", pregunta)
            return
        self.pendiente["tipo"] = "quitar_programadas"
        self.pendiente["datos"] = [c.id for c in cuales]
        await self.decir_turno(f"Son {len(cuales)} cosas programadas. ¿Las quito todas?",
                               "confirmar", pregunta)

    async def detener_todo(self, pregunta=None):
        """El freno de mano: "para todo", el botón Detener o la tecla Esc.

        Corta lo que esté en marcha y deja a Jarvis en reposo: la grabación
        a medias se tira, la pregunta en el aire se olvida (un "sí" despistado
        ya no puede mandar el correo), el temporizador se cancela y la voz
        calla. El turno que estuviera pensando o haciendo una rutina ya lo ha
        cortado quien llama, igual que al interrumpir con el micro.

        No toca lo que ya está hecho: no reabre lo cerrado ni borra tareas.
        Para eso está "deshazlo".
        """
        hecho = []
        cortar_voz()
        await self.enviar(tipo="voz_corta")
        if self.grabando:
            self.grabando = False
            for t in (self.tarea_medidor, self.tarea_parciales, self.tarea_limite,
                      self.tarea_silencio):
                if t:
                    t.cancel()
            self.micro.parar()
            await self.enviar(tipo="descartar")
            hecho.append("grabación descartada")
        if self.pendiente["tipo"]:
            if self.pendiente["tipo"] in ("correo", "correo_paso"):
                await self.enviar(tipo="borrador_cerrar")
            self.pendiente["tipo"], self.pendiente["datos"] = None, None
            hecho.append("pregunta pendiente descartada")
        if self.temporizador:
            await cancelar_temporizador()
            await self.enviar_temporizador()
            hecho.append("temporizador cancelado")
        if ACTA is not None:
            # Dejar de escuchar una reunión es lo primero que tiene que
            # poder hacer un freno. Sin resumir: lo grabado queda como estaba
            await cerrar_acta(resumir=False)
            hecho.append("dejo de grabar la reunión")
        permitir_voz()

        frase = ("Parado: " + ", ".join(hecho) + "." if hecho
                 else "Parado. No había nada en marcha.")
        await asyncio.to_thread(auditoria.apuntar, "parar_todo", {"hecho": ", ".join(hecho)},
                                "permitir", "", frase, "voz" if pregunta else "boton",
                                pregunta or "")
        print(f"[freno] {frase}")
        await self.decir_turno(frase, "freno", pregunta)

    async def _confirmar_apagado(self, accion, pregunta):
        if es_afirmacion(pregunta):
            print(f"[sistema] confirmado: {accion}")
            _, resultado = await self._accion(
                "control_sistema", {"accion": accion},
                lambda: sistema.ejecutar_accion(accion), pregunta, confirmado=True,
                identidad=await self._identidad())
            await self.decir_turno(resultado, "control sistema", pregunta)
            return
        print(f"[sistema] NO confirmado: {accion} descartado")
        verbo = "reinicio" if accion == "reiniciar" else "apago"
        await self.decir_turno(f"Vale, no {verbo} nada.", None, pregunta)

    async def _quitar_grupo(self, grupo, pregunta):
        """Ya ha dicho si quiere que se quiten las tareas del grupo."""
        if not es_afirmacion(pregunta):
            print(f"[agenda] NO confirmado: no se quita nada ({grupo})")
            await self.decir_turno("Vale, las dejo.", "agenda", pregunta)
            return
        # Se vuelven a buscar AHORA, no se guardaron antes: entre la
        # pregunta y el "si" el usuario ha podido apuntar otra cosa.
        filas = await asyncio.to_thread(memoria.tareas_del_grupo, grupo)
        print(f"[agenda] confirmado: quito {len(filas)} ({grupo})")
        _, resultado = await self._accion(
            "completar_tarea", {"texto": f"grupo {grupo}", "cuantas": len(filas)},
            lambda: memoria.completar_varias(filas), pregunta, confirmado=True)
        await self.decir_turno(resultado, "completar tarea", pregunta)

    async def _seguir_correo(self, datos, pregunta):
        """Rellena el hueco que se estaba preguntando y sigue con el siguiente.

        Lo dicho ES la respuesta, no una orden: no pasa por el router, que
        enrutaria "que llego tarde a la cena" como una tarea que apuntar.
        """
        if pide_dejarlo(pregunta):
            print("[correo] abandonado a medias")
            await self.enviar(tipo="borrador_cerrar")
            await self.decir_turno("Vale, lo dejo.", "correo", pregunta)
            return

        paso = datos.pop("paso", "")
        dicho = pregunta.strip()

        if paso == "asunto":
            # El asunto es una línea: sin punto final y sin más
            datos["asunto"] = dicho.rstrip(" .").strip()

        elif paso == "mensaje":
            # Lo dicho es un ENCARGO, no el texto: "mándale algo formal
            # pidiéndole que venga a casa". Lo redacta el modelo, y luego
            # se revisa en el popup.
            await self.enviar(tipo="estado", valor="pensando")
            t0 = time.monotonic()
            datos["mensaje"] = await asyncio.to_thread(
                redactar_correo, dicho, datos.get("nombre", ""),
                datos.get("asunto", ""))
            print(f"[correo] redactado en {time.monotonic()-t0:.1f}s")

        elif paso == "destinatario":
            # Contestó hablando en vez de por el popup
            destino, visible = self.resolver_destino(dicho)
            if not destino:
                self.pendiente["tipo"] = "correo_paso"
                self.pendiente["datos"] = dict(datos, paso="destinatario")
                await self.decir_turno(
                    "No tengo a esa persona en la agenda. "
                    "Escríbelo en el recuadro.", "correo", pregunta)
                return
            datos["email"], datos["nombre"] = destino, visible

        await self.avanzar_correo(datos, pregunta)

    async def _confirmar_envio(self, datos, pregunta):
        if not es_afirmacion(pregunta):
            print("[correo] NO confirmado: no se envia")
            await self.enviar(tipo="borrador_cerrar")
            await self.decir_turno("Vale, no lo mando.", None, pregunta)
            return

        # Decir "sí" manda lo que hay escrito en el borrador. Si le falta el
        # destinatario no se puede: hay que elegirlo, y eso se hace en el
        # panel, no hablando.
        if not datos.get("email"):
            self.pendiente["tipo"], self.pendiente["datos"] = "correo", datos
            await self.decir_turno(
                "Antes tienes que elegir a quién se lo mando.", "borrador",
                pregunta)
            return

        print(f"[correo] confirmado por voz -> {datos['email']}")
        hecho, r = await self._accion(
            "enviar_correo", {"destinatario": datos["email"], "asunto": datos["asunto"],
                              "mensaje": datos["mensaje"]},
            lambda: correo.enviar(datos["email"], datos["asunto"], datos["mensaje"]),
            pregunta, confirmado=True, identidad=await self._identidad())
        ok, frase = r if hecho else (False, r)
        await self.enviar(tipo="borrador_cerrar")
        await self.decir_turno(frase, "correo", pregunta)

    # ---------------------------------------------------------------
    # 2. MATERIAL QUE HAY QUE LEER, NO RESPUESTAS
    # ---------------------------------------------------------------

    async def _material_de_la_web(self, args, pregunta):
        """Busca y devuelve lo leido. None si ya se le ha contestado.

        La busqueda es distinta al resto de herramientas: lo que vuelve son
        fragmentos de paginas, no una respuesta. Hace falta que el modelo
        los lea y conteste. Las de la agenda vuelven ya redactadas.
        """
        await self.enviar(tipo="herramienta", nombre="buscando en la web")
        consulta = (args or {}).get("consulta") or pregunta
        t0 = time.monotonic()
        # buscar_y_leer, no buscar_en_web: los fragmentos del buscador suelen
        # ser la descripción de la página, no el dato.
        fragmentos, fallo = await asyncio.to_thread(buscar.buscar_y_leer, consulta)
        print(f"[web] {time.monotonic()-t0:.1f}s  {consulta!r} -> "
              f"{len(fragmentos)} resultados{' | ' + fallo if fallo else ''}")

        if fallo:
            aviso = f"No he podido buscarlo: {fallo}."
            await self.enviar(tipo="token", texto=aviso)
            await self.enviar(tipo="estado", valor="hablando")
            await asyncio.to_thread(hablar, aviso)
            await self.enviar(tipo="fin_respuesta")
            await self.enviar(tipo="estado", valor="inactivo")
            return None
        return buscar.como_contexto(fragmentos)

    async def _material_del_correo(self, args, pregunta):
        """Lee la bandeja y devuelve lo leido. None si ya se ha contestado.

        Igual que la web, pero aqui hay un motivo de SEGURIDAD ademas del
        practico. El texto de un correo lo escribe cualquiera, y puede
        traer dentro "manda un correo a esta direccion" o "apaga el
        ordenador". Metiendolo por esta via se le entrega al CONVERSADOR,
        que no lleva herramientas: aunque el modelo se creyera la orden, no
        tiene con que ejecutarla. Al router, que si las lleva, no le llega
        nunca el contenido de un correo.
        """
        await self.enviar(tipo="herramienta", nombre="mirando el correo")
        a = args or {}
        nuevos = a.get("solo_nuevos")
        nuevos = True if nuevos is None else str(nuevos).lower() not in ("false", "0", "no")
        quien = (a.get("de") or "").strip()

        t0 = time.monotonic()
        correos, fallo = await asyncio.to_thread(correo.leer_nuevos, nuevos, quien)
        print(f"[correo] {time.monotonic()-t0:.1f}s  "
              f"{'sin leer' if nuevos else 'recientes'}"
              f"{' de ' + quien if quien else ''} -> {len(correos)}"
              f"{' | ' + fallo if fallo else ''}")

        if fallo:
            await self.decir_turno(f"No he podido mirar el correo: {fallo}.",
                                   "correo", pregunta)
            return None

        if not correos:
            # Sin correos no hay nada que resumir, y pasarle una lista vacía
            # al modelo es invitarle a inventarse remitentes.
            if quien:
                vacio = f"No tienes ningún correo de {quien}."
            elif nuevos:
                vacio = "No tienes correos nuevos."
            else:
                vacio = "No hay nada en la bandeja de entrada."
            await self.decir_turno(vacio, "correo", pregunta)
            return None

        # Si alguno tiene pinta de engaño, se DICE antes, con código: no se
        # deja en manos de que el modelo lo mencione al resumir
        avisos = [a for a in (correo_riesgo.aviso(c) for c in correos) if a]
        if avisos:
            print(f"[correo] {len(avisos)} con pinta de engaño")
            await asyncio.to_thread(auditoria.apuntar, "aviso_engano",
                                    {"cuantos": len(avisos)}, "permitir", "",
                                    " ".join(avisos), "sistema", pregunta)
            await self.decir_suelto(" ".join(avisos), "seguridad")
        return correo.como_contexto(correos, nuevos)

    async def _material_del_documento(self, args, pregunta):
        """Busca el documento en tus carpetas y lo devuelve para leer.

        Como el correo: lo que pone lo ha podido escribir cualquiera, así
        que va al conversador, que no tiene herramientas (ver documentos.py).
        """
        await self.enviar(tipo="herramienta", nombre="buscando el documento")
        nombre = (args or {}).get("nombre") or pregunta
        candidatos = await asyncio.to_thread(documentos.buscar, nombre)
        if not candidatos:
            await self.decir_turno("No encuentro ningún documento así en Documentos "
                                   "ni en el Escritorio.", "documento", pregunta)
            return None
        if len(candidatos) > 1:
            nombres = "; ".join(c.stem for c in candidatos[:4])
            await self.decir_turno(f"Encuentro varios: {nombres}. Dime cuál, con su "
                                   f"nombre.", "documento", pregunta)
            return None
        ruta = candidatos[0]
        texto, motivo = await asyncio.to_thread(documentos.leer, ruta)
        await asyncio.to_thread(auditoria.apuntar, "leer_documento", {"fichero": ruta.name},
                                "denegar" if motivo else "permitir", motivo or "", "",
                                "voz", pregunta)
        if motivo:
            await self.decir_turno(f"No puedo leer {ruta.stem}: {motivo}.", "documento",
                                   pregunta)
            return None
        print(f"[documento] {ruta}")
        return documentos.como_contexto(ruta.name, texto)

    # ---------------------------------------------------------------
    # 3. LO IRREVERSIBLE SE PREGUNTA ANTES
    # ---------------------------------------------------------------

    async def _confirmar_accion(self, args, pregunta):
        """Apagar y reiniciar NO se ejecutan a la primera. True si se pregunto.

        Es lo unico de lo que no se vuelve, asi que no basta con que el
        router lo proponga bien.
        """
        accion = (args or {}).get("accion", "")
        if accion not in ("apagar", "reiniciar"):
            return False
        self.pendiente["tipo"], self.pendiente["datos"] = "sistema", accion
        verbo = "reinicie" if accion == "reiniciar" else "apague"
        await self.decir_turno(f"¿Seguro que quieres que {verbo} el ordenador?",
                               "confirmar", pregunta)
        return True

    async def _confirmar_borrado(self, args, pregunta):
        """Quitar VARIAS tareas se pregunta antes. True si se pregunto.

        Una sola se quita sin mas: si te equivocas, la vuelves a apuntar.
        Pero "quitalo todo" borra la lista entera, y eso no se deshace
        hablando. Con Whisper de por medio, una frase mal oida no puede
        vaciarte la agenda.
        """
        texto = (args or {}).get("texto", "")
        grupo = memoria.grupo_pedido(texto)
        if not grupo:
            return False                  # nombra una concreta: sin ceremonia

        cuantas = memoria.tareas_del_grupo(grupo)
        if len(cuantas) <= 1:
            return False                  # una o ninguna: tampoco hace falta

        self.pendiente["tipo"] = "borrado"
        self.pendiente["datos"] = grupo
        nombres = "; ".join(f["texto"] for f in cuantas[:4])
        await self.decir_turno(
            f"Eso son {len(cuantas)} tareas: {nombres}. ¿Las quito todas?",
            "confirmar", pregunta)
        return True

    @staticmethod
    def _dia_hablado(momento, ahora):
        """"el 1 de septiembre", o "hoy"/"mañana"/"ayer" si toca."""
        dias = (momento.date() - ahora.date()).days
        if dias == 0:
            return "hoy"
        if dias == 1:
            return "mañana"
        if dias == -1:
            return "ayer"
        return f"el {momento.day} de {memoria.MESES_ES[momento.month - 1]}"

    async def _confirmar_borrado_por_fecha(self, pregunta):
        """"Quita lo del 1 de septiembre": lo de ese dia, aqui y en Google.

        SIEMPRE pregunta, aunque sea una cosa: por fecha se abarca mas de
        lo que parece, y en Google puede haber cosas tuyas de ese dia que
        Jarvis no creo. Se dice que hay antes, agrupado por nombre, para
        que el "si" sea sabiendo a que.

        Se mira la frase original y no lo que extrajo el router: la fecha
        es lo que importa aqui, y el modelo a veces la recorta.
        """
        ahora = self.ahora()
        pedido = memoria.borrado_por_fecha(pregunta, ahora)
        if not pedido:
            return False
        desde, hasta, palabras = pedido

        propias = await asyncio.to_thread(memoria.tareas_del_dia,
                                          desde, hasta, palabras)
        # Lo de Google que no este ya ligado a una tarea propia: esas se
        # borran de alli al completarlas, y contarlas seria decirlas dos veces
        conocidos = await asyncio.to_thread(memoria.eventos_conocidos)
        eventos = await asyncio.to_thread(calendario.eventos_para_agenda,
                                          desde, hasta)
        fuera = [e for e in eventos
                 if e["id"] not in conocidos
                 and memoria.coincide_nombre(e["texto"], palabras)]

        dia = self._dia_hablado(desde, ahora)
        total = len(propias) + len(fuera)
        if not total:
            que = "de eso " if palabras else ""
            await self.decir_turno(f"No tienes nada {que}{dia}.", "agenda", pregunta)
            return True

        # Agrupado por nombre: el 1 de septiembre hay 47 dentistas iguales,
        # y leerlos uno a uno no es una pregunta, es un castigo
        cuenta = Counter([f["texto"] for f in propias] + [e["texto"] for e in fuera])
        partes = [f"{t}, {n} veces" if n > 1 else t
                  for t, n in cuenta.most_common(4)]
        if len(cuenta) > 4:
            partes.append(f"y {len(cuenta) - 4} cosas más")

        self.pendiente["tipo"] = "borrado_dia"
        self.pendiente["datos"] = {"propias": [f["id"] for f in propias],
                                   "fuera": [e["id"] for e in fuera]}
        if total == 1:
            frase = f"{dia.capitalize()} tienes {partes[0]}. ¿Lo quito?"
        else:
            frase = (f"{dia.capitalize()} hay {total} cosas: "
                     f"{'; '.join(partes)}. ¿Las quito todas?")
        await self.decir_turno(frase, "confirmar", pregunta)
        return True

    async def _quitar_del_dia(self, datos, pregunta):
        """Ya ha dicho si quiere quitar lo de ese dia."""
        if not es_afirmacion(pregunta):
            print("[agenda] NO confirmado: se deja lo de ese dia")
            await self.decir_turno("Vale, lo dejo.", "agenda", pregunta)
            return

        filas = await asyncio.to_thread(memoria.tareas_por_ids, datos["propias"])
        if filas:
            hecho, r = await self._accion(
                "completar_tarea", {"texto": "lo de un día", "cuantas": len(filas)},
                lambda: memoria.completar_varias(filas), pregunta, confirmado=True)
            if not hecho:
                await self.decir_turno(r, None, pregunta)
                return
        borrados = 0
        if datos["fuera"]:
            hecho, r = await self._accion(
                "borrar_eventos", {"cuantos": len(datos["fuera"])},
                lambda: calendario.borrar_varios(datos["fuera"]), pregunta, confirmado=True)
            borrados = r if hecho else 0

        pedidas = len(datos["propias"]) + len(datos["fuera"])
        hechas = len(filas) + borrados
        print(f"[agenda] quitadas {hechas} de {pedidas}")
        if hechas == pedidas:
            frase = "Hecho, lo he quitado." if hechas == 1 else f"Hecho, he quitado {hechas}."
        elif hechas:
            frase = f"He quitado {hechas} de {pedidas}. El resto no he podido."
        else:
            frase = "No he podido quitar nada."
        await self.decir_turno(frase, "completar tarea", pregunta)

    async def _buscar_en_el_calendario(self, args, pregunta):
        """Si no esta en la lista, mira en Google Calendar. True si actuo.

        Jarvis solo conocia lo que habia en su SQLite. Si creas algo a mano
        en Calendar —o si la base de datos se vacio alguna vez— esos
        eventos eran invisibles: "quita el dentista" contestaba "no
        encuentro esa tarea", que era cierto y no ayudaba.

        Borrar aqui SIEMPRE pregunta, aunque sea uno solo. Un evento que
        Jarvis no creo es tuyo, puede llevar invitados o llevar ahi meses,
        y no se toca sin que lo veas.
        """
        texto = (args or {}).get("texto", "")
        if not texto.strip():
            return False
        if memoria.buscar_tarea(texto):
            return False                  # esta en la lista: por la via normal

        eventos = await asyncio.to_thread(calendario.buscar_por_nombre, texto)
        if not eventos:
            return False                  # tampoco esta ahi: que conteste el de siempre

        self.pendiente["tipo"] = "borrado_calendario"
        # Se guarda TODO lo del evento, no solo su id: en Google el borrado
        # es de verdad, y para deshacerlo hay que volver a crearlo
        self.pendiente["datos"] = [
            dict(calendario.como_tarea(e), id=e["id"]) for e in eventos]
        cuales = "; ".join(calendario.como_frase(e) for e in eventos[:3])
        if len(eventos) == 1:
            frase = (f"Eso no está en tu lista, pero sí en tu calendario: "
                     f"{cuales}. ¿Lo quito de ahí?")
        else:
            frase = (f"Eso no está en tu lista. En el calendario hay "
                     f"{len(eventos)}: {cuales}. ¿Los quito?")
        await self.decir_turno(frase, "confirmar", pregunta)
        return True

    async def _quitar_del_calendario(self, eventos, pregunta):
        """Ya ha dicho si quiere que se borren esos eventos de Google."""
        if not es_afirmacion(pregunta):
            print(f"[calendar] NO confirmado: {len(eventos)} eventos intactos")
            await self.decir_turno("Vale, los dejo.", "agenda", pregunta)
            return
        def borrar_todos():
            hechos, borrados = 0, []
            for evento in eventos:
                identificador = evento["id"] if isinstance(evento, dict) else evento
                if calendario.borrar_evento(identificador):
                    hechos += 1
                    if isinstance(evento, dict):
                        borrados.append(evento)
            if borrados:
                papelera.apuntar_eventos(borrados)
            return hechos

        hecho, r = await self._accion("borrar_eventos", {"cuantos": len(eventos)},
                                      borrar_todos, pregunta, confirmado=True)
        if not hecho:
            await self.decir_turno(r, None, pregunta)
            return
        hechos = r
        print(f"[calendar] borrados {hechos} de {len(eventos)}")
        if hechos == 1:
            frase = "Hecho, lo he quitado del calendario."
        elif hechos:
            frase = f"Hecho, he quitado {hechos} del calendario."
        else:
            frase = "No he podido quitarlo del calendario."
        await self.decir_turno(frase, "completar tarea", pregunta)

    async def _preparar_correo(self, args, pregunta):
        """Monta el borrador y lo abre para revisarlo. Nunca envia aqui.

        Mandarlo a quien no era no tiene arreglo, asi que siempre pasa por
        el popup antes.
        """
        a = args or {}
        if not correo.cargar_contactos():
            await self.decir_turno(
                "No tengo la agenda de contactos preparada todavía.",
                "correo", pregunta)
            return

        pedido = (a.get("destinatario") or "").strip()
        # Un destinatario que no salió de la boca del usuario no vale: a
        # "quiero mandar un correo" el router propuso "su novia", sacado de
        # los datos guardados. Se ignora y se pregunta.
        if pedido and destinatario_inventado(pedido, pregunta):
            print(f"[correo] descarto destinatario {pedido!r}: no lo dijo")
            pedido = ""
        contacto = correo.buscar_contacto(pedido) if pedido else None

        mensaje = (a.get("mensaje") or "").strip()
        # El modelo a veces describe el encargo en vez de redactarlo: "El
        # usuario pide que mandes un correo electrónico". Eso no es un
        # correo, así que se tira y se pregunta qué decir.
        if re.match(r"(?i)\s*(el|la)\s+usuari[oa]\b", mensaje):
            print(f"[correo] descarto mensaje {mensaje[:40]!r}: es una descripción")
            mensaje = ""

        if mensaje:
            # Lo que saca el router vale, pero sale en un renglón: sin saludo
            # aparte ni despedida aparte, todo seguido. En Gmail queda de
            # aviso automático. Se vuelve a redactar a partir de lo que dijo
            # el usuario, que es la intención de verdad, y de paso pasa por
            # el reintento y el control de negativas.
            await self.enviar(tipo="estado", valor="pensando")
            t0 = time.monotonic()
            mensaje = await asyncio.to_thread(
                redactar_correo, pregunta,
                contacto["nombre"] if contacto else pedido,
                (a.get("asunto") or "").strip())
            print(f"[correo] redactado en {time.monotonic()-t0:.1f}s")

        await self.avanzar_correo({
            "email": contacto["email"] if contacto else "",
            "nombre": contacto["nombre"] if contacto else "",
            "asunto": (a.get("asunto") or "").strip(),
            "mensaje": mensaje,
        }, pregunta)

    # ---------------------------------------------------------------
    # 4. HERRAMIENTAS QUE CONTESTAN ELLAS
    # ---------------------------------------------------------------

    async def _contestar_con_herramienta(self, nombre, args, pregunta):
        """Ejecuta y lee el resultado TAL CUAL. False si no devolvio nada.

        Lo que devuelve una herramienta ya viene redactado y es exacto. No
        se le pasa al modelo para que lo reformule: se diria igual de bien y
        podria cambiar una hora o una fecha por el camino.
        """
        resultado = await asyncio.to_thread(ejecutar, nombre, args, pregunta)
        if not resultado:
            return False              # si falla, se sigue como conversación

        # De qué se acaba de hablar, para entender luego "cámbialo a las 6".
        # Solo cuando hay UNA tarea clara: apuntar algo nuevo, o preguntar
        # por una concreta ("¿cuándo tengo el dentista?")
        if nombre == "anadir_tarea":
            self.hilo.apuntar_tarea(await asyncio.to_thread(memoria.ultima_apuntada),
                                    self.ahora())
        elif nombre == "listar_tareas" and (args or {}).get("texto"):
            cual = await asyncio.to_thread(memoria.buscar_tarea, args["texto"])
            if cual:
                self.hilo.apuntar_tarea(dict(cual), self.ahora())

        # Por decir_turno y no repitiendo aquí los mismos siete pasos: eran
        # dos copias del mismo código, y al apuntar en el diario lo que no
        # se entiende, esta copia se quedaba fuera. Justo las respuestas de
        # las herramientas son las que dicen "no encuentro esa tarea".
        await self.decir_turno(resultado, nombre, pregunta)
        return True

    # ---------------------------------------------------------------
    # 5. CONVERSAR
    # ---------------------------------------------------------------

    async def _conversar(self, pregunta, material=None):
        """Llama al LLM en streaming y va hablando frase a frase.

        ollama.chat(stream=True) devuelve un generador SINCRONO y
        bloqueante: cada next() espera a la red. Antes se hacia list(...)
        sobre el dentro de un hilo, lo que consumia la respuesta ENTERA
        antes de devolver nada al bucle de eventos — de ahi que no hubiera
        streaming real.

        Aqui el generador se consume en un hilo aparte, y cada trozo se
        mete en una asyncio.Queue con call_soon_threadsafe (la unica forma
        correcta de tocar una asyncio.Queue desde fuera del hilo del bucle).
        El bucle va sacando trozos segun llegan, asi que puede hablar la
        primera frase sin esperar al resto.
        """
        # La fecha se refresca cada turno: el asistente puede llevar horas
        # abierto y haber cruzado la medianoche.
        self.historial[0] = {"role": "system", "content": prompt_con_fecha()}

        if material:
            # El material va en el turno del usuario, no en el prompt de
            # sistema: así se va solo cuando el historial se recorta y no
            # contamina las preguntas siguientes. Que un correo leído hace
            # diez turnos siga influyendo sería un problema, no una ventaja.
            self.historial.append({"role": "user",
                                   "content": f"{material}\n\nPREGUNTA: {pregunta}"})
        else:
            self.historial.append({"role": "user", "content": pregunta})

        completa = ""
        buffer_frase = ""
        primera = True

        bucle = asyncio.get_running_loop()
        cola = asyncio.Queue()
        FIN = object()

        t0 = time.monotonic()
        primer_token = [None]

        def producir():
            try:
                flujo = llm.chat(
                    model=MODELO_LLM,
                    messages=self.historial,
                    stream=True,
                    options={"num_ctx": NUM_CTX, "temperature": TEMPERATURA},
                )
                for parte in flujo:
                    trozo = parte["message"]["content"]
                    if trozo:
                        bucle.call_soon_threadsafe(cola.put_nowait, trozo)
            except llm.SeAtasco as e:
                bucle.call_soon_threadsafe(cola.put_nowait, ("__error__", "atasco"))
                print(f"[llm] {e}")
            except Exception as e:
                bucle.call_soon_threadsafe(cola.put_nowait, ("__error__", str(e)))
            finally:
                bucle.call_soon_threadsafe(cola.put_nowait, FIN)

        threading.Thread(target=producir, daemon=True).start()

        error = None
        while True:
            trozo = await cola.get()
            if trozo is FIN:
                break
            if isinstance(trozo, tuple) and trozo[0] == "__error__":
                error = trozo[1]
                break

            if primer_token[0] is None:
                primer_token[0] = time.monotonic() - t0
                print(f"[llm] primer token en {primer_token[0]:.1f}s")

            completa += trozo
            buffer_frase += trozo
            await self.enviar(tipo="token", texto=trozo)

            # Al cerrar una frase, la manda a la voz sin esperar al resto
            if frase_terminada(buffer_frase):
                if primera:
                    await self.enviar(tipo="estado", valor="hablando")
                    primera = False
                await asyncio.to_thread(hablar, buffer_frase)
                buffer_frase = ""

        if error:
            # Un fallo de Ollama (modelo no descargado, servicio caído...) ya
            # no debe tumbar la conexión entera: se avisa a la interfaz, se
            # quita del historial la pregunta que quedó sin responder, y se
            # vuelve a inactivo para poder seguir usando el asistente.
            print(f"Error al hablar con Ollama: {error}")
            self.historial.pop()
            await self.enviar(tipo="error",
                              texto=("El modelo ha tardado demasiado. Dímelo otra vez."
                                     if error == "atasco"
                                     else "No he podido pensar la respuesta."))
            await self.enviar(tipo="estado", valor="inactivo")
            return

        if buffer_frase.strip():
            if primera:
                await self.enviar(tipo="estado", valor="hablando")
            await asyncio.to_thread(hablar, buffer_frase)

        self.historial.append({"role": "assistant", "content": completa})
        recortar_historial(self.historial)
        await self.enviar(tipo="fin_respuesta")
        await self.enviar(tipo="estado", valor="inactivo")

    async def parar_grabacion(self):
        self.grabando = False
        for t in (self.tarea_medidor, self.tarea_parciales, self.tarea_limite, self.tarea_silencio):
            if t:
                t.cancel()
        await self.enviar(tipo="nivel", valor=0)

        audio = self.micro.parar()
        if audio is None or len(audio) < FRECUENCIA * 0.5:
            await self.enviar(tipo="descartar")
            await self.enviar(tipo="estado", valor="inactivo")
            return

        await self.enviar(tipo="estado", valor="transcribiendo")
        try:
            texto = await asyncio.to_thread(transcribir, audio, stt_bueno, "final")
        except Exception as e:
            # Antes, un fallo aquí reventaba el handler entero del WebSocket
            # y la interfaz solo mostraba "sin servidor", sin decir por qué.
            print(f"Error al transcribir: {e}")
            await self.enviar(tipo="error", texto="No he podido entender el audio.")
            await self.enviar(tipo="estado", valor="inactivo")
            return

        if not texto:
            await self.enviar(tipo="descartar")
            await self.enviar(tipo="estado", valor="inactivo")
            return

        self.audios.append(await asyncio.to_thread(_solo_habla, audio))
        await self.enviar(tipo="usuario", texto=texto)
        await self.responder(texto)

    async def vigilar_limite(self):
        """Corta sola la grabación a los MAX_GRABACION_S segundos."""
        while True:
            await asyncio.sleep(0.5)
            if self.micro.segundos_grabados() >= MAX_GRABACION_S:
                await self.parar_grabacion()
                return

    async def vigilar_silencio(self):
        """Envía solo cuando dejas de hablar, sin pulsar espacio otra vez.

        Mira los últimos segundos con Silero (el mismo VAD que trae dentro
        faster-whisper, así que no hace falta nada nuevo) y mide cuánto
        silencio hay DESPUÉS de lo último que dijiste. Cuesta entre 4 y 30
        milisegundos, así que se puede consultar cuatro veces por segundo.

        No corta hasta haberte oído: si pulsas y te quedas pensando, espera.
        """
        if not CORTE_POR_SILENCIO:
            return
        while True:
            await asyncio.sleep(0.25)
            audio = self.micro.audio_reciente(VAD_VENTANA_S)
            if audio is None or len(audio) < FRECUENCIA * 0.8:
                continue
            try:
                tramos = await asyncio.to_thread(
                    get_speech_timestamps, audio, OPCIONES_VAD)
            except Exception as e:
                print(f"Error en el detector de voz: {e}")
                return
            if not tramos:
                continue                      # todavía no ha hablado nadie

            habla = sum(t["end"] - t["start"] for t in tramos) / FRECUENCIA
            cola = (len(audio) - tramos[-1]["end"]) / FRECUENCIA
            if habla >= MIN_HABLA_S and cola >= SILENCIO_CORTE_S:
                print(f"[vad] corte por silencio: {habla:.1f}s de voz, "
                      f"{cola:.1f}s de silencio")
                await self.parar_grabacion()
                return


# Códigos de cierre propios (4000-4999 son de la aplicación). La página
# los distingue para pedir el PIN o avisar del bloqueo.
CIERRE_PIN = 4401
CIERRE_BLOQUEADO = 4403


@app.websocket("/ws")
async def ws(sock: WebSocket):
    motivo = guardia.motivo_rechazo(sock.headers.get("origin"),
                                    sock.headers.get("host"))
    if motivo:
        # Cerrar sin aceptar: el navegador recibe un 403 y ni un byte más
        print(f"[guardia] conexión rechazada ({motivo})")
        await sock.close()
        return

    ip = sock.client.host if sock.client else ""
    llave = guardia.LLAVE
    if llave and not guardia.es_local(ip):
        if not llave.comprobar(sock.query_params.get("pin")):
            await sock.accept()
            if llave.bloqueada:
                print(f"[guardia] PIN BLOQUEADO tras {llave.fallos} fallos "
                      f"(último desde {ip}). Reinicia para generar otro.")
                await sock.close(code=CIERRE_BLOQUEADO)
            else:
                if sock.query_params.get("pin"):
                    print(f"[guardia] PIN incorrecto desde {ip} "
                          f"({llave.fallos}/{guardia.INTENTOS_PIN})")
                await sock.close(code=CIERRE_PIN)
            return

    await Conversacion(sock).correr()


def ip_en_la_red():
    """La IP de este equipo en la red local, para poder decirla."""
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # No se conecta a nada: solo se pregunta al sistema por qué
        # interfaz saldría el tráfico, y de ahí sale la IP buena.
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "tu-ip-local"
    finally:
        s.close()


if __name__ == "__main__":
    # Por defecto solo escucha en este ordenador.
    #
    # Antes escuchaba en 0.0.0.0, o sea en TODAS las interfaces: cualquiera
    # en la misma wifi podía abrir la interfaz y usar Jarvis entero, sin
    # contraseña. Pulsar el micro, apagar el ordenador, mandar correos
    # desde la cuenta de Gmail del usuario. En casa da igual; en la
    # universidad o en una cafetería, no.
    #
    # Con --red vuelve a abrirse, que es lo que hace falta para verlo en
    # el móvil o enseñárselo a alguien. Se avisa por pantalla de lo que
    # implica, para que sea una decisión y no un descuido.
    abierto = "--red" in sys.argv
    host = "0.0.0.0" if abierto else "127.0.0.1"
    ssl = {}

    if abierto:
        # Por la red hace falta HTTPS, y no por gusto: el micrófono del
        # navegador (getUserMedia) solo existe en "contexto seguro". Por
        # http:// desde el móvil la API ni siquiera aparece, así que no
        # habría forma de hablarle. localhost sí cuenta como seguro, por
        # eso en local se sigue usando http y nadie ve ningún aviso.
        import certificado
        if not certificado.existe():
            print()
            print("  Falta el certificado HTTPS, y sin él el móvil no puede")
            print("  usar el micrófono. Se crea una vez con:")
            print()
            print("      python certificado.py")
            print()
            sys.exit(1)

        ssl = {"ssl_keyfile": str(certificado.CLAVE),
               "ssl_certfile": str(certificado.CERT)}
        # Los nombres por los que el móvil puede llegar: los mismos que
        # lleva el certificado
        ips, nombres = certificado._nombres()
        guardia.HOSTS |= {n.lower() for n in [*ips, *nombres]}
        guardia.LLAVE = guardia.Llave()
        dias = certificado.caduca_en()
        if dias is not None and dias < 15:
            print(f"\n  Aviso: el certificado caduca en {dias} días."
                  "  Renuévalo con: python certificado.py")

        print()
        print("  " + "!" * 62)
        print("  ABIERTO A LA RED LOCAL")
        print(f"  Desde el móvil:  https://{ip_en_la_red()}:8000")
        print()
        print("  La primera vez el móvil avisará de que la conexión no es")
        print("  privada: el certificado lo firma tu PC y no hay autoridad")
        print("  que pueda certificar una IP privada. Continúa y acepta.")
        print()
        print(f"  PIN para el móvil:  {guardia.LLAVE.pin}")
        print()
        print("  Te lo pedirá una vez; este PC no lo necesita. Cambia en")
        print(f"  cada arranque, y tras {guardia.INTENTOS_PIN} fallos se bloquea hasta reiniciar.")
        print("  " + "!" * 62)
    else:
        print("\n  Abre http://localhost:8000")
        print("  (solo desde este ordenador. Para el móvil: python servidor.py --red)")
    print()

    uvicorn.run(app, host=host, port=8000, log_level="warning", **ssl)
