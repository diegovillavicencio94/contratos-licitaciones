"""
enriquecedor.py — Enriquecimiento de metadatos por chunk.

Se ejecuta después de la narrativización y antes de la vectorización.
Añade a cada chunk metadatos que mejoran el retrieval y la transparencia:

- capitulo_presupuestario: clasificación temática (Sanidad, Educación, etc.)
- contiene_cifras: booleano, si el chunk tiene datos numéricos relevantes
- nivel_detalle: introduccion | partida | anexo (por posición en el documento)
- transformaciones: registro de qué módulos procesaron este chunk

Todos los métodos son heurísticos (Python puro, coste cero).

Entrada: lista de chunks post-narrativización + total_paginas del documento
Salida: misma lista con campos de metadatos añadidos a cada chunk
"""

import re


# ---------------------------------------------------------------------------
# Clasificación temática por keywords
# ---------------------------------------------------------------------------

# Mismo diccionario que server.py usa para detectar tema en las preguntas,
# pero aquí aplicado al contenido de los chunks en tiempo de indexación.
# Esto permite filtrado por capítulo en ChromaDB.

CAPITULOS_KEYWORDS = {
    "Sanidad": [
        "sanidad", "salud", "hospital", "médico", "sanitario", "sanitaria",
        "atención primaria", "farmacia", "farmacéutico", "epidemiolog",
        "urgencias", "clínic"
    ],
    "Educación": [
        "educación", "escuela", "universidad", "colegio", "enseñanza",
        "formación profesional", "becas", "docente", "escolar", "académic"
    ],
    "Infraestructuras": [
        "infraestructura", "carretera", "transporte", "obra pública",
        "ferrocarril", "tren", "autovía", "puerto", "aeropuerto",
        "movilidad", "vial"
    ],
    "Deuda Pública": [
        "deuda pública", "deuda", "amortización", "intereses de la deuda",
        "endeudamiento", "pasivo financiero", "operaciones financieras"
    ],
    "Servicios Sociales": [
        "servicios sociales", "dependencia", "discapacidad", "inclusión",
        "igualdad", "protección social", "bienestar social", "familia",
        "menor", "mayores", "tercera edad"
    ],
    "Empleo": [
        "empleo", "trabajo", "paro", "desempleo", "laboral", "ocupación",
        "formación para el empleo", "emprendimiento"
    ],
    "Vivienda": [
        "vivienda", "alquiler", "hipoteca", "rehabilitación",
        "vivienda social", "vivienda protegida"
    ],
    "Cultura": [
        "cultura", "museo", "arte", "patrimonio", "biblioteca",
        "archivo", "teatro", "cultural"
    ],
    "Medioambiente": [
        "medioambiente", "medio ambiente", "ecología", "sostenible",
        "sostenibilidad", "clima", "climático", "residuos",
        "transición ecológica", "biodiversidad", "agua", "hidráulic"
    ],
    "Seguridad": [
        "seguridad", "policía", "bombero", "emergencia", "protección civil",
        "justicia", "penitenciar"
    ],
    "Agricultura": [
        "agricultura", "ganadería", "rural", "pesca", "agroalimentar",
        "PAC", "regadío", "alimentaria", "alimentario"
    ],
    "Industria y Tecnología": [
        "industria", "tecnología", "digital", "innovación",
        "inteligencia artificial", "I+D", "investigación", "ciencia",
        "telecomunicacion"
    ],
    "Fiscalidad": [
        "impuesto", "tributo", "fiscal", "irpf", "iva", "tasas",
        "recaudación", "ingreso tributario", "ingreso fiscal"
    ],
    "Administración General": [
        "administración general", "función pública", "personal",
        "retribuciones", "gastos de personal", "funcionario",
        "alta dirección"
    ],
}


# Keywords que restan puntos a un capítulo cuando aparecen en el texto.
# Resuelve colisiones de substring: "seguridad alimentaria" no es Seguridad policial;
# "seguridad vial" tampoco. El score neto evita clasificaciones incorrectas.
_NEGATIVOS_KEYWORDS: dict[str, list[str]] = {
    "Seguridad": ["alimentaria", "alimentario", "vial"],
}


def _detectar_capitulo(texto: str) -> str:
    """
    Clasifica el chunk en un capítulo presupuestario por keywords.
    Usa puntuación neta (positivos - negativos) para evitar colisiones
    de substring como "seguridad alimentaria" → Seguridad policial.
    Devuelve "General" si ningún capítulo tiene score positivo.
    """
    texto_lower = texto.lower()
    puntuaciones = {}

    for capitulo, keywords in CAPITULOS_KEYWORDS.items():
        score = sum(1 for kw in keywords if kw in texto_lower)
        negativos = _NEGATIVOS_KEYWORDS.get(capitulo, [])
        score -= sum(1 for nkw in negativos if nkw in texto_lower)
        if score > 0:
            puntuaciones[capitulo] = score

    if not puntuaciones:
        return "General"

    return max(puntuaciones, key=puntuaciones.get)


# ---------------------------------------------------------------------------
# Detección de cifras
# ---------------------------------------------------------------------------

# Patrones que indican datos numéricos presupuestarios relevantes
_PATRONES_CIFRAS = [
    r'\d+[\.,]\d+\s*(millones|miles)',           # "25.384 millones"
    r'\d+[\.,]\d+\s*(euros|€)',                  # "1.200,50 euros"
    r'\d+[\.,]\d+\s*%',                          # "34,5%"
    r'\d{1,3}(?:\.\d{3})+',                      # "25.384.000" (formato español)
    r'€\s*\d+',                                  # "€ 500"
    r'presupuest\w*\s+(?:de\s+)?\d+',            # "presupuesto de 500"
    r'dotación\s+(?:de\s+)?\d+',                 # "dotación de 3.000"
    r'partida\s+(?:de\s+)?\d+',                  # "partida de 1.200"
]

# Compilar una sola vez
_REGEX_CIFRAS = [re.compile(p, re.IGNORECASE) for p in _PATRONES_CIFRAS]


def _contiene_cifras(texto: str) -> bool:
    """
    Determina si el chunk contiene datos numéricos presupuestarios relevantes.
    No basta con tener un número suelto — debe haber patrones de cifras
    en contexto financiero/presupuestario.
    """
    return any(r.search(texto) for r in _REGEX_CIFRAS)


# ---------------------------------------------------------------------------
# Nivel de detalle por posición
# ---------------------------------------------------------------------------

def _detectar_nivel_detalle(pagina: int, total_paginas: int) -> str:
    """
    Estima el nivel de detalle del chunk basándose en su posición
    dentro del documento.

    Heurística:
    - Primer 10% del documento → "introduccion" (portada, índice, resumen)
    - Último 10% → "anexo" (apéndices, notas, glosarios)
    - El resto → "partida" (contenido sustantivo)

    Para documentos cortos (< 10 páginas), todo es "partida" excepto
    la primera y última página.
    """
    if total_paginas <= 0:
        return "partida"

    if total_paginas < 10:
        if pagina <= 1:
            return "introduccion"
        if pagina >= total_paginas:
            return "anexo"
        return "partida"

    umbral_inicio = max(2, int(total_paginas * 0.10))
    umbral_final = int(total_paginas * 0.90)

    if pagina <= umbral_inicio:
        return "introduccion"
    if pagina >= umbral_final:
        return "anexo"
    return "partida"


# ---------------------------------------------------------------------------
# Función principal: enriquecer chunks
# ---------------------------------------------------------------------------

def enriquecer_chunks(chunks: list[dict], total_paginas: int = 0,
                      transformaciones_previas: list[str] = None) -> list[dict]:
    """
    Añade metadatos de enriquecimiento a cada chunk.

    Campos añadidos:
    - capitulo_presupuestario: str (categoría temática)
    - contiene_cifras: bool
    - nivel_detalle: str ("introduccion" | "partida" | "anexo")
    - transformaciones: str (comma-separated, ej: "extraido,normalizado,enriquecido")

    Args:
        chunks: lista de chunks post-narrativización
        total_paginas: número total de páginas del documento (del escaneo estructural)
        transformaciones_previas: lista de pasos ya aplicados a estos chunks
                                 (ej: ["extraido", "normalizado", "narrativizado"])

    Returns:
        Misma lista de chunks con campos de metadatos añadidos
    """
    base_transformaciones = transformaciones_previas or []

    for chunk in chunks:
        # Clasificación temática
        chunk["capitulo_presupuestario"] = _detectar_capitulo(chunk["texto"])

        # Detección de cifras
        chunk["contiene_cifras"] = _contiene_cifras(chunk["texto"])

        # Nivel de detalle por posición
        chunk["nivel_detalle"] = _detectar_nivel_detalle(
            chunk["pagina"], total_paginas
        )

        # Registro de transformaciones
        # Cada chunk sabe qué tipo de procesamiento recibió
        trans = list(base_transformaciones)  # copia para no mutar la original
        if chunk["tipo"] == "texto":
            if "normalizado" not in trans:
                trans.append("normalizado")
        elif chunk["tipo"] == "tabla_narrativizada":
            if "narrativizado" not in trans:
                trans.append("narrativizado")
        trans.append("enriquecido")
        chunk["transformaciones"] = ",".join(trans)

    return chunks


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.enriquecedor
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    # Chunks de prueba simulados
    chunks_test = [
        {
            "texto": "La dotación presupuestaria para sanidad asciende a 9.200 millones de euros, "
                     "lo que representa un incremento del 8,2% respecto al ejercicio anterior. "
                     "El gasto hospitalario concentra el 65% del capítulo sanitario.",
            "pagina": 15,
            "fuente": "data/raw/andalucia.pdf",
            "tipo": "texto"
        },
        {
            "texto": "Índice de contenidos. Capítulo 1: Introducción. Capítulo 2: Marco normativo. "
                     "Capítulo 3: Estructura del presupuesto.",
            "pagina": 2,
            "fuente": "data/raw/andalucia.pdf",
            "tipo": "texto"
        },
        {
            "texto": "En el presupuesto de la Comunidad Autónoma de Andalucía para 2026, "
                     "la partida de educación universitaria recibe una dotación de 2.150 millones "
                     "de euros, destinados a las diez universidades públicas andaluzas.",
            "pagina": 25,
            "fuente": "data/raw/andalucia.pdf",
            "tipo": "tabla_narrativizada"
        },
        {
            "texto": "Nota metodológica: los datos se expresan en miles de euros salvo "
                     "indicación contraria. Fuente: Consejería de Hacienda.",
            "pagina": 48,
            "fuente": "data/raw/andalucia.pdf",
            "tipo": "texto"
        },
    ]

    resultado = enriquecer_chunks(chunks_test, total_paginas=50,
                                  transformaciones_previas=["extraido"])

    for chunk in resultado:
        print(f"\n--- Página {chunk['pagina']} ({chunk['tipo']}) ---")
        print(f"  Capítulo:         {chunk['capitulo_presupuestario']}")
        print(f"  Contiene cifras:  {chunk['contiene_cifras']}")
        print(f"  Nivel detalle:    {chunk['nivel_detalle']}")
        print(f"  Transformaciones: {chunk['transformaciones']}")
        print(f"  Texto: {chunk['texto'][:80]}...")
