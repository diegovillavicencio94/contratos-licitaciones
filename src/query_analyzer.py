"""
query_analyzer.py — Análisis semántico de la pregunta del ciudadano.

Detecta CCAA, capítulo presupuestario y tipo de información solicitada
para construir filtros de ChromaDB que mejoren la precisión del retrieval.

Entrada: pregunta en texto libre
Salida: dict de filtro para ChromaDB (o None si no hay señales claras)
"""


# ── Variantes de CCAA ───────────────────────────────────────────────────────
# Mapea variantes coloquiales al valor exacto almacenado en ChromaDB.
# IMPORTANTE: estos valores deben coincidir EXACTAMENTE con lo que produce
# agente_triage.py (CCAA_POR_NOMBRE_ARCHIVO) y con lo que se almacena
# en el campo "ccaa" de ChromaDB.

CCAA_VARIANTES = {
    # Andalucía
    "andalucía":              "Comunidad Autónoma de Andalucía",
    "andalucia":              "Comunidad Autónoma de Andalucía",
    "junta de andalucía":     "Comunidad Autónoma de Andalucía",
    "junta de andalucia":     "Comunidad Autónoma de Andalucía",
    # Castilla y León
    "castilla y león":        "Comunidad de Castilla y León",
    "castilla y leon":        "Comunidad de Castilla y León",
    "castilla león":          "Comunidad de Castilla y León",
    "castilla leon":          "Comunidad de Castilla y León",
    # Madrid
    "madrid":                 "Comunidad de Madrid",
    "comunidad de madrid":    "Comunidad de Madrid",
    # Castilla-La Mancha
    "castilla la mancha":     "Castilla-La Mancha",
    "castilla-la mancha":     "Castilla-La Mancha",
    # Valencia
    "valencia":               "Comunidad Valenciana",
    "comunidad valenciana":   "Comunidad Valenciana",
    # Cataluña
    "cataluña":               "Cataluña",
    "catalunya":              "Cataluña",
    # País Vasco
    "país vasco":             "País Vasco",
    "pais vasco":             "País Vasco",
    "euskadi":                "País Vasco",
    # Otras CCAA
    "galicia":                "Galicia",
    "aragón":                 "Aragón",
    "aragon":                 "Aragón",
    "asturias":               "Principado de Asturias",
    "cantabria":              "Cantabria",
    "extremadura":            "Extremadura",
    "murcia":                 "Región de Murcia",
    "navarra":                "Comunidad Foral de Navarra",
    "la rioja":               "La Rioja",
    "baleares":               "Islas Baleares",
    "canarias":               "Canarias",
}


# ── Capítulos presupuestarios ───────────────────────────────────────────────

CAPITULOS_KEYWORDS = {
    "Sanidad": ["sanidad", "salud", "hospital", "médico", "sanitario", "sanitaria"],
    "Educación": ["educación", "escuela", "universidad", "colegio", "enseñanza"],
    "Infraestructuras": ["infraestructura", "carretera", "transporte", "obra", "tren"],
    "Deuda Pública": ["deuda pública", "deuda", "amortización", "endeudamiento"],
    "Servicios Sociales": ["servicios sociales", "dependencia", "discapacidad", "inclusión"],
    "Empleo": ["empleo", "trabajo", "paro", "desempleo", "laboral"],
    "Vivienda": ["vivienda", "alquiler", "hipoteca"],
    "Cultura": ["cultura", "museo", "arte", "patrimonio"],
    "Medioambiente": ["medioambiente", "medio ambiente", "ecología", "sostenible", "clima"],
    "Seguridad": ["seguridad", "policía", "bombero", "emergencia", "justicia"],
    "Agricultura": ["agricultura", "ganadería", "rural", "pesca"],
    "Industria y Tecnología": ["tecnología", "digital", "innovación", "I+D", "investigación"],
    "Fiscalidad": ["impuesto", "tributo", "fiscal", "irpf", "iva", "tasas", "recaudación"],
    "Administración General": ["administración general", "función pública", "funcionario"],
}

# ── Palabras clave de preguntas comparativas ────────────────────────────────

_PALABRAS_COMPARATIVAS = [
    "compara", "comparar", "comparame", "compárame", "comparación",
    "todas las comunidades", "todas las ccaa", "cada comunidad",
    "mayor", "menor", "más", "menos", "ranking", "cuál tiene",
    "cual tiene", "qué comunidad", "que comunidad", "entre comunidades",
    "diferencia entre", "versus", " vs ",
]


# ── Funciones de detección ──────────────────────────────────────────────────

def detectar_ccaa(pregunta: str) -> str | None:
    """
    Detecta si la pregunta menciona una CCAA específica.
    Busca variantes largas primero para evitar falsos positivos.
    Devuelve None si detecta más de una (pregunta comparativa).
    """
    p = pregunta.lower()
    encontradas = set()

    for variante in sorted(CCAA_VARIANTES.keys(), key=len, reverse=True):
        if variante in p:
            encontradas.add(CCAA_VARIANTES[variante])

    if len(encontradas) == 1:
        return encontradas.pop()
    return None


def detectar_capitulo(pregunta: str) -> str | None:
    """
    Detecta el capítulo presupuestario mencionado en la pregunta.
    Usa puntuación por coincidencias (mismo criterio que el enriquecedor).
    """
    p = pregunta.lower()
    puntuaciones = {}

    for capitulo, keywords in CAPITULOS_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in p)
        if score > 0:
            puntuaciones[capitulo] = score

    if not puntuaciones:
        return None
    return max(puntuaciones, key=puntuaciones.get)


def detectar_tema(pregunta: str) -> str:
    """Versión simplificada para logging."""
    return detectar_capitulo(pregunta) or "General"


def pide_cifras(pregunta: str) -> bool:
    """Detecta si la pregunta solicita datos numéricos."""
    p = pregunta.lower()
    return any(kw in p for kw in [
        "cuánto", "cuanto", "cifra", "dato", "millones",
        "presupuesto de", "gasto en", "inversión en", "inversion en"
    ])


def es_comparativa(pregunta: str) -> bool:
    """
    Detecta si la pregunta pide comparar múltiples comunidades.
    Usa dos señales: palabras clave comparativas O múltiples CCAA mencionadas.
    """
    p = pregunta.lower()

    # Señal 1: palabras clave comparativas
    if any(kw in p for kw in _PALABRAS_COMPARATIVAS):
        return True

    # Señal 2: más de una CCAA mencionada
    encontradas = set()
    for variante in sorted(CCAA_VARIANTES.keys(), key=len, reverse=True):
        if variante in p:
            encontradas.add(CCAA_VARIANTES[variante])
    if len(encontradas) > 1:
        return True

    return False


def construir_filtro(pregunta: str) -> dict | None:
    """
    Analiza la pregunta y construye un filtro where para ChromaDB.
    Devuelve None si no hay señales claras (retrieval por similitud pura).
    """
    condiciones = []

    ccaa = detectar_ccaa(pregunta)
    if ccaa:
        condiciones.append({"ccaa": ccaa})

    capitulo = detectar_capitulo(pregunta)
    if capitulo:
        condiciones.append({"capitulo_presupuestario": capitulo})

    if pide_cifras(pregunta):
        condiciones.append({"contiene_cifras": 1})

    if not condiciones:
        return None
    if len(condiciones) == 1:
        return condiciones[0]
    return {"$and": condiciones}
