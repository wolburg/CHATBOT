# Verifica que cada cifra de los criterios.json (la que usa el motor para decidir) aparezca en el
# producto.pdf de la misma carpeta, que es el documento que respalda el dato.
#
#   python pruebas/verificar_pdf.py            -> resumen en pantalla
#   python pruebas/verificar_pdf.py --todo     -> muestra también las cifras confirmadas
#
# Genera pruebas/reporte_pdf.csv (ábrelo en Excel) con: aliado, regla, valor, estado, página y fragmento del PDF.
# Estados:
#   OK          la cifra aparece en el PDF con su unidad (ej. "24 meses", "$20 MDP", "9.25%")
#   REVISAR     el número aparece pero sin su unidad; puede ser coincidencia, confirmar a mano
#   NO_ESTA     la cifra no aparece en el PDF: revisar contra el documento del aliado
#   CONFIRMADO  no está en el PDF pero EMPRESA la confirmó (pruebas/confirmados_pdf.json)
# Corre solo en tu computadora; no se sube ni afecta la velocidad del chat.
import csv, json, re, sys, unicodedata
from pathlib import Path

import fitz  # PyMuPDF

sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parent
DATA = BASE.parent / "data"
VER_TODO = "--todo" in sys.argv

DINERO = {"monto", "monto_usd", "ventas_anuales", "ingreso_mensual", "valor_inmueble", "ventas_plataforma",
          "ventas_tpv", "importaciones_anuales_usd", "facturacion_mensual", "valor_activo"}
PORCENTAJE = {"aforo_pct", "enganche_pct", "pct_gobierno"}
MESES = {"antiguedad_meses", "antiguedad_tpv_meses", "plazo_meses", "meses_buro"}
ANIOS = {"antiguedad_local_anios", "anios_importando", "antiguedad_vehiculo", "antiguedad_activo", "plazo_anios", "edad", "edad_mas_plazo"}
DIAS = {"plazo_facturas_dias"}
VECES = {"monto_vs_ventas_tpv"}


def normalizar(t):
    t = unicodedata.normalize("NFKD", t)
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("�", "")
    t = re.sub(r"\s+", " ", t)
    return re.sub(r"pagina \d+", "pagina", t)  # el número de página no cuenta como dato


def fmt(n):
    """Representaciones de un número: 9.25 -> 9.25, 9,25 ; 20000000 -> 20000000, 20,000,000"""
    n = float(n)
    out = set()
    if n == int(n):
        i = int(n)
        out |= {str(i), f"{i:,}", f"{i:,}".replace(",", "."), f"{i}.0", f"{i}.00"}
    else:
        s = f"{n:.4f}".rstrip("0").rstrip(".")
        out |= {s, s.replace(".", ",")}
        if len(s.split(".")[1]) == 1:  # 9.5 -> 9.50
            out |= {s + "0", (s + "0").replace(".", ",")}
    return out


def variantes(campo, valor):
    """Lista de (patrón, con_unidad). Primero las que incluyen unidad."""
    v = float(valor)
    fuertes, nums = [], set(fmt(v))
    if campo in DINERO or campo == "_tasa_monto":
        if v >= 1_000_000:
            for m in fmt(v / 1_000_000):
                fuertes += [rf"{m} ?(?:mdp|mdd|mm|millones?|mill|m\b|mxn)", rf"\$ ?{m} ?m"]
            nums |= fmt(v / 1_000_000)
        if v >= 1_000:
            for k in fmt(v / 1_000):
                fuertes += [rf"{k} ?(?:mil\b|k\b)"]
        for n in fmt(v):
            fuertes += [rf"\$ ?{n}", rf"{n} ?(?:mxn|pesos|usd|dolares)"]
    elif campo in PORCENTAJE or campo == "_tasa":
        for n in fmt(v):
            fuertes += [rf"{n} ?%", rf"{n} ?por ?ciento"]
        if campo == "_tasa":  # tasa anual guardada como mensual x 12 (ej. 1.74% mensual = 20.88% anual)
            for n in fmt(round(v / 12, 4)):
                fuertes += [rf"{n} ?%[^.]{{0,40}}mensual", rf"{n} ?%? ?(?:-|–|a) ?[\d.]+ ?% ?mensual",
                            rf"[\d.]+ ?%? ?(?:-|–|a) ?{n} ?% ?mensual", rf"mensual[^.]{{0,25}}{n} ?%"]
        if campo in PORCENTAJE and v <= 100:
            fuertes += [rf"0?[.,]{int(v):02d}\b"] if v == int(v) and v >= 10 else []
    elif campo in MESES:
        for n in fmt(v):
            fuertes += [rf"{n} ?(?:meses|mes\b|m\b)"]
        if v % 12 == 0:
            for a in fmt(v / 12):
                fuertes += [rf"{a} ?(?:anos?|anio|years?)"]
    elif campo in ANIOS:
        if v != int(v):  # 69.9167 -> "69 anos 11 meses"
            a, m = int(v), round((v - int(v)) * 12)
            fuertes += [rf"{a} ?anos? ?(?:y )?{m} ?meses"]
        for n in fmt(v):
            fuertes += [rf"{n} ?(?:anos?|anio)", rf"{n} ?(?:a|-|–) ?\d+ ?anos", rf"\d+ ?(?:a|-|–) ?{n} ?anos"]
        if campo in {"antiguedad_local_anios", "anios_importando", "plazo_anios"}:
            for m in fmt(v * 12):
                fuertes += [rf"{m} ?meses"]
    elif campo in DIAS:
        for n in fmt(v):
            fuertes += [rf"{n} ?dias", rf"{n} ?(?:a|-|–) ?\d+ ?dias", rf"\d+ ?(?:a|-|–) ?{n} ?dias"]
    elif campo in VECES:
        for n in fmt(v):
            fuertes += [rf"{n} ?(?:x|veces)"]
        if v < 1:
            fuertes += [rf"{p} ?%" for p in fmt(v * 100)]
    else:
        for n in fmt(v):
            fuertes += [rf"{n} ?(?:%|meses|anos?|mdp|veces)"]
    return fuertes, nums


# Un porcentaje seguido de estas palabras no es una tasa de interés (ej. "10% del valor", "20% de enganche")
NO_ES_TASA = re.compile(r" ?(?:del |de (?:enganche|comision|apertura|aforo|descuento|la |el |los |las )|enganche|aforo"
                        r"|de los|anticipo|del monto|del valor)")


def buscar(paginas, patrones, es_tasa=False):
    for num_pag, txt in paginas:
        for p in patrones:
            for m in re.finditer(rf"(?<![\d.,]){p}", txt):
                if es_tasa:
                    if NO_ES_TASA.match(txt, m.end()):
                        continue
                    cerca = txt[max(0, m.start() - 600):m.end() + 300]
                    en_tabla = len(re.findall(r"\d+\.\d\d ?%", txt[max(0, m.start() - 80):m.end() + 80])) >= 3
                    if "tasa" not in cerca and not en_tabla:  # dentro de una tabla de tasas sí cuenta
                        continue
                a, b = max(0, m.start() - 60), min(len(txt), m.end() + 60)
                return num_pag, txt[a:b].strip()
    return None


def verificar(paginas, campo, valor):
    fuertes, nums = variantes(campo, valor)
    r = buscar(paginas, fuertes, es_tasa=(campo == "_tasa"))
    if r:
        return "OK", r
    if campo == "_tasa":  # tasa variable calculada: TIIE + puntos (ej. TIIE ~7.25% + 7.15 = 14.40%)
        for num_pag, txt in paginas:
            tiie = [float(x) for x in re.findall(r"tiie[^.\d]{0,15}~ ?(\d+\.\d+) ?%", txt)]
            spread = [(float(m.group(1)), m) for m in re.finditer(r"tiie ?\+ ?(\d+(?:\.\d+)?)", txt)]
            for t in tiie:
                for s, m in spread:
                    if abs(t + s - float(valor)) < 0.005:
                        frag = txt[max(0, m.start() - 40):m.end() + 60].strip()
                        return "OK", (num_pag, f"[calculada: TIIE {t}% + {s}] {frag}")
    r = buscar(paginas, [rf"{re.escape(n)}(?![\d])" for n in sorted(nums, key=len, reverse=True)])
    if r:
        return "REVISAR", r
    return "NO_ESTA", (None, "")


def cifras(prod):
    """(regla, campo, valor) numéricos de un producto de criterios.json"""
    for r in prod.get("reglas", []):
        v = r.get("valor")
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            yield r.get("texto") or f"{r['campo']} {r['op']} {v}", r["campo"], v
    for t in prod.get("tasas_condicionadas", []):
        yield f"Tasa condicionada {t['tasa']}%", "_tasa", t["tasa"]
        for c in t.get("si", []):
            v = c.get("valor")
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                yield f"Condición de tasa {t['tasa']}%: {c['campo']} {c['op']} {v}", c["campo"], v
    ta = prod.get("tasa_anual")
    if isinstance(ta, dict):
        for k in ("min", "max", "valor", "tasa"):
            v = ta.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                yield f"Tasa anual ({k}) {v}%", "_tasa", v


CONFIRMADOS = {(c["aliado"], c["campo"], float(c["valor"]))
               for c in json.load(open(BASE / "confirmados_pdf.json", encoding="utf-8"))["confirmados"]}
filas, cuenta = [], {"OK": 0, "REVISAR": 0, "NO_ESTA": 0, "CONFIRMADO": 0}
sin_pdf = []
for crit in sorted(DATA.rglob("criterios.json")):
    carpeta = crit.parent
    pdf = carpeta / "producto.pdf"
    if not pdf.exists():
        sin_pdf.append(str(carpeta.relative_to(DATA)))
        continue
    with fitz.open(pdf) as doc:
        paginas = [(i + 1, normalizar(p.get_text())) for i, p in enumerate(doc)]
    data = json.load(open(crit, encoding="utf-8"))
    vistos = set()
    for prod in data["productos"]:
        for texto, campo, valor in cifras(prod):
            clave = (prod["id"], campo, valor)
            if clave in vistos:
                continue
            vistos.add(clave)
            estado, (pag, frag) = verificar(paginas, campo, valor)
            aliado = str(carpeta.relative_to(DATA)).replace("\\", "/")
            if estado != "OK" and (aliado, campo, float(valor)) in CONFIRMADOS:
                estado = "CONFIRMADO"
            cuenta[estado] += 1
            filas.append([aliado, prod["id"], texto, campo, valor, estado, pag or "", frag])
            if estado not in ("OK", "CONFIRMADO") or VER_TODO:
                print(f"{estado:8} {aliado:32} [{prod['id']}] {texto}")
                if frag:
                    print(f"{'':9}pág. {pag}: …{frag}…")

with open(BASE / "reporte_pdf.csv", "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["aliado", "producto", "regla", "campo", "valor", "estado", "pagina_pdf", "fragmento_pdf"])
    w.writerows(filas)

for s in sin_pdf:
    print(f"SIN PDF  {s}")
total = sum(cuenta.values())
print(f"\n{total} cifras revisadas: {cuenta['OK']} OK, {cuenta['CONFIRMADO']} confirmadas por EMPRESA, {cuenta['REVISAR']} a revisar, {cuenta['NO_ESTA']} no están en el PDF")
print(f"Detalle completo: {BASE / 'reporte_pdf.csv'}")
sys.exit(1 if cuenta["NO_ESTA"] else 0)
