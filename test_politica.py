"""La política y el registro: qué se hace, qué se pregunta, qué se frena.

Sin red, sin modelo y con el reloj fijado: corre en el CI.

Uso:  python test_politica.py
"""

import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import memoria

memoria.BASE = Path(tempfile.mkdtemp()) / "politica.db"
memoria.preparar()

import auditoria  # noqa: E402
import ordenes  # noqa: E402
import politica  # noqa: E402

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


reloj = [1000.0]
p = politica.Politica(reloj=lambda: reloj[0])

print("Qué se hace, qué se pregunta, qué no")
caso("leer, de tu voz: se hace", p.decidir("listar_tareas")[0], "permitir")
caso("reversible, de tu voz: se hace", p.decidir("abrir_programa")[0], "permitir")
caso("herramienta que no está en el catálogo: no",
     p.decidir("borrar_disco_duro")[0], "denegar")
caso("origen inventado: no", p.decidir("listar_tareas", origen="hacker")[0], "denegar")
caso("enviar un correo sin confirmar: se pregunta",
     p.decidir("enviar_correo")[0], "confirmar")
caso("enviar un correo confirmado: se hace",
     p.decidir("enviar_correo", confirmado=True)[0], "permitir")
caso("apagar sin confirmar: se pregunta",
     p.decidir("control_sistema", {"accion": "apagar"})[0], "confirmar")
caso("subir el volumen: se hace",
     p.decidir("control_sistema", {"accion": "subir volumen"})[0], "permitir")

print("\nLo que viene de fuera (una web, un correo) solo se lee")
caso("leer, aunque venga de fuera: vale",
     p.decidir("buscar_en_web", origen="externo")[0], "permitir")
caso("abrir un programa porque lo dice una web: no",
     p.decidir("abrir_programa", origen="externo")[0], "denegar")
caso("enviar un correo porque lo dice un correo: no, ni confirmado",
     p.decidir("enviar_correo", origen="externo", confirmado=True)[0], "denegar")

print("\nLímites: un bucle no manda cincuenta correos")
for _ in range(5):
    p.ejecutar("enviar_correo", {}, lambda: (True, "Enviado."), confirmado=True)
d, motivo = p.decidir("enviar_correo", confirmado=True)
caso("el sexto en una hora se frena", d, "denegar")
caso("y se dice por qué", "demasiado" in motivo, True)
reloj[0] += 3601
caso("pasada la hora, vuelve a poder", p.decidir("enviar_correo", confirmado=True)[0],
     "permitir")
for _ in range(10):
    p.ejecutar("abrir_programa", {}, lambda: "Abriendo.")
caso("once programas en un minuto: no", p.decidir("abrir_programa")[0], "denegar")
caso("pero leer sigue libre", p.decidir("listar_tareas")[0], "permitir")
reloj[0] += 61
caso("al minuto, sí", p.decidir("abrir_programa")[0], "permitir")

print("\nejecutar(): hace, frena o pregunta, y lo apunta siempre")
hechas = []
caso("permitida: devuelve lo que devuelve la acción",
     p.ejecutar("anadir_tarea", {"texto": "pan"}, lambda: hechas.append(1) or "Apuntado."),
     "Apuntado.")
try:
    p.ejecutar("enviar_correo", {}, lambda: hechas.append(2))
    r = "se hizo"
except politica.Confirmar:
    r = "pregunta"
caso("irreversible sin confirmar: no se ejecuta, pregunta", (r, hechas), ("pregunta", [1]))
try:
    p.ejecutar("cerrar_programa", {}, lambda: hechas.append(3), origen="externo")
    r = "se hizo"
except politica.Denegado:
    r = "frenada"
caso("de fuera: no se ejecuta", (r, hechas), ("frenada", [1]))

print("\nEl registro")
ultimas = auditoria.entradas()
caso("se apuntan las hechas y las frenadas",
     {e["decision"] for e in ultimas} >= {"permitir", "denegar", "confirmar"}, True)
auditoria.apuntar("enviar_correo", {"destinatario": "ana@x.com",
                                    "mensaje": "Hola Ana, " * 50})
e = auditoria.entradas()[-1]
caso("el cuerpo de un correo NO se guarda, solo su tamaño",
     '"mensaje": "(500 caracteres)"' in e["args"], True)
caso("lo largo se recorta",
     len(auditoria._recortar("x" * 300)) < 80, True)
caso("la cadena está entera", auditoria.verificar()[0], True)

n = len(auditoria.entradas())
caso("pasados los 180 días, se va todo lo viejo",
     auditoria.limpiar(dias=180, ahora=datetime.now() + timedelta(days=181)), n)
for i in range(5):
    auditoria.apuntar("anadir_tarea", {"texto": f"tarea {i}"})
caso("y la cadena sigue cuadrando desde el ancla", auditoria.verificar(), (True, 5))

with sqlite3.connect(memoria.BASE) as con:
    ids = [f[0] for f in con.execute("SELECT id FROM auditoria ORDER BY id")]
    con.execute("UPDATE auditoria SET resultado = 'otra cosa' WHERE id = ?", (ids[2],))
caso("si alguien cambia una línea, se nota y se dice dónde",
     auditoria.verificar(), (False, ids[2]))
with sqlite3.connect(memoria.BASE) as con:
    con.execute("DELETE FROM auditoria WHERE id = ?", (ids[2],))
caso("si la borra, también: la siguiente ya no encaja",
     auditoria.verificar(), (False, ids[3]))
with sqlite3.connect(memoria.BASE) as con:
    con.execute("DELETE FROM auditoria WHERE id <= ?", (ids[3],))
caso("y borrar el principio lo delata el ancla", auditoria.verificar(), (False, ids[4]))

print("\nContarlo en voz alta")
auditoria.preparar()
with sqlite3.connect(memoria.BASE) as con:
    con.execute("DELETE FROM auditoria_ancla")
hoy = datetime.now().replace(hour=10, minute=0)
auditoria.apuntar("abrir_programa", {"programa": "spotify"}, ahora=hoy)
auditoria.apuntar("orden:cronometro", {"dato": "'empezar'"}, ahora=hoy)
auditoria.apuntar("enviar_correo", {}, "denegar", "van 5 seguidas en una hora, y es demasiado",
                  ahora=hoy)
f = auditoria.frase_resumen(hoy + timedelta(minutes=5))
caso("dice lo hecho", "abrir un programa, spotify" in f, True)
caso("y lo frenado, con el motivo", "he frenado 1" in f and "demasiado" in f, True)
caso("las órdenes fijas no se cuentan como acciones", "orden" not in f, True)

print("\nPreguntas por el registro y el freno de mano")
for frase, esperado in [
    ("¿Qué acciones has hecho hoy?", ("registro", "resumen")),
    ("¿Qué has hecho por mí hoy?", ("registro", "resumen")),
    ("Verifica el registro", ("registro", "verificar")),
    ("¿Qué has hecho hoy?", None),          # charla: te pregunta a ti
]:
    caso(f"{frase!r}", ordenes.detectar(frase), esperado)
for frase, esperado in [
    ("Para todo", True), ("Jarvis, detente", True), ("Alto", True),
    ("Detenlo todo ya", True), ("Para", False), ("Para el cronómetro", False),
    ("Para la música", False), ("Todo para mañana", False),
]:
    caso(f"{frase!r} es el freno", politica.es_parar_todo(frase), esperado)

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
