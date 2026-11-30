"""TPV Card Not Present (CNP): clasificación de giro, ruta de afiliación y checklist.

No calcula comisiones: los documentos de Kushki CNP no traen tasas ni pisos.
Todo el contenido sale de data/tpv/card_not_present/kushki/{producto,giros}.json.
"""
import json
import re
import unicodedata
from pathlib import Path

CARPETA = ("tpv", "card_not_present", "kushki")
GUIA_URL = "https://kushki-partners-herramientas.web.app/guia-productos"
LINEA_GUIA = f"Guías de productos Kushki: {GUIA_URL}"


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFD", str(t or ""))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", t.lower()).strip()


def es_cnp(ficha: str) -> bool:
    """True si la ficha declara la modalidad Card Not Present."""
    for ln in (ficha or "").splitlines():
        k, _, v = ln.partition(":")
        if _norm(k).startswith("modalidad"):
            v = _norm(v)
            return "card not present" in v or "cnp" in v.split() or "no present" in v
    return False


def cargar(data_root: str):
    base = Path(data_root).joinpath(*CARPETA)
    with open(base / "producto.json", encoding="utf-8") as f:
        producto = json.load(f)
    with open(base / "giros.json", encoding="utf-8") as f:
        giros = json.load(f)
    return producto, giros


def _coincide(palabra: str, texto: str) -> bool:
    p = re.escape(_norm(palabra))
    if len(_norm(palabra)) <= 4:          # "bar" no debe coincidir con "barberia"
        return re.search(rf"(?<![a-z0-9]){p}(?:s|es)?(?![a-z0-9])", texto) is not None
    return re.search(rf"(?<![a-z0-9]){p}", texto) is not None


def clasificar_giro(giro: str, giros: dict) -> list:
    """Todas las líneas de la lista que coinciden, las prohibidas primero."""
    texto = _norm(giro)
    if not texto:
        return []
    hallados = []
    for g in giros["giros"]:
        claves = [k for k in g["palabras_clave"] if _coincide(k, texto)]
        if claves:
            hallados.append({**g, "coincidio_con": claves})
    hallados.sort(key=lambda g: 0 if g["estatus"] == "prohibido" else 1)
    return hallados


CAMPOS = [
    ("tipo de persona", "tipo_persona"),
    ("giro", "giro"),
    ("url", "url"), ("sitio web", "url"), ("pagina web", "url"),
    ("msi", "msi"), ("meses sin intereses", "msi"),
    ("integracion", "integracion"),
    ("tasa", "tasa"),
    ("ventas", "ventas"),
    ("nombre", "nombre"),
    ("cliente actual", "cliente_kushki"), ("ya es cliente", "cliente_kushki"),
]


def parse_ficha(ficha: str) -> dict:
    r = {c: "" for _, c in CAMPOS}
    for ln in (ficha or "").splitlines():
        k, sep, v = ln.partition(":")
        if not sep:
            continue
        kn, v = _norm(k), v.strip()
        for prefijo, campo in CAMPOS:
            if (kn.startswith(prefijo) or (campo == "msi" and re.search(r"(?<![a-z])msi(?![a-z])", kn))) and not r[campo]:
                r[campo] = v
                break
    return r


def escenario_integracion(valor: str) -> str:
    """'1' | '2' | '3' | '' según lo escrito en la ficha."""
    v = _norm(valor)
    if not v:
        return ""
    if "no integrad" in v or re.search(r"\b(opcion )?2\b", v):
        return "2"
    if "integrador" in v or re.search(r"\b(opcion )?3\b", v):
        return "3"
    if "integrad" in v or re.search(r"\b(opcion )?1\b", v):
        return "1"
    return ""


def _si_no(valor: str) -> str:
    v = _norm(valor)
    if v.startswith("si"):
        return "Sí"
    if v.startswith("no"):
        return "No"
    return ""


# ---------- Cuadro de tasa e ingreso (pisos presenciales de Kushki) ----------
def _num(texto: str):
    m = re.search(r"\d[\d,]*\.?\d*(\s*(?:mil|k)\b)?", str(texto or ""), re.I)
    if not m:
        return None
    n = float(re.sub(r"[^\d.]", "", m.group(0).replace(",", "")) or 0)
    return n * 1000 if m.group(1) else n


def _pct(x: float) -> str:
    """2 decimales, o 3 si hacen falta (0.025% no debe verse como 0.02%)."""
    s = f"{x:.3f}"
    return (s if not s.endswith("0") else s[:-1]) + "%"


def cargar_kushki_presencial(data_root: str):
    """Aliado Kushki del comparativo de TPV presencial (pisos por giro y fórmula EMPRESA)."""
    with open(Path(data_root) / "tpv" / "general" / "comparativo" / "producto.json", encoding="utf-8") as f:
        for a in json.load(f).get("aliados", []):
            if "kushki" in _norm(a.get("nombre", "")):
                return a
    return None


def fila_piso(giro: str, pisos: list):
    """(fila, exacta). Si el giro no se parece a ninguna fila, usa 'Otros' y lo avisa."""
    g = set(_norm(giro).split())
    mejor, pts = None, 0
    for fila in pisos:
        n = _norm(fila["giro"])
        s = 100 if n == _norm(giro) else 85 if (n in _norm(giro) or _norm(giro) in n) else 10 * sum(1 for a in g for b in n.split() if len(a) >= 4 and len(b) >= 4 and (a.startswith(b[:5]) or b.startswith(a[:5])))
        if s > pts:
            mejor, pts = fila, s
    if mejor:
        return mejor, True
    return next((f for f in pisos if _norm(f["giro"]) == "otros"), None), False


def mensaje_tarifas(d: dict) -> list:
    """Regla comercial: cliente que ya es de Kushki conserva sus tasas; si no, se negocian."""
    v = _si_no(d["cliente_kushki"])
    if v == "Sí":
        return ["Cliente actual de Kushki: se pueden respetar las tasas ya establecidas con Kushki. Captura en 'Tasa a ofrecer' la tasa vigente del comercio.", ""]
    if v == "No":
        return ["Cliente nuevo para Kushki: las tasas se deben negociar (sobre los pisos aprobados CNP).", ""]
    return ["Confirma si el comercio ya es cliente de Kushki: si lo es, se pueden respetar las tasas ya establecidas; si no, se deben negociar.", ""]


def cuadro_tasa(d: dict, data_root: str) -> list:
    """Líneas del cuadro con piso, % de comisión EMPRESA e ingreso. Nunca inventa datos faltantes."""
    tasa, ventas = _num(d["tasa"]), _num(d["ventas"])
    falta = [n for n, v in (("Tasa a ofrecer (%)", tasa), ("Ventas mensuales promedio", ventas)) if v is None]
    out = ["## Cuadro de tasa e ingreso (Kushki)"] + mensaje_tarifas(d)
    if falta:
        out.append("Para calcular el ingreso EMPRESA faltan: " + ", ".join(falta) + ".")
        return out + [""]
    try:
        k = cargar_kushki_presencial(data_root)
        fila, exacta = fila_piso(d["giro"], k["pisos_por_giro"]["giros"])
        piso = _num(fila["TC"])
    except Exception as e:
        return out + [f"No pude cargar los pisos de Kushki ({e}).", ""]
    if tasa < piso:
        out.append(f"La tasa ofrecida ({tasa:.2f}%) es menor al piso ({piso:.2f}%). EMPRESA debe cobrar por encima del piso.")
        return out + [""]
    pct = (tasa - piso) / 2.0   # fórmula del JSON de Kushki: (tasa cliente - piso del giro) / 2
    out += [f"Giro: {d['giro']} · Piso usado: {fila['giro']}" + ("" if exacta else " (el giro no coincide con la tabla; se usó 'Otros')"),
            f"Tasa que le cobran: {tasa:.2f}% · Ventas mensuales promedio: ${ventas:,.2f} MXN", "",
            "| Aliado | Piso (TC) | Tasa cliente | % de comisión | Ingreso EMPRESA | Costo terminal | Costo para el cliente |",
            "|---|---:|---:|---:|---:|---:|---:|",
            f"| Kushki | {piso:.2f}% | {tasa:.2f}% | {_pct(pct)} | ${ventas * pct / 100:,.2f} MXN | $0 | ${ventas * tasa / 100:,.2f} MXN |", "",
            "Fórmula: (tasa cliente - piso) / 2. Aviso: los documentos de CNP no traen pisos; el piso es el de Kushki TPV presencial (columna TC). "
            "Confirma los pisos aprobados CNP con Kushki antes de ofrecer la tasa.", ""]
    return out


def responder(ficha: str, data_root: str) -> str:
    try:
        prod, giros = cargar(data_root)
    except Exception as e:  # archivo ausente en el Space
        return f"No encontré los datos de TPV Card Not Present ({e})."

    d = parse_ficha(ficha)
    out = []

    # 1) Giro: va siempre primero
    coincidencias = clasificar_giro(d["giro"], giros)
    prohibidos = [g for g in coincidencias if g["estatus"] == "prohibido"]
    estatus = "prohibido" if prohibidos else ("restringido" if coincidencias else "")

    if estatus == "prohibido":
        out.append("## GIRO VETADO (PROHIBIDO) - NO SE PUEDE AFILIAR")
        out.append("Kushki no acepta este giro en ningún país (FORBIDDEN). No inicies afiliación ni envíes documentos.")
    elif estatus == "restringido":
        out.append("## GIRO RESTRINGIDO - REQUIERE VALIDACIÓN REFORZADA")
        out.append("No se rechaza de entrada (RESTRICTED), pero es giro de riesgo: Kushki lo evalúa con más rigor en el KYC y puede rechazarlo. "
                   "La lista no detalla las condiciones.")
    if estatus:
        for g in coincidencias:
            etiqueta = "Prohibido" if g["estatus"] == "prohibido" else "Restringido"
            nota = " (confirmar con Kushki: coincide solo con el nombre del grupo de riesgo)" if g.get("confirmar") else ""
            out.append(f"- {etiqueta} · {g['grupo']}: {g['descripcion']}{nota}")
        out.append(f"Fuente: lista de giros de Kushki, versión 4, 10/08/2023. Palabra detectada en el giro: {', '.join(sorted({k for g in coincidencias for k in g['coincidio_con']}))}.")
        out.append("")

    if estatus == "prohibido":
        out.append("No hay alternativa CNP en los datos del chatbot para este giro.")
        return "\n".join(out)

    # 2) Datos faltantes
    esc = escenario_integracion(d["integracion"])
    faltantes = []
    if not d["tipo_persona"]:
        faltantes.append("Tipo de persona (PFAE / PM)")
    if not d["giro"]:
        faltantes.append("Giro")
    if not esc:
        faltantes.append("Integración de la plataforma del comercio (Plataforma integrada / Plataforma no integrada / Integrador Kushki)")
    if faltantes:
        if d["giro"]:   # el cuadro de tasa no depende de la integración ni del tipo de persona
            out += cuadro_tasa(d, data_root)
        out.append("Faltan datos para la ruta de afiliación CNP:")
        out += [f"- {x}" for x in faltantes]
        out.append("")
        out.append(LINEA_GUIA)
        return "\n".join(out)

    tp = _norm(d["tipo_persona"])
    es_pm = "moral" in tp or re.search(r"(?<![a-z])pm(?![a-z])", tp) is not None
    if not estatus:
        out.append("## Giro")
        out.append(f"'{d['giro']}' no aparece en la lista de giros prohibidos ni restringidos de Kushki (versión 4, 10/08/2023). Eso no es una aprobación: igual pasa por KYC.")
        out.append("")

    # 3) Integración
    e = prod["integracion"]["escenarios"][esc]
    out.append("## Integración")
    out.append(f"{e['nombre']}: {e['que_pasa']}")
    if e.get("ventaja"):
        out.append(f"Ventaja: {e['ventaja']}")
    for c in e.get("consideraciones", []):
        out.append(f"- {c}")
    out.append("")

    # 3b) Cuadro de tasa e ingreso
    out += cuadro_tasa(d, data_root)

    # 4) Información básica con lo capturado
    out.append("## Información básica a recolectar")
    capturado = {
        "Nombre del comercio": d["nombre"],
        "Giro comercial": d["giro"],
        "Página web del comercio (URL)": d["url"],
        "Si el comercio requiere MSI": _si_no(d["msi"]),
        "Tarifas acordadas y negociadas con el comercio": d["tasa"] and (d["tasa"] if "%" in d["tasa"] else d["tasa"] + "%"),
    }
    for item in prod["info_basica_comercio"]:
        valor = next((v for k, v in capturado.items() if item.startswith(k)), "")
        out.append(f"- {item}: {valor}" if valor else f"- {item}: pendiente")
    out.append("")

    # 5) Documentación
    doc = prod["documentacion"]
    out.append("## Documentación base (" + ("persona moral" if es_pm else "persona física") + ")")
    out += [f"- {x}" for x in (doc["base_persona_moral"] if es_pm else doc["base_persona_fisica"])]
    if not es_pm:
        out.append(f"Nota: {doc['nota_persona_fisica']}")
    out.append("")
    out.append("## Documentos que Kushki puede pedir según el giro")
    out += [f"- {x}" for x in doc["segun_giro"]]
    if estatus == "restringido":
        out.append("Recomendación: por ser giro restringido, ten listos estos documentos desde el envío para evitar rondas extra (criterio de EMPRESA, no lo dice el PDF).")
    out.append(doc["nota_adicional"])
    out.append("")

    # 6) Flujo
    out.append("## Ruta de afiliación")
    pasos = [p for p in prod["flujo"] if not (p["etapa"] == "Integración" and esc == "1")]
    for n, p in enumerate(pasos, 1):
        out.append(f"{n}. {p['etapa']} - {p['responsable']}: {p['detalle']}")
    out.append("")
    out.append(f"Envío de expediente: {prod['correo_envio']}")
    out.append(prod["nota_pisos"])
    out.append(LINEA_GUIA)
    return "\n".join(out)
