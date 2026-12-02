"""Actas: qué se pide, el documento, y que el modelo no invente tareas.

Sin micrófono ni modelo: el modelo es un doble que contesta lo que se le
diga. Corre en el CI.

Uso:  python test_actas.py
"""

import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import actas as a

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


print("Qué se pide")
for frase, esperado in [("Graba la reunión", "empezar"), ("Jarvis, haz el acta", "empezar"),
                        ("Empieza a grabar el acta", "empezar"),
                        ("Termina el acta", "terminar"), ("Para la reunión", "terminar"),
                        ("Fin de la reunión", "terminar"), ("¿Estás grabando?", "estado"),
                        ("¿Qué es un acta?", None), ("Mañana tengo reunión", None),
                        ("Graba un vídeo", None)]:
    caso(f"{frase!r}", a.orden(frase), esperado)

print("\nEl acta en disco")
carpeta = Path(tempfile.mkdtemp())
inicio = datetime(2026, 12, 3, 10, 0)
acta = a.Acta(inicio, carpeta)
caso("el nombre lo pone Jarvis", acta.ruta.name, "acta_2026-12-03_1000.md")
acta.anadir("Hola a todos, empezamos con el presupuesto.", inicio + timedelta(minutes=1))
caso("se va guardando mientras dura (un corte no se la lleva)",
     acta.ruta.with_suffix(".parcial.md").read_text(encoding="utf-8").startswith("[10:01] Hola"),
     True)
acta.anadir("Luis preparará el informe de costes para el viernes.", inicio + timedelta(minutes=5))
acta.anadir("", inicio + timedelta(minutes=6))          # un trozo sin voz no cuenta
caso("los trozos vacíos no cuentan", len(acta.trozos), 2)

print("\nResumir: el modelo propone, el código comprueba")
respuesta = """RESUMEN: Se habló del presupuesto del año.
DECISION: Se aprueba el presupuesto.
TAREA: Luis prepara el informe de costes | el viernes
TAREA: Contratar una agencia de viajes a Japón |
- TAREA: Revisar el presupuesto"""
llamadas = []
resumen, decisiones, tareas = a.resumir(acta, lambda m: (llamadas.append(m), respuesta)[1])
caso("resumen y decisiones", (resumen, decisiones),
     ("Se habló del presupuesto del año.", ["Se aprueba el presupuesto."]))
# "Revisar el presupuesto" también cae: se habló del presupuesto, pero nadie
# dijo que hubiera que revisarlo. Una palabra suelta no basta
caso("las tareas que salen de lo dicho se quedan; las inventadas, no",
     [t["texto"] for t in tareas], ["Luis prepara el informe de costes"])
caso("con su cuándo, si se dijo", tareas[0]["cuando"], "el viernes")
caso("al modelo le llega marcado como transcripción, no como órdenes",
     "INICIO DE LA TRANSCRIPCIÓN" in llamadas[0][1]["content"], True)

larga = a.Acta(inicio, carpeta)
larga.anadir("palabra " * 3000)
n = []
a.resumir(larga, lambda m: (n.append(1), "RESUMEN: parte.")[1])
caso("una reunión larga se resume por partes", len(n), 3)
caso("sin nada grabado no se llama al modelo",
     a.resumir(a.Acta(inicio, carpeta), lambda m: 1 / 0)[0], "No se oyó nada que transcribir.")

ruta = acta.guardar(resumen, decisiones, tareas, inicio + timedelta(minutes=30))
texto = ruta.read_text(encoding="utf-8")
caso("el acta final tiene resumen, decisiones, tareas y transcripción",
     all(s in texto for s in ("## Resumen", "## Decisiones", "- [ ] Luis prepara",
                              "## Transcripción", "[10:05] Luis preparará")), True)
caso("dice que el audio no se guardó", "el audio no se guardó" in texto, True)
caso("y la parcial desaparece", acta.ruta.with_suffix(".parcial.md").exists(), False)
caso("lo que dirá al acabar", a.frase_final(ruta, "Resumen.", tareas).endswith("¿Las apunto?"),
     True)

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
