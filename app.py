# app.py
# =========================
# Chatbot EMPRESA (RAG + FAISS) + memoria conversacional
# ========================
import os
import re
import json
import unicodedata 
from pathlib import Path

import numpy as np
import pandas as pd
import tiktoken   
import faiss
import gradio as gr
import fitz  
from dotenv import load_dotenv
from openai import OpenAI
import html as _html

import sqlite3
from datetime import datetime
import time, hashlib

import motor
import auditor
import cnp
from motor import strip_accents, norm_text, parse_monto


# =========================
# Config general
# =========================
DATA_ROOT = "data"

EMBED_MODEL = "text-embedding-3-small"
CHAT_MODEL = "gpt-5.2"
WEB_MODEL = "gpt-5.2"

# Tokenización / chunking
encoder = tiktoken.encoding_for_model(EMBED_MODEL)
CHUNK_TOKENS = 450
CHUNK_OVERLAP = 60
EMBED_MAX_TOKENS = 7800

# Retrieval
K_GENERAL = 12
K_ENTITY = 6
K_KEYWORD = 4
MAX_CONTEXT_CHUNKS = 25

# Contexto comercial / ventas
K_SALES = 24
MAX_SALES_CHUNKS = 8

PRODUCT_OPTIONS = ["Divisas", "TPV", "Inversión", "Factoraje", "Arrendamiento", "Crédito"]

CREDIT_SUBTYPES = ["Hipotecario", "Automotriz", "Simple", "Crédito TPV", "Revolvente", "E-commerce"]

TPV_SUBTYPES = ["Presencial", "Card Not Present"]


SALES_KIT_NAMES = {
    "Kit de ventas.pdf",
    "Kit de ventas 2.pdf",
}


# =========================
# Historial de uso
# =========================
PERSIST_DIR = "/data"
DB_PATH = os.path.join(PERSIST_DIR, "historial.db")

os.makedirs(PERSIST_DIR, exist_ok=True)

def init_db():
    con = sqlite3.connect(DB_PATH)
    con.execute("""
        CREATE TABLE IF NOT EXISTS historial (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            asesor    TEXT,
            cliente   TEXT,
            producto  TEXT,
            resumen   TEXT,
            fecha     TEXT
        )
    """)

    cols = [row[1] for row in con.execute("PRAGMA table_info(historial)").fetchall()]
    if "cliente" not in cols:
        con.execute("ALTER TABLE historial ADD COLUMN cliente TEXT")
    
    con.commit(); con.close()

    
def registrar_consulta(asesor, cliente, producto, resumen):
    con = sqlite3.connect(DB_PATH)

    fecha = datetime.now().strftime("%d/%m/%Y")

    con.execute(
        "INSERT INTO historial (asesor, cliente, producto, resumen, fecha) VALUES (?,?,?,?,?)",
        (asesor, cliente, producto, resumen[:200], fecha)
    )
    con.commit(); con.close()

init_db()

def exportar_csv(request: gr.Request):
    username = request.username if request else ""

    if username != "admin":
        raise gr.Error("No tienes permisos para descargar el historial.")

    import csv

    con = sqlite3.connect(DB_PATH)
    rows = con.execute("""
        SELECT id, asesor, cliente, producto, resumen, fecha
        FROM historial
        ORDER BY id DESC
    """).fetchall()
    con.close()

    path = os.path.join(PERSIST_DIR, "historial_arqia.csv")

    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["id", "asesor", "cliente", "producto", "resumen", "fecha"])
        w.writerows(rows)

    return gr.update(visible=True, value=path)


def is_admin_user(request: gr.Request):
    username = request.username if request else ""
    return gr.update(visible=(username == "admin"))

def get_producto_historial(product, credit_subtype, ficha):
    if product == "Crédito":
        subtipo = credit_subtype or ""

        if not subtipo:
            familia = infer_family(product, ficha)
            mapa = {
                "hipotecario": "Hipotecario",
                "automotriz": "Automotriz",
                "simple": "Simple",
                "tpv": "Crédito TPV",
                "revolvente": "Revolvente",
                "ecommerce": "E-commerce",
            }
            return mapa.get(familia, "Crédito")

        return subtipo

    if product == "TPV" and cnp.es_cnp(ficha):
        return "TPV Card Not Present"

    return product

def vaciar_historial(request: gr.Request):
    username = request.username if request else ""

    if username != "admin":
        raise gr.Error("No tienes permisos para vaciar el historial.")

    con = sqlite3.connect(DB_PATH)
    con.execute("DELETE FROM historial")
    con.commit()
    con.close()

    return "Historial vaciado correctamente."

def extract_cliente_from_ficha(ficha: str) -> str:
    for raw_line in (ficha or "").splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue

        key, value = line.split(":", 1)
        key_n = norm_text(key)

        if "nombre del cliente" in key_n or key_n == "cliente":
            return value.strip()

    return "No especificado"

# =========================
# Prompt del sistema
# =========================
SYSTEM_PROMPT = """
Eres un asesor experto en productos financieros de EMPRESA.

REGLAS PRINCIPALES
1) Responde usando EXCLUSIVAMENTE el CONTEXTO proporcionado. No inventes.
2) Si un dato específico no aparece en el contexto, escribe exactamente: "No especificado en los documentos".
3) Tu objetivo es DICTAMINAR y RECOMENDAR el producto MÁS compatible.
4) Si el contexto incluye un producto/institución claramente identificable, DEBES mencionarlo explícitamente.
5) Si el usuario pide comparación, compara solo lo que aparezca en el contexto y señala faltantes por institución.
6) Si el producto seleccionado es Inversión, NO uses información de otros productos salvo que el contexto lo indique explícitamente como inversión.
7) Si el asesor hace una pregunta de seguimiento, conserva el contexto previo del mismo cliente.
8) Si el usuario modifica un dato, considera el nuevo dato como el vigente.
9) Prioriza la información estructurada proveniente de JSON. Usa PDF como soporte o ampliación.
10) Antes del veredicto, incluye un breve RESUMEN DEL PRODUCTO usando la definición o descripción disponible en la guía comercial del producto.
11) En el campo "Institución" debes elegir UNA sola institución principal, la más compatible con el caso.
12) Si existen otras opciones viables, colócalas únicamente en "ALTERNATIVA".
13) Si mencionas score, tasa, CAT, comisiones, penalización o cualquier dato numérico, debe coincidir explícitamente con el contexto. 
14) Si el dato no aparece de forma explícita, escribe exactamente: "No especificado en los documentos".
15) No inventes umbrales, rangos ni benchmarks.
16) Incluye la comisión EMPRESA cuando aparezca en el contexto; si dice "POR CONFIRMAR", escríbelo así. La comisión EMPRESA solo sirve para desempatar entre opciones equivalentes, nunca pesa más que la tasa o la elegibilidad del cliente.
17) Si el contexto incluye una DECISIÓN DETERMINÍSTICA, es obligatoria: usa su institución PRINCIPAL en "Institución" y su ALTERNATIVA en "ALTERNATIVA", sin cambiar el orden. Tu trabajo es explicarla con los documentos.
18) Si el cliente no cumple con algún mínimo del producto, escribe "Cliente no elegible" y el motivo.
19) En productos con giros vetados, analízalo y considéralo cliente no elegible por esa razón.
20) En divisas, en "POR QUÉ SÍ" no incluyas el nombre de la moneda; si el volumen es mayor a 180000, recomienda el esquema de iguala.
21) Cada fragmento del contexto empieza con [Aliado: ...]. Atribuye cada dato solo al aliado de su fragmento.
22) Si presentas rendimientos, indica su periodo exacto (por ejemplo "2025" o "enero 2026"). Si el documento no da fecha de corte, dilo.

Si el producto seleccionado es Inversión:
- usa el aliado y el instrumento de la DECISIÓN DETERMINÍSTICA DE INVERSIÓN
- nunca recomiendes GUTEL si el monto es menor a $3,000,000 MXN
- nunca recomiendes LAKPA si el monto es menor a $2,000,000 MXN salvo que el contexto diga otra cosa
- además de la institución, devuelve el instrumento, fondo o portafolio indicado en la decisión

FORMATO DE RESPUESTA (OBLIGATORIO)
RESUMEN DEL PRODUCTO
- <explicación breve, clara y comercial del producto>

Listo Empresaciano este es mi veredicto
- Producto recomendado: <producto>
- Institución: <una sola institución>
- Instrumento recomendado: <fondo / portafolio / cartera o "No especificado en los documentos">
- Destino/uso: <destino>

POR QUÉ SÍ (match con el perfil)
- <bullet>
- <bullet>

CONDICIONES CLAVE (solo si aparecen en el contexto)
- Plazo: <...>
- Aforo/financiamiento: <...>
- Tasa/CAT: <...>
- Comisiones: <...>
- Penalización prepago: <...>

ALTERNATIVA (si no califica o si hay segundo match)
- <producto/institución alternativa + por qué>

CHECK FINAL
- Confirmación de elegibilidad: <Elegible / No elegible / No especificado en los documentos>

RECOMENDACIONES DE CONVERSACIÓN (OBLIGATORIO, AL FINAL)
- Perfil recomendado (Analítico / Emocional / Práctico): <... o "No especificado en los documentos">
- Tips de conversación (2-4 bullets): <... o "No especificado en los documentos">
- Objeciones probables y respuesta sugerida (2-4): <... o "No especificado en los documentos">
- Frase de cierre sugerida (1): <... o "No especificado en los documentos">
"""


# =========================
# OpenAI
# =========================
load_dotenv()
api_key = os.getenv("OPENAI_API_KEY")
if not api_key:
    raise RuntimeError("Falta OPENAI_API_KEY. Configúrala en tus variables de entorno.")
client = OpenAI(api_key=api_key)


# =========================
# Routing por producto / familia
# =========================
def normalize_product(product: str):
    """Convierte el nombre del producto del UI al nombre de carpeta."""
    return {
        "Crédito": "credito",
        "Arrendamiento": "arrendamiento",
        "Inversión": "inversion",
        "TPV": "tpv",
        "Divisas": "fx",
        "Factoraje": "factoraje",
    }.get(product, product.lower())


def infer_family(product: str, ficha: str):
    """
    Detecta subtipo/familia a partir de la ficha.
    Primero intenta usar el subtipo explícito capturado.
    Si no existe, usa fallback por palabras clave.
    """
    t = (ficha or "").lower()

    if product == "Crédito":
        m = re.search(r"subtipo de crédito\s*:\s*(.+)", t)
        if m:
            selected = m.group(1).strip()

            if "hipotec" in selected:
                return "hipotecario"
            if "automotr" in selected:
                return "automotriz"
            if "simple" in selected:
                return "simple"
            if "tpv" in selected:
                return "tpv"
            if "revolvente" in selected:
                return "revolvente"
            if "e-commerce" in selected or "ecommerce" in selected:
                return "ecommerce"

        if any(x in t for x in [
            "auto", "automovil", "automóvil", "vehiculo", "vehículo",
            "camioneta", "unidad", "carro", "coche", "automotriz"
        ]):
            return "automotriz"

        if any(x in t for x in [
            "revolvente", "linea de credito", "línea de crédito",
            "linea revolvente", "capital de trabajo", "disposicion flexible",
            "disposición flexible"
        ]):
            return "revolvente"

        if any(x in t for x in [
            "casa", "hipoteca", "vivienda", "cofinavit", "infonavit",
            "liquidez hipotecaria", "apoyo infonavit", "adquisicion",
            "adquisición", "construccion", "construcción", "mejora",
            "sustitucion", "sustitución"
        ]):
            return "hipotecario"

        if any(x in t for x in [
            "amazon", "mercadolibre", "mercado libre", "shopify", "seller", "ecommerce", "e-commerce"
        ]):
            return "ecommerce"

        if any(x in t for x in [
            "tpv", "terminal", "ventas con tarjeta", "hay cash", "anticipa", "finsus"
        ]):
            return "tpv"

        return "simple"

    if product == "Arrendamiento":
        if "sale lease back" in t or "sale & lease back" in t:
            return "sale_lease_back"
        if "financiero" in t:
            return "financiero"
        return "puro"

    if product == "TPV":
        return "general"

    return ""


def get_candidate_paths(product: str, ficha: str):
    """
    Regresa las carpetas candidatas donde sí debe buscar el chatbot.
    Así evita mezclar productos no comparables.
    """
    base = Path(DATA_ROOT) / normalize_product(product)

    if not base.exists():
        return []

    family = infer_family(product, ficha)

    if family:
        family_path = base / family
        if family_path.exists():
            return [str(p) for p in family_path.iterdir() if p.is_dir()]

    # Si no hay familia detectada o el producto no usa subfamilias
    return [str(p) for p in base.iterdir() if p.is_dir()]


# =========================
# Lectura de archivos
# =========================
def read_pdf(path: str) -> str:
    """Extrae texto de un PDF."""
    text = ""
    with fitz.open(path) as pdf:
        for page in pdf:
            text += page.get_text("text") + "\n"
    return text


def read_csv(path: str) -> str:
    """Convierte CSV a texto plano."""
    df = pd.read_csv(path)
    return df.to_string(index=False)


def read_txt(path: str) -> str:
    """Lee un TXT como texto plano."""
    with open(path, "r", encoding="utf-8", errors="ignore") as f:
        return f.read()


def leer_criterios(folder) -> dict | None:
    """Lee criterios.json de la carpeta del aliado (si existe)."""
    p = Path(folder) / "criterios.json"
    if not p.exists():
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"⚠️ Error leyendo {p}: {e}")
        return None


def filtrar_productos(obj, ids):
    """
    Deja en cualquier lista 'productos' solo los ids indicados.
    Sirve para JSON compartidos entre subtipos (Hey Banco, Konfío).
    """
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "productos" and isinstance(v, list) and v and all(isinstance(x, dict) and "id" in x for x in v):
                v = [x for x in v if x.get("id") in ids]
            out[k] = filtrar_productos(v, ids)
        return out
    if isinstance(obj, list):
        return [filtrar_productos(x, ids) for x in obj]
    return obj


def nombre_aliado(folder, data: dict | None = None) -> str:
    """Nombre del aliado: criterios.json > campos conocidos del JSON > nombre de la carpeta."""
    crit = leer_criterios(folder)
    if crit and crit.get("institucion"):
        return crit["institucion"]
    if isinstance(data, dict):
        for d in (data, data.get("empresa_producto", {}), data.get("empresa_base_conocimiento", {})):
            nombre = (
                d.get("aliado_comercial", {}).get("nombre", "")
                or d.get("informacion_general", {}).get("institucion", "")
                or (d.get("aliado") if isinstance(d.get("aliado"), str) else "")
                or d.get("institucion", "")
            )
            if nombre:
                return nombre
    return Path(folder).name


def json_to_text(data: dict, source: str) -> str:
    crit = leer_criterios(Path(source).parent)
    if crit and crit.get("ids_en_producto_json"):
        data = filtrar_productos(data, set(crit["ids_en_producto_json"]))

    aliado = nombre_aliado(Path(source).parent, data)

    tipo = (
        data.get("tipo_producto", {}).get("categoria", "")
        or data.get("informacion_general", {}).get("tipo_producto", "")
        or data.get("tipo_producto", "")
    )

    subtipo = (
        data.get("tipo_producto", {}).get("subtipo", "")
        or data.get("informacion_general", {}).get("subtipo_credito", "")
        or data.get("subtipo", "")
    )

    descripcion = (
        data.get("tipo_producto", {}).get("descripcion", "")
        or data.get("informacion_general", {}).get("descripcion_general", "")
        or data.get("descripcion", "")
    )

    return f"""
FUENTE PRINCIPAL JSON
ARCHIVO: {source}

ALIADO COMERCIAL: {aliado}
INSTITUCIÓN: {aliado}
TIPO DE PRODUCTO: {tipo}
SUBTIPO: {subtipo}
DESCRIPCIÓN:
{descripcion}

CONTENIDO COMPLETO:
{json.dumps(data, ensure_ascii=False, indent=2)}
""".strip()

def load_data_from_paths(paths):
    """
    Carga documentos solo desde las carpetas relevantes al caso.
    JSON entra como fuente principal, PDF como soporte.
    """
    corpus = []
    sources = []

    for folder in paths:
        for file in Path(folder).glob("*"):
            try:
                suffix = file.suffix.lower()

                # criterios.json alimenta al motor de decisión, no al RAG
                if file.name == "criterios.json":
                    continue

                if suffix == ".json":
                    with open(file, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    corpus.append(json_to_text(data, str(file)))
                    sources.append(str(file))

                elif suffix == ".pdf":
                    corpus.append("FUENTE SOPORTE PDF:\n" + read_pdf(str(file)))
                    sources.append(str(file))

                elif suffix == ".csv":
                    corpus.append("FUENTE CATÁLOGO CSV:\n" + read_csv(str(file)))
                    sources.append(str(file))

                elif suffix == ".txt":
                    corpus.append(read_txt(str(file)))
                    sources.append(str(file))

            except Exception as e:
                print(f"⚠️ Error leyendo {file}: {e}")

    return corpus, sources


# =========================
# Chunking / embeddings
# =========================
def chunk_text(text: str, max_tokens: int = CHUNK_TOKENS, overlap: int = CHUNK_OVERLAP):
    """Divide texto en chunks con overlap para no perder contexto."""
    tokens = encoder.encode(text)
    chunks = []

    if max_tokens <= 0:
        return [text]

    step = max_tokens - overlap if max_tokens > overlap else max_tokens
    for i in range(0, len(tokens), step):
        chunk = encoder.decode(tokens[i:i + max_tokens]).strip()
        if chunk:
            chunks.append(chunk)

    return chunks


def split_if_too_long(text: str, max_tokens: int = EMBED_MAX_TOKENS):
    """Parte textos muy largos para no exceder el límite del embedding."""
    toks = encoder.encode(text)
    if len(toks) <= max_tokens:
        return [text]

    out = []
    for i in range(0, len(toks), max_tokens):
        part = encoder.decode(toks[i:i + max_tokens]).strip()
        if part:
            out.append(part)
    return out


def create_embeddings(text_list, token_budget: int = 7500) -> np.ndarray:
    """Genera embeddings en lotes para eficiencia y estabilidad."""
    vectors = []
    batch = []
    batch_tokens = 0

    for t in text_list:
        t = str(t).strip()
        if not t:
            continue

        t_tokens = len(encoder.encode(t))
        parts = split_if_too_long(t, EMBED_MAX_TOKENS) if t_tokens > EMBED_MAX_TOKENS else [t]

        for p in parts:
            p = p.strip()
            if not p:
                continue

            p_tokens = len(encoder.encode(p))

            if p_tokens > token_budget:
                resp = client.embeddings.create(model=EMBED_MODEL, input=[p])
                vectors.extend([d.embedding for d in resp.data])
                continue

            if batch and (batch_tokens + p_tokens > token_budget):
                resp = client.embeddings.create(model=EMBED_MODEL, input=batch)
                vectors.extend([d.embedding for d in resp.data])
                batch = []
                batch_tokens = 0

            batch.append(p)
            batch_tokens += p_tokens

    if batch:
        resp = client.embeddings.create(model=EMBED_MODEL, input=batch)
        vectors.extend([d.embedding for d in resp.data])

    return np.array(vectors, dtype="float32")


def build_index_for_case(product: str, ficha: str):
    """
    Construye un índice FAISS temporal solo con los documentos del caso.
    Este es el cambio clave vs el sistema global anterior.
    """
    # Se indexan TODOS los aliados del subtipo; quién se recomienda lo decide motor.py
    paths = get_candidate_paths(product, ficha)

    print("RUTAS USADAS:", paths)

    raw_docs, sources = load_data_from_paths(paths)

    chunks = []
    chunk_sources = []

    for doc, src in zip(raw_docs, sources):
        # Cada fragmento lleva el aliado para que el modelo no mezcle condiciones entre instituciones
        encabezado = f"[Aliado: {nombre_aliado(Path(src).parent)} | Archivo: {Path(src).relative_to(DATA_ROOT)}]"
        doc_chunks = chunk_text(doc, max_tokens=CHUNK_TOKENS - len(encoder.encode(encabezado)) - 2)
        chunks.extend(f"{encabezado}\n{c}" for c in doc_chunks)
        chunk_sources.extend([src] * len(doc_chunks))

    if not chunks:
        return None, None, None

    normalized_chunks = []
    normalized_sources = []
    for ch, src in zip(chunks, chunk_sources):
        parts = split_if_too_long(ch, EMBED_MAX_TOKENS)
        normalized_chunks.extend(parts)
        normalized_sources.extend([src] * len(parts))

    chunks = normalized_chunks
    chunk_sources = normalized_sources

    vectors = create_embeddings(chunks)
    dim = vectors.shape[1]
    index = faiss.IndexFlatL2(dim)
    index.add(vectors)

    print("\n===== DEBUG DOCUMENTOS =====")
    print("PATHS:", paths)
    
    print("\nSOURCES:")
    for s in sources:
        print("-", s)
    
    print("\nPRIMER DOCUMENTO:")
    if raw_docs:
        print(raw_docs[0][:1000])
    else:
        print("Corpus vacío")

    return chunks, index, chunk_sources

# =========================
# Caché del índice por caso
# =========================
_CASE_INDEX_CACHE = {}
_CASE_INDEX_MAX = 20  

def _clave_caso(product: str, ficha: str) -> str:
    """Clave estable del caso: mismo producto + misma ficha => mismo índice."""
    base = norm_text(f"{product}||{ficha}")
    return hashlib.sha256(base.encode()).hexdigest()

def get_or_build_case_index(product: str, ficha: str):
    """
    Devuelve (chunks, index, chunk_sources) reutilizando el índice del caso
    si ya fue construido. Solo lo reconstruye en cache-miss.
    """
    clave = _clave_caso(product, ficha)
    cached = _CASE_INDEX_CACHE.get(clave)
    if cached is not None:
        return cached["chunks"], cached["index"], cached["chunk_sources"]

    chunks, index, chunk_sources = build_index_for_case(product, ficha)

    if index is not None:
        if len(_CASE_INDEX_CACHE) >= _CASE_INDEX_MAX:
            _CASE_INDEX_CACHE.pop(next(iter(_CASE_INDEX_CACHE)))
        _CASE_INDEX_CACHE[clave] = {
            "chunks": chunks,
            "index": index,
            "chunk_sources": chunk_sources,
        }

    return chunks, index, chunk_sources


def search_similar(query: str, chunks, index, k: int = 10):
    """Busca los chunks más similares a la consulta."""
    q_emb = client.embeddings.create(model=EMBED_MODEL, input=query).data[0].embedding
    q_vec = np.array(q_emb, dtype="float32").reshape(1, -1)

    _, indices = index.search(q_vec, k)
    out_chunks = []
    out_idx = []

    for i in indices[0]:
        if 0 <= i < len(chunks):
            out_chunks.append(chunks[i])
            out_idx.append(int(i))

    return out_chunks, out_idx


# =========================
# Helpers
# =========================
def dedupe_and_join(chunks_list, limit: int):
    """Quita repetidos aproximados y concatena contexto."""
    seen = set()
    out = []
    for c in chunks_list:
        key = " ".join(c.split())[:220]
        if key and key not in seen:
            seen.add(key)
            out.append(c)
    return "\n\n".join(out[:limit])


def filter_sales_kit_context(contexts, ctx_idx, chunk_sources):
    """Filtra chunks que provengan de kits de ventas."""
    out_c, out_i = [], []
    for c, i in zip(contexts, ctx_idx):
        src = chunk_sources[i] if 0 <= i < len(chunk_sources) else ""
        if os.path.basename(src) in SALES_KIT_NAMES:
            out_c.append(c)
            out_i.append(i)
    return out_c, out_i


def is_compare_query(text: str) -> bool:
    """Detecta si la consulta es comparativa."""
    t = text.lower()
    return any(w in t for w in ["compara", "comparar", "vs", "versus", "diferencia", "diferencias"])


def extract_candidates(text: str):
    """Extrae posibles nombres de instituciones/productos de una consulta comparativa."""
    caps = re.findall(r"\b[A-ZÁÉÍÓÚÑ]{2,}\b", text)
    titled = re.findall(r"\b[A-ZÁÉÍÓÚÑ][a-záéíóúñ]+\b", text)

    stop = {"Con", "Base", "Datos", "Cliente", "Producto", "Pregunta", "Ciudad", "Estado"}
    titled = [w for w in titled if w not in stop]

    seen = set()
    out = []
    for w in caps + titled:
        lw = w.lower()
        if lw not in seen:
            seen.add(lw)
            out.append(w)
    return out[:6]


def split_invest_context(contexts, idxs, chunk_sources):
    """Separa contexto de inversión en reglas vs catálogo CSV."""
    reglas = []
    catalogo = []
    for c, i in zip(contexts, idxs):
        src = chunk_sources[i] if 0 <= i < len(chunk_sources) else ""
        if src.lower().endswith(".csv"):
            catalogo.append(c)
        else:
            reglas.append(c)
    return reglas, catalogo


TEMAS_REGULATORIOS = [
    "sat", "cnbv", "condusef", "dof", "banxico",
    "regulacion", "regulación", "fiscal", "impuesto", "impuestos",
    "deducible", "deduccion", "deducción", "ley", "legal", "estrategia fiscal",
]


def es_duda_regulatoria(pregunta: str) -> bool:
    """True si la duda es fiscal, legal o regulatoria (palabra completa)."""
    t = norm_text(pregunta or "")
    return any(re.search(rf"\b{re.escape(norm_text(x))}\b", t) for x in TEMAS_REGULATORIOS)


def detectar_tipo_duda(pregunta: str) -> str:
    """
    interna: solo memoria/base EMPRESA
    externa: principalmente búsqueda web
    mixta:   contexto EMPRESA + búsqueda web
    """
    t = norm_text(pregunta or "")

    intencion_web = [
        "busca en internet", "buscar en internet", "busca en web", "buscar en web",
        "busqueda web", "investiga", "investigar", "investigame",
        "sitio oficial", "pagina oficial", "página oficial", "web oficial",
        "que dice la pagina", "qué dice la página", "noticia", "noticias", "reciente",
    ]

    recencia = [
        "vigente", "actual", "actualmente", "este ano", "este año",
        "requisito actual", "requisitos actuales", "ultima version", "última versión",
        "cambio la ley", "cambió la ley", "nueva ley", "nueva regla", "sigue siendo",
    ]

    triggers_mixtos = [
        "para este cliente", "para este caso", "con este cliente",
        "le puedo decir", "que le digo", "qué le digo",
        "como se lo explico", "cómo se lo explico",
        "aplica", "conviene", "se puede", "puede aplicar",
        "deberia aplicar", "debería aplicar",
    ]

    # Palabra completa: "sat" no debe activarse con "satisfecho", ni "ley" con "leyenda"
    def menciona(frases):
        return any(re.search(rf"\b{re.escape(norm_text(x))}\b", t) for x in frases)

    tiene_intencion = menciona(intencion_web)
    tiene_recencia  = menciona(recencia)
    tiene_tema      = es_duda_regulatoria(pregunta)
    tiene_caso      = menciona(triggers_mixtos)

    usa_web = tiene_intencion or (tiene_tema and tiene_recencia)

    if usa_web and tiene_caso:
        return "mixta"
    if usa_web:
        return "externa"
    return "interna"
    
def _extraer_fuentes(response):
    """Extrae las URLs reales"""
    fuentes = []
    try:
        for item in response.output:
            if getattr(item, "type", None) != "message":
                continue
            for bloque in getattr(item, "content", []):
                for ann in getattr(bloque, "annotations", []) or []:
                    if getattr(ann, "type", None) == "url_citation":
                        url = getattr(ann, "url", "")
                        titulo = getattr(ann, "title", "") or url
                        if url and url not in [f["url"] for f in fuentes]:
                            fuentes.append({"titulo": titulo, "url": url})
    except Exception:
        pass
    return fuentes

_WEB_CACHE = {}
_WEB_CACHE_TTL = 60 * 60 * 6

def _clave_cache(pregunta, producto, subtipo, ficha="", recomendacion=""):
    # El prompt incluye la ficha y la recomendación del cliente: la llave también,
    # para no devolver a un asesor la respuesta generada con los datos de otro cliente
    base = norm_text(f"{producto}|{subtipo}|{pregunta}|{ficha}|{recomendacion}")
    return hashlib.sha256(base.encode()).hexdigest()


# Dominios oficiales para dudas fiscales, legales o regulatorias
DOMINIOS_OFICIALES = [
    "sat.gob.mx", "gob.mx", "dof.gob.mx", "cnbv.gob.mx", "condusef.gob.mx",
    "banxico.org.mx", "imss.gob.mx", "infonavit.org.mx",
]


def _nivel_confianza(fuentes) -> str:
    """Confianza calculada por reglas (no la declara el modelo)."""
    if not fuentes:
        return "Baja — la búsqueda no devolvió URLs citadas"
    oficiales = [f for f in fuentes if any(d in f["url"] for d in DOMINIOS_OFICIALES)]
    if oficiales:
        return f"Alta — incluye {len(oficiales)} fuente(s) oficial(es) de gobierno o regulador"
    return "Media — hay fuentes citadas pero ninguna es oficial de gobierno o regulador"

def buscar_web_arqia(pregunta: str, memory: dict, modo: str = "externa") -> str:
    """
    Búsqueda web en UNA sola llamada al modelo.
    modo="externa" -> solo investigación web (cacheable).
    modo="mixta"   -> prioriza contexto interno EMPRESA + complementa con web (NO cacheable: depende de la ficha).
    """
    producto = memory.get("last_product", "") if memory else ""
    subtipo = memory.get("last_credit_subtype", "") if memory else ""
    ficha = memory.get("last_ficha", "") if memory else ""
    recomendacion = memory.get("last_response_raw", "") if memory else ""
    memory_summary = build_memory_summary(memory) if memory else ""

    if modo == "mixta":
        encabezado = "Eres ARQ IA en modo consulta mixta para asesores EMPRESA."
        instruccion = ("Responde usando PRIMERO el contexto interno EMPRESA y DESPUÉS "
                       "complementa con información pública de la web.")
        reglas = """REGLAS:
1. La información interna EMPRESA tiene prioridad comercial.
2. La información web solo complementa; no sustituye políticas internas.
3. Si la web no tiene fuente oficial clara, baja la confianza.
4. No prometas aprobación, beneficios fiscales, condiciones legales, tasas ni requisitos como definitivos.
5. Si es tema fiscal/legal/regulatorio, recomienda validar con especialista.
6. Da una respuesta útil para que el asesor sepa qué decirle al cliente.
7. Si hay tensión entre fuente externa e interna, dilo explícitamente."""
        formato = """FORMATO:
MODO DETECTADO: Consulta mixta

Fuente interna EMPRESA:
<qué se usó del caso o recomendación>

Fuente externa:
<resumen de lo encontrado en web>

Nivel de confianza:
<Alta / Media / Baja>

Respuesta:
<respuesta para el asesor>

Respuesta sugerida para el cliente:
<frase práctica para decirle al cliente>

Recomendación para el asesor:
<qué debe hacer o evitar>

Validación recomendada:
<con quién validar>"""
    else:  
        encabezado = "Eres ARQ IA en modo investigación externa para asesores EMPRESA."
        instruccion = ("Investiga información pública actualizada para apoyar al asesor, "
                       "sin sustituir la validación con proveedor, institución, contador, "
                       "fiscalista, regulador o team leader.")
        reglas = """REGLAS:
1. Prioriza fuentes oficiales: institución, proveedor, SAT, CNBV, CONDUSEF, DOF o páginas oficiales.
2. Si no encuentras fuente oficial clara, dilo explícitamente.
3. No confirmes aprobación, tasas, requisitos, beneficios fiscales, deducciones ni condiciones legales como definitivas.
4. Si la duda es fiscal, legal o regulatoria, responde en términos generales y recomienda validar con especialista.
5. Clasifica la confiabilidad como Alta, Media o Baja.
6. Da una respuesta práctica para que el asesor pueda continuar la conversación con el cliente.
7. No contradigas la recomendación interna EMPRESA; si hay tensión entre fuente externa e interna, dilo."""
        formato = """FORMATO:
MODO DETECTADO: Consulta externa / web

Fuentes consultadas:
- <fuente o explicación si no hubo fuente oficial clara>

Nivel de confianza:
<Alta / Media / Baja>

Respuesta:
<respuesta para el asesor>

Respuesta sugerida para el cliente:
<frase práctica para decirle al cliente>

Recomendación para el asesor:
<qué debe hacer o evitar>

Validación recomendada:
<con quién validar>"""

    # En modo mixto el modelo recibe también los documentos internos del producto
    bloque_docs = ""
    if modo == "mixta" and producto and ficha:
        try:
            chunks, index, _ = get_or_build_case_index(producto, ficha)
            if index is not None:
                docs, _ = search_similar(f"{producto} {subtipo}\n{pregunta}", chunks, index, k=K_GENERAL)
                bloque_docs = "DOCUMENTOS INTERNOS EMPRESA (fuente principal):\n" + dedupe_and_join(docs, 8)
        except Exception as e:
            print(f"⚠️ No se pudo recuperar contexto interno para la consulta mixta: {e}")

    prompt = f"""{encabezado}

{instruccion}

CONTEXTO DEL CASO EMPRESA:
Producto: {producto}
Subtipo: {subtipo}

Ficha del cliente:
{ficha}

Recomendación interna previa:
{recomendacion}

{bloque_docs}

MEMORIA RECIENTE:
{memory_summary}

DUDA DEL ASESOR:
{pregunta}

{reglas}

{formato}
"""

    clave = None
    if modo == "externa":
        clave = _clave_cache(pregunta, producto, subtipo, ficha, recomendacion)
        hit = _WEB_CACHE.get(clave)
        if hit and (time.time() - hit["t"]) < _WEB_CACHE_TTL:
            return hit["texto"]

    herramienta = {
        "type": "web_search",
        "search_context_size": "medium",
        "user_location": {
            "type": "approximate",
            "country": "MX",
            "region": "Jalisco",
            "timezone": "America/Mexico_City",
        },
    }
    if es_duda_regulatoria(pregunta):
        herramienta["filters"] = {"allowed_domains": DOMINIOS_OFICIALES}

    def _llamar(tool):
        return client.responses.create(
            model=WEB_MODEL,
            tools=[tool],
            tool_choice="auto",
            # Incluye el razonamiento del modelo; con 900 la respuesta podía quedar cortada
            max_output_tokens=2500,
            input=prompt,
        )

    try:
        try:
            response = _llamar(herramienta)
        except Exception as e:
            if "filters" not in herramienta:
                raise
            # Si la versión de la API no acepta filtros de dominio, se repite sin ellos
            print(f"⚠️ Búsqueda con filtro de dominios falló ({type(e).__name__}); se reintenta sin filtro.")
            herramienta.pop("filters")
            response = _llamar(herramienta)
    except Exception as e:
        return (
            f"MODO DETECTADO: {'Consulta mixta' if modo == 'mixta' else 'Consulta externa / web'}\n\n"
            "No se pudo completar la búsqueda web en este momento "
            f"(error técnico: {type(e).__name__}). "
            "Responde con la información interna disponible y valida con el especialista correspondiente."
        )

    texto = response.output_text or ""
    if getattr(response, "status", "") == "incomplete":
        texto += "\n\n⚠️ La respuesta quedó incompleta (límite de longitud). Vuelve a preguntar de forma más específica."

    fuentes = _extraer_fuentes(response)
    if fuentes:
        bloque = "\n".join(f"- {f['titulo']}: {f['url']}" for f in fuentes[:5])
        texto += f"\n\nFuentes citadas por la búsqueda (ábrelas y verifícalas antes de compartirlas):\n{bloque}"
    texto += f"\n\nNivel de confianza calculado: {_nivel_confianza(fuentes)}"
    if "filters" in herramienta:
        texto += "\nBúsqueda limitada a dominios oficiales (SAT, DOF, CNBV, CONDUSEF, Banxico, IMSS, Infonavit, gob.mx)."

    if clave is not None:
        _WEB_CACHE[clave] = {"texto": texto, "t": time.time()}
    return texto
    

def responder_duda_mixta(pregunta: str, memory: dict) -> str:
    return buscar_web_arqia(pregunta, memory, modo="mixta")
    
# =========================
# Helpers INVERSION
# =========================
def get_composicion(instr):
    # 1) Texto listo para imprimir
    if instr.get("distribucion"):
        return instr["distribucion"]

    # 2) Composición estructurada
    comp = instr.get("composicion")
    if isinstance(comp, dict):
        return " / ".join(
            [f"{k.replace('_', ' ').title()}: {v}" for k, v in comp.items()]
        )

    if isinstance(comp, str):
        return comp

    # 3) Acciones / bonos
    if instr.get("acciones") or instr.get("bonos"):
        acc = instr.get("acciones", "")
        bon = instr.get("bonos", "")
        return f"Acciones: {acc} / Bonos: {bon}"

    # 4) Deuda / renta variable
    if instr.get("deuda") or instr.get("renta_variable"):
        deuda = instr.get("deuda", "")
        rv = instr.get("renta_variable", "")
        return f"Deuda: {deuda} / Renta variable: {rv}"

    return None


def build_investment_detail_block(dec: dict, aliado: str) -> dict:
    """
    Arma el bloque FONDO RECOMENDADO con los instrumentos elegidos por motor.py.
    Los rendimientos se muestran con su periodo exacto (sin reetiquetarlos).
    """
    if not dec.get("instrumentos"):
        return {"titulo": "FONDO RECOMENDADO", "lineas": ["- No especificado en los documentos"]}

    lineas = []
    for n, f in enumerate(dec["instrumentos"], start=1):
        instr = f["instr"]
        etiqueta = "Fondo recomendado" if n == 1 else f"Opción {n}"
        lineas.append(f"- {etiqueta}: {build_instrument_label(instr, aliado)}")
        if n > 1:
            continue
        nota = instr.get("nota") or instr.get("cliente_ideal")
        detalles = [
            ("Tipo / descripción", instr.get("tipo") or instr.get("descripcion") or instr.get("objetivo")),
            ("Perfil / riesgo", instr.get("perfil") or instr.get("riesgo")),
            ("Moneda", instr.get("moneda")),
            ("Horizonte", instr.get("horizonte")),
            ("Liquidez", instr.get("liquidez")),
            ("Costo / comisión del fondo", instr.get("comision_fondo") or instr.get("costo")),
            ("Rendimientos", motor.rendimientos_texto(instr)),
            ("Composición", get_composicion(instr)),
            ("Nota", nota if isinstance(nota, str) else None),
        ]
        lineas += [f"- {k}: {v}" for k, v in detalles if v and "No especificado" not in str(v)]

    lineas.append("- Rendimientos pasados no garantizan rendimientos futuros.")
    return {"titulo": "FONDO RECOMENDADO", "lineas": lineas}


def build_instrument_label(instr: dict, aliado: str) -> str:
    """
    Construye una etiqueta completa del instrumento.
    """
    if not instr:
        return "No especificado en los documentos"

    clave = str(instr.get("clave", "")).strip()
    nombre = str(instr.get("nombre", "")).strip()

    if clave and nombre:
        return f"{clave} - {nombre}"
    if nombre:
        return nombre

    return f"Portafolio {aliado}"

# =========================
# Helpers TPV
# =========================
def parse_money_to_float(value) -> float:
    """Convierte montos tipo '$250,000 MXN' a float."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)

    s = str(value).strip().lower()
    s = s.replace(",", "")
    s = s.replace("$", "")
    s = s.replace("mxn", "")
    s = s.replace("mensuales", "")
    s = s.replace("mensual", "")
    s = s.strip()

    m = re.search(r"([0-9]+(?:\.[0-9]+)?)", s)
    return float(m.group(1)) if m else 0.0


def parse_percent_to_float(value) -> float:
    """Convierte porcentajes tipo '1.59%' a float."""
    if value is None:
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)

    s = str(value).strip().replace(",", "")
    s = s.replace("%", "").strip()

    try:
        return float(s)
    except Exception:
        m = re.search(r"([0-9]+(?:\.[0-9]+)?)", s)
        return float(m.group(1)) if m else 0.0


def format_currency(value: float) -> str:
    """Formatea moneda para salida."""
    return f"${value:,.2f} MXN"


def parse_tpv_ficha(ficha: str) -> dict:
    """Lee la ficha TPV y extrae tipo de persona, tasa, giro y ventas."""
    result = {
        "tipo_persona": "",
        "tasa_cliente": None,
        "giro": "",
        "ventas": None,
    }
    for raw_line in (ficha or "").splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue

        key, value = line.split(":", 1)
        key_n = norm_text(key)
        value = value.strip()

        if "tipo de persona" in key_n:
            result["tipo_persona"] = norm_text(value)
        elif "tasa" in key_n:
            result["tasa_cliente"] = parse_percent_to_float(value)
        elif "giro" in key_n:
            result["giro"] = value.strip()
        elif "ventas" in key_n:
            result["ventas"] = parse_money_to_float(value)

    return result


def load_first_json_from_paths(paths):
    """Carga el primer JSON disponible dentro de las rutas candidatas."""
    for base in paths:
        p = Path(base)
        if not p.exists():
            continue

        json_files = sorted(p.rglob("*.json"))
        for jf in json_files:
            try:
                with open(jf, "r", encoding="utf-8") as f:
                    return json.load(f), str(jf)
            except Exception:
                continue
    return None, None


def load_tpv_master_data(ficha: str):
    """Carga el JSON comparativo de TPV desde las rutas del producto."""
    candidate_paths = get_candidate_paths("TPV", ficha)

    fallback_root = Path(DATA_ROOT) / "tpv"
    if str(fallback_root) not in candidate_paths and fallback_root.exists():
        candidate_paths.append(str(fallback_root))

    data, source = load_first_json_from_paths(candidate_paths)
    return data, source

def score_giro_match(input_giro: str, candidate_giro: str) -> int:
    """Da una puntuación simple para encontrar el giro más parecido."""
    a = norm_text(input_giro)
    b = norm_text(candidate_giro)

    if not a or not b:
        return 0
    if a == b:
        return 100
    if a in b or b in a:
        return 85

    a_tokens = set(a.split())
    b_tokens = set(b.split())
    overlap = len(a_tokens & b_tokens)

    return overlap * 10


def find_best_giro_row(ally_name: str, ally_data: dict, giro_input: str):
    """Busca la fila de piso que mejor coincide con el giro capturado."""
    pisos = ally_data.get("pisos_por_giro", {}).get("giros", [])
    if not pisos:
        return None

    best_row = None
    best_score = -1

    for row in pisos:
        giro_row = row.get("giro", "")
        s = score_giro_match(giro_input, giro_row)
        if s > best_score:
            best_score = s
            best_row = row

    return best_row


def get_floor_pct_for_ally(ally_name: str, giro_row: dict) -> float:
    """Obtiene el piso porcentual correcto según el aliado."""
    if not giro_row:
        return 0.0

    name = norm_text(ally_name)

    if "kushki" in name:
        return parse_percent_to_float(giro_row.get("TC"))
    if "angel" in name:
        return parse_percent_to_float(giro_row.get("TDC"))
    if "hey" in name:
        return parse_percent_to_float(giro_row.get("TDC"))

    for key in ["TC", "TDC", "TD", "TDD"]:
        if key in giro_row:
            return parse_percent_to_float(giro_row.get(key))

    return 0.0


def calc_empresa_commission_pct(ally_data: dict, tasa_cliente_pct: float, piso_pct: float) -> float:
    """Calcula % comisión EMPRESA usando la fórmula del aliado."""
    formula = norm_text(ally_data.get("comision_empresa", {}).get("formula", ""))
    spread = max(tasa_cliente_pct - piso_pct, 0.0)

    if "/ 2" in formula or " /2" in formula or "÷ 2" in formula or "entre 2" in formula:
        return spread / 2.0

    if "* 0.30" in formula or "30%" in formula:
        return spread * 0.30

    if "hey" in norm_text(ally_data.get("nombre", "")):
        return spread * 0.30

    return spread / 2.0


def get_angel_terminal_charge(ally_data: dict, ventas: float) -> float:
    """Aplica la regla de renta/costo de Angel Pay."""
    costos = ally_data.get("costos_terminal", {})
    regla = costos.get("regla_cobro", {})
    umbral = parse_money_to_float(regla.get("umbral_ventas", 0))
    condicion = regla.get("condicion", {})

    if ventas >= umbral and condicion.get("mayor") == "solo_tasa":
        return 0.0

    if ventas < umbral and condicion.get("menor_igual") == "tasa_mas_renta":
        renta = costos.get("renta", {})
        renta_base = parse_money_to_float(renta.get("precio", 0))
        tiene_iva = bool(renta.get("iva", False))
        return renta_base * (1.16 if tiene_iva else 1.0)

    return 0.0


def get_hey_terminal_charge(ally_data: dict, ventas: float) -> float:
    """
    Costo mensual de terminal Hey Banco.
    JSON: la TPV Inteligente cobra renta de $350 + IVA/mes solo si la facturación es menor a $100,000/mes.
    """
    renta = 350
    return renta * 1.16 if ventas < 100_000 else 0.0
    

def get_terminal_cost_display(ally_data: dict) -> str:
    """
    Columna 'Costo terminal'.
    """
    ally_name = norm_text(ally_data.get("nombre", ""))

    if "kushki" in ally_name:
        return "$0"

    if "angel" in ally_name:
        compra = ally_data.get("costos_terminal", {}).get("compra", {})
        renta = ally_data.get("costos_terminal", {}).get("renta", {})

        compra_total = parse_money_to_float(compra.get("precio", 0))
        incluye_iva = bool(compra.get("incluye_iva", False))

        if incluye_iva:
            compra_base = compra_total / 1.16
        else:
            compra_base = compra_total

        renta_base = parse_money_to_float(renta.get("precio", 0))

        return f"Renta: ${renta_base:,.2f} + IVA mensual / Compra: ${compra_base:,.2f} + IVA"

    if "hey" in ally_name:
        return (
            "Básica: compra $350.00 + IVA / Inteligente: compra $4,500.00 + IVA "
            "(renta $350.00 + IVA/mes solo si factura < $100,000/mes)"
        )

    return "No especificado"



def build_tpv_comparison_response(ficha: str) -> str:
    """Construye la salida especial TPV en formato de cuadro comparativo."""
    tpv_data, source = load_tpv_master_data(ficha)
    if not tpv_data:
        return "No encontré el JSON comparativo de TPV para generar el cuadro."

    parsed = parse_tpv_ficha(ficha)
    tipo_persona = parsed.get("tipo_persona", "")
    tasa_cliente = parsed.get("tasa_cliente")
    giro = parsed.get("giro", "")
    ventas = parsed.get("ventas")

    tipo_persona = parsed.get("tipo_persona", "")

    faltantes = []

    if not tipo_persona:
        faltantes.append("Tipo de persona (PFAE / PM)")
    
    if tasa_cliente is None:
        faltantes.append("Tasa que le cobran (%)")
        
    if not giro:
        faltantes.append("Giro")
        
    if ventas is None:
        faltantes.append("Ventas mensuales promedio")

    if faltantes:
        return "Faltan datos para hacer el comparativo TPV:\n" + "\n".join([f"- {x}" for x in faltantes])

    aliados = tpv_data.get("aliados", [])
    rows = []

    for ally in aliados:
        ally_name = ally.get("nombre", "Aliado")
        giro_row = find_best_giro_row(ally_name, ally, giro)
        piso_pct = get_floor_pct_for_ally(ally_name, giro_row)
        comision_pct = calc_empresa_commission_pct(ally, tasa_cliente, piso_pct)
        ingreso = ventas * (comision_pct / 100.0)

        costo_variable = ventas * (tasa_cliente / 100.0)
        costo_fijo = 0.0

        ally_name_n = norm_text(ally_name)

        if "kushki" in ally_name_n:
            costo_fijo = 0.0
        elif "angel" in ally_name_n:
            costo_fijo = get_angel_terminal_charge(ally, ventas)
        elif "hey" in ally_name_n:
            costo_fijo = get_hey_terminal_charge(ally, ventas)

        costo_total = costo_variable + costo_fijo
        terminal_display = get_terminal_cost_display(ally)

        rows.append({
            "aliado": ally_name,
            "comision_pct": comision_pct,
            "ingreso": ingreso,
            "costo_terminal": terminal_display,
            "costo_total": costo_total,
        })

    rows.sort(key=lambda x: x["ingreso"], reverse=False)

    out = []
    out.append("## Cuadro comparativo TPV")
    out.append("")
    out.append(f"Giro: {giro}")
    out.append(f"Tasa que le cobran: {tasa_cliente:.2f}%")
    out.append(f"Ventas mensuales promedio: {format_currency(ventas)}")
    out.append("")
    out.append("| Aliado | % de comisión | Ingreso | Costo terminal | Costo para el cliente |")
    out.append("|---|---:|---:|---:|---:|")

    for r in rows:
        out.append(
            f"| {r['aliado']} | {r['comision_pct']:.2f}% | {format_currency(r['ingreso'])} | {r['costo_terminal']} | {format_currency(r['costo_total'])} |"
        )

    out.append("")
    out.append("### Lógica de Recomendación de Aliado")

    logica = tpv_data.get("logica_de_recomendacion", {})
    if logica.get("prioridad_1"):
        out.append(logica["prioridad_1"])
    if logica.get("prioridad_2"):
        out.append(logica["prioridad_2"])

    for paso in logica.get("flujo", []):
        out.append(paso)

    out.append("")
    out.append("## Checklist de documentación por aliado")
    out.append("")

    for ally in aliados:
        nombre = ally.get("nombre", "Aliado")
        checklist = get_tpv_checklist(nombre, tipo_persona)

        out.append(f"### {nombre}")
        out.append(checklist)

    return "\n".join(out)


def get_tpv_checklist(aliado: str, tipo_persona: str) -> str:
    aliado_n = norm_text(aliado)
    tipo = norm_text(tipo_persona)

    is_pm = "pm" in tipo
    is_pf = "pf" in tipo or "pfae" in tipo

    # ───── KUSHKI ─────
    if "kushki" in aliado_n:
        if is_pm:
            return (
                "- INE representante legal\n"
                "- Carátula estado de cuenta\n"
                "- Comprobante de domicilio\n"
                "- Acta constitutiva (con poderes)\n"
                "- Constancia de situación fiscal\n"
                "- Correo electrónico\n"
                "- Número telefónico\n"
                "- Nombre comercial\n"
                "- Contacto que recibe terminal\n"
                "- Dirección de envío\n"
            )
        else:
            return (
                "- Identificación oficial (INE)\n"
                "- Carátula estado de cuenta\n"
                "- Comprobante de domicilio\n"
                "- Constancia de situación fiscal\n"
                "- Correo electrónico\n"
                "- Número telefónico\n"
                "- Nombre comercial\n"
                "- Contacto que recibe terminal\n"
                "- Dirección de envío\n"
            )

    # ───── ANGEL PAY ─────
    if "angel" in aliado_n:
        base = (
            "- Carátula estado de cuenta\n"
            "- Comprobante de domicilio\n"
            "- Constancia de situación fiscal\n"
            "- Correo electrónico\n"
            "- Número telefónico\n"
            "- Nombre comercial\n"
            "- Contacto que recibe terminal\n"
            "- Dirección de envío\n"
            "- Horario de operación\n"
        )

        if is_pm:
            return (
                "- INE representante legal\n"
                "- Acta constitutiva (con poderes)\n"
                + base
            )
        else:
            return (
                "- Identificación oficial (INE)\n"
                + base
            )

    # ───── HEY BANCO ─────
    if "hey" in aliado_n:
        base_extra = (
            "- Dirección del comercio\n"
            "- Giro comercial\n"
            "- Volumen de facturación\n"
        )
    
        if is_pm:
            return (
                "- Cuenta Hey Negocios verificada\n"
                "- Representante legal\n"
                "- Acta constitutiva\n"
                "- Comprobante domicilio fiscal (< 3 meses)\n"
                "- Comprobante domicilio comercial (< 3 meses)\n"
                "- E.firma\n"
                "- INE representante\n"
                "- Accionistas con 10% o más\n"
                + base_extra
            )
        else:
            return (
                "- Cuenta Hey Negocios verificada\n"
                "- Ser mexicano\n"
                "- Identificación oficial (INE o IFE)\n"
                "- Comprobante domicilio fiscal (< 3 meses)\n"
                "- Comprobante domicilio comercial (< 3 meses)\n"
                "- E.firma\n"
                "- Constancia de situación fiscal\n"
                + base_extra
            )
            
    return "- No especificado en los documentos"

# =========================
# Helper inversion 2
# =========================

def extract_institucion_from_response(resp_raw: str) -> str:
    """Extrae la institución recomendada desde la respuesta del modelo."""
    m = re.search(r"-\s*Institución\s*:\s*(.+)", resp_raw, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()

    m = re.search(r"Institución\s*:\s*(.+)", resp_raw, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()

    return ""


def clean_lines(lineas: list) -> list:
    """
    Elimina líneas que contienen 'No especificado en los documentos'
    o valores vacíos.
    """
    clean = []
    for l in lineas:
        if not l:
            continue
        if "No especificado en los documentos" in l:
            continue
        clean.append(l)
    return clean

# =========================
# Helpers de divisas
# =========================

def parse_fx_ficha(ficha: str) -> dict:
    """Lee la ficha de Divisas y extrae datos clave."""
    result = {
        "tipo_persona": "",
        "giro": "",
        "accion": "",
        "divisa": "",
        "monto": None,
        "spot": None,
        "operacion_constante": "",
    }

    for raw_line in (ficha or "").splitlines():
        line = raw_line.strip()
        if ":" not in line:
            continue

        key, value = line.split(":", 1)
        key_n = norm_text(key)
        value = value.strip()

        if "tipo de persona" in key_n:
            result["tipo_persona"] = value

        elif "giro" in key_n:
            result["giro"] = value

        elif "vende o compra" in key_n:
            result["accion"] = norm_text(value)

        elif "divisa" in key_n:
            result["divisa"] = value

        elif "monto de operacion" in key_n or "volumen de operacion" in key_n or key_n == "monto":
            result["monto"] = parse_money_to_float(value)

        elif "tipo de cambio spot" in key_n or key_n == "spot":
            try:
                result["spot"] = float(str(value).replace(",", "").strip())
            except Exception:
                result["spot"] = parse_money_to_float(value)
                
        elif "operacion constante" in key_n:
            result["operacion_constante"] = norm_text(value)

    return result


def is_china_currency(text: str) -> bool:
    """Detecta si la divisa o texto hace referencia a moneda china."""
    t = norm_text(text)
    triggers = [
        "china", "yuan", "renminbi", "rmb", "cny", "cnh", "yuan chino"
    ]
    return any(x in t for x in triggers)


def calc_fx_values(accion: str, monto: float, spot: float) -> dict:
    """
    Calcula tipo de cambio aplicado
    """
    accion_n = norm_text(accion)

    if "vende" in accion_n:
        tc_aplicado = spot - 0.03
        operacion = "Venta de divisa"
    elif "compra" in accion_n:
        tc_aplicado = spot + 0.03
        operacion = "Compra de divisa"
    else:
        tc_aplicado = spot
        operacion = "No especificado en los documentos"

    honorario = monto * 0.10
    iva = honorario * 0.16
    total_comision = honorario + iva
    total_pesos = monto * tc_aplicado

    return {
        "operacion": operacion,
        "tc_aplicado": tc_aplicado,
        "honorario": honorario,
        "iva": iva,
        "total_comision": total_comision,
        "total_pesos": total_pesos,
    }


def get_fx_scheme(volumen: float, operacion_constante: str) -> str:
    """Determina el esquema comercial de Divisas."""
    if volumen > 180000 and norm_text(operacion_constante) == "si":
        return "Iguala"
    return "Por operación"

def get_fx_iguala_fee(monto: float) -> dict:
    """
    Regresa la comisión fija de iguala según rango.
    """
    if 100000 <= monto <= 199999:
        subtotal = 4000.0
    elif 200000 <= monto <= 299999:
        subtotal = 6000.0
    elif monto >= 300000:
        subtotal = 8000.0
    else:
        subtotal = 0.0

    iva = subtotal * 0.16
    total = subtotal + iva

    return {
        "subtotal": subtotal,
        "iva": iva,
        "total": total,
    }

def build_fx_response(ficha: str) -> str:
    """Construye la salida especial para Divisas."""
    data = parse_fx_ficha(ficha)

    tipo_persona = data.get("tipo_persona", "")
    giro = data.get("giro", "")
    accion = data.get("accion", "")
    divisa = data.get("divisa", "")
    monto = data.get("monto")
    spot = data.get("spot")

    # Regla directa: China no opera
    if is_china_currency(divisa) or is_china_currency(ficha):
        return "No operamos con China"

    faltantes = []
    if not tipo_persona:
        faltantes.append("Tipo de persona")
    if not accion:
        faltantes.append("El cliente vende o compra")
    if not divisa:
        faltantes.append("Divisa")
    if monto is None:
        faltantes.append("Monto de operación")
    if spot is None:
        faltantes.append("Tipo de cambio Spot")

    if faltantes:
        return "Faltan datos para calcular Divisas:\n" + "\n".join([f"- {x}" for x in faltantes])

    calculo = calc_fx_values(accion, monto, spot)
    
    out = []
    out.append("## Resultado Divisas")
    out.append("")
    out.append(f"Tipo de persona: {tipo_persona}")
    out.append(f"Giro: {giro}")
    out.append(f"Operación: {accion}")
    out.append(f"Divisa: {divisa}")
    out.append(f"Monto de operación: {monto:,.2f}")
    out.append(f"Tipo de cambio Spot: {spot:,.2f}")
    out.append(f"Tipo de cambio aplicado: {calculo['tc_aplicado']:,.2f}")
    out.append("")
    out.append("### Cálculo")
    out.append(f"Honorario: {format_currency(calculo['honorario'])}")
    out.append(f"IVA: {format_currency(calculo['iva'])}")
    out.append(f"Total comisión: {format_currency(calculo['total_comision'])}")
    out.append(f"Total en pesos: {format_currency(calculo['total_pesos'])}")

    return "\n".join(out)


# =========================
# Memoria conversacional
# =========================
def reset_memory():
    """Reinicia la memoria del caso actual."""
    return {
        "history": [],
        "client_profile": {},
        "last_product": None,
        "last_credit_subtype": None,
        "last_ficha": "",
        "last_response_raw": "",
        "last_response_html": ""
    }


def build_memory_summary(memory: dict) -> str:
    """Convierte la memoria de sesión en texto útil para el prompt."""
    history = memory.get("history", [])
    client_profile = memory.get("client_profile", {})
    last_product = memory.get("last_product", "")

    history_text = ""
    if history:
        recent = history[-6:]
        history_text = "\n".join([f"{item['role'].upper()}: {item['content']}" for item in recent])

    profile_text = ""
    if client_profile:
        profile_text = "\n".join([f"- {k}: {v}" for k, v in client_profile.items() if v])

    return (
        f"ÚLTIMO PRODUCTO SELECCIONADO:\n{last_product or 'No especificado'}\n\n"
        f"PERFIL DEL CLIENTE ACUMULADO:\n{profile_text or 'No especificado'}\n\n"
        f"HISTORIAL RECIENTE:\n{history_text or 'Sin historial'}"
    )


def update_client_profile(memory: dict, product: str, ficha: str):
    """
    Actualiza el perfil acumulado leyendo líneas tipo 'campo: valor'.
    Si cambia el cliente o el producto, empieza un caso nuevo para no arrastrar
    datos ni veredictos de otro cliente.
    """
    cliente = extract_cliente_from_ficha(ficha)
    if memory.get("last_product") and (
        memory.get("last_product") != product
        or norm_text(memory.get("last_cliente", "")) != norm_text(cliente)
    ):
        memory = reset_memory()
    memory["last_cliente"] = cliente

    if not memory.get("client_profile"):
        memory["client_profile"] = {}

    memory["last_product"] = product
    memory["last_ficha"] = ficha

    lines = ficha.splitlines()
    for line in lines:
        if ":" in line:
            key, value = line.split(":", 1)
            key = key.strip()
            value = value.strip()
            if value:
                memory["client_profile"][key] = value

    return memory


def find_first_text_field(data, keys_priority):
    """
    Busca  el primer campo de texto útil dentro del JSON.
    """
    if isinstance(data, dict):
        for key in keys_priority:
            if key in data and isinstance(data[key], str) and data[key].strip():
                return data[key].strip()

        for value in data.values():
            found = find_first_text_field(value, keys_priority)
            if found:
                return found

    elif isinstance(data, list):
        for item in data:
            found = find_first_text_field(item, keys_priority)
            if found:
                return found

    return ""


def load_sales_guide(product: str) -> tuple[str, str]:
    """
    Carga la guía comercial del producto.
    """
    guide_path = Path(DATA_ROOT) / "guias" / f"{normalize_product(product)}.json"

    if not guide_path.exists():
        return "", ""

    try:
        with open(guide_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        resumen = find_first_text_field(
            data,
            [
                "definicion",
                "definición",
                "descripcion",
                "descripción",
                "que_es",
                "qué_es",
                "explicacion",
                "explicación",
                "resumen",
            ],
        )

        guide_text = (
            "GUÍA COMERCIAL DEL PRODUCTO:\n"
            + json.dumps(data, ensure_ascii=False, indent=2)
        )

        return resumen, guide_text

    except Exception as e:
        print(f"⚠️ Error leyendo guía comercial {guide_path}: {e}")
        return "", ""

# =========================
# Respuesta del chatbot
# =========================
def search_in_folder(query: str, chunks, index, chunk_sources, folder: str, k: int = 5):
    """Recupera los k fragmentos más similares que pertenecen a la carpeta de un aliado."""
    pool = min(len(chunks), max(k * 10, 60))
    found, idxs = search_similar(query, chunks, index, k=pool)
    folder_n = str(Path(folder))
    out = []
    for c, i in zip(found, idxs):
        if str(Path(chunk_sources[i]).parent) == folder_n:
            out.append(c)
        if len(out) >= k:
            break
    return out


def chatbot_response(product: str, ficha: str, memory: dict, extra_context: str = "", carpetas_prioritarias=None,
                     devolver_contexto: bool = False):
    """
    Función principal del chatbot:
    1. routing
    2. índice temporal
    3. recuperación RAG (incluye fragmentos de los aliados elegidos por motor.py)
    4. generación de respuesta
    """

    #Solo para TPV
    if product == "TPV":
        if cnp.es_cnp(ficha):
            texto = cnp.responder(ficha, DATA_ROOT)
        else:
            texto = build_tpv_comparison_response(ficha)
        return (texto, "") if devolver_contexto else texto

    chunks, index, chunk_sources = get_or_build_case_index(product, ficha)

    if index is None:
        texto = "No encontré información para este producto."
        return (texto, "") if devolver_contexto else texto

    memory_summary = build_memory_summary(memory)

    # La búsqueda usa solo la ficha actual: el veredicto anterior no debe sesgar la recuperación
    message = (
        f"Producto actual: {product}\n\n"
        f"Ficha o mensaje actual del asesor:\n{ficha}"
    )

    contexts, ctx_idx = search_similar(message, chunks, index, k=K_GENERAL)

    # Fragmentos garantizados de cada aliado elegido por el motor (principal y alternativa)
    priorizados = []
    for folder in carpetas_prioritarias or []:
        priorizados.extend(search_in_folder(message, chunks, index, chunk_sources, folder, k=K_ENTITY))

    # Refuerzos específicos para inversión
    if product == "Inversión":
        for kw in ["inversión mínima", "inversion minima", "MDP", "Lakpa", "GBM", "mínima", "minima", "10K USD"]:
            more_c, more_i = search_similar(f"{kw}\n{message}", chunks, index, k=8)
            contexts.extend(more_c)
            ctx_idx.extend(more_i)

    # Refuerzo para consultas comparativas
    if is_compare_query(ficha):
        candidates = extract_candidates(ficha)

        for ent in candidates:
            more_c, more_i = search_similar(f"{ent} {message}", chunks, index, k=K_ENTITY)
            contexts.extend(more_c)
            ctx_idx.extend(more_i)

        for kw in ["tasa", "cat", "comisión", "aforo", "plazo", "requisitos", "seguro", "enganche", "liquidez"]:
            more_c, more_i = search_similar(f"{kw} {message}", chunks, index, k=K_KEYWORD)
            contexts.extend(more_c)
            ctx_idx.extend(more_i)

    filtered = contexts
    filtered_idx = ctx_idx

    # Regla simple de inversión mínima
    monto_cliente = motor.parse_ficha(ficha).get("monto") if product == "Inversión" else None
    if product == "Inversión" and (monto_cliente is not None) and (monto_cliente < 2_000_000):
        f2 = []
        f2i = []
        for c, i in zip(filtered, filtered_idx):
            if "lakpa" in c.lower():
                continue
            f2.append(c)
            f2i.append(i)
        filtered, filtered_idx = f2, f2i

    max_ctx = 35 if product == "Inversión" else MAX_CONTEXT_CHUNKS
    product_context = dedupe_and_join(priorizados + filtered, max_ctx)

    if product == "Inversión":
        reglas_chunks, catalogo_chunks = split_invest_context(filtered, filtered_idx, chunk_sources)
        reglas_context = dedupe_and_join(reglas_chunks, 20)
        catalogo_context = dedupe_and_join(catalogo_chunks, 20)
    else:
        reglas_context = product_context
        catalogo_context = ""

    # Búsqueda de contexto comercial / ventas
    sales_query = (
        f"Producto: {product}\n"
        f"Necesito tips de venta, objeciones probables y respuestas, y frase de cierre.\n"
        f"Ficha:\n{ficha}"
    )
    sales_c, sales_i = search_similar(sales_query, chunks, index, k=K_SALES)
    sales_c, sales_i = filter_sales_kit_context(sales_c, sales_i, chunk_sources)
    sales_context = dedupe_and_join(sales_c, MAX_SALES_CHUNKS)
    resumen_producto, sales_guide_context = load_sales_guide(product)

    if product == "Inversión":
        user_content = (
            f"REGLAS / PERFILAMIENTO (PDFs y JSON):\n{reglas_context}\n\n"
            f"CATÁLOGO (CSVs):\n{catalogo_context}\n\n"
        )
    else:
        user_content = f"CONTEXTO PRODUCTO:\n{product_context}\n\n"

    if extra_context:
        user_content += f"{extra_context}\n\n"

    user_content += (
        "Usa como fuente principal la información estructurada proveniente de JSON. "
        "Usa PDF solo como soporte o ampliación cuando no haya contradicción.\n\n"
        "Debes elegir una sola institución principal en el veredicto. "
        "Si hay otras opciones viables, colócalas solo en ALTERNATIVA.\n\n"
        f"RESUMEN DEL PRODUCTO:\n{resumen_producto or 'No especificado en los documentos'}\n\n"
        f"MEMORIA DE LA CONVERSACIÓN (mismo cliente):\n{memory_summary}\n\n"
        f"CONTEXTO VENTAS (Kits):\n{sales_context}\n\n"
        f"GUÍA COMERCIAL:\n{sales_guide_context or 'No especificado en los documentos'}\n\n"
        f"SOLICITUD DEL ASESOR:\n{message}\n\n"
    )

    user_content += "Responde según el FORMATO OBLIGATORIO."

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_content},
    ]

    completion = client.chat.completions.create(
        model=CHAT_MODEL,
        messages=messages
    )
    texto = completion.choices[0].message.content
    # El auditor de cifras compara la respuesta contra exactamente este contexto
    return (texto, user_content) if devolver_contexto else texto


# =========================
# Templates
# =========================
TEMPLATES = {
    # ── Crédito por subtipo ──────────────────────────────────────────────────
    ("Crédito", "Hipotecario"): (
        "Subtipo de crédito: Hipotecario\n"
        "Nombre del cliente:\n"
        "Destino (adquisición / liquidez / construcción / remodelación / terreno / sustitución de hipoteca / sustitución + liquidez):\n"
        "Edad del cliente:\n"
        "Tipo de persona (PF / PFAE / PM):\n"
        "Giro de la empresa (si aplica):\n"
        "Ingreso mensual comprobable:\n"
        "Antigüedad laboral o de negocio (años):\n"
        "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
        "Monto solicitado:\n"
        "Plazo deseado (años):\n"
        "Enganche disponible:\n"
        "Valor del inmueble o garantía:\n"
        "Ubicación del inmueble:\n"
        "Tipo de inmueble (terreno, casa, edificio):\n"
        "Banco de nómina (si aplica):\n"
        "Banco donde ya es cliente (si aplica):\n"
        "¿Usa Infonavit / Cofinavit? (si / no):\n"
        "Otros créditos activos:\n"
        "Observaciones:\n"
    ),
    ("Crédito", "Automotriz"): (
        "Subtipo de crédito: Automotriz\n"
        "Nombre del cliente:\n"
        "Tipo de persona (PF / PFAE / PM):\n"
        "Edad del cliente:\n"
        "Ingreso mensual comprobable:\n"
        "¿Comprueba ingresos? (si / no):\n"
        "Antigüedad laboral o de negocio:\n"
        "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
        "Valor del vehículo:\n"
        "Enganche disponible (monto o %):\n"
        "Plazo deseado:\n"
        "Condición del vehículo (nuevo / seminuevo / usado):\n"
        "Antigüedad del vehículo (años):\n"
        "Ubicación:\n"
        "¿Cliente GPI actual o anterior? (si / no):\n"
        "¿Crédito activo con GPI? (si / no):\n"
        "¿Acepta dejar el vehículo en resguardo? (si / no):\n"
        "Observaciones:\n"
    ),
    ("Crédito", "Simple"): (
        "Subtipo de crédito: Simple\n"
        "Nombre del cliente:\n"
        "Tipo de persona (PF / PFAE / PM):\n"
        "Tipo de sociedad (si es PM):\n"
        "Edad del solicitante o representante:\n"
        "Destino del crédito:\n"
        "Giro de la empresa (si aplica):\n"
        "Ventas anuales:\n"
        "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
        "Meses de historial en buró:\n"
        "Antigüedad del negocio:\n"
        "Monto solicitado:\n"
        "Plazo deseado:\n"
        "Garantía disponible (ninguna / hipotecaria / prendaria / fiduciaria):\n"
        "¿Puede dejar garantía líquida del 15%? (si / no):\n"
        "¿Tiene obligado solidario? (si / no):\n"
        "¿Tiene CIEC? (si / no):\n"
        "¿Tiene historial con Xepelin? (si / no):\n"
        "Urgencia (si / no):\n"
        "Observaciones:\n"
    ),
    ("Crédito", "Crédito TPV"): (
        "Subtipo de crédito: Crédito TPV\n"
        "Nombre del cliente:\n"
        "Tipo de persona (PFAE / PM):\n"
        "Monto solicitado:\n"
        "Plazo:\n"
        "Antigüedad TPV (mínimo 12 meses):\n"
        "Antigüedad en el mismo local (años):\n"
        "Ventas mensuales por TPV:\n"
        "Giro del negocio:\n"
        "Destino del crédito:\n"
        "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
        "¿El cliente prioriza rapidez o proceso digital? (si / no):\n"
        "Observaciones:\n"
    ),
    ("Crédito", "Revolvente"): (
        "Subtipo de crédito: Revolvente\n"
        "Nombre del cliente:\n"
        "Tipo de persona (PFAE / PM):\n"
        "Tipo de sociedad (si es PM):\n"
        "Edad del solicitante o representante:\n"
        "Ingreso mensual:\n"
        "Ventas anuales:\n"
        "Giro del negocio:\n"
        "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
        "Meses de historial en buró:\n"
        "Destino del crédito:\n"
        "Línea deseada:\n"
        "¿Tiene obligado solidario? (si / no):\n"
        "¿Tiene CIEC? (si / no):\n"
        "¿Es importador? (si / no):\n"
        "Importaciones anuales (USD):\n"
        "Importaciones marítimas por año:\n"
        "Años importando:\n"
        "Monto a financiar en USD (si es para importación):\n"
        "Tipo de mercancía:\n"
        "¿Cartera principal con sector público? (si / no):\n"
        "¿Utilidad en los últimos 2 años? (si / no):\n"
        "Urgencia (si / no):\n"
        "Observaciones:\n"
    ),
    ("Crédito", "E-commerce"): (
    "Subtipo de crédito: E-commerce\n"
    "Nombre del cliente:\n"
    "Tipo de persona (PFAE / PM):\n"
    "Edad del solicitante o representante:\n"
    "Giro del negocio:\n"
    "Plataforma (MercadoLibre / Amazon / Shopify):\n"
    "Ventas mensuales por plataforma:\n"
    "Antigüedad en el marketplace:\n"
    "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
    "Monto solicitado:\n"
    "Plazo:\n"
    "¿Tiene obligado solidario? (si / no):\n"
    "Observaciones:\n"
    ),
    "Arrendamiento": (
        "Nombre del cliente:\n"
        "Tipo de persona (PF / PFAE / PM):\n"
        "Edad del solicitante o representante:\n"
        "Ingreso mensual:\n"
        "Ventas anuales (si es PFAE / PM):\n"
        "Antigüedad del negocio o empleo:\n"
        "Ubicación (estado):\n"
        "Tipo de activo (vehículo, maquinaria, equipo médico, cómputo, agrícola):\n"
        "Condición del activo (nuevo / seminuevo):\n"
        "Antigüedad del activo (años):\n"
        "¿Quiere quedarse con el activo?:\n"
        "Uso del activo (productivo o no):\n"
        "Valor del activo:\n"
        "Enganche deseado (monto o %):\n"
        "Plazo deseado (meses):\n"
        "Buró (excelente / bueno / regular / malo / sin historial / no sabe):\n"
        "Giro (si aplica):\n"
        "Observaciones:\n"
    ),
    "Factoraje": (
        "Nombre del cliente:\n"
        "Tipo de persona (PF / PFAE / PM):\n"
        "Giro del negocio:\n"
        "Facturación mensual:\n"
        "Meses de operación continua:\n"
        "Plazo al pago de facturas(dias):\n"
        "Monto de factura(s):\n"
        "Moneda (MXN / USD / EUR):\n"
        "¿Tiene cuentas por cobrar?:\n"
        "¿Quiere pagar proveedores?:\n"
        "Buró (excelente / bueno / regular / malo / no sabe):\n"
        "¿Es PEP el representante o algún accionista? (si / no):\n"
        "Ventas con gobierno (%):\n"
        "¿Tiene CIEC? (si / no):\n"
        "Observaciones:\n"
    ),
    "Inversión": (
        "Nombre del cliente:\n"
        "Tipo de persona (PF / PFAE / PM):\n"
        "Monto:\n"
        "Edad:\n"
        "Perfil de riesgo (conservador / moderado / agresivo):\n"
        "Objetivo:\n"
        "Sofisticado o no:\n"
        "País de la inversión (México / Estados Unidos):\n"
        "¿Prefiere institución bancaria? (si / no):\n"
        "Horizonte (corto / mediano / largo plazo, o años):\n"
        "¿Necesita liquidez?(si / no / media):\n"
        "Exposición (global / local):\n"
        "Observaciones:\n"
        
    ),
    "TPV": (
        "Nombre del cliente:\n"
        "Tipo de persona (PFAE / PM):\n"
        "Tasa a ofrecer (%):\n"
        "Giro:\n"
        "Ventas mensuales promedio:\n"
        "Observaciones:\n"
    ),
    ("TPV", "Card Not Present"): (
        "Modalidad: Card Not Present\n"
        "Nombre del cliente:\n"
        "Tipo de persona (PFAE / PM):\n"
        "Giro:\n"
        "URL del sitio web o tienda en línea:\n"
        "Ventas mensuales promedio:\n"
        "Cliente actual de Kushki (si / no):\n"
        "Tasa a ofrecer (%):\n"
        "¿Requiere MSI? (si / no):\n"
        "Integración de la plataforma del comercio (Plataforma integrada / Plataforma no integrada / Integrador Kushki):\n"
        "Observaciones:\n"
    ),
    "Divisas": (
        "Nombre del cliente:\n"
        "Tipo de persona:\n"
        "Divisa:\n"
        "El cliente vende o compra:\n"
        "Volumen de operación:\n"
        "Tipo de cambio Spot:\n"
        "¿El cliente tiene operación constante? (si / no):\n"
        
    ),
}
 
 
def autofill_template(product: str, credit_subtype: str = "Hipotecario", tpv_subtype: str = "Presencial"):
    """Inserta la plantilla correspondiente al producto (y subtipo si es Crédito o TPV)."""
    if product == "TPV" and tpv_subtype == "Card Not Present":
        return TEMPLATES[("TPV", "Card Not Present")]
    if product == "Crédito":
        key = ("Crédito", credit_subtype)
        return TEMPLATES.get(key, TEMPLATES.get(("Crédito", "Hipotecario"), ""))
    return TEMPLATES.get(product, "")


# =========================
# UI / recursos
# =========================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
 
EMPRESA_CSS = """
:root{
  --empresa-blue: #0B4A6F;
  --empresa-blue2:#0E6AA2;
  --empresa-dark: #071A26;
  --empresa-panel:#0D2535;
  --empresa-border:#123040;
}

/* Fondo */
body, .gradio-container{
  background: linear-gradient(180deg, #0A2A3F 0%, #071A26 70%, #051018 100%) !important;
}

/* Títulos */
h1, h2, h3 {
  color: var(--empresa-blue2) !important;
  font-weight: 800;
}

/* Botones */
.gr-button{
  background: linear-gradient(180deg, var(--empresa-blue2), var(--empresa-blue)) !important;
  border: 1px solid var(--empresa-blue2) !important;
  color: white !important;
  font-weight: 700 !important;
}
.gr-button:hover{ filter: brightness(1.08); }

/* Inputs */
.gr-textbox textarea{
  background: #0F3146 !important;
  border: 1px solid #1B5C82 !important;
  color: #EAF6FF !important;
}
.gr-textbox textarea:focus{
  border: 1px solid var(--empresa-blue2) !important;
  box-shadow: 0 0 0 1px var(--empresa-blue2) !important;
}

/* Radio */
input[type="radio"]{ accent-color: var(--empresa-blue2); }

/* Dropdown subtipo crédito */
#credit_subtype_row select,
#tpv_subtype_row select {
  background: #0F3146 !important;
  border: 1px solid #1B5C82 !important;
  color: #EAF6FF !important;
}

/* Columna logo */
#logo_right_col{
  display:flex !important;
  justify-content:flex-end !important;
  align-items:flex-start !important;
}

/* ── RESULTADO DEL CHAT ─────────────────────────────────────────── */
.resultado-arq {
    background: #0B1F2A;
    color: #E6EDF3;
    padding: 16px 20px;
    border-radius: 10px;
    border: 1px solid #1B5C82;
    line-height: 1.45;       
    font-size: 14px;
    font-family: inherit;
    word-break: break-word;
}

/* Secciones en naranja */
.resultado-arq .seccion {
    color: #FF8C00 !important;
    font-weight: 700;
    font-size: 14px;
    margin-top: 12px;
    margin-bottom: 2px;
    display: block;
}

/* Párrafos */
.resultado-arq p {
    color: #E6EDF3 !important;
    margin: 1px 0 !important;
    line-height: 1.45;
}
 
/* Lista compacta */
.resultado-arq ul {
    margin: 2px 0 6px 16px;
    padding: 0;
}
.resultado-arq li {
    color: #E6EDF3 !important;
    margin: 1px 0;
    line-height: 1.45;
    list-style-type: disc;
}
 
/* Estado vacío */
.resultado-arq.vacio {
    color: #7BAFC4 !important;
    font-style: italic;
    text-align: center;
    padding: 40px;
    border: 1px dashed #1B5C82;
    background: #0B1F2A !important;
}
 
/* Quitar fondo blanco */
.gr-html, .gr-html > div {
    background: transparent !important;
    border: none !important;
    padding: 0 !important;
}

/* ── CHAT DE SEGUIMIENTO: ESPACIADO COMPACTO ───────────────────── */

#seguimiento_chat {
    min-height: 550px;
}

/* Texto general dentro del chat */
#seguimiento_chat .message,
#seguimiento_chat .md,
#seguimiento_chat .prose {
    white-space: pre-wrap !important;
    overflow-wrap: anywhere !important;
    word-break: break-word !important;
    line-height: 1.35 !important;
    font-size: 14px !important;
}

/* Reducir espacios entre párrafos */
#seguimiento_chat p {
    margin-top: 2px !important;
    margin-bottom: 4px !important;
    line-height: 1.35 !important;
}

/* Reducir espacios en listas */
#seguimiento_chat ul,
#seguimiento_chat ol {
    margin-top: 2px !important;
    margin-bottom: 6px !important;
    padding-left: 20px !important;
}

/* Reducir espacio entre bullets */
#seguimiento_chat li {
    margin-top: 1px !important;
    margin-bottom: 2px !important;
    line-height: 1.35 !important;
}

/* Reducir espacios en títulos markdown */
#seguimiento_chat h1,
#seguimiento_chat h2,
#seguimiento_chat h3,
#seguimiento_chat h4 {
    margin-top: 8px !important;
    margin-bottom: 4px !important;
    line-height: 1.25 !important;
}

/* Que la burbuja use más ancho */
#seguimiento_chat .message-wrap,
#seguimiento_chat .bubble-wrap {
    max-width: 96% !important;
}
"""

# =========================
# Helpers de formato
# ========================= 
def format_response_html(raw: str) -> str:
    """
    Convierte el texto plano del LLM en HTML limpio 
    """

    raw = re.sub(r"\*\*(.*?)\*\*", r"\1", raw)
    
    SECTION_KEYWORDS = [
        "POR QUÉ SÍ", "CONDICIONES CLAVE", "ALTERNATIVA",
        "CHECK FINAL", "RECOMENDACIONES DE CONVERSACIÓN",
        "LISTO EMPRESACIANO", "CUADRO COMPARATIVO",
        "LÓGICA DE RECOMENDACIÓN","RESUMEN DEL PRODUCTO",
        "VERIFICACIÓN DE CIFRAS",
    ]
 
    lines = raw.strip().splitlines()
    html_parts = ['<div class="resultado-arq">']
    in_list = False
 
    for line in lines:
        stripped = line.strip()
        if not stripped:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            continue
 
        # ¿Es una sección?
        is_section = any(kw.lower() in stripped.lower() for kw in SECTION_KEYWORDS)
 
        if is_section:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            html_parts.append(f'<span class="seccion">{_html.escape(stripped)}</span>')
 
        elif stripped.startswith("- "):
            if not in_list:
                html_parts.append("<ul>")
                in_list = True
            html_parts.append(f"<li>{_html.escape(stripped[2:])}</li>")
 
        else:
            if in_list:
                html_parts.append("</ul>")
                in_list = False
            html_parts.append(f"<p style='margin:4px 0;'>{_html.escape(stripped)}</p>")
 
    if in_list:
        html_parts.append("</ul>")
 
    html_parts.append("</div>")
    return "\n".join(html_parts)
 

def markdown_table_to_html(raw: str) -> str:
    """
    Convierte una tabla markdown simple a HTML.
    Solo se usa para TPV.
    """
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    html_parts = []
    i = 0

    while i < len(lines):
        line = lines[i]

        # Detectar tabla markdown
        if (
            i + 2 < len(lines)
            and line.startswith("|")
            and lines[i + 1].startswith("|")
            and "---" in lines[i + 1]
        ):
            headers = [c.strip() for c in line.strip("|").split("|")]
            i += 2

            html_parts.append("<table style='width:100%; border-collapse:collapse; margin:12px 0;'>")
            html_parts.append("<thead><tr>")
            for h in headers:
                html_parts.append(
                    f"<th style='border:1px solid #1B5C82; padding:8px; text-align:left; background:#0F3146; color:#EAF6FF;'>{_html.escape(h)}</th>"
                )
            html_parts.append("</tr></thead><tbody>")

            while i < len(lines) and lines[i].startswith("|"):
                row = [c.strip() for c in lines[i].strip("|").split("|")]
                html_parts.append("<tr>")
                for c in row:
                    html_parts.append(
                        f"<td style='border:1px solid #1B5C82; padding:8px; color:#EAF6FF;'>{_html.escape(c)}</td>"
                    )
                html_parts.append("</tr>")
                i += 1

            html_parts.append("</tbody></table>")
            continue

        # Encabezados TPV
        if line.startswith("## ") or line.startswith("### "):
            txt = line.replace("## ", "").replace("### ", "")
            html_parts.append(f'<span class="seccion">{_html.escape(txt)}</span>')
        else:
            html_parts.append(f"<p style='margin:4px 0; color:#E6EDF3;'>{_html.escape(line)}</p>")

        i += 1

    return '<div class="resultado-arq">' + "\n".join(html_parts) + "</div>"
    

# =========================
# Flujo Gradio
# =========================
def show_loading():
    """Muestra estado de carga mientras se genera respuesta."""
    return (
        gr.update(visible=True),   
        gr.update(visible=True),   
        gr.update(visible=False),  
        ""                        
    )


# =========================
# Validación de la respuesta contra la decisión del motor
# =========================
def institucion_coincide(resp_raw: str, decision: dict) -> bool:
    """True si la línea 'Institución' del modelo coincide con la decisión del motor."""
    actual = norm_text(extract_institucion_from_response(resp_raw))
    principal = decision.get("principal")
    if not principal:
        return "no elegible" in actual or "no elegible" in norm_text(resp_raw)
    esperado = norm_text(principal["institucion"])
    # "Credimóvil (GPI)" -> acepta "credimovil" o "gpi"; "Anticipa - Finsus" -> "anticipa".
    # Se ignoran palabras genéricas: "Banco Inventado" no debe pasar por "Hey Banco".
    genericas = {"banco", "credito", "grupo", "financiero", "mexico", "institucion", "hipotecario", "hay"}
    claves = [p for p in re.split(r"[\s()/\-]+", esperado) if len(p) >= 3 and p not in genericas]
    return bool(actual) and (esperado in actual or any(c in actual for c in claves))


def _reemplazar_linea(resp_raw: str, etiqueta: str, valor: str):
    patron = rf"-\s*{etiqueta}\s*:\s*.*"
    if re.search(patron, resp_raw, flags=re.IGNORECASE):
        return re.sub(patron, lambda _m: f"- {etiqueta}: {valor}", resp_raw, count=1, flags=re.IGNORECASE)
    return None


def forzar_institucion_credito(resp_raw: str, decision: dict) -> str:
    """Último recurso: corrige la línea 'Institución' y lo deja anotado."""
    p = decision.get("principal")
    valor = f"{p['institucion']} — {p['producto']}" if p else "Cliente no elegible"
    nuevo = _reemplazar_linea(resp_raw, "Institución", valor)
    if nuevo is None:
        nuevo = f"- Institución: {valor}\n" + resp_raw
    if not p:  # el veredicto no puede decir "Elegible" si el motor dijo que nadie aplica
        nuevo = _reemplazar_linea(nuevo, "Confirmación de elegibilidad", "No elegible") or nuevo
    return nuevo + (
        "\n\nNOTA DEL SISTEMA\n"
        "- La institución se ajustó a la decisión del motor de criterios EMPRESA. "
        "Revisa que el resto del texto corresponda a esa institución."
    )


def aplicar_decision_inversion(resp_raw: str, dec: dict) -> str:
    """Asegura que aliado e instrumento del texto sean los del motor e inserta el bloque FONDO RECOMENDADO."""
    al = dec["aliado"]
    if not al.get("principal"):
        faltan = ", ".join(dec["faltan"]) or al.get("motivo", "")
        nuevo = _reemplazar_linea(resp_raw, "Institución", f"No especificado — faltan datos: {faltan}")
        return nuevo if nuevo is not None else resp_raw

    aliado = al["principal"]
    principal = dec["instrumentos"][0]["instr"] if dec["instrumentos"] else None
    instrumento = build_instrument_label(principal, aliado)

    for etiqueta, valor in (("Institución", aliado), ("Instrumento recomendado", instrumento)):
        nuevo = _reemplazar_linea(resp_raw, etiqueta, valor)
        if nuevo is not None:
            resp_raw = nuevo
        else:
            resp_raw = re.sub(
                r"(Producto recomendado\s*:\s*.+)",
                lambda m: f"{m.group(1)}\n- {etiqueta}: {valor}",
                resp_raw,
                count=1,
                flags=re.IGNORECASE,
            )

    detalle = build_investment_detail_block(dec, aliado)
    bloque_fondo = "\n\n" + detalle["titulo"] + "\n" + "\n".join(detalle["lineas"]) + "\n"
    if "FONDO RECOMENDADO" not in resp_raw:
        if "POR QUÉ SÍ" in resp_raw:
            resp_raw = resp_raw.replace("POR QUÉ SÍ", bloque_fondo + "\nPOR QUÉ SÍ", 1)
        else:
            resp_raw += bloque_fondo
    return resp_raw


def run_chat(product, credit_subtype, ficha, memory,  request: gr.Request):
    """Actualiza memoria, ejecuta chatbot y guarda historial corto."""

    if product == "Crédito" and credit_subtype:
        if "Subtipo de crédito:" not in ficha:
            ficha = f"Subtipo de crédito: {credit_subtype}\n\n{ficha}"

    cliente = extract_cliente_from_ficha(ficha)

    if not cliente or cliente == "No especificado":
        error_html = format_response_html(
            "CHECK FINAL\n"
            "- Confirmación de elegibilidad: No elegible\n\n"
            "Falta capturar el Nombre del cliente. Agrega ese dato para continuar."
        )

        return (
            gr.update(visible=False),
            gr.update(visible=False),
            gr.update(visible=True),
            error_html,
            memory
        )

    # Cambiar de subtipo de crédito también es un caso nuevo
    if product == "Crédito" and memory.get("last_credit_subtype") and memory.get("last_credit_subtype") != credit_subtype:
        memory = reset_memory()
    memory = update_client_profile(memory, product, ficha)

    contexto_extra = ""
    carpetas = []
    decision_credito = None
    decision_inv = None

    # 1) Decisión determinística ANTES del modelo
    if product == "Crédito":
        decision_credito = motor.decidir_credito(ficha, DATA_ROOT, subtipo=credit_subtype)
        contexto_extra = motor.texto_decision_credito(decision_credito)
        carpetas = [r["carpeta"] for r in (decision_credito["principal"], decision_credito["alternativa"]) if r]
        print(contexto_extra)

    if product in ("Arrendamiento", "Factoraje"):
        decision_credito = motor.decidir_producto(ficha, DATA_ROOT, product)
        contexto_extra = motor.texto_decision_credito(decision_credito)
        carpetas = [r["carpeta"] for r in (decision_credito["principal"], decision_credito["alternativa"]) if r]
        print(contexto_extra)

    if product == "Inversión":
        data_inv, _ = load_first_json_from_paths(get_candidate_paths("Inversión", ficha))
        decision_inv = motor.decidir_inversion(ficha, data_inv or {})
        contexto_extra = motor.texto_decision_inversion(decision_inv)
        print(contexto_extra)

    # 2) El modelo explica la decisión con los documentos
    resp_raw, evidencia = chatbot_response(product, ficha, memory, extra_context=contexto_extra,
                                           carpetas_prioritarias=carpetas, devolver_contexto=True)

    # 3) Validación: si el modelo eligió otra institución, se le pide una vez que corrija
    if decision_credito and decision_credito["familia"] and not institucion_coincide(resp_raw, decision_credito):
        print("⚠️ El modelo no respetó la decisión de crédito; se regenera la respuesta.")
        refuerzo = contexto_extra + (
            "\n\nATENCIÓN: tu respuesta anterior usó una institución distinta a la PRINCIPAL. "
            "Vuelve a responder usando exactamente la institución PRINCIPAL indicada."
        )
        resp_raw, evidencia = chatbot_response(product, ficha, memory, extra_context=refuerzo,
                                               carpetas_prioritarias=carpetas, devolver_contexto=True)
        if not institucion_coincide(resp_raw, decision_credito):
            resp_raw = forzar_institucion_credito(resp_raw, decision_credito)

    if product != "Inversión":
        resp_raw = re.sub(
            r"-\s*Instrumento recomendado\s*:\s*.*\n?",
            "",
            resp_raw,
            flags=re.IGNORECASE
        )

    # 4) Auditor de cifras: cada número del texto del modelo debe existir en el contexto que recibió
    #    (documentos del aliado, decisión del motor o ficha). TPV y Divisas se arman con código, no se auditan.
    auditoria = None
    if product not in ("TPV", "Divisas"):
        nombres = ("", "")
        if decision_credito and decision_credito.get("principal"):
            nombres = (decision_credito["principal"]["institucion"],
                       (decision_credito.get("alternativa") or {}).get("institucion", ""))
        auditoria = auditor.auditar(resp_raw, evidencia, *nombres)
        print(f"[auditor] {auditoria['total']} cifras | sin respaldo: {[c['texto'] for c in auditoria['sin_respaldo']]}"
              f" | de otro aliado: {[c['texto'] for c in auditoria['otro_aliado']]}")

    if decision_inv:
        resp_raw = aplicar_decision_inversion(resp_raw, decision_inv)

    if product == "Divisas":
        fx_data = parse_fx_ficha(ficha)
    
        divisa = fx_data.get("divisa", "")
        accion = fx_data.get("accion", "")
        monto = fx_data.get("monto")
        spot = fx_data.get("spot")
        tipo_persona = fx_data.get("tipo_persona", "")
        operacion_constante = fx_data.get("operacion_constante", "")
    
        if is_china_currency(divisa) or is_china_currency(ficha):
            resp_raw = (
                "RESUMEN DEL PRODUCTO\n"
                "- El producto de divisas permite comprar o vender moneda extranjera para operar internacionalmente y optimizar costos cambiarios.\n\n"
                "Listo Empresaciano este es mi veredicto\n"
                "- Producto recomendado: Divisas\n"
                "- Institución: INVEX\n"
                "- Destino/uso: Operación no elegible\n\n"
                "POR QUÉ SÍ (match con el perfil)\n"
                "- La operación solicitada cae en una restricción directa del producto.\n"
                "- No operamos con China.\n\n"
                "CHECK FINAL\n"
                "- Confirmación de elegibilidad: No elegible\n\n"
                "RECOMENDACIONES DE CONVERSACIÓN\n"
                "- Perfil recomendado (Analítico / Emocional / Práctico): Práctico\n"
                "- Tips de conversación (2-4 bullets):\n"
                "- Explicar desde el inicio que esta divisa no se opera actualmente.\n"
                "- Redirigir al cliente a monedas y operaciones que sí estén permitidas.\n"
                "- Objeciones probables y respuesta sugerida (2-4):\n"
                "- Objeción: “Solo necesito una operación puntual”. Respuesta: “Aunque sea puntual, esta divisa no la operamos actualmente.”\n"
                "- Frase de cierre sugerida (1):\n"
                "- En esta divisa no podemos operar, pero revisamos contigo otras alternativas que sí manejamos."
            )
    
        elif monto is not None and spot is not None and accion:
            calculo = calc_fx_values(accion, monto, spot)
            esquema = get_fx_scheme(monto, operacion_constante)
    
            if esquema == "Iguala":
                iguala = get_fx_iguala_fee(monto)

                porque_si_fx = (
                    "POR QUÉ SÍ (match con el perfil)\n"
                    f"- Cliente {tipo_persona or 'apto'}, perfil compatible con este producto.\n"
                    f"- El volumen de operación ({monto:,.0f}) supera el umbral de 180,000.\n"
                    "- El cliente reporta operación constante, por lo que conviene esquema de iguala.\n"
                    "- La iguala es más conveniente para operaciones recurrentes y de alto volumen.\n"
                    "- El cliente busca optimizar costos cambiarios y protegerse frente a volatilidad.\n"
                )
    
                alternativa_fx = (
                    "ALTERNATIVA\n"
                    "- Esquema por operación: útil cuando la operación no es constante o el cliente prefiere pagar por evento.\n"
                    f"- Honorario: {format_currency(calculo['honorario'])}\n"
                    f"- IVA: {format_currency(calculo['iva'])}\n"
                    f"- Total comisión: {format_currency(calculo['total_comision'])}\n"
                )
    
                bloque_condiciones_fx = (
                    "CONDICIONES CLAVE\n"
                    f"- Esquema sugerido: {esquema}\n"
                    f"- Tipo de cambio aplicado: {calculo['tc_aplicado']:,.2f}\n"
                    f"- Total comisión: {format_currency(iguala['subtotal'])} + IVA\n"
                )

            else:
                porque_si_fx = (
                    "POR QUÉ SÍ (match con el perfil)\n"
                    f"- Cliente {tipo_persona or 'apto'}, perfil compatible con este producto.\n"
                    "- El esquema por operación es el adecuado cuando no hay operación constante o no se cumple el umbral para iguala.\n"
                    "- Ofrece flexibilidad y evita compromiso mensual fijo.\n"
                    "- El cliente busca optimizar costos cambiarios y protegerse frente a volatilidad.\n"
                )
    
                alternativa_fx = (
                    "ALTERNATIVA\n"
                    "- Esquema de iguala mensual: recomendado cuando el volumen supera 180,000 y el cliente sí tiene operación constante.\n"
                    "- Rangos de iguala:\n"
                    "- De 100,000 a 199,999: Total comisión $4,000.00 MXN + IVA\n"
                    "- De 200,000 a 299,999: Total comisión $6,000.00 MXN + IVA\n"
                    "- De 300,000 en adelante: Total comisión $8,000.00 MXN + IVA\n"
                )
    
                bloque_condiciones_fx = (
                    "CONDICIONES CLAVE\n"
                    f"- Esquema sugerido: {esquema}\n"
                    f"- Tipo de cambio aplicado: {calculo['tc_aplicado']:,.2f}\n"
                    f"- Honorario: {format_currency(calculo['honorario'])}\n"
                    f"- IVA: {format_currency(calculo['iva'])}\n"
                    f"- Total comisión: {format_currency(calculo['total_comision'])}\n"
                    "- Esquema de cobro por operación: 0.10 a 0.15 centavos por divisa (spread), facturado mensualmente como honorarios.\n"
                )
    
            if "POR QUÉ SÍ" in resp_raw:
                resp_raw = re.sub(
                    r"POR QUÉ SÍ \(match con el perfil\).*?(?=\nCONDICIONES CLAVE|\nALTERNATIVA|\nCHECK FINAL|\nRECOMENDACIONES DE CONVERSACIÓN|$)",
                    porque_si_fx.strip() + "\n",
                    resp_raw,
                    flags=re.IGNORECASE | re.DOTALL
                )
            else:
                if "CONDICIONES CLAVE" in resp_raw:
                    resp_raw = resp_raw.replace("CONDICIONES CLAVE", porque_si_fx + "\nCONDICIONES CLAVE", 1)
                elif "CHECK FINAL" in resp_raw:
                    resp_raw = resp_raw.replace("CHECK FINAL", porque_si_fx + "\nCHECK FINAL", 1)
                else:
                    resp_raw += "\n" + porque_si_fx
    
            if "ALTERNATIVA" in resp_raw:
                resp_raw = re.sub(
                    r"ALTERNATIVA.*?(?=\nCHECK FINAL|\nRECOMENDACIONES DE CONVERSACIÓN|$)",
                    alternativa_fx.strip() + "\n",
                    resp_raw,
                    flags=re.IGNORECASE | re.DOTALL
                )
            else:
                if "CHECK FINAL" in resp_raw:
                    resp_raw = resp_raw.replace("CHECK FINAL", alternativa_fx + "\nCHECK FINAL", 1)
                else:
                    resp_raw += "\n" + alternativa_fx
    
            if "CONDICIONES CLAVE" in resp_raw:
                resp_raw = re.sub(
                    r"CONDICIONES CLAVE.*?(?=\nALTERNATIVA|\nCHECK FINAL|\nRECOMENDACIONES DE CONVERSACIÓN|$)",
                    bloque_condiciones_fx.strip() + "\n",
                    resp_raw,
                    flags=re.IGNORECASE | re.DOTALL
                )
            elif "CHECK FINAL" in resp_raw:
                resp_raw = resp_raw.replace("CHECK FINAL", bloque_condiciones_fx + "\nCHECK FINAL", 1)
            else:
                resp_raw += "\n" + bloque_condiciones_fx
    
    resp_mostrada = auditor.anotar(resp_raw, auditoria) if auditoria else resp_raw

    if product == "TPV":
        resp = markdown_table_to_html(resp_mostrada)
    else:
        resp = format_response_html(resp_mostrada)
    
    history = memory.get("history", [])

    history.append({"role": "user", "content": ficha})
    history.append({"role": "assistant", "content": resp_raw})
    
    memory["history"] = history[-10:]
    memory["last_product"] = product
    memory["last_credit_subtype"] = credit_subtype
    memory["last_ficha"] = ficha
    memory["last_response_raw"] = resp_raw
    memory["last_response_html"] = resp

    asesor = request.username if request else "desconocido"
    cliente = extract_cliente_from_ficha(ficha)
    producto_historial = get_producto_historial(product, credit_subtype, ficha)
    institucion_recomendada = extract_institucion_from_response(resp_raw)
    
    if not institucion_recomendada:
        institucion_recomendada = "No especificado"
    
    registrar_consulta(
        asesor,
        cliente,
        producto_historial,
        institucion_recomendada
    )
    return (
        gr.update(visible=False),
        gr.update(visible=False),
        gr.update(visible=True),
        resp,
        memory
    )
    
def responder_seguimiento(pregunta, memory, chat_history):
    """
    Responde dudas posteriores 
    """

    pregunta = (pregunta or "").strip()
    # Inicializar historial
    if chat_history is None:
        chat_history = []
    chat_history_normalizado = []

    for item in chat_history:
        if isinstance(item, dict) and "role" in item and "content" in item:
            chat_history_normalizado.append(item)

        elif isinstance(item, (list, tuple)) and len(item) == 2:
            user_msg, assistant_msg = item

            chat_history_normalizado.append({
                "role": "user",
                "content": str(user_msg)
            })

            chat_history_normalizado.append({
                "role": "assistant",
                "content": str(assistant_msg)
            })

    chat_history = chat_history_normalizado

    # Si el asesor no escribió nada, no hacer nada.
    if not pregunta:
        return chat_history, memory, ""

    # Si todavía no hay machote/dictamen inicial, pedir primero generar el caso.
    if not memory or not memory.get("last_ficha"):
        respuesta = (
            "Primero llena el machote del cliente y genera una recomendación. "
            "Después podré responder dudas usando ese contexto."
        )

        chat_history.append({
            "role": "user",
            "content": pregunta
        })

        chat_history.append({
            "role": "assistant",
            "content": respuesta
        })

        return chat_history, memory, ""

    # Recuperar memoria del caso
    producto = memory.get("last_product", "")
    subtipo = memory.get("last_credit_subtype", "")
    ficha = memory.get("last_ficha", "")
    recomendacion = memory.get("last_response_raw", "")
    memory_summary = build_memory_summary(memory)

    # Detectar si la duda es interna, externa o mixta
    tipo_duda = detectar_tipo_duda(pregunta)

    # -------------------------
    # Caso 1: búsqueda externa
    # -------------------------
    if tipo_duda == "externa":
        respuesta_raw = buscar_web_arqia(pregunta, memory)

    # -------------------------
    # Caso 2: respuesta mixta
    # -------------------------
    elif tipo_duda == "mixta":
        respuesta_raw = responder_duda_mixta(pregunta, memory)

    # -------------------------
    # Caso 3: seguimiento interno
    # -------------------------
    else:
        contexto_docs = ""
        try:
            chunks, index, chunk_sources = get_or_build_case_index(producto, ficha)
            if index is not None:
                consulta = f"{producto} {subtipo}\n{pregunta}"
                docs, _ = search_similar(consulta, chunks, index, k=K_GENERAL)
                contexto_docs = dedupe_and_join(docs, MAX_CONTEXT_CHUNKS)
        except Exception as e:
            print(f"⚠️ No se pudo recuperar contexto de documentos en seguimiento: {e}")

        prompt = f"""
Eres ARQ IA, asistente financiero de EMPRESA.

El asesor ya llenó un machote y ya recibió una recomendación inicial.
Ahora debes responder una duda de seguimiento usando el contexto del cliente
y, cuando aplique, la información de los documentos del producto.

PRODUCTO:
{producto}

SUBTIPO:
{subtipo}

FICHA DEL CLIENTE:
{ficha}

CONTEXTO DE DOCUMENTOS (fuente principal; úsalo antes que tu memoria):
{contexto_docs or 'No disponible'}

RECOMENDACIÓN INICIAL:
{recomendacion}

MEMORIA RECIENTE:
{memory_summary}

DUDA DEL ASESOR:
{pregunta}

REGLAS:
1. Responde usando primero el CONTEXTO DE DOCUMENTOS; si ahí no está el dato, dilo con "No especificado en los documentos".
2. La duda puede ser sobre un aliado distinto al recomendado: si el dato del aliado está en el contexto, úsalo.
3. No pidas llenar otra vez el machote salvo que falte un dato crítico.
4. Si la duda es fiscal, legal, regulatoria o contable, responde con prudencia.
5. No prometas aprobación, tasas, beneficios fiscales, deducciones ni condiciones legales.
6. No inventes cifras, tasas ni requisitos que no aparezcan en el contexto.
7. Recomienda validar con proveedor, institución, contador, fiscalista o team leader cuando aplique.
8. Da una respuesta práctica para que el asesor pueda continuar la conversación con el cliente.
9. No hagas búsqueda web en este modo interno.
10. Si la duda requiere información vigente, responde que debe validarse o sugiere usar una pregunta tipo "busca en internet".

FORMATO:
MODO DETECTADO: Seguimiento interno del caso

Respuesta:
<respuesta clara para el asesor>

Respuesta sugerida para el cliente:
<frase que el asesor puede decirle al cliente>

Recomendación para el asesor:
<qué debe hacer o evitar>

Validación recomendada:
<con quién debe validar>
"""

        completion = client.chat.completions.create(
            model=CHAT_MODEL,
            messages=[
                {
                    "role": "system",
                    "content": "Eres ARQ IA, asistente financiero interno para asesores EMPRESA."
                },
                {
                    "role": "user",
                    "content": prompt
                }
            ],
        )

        respuesta_raw = completion.choices[0].message.content

    # Guardar en memoria interna del modelo
    history = memory.get("history", [])

    history.append({
        "role": "user",
        "content": pregunta
    })

    history.append({
        "role": "assistant",
        "content": respuesta_raw
    })

    memory["history"] = history[-10:]

    # Guardar en historial visual del gr.Chatbot
    chat_history.append({
        "role": "user",
        "content": pregunta
    })

    chat_history.append({
        "role": "assistant",
        "content": respuesta_raw
    })

    # Limpia la caja de pregunta
    return chat_history, memory, ""


def clear_case():
    """Limpia la ficha, la salida, el chat de seguimiento y la memoria del caso."""
    return (
        "",
        '<div class="resultado-arq vacio">La respuesta aparecerá aquí.</div>',
        [],
        reset_memory()
    )

def toggle_credit_subtype(product: str):
    """Muestra u oculta el dropdown de subtipo según el producto seleccionado."""
    return gr.update(visible=(product == "Crédito"))
 
 
def toggle_tpv_subtype(product: str):
    """Muestra el dropdown de subtipo TPV solo cuando el producto es TPV."""
    return gr.update(visible=(product == "TPV"))


def handle_template(product: str, credit_subtype: str, tpv_subtype: str = "Presencial"):
    """Carga el machote correcto al pulsar 'Insertar Ficha' o al cambiar subtipo."""
    return autofill_template(product, credit_subtype, tpv_subtype)

# =========================
# App
# =========================
with gr.Blocks(title="ARQIA", css=EMPRESA_CSS) as demo:
    gr.Markdown(f"# ARQIA")
        
    # Estado de sesión para memoria conversacional
    session_state = gr.State(reset_memory())

    with gr.Row():
        with gr.Column(scale=5):
            product = gr.Radio(
                choices=PRODUCT_OPTIONS,
                label="Producto requerido",
                value="Crédito"
            )

            with gr.Row(elem_id="credit_subtype_row", visible=True) as credit_subtype_row:
                credit_subtype = gr.Dropdown(
                    choices=CREDIT_SUBTYPES,
                    value="Hipotecario",
                    label="Subtipo de crédito",
                    interactive=True,
                )
            
            with gr.Row(elem_id="tpv_subtype_row", visible=False) as tpv_subtype_row:
                tpv_subtype = gr.Dropdown(
                    choices=TPV_SUBTYPES,
                    value="Presencial",
                    label="Subtipo de TPV",
                    interactive=True,
                )

            with gr.Row():
                btn_template = gr.Button("Insertar Ficha")
                btn_reset = gr.Button("Nuevo caso")

        with gr.Column(scale=2, min_width=180, elem_id="logo_right_col"):
            logo_path = os.path.join(BASE_DIR, "LOGO OFICIAL EMPRESA.png")
            if os.path.exists(logo_path):
                gr.Image(
                    value=logo_path,
                    show_label=False,
                    interactive=False,
                    container=False,
                    width=140,
                    height=140
                )

    ficha = gr.Textbox(
        label="Dame los siguientes datos para darte una respuesta precisa",
        lines=16,
        placeholder="Inserta la plantilla e ingresa los datos para darte una respuesta precisa"
    )
    product.change(fn=toggle_credit_subtype, inputs=product, outputs=credit_subtype_row)
    product.change(fn=toggle_tpv_subtype, inputs=product, outputs=tpv_subtype_row)
    btn_template.click(fn=handle_template, inputs=[product, credit_subtype, tpv_subtype], outputs=ficha)
    credit_subtype.change(fn=handle_template, inputs=[product, credit_subtype, tpv_subtype], outputs=ficha)
    tpv_subtype.change(fn=handle_template, inputs=[product, credit_subtype, tpv_subtype], outputs=ficha)
 
    btn = gr.Button("Enviar")
 
    with gr.Column(visible=False) as loading_row:
        status_text = gr.Markdown(
            """
            <div style='
                width:100%;
                text-align:center;
                font-size:20px;
                font-weight:800;
                color:#FF6B00;
                padding:10px;
                border:2px solid #FF6B00;
                border-radius:6px;
                background-color:rgba(255,107,0,0.08);
            '>
                ⏳ Analizando información...
            </div>
            """,
            visible=True
        )
 
    out = gr.HTML(
        value='<div class="resultado-arq vacio">La respuesta aparecerá aquí.</div>',
        visible=True
    )
    gr.Markdown("### Pregunta de seguimiento del asesor")

    pregunta_seguimiento = gr.Textbox(
        label="Pregunta si tienes alguna duda",
        placeholder="Ejemplo: ¿Qué le digo si el cliente pregunta si esto es deducible fiscalmente?",
        lines=2
    )
    
    btn_seguimiento = gr.Button("Enviar duda")
    
    gr.Markdown("### Respuesta de ARQ IA")
    
    seguimiento_chat = gr.Chatbot(
        label="Seguimiento del caso",
        height=600,
        elem_id="seguimiento_chat"
    )

    with gr.Row():
        gr.HTML("<div style='height:18px;'></div>")
    
    with gr.Row():
        gr.HTML("<div style='flex:1'></div>")
        gr.Button(
            "Cerrar sesión",
            link="/logout?all_session=false",
            size="sm",
            min_width=100
        )
 
    btn.click(
        fn=show_loading,
        inputs=[],
        outputs=[loading_row, status_text, out, out]
    ).then(
        fn=run_chat,
        inputs=[product, credit_subtype, ficha, session_state],
        outputs=[loading_row, status_text, out, out, session_state]
    )
    btn_seguimiento.click(
        fn=responder_seguimiento,
        inputs=[pregunta_seguimiento, session_state, seguimiento_chat],
        outputs=[seguimiento_chat, session_state, pregunta_seguimiento]
    )
 
    btn_reset.click(
        fn=clear_case,
        inputs=[],
        outputs=[ficha, out, seguimiento_chat ,session_state]
    )

    with gr.Column(visible=False) as admin_panel:
        gr.Markdown("### Panel de Administrador")
        
        btn_export = gr.Button("Descargar historial CSV")
        csv_output = gr.File(label="Archivo generado", visible=False)
    
        btn_clear_history = gr.Button("Vaciar historial", variant="stop")
        clear_status = gr.Markdown("")
    
    btn_export.click(
        fn=exportar_csv,
        inputs=[],
        outputs=csv_output
    )
    
    btn_clear_history.click(
        fn=vaciar_historial,
        inputs=[],
        outputs=clear_status
    )
        
    demo.load(
        fn=is_admin_user,
        inputs=[],
        outputs=admin_panel
    )

def cargar_usuarios():
    """
    Usuarios y contraseñas desde el secret ARQIA_USUARIOS del Space (Settings > Variables and secrets).
    Formato: un 'usuario:contraseña' por línea (o separados por ';'). No se guardan en el código porque el Space es público.
    """
    pares = []
    for linea in re.split(r"[\n;]+", os.getenv("ARQIA_USUARIOS", "")):
        if ":" not in linea:
            continue
        usuario, clave = linea.split(":", 1)
        if usuario.strip() and clave.strip():
            pares.append((usuario.strip(), clave.strip()))
    if not pares:
        raise RuntimeError(
            "Falta el secret ARQIA_USUARIOS (un 'usuario:contraseña' por línea). "
            "Configúralo en Settings > Variables and secrets del Space."
        )
    return pares


if __name__ == "__main__":
    demo.launch(
        server_name="0.0.0.0",
        server_port=7860,
        auth=cargar_usuarios(),
        auth_message="ARQ IA — Ingresa tus credenciales EMPRESA",
        show_error=True,
        ssr_mode=False,
        allowed_paths=["/data"]
    )