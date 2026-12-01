"""Poner música y vídeos: "ponme Bohemian Rhapsody", "abre YouTube y ponme un vídeo".

QUÉ HACE

  - Una canción o un vídeo concretos: se busca y se abre en YouTube YA
    REPRODUCIÉNDOSE, no la página de resultados.
  - "Pon Spotify", "pon música en Spotify": arranca Spotify si hace falta y
    le da al play a lo tuyo. Se confirma leyendo qué suena.
  - Una canción concreta "en Spotify": se abre en Spotify y se dice la
    verdad, que el play lo das tú (ver abajo por qué).
  - Si no se dice qué ("ponme una canción", "ponme un vídeo"), elige Jarvis:
    algo de lo que sabe que te gusta, o una al azar de una lista.
  - Pausa, siguiente y anterior con las teclas multimedia, que obedecen
    tanto Spotify como el YouTube del navegador.

SIN CLAVES DE API, COMO TODO LO DEMÁS

  - el vídeo de YouTube sale del buscador (ddgs, ya dependencia) o, si
    falla, de la página de resultados de YouTube;
  - para saber qué suena en Spotify basta con el título de su ventana:
    "Queen - Bohemian Rhapsody" cuando suena, "Spotify Free" en pausa.

POR QUÉ SPOTIFY NO PONE UNA CANCIÓN CONCRETA

Medido en este PC, con cuenta gratuita: abrir spotify:track:ID solo
NAVEGA a la canción; lo que sonaba sigue sonando, o sigue en pausa. Una
primera prueba pareció funcionar y era la cola de Queen avanzando sola.
Elegir qué suena desde fuera solo se puede con la API web de Spotify, que
pide registrar una aplicación y cuenta Premium. Simular clics en su
ventana sería la "agencia excesiva" que el proyecto evita a propósito.
Así que lo concreto suena en YouTube, y en Spotify se dice tal cual.

SEGURIDAD: SOLO DOS FORMAS DE URL, CONSTRUIDAS AQUÍ

Lo que se abre nunca es una URL que venga de fuera. Del buscador solo se
saca el IDENTIFICADOR, se valida con su formato exacto (11 caracteres en
YouTube, 22 en Spotify) y la dirección la monta este módulo:

    https://www.youtube.com/watch?v=<id>
    spotify:track:<id>          (o spotify:search:<texto escapado>)

Así un resultado de búsqueda manipulado no puede hacer abrir otra cosa.
Se abre con os.startfile, sin pasar por cmd: nada que interpretar.

Lo que depende del sistema (abrir, mirar ventanas, la red) entra por
funciones sustituibles: los tests no abren nada ni salen a internet.
"""

import json
import os
import random
import re
import time
import unicodedata
import urllib.parse
import urllib.request

ID_YOUTUBE = re.compile(r"^[A-Za-z0-9_-]{11}$")
ID_SPOTIFY = re.compile(r"^[A-Za-z0-9]{22}$")

ESPERA_RED_S = 8
ESPERA_SPOTIFY_S = 20        # lo que puede tardar en arrancar en frío
ESPERA_PISTA_S = 6           # lo que se espera a ver la canción en la ventana

# Para cuando no se dice qué. Variado a propósito: con temperatura 0 el
# modelo elegiría SIEMPRE la misma, y "ponme una canción" tres veces
# seguidas sonaría igual tres veces.
CANCIONES = [
    "Queen Bohemian Rhapsody", "Estopa Como Camarón", "Rosalía Despechá",
    "Fleetwood Mac Dreams", "Hombres G Devuélveme a mi chica",
    "Coldplay Viva la Vida", "Vetusta Morla Copenhague", "Daft Punk Get Lucky",
    "Love of Lesbian Club de fans de John Boy", "The Beatles Here Comes the Sun",
    "Manu Chao Me gustas tú", "Arctic Monkeys Do I Wanna Know",
    "La Oreja de Van Gogh Rosas", "Bob Marley Three Little Birds",
    "Extremoduro So Payaso", "Michael Jackson Billie Jean",
]
VIDEOS = [
    "documental corto naturaleza", "mejores momentos gatos graciosos",
    "vídeo relajante lluvia", "curiosidades de ciencia en español",
    "concierto en directo", "timelapse ciudades del mundo",
]

# Lo que se dice en vez de un título: "ponme UNA CANCIÓN" no es una
# canción que se llame así
_GENERICO = {
    "", "una cancion", "cancion", "algo", "algo de musica", "musica",
    "un poco de musica", "un tema", "tema", "lo que quieras", "cualquiera",
    "una cualquiera", "cualquier cosa", "lo que sea", "un video", "video",
    "algun video", "un video cualquiera", "videos", "canciones", "temazo",
    "un temazo", "algo que me guste", "algo bueno", "musica buena",
    "lo que te apetezca", "la que quieras", "el que quieras",
}


def _normal(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


# ---------------------------------------------------------------
# QUÉ PIDE Y DÓNDE
# ---------------------------------------------------------------

_VERBO_PONER = (r"\b(?:pon|ponme|ponnos|pone|poner|reproduce|reproduceme|"
                r"reproducir|quiero (?:escuchar|oir|ver)|me apetece (?:escuchar|oir|ver)|"
                r"escuchar|busca(?:me)?|toca|tocame|dale a)\b")
_COSA = r"\b(?:cancion|canciones|musica|tema|temazo|video|videos|disco|album|playlist)\b"


def pide_reproducir(frase):
    """¿Pide poner algo, o solo lo menciona?

    "Ponme una canción de Queen" o "abre YouTube y ponme un vídeo" sí;
    "¿qué canción es esta?" o "ayer vi un vídeo" no. Hace falta el verbo
    de poner Y algo que se pone, o nombrar la plataforma con el verbo.
    """
    t = _normal(frase)
    if re.match(r"^(?:que|cual|como|quien|cuando|por que)\b", t):
        return False
    if not re.search(_VERBO_PONER, t):
        return False
    # "Reproduce" no tiene otro sentido: "reproduce Despechá" basta
    if re.search(r"\breproduce(?:me)?\b", t):
        return True
    return bool(re.search(_COSA, t) or re.search(r"\b(?:youtube|spotify)\b", t))


def tiene_verbo_poner(frase):
    """¿Hay algún verbo de poner o escuchar? Sin él, el modelo no puede
    decidir poner música: "¿qué canción es esta?" iba a reproducir."""
    t = _normal(frase)
    return (bool(re.search(_VERBO_PONER, t))
            and not re.match(r"^(?:que|cual|como|quien|cuando|por que)\b", t))


def plataforma(frase, hay_spotify=None):
    """"youtube" o "spotify". Manda lo que dice la frase, no el modelo.

    Spotify solo si lo nombra y está instalado: es donde Jarvis no puede
    elegir la canción (ver arriba), así que no se va ahí por defecto.
    """
    t = _normal(frase)
    if "youtube" in t or re.search(r"\bvideos?\b", t):
        return "youtube"
    if "spotify" in t:
        if hay_spotify is None:
            hay_spotify = spotify_instalado()
        return "spotify" if hay_spotify else "youtube"
    return "youtube"


def que_poner(pedido, frase=""):
    """Lo que hay que buscar, sin el envoltorio: "una canción de Queen" ->
    "Queen". Cadena vacía si no dice nada concreto."""
    t = _normal(pedido or "")
    # Se quitan el verbo y la plataforma que el modelo a veces copia dentro
    t = re.sub(r"^(?:jarvis |oye |vale |por favor )*", "", t)
    t = re.sub(_VERBO_PONER, " ", t)
    t = re.sub(r"\b(?:abre|abreme|en|de|del)? ?(?:youtube|spotify)\b", " ", t)
    t = " ".join(t.split())
    # "abre YouTube Y ponme..." deja el "y" suelto al quitar lo demás
    t = re.sub(r"^(?:y|e)\s+|\s+(?:y|e|por favor|jarvis)$", "", t).strip()
    if t in _GENERICO:
        return ""
    # "una canción de Queen" -> "Queen"; "un vídeo de gatos" -> "gatos"
    m = re.match(r"^(?:una?|algo|alguna?|el|la|los|las)?\s*(?:cancion|canciones|"
                 r"musica|tema|temazo|video|videos|disco|album|playlist|algo)"
                 r"(?:es)?\s+(?:de|del|sobre|con)\s+(.+)$", t)
    if m:
        t = m.group(1)
    return "" if t in _GENERICO else t


def gustos(datos):
    """Lo que se sabe que le gusta, de las frases guardadas: "le gusta el
    rock" -> "rock". Para elegir algo suyo cuando no dice qué."""
    salida = []
    for d in datos or []:
        m = re.search(r"\b(?:le gusta(?:n)?|me gusta(?:n)?|escucha|su grupo favorito es|"
                      r"su musica favorita es|es fan de)\s+(?:mucho\s+)?(?:el |la |los |las )?"
                      r"(?:musica de |musica )?(.{2,40})$", _normal(d))
        if m:
            salida.append(m.group(1).strip())
    return salida


def elegir(tipo, datos=(), azar=random):
    """Lo que elige Jarvis cuando no se dice qué. Un gusto suyo la mitad de
    las veces, si lo hay; si no, uno de la lista."""
    if tipo == "youtube_video":
        return azar.choice(VIDEOS)
    suyos = gustos(datos)
    if suyos and azar.random() < 0.5:
        return azar.choice(suyos)
    return azar.choice(CANCIONES)


# ---------------------------------------------------------------
# BUSCAR (sustituibles en los tests)
# ---------------------------------------------------------------

def _traer(url):
    pet = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Accept-Language": "es-ES,es;q=0.9"})
    with urllib.request.urlopen(pet, timeout=ESPERA_RED_S) as r:
        return r.read(2_000_000).decode("utf-8", "ignore")


def _videos_ddgs(consulta):
    from ddgs import DDGS
    return [(r.get("content") or "", r.get("title") or "")
            for r in DDGS().videos(consulta, region="es-es", max_results=6) or []]


def _textos_ddgs(consulta):
    from ddgs import DDGS
    return [(r.get("href") or "", r.get("title") or "")
            for r in DDGS().text(consulta, max_results=10) or []]


def _id_de_youtube(url):
    m = re.search(r"(?:youtube\.com/watch\?(?:.*&)?v=|youtu\.be/)([A-Za-z0-9_-]{11})", url or "")
    return m.group(1) if m else None


def _log(texto):
    """print que no revienta: un título con emoji en una consola cp1252
    lanzaba UnicodeEncodeError y se llevaba por delante la herramienta."""
    try:
        print(texto)
    except UnicodeEncodeError:
        print(texto.encode("ascii", "replace").decode())


_RELLENO_TITULO = re.compile(
    r"\s*[\(\[][^\)\]]*(?:video|vídeo|videoclip|official|oficial|lyric|letra|"
    r"audio|4k|hd|remaster)[^\)\]]*[\)\]]", re.I)


def limpiar_titulo(titulo):
    """El título como se puede decir en voz alta: sin emojis, sin
    "(Official Video)" ni "#233". Piper los leería o se los comería."""
    t = "".join(c for c in (titulo or "")
                if ord(c) <= 0xFFFF and unicodedata.category(c) not in ("So", "Cs", "Co"))
    t = _RELLENO_TITULO.sub("", t)
    t = re.sub(r"\s#\w+", "", t)
    # "Canción 5 Gatitos | Canciones infantiles | Gatos bebés": dicho en voz
    # alta, a partir del primer separador ya es relleno para el buscador
    t = re.split(r"\s[|｜]\s", t)[0]
    return " ".join(t.split()).strip(" -|·—–")


def buscar_youtube(consulta, videos=None, traer=None):
    """(id, título) del primer vídeo, o (None, None).

    Primero la página de resultados de YouTube: medido, 0,7 s y siempre
    contesta. El buscador (ddgs) queda de plan B: devolvía "No results"
    a ratos, y es la parte que más cambia sin avisar.
    """
    videos = videos or _videos_ddgs
    traer = traer or _traer
    try:
        html = traer("https://www.youtube.com/results?" +
                     urllib.parse.urlencode({"search_query": consulta}))
        m = re.search(r'"videoId":"([A-Za-z0-9_-]{11})"', html)
        if m:
            t = re.search(r'"title":\{"runs":\[\{"text":"([^"]{1,150})"', html)
            return m.group(1), limpiar_titulo(t.group(1) if t else consulta)
    except Exception as e:
        _log(f"[multimedia] resultados de YouTube: {e}")
    try:
        for url, titulo in videos(consulta):
            vid = _id_de_youtube(url)
            if vid and ID_YOUTUBE.match(vid):
                return vid, limpiar_titulo(titulo)
    except Exception as e:
        _log(f"[multimedia] buscador de vídeos: {e}")
    return None, None


def titulo_spotify(id_, traer=None):
    """El título de una pista por el oEmbed público de Spotify, o None."""
    traer = traer or _traer
    try:
        d = json.loads(traer("https://open.spotify.com/oembed?url=" +
                             urllib.parse.quote(f"https://open.spotify.com/track/{id_}")))
        return d.get("title")
    except Exception:
        return None


def _parecido(a, b):
    pa = {p for p in _normal(a).split() if len(p) > 2}
    pb = {p for p in _normal(b).split() if len(p) > 2}
    return len(pa & pb) / max(1, len(pa))


def buscar_spotify(consulta, textos=None, traer=None):
    """(id, título) de la pista que más se parece, o (None, None).

    El buscador devuelve pistas mezcladas (versiones, otras canciones del
    mismo disco). Se mira el título real de cada una y gana la que más
    palabras comparte con lo pedido; con ninguna en común, no se pone nada:
    poner otra canción no es poner la que pediste.
    """
    textos = textos or _textos_ddgs
    ids = []
    for c in (f"open.spotify.com track {consulta}", f"spotify track {consulta}"):
        try:
            for url, _ in textos(c):
                m = re.search(r"open\.spotify\.com/(?:intl-[a-z]+/)?track/([A-Za-z0-9]{22})", url)
                if m and m.group(1) not in ids:
                    ids.append(m.group(1))
        except Exception as e:
            _log(f"[multimedia] buscador ({c!r}): {e}")
        if ids:
            break
    mejor, nota = (None, None), 0.0
    for id_ in ids[:5]:
        titulo = titulo_spotify(id_, traer)
        if not titulo:
            continue
        n = _parecido(consulta, titulo)
        if n > nota:
            mejor, nota = (id_, titulo), n
    return mejor


# ---------------------------------------------------------------
# PONERLO (sustituibles en los tests)
# ---------------------------------------------------------------

def _abrir(uri):
    os.startfile(uri)       # sin cmd: nada que interpretar en la URL


def ventana_spotify():
    """(identificador de ventana, título) de Spotify, o (None, None).

    El título es "Artista - Canción" mientras suena y "Spotify Free" o
    "Spotify Premium" en pausa. Se recorren las ventanas visibles y se
    mira de qué ejecutable es cada una: el título solo no basta, una
    pestaña del navegador también puede llamarse "Spotify".
    """
    try:
        import ctypes
        from ctypes import wintypes
    except Exception:
        return None, None
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    encontrada = [None, None]

    def de_spotify(hwnd):
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k32.OpenProcess(0x1000, False, pid.value)   # QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            buf = ctypes.create_unicode_buffer(520)
            n = wintypes.DWORD(520)
            if not k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
                return False
            return buf.value.lower().endswith("\\spotify.exe")
        finally:
            k32.CloseHandle(h)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def mirar(hwnd, _):
        if not u32.IsWindowVisible(hwnd):
            return True
        largo = u32.GetWindowTextLengthW(hwnd)
        if not largo:
            return True
        if de_spotify(hwnd):
            buf = ctypes.create_unicode_buffer(largo + 1)
            u32.GetWindowTextW(hwnd, buf, largo + 1)
            encontrada[0], encontrada[1] = hwnd, buf.value
            return False
        return True

    try:
        u32.EnumWindows(mirar, 0)
    except Exception:
        return None, None
    return encontrada[0], encontrada[1]


def titulo_ventana_spotify():
    return ventana_spotify()[1]


def play_pausa_spotify(_=None):
    """Play/pausa A SPOTIFY, no a quien tenga las teclas multimedia.

    La tecla multimedia la recibe la última sesión de audio: con un vídeo
    de YouTube recién abierto, "pon Spotify" pausaba el vídeo y Spotify
    seguía callado. Mandando la orden a su ventana (WM_APPCOMMAND, la
    misma que generan esas teclas) no hay a quién más le llegue.
    """
    hwnd, _titulo = ventana_spotify()
    if not hwnd:
        return False
    try:
        _appcommand(hwnd, APPCOMMAND["pausa"])
        return True
    except Exception as e:
        _log(f"[multimedia] play a Spotify: {e}")
        return False


def spotify_instalado():
    """¿Hay aplicación de Spotify? Se mira el protocolo spotify: registrado,
    que lo dejan tanto el instalador como la versión de la Tienda."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, "spotify"):
            return True
    except Exception:
        return False


def _sin_pausa(s):
    return bool(s) and not re.match(r"(?i)^spotify( free| premium)?$", s)


def poner_youtube(consulta, abrir=None, buscar=None):
    abrir = abrir or _abrir
    vid, titulo = (buscar or buscar_youtube)(consulta)
    if not vid:
        return None
    abrir(f"https://www.youtube.com/watch?v={vid}")
    _log(f"[multimedia] youtube {vid}: {titulo}")
    return titulo or consulta


class Spotify:
    """La aplicación de escritorio, con lo que de verdad se puede hacer
    desde fuera: abrirla, abrir una página suya y darle al play."""

    def __init__(self, abrir=None, ventana=None, tecla=None, buscar=None,
                 dormir=time.sleep, reloj=time.monotonic):
        self.buscar = buscar or buscar_spotify
        self.abrir = abrir or _abrir
        self.ventana = ventana or titulo_ventana_spotify
        self.tecla = tecla or play_pausa_spotify
        self.dormir, self.reloj = dormir, reloj

    def _arrancada(self):
        """Abre Spotify si no está, y espera a su ventana. False si no sale."""
        if self.ventana() is not None:
            return True
        self.abrir("spotify:")
        fin = self.reloj() + ESPERA_SPOTIFY_S
        while self.ventana() is None and self.reloj() < fin:
            self.dormir(0.5)
        if self.ventana() is None:
            return False
        self.dormir(2.5)          # la ventana sale antes de que atienda teclas
        return True

    def sonar(self):
        """Que suene lo suyo. Devuelve lo que suena, o None si no se ve sonar.

        Se confirma mirando su ventana: "Suena X" no es una promesa, es lo
        que pone en ella.
        """
        if not self._arrancada():
            return None
        actual = self.ventana()
        if _sin_pausa(actual):
            return actual                     # ya sonaba
        self.tecla("pausa")                   # la tecla de play/pausa
        fin = self.reloj() + ESPERA_PISTA_S
        while self.reloj() < fin:
            actual = self.ventana()
            if _sin_pausa(actual):
                return actual
            self.dormir(0.4)
        return None

    def ensenar(self, consulta, buscar=None):
        """Abre la canción en Spotify (sin poder darle al play). Devuelve su
        título si se encontró la pista, o None si se abrió la búsqueda."""
        if not self._arrancada():
            return None
        id_, titulo = (buscar or self.buscar)(consulta)
        if id_ and ID_SPOTIFY.match(id_):
            self.abrir(f"spotify:track:{id_}")
            return titulo
        self.abrir("spotify:search:" + urllib.parse.quote(consulta))
        return None


def reproducir(pedido="", donde="", frase="", datos=(), azar=random,
               hay_spotify=None, en_youtube=None, spotify=None):
    """Lo pone y devuelve la frase que dirá Jarvis.

    `donde` (lo que propuso el modelo) se ignora a propósito: rellenaba
    "spotify" sin que nadie lo dijera. El sitio sale de la frase.
    """
    frase = frase or pedido
    sitio = plataforma(frase, hay_spotify)
    que = que_poner(pedido, frase) or que_poner(frase)
    en_youtube = en_youtube or poner_youtube

    if sitio == "spotify":
        spotify = spotify or Spotify()
        if not que:
            suena = spotify.sonar()
            if suena:
                return f"Suena {suena}, en Spotify."
            # Spotify no arranca o no hay nada que reanudar: que suene algo
            que = elegir("cancion", datos, azar)
            titulo = en_youtube(que)
            return (f"Spotify no me responde. Te pongo en YouTube {titulo}."
                    if titulo else "Spotify no me responde, y YouTube tampoco.")
        titulo = spotify.ensenar(que)
        return (f"Te he abierto {titulo or que} en Spotify. Ahí no puedo darle "
                f"al play a una canción concreta: dale tú, o pídemela en "
                f"YouTube y suena sola.")

    eligio = not que
    if eligio:
        que = elegir("youtube_video" if re.search(r"\bvideos?\b", _normal(frase))
                     else "cancion", datos, azar)

    titulo = en_youtube(que)
    if not titulo:
        return f"No he encontrado {que} en YouTube."
    return (f"Te pongo esto en YouTube: {titulo}." if eligio
            else f"En YouTube: {titulo}.")


# ---------------------------------------------------------------
# PAUSA, SIGUIENTE, ANTERIOR: frases fijas, sin el modelo
# ---------------------------------------------------------------

TECLAS = {"pausa": 0xB3, "siguiente": 0xB0, "anterior": 0xB1}

_COSA_SUENA = r"(?:la |el |esta |este )?(?:musica|cancion|tema|video|spotify|youtube|reproduccion)"
_PAUSA = re.compile(r"^(?:jarvis |oye |vale |venga )*(?:pausa|pausame|para|parame|"
                    r"deten|detenme|quita|silencia|reanuda|reanudame|continua|"
                    r"sigue con|vuelve a poner|dale al play|pon en pausa|play)\s+"
                    + _COSA_SUENA + r"(?: por favor)?$")
_SIGUIENTE = re.compile(r"^(?:jarvis |oye |vale |venga )*(?:(?:pon |ponme )?(?:la |el )?"
                        r"siguiente(?: cancion| tema| video)?|pasa(?:la)?(?: de)? "
                        r"(?:cancion|tema)|salta(?:la|te)?(?: esta)?(?: cancion| tema)|"
                        r"cambia(?:la)? de (?:cancion|tema)|otra cancion|otro tema|"
                        r"next)(?: por favor)?$")
_ANTERIOR = re.compile(r"^(?:jarvis |oye |vale |venga )*(?:(?:pon |ponme |vuelve a )?"
                       r"(?:la |el )?anterior(?: cancion| tema| video)?|"
                       r"(?:pon |ponme )?(?:la cancion|el tema) (?:de antes|anterior))"
                       r"(?: por favor)?$")


def control(frase):
    """"pausa", "siguiente" o "anterior" si la frase es eso, o None."""
    t = _normal(frase)
    if _SIGUIENTE.match(t):
        return "siguiente"
    if _ANTERIOR.match(t):
        return "anterior"
    if _PAUSA.match(t):
        return "pausa"
    return None


# Las mismas órdenes que las teclas multimedia, para mandarlas a una ventana
APPCOMMAND = {"pausa": 14, "siguiente": 11, "anterior": 12}


def pulsar(accion, ventana=None, a_ventana=None, tecla_global=None):
    """Pausa, siguiente o anterior a lo que está sonando.

    Si suena Spotify, la orden va a SU ventana: la tecla multimedia global
    la recibe la última sesión de audio, que puede ser una pestaña de
    YouTube en pausa, y entonces "pausa la música" reanudaba el vídeo con
    Spotify todavía sonando. Si Spotify no suena, tecla global: la atiende
    el navegador, o Spotify si es lo último que sonó.
    """
    ventana = ventana or ventana_spotify
    a_ventana = a_ventana or _appcommand
    tecla_global = tecla_global or _tecla
    hwnd, titulo = ventana()
    try:
        if hwnd and _sin_pausa(titulo):
            a_ventana(hwnd, APPCOMMAND[accion])
        else:
            tecla_global(TECLAS[accion])
    except Exception as e:
        _log(f"[multimedia] {accion}: {e}")
        return "No he podido."
    return {"pausa": "Hecho.", "siguiente": "Siguiente.", "anterior": "La anterior."}[accion]


def _appcommand(hwnd, orden):
    import ctypes
    ctypes.windll.user32.SendMessageW(hwnd, 0x0319, hwnd, orden << 16)


def _tecla(codigo):
    import ctypes
    ctypes.windll.user32.keybd_event(codigo, 0, 0, 0)
    ctypes.windll.user32.keybd_event(codigo, 0, 2, 0)


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8")
    print(reproducir(" ".join(sys.argv[1:]) or ""))
