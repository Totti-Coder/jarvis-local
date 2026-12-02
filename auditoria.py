"""El registro de lo que hace Jarvis: qué, cuándo, por qué y con qué resultado.

POR QUÉ

Un agente que actúa por su cuenta tiene que poder responder a "¿qué has
hecho?". Sin registro, si un día se envía un correo raro o se cierra un
programa que no tocaba, no hay forma de saber si fue una frase mal oída,
una decisión del modelo o algo de fuera. Es lo que piden la ISO 27001
(A.8.15, registro de eventos), la Ley de IA europea (art. 12,
trazabilidad) y la amenaza agéntica de OWASP "repudiation &
untraceability" (T8).

QUÉ SE APUNTA

Cada acción que pasa por politica.py, se haga o se frene:

    cuando · origen (voz, rutina, botón...) · frase · herramienta ·
    argumentos · decisión (permitir, confirmar, denegar) · motivo · resultado

Lo largo se recorta: el cuerpo de un correo no se guarda, solo cuánto
medía. Un registro de seguridad que copia tus correos es otro sitio del
que se pueden robar (RGPD, minimización de datos).

A PRUEBA DE RETOQUES

Cada entrada lleva la huella (SHA-256) de la anterior. Si alguien borra o
cambia una línea, la cadena se rompe en ese punto y verificar() lo dice.

FIRMADO, NO SOLO ENCADENADO

Una cadena de huellas sola tiene un agujero: quien tenga tu disco puede
reescribirla ENTERA, recalculando todas las huellas, y cuadraría. Por eso
cada huella es una firma HMAC-SHA256 con una clave aleatoria que se guarda
cifrada con DPAPI (ver secreto.py). Sin tu sesión de Windows no hay clave,
y sin clave no se puede firmar una línea que pase la verificación.

Un registro de antes de la firma se comprueba con la cadena antigua y, si
está entero, se vuelve a firmar con la clave una vez. Si no lo está, no
se firma: firmarlo sería dar por bueno lo que alguien tocó.

Fuera de Windows (el CI) no hay DPAPI: se usa la cadena sin clave, que
detecta el retoque parcial y la corrupción, pero no la reescritura entera.

Lo que sigue sin cubrir: un programa que corra con tu usuario y en tu
sesión puede pedir la clave a Windows igual que Jarvis.

Se guarda en tu base de datos, 180 días. No sale del equipo.

Stdlib pura: corre en el CI.

Uso por consola:
    python auditoria.py              lo de hoy
    python auditoria.py --todo       los últimos 200
    python auditoria.py --verificar  comprueba que nadie lo ha tocado
"""

import hashlib
import hmac
import json
import sys
from datetime import datetime, timedelta

import memoria
import secreto

DIAS = 180
MAX_TEXTO = 80          # lo que se guarda de cada argumento de texto

# Argumentos que no se guardan nunca, solo su tamaño
SOLO_TAMANO = {"mensaje", "cuerpo", "texto_correo"}

_preparadas = set()


def preparar():
    with memoria._conectar() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS auditoria (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            cuando      TEXT NOT NULL,
            origen      TEXT NOT NULL,
            frase       TEXT,
            herramienta TEXT NOT NULL,
            args        TEXT,
            decision    TEXT NOT NULL,
            motivo      TEXT,
            resultado   TEXT,
            previa      TEXT NOT NULL,
            huella      TEXT NOT NULL)""")
        # La huella de la última entrada borrada por antigüedad. Sin esto,
        # quitar las primeras líneas a mano no se notaría
        con.execute("""CREATE TABLE IF NOT EXISTS auditoria_ancla (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            huella TEXT NOT NULL)""")
        # Con qué se firma: "hmac" (con la clave de DPAPI) o "sha256" (sin)
        con.execute("""CREATE TABLE IF NOT EXISTS auditoria_meta (
            clave TEXT PRIMARY KEY,
            valor TEXT NOT NULL)""")
    _preparadas.add(str(memoria.BASE))
    _firmar_si_falta()


def _clave():
    try:
        return secreto.clave("registro")
    except Exception as e:
        print(f"[auditoria] no se pudo leer la clave del registro: {e}")
        return None


def _modo(con):
    f = con.execute("SELECT valor FROM auditoria_meta WHERE clave = 'firma'").fetchone()
    return f[0] if f else None


def _firmar_si_falta():
    """La primera vez con clave: se comprueba la cadena antigua y, si está
    entera, se vuelve a firmar con la clave. Si no lo está, se deja como
    está y se avisa: firmarla daría por bueno lo que alguien tocó."""
    clave = _clave()
    if clave is None:
        return
    with memoria._conectar() as con:
        if _modo(con) == "hmac":
            return
        filas = con.execute(
            "SELECT id, cuando, origen, frase, herramienta, args, decision, motivo, "
            "resultado, previa, huella FROM auditoria ORDER BY id").fetchall()
        a = con.execute("SELECT huella FROM auditoria_ancla WHERE id = 1").fetchone()
        ancla = a[0] if a else ""
        esperada = ancla
        for f in filas:
            if f[9] != esperada or _huella(f[9], list(f[1:9])) != f[10]:
                print(f"[auditoria] AVISO: el registro antiguo no cuadra desde la "
                      f"entrada {f[0]}; no se firma con la clave")
                return
            esperada = f[10]
        previa = ancla
        for f in filas:
            nueva = _huella(previa, list(f[1:9]), clave)
            con.execute("UPDATE auditoria SET previa = ?, huella = ? WHERE id = ?",
                        (previa, nueva, f[0]))
            previa = nueva
        con.execute("INSERT INTO auditoria_meta (clave, valor) VALUES ('firma', 'hmac') "
                    "ON CONFLICT(clave) DO UPDATE SET valor = excluded.valor")
    if filas:
        print(f"[auditoria] registro firmado con la clave: {len(filas)} entradas")


def _asegurar():
    if str(memoria.BASE) not in _preparadas:
        preparar()


def _recortar(valor, clave=""):
    if valor is None:
        return None
    if clave in SOLO_TAMANO:
        return f"({len(str(valor))} caracteres)"
    if isinstance(valor, (int, float, bool)):
        return valor
    texto = str(valor)
    if len(texto) > MAX_TEXTO:
        return texto[:MAX_TEXTO // 2] + f"… ({len(texto)} caracteres)"
    return texto


def limpiar_args(args):
    return {k: _recortar(v, k) for k, v in (args or {}).items()}


def _huella(previa, campos, clave=None):
    """Con clave, firma HMAC-SHA256; sin ella, huella SHA-256 a secas."""
    crudo = json.dumps([previa, *campos], ensure_ascii=False, sort_keys=True).encode("utf-8")
    if clave:
        return hmac.new(clave, crudo, hashlib.sha256).hexdigest()
    return hashlib.sha256(crudo).hexdigest()


def apuntar(herramienta, args=None, decision="permitir", motivo="", resultado="",
            origen="voz", frase="", ahora=None):
    """Añade una entrada. Nunca lanza: un registro que falla no puede
    impedir que Jarvis funcione (pero lo dice por consola)."""
    try:
        _asegurar()
        ahora = ahora or datetime.now()
        campos = [ahora.isoformat(timespec="seconds"), origen, _recortar(frase) or "",
                  herramienta, json.dumps(limpiar_args(args), ensure_ascii=False,
                                          sort_keys=True),
                  decision, _recortar(motivo) or "", _recortar(resultado) or ""]
        with memoria._conectar() as con:
            # Leer la última huella y escribir la nueva tiene que ser una
            # sola operación: con dos pestañas a la vez, la cadena se bifurcaría
            con.execute("BEGIN IMMEDIATE")
            clave = _clave() if _modo(con) == "hmac" else None
            f = con.execute("SELECT huella FROM auditoria ORDER BY id DESC LIMIT 1").fetchone()
            if f:
                previa = f[0]
            else:
                a = con.execute("SELECT huella FROM auditoria_ancla WHERE id = 1").fetchone()
                previa = a[0] if a else ""
            con.execute(
                "INSERT INTO auditoria (cuando, origen, frase, herramienta, args, "
                "decision, motivo, resultado, previa, huella) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (*campos, previa, _huella(previa, campos, clave)))
        return True
    except Exception as e:
        print(f"[auditoria] no se pudo apuntar {herramienta}: {e}")
        return False


def verificar():
    """(True, n) si la cadena está entera; (False, id) con la primera
    entrada que no cuadra."""
    _asegurar()
    with memoria._conectar() as con:
        firmado = _modo(con) == "hmac"
        a = con.execute("SELECT huella FROM auditoria_ancla WHERE id = 1").fetchone()
        esperada = a[0] if a else ""
        filas = con.execute(
            "SELECT id, cuando, origen, frase, herramienta, args, decision, motivo, "
            "resultado, previa, huella FROM auditoria ORDER BY id").fetchall()
    clave = _clave() if firmado else None
    if firmado and clave is None:
        # Firmado, pero aquí no se puede leer la clave (otro usuario u otro
        # equipo): no se puede dar por bueno
        return False, filas[0][0] if filas else 0
    for f in filas:
        campos = list(f[1:9])
        if f[9] != esperada or _huella(f[9], campos, clave) != f[10]:
            return False, f[0]
        esperada = f[10]
    return True, len(filas)


def limpiar(dias=DIAS, ahora=None):
    """Quita lo de más de `dias`, guardando el ancla para que la cadena siga
    verificándose desde la primera entrada que queda."""
    _asegurar()
    ahora = ahora or datetime.now()
    limite = (ahora - timedelta(days=dias)).isoformat(timespec="seconds")
    with memoria._conectar() as con:
        # Solo se recorta POR EL PRINCIPIO: hasta la primera entrada que aún
        # vale. Borrar por fecha a secas podía dejar un hueco en medio (si
        # el reloj del PC se movió) y la cadena se daba por manipulada
        primera_buena = con.execute("SELECT id FROM auditoria WHERE cuando >= ? "
                                    "ORDER BY id LIMIT 1", (limite,)).fetchone()
        corte = primera_buena[0] if primera_buena else None
        if corte is None:
            ultima = con.execute("SELECT huella FROM auditoria "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
        else:
            ultima = con.execute("SELECT huella FROM auditoria WHERE id < ? "
                                 "ORDER BY id DESC LIMIT 1", (corte,)).fetchone()
        if not ultima:
            return 0
        con.execute("INSERT INTO auditoria_ancla (id, huella) VALUES (1, ?) "
                    "ON CONFLICT(id) DO UPDATE SET huella = excluded.huella", (ultima[0],))
        if corte is None:
            return con.execute("DELETE FROM auditoria").rowcount
        return con.execute("DELETE FROM auditoria WHERE id < ?", (corte,)).rowcount


def entradas(desde=None, limite=200):
    _asegurar()
    with memoria._conectar() as con:
        if desde:
            filas = con.execute("SELECT * FROM auditoria WHERE cuando >= ? "
                                "ORDER BY id DESC LIMIT ?",
                                (desde.isoformat(timespec="seconds"), limite)).fetchall()
        else:
            filas = con.execute("SELECT * FROM auditoria ORDER BY id DESC LIMIT ?",
                                (limite,)).fetchall()
    return [dict(f) for f in reversed(filas)]


# ---------------------------------------------------------------
# CONTARLO EN VOZ ALTA: "¿qué acciones has hecho hoy?"
# ---------------------------------------------------------------

_VERBOS = {
    "anadir_tarea": "apuntar una tarea", "completar_tarea": "quitar una tarea",
    "recordar_dato": "recordar un dato tuyo", "abrir_programa": "abrir un programa",
    "cerrar_programa": "cerrar un programa", "control_sistema": "controlar el ordenador",
    "ejecutar_atajo": "lanzar un atajo", "reproducir": "poner música o un vídeo",
    "enviar_correo": "enviar un correo", "borrar_eventos": "quitar del calendario",
    "borrar_sesion": "borrar una sesión de horas", "parar_todo": "pararlo todo",
}


def _accion_hablada(e):
    try:
        args = json.loads(e.get("args") or "{}")
    except ValueError:
        args = {}
    base = _VERBOS.get(e["herramienta"], e["herramienta"].replace("_", " "))
    detalle = (args.get("programa") or args.get("accion") or args.get("texto")
               or args.get("destinatario") or args.get("que") or args.get("nombre") or "")
    return f"{base}, {detalle}" if detalle else base


def frase_resumen(ahora=None):
    """Lo que dirá Jarvis si le preguntas qué ha hecho hoy."""
    ahora = ahora or datetime.now()
    inicio = datetime.combine(ahora.date(), datetime.min.time())
    hoy = [e for e in entradas(inicio) if not e["herramienta"].startswith("orden:")]
    hechas = [e for e in hoy if e["decision"] == "permitir"]
    frenadas = [e for e in hoy if e["decision"] == "denegar"]
    if not hoy:
        return "Hoy no he hecho nada por mi cuenta todavía."
    frase = ("Hoy he hecho una cosa" if len(hechas) == 1
             else f"Hoy he hecho {len(hechas)} cosas")
    if hechas:
        frase += ". Las últimas: " + "; ".join(_accion_hablada(e) for e in hechas[-4:])
    if frenadas:
        frase += (f". Y he frenado {len(frenadas)}, la última por esto: "
                  f"{frenadas[-1]['motivo']}")
    return frase + "."


import re as _re
import unicodedata as _ud

_PIDE_RESUMEN = _re.compile(
    r"\b(?:que (?:acciones|cosas) has (?:hecho|realizado|ejecutado)|"
    r"que has hecho (?:hoy )?por mi|registro de (?:acciones|actividad)|"
    r"(?:tu|el) registro de hoy|que has hecho por tu cuenta)\b")
_PIDE_VERIFICAR = _re.compile(
    r"\b(?:verifica|comprueba|revisa)(?:me)? (?:el|tu) registro\b|"
    r"\bha tocado alguien (?:el|tu) registro\b")


def preguntan_por_el_registro(frase):
    """"resumen", "verificar" o None. "¿Qué has hecho hoy?" a secas NO:
    es charla, te pregunta a ti cómo te ha ido (ver eval_router.py)."""
    s = _ud.normalize("NFD", (frase or "").lower())
    t = " ".join(_re.sub(r"[^a-z0-9 ]+", " ",
                         "".join(c for c in s if _ud.category(c) != "Mn")).split())
    if _PIDE_VERIFICAR.search(t):
        return "verificar"
    if _PIDE_RESUMEN.search(t):
        return "resumen"
    return None


def frase_verificacion():
    ok, n = verificar()
    if ok:
        return f"El registro está entero: {n} entradas y ninguna tocada."
    return (f"Ojo: el registro no cuadra a partir de la entrada {n}. "
            f"Alguien o algo la ha cambiado o borrado.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    memoria.preparar()
    preparar()
    if "--verificar" in sys.argv:
        print(frase_verificacion())
        sys.exit(0 if verificar()[0] else 1)
    desde = None if "--todo" in sys.argv else datetime.combine(
        datetime.now().date(), datetime.min.time())
    filas = entradas(desde)
    if not filas:
        print("Nada registrado" + ("" if desde is None else " hoy") + ".")
    for e in filas:
        print(f"{e['cuando'][11:19]}  {e['decision']:<9} {e['origen']:<7} "
              f"{e['herramienta']:<16} {e['args'][:50]:<50} {e['motivo'] or e['resultado'][:40]}")
