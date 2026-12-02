"""Que lo irreversible solo lo pueda pedir tu voz.

Dos partes:
  - la lógica (cuentas, guardar cifrado, umbral, reglas de la política):
    stdlib pura, corre en el CI;
  - con el modelo de verdad, si está descargado: se aprende una voz de
    Piper y se comprueba que la reconoce a ella y NO a otras dos. En el CI
    no hay modelo, así que esa parte se salta y lo dice.

Uso:  python test_voz_propia.py
"""

import sys
import tempfile
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import memoria

memoria.BASE = Path(tempfile.mkdtemp()) / "voz.db"
memoria.preparar()

import ordenes  # noqa: E402
import politica  # noqa: E402
import voz_propia as v  # noqa: E402

fallos = 0
total = 0


def caso(nombre, obtenido, esperado):
    global fallos, total
    total += 1
    ok = obtenido == esperado
    fallos += not ok
    print(f"  {'OK ' if ok else 'MAL'} {nombre}"
          + ("" if ok else f"\n        obtenido {obtenido!r}\n        esperado {esperado!r}"))


print("Cuentas")
caso("misma dirección: parecido 1", round(v.parecido([1, 2, 3], [2, 4, 6]), 6), 1.0)
caso("perpendiculares: 0", v.parecido([1, 0], [0, 5]), 0.0)
caso("centroide unitario de dos", [round(x, 3) for x in v.centroide([[1, 0], [0, 1]])],
     [0.707, 0.707])

print("\nEl veredicto")
caso("sin haber aprendido tu voz: como antes", v.veredicto(0.1, 3, hay_alta=False), "sin_alta")
caso("poca habla: no se da por buena", v.veredicto(0.95, 1.0), "poca_voz")
caso("parecido alto: eres tú", v.veredicto(0.87, 2.5), "verificada")
caso("parecido bajo: no", v.veredicto(0.76, 2.5), "no_verificada")

print("\nGuardar: cifrado, y nunca el audio")
cifrados = []
v.cifrar = lambda b: (cifrados.append(b), b"CIFRADO:" + b[::-1])[1]
v.descifrar = lambda b: b[len(b"CIFRADO:"):][::-1]
for i in range(3):
    v.guardar_muestra([1.0, 0.0, 0.1 * i])
caso("con tres muestras, hay voz aprendida", v.alta(), True)
import sqlite3  # noqa: E402
with sqlite3.connect(memoria.BASE) as con:
    crudo = con.execute("SELECT huella FROM voz_muestras").fetchone()[0]
caso("en la base solo hay la huella cifrada", bytes(crudo).startswith(b"CIFRADO:"), True)
caso("y se vuelve a leer", len(v.muestras()), 3)
for i in range(v.MAX_MUESTRAS + 3):
    v.guardar_muestra([1.0, 0.0, 0.0])
caso("como mucho 12 muestras: se olvidan las viejas", len(v.muestras()), v.MAX_MUESTRAS)
caso("'olvida mi voz' lo borra todo", (v.olvidar(), v.alta()), (v.MAX_MUESTRAS, False))

print("\nLa política: lo irreversible pedido hablando necesita tu voz")
p = politica.Politica()
apagar = {"accion": "apagar"}
for identidad, esperado in [("verificada", "permitir"), ("sin_alta", "permitir"),
                            (None, "permitir"), ("no_verificada", "denegar"),
                            ("poca_voz", "denegar")]:
    caso(f"apagar confirmado, voz {identidad}",
         p.decidir("control_sistema", apagar, "voz", True, identidad)[0], esperado)
caso("lo que no es irreversible no lo mira",
     p.decidir("abrir_programa", {}, "voz", False, "no_verificada")[0], "permitir")
caso("desde el botón del popup no hay voz que mirar",
     p.decidir("enviar_correo", {}, "boton", True, None)[0], "permitir")
caso("y se dice por qué",
     "no reconozco tu voz" in p.decidir("enviar_correo", {}, "voz", True, "no_verificada")[1],
     True)

print("\nLo que se dice")
for frase, esperado in [
    ("Aprende mi voz", ("voz", "aprender")), ("Jarvis, registra mi voz", ("voz", "aprender")),
    ("Olvida mi voz", ("voz", "olvidar")), ("¿Me reconoces?", ("voz", "probar")),
    ("¿Reconoces mi voz?", ("voz", "probar")),
    ("Me gusta la voz de Ana", None), ("Aprende a cocinar", None),
]:
    caso(f"{frase!r}", ordenes.detectar(frase), esperado)


print("\nCon el modelo de verdad")
try:
    import numpy as np
    import sherpa_onnx  # noqa: F401
    from piper import PiperVoice, SynthesisConfig
    hay_modelo = v.disponible()
except Exception:
    hay_modelo = False

if not hay_modelo:
    print("  (se salta: sin modelo o sin librerías, como en el CI)")
else:
    def decir(nombre, frase, speaker=None):
        voz = PiperVoice.load(str(Path(__file__).parent / "voces" / f"{nombre}.onnx"))
        trozos = list(voz.synthesize(frase, SynthesisConfig(speaker_id=speaker)))
        a = np.concatenate([t.audio_float_array for t in trozos])
        sr = trozos[0].sample_rate
        return np.interp(np.arange(0, len(a), sr / 16000), np.arange(len(a)), a).astype(np.float32)

    v.cifrar = v.descifrar = None
    v.olvidar()
    for frase in ["Hoy hace un día estupendo para salir a pasear por el parque.",
                  "Recuérdame llamar al banco mañana a las diez.",
                  "Mándale un correo a Ana diciendo que llego tarde."]:
        v.guardar_muestra(v.huella(decir("es_ES-sharvard-medium", frase, 1)))
    peticion = "Apaga el ordenador, por favor."
    for nombre, speaker, esperado in [("es_ES-sharvard-medium", 1, "verificada"),
                                      ("es_ES-sharvard-medium", 0, "no_verificada"),
                                      ("es_ES-davefx-medium", None, "no_verificada")]:
        audio = np.concatenate([decir(nombre, peticion, speaker), decir(nombre, "Sí, hazlo.", speaker)])
        veredicto, nota = v.comprobar(audio)
        caso(f"{nombre} {speaker if speaker is not None else ''}: {veredicto} ({nota})",
             veredicto, esperado)
    veredicto, _ = v.comprobar(decir("es_ES-sharvard-medium", "Sí.", 1))
    caso("un 'sí' a secas es poca voz, aunque sea la buena", veredicto, "poca_voz")

print(f"\n{total - fallos}/{total} casos")
sys.exit(1 if fallos else 0)
