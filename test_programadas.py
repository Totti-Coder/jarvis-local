"""Programadas y detector de engaños en el correo. Stdlib: corre en el CI.

Uso:  python test_programadas.py
"""

import base64
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import memoria

memoria.BASE = Path(tempfile.mkdtemp()) / "programadas.db"
memoria.preparar()

import correo  # noqa: E402
import correo_riesgo as cr  # noqa: E402
import planificador  # noqa: E402
import politica  # noqa: E402
import programadas as pg  # noqa: E402

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


print("Cuándo")
for frase, esperado in [
    ("Cada mañana a las 8, dime el tiempo", (8, 0, [], None, "dime el tiempo")),
    ("De lunes a viernes a las 9 abre el navegador", (9, 0, [0, 1, 2, 3, 4], None, "abre el navegador")),
    ("Todos los días a las 10 de la noche recuérdame tomar la pastilla",
     (22, 0, [], None, "recuérdame tomar la pastilla")),
    ("Cada lunes a las nueve y media abre Spotify", (9, 30, [0], None, "abre Spotify")),
    ("Los domingos a las 8 de la tarde dime mis tareas", (20, 0, [6], None, "dime mis tareas")),
    ("Los fines de semana a las 10 pon música", (10, 0, [5, 6], None, "pon música")),
    ("Cada tarde, dime mis tareas", (17, 0, [], None, "dime mis tareas")),
    ("Cuando acabe el pomodoro, pon música", (None, 0, [], "temporizador", "pon música")),
]:
    r = pg.interpretar(frase)
    caso(f"{frase!r}", r and (r[0].hora, r[0].minuto, r[0].dias, r[0].evento, r[1]), esperado)
for frase in ["El fin de semana a las 11 tengo dentista",   # una vez: tarea normal
              "El domingo a las 8 tengo misa", "Cada lunes abre Spotify",   # sin hora
              "Cada vez que hablo", "¿Qué tengo mañana?"]:
    caso(f"{frase!r} NO es programar", pg.interpretar(frase), None)

print("\nQué: se decide al crearla, y no todo vale")
RUTAS = {"dime el tiempo": ("el_tiempo", {}), "abre el navegador": ("abrir_programa", {"programa": "navegador"}),
         "apaga el ordenador": ("control_sistema", {"accion": "apagar"}),
         "busca las noticias": ("buscar_en_web", {"consulta": "noticias"}),
         "cuentame un chiste": (None, None)}


def montar(resto):
    return pg.montar_pasos(resto, planificador.trocear, lambda t: None,
                           lambda t: RUTAS.get(planificador._normal(t), (None, None)),
                           politica.POLITICA.nivel)


pasos, motivo = montar("dime el tiempo y abre el navegador")
caso("herramientas guardadas con sus argumentos",
     [(p["tipo"], p["nombre"]) for p in pasos], [("herramienta", "el_tiempo"),
                                                 ("herramienta", "abrir_programa")])
caso("apagar NO se programa", "no tiene vuelta atrás" in montar("apaga el ordenador")[1], True)
caso("buscar en la web tampoco (necesita conversar)",
     "necesita que hablemos" in montar("busca las noticias")[1], True)
caso("lo que no se entiende no se guarda", "no sé qué hacer" in montar("cuéntame un chiste")[1], True)
pasos, _ = montar("recuérdame tomar la pastilla")
caso("un recordatorio guarda lo que hay que decir",
     (pasos[0]["tipo"], pasos[0]["args"]["texto"]), ("decir", "tomar la pastilla"))
pasos, _ = montar("dime mis correos")
caso("el correo, como resumen hecho por código", pasos[0]["tipo"], "correo")

print("\nGuardar y cuándo toca")
p = pg.interpretar("De lunes a viernes a las 9 abre el navegador")[0]
p.pasos = montar("abre el navegador")[0]
id_ = pg.guardar(p)
g = pg.todas()[0]
lunes9 = datetime(2026, 12, 7, 9, 0, 30)
caso("toca el lunes a las 9", pg.toca(g, lunes9), True)
caso("a las 9 y 4 todavía", pg.toca(g, lunes9.replace(minute=4)), True)
caso("a las 9 y 20 ya no: si estaba apagado, se salta", pg.toca(g, lunes9.replace(minute=20)), False)
caso("el sábado no", pg.toca(g, datetime(2026, 12, 12, 9, 1)), False)
caso("marcar: se la queda el primero", pg.marcar(id_, lunes9), True)
caso("el segundo no (dos vigilantes no la hacen dos veces)", pg.marcar(id_, lunes9), False)
caso("y ya no toca hoy", pg.toca(pg.todas()[0], lunes9.replace(minute=2)), False)
caso("mañana sí", pg.toca(pg.todas()[0], datetime(2026, 12, 8, 9, 1)), True)
for i in range(pg.MAX_PROGRAMADAS - 1):
    pg.guardar(p)
caso("como mucho 10", pg.guardar(p), None)
caso("listarlas", pg.frase_lista().startswith("Tienes 10 cosas programadas"), True)
caso("quitar por la hora", len(pg.cuales_quitar("lo programado de las 9", pg.todas())), 10)
caso("quitar todo", pg.quitar([x.id for x in pg.todas()]), 10)
for frase, esperado in [("¿Qué tengo programado?", ("listar", None)),
                        ("Quita lo programado de las 9", ("quitar", "lo programado de las 9")),
                        ("Borra todo lo programado", ("quitar", "todo lo programado"))]:
    caso(f"{frase!r}", pg.orden(frase), esperado)

print("\nLa política: lo programado nunca es irreversible")
caso("apagar desde una programada, ni confirmado",
     politica.POLITICA.decidir("control_sistema", {"accion": "apagar"}, "programada", True)[0],
     "denegar")
caso("abrir un programa sí",
     politica.POLITICA.decidir("abrir_programa", {}, "programada")[0], "permitir")

print("\nCorreos con pinta de engaño")
bueno = {"de": "PayPal", "direccion": "service@paypal.com", "asunto": "Recibo de tu pago",
         "texto": "Has pagado 10 euros.", "enlaces": [("Ver", "https://www.paypal.com/x")]}
ana = {"de": "Ana", "direccion": "ana.garcia@gmail.com", "asunto": "Cena del viernes",
       "texto": "¿Te viene bien a las 9?"}
for nombre, c, esperado in [
    ("PayPal de verdad", bueno, False),
    ("un correo de Ana", ana, False),
    ("dice ser PayPal desde otro dominio",
     dict(bueno, direccion="soporte@paypa1-seguridad.com"), True),
    ("dominio que imita al banco",
     {"de": "Atención al cliente", "direccion": "aviso@santander.es.verificar-cuenta.com",
      "asunto": "Aviso"}, True),
    ("enlace que dice una cosa y lleva a otra",
     dict(ana, enlaces=[("www.bbva.es", "http://bbva-acceso.ru/login")]), True),
    ("adjunto ejecutable disfrazado",
     dict(ana, adjuntos=["factura.pdf.exe"]), True),
    ("solo meter prisa no basta",
     dict(ana, texto="Es urgente, contesta hoy mismo"), False),
    ("prisa + pedir datos + acortador, sí",
     dict(ana, texto="Su cuenta será suspendida en 24 horas. Confirme su cuenta aquí",
          enlaces=[("aquí", "https://bit.ly/abc")]), True),
]:
    caso(nombre, cr.es_sospechoso(cr.senales(c)), esperado)
caso("el aviso dice por qué",
     cr.aviso(dict(bueno, direccion="x@paypa1-seguridad.com")),
     "Ojo con el correo de PayPal: tiene pinta de engaño, dice ser de Paypal pero "
     "escribe desde paypa1-seguridad.com.")


def b64(t):
    return base64.urlsafe_b64encode(t.encode()).decode()


payload = {"mimeType": "multipart/mixed", "parts": [
    {"mimeType": "text/html", "body": {"data": b64(
        '<p>Pague <a href="http://1.2.3.4/pago">aquí</a></p>')}},
    {"mimeType": "application/octet-stream", "filename": "factura.zip", "body": {}}]}
caso("enlaces y adjuntos del MIME", correo.enlaces_y_adjuntos(payload),
     ([("aquí", "http://1.2.3.4/pago")], ["factura.zip"]))
caso("el resumen por código incluye el aviso",
     correo.resumen_breve([ana, dict(bueno, direccion="x@paypa1-seguridad.com")]).count("Ojo"), 1)
caso("y sin correos lo dice", correo.resumen_breve([]), "No tienes correos nuevos.")
caso("el contexto para el modelo lleva el aviso FUERA del texto del correo",
     "[AVISO DE JARVIS, no del correo" in correo.como_contexto(
         [dict(bueno, direccion="x@paypa1-seguridad.com", cuando="")]), True)

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
