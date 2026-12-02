"""Cosas que Jarvis hace solo, cuando toca: "cada mañana a las 8, dime el tiempo".

QUÉ SE PUEDE PROGRAMAR

    "Cada mañana a las 8, dime el tiempo y mis tareas"
    "De lunes a viernes a las 9, abre el navegador y pon el pomodoro"
    "Todos los días a las 10 de la noche, recuérdame tomar la pastilla"
    "Cuando acabe el pomodoro, pon música"

LO QUE HACE AL CREARLA, Y POR QUÉ

Lo que hay que hacer se decide AL CREARLA, contigo delante: la frase se
entiende por el mismo camino de siempre (órdenes fijas y router, con sus
guardas), Jarvis te repite qué ha entendido y se guarda eso: herramienta y
argumentos, no la frase. A las 8 de la mañana se ejecuta lo guardado tal
cual, sin volver a preguntar al modelo. Así lo que hace solo es lo que
tú oíste al crearla, no lo que un modelo decida esa mañana.

LÍMITES, A PROPÓSITO (OWASP: un agente que actúa solo es un agente que
puede actuar mal solo, y nadie está mirando)

  - Nada sin vuelta atrás: apagar o enviar un correo no se programa. Eso
    se pide en el momento, con tu voz y tu confirmación.
  - Nada que necesite conversar (buscar en la web, charlar): lo que se
    dice solo tiene que estar redactado por código, no por el modelo.
    El correo sí, pero como resumen hecho por código (ver correo.py).
  - Como mucho 10 programadas, y cada una como mucho una vez al día.
  - Si el servidor estaba apagado a la hora, no se hace tarde: se salta.
    Abrir programas a las 11 porque a las 8 no estaba encendido no es lo
    que pediste.
  - Cada paso pasa por la política con origen "programada" y queda en el
    registro de acciones, como todo lo demás.

Stdlib pura; el router entra como función. Corre en el CI.
"""

import json
import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta

import memoria

MAX_PROGRAMADAS = 10
TOLERANCIA_MIN = 5       # tarde, pero aún vale; más que esto, se salta

DIAS = ["lunes", "martes", "miercoles", "jueves", "viernes", "sabado", "domingo"]
LABORABLES = [0, 1, 2, 3, 4]
FRANJA_HORA = {"manana": 9, "mananas": 9, "tarde": 17, "tardes": 17,
               "noche": 21, "noches": 21, "mediodia": 14}

# Herramientas que se pueden dejar programadas: contestan con texto hecho
# por código, y se pueden deshacer o solo miran
PERMITIDAS = {"que_hora_es", "listar_tareas", "el_tiempo", "anadir_tarea",
              "abrir_programa", "cerrar_programa", "reproducir", "control_sistema",
              "ejecutar_atajo"}
ORDENES = {"cronometro", "temporizador", "multimedia"}


def _normal(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9: ]+", " ", s).split())


@dataclass
class Programada:
    frase: str                       # lo que dijiste, para contarlo
    hora: int = None
    minuto: int = 0
    dias: list = field(default_factory=list)   # 0-6; vacío = todos
    evento: str = None               # "temporizador"
    pasos: list = field(default_factory=list)  # [{"tipo", "nombre", "args", "trozo"}]
    id: int = None
    ultima: str = None


# ---------------------------------------------------------------
# ENTENDER EL CUÁNDO
# ---------------------------------------------------------------

_HORA = re.compile(r"\ba las? (\d{1,2})(?::(\d{2}))?(?: y (media|cuarto))?"
                   r"(?: de la (manana|tarde|noche|madrugada))?\b")

_CADA = re.compile(
    r"^(?:jarvis )?(?:"
    r"(?P<cada>cada|todos los|todas las) (?P<que>dia|dias|manana|mananas|tarde|tardes|noche|"
    r"noches|mediodia|dia laborable|dias laborables|fin de semana|findes|"
    + "|".join(DIAS) + r"|" + "|".join(d + "s" for d in DIAS if not d.endswith("s")) + r")"
    # Solo formas que repiten: "LOS fines de semana" sí, "EL fin de semana"
    # no (eso es una vez: "el fin de semana a las 11 tengo dentista")
    r"|de lunes a viernes|entre semana|los (?P<finde>fines de semana|findes)"
    r"|los (?P<dia>(?:" + "|".join(DIAS) + r")s?)"
    r")\b(?P<resto>.*)$")

_EVENTO = re.compile(r"^(?:jarvis )?(?:cuando|al) (?:acabe|termine|terminar|acabar|suene) "
                     r"(?:el |la )?(?:pomodoro|temporizador|cuenta atras)\b(?P<resto>.*)$")


def _quitar_tildes_conservando(frase):
    """Minúsculas sin tildes, pero sin borrar comas: hacen falta para
    separar el cuándo del qué ("cada mañana a las 8, abre...")."""
    s = unicodedata.normalize("NFD", (frase or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn").strip(" ¿?¡!.")


def interpretar(frase):
    """(Programada sin pasos, resto de la frase) o None si no es programar."""
    t = _quitar_tildes_conservando(frase)
    t = memoria._horas_en_letra(t)
    m = _EVENTO.match(t)
    if m:
        resto = m.group("resto").strip(" ,")
        return ((Programada(frase, evento="temporizador"), _original(frase, resto))
                if resto else None)
    m = _CADA.match(t)
    if not m:
        return None
    que = (m.group("que") or m.group("dia") or "").strip()
    if m.group("finde"):
        que = "fin de semana"
    resto = m.group("resto") or ""

    dias = []
    if "lunes a viernes" in t[:60] or "entre semana" in t[:40] or "laborable" in que:
        dias = LABORABLES
    elif que in ("fin de semana", "findes"):
        dias = [5, 6]
    else:
        for i, d in enumerate(DIAS):
            if que in (d, d + "s", d.rstrip("s")):
                dias = [i]

    franja = next((FRANJA_HORA[k] for k in FRANJA_HORA if que == k), None)
    hm = _HORA.search(resto[:40])
    if hm:
        h = int(hm.group(1))
        mi = int(hm.group(2) or 0)
        if hm.group(3) == "media":
            mi = 30
        elif hm.group(3) == "cuarto":
            mi = 15
        cola = hm.group(4) or ("tarde" if franja in (17, 14) else "noche" if franja == 21
                               else "manana" if franja == 9 else None)
        if cola in ("tarde", "noche") and h < 12:
            h += 12
        elif cola is None:
            h = memoria._preferida_de_dia(h)
        resto = resto[:hm.start()] + resto[hm.end():]
    elif franja is not None:
        h, mi = franja, 0
    else:
        return None                 # "cada lunes" sin hora: no se adivina
    if not (0 <= h <= 23 and 0 <= mi <= 59):
        return None
    resto = re.sub(r"^\s*(?:,|y|por la (?:manana|tarde|noche)|de la (?:manana|tarde|noche))\s*",
                   "", resto.strip()).strip(" ,")
    if not resto:
        return None
    return Programada(frase, hora=h, minuto=mi, dias=list(dias)), _original(frase, resto)


def _original(frase, resto):
    """El resto tal como se dijo, con sus tildes y mayúsculas: lo que se
    dice en voz alta ("recuérdame tomar la pastilla") se oye con ellas.
    Son las últimas palabras de la frase original."""
    n = len(resto.split())
    palabras = frase.strip(" ¿?¡!.").split()
    return " ".join(palabras[-n:]).strip(" ,") if n <= len(palabras) else resto


# ---------------------------------------------------------------
# ENTENDER EL QUÉ: al crearla, con las mismas piezas de siempre
# ---------------------------------------------------------------

_DECIR = re.compile(r"^(?:recuerdame|recuerdame que|avisame de|avisame que|dime que|"
                    r"recordarme|que me recuerdes)\s+(?P<texto>.+)$")
_CORREO = re.compile(r"\b(?:mis correos|el correo|los correos|mi correo|correos nuevos|"
                     r"la bandeja)\b")


def montar_pasos(resto, trocear, detectar_orden, enrutar, nivel):
    """(pasos, motivo). Si no se puede programar, pasos vacío y el motivo.

    trocear(frase) -> [trozos]; detectar_orden(t) -> (tipo, dato) | None;
    enrutar(t) -> (herramienta, args); nivel(herramienta, args) -> 0/1/2.
    """
    pasos = []
    for trozo in trocear(resto):
        t = _normal(trozo)
        m = _DECIR.match(t)
        if m:
            pasos.append({"tipo": "decir", "nombre": "decir",
                          "args": {"texto": trozo.split(None, 1)[1] if " " in trozo else trozo},
                          "trozo": trozo})
            # "recuérdame que..." -> se guarda lo que hay detrás del verbo
            texto = re.sub(r"(?i)^\s*(?:recu[eé]rdame(?: que)?|av[ií]same (?:de|que)|"
                           r"dime que|que me recuerdes)\s+", "", trozo).strip(" .")
            pasos[-1]["args"]["texto"] = texto
            continue
        if _CORREO.search(t) and re.search(r"\b(?:dime|lee|leeme|mira|resume|resumeme|"
                                          r"como esta|que hay en)\b", t):
            pasos.append({"tipo": "correo", "nombre": "leer_correos", "args": {},
                          "trozo": trozo})
            continue
        orden = detectar_orden(trozo)
        if orden:
            tipo, dato = orden
            if tipo not in ORDENES:
                return [], f"{trozo!r} no lo puedo dejar programado"
            pasos.append({"tipo": "orden", "nombre": tipo, "args": {"dato": dato},
                          "trozo": trozo})
            continue
        nombre, args = enrutar(trozo)
        if nombre == "__atasco__":
            return [], "el modelo ha tardado demasiado"
        if nombre is None:
            return [], f"no sé qué hacer con {trozo!r}"
        if nivel(nombre, args) is not None and nivel(nombre, args) >= 2:
            return [], (f"{trozo!r} no tiene vuelta atrás, y eso no lo hago solo: "
                        f"pídemelo en el momento")
        if nombre not in PERMITIDAS:
            return [], f"{trozo!r} necesita que hablemos, y eso no lo dejo programado"
        pasos.append({"tipo": "herramienta", "nombre": nombre, "args": args or {},
                      "trozo": trozo})
    if len(pasos) > 5:
        return [], "como mucho cinco cosas por cada programada"
    return pasos, ""


# ---------------------------------------------------------------
# GUARDAR, LISTAR, QUITAR
# ---------------------------------------------------------------

def preparar():
    with memoria._conectar() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS programadas (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            frase   TEXT NOT NULL,
            hora    INTEGER,
            minuto  INTEGER,
            dias    TEXT NOT NULL,
            evento  TEXT,
            pasos   TEXT NOT NULL,
            creada  TEXT NOT NULL,
            ultima  TEXT)""")


def todas():
    preparar()
    with memoria._conectar() as con:
        filas = con.execute("SELECT * FROM programadas ORDER BY hora, minuto, id").fetchall()
    return [Programada(f["frase"], f["hora"], f["minuto"], json.loads(f["dias"]),
                       f["evento"], json.loads(f["pasos"]), f["id"], f["ultima"])
            for f in filas]


def guardar(p, ahora=None):
    """Devuelve el id, o None si ya hay demasiadas."""
    preparar()
    if len(todas()) >= MAX_PROGRAMADAS:
        return None
    with memoria._conectar() as con:
        cur = con.execute(
            "INSERT INTO programadas (frase, hora, minuto, dias, evento, pasos, creada) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (p.frase, p.hora, p.minuto, json.dumps(p.dias), p.evento,
             json.dumps(p.pasos, ensure_ascii=False),
             (ahora or datetime.now()).isoformat(timespec="seconds")))
        return cur.lastrowid


def quitar(ids):
    preparar()
    if not ids:
        return 0
    with memoria._conectar() as con:
        return con.execute(f"DELETE FROM programadas WHERE id IN ({','.join('?' * len(ids))})",
                           list(ids)).rowcount


# ---------------------------------------------------------------
# CUÁNDO TOCA
# ---------------------------------------------------------------

def toca(p, ahora):
    """¿Toca ahora? Solo dentro de los minutos de tolerancia, y una vez al día."""
    if p.evento or p.hora is None:
        return False
    if p.dias and ahora.weekday() not in p.dias:
        return False
    momento = ahora.replace(hour=p.hora, minute=p.minuto, second=0, microsecond=0)
    if not (momento <= ahora <= momento + timedelta(minutes=TOLERANCIA_MIN)):
        return False
    return not (p.ultima and p.ultima[:10] == ahora.date().isoformat())


def marcar(id_, ahora):
    """Se la queda quien la marca primero (dos vigilantes no la hacen dos veces)."""
    with memoria._conectar() as con:
        return con.execute(
            "UPDATE programadas SET ultima = ? WHERE id = ? AND (ultima IS NULL OR "
            "substr(ultima, 1, 10) != ?)",
            (ahora.isoformat(timespec="seconds"), id_, ahora.date().isoformat())).rowcount == 1


def de_evento(evento):
    return [p for p in todas() if p.evento == evento]


# ---------------------------------------------------------------
# CONTARLO
# ---------------------------------------------------------------

def cuando_hablado(p):
    if p.evento == "temporizador":
        return "cuando acabe el temporizador"
    hora = memoria.hora_hablada(p.hora, p.minuto)
    if not p.dias:
        return f"cada día {hora}"
    if p.dias == LABORABLES:
        return f"de lunes a viernes {hora}"
    if p.dias == [5, 6]:
        return f"el fin de semana {hora}"
    # "los lunes", pero "los domingos": los que no acaban en s la ganan
    nombres = [d if d.endswith("s") else d + "s" for d in (memoria.DIAS_ES[i] for i in p.dias)]
    return "los " + " y ".join(nombres) + f" {hora}"


def que_hablado(p):
    return "; ".join(s["trozo"][:1].lower() + s["trozo"][1:] for s in p.pasos)


def frase_lista():
    ps = todas()
    if not ps:
        return "No tienes nada programado."
    partes = [f"{cuando_hablado(p)}: {que_hablado(p)}" for p in ps]
    cab = "Tienes una cosa programada" if len(ps) == 1 else f"Tienes {len(ps)} cosas programadas"
    return f"{cab}. " + ". ".join(x[:1].upper() + x[1:] for x in partes) + "."


_LISTAR = re.compile(r"\b(?:que (?:tengo|hay|tienes) programad[oa]s?|"
                     r"(?:mis|las) (?:tareas |cosas )?programadas|lo programado)\b")
_QUITAR = re.compile(r"^(?:jarvis )?(?:quita|borra|elimina|cancela|anula|olvida)(?:me)? "
                     r"(?P<que>(?:todo )?lo programado|(?:todas )?las (?:tareas |cosas )?programadas|"
                     r"(?:la |lo )?programad[oa] (?:de|para) .+)$")


def orden(frase):
    """("listar", None) | ("quitar", texto) | None."""
    t = _normal(frase)
    m = _QUITAR.match(t)
    if m:
        return "quitar", m.group("que")
    if _LISTAR.search(t):
        return "listar", None
    return None


def cuales_quitar(que, programadas_):
    """Las que nombra "quita lo programado de las 8": por la hora. Todas si
    dice "todo"."""
    if re.search(r"\btod[oa]s?\b|^lo programado$|^las (?:tareas |cosas )?programadas$", que):
        return list(programadas_)
    h = re.search(r"\b(?:a|de|para) las? (\d{1,2})\b", memoria._horas_en_letra(que))
    if h:
        n = int(h.group(1))
        return [p for p in programadas_ if p.hora in (n, n + 12)]
    if "temporizador" in que or "pomodoro" in que:
        return [p for p in programadas_ if p.evento == "temporizador"]
    return []
