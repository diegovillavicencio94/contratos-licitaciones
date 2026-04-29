"""
narrativizador.py — Conversión de tablas presupuestarias a prosa narrativa.

Usa GPT-4o para convertir cada chunk de tipo "tabla" en texto continuo
que preserve todas las cifras y terminología original.

Entrada: lista de chunks (salida de chunker.chunkear, post-normalización)
Salida: misma lista con chunks de tabla convertidos a tipo "tabla_narrativizada"
"""

import os
import time
from src.config_llm import get_client, MODEL_NARR

MODELO = MODEL_NARR
PAUSA_ENTRE_LLAMADAS = 0.5


def _get_client():
    """Inicializa el cliente LLM (OpenAI o Ollama según .env)."""
    return get_client()


def narrativizar_tabla(texto_tabla: str, pagina: int, fuente: str,
                       texto_pagina: str = "") -> str:
    """
    Convierte los datos de una tabla en texto narrativo usando GPT-4o.

    Args:
        texto_tabla: tabla en formato "Cabecera: Valor | ..." (salida del chunker)
        pagina: número de página donde aparece la tabla
        fuente: ruta del PDF origen
        texto_pagina: texto completo de la página (contexto para identificar
                     CCAA, año, unidades monetarias y tema)

    Returns:
        Texto narrativo en prosa continua
    """
    client = _get_client()

    prompt = f"""Eres un redactor de documentos oficiales de presupuestos públicos españoles.
Tienes delante los datos de una tabla extraída de un documento presupuestario oficial y el texto de la página donde aparece esa tabla.

TEXTO COMPLETO DE LA PÁGINA (úsalo para identificar la comunidad autónoma, el año, las unidades monetarias y el tema):
{texto_pagina[:800] if texto_pagina else "No disponible"}

DATOS DE LA TABLA (página {pagina} de {fuente}):
{texto_tabla}

Tu tarea es convertir los datos de la tabla en texto narrativo en español.

Reglas estrictas:
- Usa EXACTAMENTE la misma terminología que aparece en el texto de la página y en la tabla. Si el documento dice "empleos no financieros", usa esa expresión exacta, no "gasto total". Si dice "dotación presupuestaria", usa "dotación presupuestaria".
- Menciona siempre y explícitamente: el nombre completo de la comunidad autónoma o comunidades, el año presupuestario, y las unidades monetarias (miles de euros o millones de euros)
- Menciona todas las cifras y conceptos relevantes de la tabla
- Si la tabla compara varias comunidades autónomas, menciona todas con sus cifras
- No inventes datos que no estén en la tabla o en el texto de la página
- No uses formato de lista ni bullets, solo prosa continua
- Máximo 200 palabras

Escribe el texto narrativo:"""

    respuesta = client.chat.completions.create(
        model=MODELO,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.1,
        max_tokens=500
    )
    return respuesta.choices[0].message.content.strip()


def narrativizar_chunks(chunks: list[dict]) -> list[dict]:
    """
    Procesa una lista de chunks: los de tipo "texto" pasan sin cambios,
    los de tipo "tabla" se convierten a prosa narrativa.

    Args:
        chunks: lista de dicts del chunker

    Returns:
        Lista de chunks con tablas narrativizadas (tipo "tabla_narrativizada")
    """
    chunks_narrativizados = []
    total_tablas = len([c for c in chunks if c["tipo"] == "tabla"])
    tablas_procesadas = 0

    if total_tablas > 0:
        print(f"   Narrativizando {total_tablas} tablas con {MODELO}...")

    for chunk in chunks:
        if chunk["tipo"] == "texto":
            chunks_narrativizados.append(chunk)
            continue

        try:
            texto_narrativo = narrativizar_tabla(
                chunk["texto"],
                chunk["pagina"],
                chunk["fuente"],
                chunk.get("texto_pagina", "")
            )
            chunks_narrativizados.append({
                "texto": texto_narrativo,
                "pagina": chunk["pagina"],
                "fuente": chunk["fuente"],
                "tipo": "tabla_narrativizada"
            })
            tablas_procesadas += 1
            print(f"   Tabla {tablas_procesadas}/{total_tablas} narrativizada (página {chunk['pagina']})")
            time.sleep(PAUSA_ENTRE_LLAMADAS)

        except Exception as e:
            print(f"   ERROR narrativizando tabla página {chunk['pagina']}: {e}")
            # Si falla, conservar el chunk original de tabla
            chunks_narrativizados.append(chunk)

    return chunks_narrativizados


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.narrativizador
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # Probar con un chunk de tabla simulado
    chunk_test = {
        "texto": "Concepto: Sanidad | Presupuesto 2025: 8.500.000 | Presupuesto 2026: 9.200.000 | Variación: 8,2%",
        "pagina": 15,
        "fuente": "data/raw/andalucia.pdf",
        "tipo": "tabla",
        "texto_pagina": "Presupuestos de la Comunidad Autónoma de Andalucía para el ejercicio 2026. Cifras en miles de euros."
    }

    print("--- Chunk original (tabla) ---")
    print(chunk_test["texto"])
    print()

    resultado = narrativizar_chunks([chunk_test])
    print("--- Chunk narrativizado ---")
    print(resultado[0]["texto"])
    print(f"Tipo: {resultado[0]['tipo']}")
