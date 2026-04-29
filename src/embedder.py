"""
embedder.py — Generación de embeddings y almacenamiento en ChromaDB.

Genera un embedding por chunk usando OpenAI text-embedding-3-small (1536 dims)
y lo almacena en ChromaDB con sus metadatos.

Metadatos almacenados por chunk:
- Base: pagina, fuente, tipo
- Del agente (Fase 2): ccaa, anio_fiscal, tipo_documento, confianza_clasificacion,
                        complejidad_estimada, total_paginas, total_tablas
- Del enriquecedor (Fase 3): capitulo_presupuestario, contiene_cifras,
                              nivel_detalle, transformaciones

Entrada: lista de chunks procesados (post-enriquecimiento)
Salida: None (escribe directamente en ChromaDB)
"""

import os
from src.config_llm import get_client, MODEL_EMBED
import chromadb

MODELO_EMBEDDING = MODEL_EMBED
RUTA_VECTORDB = "data/vectordb"
NOMBRE_COLECCION = "presupuestos"

# Campos planos que se extraen de la receta del agente para ChromaDB
_CAMPOS_RECETA = ["ccaa", "anio_fiscal", "tipo_documento", "confianza_clasificacion"]
_CAMPOS_ESTRUCTURA = ["complejidad_estimada", "total_paginas", "total_tablas"]

# Campos del enriquecedor que se leen directamente del chunk
_CAMPOS_ENRIQUECIMIENTO = [
    "capitulo_presupuestario",
    "contiene_cifras",
    "nivel_detalle",
    "transformaciones"
]


def _get_client():
    """Inicializa el cliente LLM (OpenAI o Ollama según .env)."""
    return get_client()


def _get_coleccion():
    """Obtiene o crea la colección de ChromaDB con distancia coseno explícita."""
    chroma = chromadb.PersistentClient(path=RUTA_VECTORDB)
    return chroma.get_or_create_collection(
        name=NOMBRE_COLECCION,
        metadata={"hnsw:space": "cosine"}
    )


def _extraer_metadatos_planos(receta: dict) -> dict:
    """
    Extrae los campos relevantes de la receta del agente y los aplana
    para compatibilidad con ChromaDB (solo acepta valores planos).
    """
    meta = {}

    # comunidad_autonoma → ccaa (renombrado para brevedad en queries)
    if "comunidad_autonoma" in receta:
        meta["ccaa"] = receta["comunidad_autonoma"]
    for campo in _CAMPOS_RECETA:
        if campo != "ccaa" and campo in receta:
            meta[campo] = receta[campo]

    # Campos del sub-dict estructura (aplanados al nivel superior)
    estructura = receta.get("estructura", {})
    for campo in _CAMPOS_ESTRUCTURA:
        if campo in estructura:
            meta[campo] = estructura[campo]

    return meta


def vectorizar(chunks: list[dict], fuente: str, metadatos_documento: dict = None) -> None:
    """
    Embede y almacena chunks en ChromaDB.

    Args:
        chunks: lista de chunks procesados (con metadatos del enriquecedor)
        fuente: ruta del PDF origen (para detección de duplicados)
        metadatos_documento: dict del agente de triage con metadatos a nivel
                            documento. Se aplanan e inyectan en cada chunk.
    """
    coleccion = _get_coleccion()
    client = _get_client()

    # Detección de duplicados: si ya hay vectores de esta fuente, saltar
    existentes = coleccion.get(where={"fuente": fuente})
    if existentes and len(existentes["ids"]) > 0:
        print(f"   Ya existe en la base de datos ({len(existentes['ids'])} chunks) — saltando")
        return

    # Preparar metadatos del agente (una vez, para todos los chunks)
    meta_agente = {}
    if metadatos_documento:
        meta_agente = _extraer_metadatos_planos(metadatos_documento)

    vectorizados = 0
    for i, chunk in enumerate(chunks):
        if not chunk["texto"].strip():
            continue

        # Generar embedding
        respuesta = client.embeddings.create(
            input=chunk["texto"],
            model=MODELO_EMBEDDING
        )
        vector = respuesta.data[0].embedding

        # --- Metadatos base del chunk ---
        meta = {
            "pagina": chunk["pagina"],
            "fuente": chunk["fuente"],
            "tipo": chunk["tipo"]
        }

        # --- Metadatos del agente de triage (nivel documento) ---
        meta.update(meta_agente)

        # --- Metadatos del enriquecedor (nivel chunk) ---
        for campo in _CAMPOS_ENRIQUECIMIENTO:
            if campo in chunk:
                valor = chunk[campo]
                # ChromaDB solo acepta str, int, float — bool nativo puede fallar
                if isinstance(valor, bool):
                    valor = int(valor)  # True → 1, False → 0
                meta[campo] = valor

        # ID único
        id_unico = f"{fuente}_chunk_{i}"

        coleccion.add(
            ids=[id_unico],
            embeddings=[vector],
            documents=[chunk["texto"]],
            metadatas=[meta]
        )

        vectorizados += 1
        print(f"   chunk {vectorizados}/{len(chunks)} vectorizado")

    print(f"   Total vectorizados: {vectorizados}")


def contar_vectores() -> int:
    """Devuelve el número total de vectores en la colección."""
    coleccion = _get_coleccion()
    return coleccion.count()


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.embedder
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    coleccion = _get_coleccion()
    total = coleccion.count()
    print(f"Vectores en ChromaDB: {total}")

    if total > 0:
        muestra = coleccion.peek(limit=3)
        print(f"\n--- Muestra de {min(3, total)} vectores ---")
        for i in range(len(muestra["ids"])):
            print(f"  ID: {muestra['ids'][i]}")
            meta = muestra['metadatas'][i]
            print(f"  Meta base:    pagina={meta.get('pagina')}, tipo={meta.get('tipo')}")
            print(f"  Meta agente:  ccaa={meta.get('ccaa', 'N/A')}, "
                  f"anio={meta.get('anio_fiscal', 'N/A')}")
            print(f"  Meta enriq:   capitulo={meta.get('capitulo_presupuestario', 'N/A')}, "
                  f"cifras={meta.get('contiene_cifras', 'N/A')}, "
                  f"detalle={meta.get('nivel_detalle', 'N/A')}")
            print(f"  Transf:       {meta.get('transformaciones', 'N/A')}")
            print(f"  Texto: {muestra['documents'][i][:80]}...")
            print()
