"""Que lo irreversible solo lo pueda pedir tu voz.

EL PROBLEMA

Jarvis ya pregunta antes de apagar el ordenador o mandar un correo. Pero
pregunta a quien esté hablando: la tele, una visita, un vídeo con alguien
diciendo "apaga el ordenador"... y luego "sí". La confirmación comprueba
que alguien quiere hacerlo, no que seas TÚ. Es la amenaza que OWASP llama
suplantación de identidad en agentes (T9).

CÓMO

Un modelo pequeño (29 MB, local) convierte unos segundos de voz en una
"huella": 192 números que se parecen mucho si habla la misma persona y
poco si no. Le enseñas tu voz una vez ("aprende mi voz", tres frases), y
desde entonces, antes de algo sin vuelta atrás pedido hablando, se compara
la voz de la petición y del "sí" con la tuya.

MEDIDO (voces de Piper, petición + "sí" juntas, unos 2-3 segundos):

    misma voz        0,87  0,94  0,95  0,96  0,97  0,98
    voces distintas  0,54  0,57  0,57  0,60  0,61  0,62  0,64  0,68  0,69  0,76

El corte va en 0,80. Con menos de 1,5 s de habla la huella no es fiable
("Vale, adelante" a secas dio 0,61 con la misma voz), así que con tan
poco tampoco se da por buena. Son voces sintéticas: con micrófonos reales
la misma persona puntúa algo más bajo. Por eso "¿me reconoces?" dice el
número, y repetir "aprende mi voz" (desde el móvil, por ejemplo) suma
muestras en vez de empezar de cero.

QUÉ SE GUARDA, Y CÓMO (RGPD)

La huella de voz es un dato biométrico: categoría especial (art. 9). Por
eso:
  - solo se crea si lo pides tú ("aprende mi voz"): es el consentimiento;
  - se guarda la huella, NUNCA el audio;
  - cifrada con DPAPI, el almacén de Windows ligado a tu usuario: copiar
    la base de datos a otro equipo no sirve para leerla;
  - no sale del equipo, y "olvida mi voz" la borra entera.

Si no le has enseñado tu voz, todo funciona como antes: es opcional.

Lo que corre en el CI es stdlib pura (las cuentas van en Python a pelo);
el modelo y numpy solo se cargan al usarlos de verdad.

Uso por consola:
    python voz_propia.py --descargar     baja el modelo y comprueba su huella
"""

import hashlib
import json
import math
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

import memoria

AQUI = Path(__file__).parent
MODELO = AQUI / "modelos" / "wespeaker_en_voxceleb_CAM++.onnx"
URL_MODELO = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
              "speaker-recongition-models/wespeaker_en_voxceleb_CAM++.onnx")
# Huella del fichero descargado el 2 de diciembre de 2026. Si alguien lo
# cambia (en el servidor o en tu disco), no se carga: es código que se
# ejecuta, y un modelo manipulado podría decir "eres tú" a cualquiera
SHA256_MODELO = "7acd352a0372de23ce49379b02864833b7f3f501b4ea25248fc977389f08e5fc"

FRECUENCIA = 16000
UMBRAL = 0.80
MIN_HABLA_S = 1.5        # para comprobar
MIN_MUESTRA_S = 1.5      # para aprender
MUESTRAS_ALTA = 3
MAX_MUESTRAS = 12        # al pasar, se olvidan las más viejas

# ---------------------------------------------------------------
# CIFRADO: DPAPI en Windows. Se puede sustituir (los tests, Linux)
# ---------------------------------------------------------------


def _cifrar_dpapi(datos):
    import win32crypt
    return win32crypt.CryptProtectData(datos, "jarvis-voz", None, None, None, 0)


def _descifrar_dpapi(datos):
    import win32crypt
    return win32crypt.CryptUnprotectData(datos, None, None, None, 0)[1]


def _hay_dpapi():
    try:
        import win32crypt  # noqa: F401
        return True
    except Exception:
        return False


cifrar = _cifrar_dpapi if _hay_dpapi() else None
descifrar = _descifrar_dpapi if _hay_dpapi() else None


# ---------------------------------------------------------------
# GUARDAR, LEER, OLVIDAR
# ---------------------------------------------------------------

def preparar():
    with memoria._conectar() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS voz_muestras (
            id      INTEGER PRIMARY KEY AUTOINCREMENT,
            cuando  TEXT NOT NULL,
            cifrada INTEGER NOT NULL,
            huella  BLOB NOT NULL)""")


def guardar_muestra(vector, ahora=None):
    """Añade una huella (lista de floats). Devuelve cuántas hay."""
    preparar()
    crudo = json.dumps([round(float(x), 6) for x in vector]).encode()
    cifrada = cifrar is not None
    blob = cifrar(crudo) if cifrada else crudo
    with memoria._conectar() as con:
        con.execute("INSERT INTO voz_muestras (cuando, cifrada, huella) VALUES (?, ?, ?)",
                    ((ahora or datetime.now()).isoformat(timespec="seconds"),
                     int(cifrada), blob))
        con.execute("DELETE FROM voz_muestras WHERE id NOT IN (SELECT id FROM voz_muestras "
                    "ORDER BY id DESC LIMIT ?)", (MAX_MUESTRAS,))
        return con.execute("SELECT COUNT(*) FROM voz_muestras").fetchone()[0]


def muestras():
    preparar()
    with memoria._conectar() as con:
        filas = con.execute("SELECT cifrada, huella FROM voz_muestras ORDER BY id").fetchall()
    salida = []
    for cifrada, blob in filas:
        try:
            crudo = descifrar(bytes(blob)) if cifrada else bytes(blob)
            salida.append(json.loads(crudo))
        except Exception as e:
            # Otra cuenta de Windows, u otro equipo: DPAPI no la abre. Bien
            print(f"[voz] una muestra no se puede leer: {e}")
    return salida


def alta():
    """¿Le has enseñado tu voz?"""
    return len(muestras()) >= MUESTRAS_ALTA


def olvidar():
    preparar()
    with memoria._conectar() as con:
        return con.execute("DELETE FROM voz_muestras").rowcount


# ---------------------------------------------------------------
# COMPARAR (Python a pelo: corre en el CI sin numpy)
# ---------------------------------------------------------------

def _unitario(v):
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def centroide(vectores):
    if not vectores:
        return None
    suma = [sum(col) for col in zip(*[_unitario(v) for v in vectores])]
    return _unitario(suma)


def parecido(a, b):
    return sum(x * y for x, y in zip(_unitario(a), _unitario(b)))


def veredicto(nota, segundos_habla, hay_alta=True):
    """"sin_alta", "poca_voz", "verificada" o "no_verificada"."""
    if not hay_alta:
        return "sin_alta"
    if segundos_habla < MIN_HABLA_S or nota is None:
        return "poca_voz"
    return "verificada" if nota >= UMBRAL else "no_verificada"


# ---------------------------------------------------------------
# EL MODELO (solo se carga al usarlo)
# ---------------------------------------------------------------

_extractor = None


def _sha256(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for trozo in iter(lambda: f.read(1 << 20), b""):
            h.update(trozo)
    return h.hexdigest()


def disponible():
    return MODELO.exists()


def _cargar():
    global _extractor
    if _extractor is None:
        if not MODELO.exists():
            raise FileNotFoundError("falta el modelo de voz: python voz_propia.py --descargar")
        if _sha256(MODELO) != SHA256_MODELO:
            raise RuntimeError("el modelo de voz no es el esperado (huella SHA-256 distinta)")
        import sherpa_onnx
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=str(MODELO), num_threads=2))
    return _extractor


def huella(audio):
    """La huella de un audio de 16 kHz (float32). Lista de floats."""
    import numpy as np
    ext = _cargar()
    s = ext.create_stream()
    s.accept_waveform(FRECUENCIA, np.asarray(audio, dtype=np.float32))
    s.input_finished()
    return list(ext.compute(s))


def comprobar(audio_habla):
    """(veredicto, nota) para un audio que ya es solo habla."""
    guardadas = muestras()
    if len(guardadas) < MUESTRAS_ALTA:
        return "sin_alta", None
    segundos = 0 if audio_habla is None else len(audio_habla) / FRECUENCIA
    if segundos < MIN_HABLA_S:
        return "poca_voz", None
    nota = parecido(centroide(guardadas), huella(audio_habla))
    return veredicto(nota, segundos), round(nota, 2)


# ---------------------------------------------------------------
# LO QUE SE DICE
# ---------------------------------------------------------------

def _normal(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


_APRENDE = re.compile(r"^(?:jarvis |oye |vale )*(?:aprende|aprendete|registra|guarda|"
                      r"memoriza|reconoce|graba) (?:mi|la mia de) voz(?: por favor)?$")
_OLVIDA = re.compile(r"^(?:jarvis |oye |vale )*(?:olvida|olvidate de|borra|elimina) "
                     r"(?:mi|la huella de mi) voz(?: por favor)?$")
_RECONOCES = re.compile(r"\b(?:me reconoces|reconoces mi voz|sabes quien soy|"
                        r"sabes que soy yo)\b")


def orden(frase):
    """"aprender", "olvidar", "probar" o None."""
    t = _normal(frase)
    if _APRENDE.match(t):
        return "aprender"
    if _OLVIDA.match(t):
        return "olvidar"
    if _RECONOCES.search(t) and len(t.split()) <= 6:
        return "probar"
    return None


def frase_denegado(veredicto_):
    if veredicto_ == "poca_voz":
        return ("no te he oído lo bastante para saber que eres tú, y esto no "
                "tiene vuelta atrás. Pídemelo con la frase entera")
    return ("no reconozco tu voz, y esto no tiene vuelta atrás. Si eres tú, "
            "habla más cerca del micro, o dime aprende mi voz para afinarla")


# ---------------------------------------------------------------
# DESCARGAR EL MODELO, comprobando que es el que tiene que ser
# ---------------------------------------------------------------

def descargar():
    import urllib.request
    MODELO.parent.mkdir(exist_ok=True)
    temporal = MODELO.with_suffix(".descargando")
    print(f"Descargando {MODELO.name} (29 MB)...")
    urllib.request.urlretrieve(URL_MODELO, temporal)
    if _sha256(temporal) != SHA256_MODELO:
        temporal.unlink()
        raise SystemExit("La huella del fichero no coincide: no se usa.")
    temporal.replace(MODELO)
    print(f"Listo, y comprobado: {MODELO}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    if "--descargar" in sys.argv:
        descargar()
    else:
        memoria.preparar()
        n = len(muestras())
        print(f"modelo: {'sí' if disponible() else 'no (--descargar)'} · "
              f"muestras de tu voz: {n} · cifradas con DPAPI: {'sí' if cifrar else 'no'}")
