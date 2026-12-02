"""El freno de mano y la política, con el servidor de verdad.

"Para todo" con un correo a medias y un temporizador en marcha: que se
cierre el popup, se olvide la pregunta (un "sí" después ya no manda nada)
y se cancele el temporizador. Y que lo irreversible no se pueda hacer
saltándose la confirmación aunque alguien llame directo a la herramienta.

Carga el servidor (y con él Whisper), así que corre en local, no en el CI.

Uso:  python test_freno.py
"""

import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import memoria  # noqa: E402

memoria.BASE = Path(tempfile.mkdtemp()) / "freno.db"

import servidor  # noqa: E402

memoria.fuente_externa = memoria.crear_externo = memoria.borrar_externo = None
servidor.hablar = lambda t: None
servidor.aviso_escritorio.mostrar = lambda t: True

import auditoria  # noqa: E402
import politica  # noqa: E402
import router  # noqa: E402

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


class Socket:
    def __init__(self):
        self.mensajes = []

    async def send_text(self, texto):
        self.mensajes.append(json.loads(texto))

    async def send_bytes(self, datos):
        pass

    async def accept(self):
        pass


async def principal():
    enviados = []
    servidor.correo.enviar = lambda *a: (enviados.append(a), (True, "Enviado."))[1]

    print("\"Para todo\" con un correo a medias y un temporizador")
    s = Socket()
    conv = servidor.Conversacion(s)
    conv.bucle_principal = asyncio.get_running_loop()
    conv.pendiente = {"tipo": "correo", "datos": {
        "email": "ana@x.com", "nombre": "Ana", "asunto": "Hola", "mensaje": "Hola"}}
    await conv.poner_temporizador(600)
    await conv.responder("Jarvis, para todo")
    tipos = [m.get("tipo") for m in s.mensajes]
    caso("cierra el popup del correo", "borrador_cerrar" in tipos, True)
    caso("olvida la pregunta pendiente", conv.pendiente["tipo"], None)
    caso("cancela el temporizador", servidor.TEMPORIZADOR, None)
    dicho = [m.get("texto") for m in s.mensajes if m.get("tipo") == "token"]
    caso("y dice qué ha parado",
         dicho, ["Parado: pregunta pendiente descartada, temporizador cancelado."])

    await conv.responder("sí")
    caso("un 'sí' después ya no manda el correo", enviados, [])

    print("\nEl botón Detener sin nada en marcha")
    s2 = Socket()
    conv2 = servidor.Conversacion(s2)
    await conv2.detener_todo()
    caso("lo dice, sin inventarse que paró algo",
         [m.get("texto") for m in s2.mensajes if m.get("tipo") == "dicho"],
         ["Parado. No había nada en marcha."])

    print("\nLo irreversible no se salta la confirmación")
    apagado = []
    original = servidor.sistema.ejecutar_accion
    router.FUNCIONES["control_sistema"] = lambda accion="", **k: apagado.append(accion) or "Apago."
    r = router.ejecutar("control_sistema", {"accion": "apagar"}, "apaga")
    caso("llamar directo a apagar NO apaga", apagado, [])
    caso("y dice por qué", "vuelta atrás" in r, True)
    router.FUNCIONES["control_sistema"] = lambda accion="", **k: original(accion)

    print("\nEl correo confirmado pasa, y queda en el registro sin su cuerpo")
    s3 = Socket()
    conv3 = servidor.Conversacion(s3)
    conv3.pendiente = {"tipo": "correo", "datos": {
        "email": "ana@x.com", "nombre": "Ana", "asunto": "Cena",
        "mensaje": "Un mensaje privado que no debe quedar en el registro"}}
    await conv3.responder("sí, mándalo")
    caso("se envía", len(enviados), 1)
    e = [x for x in auditoria.entradas() if x["herramienta"] == "enviar_correo"][-1]
    caso("apuntado como permitido", e["decision"], "permitir")
    caso("sin el texto del correo", "privado" in e["args"], False)
    caso("la cadena del registro está entera", auditoria.verificar()[0], True)

    print("\n¿Qué has hecho hoy?")
    s4 = Socket()
    conv4 = servidor.Conversacion(s4)
    await conv4.responder("¿Qué acciones has hecho hoy?")
    dicho = " ".join(m.get("texto", "") for m in s4.mensajes if m.get("tipo") == "token")
    caso("cuenta el correo", "enviar un correo" in dicho, True)


asyncio.run(principal())
servidor.CONEXIONES.clear()
print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
