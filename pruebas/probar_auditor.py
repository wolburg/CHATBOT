# Simulación del auditor de cifras sin llamar a OpenAI.
#
# Para cada caso de crédito de correr_pruebas.py:
#   1. Arma la misma evidencia que ve el modelo: ficha + decisión del motor + producto.json y PDF de los aliados elegidos.
#   2. Escribe una respuesta FIEL (todas sus cifras salen de los documentos) -> el auditor no debe marcar nada.
#   3. Escribe respuestas con UN error plantado (tasa alterada, monto inflado, plazo cambiado, comisión inventada)
#      -> el auditor debe marcar exactamente ese error.
#
#   python pruebas/probar_auditor.py
import io, json, random, re, sys, contextlib
from pathlib import Path

import fitz

sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parent
RAIZ = BASE.parent
sys.path.insert(0, str(RAIZ))
import motor, auditor  # noqa: E402

DATA = RAIZ / "data"

# Reutiliza los casos de correr_pruebas.py sin ejecutar sus verificaciones
ns = {"__name__": "casos", "__file__": str(BASE / "correr_pruebas.py")}
fuente = (BASE / "correr_pruebas.py").read_text(encoding="utf-8")
fuente = fuente.split("for nombre, texto, esp_principal, esp_alt in CASOS_CREDITO")[0].replace("sys.stdout.reconfigure", "(lambda **k: None) or sys.stdout.reconfigure")
with contextlib.redirect_stdout(io.StringIO()):
    exec(compile(fuente, "correr_pruebas.py", "exec"), ns)
CASOS = [(n, f) for n, f, p, a in ns["CASOS_CREDITO"] if p]


def evidencia_de(ficha, decision):
    """Mismo orden y etiquetas que arma app.py: fragmentos [Aliado: X | Archivo: ...], luego decisión y ficha."""
    partes = ["CONTEXTO PRODUCTO:"]
    for r in (decision["principal"], decision["alternativa"]):
        if not r:
            continue
        carpeta = Path(r["carpeta"])
        rel = carpeta.relative_to(DATA) if carpeta.is_absolute() else carpeta
        pj = carpeta / "producto.json"
        if pj.exists():
            partes.append(f"[Aliado: {r['institucion']} | Archivo: {rel}/producto.json]\n"
                          + json.dumps(json.load(open(pj, encoding="utf-8")), ensure_ascii=False, indent=2))
        pdf = carpeta / "producto.pdf"
        if pdf.exists():
            with fitz.open(pdf) as d:
                partes.append(f"[Aliado: {r['institucion']} | Archivo: {rel}/producto.pdf]\nFUENTE SOPORTE PDF:\n"
                              + "\n".join(p.get_text() for p in d))
    partes += [motor.texto_decision_credito(decision), f"SOLICITUD DEL ASESOR:\n{ficha}"]
    return "\n\n".join(partes)


def cifra_de_otro_aliado(decision, ev):
    """Una tasa que solo aparece en los documentos de la ALTERNATIVA (para plantarla como si fuera del principal)."""
    a, p = decision["alternativa"], decision["principal"]
    if not a or auditor._mismo(a["institucion"], p["institucion"]):
        return None
    bl = auditor._bloques(ev)
    de_a = [k for k in bl if k != "general" and auditor._mismo(k, a["institucion"])]
    de_p = [k for k in bl if k != "general" and auditor._mismo(k, p["institucion"])]
    if not de_a or not de_p:
        return None
    pcts_p = set().union(*(auditor._indice(bl[k])["pct"] for k in de_p)) | auditor._indice(bl["general"])["pct"]
    candidatas = sorted(v for k in de_a for v in auditor._indice(bl[k])["pct"]
                        if 5 <= v <= 60 and not auditor._cerca(v, pcts_p, 0.006))
    return candidatas[len(candidatas) // 2] if candidatas else None


def reglas_con_cifras(decision):
    """Textos de los criterios del aliado principal que traen cifra con unidad (ej. 'Monto mínimo $0.5 MDP')."""
    p = decision["principal"]
    crit = json.load(open(Path(DATA / p["carpeta"] if (DATA / p["carpeta"]).exists() else p["carpeta"]) / "criterios.json",
                          encoding="utf-8"))
    prod = next((x for x in crit["productos"] if x["nombre"] == p["producto"] or x["id"] == p.get("id")), crit["productos"][0])
    out = []
    for r in prod.get("reglas", []):
        t = r.get("texto", "")
        if isinstance(r.get("valor"), (int, float)) and not isinstance(r["valor"], bool) and auditor.extraer(t):
            out.append(t)
    return out


def respuesta_fiel(decision, ficha):
    p, a = decision["principal"], decision["alternativa"]
    c = motor.parse_ficha(ficha)
    lineas = [
        "Listo Empresaciano este es mi veredicto",
        f"- Institución: {p['institucion']}",
        f"- Producto recomendado: {p['producto']}",
        "",
        "CONDICIONES CLAVE",
        f"- Tasa: {p['tasa_txt']}",
    ]
    if c.get("monto"):
        lineas.append(f"- Monto solicitado por el cliente: ${c['monto']:,.0f}")
    lineas += [f"- {t}" for t in reglas_con_cifras(decision)[:5]]
    if a:
        lineas += ["", "ALTERNATIVA", f"- {a['institucion']} / {a['producto']}: tasa {a['tasa_txt']}"]
    lineas += ["", "RECOMENDACIONES DE CONVERSACIÓN", "- Tips de conversación (2-4 bullets):",
               "- Frase de cierre sugerida (1):"]
    return "\n".join(lineas)


def plantar(resp, tipo, rnd):
    """Cambia UNA cifra de la respuesta. Devuelve (respuesta_alterada, texto_del_error) o None si no aplica."""
    if tipo == "comision_inventada":
        return resp.replace("CONDICIONES CLAVE\n", "CONDICIONES CLAVE\n- Comisión por apertura: 4.85%\n", 1), "4.85%"
    patrones = {
        "tasa_alterada": r"(?<![\d.])(\d+\.\d+|\d+) ?%",
        "monto_inflado": r"\$ ?([\d,]+(?:\.\d+)?)",
        "plazo_cambiado": r"(?<![\d.])(\d+) (meses|años)",
    }
    ms = list(re.finditer(patrones[tipo], resp))
    if tipo == "monto_inflado":  # no tocar el monto del cliente: ese sí está en la ficha
        ms = [m for m in ms if "solicitado" not in resp[max(0, m.start() - 40):m.start()]]
    if not ms:
        return None
    m = rnd.choice(ms)
    v = float(m.group(1).replace(",", ""))
    if tipo == "tasa_alterada":
        nuevo = f"{v + 1.35:.2f}%"
    elif tipo == "monto_inflado":
        nuevo = f"${v * 3.7:,.0f}"
    else:
        nuevo = f"{int(v) + 7} {m.group(2)}"
    return resp[:m.start()] + nuevo + resp[m.end():], nuevo


rnd = random.Random(7)
fallas = []
stats = {"respuestas_fieles": 0, "fieles_limpias": 0, "errores_plantados": 0, "errores_detectados": 0, "coincidencias": 0}

for nombre, ficha in CASOS:
    decision = motor.decidir_credito(ficha, str(DATA))
    if not decision["principal"]:
        continue
    ev = evidencia_de(ficha, decision)
    fiel = respuesta_fiel(decision, ficha)
    nombres = (decision["principal"]["institucion"], (decision["alternativa"] or {}).get("institucion", ""))
    r = auditor.auditar(fiel, ev, *nombres)
    stats["respuestas_fieles"] += 1
    if r["sin_respaldo"] or r["otro_aliado"]:
        fallas.append(nombre)
        print(f"FALSA ALARMA  {nombre}")
        for c in r["sin_respaldo"] + r["otro_aliado"]:
            print(f"              marcó '{c['texto']}' en: {c['frase'][:120]}")
    else:
        stats["fieles_limpias"] += 1
        print(f"OK  fiel ({r['total']} cifras, todas con respaldo)  {nombre[:80]}")

    for tipo in ("tasa_alterada", "monto_inflado", "plazo_cambiado", "comision_inventada", "tasa_de_otro_aliado"):
        if tipo == "tasa_de_otro_aliado":
            v = cifra_de_otro_aliado(decision, ev)
            pl = (fiel.replace("CONDICIONES CLAVE\n", f"CONDICIONES CLAVE\n- Tasa preferencial: {v:g}%\n", 1),
                  f"{v:g}%") if v else None
        else:
            pl = plantar(fiel, tipo, rnd)
        if not pl:
            continue
        alterada, err = pl
        stats["errores_plantados"] += 1
        r2 = auditor.auditar(alterada, ev, *nombres)
        marcadas = [c["texto"] for c in r2["sin_respaldo"] + r2["otro_aliado"]]
        err_n = auditor._norm(err).replace(" ", "")
        if any(err_n.replace("$", "") in m.replace(" ", "").replace("$", "") or m.replace(" ", "") in err_n for m in marcadas):
            stats["errores_detectados"] += 1
            print(f"    OK  detectó {tipo:18} ({err})")
        else:
            # ¿La cifra plantada existe de verdad en los documentos de ese aliado (otro concepto, otro subproducto)?
            # Entonces no es detectable por diseño: el auditor garantiza que la cifra existe para ese aliado,
            # no que sea el dato correcto para esa línea. Se reporta aparte.
            pasadas = [c for c in r2["ok"] + r2["calculadas"]
                       if err_n.replace("$", "") in c["texto"].replace(" ", "").replace("$", "")]
            if pasadas:
                stats["coincidencias"] += 1
                print(f"    --  coincidencia {tipo:18} ({err}): ese número sí está en los documentos del aliado")
            else:
                fallas.append(f"{nombre} / {tipo}")
                print(f"    NO DETECTÓ {tipo:18} ({err})  marcadas={marcadas}")

print()
print(f"Respuestas fieles sin falsas alarmas: {stats['fieles_limpias']}/{stats['respuestas_fieles']}")
print(f"Errores plantados detectados:         {stats['errores_detectados']}/{stats['errores_plantados']}")
print(f"No detectables (el número sí existe para ese aliado, en otro concepto): {stats['coincidencias']}")
print("TODO OK" if not fallas else f"{len(fallas)} problema(s)")
sys.exit(1 if fallas else 0)
