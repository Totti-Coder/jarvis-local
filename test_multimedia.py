"""Poner música y vídeos: qué se pide, dónde, qué se abre y qué se dice.

Nada de red, ni ventanas, ni sonido: buscar, abrir y mirar la ventana de
Spotify se sustituyen por dobles. Lo que se comprueba es la lógica, y
sobre todo que lo único que se abre son las formas de URL permitidas.

Corre en el CI.

Uso:  python test_multimedia.py
"""

import json
import random
import sys

sys.stdout.reconfigure(encoding="utf-8")

import multimedia as m
import ordenes

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


print("¿Pide que suene algo?")
for frase, esperado in [
    ("Ponme una canción", True),
    ("Pon música", True),
    ("Pon Spotify", True),
    ("Abre YouTube y ponme un vídeo", True),
    ("Abre Spotify y ponme una canción", True),
    ("Ponme un vídeo de gatos en YouTube", True),
    ("Reproduce Despechá", True),
    ("Quiero escuchar música", True),
    ("¿Qué canción es esta?", False),
    ("Ayer vi un vídeo buenísimo", False),
    ("Abre Spotify", False),                 # abrir, sin más: abrir_programa
    ("Pon el cronómetro", False),
    ("Ponme un pomodoro", False),
    ("Recuérdame comprar música mañana", False),
]:
    caso(f"{frase!r}", m.pide_reproducir(frase), esperado)

print("\n¿Hay verbo de poner? (sin él, el modelo no decide poner nada)")
caso("'ponme Bohemian Rhapsody'", m.tiene_verbo_poner("Ponme Bohemian Rhapsody"), True)
caso("'¿qué canción es esta?'", m.tiene_verbo_poner("¿Qué canción es esta?"), False)
caso("'me encanta esta canción'", m.tiene_verbo_poner("Me encanta esta canción"), False)

print("\n¿Dónde? Manda la frase, no el modelo")
caso("un vídeo es YouTube", m.plataforma("ponme un vídeo", True), "youtube")
caso("nombra YouTube", m.plataforma("pon una canción en YouTube", True), "youtube")
caso("canción sin decir dónde: YouTube, que suena sola",
     m.plataforma("ponme una canción", True), "youtube")
caso("nombra Spotify y lo tiene", m.plataforma("abre spotify y pon algo", True), "spotify")
caso("nombra Spotify sin tenerlo: YouTube", m.plataforma("pon spotify", False), "youtube")

print("\n¿Qué? Sin el envoltorio")
for frase, esperado in [
    ("Ponme una canción", ""),
    ("abre YouTube y ponme un vídeo", ""),
    ("pon música en Spotify", ""),
    ("ponme algo", ""),
    ("pon lo que quieras", ""),
    ("Ponme Bohemian Rhapsody", "bohemian rhapsody"),
    ("ponme una canción de Queen", "queen"),
    ("pon un vídeo de gatos en youtube", "gatos"),
    ("quiero escuchar algo de Estopa", "estopa"),
    ("reproduce Despechá en Spotify", "despecha"),
]:
    caso(f"{frase!r}", m.que_poner(frase), esperado)

print("\nCuando no dice qué, elige Jarvis")
azar = random.Random(1)
elegidas = {m.elegir("cancion", (), azar) for _ in range(30)}
caso("no siempre la misma", len(elegidas) > 5, True)
caso("todas de la lista", elegidas <= set(m.CANCIONES), True)
caso("gustos sacados de lo que contó",
     m.gustos(["Le gusta el rock", "Su novia se llama Ana", "le gusta la música de Estopa"]),
     ["rock", "estopa"])
suyos = {m.elegir("cancion", ["le gusta Estopa"], random.Random(i)) for i in range(20)}
caso("a veces tira de sus gustos", "estopa" in suyos, True)
caso("un vídeo sin tema es de la lista de vídeos",
     m.elegir("youtube_video", (), random.Random(3)) in m.VIDEOS, True)

print("\nBuscar: solo identificadores con su formato")
caso("YouTube por el buscador",
     m.buscar_youtube("x", traer=lambda u: "",
                      videos=lambda q: [("https://www.youtube.com/watch?v=fJ9rUzIMcZQ", "Queen")]),
     ("fJ9rUzIMcZQ", "Queen"))
caso("un resultado que no es de YouTube no vale; plan B: la página de resultados",
     m.buscar_youtube("x", videos=lambda q: [("https://malo.com/watch?v=fJ9rUzIMcZQ&x", "")],
                      traer=lambda u: '"videoId":"abcdefghijk","title":{"runs":[{"text":"Vale"'),
     ("abcdefghijk", "Vale"))
caso("sin nada, None",
     m.buscar_youtube("x", videos=lambda q: [], traer=lambda u: ""), (None, None))

abiertas = []
caso("YouTube: solo se abre la URL montada aquí",
     (m.poner_youtube("x", abrir=abiertas.append,
                      buscar=lambda q: ("fJ9rUzIMcZQ", "Queen")), abiertas),
     ("Queen", ["https://www.youtube.com/watch?v=fJ9rUzIMcZQ"]))


def oembed(titulos):
    return lambda url: json.dumps({"title": next(t for i, t in titulos.items() if i in url)})


A, B = "6l8GvAyoUZwWDgF1e4822w", "7tFiyTwD0nx5a1eklYtX2J"
caso("Spotify: gana la pista que más se parece a lo pedido",
     m.buscar_spotify("bohemian rhapsody queen",
                      textos=lambda q: [(f"https://open.spotify.com/track/{B}", ""),
                                        (f"https://open.spotify.com/intl-es/track/{A}", "")],
                      traer=oembed({A: "Bohemian Rhapsody", B: "Another One Bites the Dust"})),
     (A, "Bohemian Rhapsody"))
caso("ninguna se parece: no se elige otra",
     m.buscar_spotify("despecha",
                      textos=lambda q: [(f"https://open.spotify.com/track/{B}", "")],
                      traer=oembed({B: "Another One Bites the Dust"})),
     (None, None))


print("\nSpotify: lo que de verdad se puede hacer desde fuera")


class Sistema:
    """Spotify de mentira: ventana, aperturas, tecla de play y reloj."""

    def __init__(self, abierto, sonando=None, responde=True):
        self.titulo = (sonando or "Spotify Free") if abierto else None
        self.lo_suyo = "Estopa - Como Camarón"
        self.responde = responde
        self.abierto, self.teclas = [], []
        self.t = 0.0

    def abrir(self, uri):
        self.abierto.append(uri)
        if uri == "spotify:" and self.responde:
            self.titulo = "Spotify Free"

    def tecla(self, que):
        self.teclas.append(que)
        if self.titulo == "Spotify Free":
            self.titulo = self.lo_suyo

    def ventana(self):
        return self.titulo

    def dormir(self, s):
        self.t += s

    def reloj(self):
        return self.t

    def spotify(self):
        return m.Spotify(abrir=self.abrir, ventana=self.ventana, tecla=self.tecla,
                         buscar=lambda q: (None, None),
                         dormir=self.dormir, reloj=self.reloj)


s = Sistema(abierto=True)
caso("en pausa: le da al play y dice lo que suena",
     (s.spotify().sonar(), s.teclas), ("Estopa - Como Camarón", ["pausa"]))
s = Sistema(abierto=True, sonando="Queen - Bohemian Rhapsody")
caso("si ya suena no toca nada (la tecla lo pararía)",
     (s.spotify().sonar(), s.teclas), ("Queen - Bohemian Rhapsody", []))
s = Sistema(abierto=False)
caso("cerrado: lo abre primero y luego el play",
     (s.spotify().sonar(), s.abierto, s.teclas),
     ("Estopa - Como Camarón", ["spotify:"], ["pausa"]))
s = Sistema(abierto=False, responde=False)
caso("si no arranca, None y sin teclas a ciegas",
     (s.spotify().sonar(), s.teclas), (None, []))

s = Sistema(abierto=True)
caso("canción concreta: abre su página, sin play",
     (s.spotify().ensenar("bohemian", buscar=lambda q: (A, "Bohemian Rhapsody")),
      s.abierto, s.teclas),
     ("Bohemian Rhapsody", [f"spotify:track:{A}"], []))
s = Sistema(abierto=True)
caso("sin pista: la búsqueda, con el texto escapado",
     (s.spotify().ensenar("como camaron", buscar=lambda q: (None, None)), s.abierto),
     (None, ["spotify:search:como%20camaron"]))
s = Sistema(abierto=True)
caso("un id con forma rara no se abre",
     (s.spotify().ensenar("x", buscar=lambda q: ("../../etc", "x")), s.abierto),
     (None, ["spotify:search:x"]))

caso("título limpio para decirlo en voz alta",
     m.limpiar_titulo("Gatos 😂 - Risa #233 (Official Video)"), "Gatos - Risa")

print("\nLo que se dice")
caso("vídeo pedido",
     m.reproducir("", "", "pon un vídeo de gatos", en_youtube=lambda q: f"vídeo de {q}"),
     "En YouTube: vídeo de gatos.")
caso("canción concreta: YouTube, aunque el modelo dijera Spotify",
     m.reproducir("bohemian rhapsody", "spotify", "ponme bohemian rhapsody",
                  hay_spotify=True, en_youtube=lambda q: "Queen - Bohemian Rhapsody"),
     "En YouTube: Queen - Bohemian Rhapsody.")
s = Sistema(abierto=True)
caso("'pon Spotify': suena lo suyo",
     m.reproducir("", "", "pon Spotify", hay_spotify=True, spotify=s.spotify()),
     "Suena Estopa - Como Camarón, en Spotify.")
s = Sistema(abierto=True)
caso("canción concreta en Spotify: se dice la verdad",
     m.reproducir("", "", "ponme Despechá en Spotify", hay_spotify=True,
                  spotify=s.spotify()).startswith(
         "Te he abierto despecha en Spotify. Ahí no puedo darle al play"), True)
s = Sistema(abierto=False, responde=False)
caso("Spotify no arranca: suena en YouTube",
     m.reproducir("", "", "pon música en Spotify", hay_spotify=True, spotify=s.spotify(),
                  azar=random.Random(2), en_youtube=lambda q: "algo"),
     "Spotify no me responde. Te pongo en YouTube algo.")
caso("eligió él: lo dice",
     m.reproducir("", "", "ponme una canción", azar=random.Random(2),
                  en_youtube=lambda q: "Estopa - Como Camarón"),
     "Te pongo esto en YouTube: Estopa - Como Camarón.")
caso("no lo encuentra",
     m.reproducir("zzz", "", "ponme zzz", en_youtube=lambda q: None),
     "No he encontrado zzz en YouTube.")

print("\nPausa, siguiente, anterior (sin el modelo)")
for frase, esperado in [
    ("Pausa la música", "pausa"), ("Para la música", "pausa"),
    ("Reanuda la canción", "pausa"), ("Siguiente canción", "siguiente"),
    ("Pasa de canción", "siguiente"), ("Otra canción", "siguiente"),
    ("Ponme la anterior", "anterior"), ("La canción de antes", "anterior"),
    ("Para", None), ("Para el cronómetro", None),
    ("¿Cuál es la siguiente tarea?", None),
]:
    caso(f"{frase!r}", m.control(frase), esperado)
caso("ordenes.detectar lo coge antes del modelo",
     ordenes.detectar("pausa la música"), ("multimedia", "pausa"))

enviado = []
ventana_sonando = lambda: (77, "Queen - Bohemian Rhapsody")
ventana_pausa = lambda: (77, "Spotify Free")
sin_spotify = lambda: (None, None)
for nombre, ventana, accion, esperado in [
    ("suena Spotify: la pausa va a SU ventana", ventana_sonando, "pausa", ("ventana", 77, 14)),
    ("suena Spotify: siguiente, también", ventana_sonando, "siguiente", ("ventana", 77, 11)),
    ("Spotify en pausa: tecla global (puede ser el navegador)", ventana_pausa, "pausa", ("global", 0xB3)),
    ("sin Spotify: tecla global", sin_spotify, "anterior", ("global", 0xB1)),
]:
    enviado.clear()
    m.pulsar(accion, ventana=ventana,
             a_ventana=lambda h, o: enviado.append(("ventana", h, o)),
             tecla_global=lambda c: enviado.append(("global", c)))
    caso(nombre, enviado, [esperado])
caso("título largo: hasta el primer separador",
     m.limpiar_titulo("Canción 5 Gatitos | Canciones infantiles | Gatos bebés"),
     "Canción 5 Gatitos")
caso("y el cronómetro sigue siendo suyo",
     ordenes.detectar("para el cronómetro"), ("cronometro", "pausar"))

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
