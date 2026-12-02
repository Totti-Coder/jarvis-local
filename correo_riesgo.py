"""¿Este correo es un engaño? Señales, con código y a la vista.

POR QUÉ SIN MODELO

Preguntarle al modelo "¿esto es phishing?" es pedirle a la pieza que el
correo intenta engañar que juzgue si la está engañando. Un correo bien
hecho trae justo el texto que convence de que es legítimo. Aquí no se lee
el tono: se miran cosas que un estafador no puede disimular sin dejar de
ser un estafador.

LAS SEÑALES

  - Dice ser de una marca (tu banco, Correos, Hacienda, PayPal...) y no
    escribe desde su dominio.
  - El dominio IMITA a uno conocido: paypa1.com, bbva-seguridad.net,
    santander.es.cuenta-verificar.com.
  - Mete prisa Y pide datos: "su cuenta será suspendida en 24 horas" junto
    a "confirme su contraseña / tarjeta / PIN".
  - Enlaces raros: a una IP, a un acortador, o cuyo texto dice un sitio y
    lleva a otro.
  - Adjuntos que se ejecutan: .exe, .js, .vbs, .scr, documentos con macros,
    o con doble extensión ("factura.pdf.exe").

Una señal sola no basta (un correo legítimo puede meter prisa); dos, o una
de las graves (marca suplantada, dominio imitado, adjunto ejecutable), sí.

Lo que no hace: no marca nada como leído, no borra, no mueve. Solo avisa.

Stdlib pura: corre en el CI.
"""

import difflib
import re
import unicodedata
from urllib.parse import urlsplit

# Marca -> dominios desde los que escribe de verdad. Los que más se
# suplantan en España
MARCAS = {
    "paypal": ["paypal.com", "paypal.es"],
    "amazon": ["amazon.es", "amazon.com", "amazon.co.uk"],
    "correos": ["correos.es", "correos.com"],
    "hacienda": ["agenciatributaria.es", "agenciatributaria.gob.es", "aeat.es"],
    "agencia tributaria": ["agenciatributaria.es", "agenciatributaria.gob.es"],
    "seguridad social": ["seg-social.es", "seg-social.gob.es"],
    "dgt": ["dgt.es"],
    "santander": ["santander.es", "gruposantander.es", "bancosantander.es"],
    "bbva": ["bbva.es", "bbva.com"],
    "caixabank": ["caixabank.es", "caixabank.com", "lacaixa.es"],
    "ing": ["ing.es", "ing.com"],
    "sabadell": ["bancsabadell.com", "sabadell.com"],
    "netflix": ["netflix.com"],
    "microsoft": ["microsoft.com", "outlook.com", "office.com", "live.com"],
    "apple": ["apple.com", "icloud.com"],
    "google": ["google.com", "gmail.com", "accounts.google.com"],
    "dhl": ["dhl.com", "dhl.es"],
    "seur": ["seur.com", "seur.es"],
    "movistar": ["movistar.es", "telefonica.es", "telefonica.com"],
    "vodafone": ["vodafone.es", "vodafone.com"],
    "iberdrola": ["iberdrola.es", "iberdrola.com"],
    "endesa": ["endesa.es", "endesa.com"],
}
OFICIALES = sorted({d for ds in MARCAS.values() for d in ds})

ACORTADORES = {"bit.ly", "tinyurl.com", "t.co", "cutt.ly", "is.gd", "goo.gl",
               "ow.ly", "rebrand.ly", "shorturl.at", "rb.gy", "t.ly"}
EJECUTABLES = (".exe", ".scr", ".bat", ".cmd", ".com", ".js", ".jse", ".vbs", ".vbe",
               ".jar", ".msi", ".iso", ".img", ".lnk", ".hta", ".ps1", ".docm",
               ".xlsm", ".pptm", ".wsf", ".cpl")

_PRISA = re.compile(r"\b(urgente|inmediatamente|24 horas|48 horas|hoy mismo|ultimo aviso|"
                    r"suspendid[ao]|bloquead[ao]|cancelad[ao]|cerrad[ao]|desactivad[ao]|"
                    r"caducad[ao]|evitar (?:el )?(?:cierre|bloqueo)|ultima oportunidad)\b")
_DATOS = re.compile(r"\b(contrasena|clave|pin|cvv|numero de (?:la )?tarjeta|datos bancarios|"
                    r"verifi(?:que|car|ca) (?:su|tu) (?:cuenta|identidad|datos)|"
                    r"confirm(?:e|ar|a) (?:su|tu) (?:cuenta|identidad|datos|pago)|"
                    r"actualic(?:e|ar) (?:su|tu) (?:pago|datos|tarjeta)|inicie sesion|"
                    r"codigo (?:de )?(?:verificacion|sms))\b")


def _normal(s):
    s = unicodedata.normalize("NFD", (s or "").lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def dominio_de(direccion):
    """Lo que va tras la @, TAL CUAL: con letras de otros alfabetos si las
    lleva. Antes solo se aceptaban a-z, y "pаypal.com" (con una "а"
    cirílica) se quedaba sin dominio y sin aviso: el engaño perfecto."""
    m = re.search(r"@([^\s<>@]+\.[^\s<>@]{2,})", (direccion or "").lower())
    return m.group(1).rstrip(">.") if m else ""


def _homografo(dominio):
    """¿Usa letras que imitan a otras? Letras no ASCII, o la forma en
    punycode (xn--) con la que viajan por internet."""
    return bool(dominio) and (not dominio.isascii()
                              or any(p.startswith("xn--") for p in dominio.split(".")))


def _es_de(dominio, oficiales):
    """¿Es ese dominio, o un subdominio suyo? "mail.paypal.com" sí;
    "paypal.com.verificar.net" no."""
    return any(dominio == d or dominio.endswith("." + d) for d in oficiales)


def _imitado(dominio):
    """El oficial al que imita, o None. Se compara la parte con nombre:
    "paypa1-seguro.com" se parece a "paypal.com"."""
    if not dominio or _es_de(dominio, OFICIALES):
        return None
    # En el orden de MARCAS: "amazon-es.com" imita a amazon.es, no a amazon.co.uk
    for oficial in (d for ds in MARCAS.values() for d in ds):
        base = oficial.split(".")[0]
        # La marca metida dentro de otro dominio: "santander.es.cuentas.com"
        if len(base) >= 4 and base in dominio:
            return oficial
        cabeza = dominio.split(".")[0].split("-")[0]
        if len(base) >= 4 and difflib.SequenceMatcher(None, cabeza, base).ratio() >= 0.8:
            return oficial
    return None


def senales(c):
    """Lista de (gravedad, motivo dicho en voz alta). gravedad: "grave" o "leve".

    `c` es un correo como lo deja correo.leer_nuevos: de, direccion,
    asunto, texto, enlaces [(texto, href)], adjuntos [nombres].
    """
    salida = []
    dominio = dominio_de(c.get("direccion"))
    visible = _normal(f"{c.get('de', '')} {c.get('asunto', '')}")

    for marca, oficiales in MARCAS.items():
        if re.search(r"\b" + re.escape(marca) + r"\b", visible) and dominio \
                and not _es_de(dominio, oficiales):
            salida.append(("grave", f"dice ser de {marca.title()} pero escribe desde {dominio}"))
            break

    if _homografo(dominio):
        salida.append(("grave", f"su dominio, {dominio}, usa letras que imitan a otras"))
    imitado = None if _homografo(dominio) else _imitado(dominio)
    if imitado and not any("dice ser" in m for _, m in salida):
        salida.append(("grave", f"su dominio, {dominio}, imita a {imitado}"))

    texto = _normal(f"{c.get('asunto', '')} {c.get('texto', '')}")
    if _PRISA.search(texto) and _DATOS.search(texto):
        salida.append(("leve", "mete prisa y pide datos o que inicies sesión"))

    for texto_enlace, href in c.get("enlaces") or []:
        try:
            host = (urlsplit(href).hostname or "").lower()
        except ValueError:
            continue
        if re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host or "x") and host:
            salida.append(("leve", "tiene un enlace a una dirección IP"))
            break
        if host in ACORTADORES:
            salida.append(("leve", "tiene un enlace acortado, que esconde a dónde va"))
            break
        dicho = re.search(r"([a-z0-9-]+(?:\.[a-z0-9-]+)+)", _normal(texto_enlace))
        if dicho and "." in dicho.group(1) and host and not (
                host == dicho.group(1) or host.endswith("." + dicho.group(1))
                or dicho.group(1).endswith("." + host)):
            salida.append(("grave", f"un enlace dice {dicho.group(1)} pero lleva a {host}"))
            break

    for nombre in c.get("adjuntos") or []:
        n = nombre.lower().strip()
        if n.endswith(EJECUTABLES):
            doble = re.search(r"\.(pdf|docx?|xlsx?|jpe?g|png|txt)\.[a-z0-9]+$", n)
            salida.append(("grave", f"trae un adjunto que se ejecuta, {nombre}"
                                    + (", disfrazado de documento" if doble else "")))
            break
    return salida


def es_sospechoso(senales_):
    graves = [s for s in senales_ if s[0] == "grave"]
    return bool(graves) or len(senales_) >= 2


def aviso(c, senales_=None):
    """La frase de aviso para un correo, o "" si no hay nada que decir."""
    s = senales(c) if senales_ is None else senales_
    if not es_sospechoso(s):
        return ""
    motivos = "; ".join(m for _, m in s[:2])
    return f"Ojo con el correo de {c.get('de') or 'alguien'}: tiene pinta de engaño, {motivos}."
