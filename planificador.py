"""Varias órdenes en una frase: "abre Chrome, ponme un vídeo y sube el volumen".

EL PROBLEMA

El router elige UNA herramienta por frase. Con tres órdenes seguidas hacía
una (la primera, o la que le pareciera) y las demás se perdían sin avisar.
En el registro real quedó peor: "Abre Google Chrome, ponme YouTube y ponme
un..." tuvo al modelo pensando hasta agotar el límite de 45 segundos.

CÓMO

  1. Se trocea la frase por donde se trocea hablando: ", y luego", " y
     después", " y " o una coma... pero SOLO si lo que viene detrás empieza
     por un verbo de orden. "Recuérdame comprar pan y leche" no se parte:
     "leche" no es una orden.
  2. Cada trozo se entiende por separado, por el mismo camino que si se
     hubiera dicho solo: primero las órdenes fijas, luego el router con
     todas sus guardas. Nada nuevo que pueda equivocarse distinto.
  3. Sale un plan de pasos. Se enseña en el panel mientras se hace, y cada
     paso pasa por la política (riesgo, origen, límites) y queda en el
     registro, como cualquier otra acción.

LÍMITES, A PROPÓSITO

  - Como mucho 5 pasos. Más que eso dicho de un tirón casi seguro es un
    malentendido, y si no, se pide por partes.
  - Si un paso no tiene vuelta atrás (apagar), se pregunta por el plan
    ENTERO antes de empezar, enseñando qué se va a hacer. Preguntar a mitad
    dejaría la mitad hecha.
  - Los pasos que necesitan conversar (buscar en la web, leer el correo,
    una pregunta de charla) no se pueden encadenar con más cosas detrás:
    va uno como mucho, y al final.
  - El correo no se trocea nunca: "mándale un correo a Ana y dile que
    llego tarde" es UN correo, no dos órdenes. Va entero por su camino.
  - Lo que el plan ejecuta sale siempre de tu voz. Nada leído de fuera
    (una web, un correo) puede añadir pasos.

Las dependencias (router, órdenes fijas) entran como funciones: así esto es
stdlib pura y los tests no necesitan el modelo.
"""

import re
import unicodedata
from dataclasses import dataclass, field

MAX_PASOS = 5

# Verbos con los que empieza una orden. Solo detrás de uno de estos se
# corta la frase
VERBOS = (
    "abre", "abreme", "abrir", "cierra", "cierrame", "quita", "quitame",
    "pon", "ponme", "ponle", "reproduce", "apunta", "apuntame", "anota",
    "anade", "recuerdame", "sube", "subeme", "baja", "bajame", "silencia",
    "bloquea", "apaga", "apagame", "reinicia", "suspende", "minimiza",
    "empieza", "inicia", "arranca", "lanza", "ejecuta", "para", "pausa",
    "busca", "buscame", "mira", "dime", "avisame", "borra", "borrame",
    "cancela", "haz", "hazme", "activa", "desactiva", "enciende",
    "cuentame", "lee", "leeme", "que",
)

# Herramientas que no devuelven una respuesta hecha sino que conversan o
# preguntan: no se pueden encadenar con nada detrás
CONVERSAN = {"buscar_en_web", "leer_correos", "recordar_dato", "enviar_correo",
             "leer_documento", None}

# Órdenes fijas que el plan sabe ejecutar sin hablar (devuelven su frase)
ORDENES_EN_PLAN = {"cronometro", "temporizador", "multimedia"}

_SEPARADOR = re.compile(
    r"\s*(?:,\s*(?:y\s+)?(?:luego|despues|después|tambien|también)?\s*"
    r"|\s+y\s+(?:luego\s+|despues\s+|después\s+|tambien\s+|también\s+|ademas\s+|además\s+)?"
    r"|;\s*|\.\s+(?:luego\s+|despues\s+|después\s+)?)", re.I)


def _normal(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


def _empieza_por_verbo(trozo):
    t = _normal(trozo).split()
    # "jarvis, abre..." / "vale, pon..." no cuentan como palabra
    while t and t[0] in ("jarvis", "vale", "oye", "venga", "porfa", "y"):
        t = t[1:]
    return bool(t) and t[0] in VERBOS


def _verbo_de_pedir(trozo):
    """El verbo, tal como se dijo, si el trozo pide información: "dime",
    "dame", "léeme", "cuéntame"."""
    m = re.match(r"(?i)^\s*(?:jarvis,?\s+|vale,?\s+)?(dime|dame|l[eé]eme|cu[eé]ntame)\b",
                 trozo)
    return m.group(1) if m else None


def _es_correo(trozo):
    return bool(re.search(r"\b(?:correo|email|e mail|mail)\b", _normal(trozo))
                and re.search(r"\b(?:manda|mandale|envia|enviale|escribe|escribele|"
                              r"redacta)\b", _normal(trozo)))


def trocear(frase):
    """Los trozos que son órdenes por sí mismos. [frase] si no hay varios."""
    if not frase or _es_correo(frase):
        return [frase]
    crudos = [p.strip(" ,.") for p in _SEPARADOR.split(frase.strip()) if p and p.strip(" ,.")]
    trozos = []
    for p in crudos:
        # Pedir información con dos cosas: "dime el tiempo Y MIS TAREAS" son
        # dos preguntas, y la segunda hereda el verbo. Solo con verbos de
        # preguntar: "recuérdame comprar pan y leche" sigue siendo una tarea
        if trozos and not _empieza_por_verbo(p):
            verbo = _verbo_de_pedir(trozos[-1])
            if verbo and re.match(r"(?i)(?:mis|mi|el|la|los|las|que|qué|cómo|como|"
                                  r"cuánto|cuanto|cuántas|cuantas)\b", p.strip()):
                trozos.append(f"{verbo} {p}")
                continue
        # Lo que no empieza por verbo es la continuación del trozo anterior:
        # "comprar pan y LECHE", "vale, ABRE..." (el "vale" se une al siguiente)
        if trozos and not _empieza_por_verbo(p):
            trozos[-1] = f"{trozos[-1]} y {p}"
        elif not trozos and not _empieza_por_verbo(p):
            trozos.append(p)
        else:
            if trozos and not _empieza_por_verbo(trozos[-1]):
                # Lo de delante no era una orden ("vale", "sí"): va con esta
                trozos[-1] = f"{trozos[-1]}, {p}"
            else:
                trozos.append(p)
    if len(trozos) > 1:
        trozos = _juntar_plataformas(trozos)
    # Una sola orden: la frase tal cual, sin retocar, por el camino de siempre
    return trozos if len(trozos) > 1 else [frase]


_SOLO_PLATAFORMA = re.compile(r"^(?:jarvis |vale )*(?:abre|abreme|pon|ponme|entra en) "
                              r"(?:el |la )?(youtube|spotify)$")


def _juntar_plataformas(trozos):
    """"Abre YouTube" + "ponme un vídeo" es UNA orden: el vídeo ya se abre
    en YouTube. Hacerlas por separado abría YouTube dos veces."""
    salida, plataforma = [], None
    for t in trozos:
        m = _SOLO_PLATAFORMA.match(_normal(t))
        if m:
            plataforma = m.group(1)
            salida.append(t)
            continue
        if plataforma and re.search(r"\b(?:cancion|musica|video|tema|reproduce)\b", _normal(t)):
            salida[-1] = f"{t} en {plataforma}"      # sustituye al "abre youtube"
            plataforma = None
            continue
        plataforma = None
        salida.append(t)
    return salida


@dataclass
class Paso:
    trozo: str
    tipo: str                  # "herramienta" | "orden" | "conversar"
    nombre: str = None         # herramienta, u orden fija
    args: dict = field(default_factory=dict)
    nivel: int = 0


@dataclass
class Plan:
    pasos: list
    motivo: str = ""           # si no se puede hacer, por qué

    @property
    def irreversible(self):
        return any(p.nivel >= 2 for p in self.pasos)

    @property
    def ejecutables(self):
        return [p for p in self.pasos if p.tipo != "conversar"]

    @property
    def conversar(self):
        c = [p for p in self.pasos if p.tipo == "conversar"]
        return c[0] if c else None


def construir(frase, enrutar, detectar_orden, nivel):
    """El plan de una frase con varias órdenes, o None si es una sola.

    enrutar(trozo)        -> (herramienta, args) o (None, None)
    detectar_orden(trozo) -> (tipo, dato) o None
    nivel(herramienta, args) -> 0, 1 o 2 (ver politica.py)
    """
    trozos = trocear(frase)
    if len(trozos) < 2:
        return None
    if len(trozos) > MAX_PASOS:
        return Plan([], f"son {len(trozos)} cosas de una vez; dímelas de "
                        f"{MAX_PASOS} en {MAX_PASOS} como mucho")

    pasos = []
    for t in trozos:
        orden = detectar_orden(t)
        if orden:
            tipo, dato = orden
            if tipo in ORDENES_EN_PLAN:
                pasos.append(Paso(t, "orden", tipo, {"dato": dato}, 1))
            else:
                pasos.append(Paso(t, "conversar"))
            continue
        nombre, args = enrutar(t)
        if nombre == "__atasco__":
            return Plan([], "el modelo ha tardado demasiado")
        if nombre in CONVERSAN:
            pasos.append(Paso(t, "conversar", nombre, args or {}))
            continue
        n = nivel(nombre, args)
        if n is None:
            return Plan([], f"no sé hacer {t!r}")
        pasos.append(Paso(t, "herramienta", nombre, args or {}, n))

    conversan = [i for i, p in enumerate(pasos) if p.tipo == "conversar"]
    if len(conversan) > 1:
        return Plan([], "hay más de una pregunta en la misma frase; "
                        "hazme las preguntas de una en una")
    if conversan and conversan[0] != len(pasos) - 1:
        # La pregunta, al final: primero se hace y luego se contesta
        pasos.append(pasos.pop(conversan[0]))
    if len(pasos) - len(conversan) < 1:
        return None
    return Plan(pasos)


def describir(plan):
    """El plan dicho en voz alta, para preguntar antes de hacerlo."""
    return "; ".join(p.trozo[:1].lower() + p.trozo[1:] for p in plan.pasos)


def etiqueta(paso):
    """Cómo se enseña cada paso en el panel."""
    t = paso.trozo.strip()
    return t[:1].upper() + t[1:60]
