# Auditor de cifras: revisa que cada número de la respuesta del modelo (tasas, montos, plazos, comisiones)
# exista en lo que el modelo tuvo enfrente: los documentos recuperados, la decisión del motor y la ficha.
#
# Solo usa expresiones regulares: tarda milisegundos y no llama a ninguna API.
#
#   resultado = auditar(respuesta, evidencia)
#   resultado["sin_respaldo"] -> cifras que no aparecen en ninguna fuente
#   anotar(respuesta, resultado) -> agrega el bloque "VERIFICACIÓN DE CIFRAS" al final
import re
import unicodedata

TOL_PCT = 0.006      # 9.25% vs 9.25 (redondeos de 2 decimales)
TOL_REL = 0.005      # montos: 0.5% de diferencia por redondeo ($1.5 MDP vs $1,500,000)

_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = t.replace("–", "-").replace("—", "-").replace(" ", " ").replace("\xa0", " ")
    t = re.sub(r"(\d),(\d{1,2})(?!\d)", r"\1.\2", t)  # 9,25% -> 9.25%
    return re.sub(r"[ \t]+", " ", t)


def _f(s: str) -> float:
    return float(s.replace(",", ""))


MULT = {"mdp": 1e6, "mdd": 1e6, "millones": 1e6, "millon": 1e6, "mill": 1e6, "mm": 1e6, "m": 1e6,
        "mil": 1e3, "k": 1e3}

RE_RANGO_PCT = re.compile(rf"({_NUM}) ?%? ?(?:-|a|y|al) ?({_NUM}) ?%")
RE_PCT = re.compile(rf"(?<![\d.])({_NUM}) ?%")
RE_DINERO = re.compile(rf"(?:\$ ?({_NUM}) ?(mdp|mdd|millones|millon|mill|mm|mil|k|m)?\b(?: ?(?:de )?(?:pesos|mxn|usd|dolares))?)"
                       rf"|(?<![\d.$])({_NUM}) ?(mdp|mdd|millones de pesos|millones|mil pesos|mxn|usd|dolares|pesos)\b")
RE_PLAZO = re.compile(rf"(?<![\d.])({_NUM}) ?(meses|mes|anos|ano)\b")
RE_VECES = re.compile(rf"(?<![\d.])({_NUM}) ?(?:x|veces)\b")


def _dinero(m) -> float:
    if m.group(1):
        v, suf = _f(m.group(1)), (m.group(2) or "")
    else:
        v, suf = _f(m.group(3)), m.group(4)
    suf = suf.split()[0] if suf else ""
    if suf in ("millones", "mdp", "mdd", "millon", "mill", "mm", "m"):
        return v * 1e6
    if suf in ("mil", "k"):
        return v * 1e3
    return v


def extraer(texto: str) -> list:
    """Cifras de un texto: [{'tipo','valor','texto','frase'}]. Tipos: pct, dinero, meses, veces."""
    t = _norm(texto)
    out, ocupado = [], []

    def libre(a, b):
        return all(b <= x or a >= y for x, y in ocupado)

    def add(tipo, valor, m, a=None, b=None):
        a, b = (m.start() if a is None else a), (m.end() if b is None else b)
        ocupado.append((a, b))
        ini = max(t.rfind("\n", 0, a), t.rfind(". ", 0, a)) + 1
        fin = min([x for x in (t.find("\n", b), t.find(". ", b)) if x != -1] or [len(t)])
        out.append({"tipo": tipo, "valor": valor, "texto": t[a:b].strip(), "frase": t[ini:fin].strip(),
                    "linea": t.count(chr(10), 0, a)})

    for m in RE_RANGO_PCT.finditer(t):
        add("pct", _f(m.group(1)), m, m.start(1), m.end(1))
        add("pct", _f(m.group(2)), m, m.start(2), m.end())
    for m in RE_PCT.finditer(t):
        if libre(m.start(), m.end()):
            add("pct", _f(m.group(1)), m)
    for m in RE_DINERO.finditer(t):
        if libre(m.start(), m.end()):
            add("dinero", _dinero(m), m)
    for m in RE_PLAZO.finditer(t):
        if libre(m.start(), m.end()):
            v = _f(m.group(1))
            add("meses", v * 12 if m.group(2).startswith("an") else v, m)
    for m in RE_VECES.finditer(t):
        if libre(m.start(), m.end()):
            add("veces", _f(m.group(1)), m)
    return out


# Números sin símbolo dentro de un JSON: la llave dice la unidad ("tasa": 10.9, "monto_minimo_mdp": 0.5)
RE_LLAVE = re.compile(rf'"([a-z0-9_]+)" ?: ?"?({_NUM})"?')


def _tipo_llave(llave: str):
    if re.search(r"tasa|pct|porcentaje|comision|aforo|enganche|rendimiento|spread|cat\b|iva", llave):
        return "pct", 1
    if re.search(r"mdp|millones", llave):
        return "dinero", 1e6
    if re.search(r"monto|ingreso|venta|valor|precio|minimo|maximo|importe|renta|costo|cargo|facturacion|linea", llave):
        return "dinero", 1
    if re.search(r"meses|plazo", llave):
        return "meses", 1
    if re.search(r"anios|anos|edad|antiguedad", llave):
        return "meses", 12
    if re.search(r"veces|multiplo", llave):
        return "veces", 1
    return None, 1


# Ficha y textos "Etiqueta: valor" sin símbolo ("Monto solicitado: 300,000", "Plazo deseado (años): 20")
RE_ETIQUETA = re.compile(rf"^[-* ]*([a-z¿?()/ _]+?) ?: ?\$? ?({_NUM}) ?(mdp|millones|mil|k|meses|anos|%)?(?![\d.,])", re.M)


def _indice(evidencia: str):
    """Valores disponibles en un texto, por tipo."""
    idx = {"pct": set(), "dinero": set(), "meses": set(), "veces": set()}
    t = _norm(evidencia)
    for c in extraer(evidencia):
        idx[c["tipo"]].add(c["valor"])
    for m in RE_LLAVE.finditer(t):
        tipo, factor = _tipo_llave(m.group(1))
        if tipo:
            idx[tipo].add(_f(m.group(2)) * factor)
    for m in RE_ETIQUETA.finditer(t):
        llave, v, suf = m.group(1), _f(m.group(2)), m.group(3) or ""
        if suf == "%":
            idx["pct"].add(v)
            continue
        if suf in ("meses", "anos"):
            idx["meses"].add(v * (12 if suf == "anos" else 1))
            continue
        tipo, factor = _tipo_llave(llave.replace(" ", "_"))
        if "anos" in llave and tipo == "meses":
            factor = 12
        if tipo:
            idx[tipo].add(v * (MULT.get(suf, 1) if tipo == "dinero" else factor))
    # "edad 21 a 68 anos", "plazo 5-20 anos": el primer número de un rango no lleva unidad
    for m in re.finditer(rf"({_NUM}) ?(?:-|a) ?({_NUM}) ?(anos|meses)\b", t):
        idx["meses"].add(_f(m.group(1)) * (12 if m.group(3) == "anos" else 1))
    for m in re.finditer(rf"\$ ?({_NUM}) ?(k|m|mil|mdp)? ?(?:-|a) ?\$? ?({_NUM}) ?(k|m|mil|mdp|millones)", t):
        idx["dinero"].add(_f(m.group(1)) * MULT.get(m.group(2) or m.group(4), 1))
    # tasas que el documento da como MENSUALES (solo estas pueden convertirse x12 a anual)
    idx["pct_mensual"] = set()
    for m in RE_PCT.finditer(t):
        alrededor = t[max(0, m.start() - 40):m.end() + 40]
        if "mensual" in alrededor:
            idx["pct_mensual"].add(_f(m.group(1)))
    for m in RE_RANGO_PCT.finditer(t):
        if "mensual" in t[m.end():m.end() + 40]:
            idx["pct_mensual"] |= {_f(m.group(1)), _f(m.group(2))}
    return idx


def _cerca(v, conjunto, tol_abs=0.0, tol_rel=0.0):
    return any(abs(v - x) <= max(tol_abs, tol_rel * abs(x)) for x in conjunto)


def _respaldo(c, idx, idx_calc=None):
    """Devuelve (estado, como). estado: 'ok', 'calculada' o None."""
    v, tipo = c["valor"], c["tipo"]
    if tipo == "pct":
        if _cerca(v, idx["pct"], TOL_PCT):
            return "ok", "aparece en las fuentes"
        # 20.88% anual = 1.74% mensual x 12: solo si la fuente dice que esa tasa es mensual
        if _cerca(v / 12, idx.get("pct_mensual", set()), TOL_PCT):
            return "calculada", "tasa mensual de las fuentes x 12"
        if "mensual" in c["frase"] and _cerca(v * 12, idx["pct"], 0.05):
            return "calculada", "tasa anual de las fuentes / 12"
        return None, ""
    if tipo == "dinero":
        if _cerca(v, idx["dinero"], 0.5, TOL_REL):
            return "ok", "aparece en las fuentes"
        # cálculos simples con montos y % del caso (enganche, comisión) o diferencia de dos montos
        calc = idx_calc or idx
        montos = sorted(calc["dinero"])[:300]
        pcts = sorted(calc["pct"])[:300]
        for a in montos:
            for p in pcts:
                if abs(a * p / 100 - v) <= max(1, TOL_REL * v):
                    return "calculada", f"{p:g}% de ${a:,.0f}"
                if p < 100 and abs(a * (100 - p) / 100 - v) <= max(1, TOL_REL * v):
                    return "calculada", f"${a:,.0f} menos {p:g}%"
            for b in montos:
                if b < a and abs((a - b) - v) <= max(1, TOL_REL * v):
                    return "calculada", f"${a:,.0f} - ${b:,.0f}"
        return None, ""
    if tipo in ("meses", "veces"):
        if _cerca(v, idx[tipo], 0.01):
            return "ok", "aparece en las fuentes"
        return None, ""
    return None, ""


# Bloques de la evidencia: cada fragmento del RAG empieza con [Aliado: X | Archivo: ...].
# Lo que no está dentro de un fragmento (ficha, decisión del motor, memoria) es "general".
_FIN_BLOQUE = re.compile(r"\n(?=(?:=== decision|resumen del producto:|memoria de la conversacion|contexto ventas"
                         r"|guia comercial:|solicitud del asesor:|reglas / perfilamiento|catalogo \(csvs\)))")
_MARCA = re.compile(r"\[aliado: ?([^|\]]+?) ?(?:\||\])")


def _bloques(evidencia: str) -> dict:
    t = _norm(evidencia)
    marcas = list(_MARCA.finditer(t))
    if not marcas:
        return {"general": t}
    bloques = {"general": [t[:marcas[0].start()]]}
    for i, m in enumerate(marcas):
        fin = marcas[i + 1].start() if i + 1 < len(marcas) else len(t)
        trozo = t[m.start():fin]
        corte = _FIN_BLOQUE.search(trozo)
        if corte:  # lo que sigue al fragmento (decisión, ficha...) es general
            bloques["general"].append(trozo[corte.start():])
            trozo = trozo[:corte.start()]
        bloques.setdefault(m.group(1).strip(), []).append(trozo)
    return {k: "\n".join(v) for k, v in bloques.items()}


_GENERICAS = {"banco", "credito", "grupo", "financiero", "mexico", "institucion", "hipotecario", "hay", "del",
              "simple", "revolvente", "automotriz", "hipoteca", "producto", "tasa", "para", "con", "anual"}


def _palabras(t: str) -> set:
    return {p for p in re.split(r"[\s()/\-.,:;|—]+", _norm(t)) if len(p) >= 3 and p not in _GENERICAS}


def _mismo(a: str, b: str) -> bool:
    """'hsbc mexico' ~ 'hsbc'; 'credimovil (gpi)' ~ 'gpi'. Ignora palabras genéricas."""
    return bool(_palabras(a) & _palabras(b))


_SECCION = re.compile(r"^[-* ]*(alternativa|condiciones clave|por que si|check final|recomendaciones|listo empresaciano"
                      r"|resumen del producto|cuadro comparativo|logica de recomendacion|verificacion de cifras)\b")


def _aliado_por_linea(respuesta: str, principal: str, alternativa: str, nombres: list) -> dict:
    """Qué aliado describe cada línea: el que se nombra en la línea, o el de su sección (ALTERNATIVA o principal)."""
    actual, out = principal, {}
    for i, linea in enumerate(_norm(respuesta).split("\n")):
        s = _SECCION.match(linea)
        if s:
            actual = alternativa if (s.group(1) == "alternativa" and alternativa) else principal
        nombrados = [n for n in nombres if _mismo(n, linea)]
        out[i] = nombrados[0] if len(nombrados) == 1 else actual
    return out


# Cifras que no son datos del producto (formato del propio veredicto)
_IGNORAR_FRASE = re.compile(r"(?:\(\d-\d bullets?\)|\(\d\)$|^frase de cierre)")


def auditar(respuesta: str, evidencia: str, principal: str = "", alternativa: str = "") -> dict:
    """principal/alternativa: nombres de los aliados que eligió el motor. Si se dan, además de revisar que la cifra
    exista, revisa que sea del aliado correcto (una tasa de Afirme puesta como de Banamex se marca)."""
    bloques = _bloques(evidencia)
    idx_todo = _indice(evidencia)
    por_bloque = {k: _indice(v) for k, v in bloques.items()}
    # Cálculos (enganche = % del valor, monto - enganche) solo con los datos del caso: ficha y decisión del motor
    idx_calc = por_bloque.get("general", idx_todo)
    nombres = [k for k in bloques if k != "general"]
    lineas = _aliado_por_linea(respuesta, principal, alternativa, nombres) if principal and nombres else {}

    ok, calculadas, sin, otro = [], [], [], []
    vistos = set()
    for c in extraer(respuesta):
        clave = (c["tipo"], round(c["valor"], 4), c["frase"])
        if clave in vistos or _IGNORAR_FRASE.search(c["frase"]):
            continue
        vistos.add(clave)
        estado, como = _respaldo(c, idx_todo, idx_calc)
        aliado = lineas.get(c["linea"], "")
        if estado and aliado:
            propios = [k for k in nombres if _mismo(k, aliado)]
            if propios:  # ¿está en la ficha/decisión o en los documentos de ESE aliado?
                if not any(_respaldo(c, por_bloque[k], idx_calc)[0] for k in propios + ["general"]):
                    duenos = [k for k in nombres if k not in propios and _respaldo(c, por_bloque[k], idx_calc)[0]]
                    c["como"] = f"la cifra es de {', '.join(duenos)}, no de {aliado}" if duenos else ""
                    otro.append(c)
                    continue
        c["como"] = como
        (ok if estado == "ok" else calculadas if estado == "calculada" else sin).append(c)
    total = len(ok) + len(calculadas) + len(sin) + len(otro)
    return {"total": total, "ok": ok, "calculadas": calculadas, "sin_respaldo": sin, "otro_aliado": otro}


def anotar(respuesta: str, resultado: dict) -> str:
    """Agrega al final de la respuesta un bloque visible para el asesor."""
    if not resultado["total"]:
        return respuesta
    sin, otro = resultado["sin_respaldo"], resultado.get("otro_aliado", [])
    originales = respuesta.split("\n")

    def linea_de(c):  # la línea tal como la escribió el modelo (con acentos y mayúsculas)
        i = c.get("linea", -1)
        txt = originales[i] if 0 <= i < len(originales) else c["frase"]
        return txt.strip().lstrip("-* ").strip()[:140]

    lineas = ["", "VERIFICACIÓN DE CIFRAS"]
    if not sin and not otro:
        lineas.append(f"- Las {resultado['total']} cifras de esta respuesta aparecen en los documentos del aliado o en la ficha.")
    if sin:
        lineas.append(f"- {len(sin)} de {resultado['total']} cifras NO aparecen en los documentos; confírmalas antes de darlas al cliente:")
        for c in sin[:8]:
            lineas.append(f"- ⚠️ {c['texto']} → en: {linea_de(c)}")
    if otro:
        lineas.append(f"- {len(otro)} cifra(s) parecen ser de OTRO aliado:")
        for c in otro[:8]:
            lineas.append(f"- ⚠️ {c['texto']} ({c['como'] or 'no aparece en los documentos de este aliado'}) → en: {linea_de(c)}")
    if resultado["calculadas"]:
        lineas.append(f"- {len(resultado['calculadas'])} cifra(s) son cálculos a partir de los documentos (ej. % de un monto); revisa la operación.")
    return respuesta.rstrip() + "\n" + "\n".join(lineas) + "\n"
