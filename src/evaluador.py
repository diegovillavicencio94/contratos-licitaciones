"""
evaluador.py — Evaluación de calidad y fiabilidad de las respuestas RAG.

Tres niveles de evaluación:
1. Métricas de retrieval: scores de similitud por chunk
2. Detección heurística: ¿el LLM admitió no saber?
3. Evaluación LLM: ¿la respuesta está fundamentada en el contexto?

Entrada: respuesta del LLM, chunks recuperados, contexto, pregunta
Salida: dict con todas las métricas de evaluación
"""


# Frases que indican que el LLM reconoció no tener información
_FRASES_NO_SABE = [
    "no dispongo", "no tengo información", "no aparece",
    "no cuento con", "no se encuentra", "información suficiente",
    "no puedo confirmar", "no está disponible"
]


def calcular_scores_retrieval(chunks: list[dict]) -> dict:
    """
    Calcula métricas de similitud sobre los chunks recuperados.
    Con cosine distance: 0 = idéntico, 1 = ortogonal, 2 = opuesto.
    Score = (1 - distancia) * 100, clamped a [0, 100].
    """
    if not chunks:
        return {"medio": None, "mejor": None, "peor": None}

    distancias = [c["distancia"] for c in chunks]
    return {
        "medio": round(max(0, (1 - sum(distancias) / len(distancias))) * 100, 2),
        "mejor": round(max(0, (1 - min(distancias))) * 100, 2),
        "peor": round(max(0, (1 - max(distancias))) * 100, 2),
    }


def detectar_admite_no_saber(respuesta: str) -> bool:
    """Detecta si la respuesta contiene frases que indican falta de información."""
    resp_lower = respuesta.lower()
    return any(frase in resp_lower for frase in _FRASES_NO_SABE)


def evaluar_fundamentacion(client, model: str, contexto: str,
                           pregunta: str, respuesta: str) -> str:
    """
    Evaluación post-respuesta con LLM.
    Verifica si la respuesta está fundamentada en el contexto.
    Devuelve: "fundamentada" | "parcial" | "no_fundamentada" | "no_evaluado"
    """
    try:
        eval_prompt = (
            f"Contexto proporcionado:\n{contexto[:1500]}\n\n"
            f"Pregunta: {pregunta}\n"
            f"Respuesta: {respuesta}\n\n"
            f"¿La respuesta está fundamentada exclusivamente en el contexto "
            f"proporcionado? Responde solo una palabra: si / parcial / no"
        )
        eval_resp = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": eval_prompt}],
            temperature=0.0,
            max_tokens=10
        )
        eval_raw = eval_resp.choices[0].message.content.strip().lower()
        if "si" in eval_raw or "sí" in eval_raw:
            return "fundamentada"
        elif "parcial" in eval_raw:
            return "parcial"
        elif "no" in eval_raw:
            return "no_fundamentada"
    except Exception:
        pass
    return "no_evaluado"


def evaluar_respuesta(client, model: str, contexto: str,
                      pregunta: str, respuesta: str,
                      chunks: list[dict]) -> dict:
    """
    Evaluación completa de una respuesta RAG.
    Combina las tres capas de evaluación en un solo dict.
    """
    scores = calcular_scores_retrieval(chunks)
    admite_no_saber = detectar_admite_no_saber(respuesta)
    fundamentacion = evaluar_fundamentacion(client, model, contexto, pregunta, respuesta)

    score_medio = scores["medio"]

    # Evaluación combinada
    if admite_no_saber:
        evaluacion = "sin_datos"
        pregunta_respondida = 0
    elif (score_medio or 0) >= 70:
        evaluacion = "coherente"
        pregunta_respondida = 1
    elif (score_medio or 0) >= 45:
        evaluacion = "parcial"
        pregunta_respondida = 1
    else:
        evaluacion = "incoherente"
        pregunta_respondida = 0

    return {
        "score_medio": score_medio,
        "score_mejor": scores["mejor"],
        "score_peor": scores["peor"],
        "admite_no_saber": admite_no_saber,
        "evaluacion": evaluacion,
        "eval_fundamentacion": fundamentacion,
        "pregunta_respondida": pregunta_respondida,
    }
