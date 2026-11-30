# motor.py
# =========================
# Motor de decisión EMPRESA (sin dependencias de OpenAI ni Gradio)
# - Lectura de fichas (machotes) a campos canónicos
# - Elegibilidad y ranking de crédito con data/credito/<familia>/<aliado>/criterios.json
# - Selección de aliado e instrumento de inversión con data/inversion/general/producto.json
# =========================
import json
import re
import unicodedata
from pathlib import Path


# =========================
# Normalización de texto
# =========================
def strip_accents(text: str) -> str:
    """Quita acentos para comparar texto de forma más robusta."""
    text = text or ""
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch))


def norm_text(text: str) -> str:
    """Normaliza texto para búsquedas/comparaciones."""
    text = strip_accents(str(text or "")).lower().strip()
    text = re.sub(r"[^a-z0-9\s/%\-.]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


# =========================
# Parsers de valores
# =========================
_NUM = r"(\d[\d,]*(?:\.\d+)?)"


def parse_monto(value):
    """
    Convierte montos escritos por el asesor a número.
    Acepta: '$1,500,000', '1.5 millones', '3 MDP', '250k', '250 mil', 'USD 50,000'.
    Regresa None si no hay número.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)

    # Sin norm_text: necesita conservar las comas de miles
    s = strip_accents(str(value)).lower().replace("$", " ")
    m = re.search(_NUM + r"\s*(millones|millon|mdp|mmdp|mm|mil|k)?\b", s)
    if not m:
        return None

    raw = m.group(1)
    # "1,500,000" usa coma de miles; "1,5 millones" usa coma decimal
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", raw):
        raw = raw.replace(",", "")
    else:
        raw = raw.replace(",", ".")
    try:
        n = float(raw)
    except ValueError:
        return None

    unidad = m.group(2) or ""
    if unidad in ("millones", "millon", "mdp", "mmdp", "mm"):
        n *= 1_000_000
    elif unidad in ("mil", "k"):
        n *= 1_000
    return n


def parse_pct(value):
    """'40%' -> 40.0 ; regresa None si no hay número."""
    if value is None:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)", str(value))
    return float(m.group(1).replace(",", ".")) if m else None


def parse_bool(value):
    """si / sí / no -> True / False ; None si no se entiende."""
    t = norm_text(value)
    if not t:
        return None
    if re.match(r"^(si|s|yes|true|x|cuenta con|tiene|acepta)\b", t):
        return True
    if re.match(r"^(no|n|false|ninguno|ninguna|sin)\b", t):
        return False
    return None


def parse_meses(value, unidad_default="meses"):
    """'2 años' -> 24 ; '18 meses' -> 18 ; '3' -> según unidad_default."""
    t = norm_text(value)
    m = re.search(r"(\d+(?:\.\d+)?)", t)
    if not m:
        return None
    n = float(m.group(1))
    if re.search(r"\bano|\banos|\banio", t):
        return n * 12
    if "mes" in t:
        return n
    return n * 12 if unidad_default == "anios" else n


def parse_buro(value):
    t = norm_text(value)
    if not t:
        return None
    if "sin historial" in t or "sin buro" in t or "no tiene" in t:
        return "sin_historial"
    if "no sabe" in t:
        return "no_sabe"
    if "excelente" in t or "muy bueno" in t:
        return "excelente"
    if "bueno" in t:
        return "bueno"
    if "regular" in t:
        return "regular"
    if "malo" in t:
        return "malo"
    return None


def parse_tipo_persona(value):
    t = norm_text(value)
    if not t:
        return None
    if "pfae" in t or "actividad empresarial" in t:
        return "PFAE"
    if re.search(r"\bpm\b", t) or "moral" in t:
        return "PM"
    if re.search(r"\bpf\b", t) or "fisica" in t or "asalariad" in t:
        return "PF"
    return None


def parse_destino_hipotecario(value):
    t = norm_text(value)
    if not t:
        return None
    sust = any(x in t for x in ["sustitu", "cambio de hipoteca", "cambia tu hipoteca", "mejora de hipoteca", "mejora tu hipoteca", "pago de hipoteca"])
    if sust and "liquidez" in t:
        return "sustitucion_liquidez"
    if sust:
        return "sustitucion"
    if "liquidez" in t:
        return "liquidez"
    if "terreno" in t:
        return "terreno"
    if "constru" in t:
        return "construccion"
    if "remodel" in t or "mejora" in t:
        return "remodelacion"
    if "adquis" in t or "compra" in t:
        return "adquisicion"
    return None


def parse_garantia(value):
    t = norm_text(value)
    if not t:
        return None
    if "hipotec" in t or "inmueble" in t:
        return "hipotecaria"
    if "prend" in t:
        return "prendaria"
    if "fiduci" in t:
        return "fiduciaria"
    if "liquid" in t:
        return "liquida"
    if re.match(r"^(no|ninguna|sin)\b", t):
        return "ninguna"
    return None


def parse_condicion_vehiculo(value):
    t = norm_text(value)
    if "seminuevo" in t:
        return "seminuevo"
    if "nuevo" in t:
        return "nuevo"
    if "usado" in t:
        return "usado"
    return None


def parse_tipo_activo(value):
    """Arrendamiento: 'Camioneta Hilux' -> vehiculo ; 'equipo de rayos X' -> medico ; 'tractor agrícola' -> agricola."""
    t = norm_text(value)
    if not t:
        return None
    if re.search(r"agric|cosechad|sembrad|tractor agr|implemento", t):
        return "agricola"
    if re.search(r"medic|diagnost|rayos|ultrasonido|tomograf|dental|hospital|laborator", t):
        return "medico"
    if re.search(r"computo|tecnolog|servidor|laptop|computador|telecom|software|impresora", t):
        return "tecnologico"
    if re.search(r"auto|vehicul|camion|camioneta|pick ?up|\bvan\b|sprinter|tracto|moto|flotilla|unidad|suv|sedan|rabon|trailer|carga", t):
        return "vehiculo"
    if re.search(r"maquin|industrial|montacarga|torno|cnc|equipo|planta|compresor|generador", t):
        return "maquinaria"
    return "otro"


def parse_moneda(value):
    t = norm_text(value)
    if not t:
        return None
    if "usd" in t or "dolar" in t:
        return "USD"
    if "eur" in t:
        return "EUR"
    if "mxn" in t or "peso" in t:
        return "MXN"
    return None


def parse_nivel(value, opciones):
    """Devuelve la primera opción que aparezca en el texto."""
    t = norm_text(value)
    for op in opciones:
        if op in t:
            return op
    return None


def parse_texto(value):
    v = (value or "").strip()
    return v or None


# =========================
# Lectura de la ficha
# =========================
# (prefijo de etiqueta normalizada, campo canónico, parser)
# Se usa el prefijo más largo que coincida, así "antiguedad tpv" gana sobre "antiguedad".
CAMPOS_FICHA = [
    ("subtipo de credito", "subtipo", parse_texto),
    ("nombre del cliente", "cliente", parse_texto),
    ("tipo de persona", "tipo_persona", parse_tipo_persona),
    ("edad", "edad", lambda v: parse_pct(v)),
    ("giro", "giro", parse_texto),
    ("tipo de sociedad", "tipo_sociedad", parse_texto),
    ("ingreso mensual", "ingreso_mensual", parse_monto),
    ("ingresos mensuales", "ingreso_mensual", parse_monto),
    ("ventas anuales", "ventas_anuales", parse_monto),
    ("facturacion anual", "ventas_anuales", parse_monto),
    ("antiguedad", "antiguedad_meses", parse_meses),
    ("antiguedad tpv", "antiguedad_tpv_meses", parse_meses),
    ("antiguedad en el mismo local", "antiguedad_local_anios", lambda v: (parse_meses(v, "anios") or 0) / 12 or None),
    ("antiguedad del vehiculo", "antiguedad_vehiculo", lambda v: (parse_meses(v, "anios") or 0) / 12 if parse_meses(v, "anios") is not None else None),
    ("antiguedad en el marketplace", "antiguedad_meses", parse_meses),
    ("meses de historial en buro", "meses_buro", parse_meses),
    ("buro", "buro", parse_buro),
    ("monto solicitado", "monto", parse_monto),
    ("monto", "monto", parse_monto),
    ("linea deseada", "monto", parse_monto),
    ("monto a financiar en usd", "monto_usd", parse_monto),
    ("plazo", "plazo_meses", parse_meses),
    ("enganche", "enganche_raw", parse_texto),
    ("valor del vehiculo", "valor_vehiculo", parse_monto),
    ("valor del inmueble", "valor_inmueble", parse_monto),
    ("destino", "destino_raw", parse_texto),
    ("ubicacion", "ubicacion", parse_texto),
    ("observaciones", "observaciones", parse_texto),
    ("garantia disponible", "garantia", parse_garantia),
    ("dejar garantia liquida", "garantia_liquida", parse_bool),
    ("obligado solidario", "obligado_solidario", parse_bool),
    ("ciec", "ciec", parse_bool),
    ("historial con xepelin", "historial_xepelin", parse_bool),
    ("urgencia", "urgente", parse_bool),
    ("importador", "importador", parse_bool),
    ("importaciones anuales", "importaciones_anuales_usd", parse_monto),
    ("importaciones maritimas", "importaciones_maritimas_anio", parse_pct),
    ("anos importando", "anios_importando", parse_pct),
    ("tipo de mercancia", "mercancia", parse_texto),
    ("cartera principal con sector publico", "sector_publico", parse_bool),
    ("utilidad en los ultimos 2 anos", "utilidad_2_anios", parse_bool),
    ("condicion del vehiculo", "condicion_vehiculo", parse_condicion_vehiculo),
    ("comprueba ingresos", "comprueba_ingresos", parse_bool),
    ("cliente gpi actual o anterior", "cliente_gpi", parse_bool),
    ("credito activo con gpi", "credito_activo_gpi", parse_bool),
    ("acepta dejar el vehiculo en resguardo", "acepta_resguardo", parse_bool),
    ("banco de nomina", "nomina_banco", parse_texto),
    ("banco donde ya es cliente", "cliente_banco", parse_texto),
    ("infonavit", "infonavit", parse_bool),
    ("ventas mensuales por tpv", "ventas_tpv", parse_monto),
    ("prioriza rapidez", "prioriza_rapidez", parse_bool),
    ("plataforma", "plataforma", parse_texto),
    ("ventas mensuales por plataforma", "ventas_plataforma", parse_monto),
    # Arrendamiento
    ("tipo de activo", "tipo_activo", parse_tipo_activo),
    ("valor del activo", "valor_activo", parse_monto),
    ("quiere quedarse con el activo", "quiere_activo", parse_bool),
    ("uso del activo", "uso_activo", parse_texto),
    ("condicion del activo", "condicion_activo", parse_condicion_vehiculo),
    ("antiguedad del activo", "antiguedad_activo", lambda v: (parse_meses(v, "anios") or 0) / 12 if parse_meses(v, "anios") is not None else None),
    # Factoraje
    ("facturacion mensual", "facturacion_mensual", parse_monto),
    ("plazo al pago de facturas", "plazo_facturas_dias", parse_pct),
    ("monto de factura", "monto", parse_monto),
    ("cuentas por cobrar", "cuentas_por_cobrar", parse_bool),
    ("quiere pagar proveedores", "pagar_proveedores", parse_bool),
    ("meses de operacion continua", "antiguedad_meses", parse_meses),
    ("pep", "pep", parse_bool),
    ("ventas con gobierno", "pct_gobierno", parse_pct),
    ("moneda", "moneda", parse_moneda),
    # Inversión
    ("perfil de riesgo", "perfil", lambda v: parse_nivel(v, ["conservador", "moderado", "agresivo"])),
    ("horizonte", "horizonte_raw", parse_texto),
    ("necesita liquidez", "liquidez", lambda v: parse_nivel(v, ["media", "si", "no"])),
    ("exposicion", "exposicion", lambda v: parse_nivel(v, ["global", "local"])),
    ("sofisticado", "sofisticado", parse_bool),
    ("objetivo", "objetivo", parse_texto),
    ("pais de la inversion", "pais", parse_texto),
    ("prefiere institucion bancaria", "prefiere_banco", parse_bool),
]

_RAPIDEZ = ["fondeo rapido", "rapido", "rapidez", "proceso simple", "proceso digital",
            "documentacion minima", "expediente ligero", "urgente", "urgencia"]


def _etiqueta(key: str) -> str:
    """'Buró (excelente / bueno ...)' -> 'buro' ; '¿Tiene CIEC?' -> 'ciec' ; '¿Es importador?' -> 'importador'."""
    key = re.sub(r"\(.*?\)", " ", key)
    etiqueta = norm_text(key.replace("¿", " ").replace("?", " "))
    return re.sub(r"^(el cliente\s+)?((tiene|es|cuenta con|puede|usa)\s+)?", "", etiqueta)


def parse_ficha(ficha: str) -> dict:
    """
    Lee la ficha 'Etiqueta: valor' y regresa campos canónicos.
    Solo se usa el texto DESPUÉS de los dos puntos: las opciones de la plantilla
    (p. ej. 'excelente / bueno / malo') nunca cuentan como dato del cliente.
    """
    out = {}
    for raw in (ficha or "").splitlines():
        if ":" not in raw:
            continue
        key, value = raw.split(":", 1)
        etiqueta = _etiqueta(key)
        value = value.strip()
        if not etiqueta or not value:
            continue

        mejor = None
        for prefijo, campo, parser in CAMPOS_FICHA:
            if etiqueta == prefijo or etiqueta.startswith(prefijo + " "):
                if mejor is None or len(prefijo) > len(mejor[0]):
                    mejor = (prefijo, campo, parser)
        if not mejor:
            continue

        prefijo, campo, parser = mejor
        if campo == "plazo_meses":
            parsed = parse_meses(value, "anios" if "anos" in norm_text(key) else "meses")
        elif campo == "antiguedad_meses":
            parsed = parse_meses(value, "anios" if "anos" in norm_text(key) else "meses")
        else:
            parsed = parser(value)
        if parsed is not None:
            out[campo] = parsed

    return derivar_campos(out)


def derivar_campos(c: dict) -> dict:
    """Calcula campos derivados (enganche %, aforo, edad + plazo, etc.)."""
    obs = norm_text(c.get("observaciones", ""))
    destino_raw = c.get("destino_raw", "")

    # Destino hipotecario y crédito
    if destino_raw:
        c["destino"] = parse_destino_hipotecario(destino_raw) or norm_text(destino_raw)

    # Enganche: porcentaje directo o monto
    eng_raw = c.pop("enganche_raw", None)
    eng_monto = None
    if eng_raw:
        if "%" in eng_raw:
            c["enganche_pct"] = parse_pct(eng_raw)
        else:
            eng_monto = parse_monto(eng_raw)

    # Automotriz: monto = valor del vehículo - enganche
    valor_v = c.get("valor_vehiculo")
    if valor_v:
        if eng_monto is not None and "enganche_pct" not in c:
            c["enganche_pct"] = round(eng_monto / valor_v * 100, 2)
        if "monto" not in c and "enganche_pct" in c:
            c["monto"] = round(valor_v * (1 - c["enganche_pct"] / 100), 2)

    # Arrendamiento: monto a financiar = valor del activo - pago inicial
    valor_a = c.get("valor_activo")
    if valor_a:
        if eng_monto is not None and "enganche_pct" not in c:
            c["enganche_pct"] = round(eng_monto / valor_a * 100, 2)
        if "monto" not in c and "enganche_pct" in c:
            c["monto"] = round(valor_a * (1 - c["enganche_pct"] / 100), 2)

    # Hipotecario: aforo y enganche a partir de monto y valor del inmueble
    valor_i = c.get("valor_inmueble")
    if valor_i and c.get("monto"):
        c["aforo_pct"] = round(c["monto"] / valor_i * 100, 2)
        c.setdefault("enganche_pct", round(100 - c["aforo_pct"], 2))
    elif valor_i and eng_monto is not None:
        c["enganche_pct"] = round(eng_monto / valor_i * 100, 2)

    # Plazos
    if c.get("plazo_meses"):
        c["plazo_anios"] = round(c["plazo_meses"] / 12, 2)
        # Tablas por plazo (Mifel: 10/15/20 años): se usa el plazo de tabla igual o inmediato superior
        for p in (10, 15, 20):
            if c["plazo_anios"] <= p:
                c["plazo_tabla_anios"] = p
                break
    if c.get("edad") is not None and c.get("plazo_anios") is not None:
        c["edad_mas_plazo"] = c["edad"] + c["plazo_anios"]

    # Ventas anuales derivadas del ingreso mensual (se marca como derivado)
    if "ventas_anuales" not in c and c.get("ingreso_mensual"):
        c["ventas_anuales"] = c["ingreso_mensual"] * 12
        c["_ventas_anuales_derivadas"] = True

    # Crédito TPV
    if c.get("monto") and c.get("ventas_tpv"):
        c["monto_vs_ventas_tpv"] = round(c["monto"] / c["ventas_tpv"], 4)

    if c.get("monto") is not None:
        c["monto_mayor_8mdp"] = c["monto"] > 8_000_000

    # Infonavit / Cofinavit (campo explícito o mención en destino/observaciones)
    if "infonavit" not in c:
        c["infonavit"] = any(x in norm_text(destino_raw) + " " + obs for x in ["infonavit", "cofinavit"])

    # Banamex: segmento Priority = nómina/portabilidad Banamex o monto >= $1.5 MDP
    nomina = norm_text(c.get("nomina_banco", ""))
    c["priority_banamex"] = ("banamex" in nomina or "citi" in nomina) or (c.get("monto") or 0) >= 1_500_000

    if "urgente" not in c and obs:
        c["urgente"] = any(x in obs for x in ["urgent", "inmediat"])
    if "prioriza_rapidez" not in c and obs:
        c["prioriza_rapidez"] = any(x in obs for x in _RAPIDEZ)

    # Horizonte de inversión
    h = norm_text(c.pop("horizonte_raw", ""))
    if h:
        nivel = parse_nivel(h, ["corto", "mediano", "largo"])
        if not nivel:
            anios = parse_meses(h, "anios")
            if anios is not None:
                anios /= 12
                nivel = "corto" if anios <= HORIZONTE_CORTO_MAX_ANIOS else ("mediano" if anios <= HORIZONTE_MEDIANO_MAX_ANIOS else "largo")
        if nivel:
            c["horizonte"] = nivel

    if c.get("pais"):
        p = norm_text(c["pais"])
        c["pais"] = "us" if any(x in p for x in ["estados unidos", "usa", "eua", "eeuu", "e.u"]) else "mx"

    return c


# Conversión de años a horizonte cuando el asesor escribe un número.
# El JSON describe el perfil moderado como "mediano-largo (3-7 años)"; ajusta aquí si EMPRESA usa otros cortes.
HORIZONTE_CORTO_MAX_ANIOS = 1
HORIZONTE_MEDIANO_MAX_ANIOS = 3


# =========================
# Motor de crédito
# =========================
FAMILIAS_CREDITO = {
    "hipotec": "hipotecario",
    "automotr": "automotriz",
    "simple": "simple",
    "tpv": "tpv",
    "revolvente": "revolvente",
    "e-commerce": "ecommerce",
    "ecommerce": "ecommerce",
}

NOMBRES_CAMPOS = {
    "tipo_persona": "Tipo de persona", "edad": "Edad", "monto": "Monto solicitado",
    "plazo_meses": "Plazo", "plazo_anios": "Plazo (años)", "buro": "Buró", "meses_buro": "Meses de historial en buró",
    "antiguedad_meses": "Antigüedad", "ventas_anuales": "Ventas anuales", "giro": "Giro",
    "tipo_sociedad": "Tipo de sociedad", "garantia": "Garantía disponible", "garantia_liquida": "¿Puede dejar garantía líquida del 15%?",
    "obligado_solidario": "¿Tiene obligado solidario?", "ciec": "¿Tiene CIEC?", "historial_xepelin": "¿Tiene historial con Xepelin?",
    "urgente": "Urgencia", "importador": "¿Es importador?", "importaciones_anuales_usd": "Importaciones anuales (USD)",
    "importaciones_maritimas_anio": "Importaciones marítimas por año", "anios_importando": "Años importando",
    "monto_usd": "Monto a financiar en USD", "mercancia": "Tipo de mercancía", "sector_publico": "¿Cartera principal con sector público?",
    "utilidad_2_anios": "¿Utilidad en los últimos 2 años?", "enganche_pct": "Enganche", "condicion_vehiculo": "Condición del vehículo",
    "antiguedad_vehiculo": "Antigüedad del vehículo", "comprueba_ingresos": "¿Comprueba ingresos?", "cliente_gpi": "¿Cliente GPI actual o anterior?",
    "credito_activo_gpi": "¿Crédito activo con GPI?", "acepta_resguardo": "¿Acepta dejar el vehículo en resguardo?", "ubicacion": "Ubicación",
    "ingreso_mensual": "Ingreso mensual", "destino": "Destino", "valor_inmueble": "Valor del inmueble", "aforo_pct": "Aforo (monto / valor)",
    "edad_mas_plazo": "Edad + plazo", "cliente_banco": "Banco donde ya es cliente", "ventas_tpv": "Ventas mensuales por TPV",
    "monto_vs_ventas_tpv": "Monto vs. ventas TPV", "antiguedad_tpv_meses": "Antigüedad TPV", "antiguedad_local_anios": "Años en el mismo local",
    "plataforma": "Plataforma", "ventas_plataforma": "Ventas mensuales por plataforma",
    "tipo_activo": "Tipo de activo", "valor_activo": "Valor del activo", "quiere_activo": "¿Quiere quedarse con el activo?",
    "condicion_activo": "Condición del activo", "antiguedad_activo": "Antigüedad del activo",
    "facturacion_mensual": "Facturación mensual", "plazo_facturas_dias": "Plazo al pago de facturas (días)",
    "cuentas_por_cobrar": "¿Tiene cuentas por cobrar?", "pagar_proveedores": "¿Quiere pagar proveedores?",
    "pep": "¿Es PEP el representante o algún accionista?", "pct_gobierno": "Ventas con gobierno (%)", "moneda": "Moneda",
}

# Productos no crediticios que también decide el motor: carpeta con <aliado>/criterios.json
RUTAS_PRODUCTO = {
    "arrendamiento": "arrendamiento/puro",
    "factoraje": "factoraje/general",
}


def familia_credito(subtipo_o_ficha: str) -> str:
    t = norm_text(subtipo_o_ficha)
    for clave, familia in FAMILIAS_CREDITO.items():
        if clave in t:
            return familia
    return ""


def _cumple(op, v, valor):
    if op == "en":
        return v in valor
    if op == "no_en":
        return v not in valor
    if op == ">=":
        return v >= valor
    if op == "<=":
        return v <= valor
    if op == ">":
        return v > valor
    if op == "<":
        return v < valor
    if op == "==":
        return v == valor
    if op == "contiene":
        return any(norm_text(x) in norm_text(v) for x in valor)
    if op == "no_contiene":
        # Coincidencia al inicio de palabra: "sc" no debe encontrarse dentro de "disco"
        tv = norm_text(v)
        return not any(re.search(rf"(^|\s){re.escape(norm_text(x))}", tv) for x in valor)
    if op == "giro_no_vetado":
        return not any(_giro_coincide(v, x) for x in valor)
    raise ValueError(f"Operador no soportado: {op}")


_PALABRAS_VACIAS = {"de", "del", "la", "las", "los", "el", "y", "e", "en", "para", "con"}


def _raiz(palabra: str) -> str:
    for suf in ("es", "s"):
        if palabra.endswith(suf) and len(palabra) - len(suf) >= 3:
            return palabra[: -len(suf)]
    return palabra


def _palabra_coincide(a: str, b: str) -> bool:
    a, b = _raiz(a), _raiz(b)
    return a == b or (len(a) >= 6 and len(b) >= 6 and a[:6] == b[:6])


def _giro_coincide(giro: str, vetado: str) -> bool:
    """
    'Transporte y logística' veta transporte O logística; 'Centros de diversión nocturna'
    requiere todas sus palabras. Compara por palabra con raíz (bar ~ Bares, constructora ~ Construcción).
    """
    palabras_giro = [p for p in norm_text(giro).split() if p not in _PALABRAS_VACIAS]
    for alternativa in norm_text(vetado).split(" y "):
        tokens = [p for p in alternativa.split() if p not in _PALABRAS_VACIAS]
        if tokens and all(any(_palabra_coincide(t, g) for g in palabras_giro) for t in tokens):
            return True
    return False


def _aplica(si: dict, cliente: dict) -> bool:
    for campo, valores in (si or {}).items():
        if cliente.get(campo) not in valores:
            return False
    return True


def evaluar_regla(regla: dict, cliente: dict):
    """Regresa ('na'|'cumple'|'falla'|'falta', texto)."""
    if not _aplica(regla.get("si"), cliente):
        return "na", ""
    v = cliente.get(regla["campo"])
    if v is None:
        if regla.get("si_falta") == "excluye":
            # Requisitos de relación previa (p. ej. historial Xepelin, cliente GPI): sin dato no se asume que cumple
            return "falla", f"{regla['texto']} (no se indicó en la ficha)"
        return "falta", f"Falta dato: {NOMBRES_CAMPOS.get(regla['campo'], regla['campo'])} ({regla['texto']})"
    if _cumple(regla["op"], v, regla["valor"]):
        return "cumple", regla["texto"]
    return "falla", regla["texto"]


def _condiciones_ok(conds, cliente) -> bool:
    for c in conds or []:
        v = cliente.get(c["campo"])
        if v is None or not _cumple(c["op"], v, c["valor"]):
            return False
    return True


def tasa_aplicable(producto: dict, cliente: dict):
    """
    Tasa anual de referencia para ESTE cliente.
    - Con 'tasas_condicionadas': la menor tasa cuyas condiciones cumple el cliente (dato faltante = no cumple).
    - Si no: el mínimo publicado en 'tasa_anual'.
    Regresa (tasa | None, texto_fuente).
    """
    condicionadas = producto.get("tasas_condicionadas")
    if condicionadas:
        aplicables = [t for t in condicionadas if _condiciones_ok(t.get("si"), cliente)]
        if not aplicables:
            return None, "Tasa no determinable con los datos capturados"
        mejor = min(aplicables, key=lambda t: t["tasa"])
        nota = f" — {mejor['nota']}" if mejor.get("nota") else ""
        return mejor["tasa"], f"{mejor['tasa']:.2f}% anual{nota}"

    ta = producto.get("tasa_anual") or {}
    if ta.get("min") is not None:
        rango = f"{ta['min']:.2f}%" + (f" a {ta['max']:.2f}%" if ta.get("max") else " (mínimo publicado)")
        return ta["min"], f"{rango} anual — {ta.get('base', '')}".strip(" —")
    if ta.get("max") is not None:
        return None, f"Hasta {ta['max']:.2f}% anual — {ta.get('base', '')}"
    return None, f"No especificada en los documentos ({ta.get('base', 'sin dato')})"


def cargar_criterios(data_root: str, familia: str, ruta: str = ""):
    base = Path(data_root) / (ruta or f"credito/{familia}")
    out = []
    if not base.exists():
        return out
    # Un aliado por subcarpeta (credito/simple/konfio) o un solo archivo en la carpeta (factoraje/general)
    for crit in sorted(base.glob("*/criterios.json")) + sorted(base.glob("criterios.json")):
        with open(crit, "r", encoding="utf-8") as f:
            data = json.load(f)
        data["_carpeta"] = str(crit.parent)
        out.append(data)
    return out


def evaluar_producto(producto: dict, archivo: dict, cliente: dict) -> dict:
    cumple, fallas, faltan, confirmar = [], [], [], []
    for regla in producto.get("reglas", []):
        estado, texto = evaluar_regla(regla, cliente)
        if estado == "cumple":
            cumple.append(texto)
        elif estado == "falta":
            faltan.append(texto)
        elif estado == "falla":
            (confirmar if regla.get("si_falla") == "confirmar" else fallas).append(texto)

    if fallas:
        estado = "no_elegible"
    elif faltan or confirmar:
        estado = "por_confirmar"
    else:
        estado = "elegible"

    pref = producto.get("preferencia")
    preferencia_ok = bool(pref and cliente.get(pref["campo"]) == pref["valor"])
    tasa, tasa_txt = tasa_aplicable(producto, cliente)

    return {
        "institucion": producto.get("institucion") or archivo["institucion"],
        "producto": producto["nombre"],
        "producto_id": producto["id"],
        "carpeta": archivo["_carpeta"],
        "estado": estado,
        "cumple": cumple,
        "no_cumple": fallas,
        "faltan": faltan,
        "por_confirmar": confirmar,
        "tasa_ref": tasa,
        "tasa_txt": tasa_txt,
        "comision_empresa_pct": producto.get("comision_empresa_pct"),
        "comision_nota": producto.get("comision_nota", ""),
        "ultimo_recurso": bool(producto.get("ultimo_recurso")),
        "preferencia_ok": preferencia_ok,
        "preferencia_txt": pref["texto"] if preferencia_ok else "",
        "avisos": list(producto.get("avisos", [])) + list(archivo.get("avisos", [])),
    }


_ORDEN_ESTADO = {"elegible": 0, "por_confirmar": 1, "no_elegible": 2}


def clave_ranking(r: dict):
    """
    Orden de recomendación:
      1. Elegible antes que 'por confirmar'
      2. Productos de último recurso al final (p. ej. AKISI)
      3. Preferencia documentada del cliente (p. ej. rapidez en Hay Cash)
      4. Menor tasa anual de referencia (sin tasa conocida, al final)
      5. Comisión EMPRESA más alta SOLO como desempate
      6. Menos pendientes por confirmar
    """
    return (
        _ORDEN_ESTADO[r["estado"]],
        r["ultimo_recurso"],
        not r["preferencia_ok"],
        r["tasa_ref"] is None,
        r["tasa_ref"] if r["tasa_ref"] is not None else 0.0,
        -(r["comision_empresa_pct"] if r["comision_empresa_pct"] is not None else -1.0),
        len(r["faltan"]) + len(r["por_confirmar"]),
    )


def decidir_credito(ficha: str, data_root: str, subtipo: str = "") -> dict:
    cliente = parse_ficha(ficha)
    familia = familia_credito(subtipo or cliente.get("subtipo", ""))
    archivos = cargar_criterios(data_root, familia) if familia else []
    return _decidir(cliente, familia, archivos)


def decidir_producto(ficha: str, data_root: str, producto: str) -> dict:
    """Arrendamiento y Factoraje: mismas reglas de elegibilidad y ranking que crédito."""
    familia = norm_text(producto)
    ruta = RUTAS_PRODUCTO.get(familia)
    if not ruta:
        return {"familia": "", "cliente": {}, "resultados": [], "principal": None, "alternativa": None, "no_elegibles": []}
    cliente = parse_ficha(ficha)
    d = _decidir(cliente, familia, cargar_criterios(data_root, familia, ruta))
    d["titulo"] = producto.upper()
    notas = []
    if familia == "arrendamiento" and cliente.get("quiere_activo"):
        notas.append("El cliente quiere quedarse con el activo: en arrendamiento puro el activo es de la arrendadora y "
                     "solo puede adquirirse al final del contrato. Si necesita la propiedad desde el inicio "
                     "(p. ej. para usarlo como garantía), evaluar crédito automotriz o simple.")
    d["notas"] = notas
    return d


def _decidir(cliente: dict, familia: str, archivos: list) -> dict:
    resultados = []
    for archivo in archivos:
        for producto in archivo["productos"]:
            resultados.append(evaluar_producto(producto, archivo, cliente))

    resultados.sort(key=clave_ranking)
    viables = [r for r in resultados if r["estado"] != "no_elegible"]

    # Preferir instituciones distintas en principal/alternativa; si solo hay una, la alternativa es su siguiente producto
    elegidos, vistos = [], set()
    for r in viables:
        if r["institucion"] in vistos:
            continue
        vistos.add(r["institucion"])
        elegidos.append(r)
    if len(elegidos) == 1 and len(viables) > 1:
        elegidos.append(viables[1])

    return {
        "familia": familia,
        "cliente": cliente,
        "resultados": resultados,
        "principal": elegidos[0] if elegidos else None,
        "alternativa": elegidos[1] if len(elegidos) > 1 else None,
        "no_elegibles": [r for r in resultados if r["estado"] == "no_elegible"],
    }


def _bloque_resultado(r: dict) -> str:
    com = f"{r['comision_empresa_pct']}% ({r['comision_nota']})" if r["comision_empresa_pct"] is not None else (r["comision_nota"] or "No especificada")
    lineas = [
        f"Institución: {r['institucion']}",
        f"Producto: {r['producto']}",
        f"Estado: {'Elegible' if r['estado'] == 'elegible' else 'Elegible sujeto a confirmar datos'}",
        f"Tasa de referencia para este cliente: {r['tasa_txt']}",
        f"Comisión EMPRESA: {com}",
    ]
    if r["preferencia_txt"]:
        lineas.append(f"Prioridad aplicada: {r['preferencia_txt']}")
    if r["cumple"]:
        lineas.append("Cumple: " + "; ".join(r["cumple"][:6]))
    pend = r["faltan"] + r["por_confirmar"]
    if pend:
        lineas.append("Pendiente de confirmar: " + "; ".join(pend))
    if r["avisos"]:
        lineas.append("Avisos: " + " | ".join(r["avisos"]))
    return "\n".join(lineas)


def texto_decision_credito(decision: dict) -> str:
    """Bloque de texto que se inyecta al prompt como decisión obligatoria."""
    if not decision["familia"]:
        return ""
    if not decision["resultados"]:
        return f"DECISIÓN DETERMINÍSTICA CRÉDITO: no hay criterios cargados para '{decision['familia']}'."

    out = [f"=== DECISIÓN DETERMINÍSTICA DE {decision.get('titulo', 'CRÉDITO')} (OBLIGATORIA) ==="]
    out += [f"Nota: {n}" for n in decision.get("notas", [])]
    p, a = decision["principal"], decision["alternativa"]
    if not p:
        out.append("Resultado: CLIENTE NO ELEGIBLE con los aliados disponibles.")
        for r in decision["no_elegibles"]:
            out.append(f"- {r['institucion']} / {r['producto']}: {'; '.join(r['no_cumple'])}")
        out.append("INSTRUCCIÓN: el veredicto debe decir 'Cliente no elegible'. No recomiendes ninguna institución como elegible.")
        return "\n".join(out)

    out.append("--- PRINCIPAL ---")
    out.append(_bloque_resultado(p))
    if a:
        out.append("--- ALTERNATIVA ---")
        out.append(_bloque_resultado(a))
    if decision["no_elegibles"]:
        out.append("--- NO ELEGIBLES ---")
        for r in decision["no_elegibles"]:
            out.append(f"- {r['institucion']} / {r['producto']}: {'; '.join(r['no_cumple'])}")
    out.append(
        "INSTRUCCIÓN: usa exactamente la institución PRINCIPAL en 'Institución' y la ALTERNATIVA en 'ALTERNATIVA'. "
        "No cambies el orden. El orden se calculó por elegibilidad y menor tasa; la comisión EMPRESA solo desempata. "
        "Si el estado es 'sujeto a confirmar', lístalo en CHECK FINAL. No inventes tasas fuera de las indicadas."
    )
    return "\n".join(out)


# =========================
# Motor de inversión
# =========================
# Escala ordinal 1-7 para comparar el perfil del cliente con el de cada instrumento.
NIVEL_PERFIL = {
    "ultra-conservador": 1, "conservador": 2, "conservador-moderado": 3, "moderado": 4,
    "moderado-agresivo": 5, "agresivo": 6, "muy-agresivo": 7,
}
NIVEL_RIESGO = {
    "muy bajo": 1, "bajo": 2, "bajo-moderado": 3, "moderado": 4,
    "moderado-alto": 5, "alto": 6, "muy alto": 7,
}
NIVEL_CLIENTE = {"conservador": 2, "moderado": 4, "agresivo": 6}

# Moneda por grupo cuando el instrumento no la trae (tomada de la descripción del grupo en el JSON)
MONEDA_GRUPO = {
    "vanguard_dynamic_mxn": "MXN", "vanguard_strategic_usd": "USD",
    "invesco_global_usd": "USD", "invesco_mx_based_mxn": "MXN",
    "jp_morgan": "MXN", "blackrock": "USD",
}


def _items(lista, grupo, origen, moneda=None):
    out = []
    for x in lista or []:
        item = dict(x)
        item["_grupo"] = grupo
        item["_origen"] = origen
        if moneda and not item.get("moneda"):
            item["moneda"] = moneda
        out.append(item)
    return out


def instrumentos_de(data: dict, aliado: str) -> list:
    al = data.get("aliados", {}).get(aliado, {})
    out = []
    if aliado == "GBM":
        for categoria, items in al.get("fondos", {}).items():
            if isinstance(items, list):
                out += _items(items, categoria, "GBM")
    elif aliado == "GUTEL":
        propio = al.get("portafolio_propio_empresa")
        if isinstance(propio, dict) and propio:
            out += _items([propio], "portafolio_propio_empresa", "GUTEL")
        out += _items(al.get("carteras_modelo"), "carteras_modelo", "GUTEL")
    elif aliado == "LAKPA":
        pm = al.get("portafolios_modelo", {})
        out += _items(pm.get("franklin_templeton", {}).get("fondos"), "franklin_templeton", "LAKPA")
        out += _items(pm.get("jp_morgan", {}).get("portafolios"), "jp_morgan", "LAKPA", MONEDA_GRUPO["jp_morgan"])
        lineas = pm.get("vanguard", {}).get("lineas_de_portafolios", {})
        out += _items(lineas.get("dynamic_mxn", {}).get("portafolios"), "vanguard_dynamic_mxn", "LAKPA", "MXN")
        out += _items(lineas.get("strategic_usd", {}).get("portafolios"), "vanguard_strategic_usd", "LAKPA", "USD")
        inv = pm.get("invesco", {})
        out += _items(inv.get("portafolios_global_usd"), "invesco_global_usd", "LAKPA", "USD")
        out += _items(inv.get("portafolios_mx_based_mxn", {}).get("portafolios"), "invesco_mx_based_mxn", "LAKPA", "MXN")
        if pm.get("blackrock"):
            br = dict(pm["blackrock"])
            br.setdefault("nombre", "BlackRock iShares (ETFs)")
            out += _items([br], "blackrock", "LAKPA", "USD")
    return out


def nivel_instrumento(instr: dict):
    perfil = norm_text(instr.get("perfil", "")).replace(" ", "-")
    if perfil in NIVEL_PERFIL:
        return NIVEL_PERFIL[perfil]
    riesgo = norm_text(instr.get("riesgo", ""))
    if riesgo in NIVEL_RIESGO:
        return NIVEL_RIESGO[riesgo]
    # Último recurso: perfil escrito en el nombre (p. ej. "Portafolio EMPRESA Conservador")
    nombre = norm_text(instr.get("nombre", ""))
    for clave in ("conservador", "moderado", "agresivo"):
        if re.search(rf"\b{clave}\b", nombre):
            return NIVEL_PERFIL[clave]
    return None


def _rank_liquidez(texto: str) -> int:
    t = norm_text(texto)
    if "mismo dia" in t or "diaria" in t:
        return 0
    if "24" in t:
        return 1
    if "48" in t:
        return 2
    if "72" in t:
        return 3
    return 4


def _costo(instr: dict) -> float:
    for k in ("comision_fondo", "costo"):
        v = parse_pct(instr.get(k))
        if v is not None:
            return v
    return 99.0


def elegir_aliado_inversion(data: dict, cli: dict) -> dict:
    """Reglas literales de logica_recomendacion.criterio_seleccion_aliado del JSON de inversión."""
    monto = cli.get("monto")
    perfil = cli.get("perfil")
    pais = cli.get("pais") or "mx"
    pendientes = []
    gutel = data.get("aliados", {}).get("GUTEL", {})
    perfiles_gutel = gutel.get("perfiles_atendidos", [])

    if monto is None:
        return {"principal": None, "alternativa": None, "motivo": "Falta el monto de inversión", "pendientes": ["Monto"]}

    if pais == "us":
        min_usd = data["aliados"]["GBM"].get("monto_minimo_USD", 10000)
        if monto < min_usd:
            return {"principal": None, "alternativa": None, "motivo": f"Monto menor al mínimo de ${min_usd:,.0f} USD", "pendientes": []}
        if perfil in perfiles_gutel and cli.get("prefiere_banco"):
            return {"principal": "GUTEL", "alternativa": "GBM", "motivo": "Estados Unidos: GUTEL desde $10,000 USD; prefiere institución bancaria", "pendientes": []}
        return {"principal": "GBM", "alternativa": "GUTEL" if perfil in perfiles_gutel else None,
                "motivo": "Estados Unidos: GBM desde $10,000 USD", "pendientes": []}

    if monto < data["aliados"]["LAKPA"].get("monto_minimo_MXN", 2_000_000):
        return {"principal": "GBM", "alternativa": None, "motivo": "México: monto menor a $2 MDP → GBM", "pendientes": []}

    min_gutel = gutel.get("monto_minimo_MXN", 3_000_000)
    if monto >= min_gutel and perfil == "conservador":
        if cli.get("prefiere_banco") is True:
            return {"principal": "GUTEL", "alternativa": "LAKPA",
                    "motivo": "México: $3 MDP o más, perfil conservador y preferencia bancaria → GUTEL", "pendientes": []}
        if cli.get("prefiere_banco") is None:
            pendientes.append("¿Prefiere institución bancaria? (si la respuesta es sí, el JSON indica GUTEL)")

    alternativa = "GUTEL" if (monto >= min_gutel and perfil in perfiles_gutel) else None
    return {"principal": "LAKPA", "alternativa": alternativa,
            "motivo": "México: $2 MDP o más → LAKPA (GUTEL requiere mínimo $3 MDP)", "pendientes": pendientes}


def rankear_instrumentos(data: dict, aliado: str, cli: dict) -> list:
    """
    Ordena instrumentos del aliado para el cliente. Criterios, en orden:
      1. Distancia entre el perfil del cliente y el nivel de riesgo/perfil del instrumento
      2. Horizonte compatible
      3. Exposición (global → USD/global ; local → MXN)
      4. Liquidez (solo si el cliente necesita liquidez)
      5. Menor costo/comisión del fondo
    """
    objetivo = NIVEL_CLIENTE.get(cli.get("perfil"))
    monto = cli.get("monto") or 0
    sofisticado = bool(cli.get("sofisticado"))
    filas = []
    for instr in instrumentos_de(data, aliado):
        if instr["_grupo"] == "blackrock":
            # JSON: exclusivo para clientes con más de $10,000,000 MXN y perfil muy agresivo / sofisticado
            if not (monto > instr.get("monto_minimo_MXN", 10_000_000) and sofisticado and cli.get("perfil") == "agresivo"):
                continue
            nivel = NIVEL_PERFIL["muy-agresivo"]
        else:
            nivel = nivel_instrumento(instr)
        if nivel is None:
            continue

        dist = abs(nivel - objetivo) if objetivo else 0
        horiz = norm_text(instr.get("horizonte", ""))
        h_cli = cli.get("horizonte")
        horiz_mal = 0 if (not h_cli or not horiz or h_cli in horiz or (h_cli != "corto" and "mas de 1" in horiz)) else 1
        mon = norm_text(instr.get("moneda", ""))
        exp = cli.get("exposicion")
        if exp == "global":
            exp_mal = 0 if any(x in mon for x in ["usd", "global", "eur"]) else 1
        elif exp == "local":
            exp_mal = 0 if mon.startswith("mxn") else 1
        else:
            exp_mal = 0
        liq = _rank_liquidez(instr.get("liquidez", "")) if cli.get("liquidez") == "si" else 0

        filas.append(((dist, horiz_mal, exp_mal, liq, _costo(instr), instr.get("clave") or instr.get("nombre", "")), instr, nivel))

    filas.sort(key=lambda f: f[0])
    return [{"instr": i, "nivel": n, "clave_orden": k} for k, i, n in filas]


ETIQUETAS_RENDIMIENTO = {
    "YTD": "YTD (fecha de corte no especificada en el documento)",
    "un_anio": "1 año", "anio_2023": "2023", "anio_2024": "2024", "anio_2025": "2025",
    "enero_2026": "enero 2026", "ene_2026": "enero 2026",
    "desde_inicio_anual": "anual desde inicio", "desde_inicio_2022_anual": "anual desde 2022",
}


def rendimientos_texto(instr: dict) -> str:
    partes = []
    for k, v in instr.items():
        if isinstance(v, dict) and (k == "rendimientos" or k.startswith("rendimientos_serie")):
            serie = "" if k == "rendimientos" else f" [{k.replace('rendimientos_', '')}]"
            for kk, vv in v.items():
                partes.append(f"{ETIQUETAS_RENDIMIENTO.get(kk, kk)}{serie}: {vv}")
    return "; ".join(partes[:6]) if partes else "No especificado en los documentos"


def decidir_inversion(ficha: str, data: dict) -> dict:
    cli = parse_ficha(ficha)
    faltan = [n for c, n in [("monto", "Monto"), ("perfil", "Perfil de riesgo")] if cli.get(c) is None]
    aliado = elegir_aliado_inversion(data, cli) if data else {"principal": None, "alternativa": None, "motivo": "Sin datos de inversión", "pendientes": []}
    top = rankear_instrumentos(data, aliado["principal"], cli)[:3] if aliado.get("principal") and cli.get("perfil") else []
    for c, n in [("horizonte", "Horizonte"), ("liquidez", "¿Necesita liquidez?"), ("exposicion", "Exposición")]:
        if cli.get(c) is None:
            aliado["pendientes"].append(n)
    return {"cliente": cli, "faltan": faltan, "aliado": aliado, "instrumentos": top}


def texto_decision_inversion(dec: dict) -> str:
    al = dec["aliado"]
    out = ["=== DECISIÓN DETERMINÍSTICA DE INVERSIÓN (OBLIGATORIA) ==="]
    if dec["faltan"] or not al.get("principal"):
        out.append(f"Resultado: no se puede asignar aliado. Motivo: {al.get('motivo')}. Faltan: {', '.join(dec['faltan']) or '-'}")
        out.append("INSTRUCCIÓN: pide los datos faltantes; no recomiendes aliado ni fondo.")
        return "\n".join(out)
    out.append(f"Aliado principal: {al['principal']} — {al['motivo']}")
    if al.get("alternativa"):
        out.append(f"Aliado alternativo: {al['alternativa']}")
    for i, f in enumerate(dec["instrumentos"], start=1):
        ins = f["instr"]
        etiqueta = "Instrumento principal" if i == 1 else f"Opción {i}"
        nombre = " - ".join(x for x in [str(ins.get("clave", "")).strip(), str(ins.get("nombre", "")).strip()] if x)
        out.append(
            f"{etiqueta}: {nombre} | perfil/riesgo: {ins.get('perfil') or ins.get('riesgo') or 'n/d'} | "
            f"moneda: {ins.get('moneda', 'n/d')} | horizonte: {ins.get('horizonte', 'n/d')} | liquidez: {ins.get('liquidez', 'n/d')} | "
            f"rendimientos: {rendimientos_texto(ins)}"
        )
    if al.get("pendientes"):
        out.append("Pendiente de confirmar: " + "; ".join(al["pendientes"]))
    out.append(
        "INSTRUCCIÓN: usa este aliado e 'Instrumento principal'. Presenta los rendimientos con su periodo exacto; "
        "si dice 'fecha de corte no especificada', dilo así. Rendimientos pasados no garantizan rendimientos futuros."
    )
    return "\n".join(out)
