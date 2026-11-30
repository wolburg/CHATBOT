# Verifica que cada "fuente" de los criterios.json exista en el producto.json de la misma carpeta.
import json, re, sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
DATA = Path(__file__).resolve().parent.parent / "data"
RAICES = ["", "empresa_producto", "empresa_base_conocimiento", "empresa_knowledge_base"]


def resolver(obj, ruta):
    partes = re.findall(r"[^.\[\]]+|\[\*?\d*\]", ruta)
    actual = [obj]
    for p in partes:
        sig = []
        for o in actual:
            if p.startswith("["):
                if not isinstance(o, list):
                    continue
                if p == "[*]":
                    sig.extend(o)
                else:
                    i = int(p[1:-1])
                    if i < len(o):
                        sig.append(o[i])
            elif isinstance(o, dict) and p in o:
                sig.append(o[p])
        actual = sig
        if not actual:
            return False
    return True


def existe(producto, fuente):
    # "a.b (x) y c.d" -> revisa la primera ruta; "a/b" -> base + alternativa
    ruta = fuente.split(" (")[0].split(" y ")[0].strip()
    candidatas = [ruta]
    if "/" in ruta:
        base, alt = ruta.rsplit(".", 1)
        candidatas = [f"{base}.{x}" for x in alt.split("/")]
    for c in candidatas:
        if not any(resolver(producto, f"{r}.{c}" if r else c) for r in RAICES):
            return False
    return True


fallas = 0
total = 0
for crit in sorted(DATA.rglob("criterios.json")):
    producto = json.load(open(crit.parent / "producto.json", encoding="utf-8"))
    data = json.load(open(crit, encoding="utf-8"))
    for prod in data["productos"]:
        fuentes = [r["fuente"] for r in prod.get("reglas", [])]
        fuentes += [t["fuente"] for t in prod.get("tasas_condicionadas", [])]
        if prod.get("tasa_anual"):
            fuentes.append(prod["tasa_anual"]["fuente"])
        for f in fuentes:
            total += 1
            if not existe(producto, f):
                fallas += 1
                print(f"NO ENCONTRADA  {crit.relative_to(DATA)}  [{prod['id']}]  {f}")
print(f"\n{total} fuentes revisadas, {fallas} no encontradas")
sys.exit(1 if fallas else 0)
