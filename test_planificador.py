"""Varias órdenes en una frase: cómo se trocea y qué plan sale.

El router y las órdenes fijas se sustituyen por dobles: aquí se prueba el
troceo y las reglas del plan, no lo que entiende el modelo (eso lo mide
eval_router.py). Corre en el CI.

Uso:  python test_planificador.py
"""

import sys

sys.stdout.reconfigure(encoding="utf-8")

import planificador as p
import politica

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


print("Trocear: solo por donde empieza otra orden")
for frase, esperado in [
    ("Abre Spotify y sube el volumen", ["Abre Spotify", "sube el volumen"]),
    ("Abre el navegador, luego apunta llamar al banco y después dime qué tiempo hace",
     ["Abre el navegador", "apunta llamar al banco", "dime qué tiempo hace"]),
    ("Abre Chrome. Luego pon música", ["Abre Chrome", "pon música"]),
    # lo que no empieza por verbo es parte de lo anterior
    ("Recuérdame comprar pan y leche", ["Recuérdame comprar pan y leche"]),
    ("Apunta comprar pan, leche y huevos", ["Apunta comprar pan, leche y huevos"]),
    ("Vale, abre la calculadora", ["Vale, abre la calculadora"]),
    ("Sí, abre la calculadora", ["Sí, abre la calculadora"]),
    # el correo va siempre entero
    ("Mándale un correo a Ana y dile que llego tarde",
     ["Mándale un correo a Ana y dile que llego tarde"]),
    ("Escríbele un email a Luis y pon que mañana no voy",
     ["Escríbele un email a Luis y pon que mañana no voy"]),
    # "abre YouTube y ponme un vídeo" es UNA orden
    ("Abre YouTube y ponme un vídeo de gatos", ["Abre YouTube y ponme un vídeo de gatos"]),
    ("Abre Google Chrome, ponme YouTube y ponme un vídeo",
     ["Abre Google Chrome", "ponme un vídeo en youtube"]),
    ("¿Qué tal estás?", ["¿Qué tal estás?"]),
    # pedir dos cosas: la segunda hereda el verbo de pedir
    ("dime el tiempo y mis tareas", ["dime el tiempo", "dime mis tareas"]),
    ("Dame la hora y el tiempo", ["Dame la hora", "Dame el tiempo"]),
]:
    caso(f"{frase!r}", p.trocear(frase), esperado)


# ---- dobles ----
RUTAS = {
    "abre spotify": ("abrir_programa", {"programa": "spotify"}),
    "abre el navegador": ("abrir_programa", {"programa": "navegador"}),
    "sube el volumen": ("control_sistema", {"accion": "subir volumen"}),
    "apaga el ordenador": ("control_sistema", {"accion": "apagar"}),
    "apunta llamar al banco": ("anadir_tarea", {"texto": "llamar al banco"}),
    "busca el precio del bitcoin": ("buscar_en_web", {"consulta": "bitcoin"}),
    "dime un chiste": (None, None),
    "cuentame algo": (None, None),
    "haz magia": ("magia", {}),
}


def enrutar(t):
    return RUTAS.get(p._normal(t), (None, None))


def detectar(t):
    return ("multimedia", "pausa") if p._normal(t) == "pausa la musica" else None


def plan(frase):
    return p.construir(frase, enrutar, detectar, politica.POLITICA.nivel)


print("\nEl plan")
pl = plan("Abre Spotify y sube el volumen")
caso("dos pasos, en orden", [(x.tipo, x.nombre) for x in pl.pasos],
     [("herramienta", "abrir_programa"), ("herramienta", "control_sistema")])
caso("nada irreversible: no hace falta preguntar", pl.irreversible, False)

pl = plan("Abre el navegador y apaga el ordenador")
caso("con apagar dentro, el plan entero se pregunta", pl.irreversible, True)

pl = plan("Pausa la música y abre el navegador")
caso("las órdenes fijas entran como pasos", [(x.tipo, x.nombre) for x in pl.pasos],
     [("orden", "multimedia"), ("herramienta", "abrir_programa")])

pl = plan("Busca el precio del bitcoin y abre Spotify")
caso("lo que conversa va al final", [x.trozo for x in pl.pasos],
     ["abre Spotify", "Busca el precio del bitcoin"])
caso("y no cuenta como paso del panel", [x.nombre for x in pl.ejecutables], ["abrir_programa"])
caso("pero se atiende después", pl.conversar.trozo, "Busca el precio del bitcoin")

pl = plan("Dime un chiste y cuéntame algo")
caso("dos cosas que conversan: no se encadenan",
     "de una en una" in pl.motivo, True)

pl = plan("Abre Spotify y haz magia")
caso("lo que no está en el catálogo tumba el plan entero",
     "no sé hacer" in pl.motivo, True)

pl = plan("Abre Spotify, abre el navegador, sube el volumen, abre Spotify, "
          "abre el navegador y sube el volumen")
caso("más de cinco pasos: se piden por partes", "de 5 en 5" in pl.motivo, True)

caso("una sola orden: no hay plan, va por el camino de siempre",
     plan("Abre Spotify"), None)
caso("un correo nunca es un plan",
     plan("Mándale un correo a Ana y dile que llego tarde"), None)

atascos = p.construir("Abre Spotify y sube el volumen", lambda t: ("__atasco__", None),
                      detectar, politica.POLITICA.nivel)
caso("si el modelo se atasca, se dice, no se cuelga", "tardado" in atascos.motivo, True)

caso("se dice en voz alta antes de preguntar",
     p.describir(plan("Abre el navegador y apaga el ordenador")),
     "abre el navegador; apaga el ordenador")

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
