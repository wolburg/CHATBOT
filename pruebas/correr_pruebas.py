# Pruebas de regresión del motor de decisión (no usan OpenAI ni Gradio).
# Ejecutar desde la carpeta del proyecto:  python pruebas/correr_pruebas.py
#
# Cada caso indica el resultado esperado según los criterios.json / producto.json.
# Si EMPRESA cambia un JSON, actualiza aquí el resultado esperado y su motivo.
import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
sys.stdout.reconfigure(encoding="utf-8")

import motor  # noqa: E402

DATA = str(RAIZ / "data")
fallas = []


def check(nombre, condicion, detalle=""):
    print(("OK    " if condicion else "FALLA ") + nombre + ("" if condicion else f"  → {detalle}"))
    if not condicion:
        fallas.append(nombre)


def ficha(subtipo, **campos):
    lineas = [f"Subtipo de crédito: {subtipo}", "Nombre del cliente: Prueba"]
    lineas += [f"{k}: {v}" for k, v in campos.items()]
    return "\n".join(lineas)


def inst(r):
    return None if r is None else f"{r['institucion']} / {r['producto']}"


# ─────────────────────────────────────────────
# 1. Lectura de montos y de la ficha
# ─────────────────────────────────────────────
for texto, esperado in [("$2,000,000", 2_000_000), ("1.5 millones", 1_500_000), ("3 MDP", 3_000_000),
                        ("250k", 250_000), ("1,5 millones", 1_500_000), ("$10,000,000 MXN", 10_000_000)]:
    check(f"monto '{texto}'", motor.parse_monto(texto) == esperado, motor.parse_monto(texto))

vacia = motor.parse_ficha("Buró (excelente / bueno / regular / malo / no sabe):\nTipo de persona (PF / PFAE / PM):")
check("las opciones de la plantilla no cuentan como dato", "buro" not in vacia and "tipo_persona" not in vacia, vacia)

f = motor.parse_ficha("Edad del cliente: 40\nAntigüedad laboral o de negocio (años): 3")
check("'Antigüedad' no se confunde con 'Edad'", f.get("edad") == 40 and f.get("antiguedad_meses") == 36, f)

# ─────────────────────────────────────────────
# 2. Crédito: casos con resultado esperado
# ─────────────────────────────────────────────
PM_BASE = {"Tipo de persona": "PM", "Tipo de sociedad": "S.A. de C.V.", "Edad del solicitante o representante": 45,
           "Giro de la empresa": "comercializadora", "Ventas anuales": "30 MDP", "Buró": "excelente",
           "Meses de historial en buró": 60, "Antigüedad del negocio": "5 años", "Monto solicitado": "$2,000,000",
           "Plazo deseado": "24 meses", "Garantía disponible": "ninguna", "¿Tiene obligado solidario?": "si",
           "¿Tiene CIEC?": "si", "¿Tiene historial con Xepelin?": "no", "Urgencia": "no"}

CASOS_CREDITO = [
    # (nombre, ficha, principal esperado (prefijo) o None = no elegible, alternativa esperada (prefijo) o "")
    ("Simple PM buen perfil con obligado solidario: Hey (TIIE+7.15 ≈ 14.40%) gana por tasa a Konfío (28%)",
     ficha("Simple", **PM_BASE), "Hey Banco", "Konfío"),
    ("Simple PM sin obligado solidario: Hey no aplica → Konfío; alternativa Covalto Paramétrico (33%)",
     ficha("Simple", **{**PM_BASE, "¿Tiene obligado solidario?": "no"}), "Konfío", "Banco Covalto"),
    ("Simple PM con urgencia: Hey queda 'por confirmar' (garantía 30-60 días) → Konfío elegible va primero",
     ficha("Simple", **{**PM_BASE, "Urgencia": "si"}), "Konfío", "Banco Covalto"),
    ("Simple PM Asociación Civil: sociedad vetada en Hey",
     ficha("Simple", **{**PM_BASE, "Tipo de sociedad": "A.C."}), "Konfío", "Banco Covalto"),
    ("Simple PFAE buró regular, ventas 1.8M, 300k: nadie cumple",
     ficha("Simple", **{"Tipo de persona": "PFAE", "Edad del solicitante o representante": 30, "Ventas anuales": "1.8 millones",
                        "Buró": "regular", "Antigüedad del negocio": "1 año", "Monto solicitado": "300,000", "Plazo deseado": "12 meses",
                        "¿Tiene CIEC?": "si", "¿Tiene historial con Xepelin?": "no", "¿Tiene obligado solidario?": "no"}), None, ""),
    ("Simple con historial Xepelin: Xepelin aparece (sujeto a confirmar PFAE)",
     ficha("Simple", **{"Tipo de persona": "PFAE", "Buró": "regular", "Monto solicitado": "300,000", "Plazo deseado": "12 meses",
                        "¿Tiene historial con Xepelin?": "si"}), "Xepelin", ""),
    ("Simple PM agro 10M con garantía hipotecaria: Hey (14.40%) y alternativa Covalto Agro (24%)",
     ficha("Simple", **{**PM_BASE, "Giro de la empresa": "agrícola", "Ventas anuales": "50 MDP", "Monto solicitado": "10 MDP",
                        "Plazo deseado": "48 meses", "Garantía disponible": "hipotecaria"}), "Hey Banco", "Banco Covalto / Crédito Agro"),

    ("Revolvente PM importador con obligado: Hey (15.40%) gana por tasa a Finkargo (22.8%)",
     ficha("Revolvente", **{"Tipo de persona": "PM", "Tipo de sociedad": "S.A. de C.V.", "Edad del solicitante o representante": 50,
                            "Ventas anuales": "60 MDP", "Giro del negocio": "importadora de refacciones", "Buró": "bueno",
                            "Meses de historial en buró": 40, "Línea deseada": "3,000,000", "¿Tiene obligado solidario?": "si",
                            "¿Tiene CIEC?": "si", "¿Es importador?": "si", "Importaciones anuales (USD)": "400,000",
                            "Importaciones marítimas por año": 10, "Años importando": 4, "Monto a financiar en USD": "150,000",
                            "Tipo de mercancía": "refacciones automotrices", "¿Cartera principal con sector público?": "no",
                            "¿Utilidad en los últimos 2 años?": "si", "Urgencia": "no"}), "Hey Banco", "Finkargo"),
    ("Revolvente PM importador SIN obligado: Finkargo principal",
     ficha("Revolvente", **{"Tipo de persona": "PM", "Buró": "bueno", "Línea deseada": "3,000,000", "¿Tiene obligado solidario?": "no",
                            "¿Tiene CIEC?": "si", "¿Es importador?": "si", "Importaciones anuales (USD)": "400,000",
                            "Importaciones marítimas por año": 10, "Años importando": 4, "Monto a financiar en USD": "150,000",
                            "Tipo de mercancía": "refacciones", "¿Cartera principal con sector público?": "no",
                            "¿Utilidad en los últimos 2 años?": "si"}), "Finkargo", ""),
    ("Revolvente importador de perecederos: Finkargo excluido por mercancía",
     ficha("Revolvente", **{"Tipo de persona": "PM", "Buró": "bueno", "Línea deseada": "3,000,000", "¿Tiene obligado solidario?": "no",
                            "¿Tiene CIEC?": "si", "¿Es importador?": "si", "Importaciones anuales (USD)": "400,000",
                            "Importaciones marítimas por año": 10, "Años importando": 4, "Monto a financiar en USD": "150,000",
                            "Tipo de mercancía": "perecederos (fruta fresca)", "¿Cartera principal con sector público?": "no",
                            "¿Utilidad en los últimos 2 años?": "si"}), None, ""),
    ("Revolvente PFAE buró malo: nadie cumple",
     ficha("Revolvente", **{"Tipo de persona": "PFAE", "Buró": "malo", "Línea deseada": "200,000", "¿Es importador?": "no",
                            "¿Tiene obligado solidario?": "no"}), None, ""),

    ("Auto PF formal, 20% enganche, nuevo: Hey Auto (13.49%) y alternativa GPI Tradicional (1.74% mensual)",
     ficha("Automotriz", **{"Tipo de persona": "PF", "Edad del cliente": 35, "¿Comprueba ingresos?": "si",
                            "Antigüedad laboral o de negocio": "3 años", "Buró": "bueno", "Valor del vehículo": "500,000",
                            "Enganche disponible": "100,000", "Plazo deseado": "48 meses", "Condición del vehículo": "nuevo",
                            "Antigüedad del vehículo (años)": 0, "Ubicación": "Zapopan", "¿Cliente GPI actual o anterior?": "no",
                            "¿Crédito activo con GPI?": "no", "¿Acepta dejar el vehículo en resguardo?": "no"}),
     "Hey Banco", "Credimóvil (GPI) / Crédito Automotriz Tradicional"),
    ("Auto PF informal buró malo, 40% enganche, usado 90k: GPI Credimóvil Sí; alternativa GPI Voy Por Ti; AKISI nunca primero",
     ficha("Automotriz", **{"Tipo de persona": "PF", "Edad del cliente": 40, "¿Comprueba ingresos?": "no", "Buró": "malo",
                            "Valor del vehículo": "90,000", "Enganche disponible": "40%", "Plazo deseado": "36 meses",
                            "Condición del vehículo": "usado", "Antigüedad del vehículo (años)": 6, "Ubicación": "Guadalajara",
                            "¿Cliente GPI actual o anterior?": "no", "¿Crédito activo con GPI?": "no",
                            "¿Acepta dejar el vehículo en resguardo?": "si"}),
     "Credimóvil (GPI) / Credimóvil Sí", "Credimóvil (GPI) / Voy Por Ti"),

    ("Crédito TPV, ambos cumplen y prioriza rapidez: Hay Cash principal (regla EMPRESA)",
     ficha("Crédito TPV", **{"Tipo de persona": "PFAE", "Monto solicitado": "500,000", "Plazo": "12 meses", "Antigüedad TPV": "24 meses",
                             "Antigüedad en el mismo local (años)": 4, "Ventas mensuales por TPV": "300,000", "Giro del negocio": "restaurante",
                             "Buró": "bueno", "¿El cliente prioriza rapidez o proceso digital?": "si"}), "Hay Cash", "Anticipa"),
    ("Crédito TPV, ambos cumplen sin prioridad de rapidez: Anticipa (desde 22%) gana a Hay Cash (desde 24%)",
     ficha("Crédito TPV", **{"Tipo de persona": "PFAE", "Monto solicitado": "500,000", "Plazo": "12 meses", "Antigüedad TPV": "24 meses",
                             "Antigüedad en el mismo local (años)": 4, "Ventas mensuales por TPV": "300,000", "Giro del negocio": "restaurante",
                             "Buró": "bueno", "¿El cliente prioriza rapidez o proceso digital?": "no"}), "Anticipa", "Hay Cash"),
    ("Crédito TPV giro 'Bar': vetado en Anticipa (Bares) → Hay Cash",
     ficha("Crédito TPV", **{"Tipo de persona": "PFAE", "Monto solicitado": "500,000", "Plazo": "12 meses", "Antigüedad TPV": "24 meses",
                             "Antigüedad en el mismo local (años)": 4, "Ventas mensuales por TPV": "300,000", "Giro del negocio": "Bar",
                             "Buró": "bueno"}), "Hay Cash", ""),
    ("Crédito TPV giro transporte: vetado en Hay Cash (Transporte y logística) → Anticipa",
     ficha("Crédito TPV", **{"Tipo de persona": "PFAE", "Monto solicitado": "500,000", "Plazo": "12 meses", "Antigüedad TPV": "24 meses",
                             "Antigüedad en el mismo local (años)": 4, "Ventas mensuales por TPV": "300,000", "Giro del negocio": "transporte de carga",
                             "Buró": "bueno", "¿El cliente prioriza rapidez o proceso digital?": "si"}), "Anticipa", ""),
    ("Crédito TPV monto 3x ventas: excede 2.5x en ambos",
     ficha("Crédito TPV", **{"Tipo de persona": "PFAE", "Monto solicitado": "900,000", "Plazo": "12 meses", "Antigüedad TPV": "24 meses",
                             "Ventas mensuales por TPV": "300,000", "Giro del negocio": "restaurante", "Buró": "bueno"}), None, ""),

    ("E-commerce seller ML 150k/mes: Creizer",
     ficha("E-commerce", **{"Tipo de persona": "PFAE", "Edad del solicitante o representante": 30, "Giro del negocio": "ropa",
                            "Plataforma": "MercadoLibre", "Ventas mensuales por plataforma": "150,000", "Antigüedad en el marketplace": "12 meses",
                            "Buró": "bueno", "Monto solicitado": "300,000", "Plazo": "6 meses", "¿Tiene obligado solidario?": "si"}), "Creizer", ""),
    ("E-commerce con ventas de 80k/mes: no cumple el mínimo de 100k",
     ficha("E-commerce", **{"Tipo de persona": "PFAE", "Edad del solicitante o representante": 30, "Plataforma": "Amazon",
                            "Ventas mensuales por plataforma": "80,000", "Antigüedad en el marketplace": "12 meses", "Buró": "bueno",
                            "Monto solicitado": "300,000", "Plazo": "6 meses", "¿Tiene obligado solidario?": "si"}), None, ""),
]

HIP = {"Tipo de persona": "PF", "Edad del cliente": 35, "Ingreso mensual comprobable": "80,000",
       "Antigüedad laboral o de negocio (años)": 5, "Buró": "bueno", "Ubicación del inmueble": "Zapopan",
       "¿Usa Infonavit / Cofinavit?": "no"}
CASOS_CREDITO += [
    ("Hipotecario adquisición 3M / valor 4M (enganche 25%): Santander (desde 10.25%) y HSBC (10.30% perfil intermedio); Banamex ya no gana por la tasa Gold",
     ficha("Hipotecario", **{**HIP, "Destino": "adquisición", "Monto solicitado": "3,000,000", "Plazo deseado (años)": 20,
                            "Valor del inmueble o garantía": "4,000,000"}), "Santander", "HSBC"),
    ("Hipotecario adquisición 2M / valor 4M (enganche 50%): HSBC 9.65% (aforo ≤ 70%) y Afirme 9.95%",
     ficha("Hipotecario", **{**HIP, "Destino": "adquisición", "Monto solicitado": "2,000,000", "Plazo deseado (años)": 15,
                            "Valor del inmueble o garantía": "4,000,000"}), "HSBC", "Afirme"),
    ("Hipotecario 12M / valor 20M: ya NO es 'no elegible' automático; HSBC (aforo 60% ≤ 70%) y Santander; Mifel excluido (> 9M)",
     ficha("Hipotecario", **{**HIP, "Destino": "adquisición", "Monto solicitado": "12 MDP", "Plazo deseado (años)": 20,
                            "Valor del inmueble o garantía": "20 MDP"}), "HSBC", "Santander"),
    ("Hipotecario liquidez sin ser cliente Banamex: Banamex excluido; Mifel 11.81% y HSBC 12.00%",
     ficha("Hipotecario", **{**HIP, "Edad del cliente": 50, "Destino": "liquidez", "Monto solicitado": "1,000,000", "Plazo deseado (años)": 10,
                            "Valor del inmueble o garantía": "3,000,000"}), "Mifel", "HSBC"),
    ("Hipotecario sustitución con nómina Banamex (aforo 50%): Banamex 9.80% gana; alternativa Afirme 9.95%",
     ficha("Hipotecario", **{**HIP, "Destino": "sustitución de hipoteca", "Monto solicitado": "2,000,000", "Plazo deseado (años)": 15,
                            "Valor del inmueble o garantía": "4,000,000", "Banco de nómina": "Banamex"}), "Banamex", "Afirme"),
    ("Hipotecario Persona Moral: solo HSBC (sujeto a confirmar: el acreditado es el dueño)",
     ficha("Hipotecario", **{**HIP, "Tipo de persona": "PM", "Destino": "adquisición", "Monto solicitado": "3,000,000",
                            "Plazo deseado (años)": 15, "Valor del inmueble o garantía": "5,000,000"}), "HSBC", ""),
    ("Hipotecario buró malo: nadie cumple",
     ficha("Hipotecario", **{**HIP, "Buró": "malo", "Destino": "adquisición", "Monto solicitado": "2,000,000",
                            "Plazo deseado (años)": 15, "Valor del inmueble o garantía": "4,000,000"}), None, ""),
]

principales = []
for nombre, texto, esp_principal, esp_alt in CASOS_CREDITO:
    d = motor.decidir_credito(texto, DATA)
    p, a = inst(d["principal"]), inst(d["alternativa"])
    principales.append(p)
    ok_p = (p is None) if esp_principal is None else (p is not None and p.startswith(esp_principal))
    ok_a = (not esp_alt) or (a is not None and a.startswith(esp_alt))
    check(f"[crédito] {nombre}", ok_p and ok_a, f"principal={p} | alternativa={a}")
    if esp_principal is None:
        check(f"[crédito]   └ el texto al modelo dice 'NO ELEGIBLE'", "NO ELEGIBLE" in motor.texto_decision_credito(d))

distintos = {x.split(" / ")[0] for x in principales if x}
check(f"[crédito] variedad: {len(distintos)} instituciones distintas como principal ({', '.join(sorted(distintos))})", len(distintos) >= 8)

# AKISI (último recurso) nunca debe quedar por encima de otro producto viable
d = motor.decidir_credito(CASOS_CREDITO[12][1], DATA)
viables = [r for r in d["resultados"] if r["estado"] != "no_elegible"]
check("[crédito] AKISI queda al final de los viables", viables and viables[-1]["producto_id"] == "AKISI", [r["producto_id"] for r in viables])

# Banamex: la oferta preferente vencida y el segmento Gold no se usan como tasa
d = motor.decidir_credito(CASOS_CREDITO[-7][1], DATA)
banamex = next(r for r in d["resultados"] if r["institucion"] == "Banamex")
check("[crédito] Banamex no usa 9.25% (Gold) ni 10.25% (oferta vencida)", banamex["tasa_ref"] not in (9.25, 10.25), banamex["tasa_ref"])
check("[crédito] Banamex avisa que la oferta preferente venció", any("31/03/2026" in x for x in banamex["avisos"]))

# ─────────────────────────────────────────────
# 3. Inversión
# ─────────────────────────────────────────────
INV = json.load(open(RAIZ / "data/inversion/general/producto.json", encoding="utf-8"))


def ficha_inv(monto, perfil, horizonte="", liquidez="", exposicion="", sofisticado="no", banco="", pais=""):
    return "\n".join([
        "Nombre del cliente: Prueba", f"Monto: {monto}", f"Perfil de riesgo (conservador / moderado / agresivo): {perfil}",
        f"Sofisticado o no: {sofisticado}", f"País de la inversión (México / Estados Unidos): {pais}",
        f"¿Prefiere institución bancaria? (si / no): {banco}", f"Horizonte (corto / mediano / largo plazo, o años): {horizonte}",
        f"¿Necesita liquidez? (si / no / media): {liquidez}", f"Exposición (global / local): {exposicion}",
    ])


CASOS_INV = [
    # (nombre, ficha, aliado esperado, condición sobre el nivel de riesgo del instrumento principal)
    ("'$3 MDP' conservador con preferencia bancaria → GUTEL (antes se leía como $3 → GBM)",
     ficha_inv("$3 MDP", "conservador", "largo", "no", "local", banco="si"), "GUTEL", lambda n: n <= 3),
    ("'1.5 millones' → GBM", ficha_inv("1.5 millones", "conservador", "corto", "si", "local"), "GBM", lambda n: n <= 3),
    ("$1.5M agresivo global → GBM con renta variable", ficha_inv("1,500,000", "agresivo", "10 años", "no", "global", "si"), "GBM", lambda n: n >= 5),
    ("$2.5M agresivo global → LAKPA, nunca un fondo de bonos", ficha_inv("2,500,000", "agresivo", "largo plazo", "no", "global", "si"), "LAKPA", lambda n: n >= 5),
    ("$2.5M conservador → LAKPA (GUTEL requiere $3M)", ficha_inv("2,500,000", "conservador", "corto plazo", "si", "local"), "LAKPA", lambda n: n <= 3),
    ("$5M conservador sin indicar preferencia bancaria → LAKPA y pide confirmar preferencia",
     ficha_inv("5,000,000", "conservador", "largo plazo", "no", "local"), "LAKPA", lambda n: n <= 3),
    ("$5M moderado → LAKPA con alternativa GUTEL (GUTEL atiende moderado según JSON)",
     ficha_inv("5,000,000", "moderado", "mediano plazo", "media", "global"), "LAKPA", lambda n: 3 <= n <= 5),
    ("Estados Unidos 50,000 USD moderado → GBM", ficha_inv("50,000", "moderado", "mediano", "media", "global", pais="Estados Unidos"), "GBM", lambda n: 3 <= n <= 5),
]
for nombre, texto, aliado, cond_nivel in CASOS_INV:
    d = motor.decidir_inversion(texto, INV)
    al = d["aliado"]["principal"]
    nivel = d["instrumentos"][0]["nivel"] if d["instrumentos"] else None
    nombre_instr = (d["instrumentos"][0]["instr"].get("clave") or d["instrumentos"][0]["instr"].get("nombre")) if d["instrumentos"] else None
    check(f"[inversión] {nombre}", al == aliado and nivel is not None and cond_nivel(nivel), f"aliado={al} instrumento={nombre_instr} nivel={nivel}")

d = motor.decidir_inversion(ficha_inv("5,000,000", "conservador", "largo plazo", "no", "local"), INV)
check("[inversión] pide confirmar preferencia bancaria cuando falta", any("bancaria" in p for p in d["aliado"]["pendientes"]))
d = motor.decidir_inversion(ficha_inv("5,000,000", "moderado", "mediano", "media", "global"), INV)
check("[inversión] alternativa GUTEL para moderado ≥ $3M", d["aliado"]["alternativa"] == "GUTEL", d["aliado"])
d = motor.decidir_inversion(ficha_inv("", "moderado"), INV)
check("[inversión] sin monto no asigna aliado", d["aliado"]["principal"] is None and "Monto" in d["faltan"])
txt = motor.texto_decision_inversion(motor.decidir_inversion(ficha_inv("1,500,000", "conservador", "corto", "si", "local"), INV))
check("[inversión] YTD se presenta sin inventar fecha de corte", "fecha de corte no especificada" in txt)

# ─────────────────────────────────────────────
# 4. Funciones de app.py (búsqueda web, memoria, validación) sin dependencias externas
# ─────────────────────────────────────────────
src = (RAIZ / "app.py").read_text(encoding="utf-8")
arbol = ast.parse(src)
NECESARIAS = {"es_duda_regulatoria", "detectar_tipo_duda", "_clave_cache", "_nivel_confianza", "institucion_coincide",
              "extract_institucion_from_response", "_reemplazar_linea", "forzar_institucion_credito", "reset_memory",
              "update_client_profile", "extract_cliente_from_ficha"}
ns = {"re": re, "hashlib": hashlib, "norm_text": motor.norm_text, "motor": motor}
for nodo in arbol.body:
    if isinstance(nodo, ast.Assign) and any(getattr(t, "id", "") in ("TEMAS_REGULATORIOS", "DOMINIOS_OFICIALES") for t in nodo.targets):
        exec(compile(ast.Module([nodo], []), "app.py", "exec"), ns)
    if isinstance(nodo, ast.FunctionDef) and nodo.name in NECESARIAS:
        exec(compile(ast.Module([nodo], []), "app.py", "exec"), ns)

check("[web] 'satisfecho' no activa el tema SAT", not ns["es_duda_regulatoria"]("el cliente está satisfecho con la tasa"))
check("[web] 'deducible ante el SAT' sí es tema regulatorio", ns["es_duda_regulatoria"]("¿es deducible ante el SAT?"))
check("[web] duda normal del caso queda interna", ns["detectar_tipo_duda"]("¿qué documentos pide Konfío?") == "interna")
check("[web] 'busca en internet' activa la web", ns["detectar_tipo_duda"]("busca en internet los requisitos de Konfío") != "interna")
k1 = ns["_clave_cache"]("¿es deducible?", "Crédito", "Simple", "Nombre del cliente: A", "rec A")
k2 = ns["_clave_cache"]("¿es deducible?", "Crédito", "Simple", "Nombre del cliente: B", "rec B")
check("[web] la caché no mezcla clientes distintos", k1 != k2)
check("[web] confianza Alta solo con fuente oficial", ns["_nivel_confianza"]([{"url": "https://www.sat.gob.mx/x", "titulo": ""}]).startswith("Alta"))
check("[web] confianza Media con fuentes no oficiales", ns["_nivel_confianza"]([{"url": "https://blog.ejemplo.com", "titulo": ""}]).startswith("Media"))
check("[web] confianza Baja sin URLs", ns["_nivel_confianza"]([]).startswith("Baja"))

dec = motor.decidir_credito(CASOS_CREDITO[12][1], DATA)
check("[validación] reconoce 'Credimóvil (GPI)' aunque el modelo escriba 'GPI'",
      ns["institucion_coincide"]("- Institución: GPI Credimóvil", dec))
check("[validación] detecta cuando el modelo cambia de institución",
      not ns["institucion_coincide"]("- Institución: Hey Banco", dec))
dec_hey = motor.decidir_credito(CASOS_CREDITO[0][1], DATA)
check("[validación] palabras genéricas no cuentan: 'Banco Inventado' ≠ 'Hey Banco'",
      not ns["institucion_coincide"]("- Institución: Banco Inventado", dec_hey))
corregido = ns["forzar_institucion_credito"]("- Institución: Hey Banco\nPOR QUÉ SÍ", dec)
check("[validación] corrige la línea Institución y lo anota", "Credimóvil (GPI)" in corregido and "NOTA DEL SISTEMA" in corregido)

mem = ns["reset_memory"]()
mem = ns["update_client_profile"](mem, "Crédito", "Nombre del cliente: Ana\nBuró: bueno")
mem["history"].append({"role": "assistant", "content": "- Institución: Konfío"})
mem = ns["update_client_profile"](mem, "Crédito", "Nombre del cliente: Luis\nBuró: malo")
check("[memoria] cliente nuevo no hereda historial ni datos del anterior",
      mem["history"] == [] and mem["client_profile"].get("Buró") == "malo" and "Ana" not in json.dumps(mem, ensure_ascii=False))

# ─────────────────────────────────────────────
# 4b. Arrendamiento y Factoraje (mismo motor de reglas)
# ─────────────────────────────────────────────
ARR_BASE = {
    "Tipo de persona (PF / PFAE / PM)": "PM", "Edad del solicitante o representante": "45",
    "Ingreso mensual": "900,000", "Ventas anuales (si es PFAE / PM)": "12 MDP",
    "Antigüedad del negocio o empleo": "5 años", "Ubicación (estado)": "Jalisco",
    "Tipo de activo (vehículo, maquinaria, equipo médico, cómputo, agrícola)": "3 camionetas de reparto",
    "Condición del activo (nuevo / seminuevo)": "nuevo", "Antigüedad del activo (años)": "0",
    "¿Quiere quedarse con el activo?": "no", "Valor del activo": "1,500,000",
    "Enganche deseado (monto o %)": "20%", "Plazo deseado (meses)": "36",
    "Buró (excelente / bueno / regular / malo / sin historial / no sabe)": "excelente",
    "Giro (si aplica)": "distribuidora de abarrotes",
}
FAC_BASE = {
    "Tipo de persona (PF / PFAE / PM)": "PM", "Giro del negocio": "fabricante de empaques",
    "Facturación mensual": "2,000,000", "Meses de operación continua": "36",
    "Plazo al pago de facturas(dias)": "60", "Monto de factura(s)": "800,000", "Moneda (MXN / USD / EUR)": "MXN",
    "¿Tiene cuentas por cobrar?": "si", "¿Quiere pagar proveedores?": "no",
    "Buró (excelente / bueno / regular / malo / no sabe)": "bueno",
    "¿Es PEP el representante o algún accionista? (si / no)": "no", "Ventas con gobierno (%)": "10",
    "¿Tiene CIEC? (si / no)": "si",
}


def ficha_otro(base, **cambios):
    campos = dict(base)
    for k, v in cambios.items():
        llave = next(x for x in campos if x.startswith(k))
        campos[llave] = v
    return "Nombre del cliente: Prueba\n" + "\n".join(f"{k}: {v}" for k, v in campos.items())


CASOS_OTROS = [
    # (producto, nombre, ficha, principal esperado, alternativa esperada)
    ("Arrendamiento", "PM flotilla Jalisco 36m → Vanrenta (18-21%) antes que CABB (26%)",
     ficha_otro(ARR_BASE), "Vanrenta", "CABB Arrenda"),
    ("Arrendamiento", "Mismo cliente en Veracruz → Vanrenta no opera; CABB y Solufi",
     ficha_otro(ARR_BASE, **{"Ubicación": "Veracruz"}), "CABB Arrenda", "Grupo Solufi"),
    ("Arrendamiento", "PFAE 1 año, buró regular, 10% inicial → solo Solufi (buró flexible)",
     ficha_otro(ARR_BASE, **{"Tipo de persona": "PFAE", "Edad": "35", "Ventas anuales": "1.4 millones",
                             "Antigüedad del negocio": "1 año", "Tipo de activo": "pickup", "Valor del activo": "600,000",
                             "Enganche": "10%", "Plazo": "48", "Buró": "regular"}), "Grupo Solufi", None),
    ("Arrendamiento", "Equipo médico con 15% inicial → nadie (20% mínimo en equipo; Solufi solo vehículos)",
     ficha_otro(ARR_BASE, **{"Tipo de activo": "equipo de rayos X", "Enganche": "15%", "Plazo": "48",
                             "Giro": "clínica de diagnóstico"}), None, None),
    ("Arrendamiento", "Equipo médico con 20% inicial a 48m → Vanrenta; CABB 22%",
     ficha_otro(ARR_BASE, **{"Tipo de activo": "equipo de rayos X", "Enganche": "20%", "Plazo": "48",
                             "Giro": "clínica de diagnóstico"}), "Vanrenta", "CABB Arrenda"),
    ("Arrendamiento", "Giro gobierno → vetado en los 3",
     ficha_otro(ARR_BASE, **{"Giro": "gobierno municipal"}), None, None),
    ("Arrendamiento", "Seminuevo de 5 años → CABB fuera (máx. ~3 años)",
     ficha_otro(ARR_BASE, **{"Condición": "seminuevo", "Antigüedad del activo": "5", "Ubicación": "Veracruz"}),
     "Grupo Solufi", None),
    ("Factoraje", "PM con cuentas por cobrar → Xepelin factoraje directo",
     ficha_otro(FAC_BASE), "Xepelin / Factoraje — Adelanto", None),
    ("Factoraje", "Pago a proveedores en USD → Xepelin factoraje inverso",
     ficha_otro(FAC_BASE, **{"¿Tiene cuentas": "no", "¿Quiere pagar": "si", "Moneda": "USD"}),
     "Xepelin / Factoraje Inverso", None),
    ("Factoraje", "60% de ventas con gobierno → no elegible",
     ficha_otro(FAC_BASE, **{"Ventas con gobierno": "60"}), None, None),
    ("Factoraje", "PFAE con $250k/mes y 8 meses → no elegible",
     ficha_otro(FAC_BASE, **{"Tipo de persona": "PFAE", "Facturación mensual": "250,000",
                             "Meses de operación": "8"}), None, None),
    ("Factoraje", "Buró malo → no elegible (máx. MOP 4)",
     ficha_otro(FAC_BASE, **{"Buró": "malo"}), None, None),
    ("Factoraje", "Socio PEP → no elegible",
     ficha_otro(FAC_BASE, **{"¿Es PEP": "si"}), None, None),
]
for producto, nombre, texto, esp_principal, esp_alt in CASOS_OTROS:
    d = motor.decidir_producto(texto, DATA, producto)
    p, a = inst(d["principal"]), inst(d["alternativa"])
    ok_p = (p is None) if esp_principal is None else (p is not None and p.startswith(esp_principal))
    ok_a = (not esp_alt) or (a is not None and a.startswith(esp_alt))
    check(f"[{producto.lower()}] {nombre}", ok_p and ok_a, f"principal={p} | alternativa={a}")
    if esp_principal is None:
        check(f"[{producto.lower()}]   └ el texto al modelo dice 'NO ELEGIBLE'", "NO ELEGIBLE" in motor.texto_decision_credito(d))

d = motor.decidir_producto(ficha_otro(ARR_BASE, **{"¿Quiere quedarse": "si"}), DATA, "Arrendamiento")
check("[arrendamiento] si quiere quedarse con el activo, se advierte que en puro es de la arrendadora",
      "quiere quedarse con el activo" in motor.texto_decision_credito(d))
d = motor.decidir_producto(ficha_otro(ARR_BASE), DATA, "Arrendamiento")
check("[arrendamiento] la comisión EMPRESA no gana: Solufi (4%) no es principal si hay tasa menor",
      d["principal"]["institucion"] != "Grupo Solufi")

# ─────────────────────────────────────────────
# 5. Fuentes de criterios.json
# ─────────────────────────────────────────────
r = subprocess.run([sys.executable, "-I", str(RAIZ / "pruebas" / "verificar_fuentes.py")], capture_output=True, text=True, encoding="utf-8")
check("[datos] todas las 'fuente' de criterios.json existen en su producto.json", r.returncode == 0, r.stdout[-400:])

print(f"\n{'TODO OK' if not fallas else f'{len(fallas)} FALLA(S)'}")
sys.exit(1 if fallas else 0)
