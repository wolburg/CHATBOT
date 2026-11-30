# Simulación con el modelo REAL: corre los casos de correr_pruebas.py por el flujo completo del chat (run_chat)
# y audita cada respuesta. Consume créditos de OpenAI (igual que hacer esas consultas en el chat).
#
# Requisitos (solo en tu computadora, NO subir):
#   archivo .env en la carpeta v2 con:   OPENAI_API_KEY=sk-...
#
#   python pruebas/simular_con_modelo.py            -> todos los casos de crédito
#   python pruebas/simular_con_modelo.py 5          -> solo los primeros 5
#
# Genera pruebas/reporte_modelo.csv con: caso, institución esperada vs. la del modelo y cada cifra marcada.
import contextlib, csv, io, os, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parent
RAIZ = BASE.parent
os.chdir(RAIZ)
sys.path.insert(0, str(RAIZ))
os.environ.setdefault("ARQIA_USUARIOS", "prueba:prueba")

from dotenv import load_dotenv  # noqa: E402
load_dotenv(RAIZ / ".env")
if not os.getenv("OPENAI_API_KEY"):
    sys.exit("Falta OPENAI_API_KEY en v2/.env")

import gradio as gr  # noqa: E402
_init = gr.Blocks.__init__
def _init_compatible(self, *a, css=None, **k):  # el gradio local puede ser distinto al del Space
    try:
        _init(self, *a, css=css, **k)
    except TypeError:
        _init(self, *a, **k)
gr.Blocks.__init__ = _init_compatible

with contextlib.redirect_stdout(io.StringIO()):
    import app  # noqa: E402
import auditor, motor  # noqa: E402

# Casos de correr_pruebas.py
ns = {"__name__": "casos"}
fuente = (BASE / "correr_pruebas.py").read_text(encoding="utf-8")
fuente = fuente.split("for nombre, texto, esp_principal, esp_alt in CASOS_CREDITO")[0]
fuente = fuente.replace("sys.stdout.reconfigure", "(lambda **k: None) or sys.stdout.reconfigure")
with contextlib.redirect_stdout(io.StringIO()):
    exec(compile(fuente, "correr_pruebas.py", "exec"), ns)
casos = ns["CASOS_CREDITO"]
if len(sys.argv) > 1:
    casos = casos[: int(sys.argv[1])]

# Captura la auditoría que hace run_chat
capturas = []
_auditar = auditor.auditar
def _auditar_y_guardar(*a, **k):
    r = _auditar(*a, **k)
    capturas.append(r)
    return r
auditor.auditar = _auditar_y_guardar

filas, resumen = [], {"casos": 0, "inst_ok": 0, "limpias": 0, "cifras": 0, "sin_respaldo": 0, "otro_aliado": 0}
for nombre, ficha, esperado, _alt in casos:
    subtipo = ficha.split("\n")[0].split(":", 1)[1].strip()
    capturas.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        salida = app.run_chat("Crédito", subtipo, ficha, app.reset_memory(), None)
    mem = salida[4]
    raw = mem.get("last_response_raw", "")
    inst = app.extract_institucion_from_response(raw)
    inst_ok = (esperado is None and "no elegible" in raw.lower()) or (esperado and esperado.lower() in inst.lower())
    a = capturas[-1] if capturas else {"total": 0, "sin_respaldo": [], "otro_aliado": []}
    resumen["casos"] += 1
    resumen["inst_ok"] += bool(inst_ok)
    resumen["cifras"] += a["total"]
    resumen["sin_respaldo"] += len(a["sin_respaldo"])
    resumen["otro_aliado"] += len(a["otro_aliado"])
    resumen["limpias"] += not (a["sin_respaldo"] or a["otro_aliado"])
    print(f"{'OK ' if inst_ok else 'X  '} {nombre[:70]}")
    print(f"     institución: {inst or '(vacía)'} | esperada: {esperado or 'no elegible'} | "
          f"cifras: {a['total']}, sin respaldo: {len(a['sin_respaldo'])}, de otro aliado: {len(a['otro_aliado'])}")
    for c in a["sin_respaldo"] + a["otro_aliado"]:
        print(f"     ⚠️ {c['texto']}  en: {c['frase'][:110]}")
        filas.append([nombre, esperado or "no elegible", inst, c["texto"], c.get("como", ""), c["frase"]])
    if not (a["sin_respaldo"] or a["otro_aliado"]):
        filas.append([nombre, esperado or "no elegible", inst, "", "todas las cifras con respaldo", ""])

with open(BASE / "reporte_modelo.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["caso", "institucion_esperada", "institucion_modelo", "cifra_marcada", "detalle", "frase"])
    w.writerows(filas)

r = resumen
print(f"\n{r['casos']} casos | institución correcta: {r['inst_ok']}/{r['casos']} | "
      f"respuestas sin cifras dudosas: {r['limpias']}/{r['casos']}")
print(f"{r['cifras']} cifras revisadas | sin respaldo: {r['sin_respaldo']} | de otro aliado: {r['otro_aliado']}")
print(f"Detalle: {BASE / 'reporte_modelo.csv'}")
