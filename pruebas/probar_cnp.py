"""Pruebas de TPV Card Not Present. Uso: python pruebas/probar_cnp.py (desde v2/)."""
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
import cnp  # noqa: E402

DATA = str(RAIZ / "data")


def ficha(giro, persona="PM", integ="Plataforma integrada", msi="si", url="https://tienda.mx", tasa="3.5", ventas="500000", cli=""):
    return (
        "Modalidad: Card Not Present\n"
        "Nombre del cliente: Cliente Prueba\n"
        f"Tipo de persona (PFAE / PM): {persona}\n"
        f"Giro: {giro}\n"
        f"URL del sitio web o tienda en línea: {url}\n"
        f"Ventas mensuales promedio: {ventas}\n"
        f"Cliente actual de Kushki (si / no): {cli}\n"
        f"Tasa a ofrecer (%): {tasa}\n"
        f"¿Requiere MSI? (si / no): {msi}\n"
        f"Integración de la plataforma del comercio (Plataforma integrada / Plataforma no integrada / Integrador Kushki): {integ}\n"
        "Observaciones:\n"
    )


def primera_linea(t):
    return t.splitlines()[0]


casos = []


def caso(nombre, cond):
    casos.append((nombre, bool(cond)))


# --- modalidad ---
caso("es_cnp detecta la modalidad", cnp.es_cnp(ficha("ropa")))
caso("TPV presencial no es CNP", not cnp.es_cnp("Nombre del cliente: X\nTipo de persona (PFAE / PM): PM\nGiro: Restaurantes\n"))

# --- giro: prohibido va primero ---
for giro in ["Tienda de armas y municiones", "Plataforma de crowdfunding", "Esquema piramidal de inversión",
             "Servicios de acompañantes", "Venta de opciones binarias", "Comercio de vida silvestre",
             "Tarjetas de regalo anónimas"]:
    r = cnp.responder(ficha(giro), DATA)
    caso(f"VETADO: {giro}", primera_linea(r).startswith("## GIRO VETADO") and "ruta de afiliación" not in r.lower())

# --- giro: restringido va primero y sigue el flujo ---
for giro in ["Hotel boutique", "Joyería en línea", "Venta de seguros", "Casino en línea", "Desarrollo de software SaaS",
             "Farmacia en línea", "Agencia de viajes", "Criptomonedas", "Bar y restaurante", "Venta de muebles"]:
    r = cnp.responder(ficha(giro), DATA)
    caso(f"RESTRINGIDO: {giro}", primera_linea(r).startswith("## GIRO RESTRINGIDO") and "## Ruta de afiliación" in r)

# --- giro no listado: no se llama "permitido" ---
for giro in ["Venta de ropa", "Cursos en línea", "Restaurantes", "Refaccionaria"]:
    r = cnp.responder(ficha(giro), DATA)
    caso(f"NO LISTADO: {giro}", "GIRO VETADO" not in r and "GIRO RESTRINGIDO" not in r and "no aparece en la lista" in r)

# --- falsos positivos conocidos ---
caso("'bar' no coincide con barbería", not cnp.clasificar_giro("Barbería", cnp.cargar(DATA)[1]) or
     all(g["id"] != "R01" for g in cnp.clasificar_giro("Barbería", cnp.cargar(DATA)[1])))
caso("prohibido gana sobre restringido",
     cnp.clasificar_giro("Tarjetas de regalo anónimas", cnp.cargar(DATA)[1])[0]["estatus"] == "prohibido")
caso("electrodomésticos no activa muebles", not cnp.clasificar_giro("Electrodomésticos", cnp.cargar(DATA)[1]))

# --- integración ---
for texto, esperado in [("Plataforma integrada", "1"), ("Plataforma no integrada", "2"), ("Partner integrado", "1"), ("Partner no integrado", "2"), ("Integrador Kushki", "3"),
                        ("opción 2", "2"), ("", ""), ("no sé", "")]:
    caso(f"integración '{texto}' -> {esperado!r}", cnp.escenario_integracion(texto) == esperado)

r1 = cnp.responder(ficha("Venta de ropa", integ="Plataforma integrada"), DATA)
r2 = cnp.responder(ficha("Venta de ropa", integ="Plataforma no integrada"), DATA)
r3 = cnp.responder(ficha("Venta de ropa", integ="Integrador Kushki"), DATA)
caso("escenario 1 omite la etapa de integración", "Integración - " not in r1 and "menos fricción" in r1)
caso("escenario 2 trae la fricción", "fricción" in r2 and "Integración - " in r2)
caso("escenario 3 menciona integradores", "integradores" in r3)

# --- datos faltantes ---
rf = cnp.responder("Modalidad: Card Not Present\nTipo de persona (PFAE / PM):\nGiro: Venta de ropa\nIntegración de la plataforma del comercio (Plataforma integrada / Plataforma no integrada / Integrador Kushki):\n", DATA)
caso("faltantes: persona e integración", "Faltan datos" in rf and "Tipo de persona" in rf and "Integración" in rf)
rh = cnp.responder("Modalidad: Card Not Present\nTipo de persona (PFAE / PM): PM\nGiro: Hotel\nIntegración de la plataforma del comercio (Plataforma integrada / Plataforma no integrada / Integrador Kushki):\n", DATA)
caso("faltantes con giro restringido: el banner sigue primero", primera_linea(rh).startswith("## GIRO RESTRINGIDO") and "Faltan datos" in rh)

# --- documentación por tipo de persona ---
rpm = cnp.responder(ficha("Venta de ropa", persona="PM"), DATA)
rpf = cnp.responder(ficha("Venta de ropa", persona="PFAE"), DATA)
caso("PM pide acta constitutiva", "- Acta constitutiva" in rpm and "persona moral" in rpm)
caso("PFAE no pide acta y lo aclara", "- Acta constitutiva" not in rpf and "no aplica a persona física" in rpf)
caso("persona moral escrita completa", "persona moral" in cnp.responder(ficha("Venta de ropa", persona="Persona moral"), DATA))
caso("siempre trae el correo de envío", "sharedservices@kushkipagos.com" in rpm)
caso("lo capturado aparece en la info básica", "https://tienda.mx" in rpm and "Sí" in rpm and "3.5%" in rpm)
caso("no inventa tasas ni comisión", "no se calcula comisión EMPRESA" in rpm and "pisos" in rpm)

caso("la guía de productos aparece en la ruta y en faltantes, no en vetado", "kushki-partners-herramientas.web.app/guia-productos" in rpm and "kushki-partners-herramientas.web.app/guia-productos" in rf and "guia-productos" not in cnp.responder(ficha("armas"), DATA))

# --- cuadro de tasa e ingreso ---
rc = cnp.responder(ficha("Restaurantes", tasa="3.0", ventas="500000"), DATA)
caso("cuadro: restaurantes piso 2.20%, comisión 0.40%, ingreso $2,000", "| Kushki | 2.20% | 3.00% | 0.40% | $2,000.00 MXN" in rc)
caso("cuadro: costo cliente = ventas x tasa", "$15,000.00 MXN |" in rc)
caso("cuadro: giro sin coincidencia usa Otros y lo avisa", "se usó 'Otros'" in cnp.responder(ficha("Cursos en línea"), DATA))
caso("cuadro: hotel boutique usa fila Hoteles 2.02%", "Piso usado: Hoteles" in cnp.responder(ficha("Hotel boutique"), DATA))
caso("cuadro: tasa bajo piso no calcula comisión", "menor al piso" in cnp.responder(ficha("Restaurantes", tasa="1.0"), DATA))
caso("cuadro: sin tasa lo pide y no inventa", "faltan: Tasa" in cnp.responder(ficha("Restaurantes", tasa=""), DATA))
caso("cuadro: giro vetado no muestra cuadro", "Cuadro de tasa" not in cnp.responder(ficha("armas"), DATA))

rs = cnp.responder(ficha("Venta de ropa", integ="", persona="PM"), DATA)
caso("cuadro sale aunque falte la integración", "Cuadro de tasa" in rs and "Faltan datos" in rs)
caso("ventas '500 mil' = 500,000", "$500,000.00" in cnp.responder(ficha("Restaurantes", ventas="500 mil"), DATA))
caso("ventas 1,200,000 con signo = 1,200,000", "$1,200,000.00" in cnp.responder(ficha("Restaurantes", ventas="$1,200,000"), DATA))

r3d = cnp.responder(ficha("Restaurantes", tasa="2.25", ventas="300000"), DATA)
caso("cuadro: 0.025% se muestra con 3 decimales y ingreso $75", "| 0.025% | $75.00 MXN" in r3d)
caso("cuadro: 0.40% sigue con 2 decimales", "| 0.40% |" in rc)

rcs = cnp.responder(ficha("Restaurantes", cli="si"), DATA)
rcn = cnp.responder(ficha("Restaurantes", cli="no"), DATA)
rcv = cnp.responder(ficha("Restaurantes"), DATA)
caso("cliente Kushki: respeta tasas establecidas", "se pueden respetar las tasas ya establecidas con Kushki" in rcs and "Cliente nuevo" not in rcs)
caso("no cliente: tasas se negocian", "Cliente nuevo para Kushki" in rcn and "se deben negociar" in rcn)
caso("sin dato: pide confirmar", "Confirma si el comercio ya es cliente" in rcv)
caso("vetado no muestra el mensaje", "Cliente actual de Kushki" not in cnp.responder(ficha("armas", cli="si"), DATA))
caso("mensaje sale aunque falten datos", "Cliente nuevo" in cnp.responder(ficha("Restaurantes", cli="no", integ=""), DATA))

fallas = [n for n, ok in casos if not ok]
for n, ok in casos:
    print(("OK    " if ok else "FALLA ") + n)
print(f"\n{len(casos) - len(fallas)} OK, {len(fallas)} con falla")
sys.exit(1 if fallas else 0)
