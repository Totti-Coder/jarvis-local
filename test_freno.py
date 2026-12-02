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

    print("\nVarias órdenes en una frase")
    hechas = []
    rutas = {"abre spotify": ("abrir_programa", {"programa": "spotify"}),
             "sube el volumen": ("control_sistema", {"accion": "subir volumen"}),
             "apaga el ordenador": ("control_sistema", {"accion": "apagar"})}
    import planificador
    servidor.enrutar = lambda t: rutas.get(planificador._normal(t), (None, None))
    router.FUNCIONES["abrir_programa"] = lambda programa="", **k: (
        hechas.append(("abrir", programa)), f"Abriendo {programa}.")[1]
    router.FUNCIONES["control_sistema"] = lambda accion="", **k: (
        hechas.append(("sistema", accion)), "Hecho.")[1]
    politica.POLITICA.olvidar_usos()

    s5 = Socket()
    conv5 = servidor.Conversacion(s5)
    await conv5.responder("Abre Spotify y sube el volumen")
    caso("hace las dos, en orden", hechas, [("abrir", "spotify"), ("sistema", "subir volumen")])
    panel = [m for m in s5.mensajes if m.get("tipo") == "rutina"]
    caso("las enseña en el panel como plan",
         (panel[0].get("titulo"), panel[0].get("pasos")),
         ("Plan", ["Abre Spotify", "Sube el volumen"]))
    caso("y marca cada paso según termina",
         [m.get("ok") for m in panel if m.get("fase") == "paso"], [True, True])
    dicho = " ".join(m.get("texto", "") for m in s5.mensajes if m.get("tipo") == "token")
    caso("cuenta lo hecho", dicho, "Abriendo spotify. Hecho.")

    hechas.clear()
    s6 = Socket()
    conv6 = servidor.Conversacion(s6)
    await conv6.responder("Abre Spotify y apaga el ordenador")
    caso("con algo irreversible, no hace NADA antes de preguntar", hechas, [])
    caso("pregunta por el plan entero", conv6.pendiente["tipo"], "plan")
    await conv6.responder("no")
    caso("con un no, sigue sin hacer nada", hechas, [])

    await conv6.responder("Abre Spotify y apaga el ordenador")
    await conv6.responder("sí")
    caso("con un sí, lo hace todo (apagar incluido, ya confirmado)",
         hechas, [("abrir", "spotify"), ("sistema", "apagar")])
    router.FUNCIONES["control_sistema"] = lambda accion="", **k: original(accion)

    print("\nTu voz, antes de lo irreversible")
    import numpy as np
    import voz_propia
    apagados = []
    servidor.sistema.ejecutar_accion = lambda a: (apagados.append(a), "Apago.")[1]
    veredictos = iter(["no_verificada", "verificada"])
    voz_propia.alta = lambda: True
    voz_propia.comprobar = lambda audio: (next(veredictos), 0.5)
    for veredicto in ("no_verificada", "verificada"):
        s7 = Socket()
        conv7 = servidor.Conversacion(s7)
        conv7.audios.extend([np.zeros(16000 * 2, dtype=np.float32)] * 2)
        conv7.pendiente = {"tipo": "sistema", "datos": "apagar"}
        await conv7.responder("sí")
        dicho = " ".join(m.get("texto", "") for m in s7.mensajes if m.get("tipo") == "token")
        if veredicto == "no_verificada":
            caso("con otra voz, el 'sí' no apaga", apagados, [])
            caso("y dice por qué", "no reconozco tu voz" in dicho, True)
        else:
            caso("con tu voz, sí", apagados, ["apagar"])

    print("\nAprender tu voz hablando")
    guardadas = []
    voz_propia.disponible = lambda: True
    voz_propia.huella = lambda audio: [1.0, 0.0]
    voz_propia.guardar_muestra = lambda vec: (guardadas.append(vec), len(guardadas))[1]
    s8 = Socket()
    conv8 = servidor.Conversacion(s8)
    await conv8.responder("Aprende mi voz")
    caso("pide frases", conv8.pendiente["tipo"], "voz_alta")
    conv8.audios.append(np.zeros(8000, dtype=np.float32))          # medio segundo
    await conv8.responder("Hola")
    caso("una muy corta no vale: pide otra", (guardadas, conv8.pendiente["tipo"]),
         ([], "voz_alta"))
    for _ in range(3):
        conv8.audios.append(np.zeros(16000 * 3, dtype=np.float32))
        await conv8.responder("Una frase de unos segundos")
    caso("con tres buenas, aprendida", (len(guardadas), conv8.pendiente["tipo"]), (3, None))
    dicho = [m.get("texto") for m in s8.mensajes if m.get("tipo") == "token"]
    caso("y lo dice", dicho[-1].startswith("Listo."), True)

    print("\nProgramar algo hablando, y que se haga a su hora")
    import programadas
    from datetime import datetime
    rutas["dime el tiempo"] = ("el_tiempo", {})
    servidor.enrutar = lambda t: rutas.get(planificador._normal(t), (None, None))
    router.FUNCIONES["el_tiempo"] = lambda **k: "Hace sol."
    router.FUNCIONES["abrir_programa"] = lambda programa="", **k: (
        hechas.append(("abrir", programa)), f"Abriendo {programa}.")[1]
    hechas.clear()
    s9 = Socket()
    conv9 = servidor.Conversacion(s9)
    await conv9.responder("De lunes a viernes a las 8, dime el tiempo y abre Spotify")
    dicho = " ".join(m.get("texto", "") for m in s9.mensajes if m.get("tipo") == "token")
    caso("repite lo que ha entendido y pregunta",
         "de lunes a viernes a las 8 de la mañana" in dicho and "¿Lo guardo?" in dicho, True)
    caso("y al crearla no hace nada todavía", hechas, [])
    await conv9.responder("sí")
    caso("guardada", len(programadas.todas()), 1)

    dichos = []
    servidor.hablar = lambda t: dichos.append(t)
    lanzadas = await servidor.vuelta_de_programadas(datetime(2026, 12, 7, 8, 0, 20))
    await asyncio.gather(*lanzadas)
    caso("el lunes a las 8 lo hace", hechas, [("abrir", "spotify")])
    caso("y lo dice (sin pestaña abierta, por los altavoces)",
         dichos[-1] if dichos else None, "Hace sol. Abriendo spotify.")
    lanzadas = await servidor.vuelta_de_programadas(datetime(2026, 12, 7, 8, 2))
    caso("y no lo repite el mismo día", lanzadas, [])
    servidor.hablar = lambda t: None

    s10 = Socket()
    conv10 = servidor.Conversacion(s10)
    await conv10.responder("Cada noche a las 11 apaga el ordenador")
    dicho = " ".join(m.get("texto", "") for m in s10.mensajes if m.get("tipo") == "token")
    caso("apagar no se programa", "no tiene vuelta atrás" in dicho, True)
    await conv10.responder("Quita lo programado de las 8")
    caso("y se quita hablando", programadas.todas(), [])

    print("\nEl correo con pinta de engaño se avisa antes, por código")
    import correo as correo_mod
    correo_mod.leer_nuevos = lambda nuevos=True, de="": ([
        {"de": "PayPal", "direccion": "x@paypa1-seguridad.com", "asunto": "Cuenta suspendida",
         "cuando": "", "texto": "Confirme su cuenta en 24 horas", "enlaces": [], "adjuntos": []}],
        None)
    s11 = Socket()
    conv11 = servidor.Conversacion(s11)
    material = await conv11._material_del_correo({}, "léeme los correos")
    avisos = [m.get("texto") for m in s11.mensajes if m.get("tipo") == "dicho"]
    caso("lo dice antes de resumir", bool(avisos) and avisos[0].startswith("Ojo con el correo"),
         True)
    caso("y el modelo lo recibe marcado como aviso de Jarvis", "AVISO DE JARVIS" in material, True)

    print("\n¿Qué has hecho hoy?")
    s4 = Socket()
    conv4 = servidor.Conversacion(s4)
    await conv4.responder("¿Qué acciones has hecho hoy?")
    dicho = " ".join(m.get("texto", "") for m in s4.mensajes if m.get("tipo") == "token")
    caso("cuenta lo que ha hecho y lo que ha frenado",
         "Hoy he hecho" in dicho and "he frenado" in dicho, True)


asyncio.run(principal())
servidor.CONEXIONES.clear()
print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
