"""
reranker.py — Filtrado, deduplicación y re-ranking de chunks recuperados.

Se ejecuta después del retrieval y antes de construir el contexto para el LLM.
Reduce ruido eliminando chunks irrelevantes y duplicados.

Entrada: lista de chunks con distancia (salida de ChromaDB query)
Salida: lista filtrada, deduplicada y ordenada por relevancia
"""

UMBRAL_DISTANCIA = 1.2   # cosine distance: 0 = idéntico, >1 = irrelevante
UMBRAL_JACCARD = 0.6     # solapamiento de palabras para considerar duplicado
MAX_CHUNKS_DEFAULT = 5   # máximo de chunks a enviar al LLM (cuando no se especifica)


def filtrar_por_distancia(chunks: list[dict]) -> list[dict]:
    """Elimina chunks con distancia superior al umbral."""
    filtrados = [c for c in chunks if c["distancia"] < UMBRAL_DISTANCIA]
    if not filtrados and chunks:
        filtrados = [min(chunks, key=lambda c: c["distancia"])]
    return filtrados


def deduplicar(chunks: list[dict]) -> list[dict]:
    """
    Elimina chunks con contenido muy similar (Jaccard > umbral).
    Mantiene el de menor distancia (más relevante).
    Los chunks deben llegar ordenados por distancia ascendente.
    """
    resultado = []
    for chunk in sorted(chunks, key=lambda c: c["distancia"]):
        palabras = set(chunk["texto"].lower().split())
        if not palabras:
            continue
        es_duplicado = False
        for existente in resultado:
            palabras_ex = set(existente["texto"].lower().split())
            if not palabras_ex:
                continue
            interseccion = len(palabras & palabras_ex)
            union = len(palabras | palabras_ex)
            if union > 0 and interseccion / union > UMBRAL_JACCARD:
                es_duplicado = True
                break
        if not es_duplicado:
            resultado.append(chunk)
    return resultado


def rerank(chunks: list[dict], max_chunks: int = MAX_CHUNKS_DEFAULT) -> list[dict]:
    """
    Pipeline completo: filtrar → deduplicar → limitar.

    Args:
        chunks: lista de chunks con campo "distancia"
        max_chunks: máximo de chunks a devolver (dinámico según tipo de pregunta)

    Returns:
        Los mejores chunks para enviar al LLM
    """
    filtrados = filtrar_por_distancia(chunks)
    dedup = deduplicar(filtrados)
    return dedup[:max_chunks]
