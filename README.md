# CHATBOT

Asistente interno para asesores financieros. Responde preguntas sobre productos de crédito, arrendamiento, factoraje, inversión, FX y TPV usando **RAG** (búsqueda en documentos de producto) más un **motor de decisión determinista** que evalúa elegibilidad y ranking de aliados.

> Este repositorio contiene **solo el código**. Los documentos de producto, las tasas y los criterios de los aliados son información privada y **no están incluidos**.

## Componentes

| Archivo | Qué hace |
|---|---|
| `app.py` | Interfaz Gradio, RAG con FAISS y embeddings de OpenAI, memoria conversacional y login de asesores. |
| `motor.py` | Motor de decisión sin dependencias de OpenAI ni Gradio: lee fichas de cliente, evalúa elegibilidad y rankea crédito e inversión. |
| `auditor.py` | Verifica con expresiones regulares que cada cifra de la respuesta (tasas, montos, plazos) exista en las fuentes; no llama a ninguna API. |
| `cnp.py` | Flujo TPV Card Not Present: clasificación de giro, ruta de afiliación y checklist. |
| `pruebas/` | Pruebas de regresión del motor, del auditor y de CNP. |

## Requisitos

- Python 3.10 o superior
- Una clave de OpenAI (solo para ejecutar el chatbot completo)

```bash
pip install -r requirements.txt
```

## Configuración

Ningún secreto vive en el código. Se leen de variables de entorno:

| Variable | Uso |
|---|---|
| `OPENAI_API_KEY` | Clave de OpenAI para embeddings y respuestas. |
| `ARQIA_USUARIOS` | Un `usuario:contraseña` por línea para el login de asesores. |

Para desarrollo local puedes crear un archivo `.env` (ya está en `.gitignore`):

```
OPENAI_API_KEY=tu_clave
ARQIA_USUARIOS=asesor@ejemplo.com:contraseña
```

## Datos

La aplicación espera una carpeta `data/` junto a `app.py`, organizada por familia de producto y aliado:

```
data/
  credito/<tipo>/<aliado>/{producto.json, criterios.json, producto.pdf}
  arrendamiento/puro/<aliado>/...
  factoraje/general/...
  inversion/general/...
  fx/general/...
  tpv/...
  guias/*.json
```

Sin esa carpeta la app no arranca. Puedes crear tu propia estructura con documentos propios.

## Ejecución

```bash
python app.py
```

## Pruebas

El motor y el auditor no usan OpenAI ni Gradio:

```bash
python pruebas/correr_pruebas.py
python pruebas/probar_auditor.py
python pruebas/probar_cnp.py
```

Algunas pruebas leen `data/` y no pasarán sin ella.

## Despliegue

Pensado para Hugging Face Spaces (Gradio). Las claves se configuran en *Settings → Variables and secrets*, nunca en el repositorio.
