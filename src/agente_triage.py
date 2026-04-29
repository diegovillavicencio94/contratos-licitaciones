"""
agente_triage.py — Clasificación automática de documentos presupuestarios.

Dos pasos complementarios:

Paso 1 — Escaneo estructural (Python puro, coste cero, todo el documento):
    Recorre todas las páginas con pdfplumber y genera una radiografía:
    páginas con/sin texto, número de tablas, ratio de composición,
    detección de páginas escaneadas.

Paso 2 — Clasificación semántica (LLM, primeras páginas con texto):
    Lee las primeras páginas que tengan texto (resiliente a portadas escaneadas)
    junto con el resumen estructural, y genera la ficha técnica.

Paso 2.5 — Fallback por nombre de archivo (Python puro, coste cero):
    Si el LLM falla o devuelve "Desconocida", intenta inferir la CCAA
    a partir del nombre del PDF. Red de seguridad contra modelos pequeños.

Entrada: ruta a un archivo PDF
Salida: diccionario con la ficha técnica completa (la "receta" de procesamiento)
"""

import os
import json
import re
import unicodedata
import pdfplumber
from src.config_llm import get_client, MODEL_LLM

MODELO = MODEL_LLM
PAGINAS_TEXTO_LLM = 3  # cuántas páginas CON TEXTO mandar al LLM


# ---------------------------------------------------------------------------
# Inferencia de CCAA por nombre de archivo (fallback Python puro)
# ---------------------------------------------------------------------------

# Mapea substrings del nombre de archivo → nombre oficial de CCAA.
CCAA_POR_NOMBRE_ARCHIVO = {
    "castillayleon":      "Comunidad de Castilla y León",
    "castilla_y_leon":    "Comunidad de Castilla y León",
    "castilla_leon":      "Comunidad de Castilla y León",
    "castillalamancha":   "Castilla-La Mancha",
    "castilla_la_mancha": "Castilla-La Mancha",
    "andalucia":          "Comunidad Autónoma de Andalucía",
    "valencia":           "Comunidad Valenciana",
    "cataluna":           "Cataluña",
    "catalunya":          "Cataluña",
    "galicia":            "Galicia",
    "paisvasco":          "País Vasco",
    "pais_vasco":         "País Vasco",
    "euskadi":            "País Vasco",
    "madrid":             "Comunidad de Madrid",
    "aragon":             "Aragón",
    "asturias":           "Principado de Asturias",
    "cantabria":          "Cantabria",
    "extremadura":        "Extremadura",
    "murcia":             "Región de Murcia",
    "navarra":            "Comunidad Foral de Navarra",
    "rioja":              "La Rioja",
    "baleares":           "Islas Baleares",
    "canarias":           "Canarias",
    "ceuta":              "Ceuta",
    "melilla":            "Melilla",
}


def _quitar_acentos(texto: str) -> str:
    """Elimina acentos para comparación flexible de nombres de archivo."""
    return "".join(
        c for c in unicodedata.normalize("NFD", texto)
        if unicodedata.category(c) != "Mn"
    )


def _inferir_ccaa_por_nombre(ruta_pdf: str) -> str | None:
    """
    Intenta inferir la CCAA a partir del nombre del archivo PDF.
    Busca variantes más largas primero para evitar falsos positivos.
    Devuelve el nombre oficial o None si no hay coincidencia.
    """
    nombre = _quitar_acentos(os.path.basename(ruta_pdf).lower())

    for clave in sorted(CCAA_POR_NOMBRE_ARCHIVO.keys(), key=len, reverse=True):
        if _quitar_acentos(clave) in nombre:
            return CCAA_POR_NOMBRE_ARCHIVO[clave]

    return None


def _inferir_anio_por_nombre(ruta_pdf: str) -> int:
    """Extrae el año fiscal del nombre del archivo si lo contiene."""
    match = re.search(r"20\d{2}", os.path.basename(ruta_pdf))
    return int(match.group()) if match else 0


def _get_client():
    """Inicializa el cliente LLM (OpenAI o Ollama según .env)."""
    return get_client()


# ---------------------------------------------------------------------------
# Paso 1: Escaneo estructural (Python puro, todo el documento)
# ---------------------------------------------------------------------------

def escanear_estructura(ruta_pdf: str) -> dict:
    """
    Recorre todas las páginas del PDF y genera una radiografía estructural.
    No usa LLM — puro Python con pdfplumber. Coste cero.
    """
    total_paginas = 0
    paginas_con_texto = 0
    paginas_sin_texto_nums = []
    total_tablas = 0
    paginas_con_tablas = 0
    primeras_con_texto = []

    with pdfplumber.open(ruta_pdf) as pdf:
        total_paginas = len(pdf.pages)

        for i, pagina in enumerate(pdf.pages):
            numero = i + 1
            texto = pagina.extract_text()
            tablas = pagina.extract_tables()
            n_tablas = len(tablas) if tablas else 0

            tiene_texto = bool(texto and texto.strip())

            if tiene_texto:
                paginas_con_texto += 1
                if len(primeras_con_texto) < PAGINAS_TEXTO_LLM:
                    primeras_con_texto.append({
                        "numero": numero,
                        "texto": texto
                    })
            else:
                paginas_sin_texto_nums.append(numero)

            if n_tablas > 0:
                paginas_con_tablas += 1
                total_tablas += n_tablas

    ratio = paginas_con_tablas / total_paginas if total_paginas > 0 else 0
    if ratio >= 0.5:
        complejidad = "tabular"
    elif ratio >= 0.15:
        complejidad = "mixto"
    else:
        complejidad = "narrativo"

    return {
        "total_paginas": total_paginas,
        "paginas_con_texto": paginas_con_texto,
        "paginas_sin_texto": len(paginas_sin_texto_nums),
        "paginas_sin_texto_nums": paginas_sin_texto_nums,
        "total_tablas": total_tablas,
        "paginas_con_tablas": paginas_con_tablas,
        "ratio_tablas": round(ratio, 2),
        "complejidad_estimada": complejidad,
        "primeras_paginas_con_texto": primeras_con_texto
    }


# ---------------------------------------------------------------------------
# Paso 2: Clasificación semántica (LLM)
# ---------------------------------------------------------------------------

def _clasificar_con_llm(texto_muestra: str, estructura: dict, ruta_pdf: str) -> dict:
    """
    Clasifica el documento usando el LLM configurado.
    Recibe el texto de las primeras páginas + el resumen estructural.
    """
    resumen_estructura = (
        f"El documento tiene {estructura['total_paginas']} páginas: "
        f"{estructura['paginas_con_texto']} con texto, "
        f"{estructura['paginas_sin_texto']} sin texto (escaneadas/imagen). "
        f"Contiene {estructura['total_tablas']} tablas distribuidas en "
        f"{estructura['paginas_con_tablas']} páginas. "
        f"Composición estimada: {estructura['complejidad_estimada']}."
    )

    prompt = f"""Eres un clasificador de documentos presupuestarios de administraciones públicas españolas.
Analiza el texto de las primeras páginas de un PDF y devuelve una ficha técnica.

RESUMEN ESTRUCTURAL DEL DOCUMENTO:
{resumen_estructura}

TEXTO DE LAS PRIMERAS PÁGINAS:
{texto_muestra[:4000]}

Responde EXCLUSIVAMENTE con un JSON válido (sin texto adicional, sin markdown, sin backticks):

{{
    "comunidad_autonoma": "nombre oficial según el propio documento",
    "anio_fiscal": 2026,
    "tipo_documento": "presupuesto_narrativo | presupuesto_tabular | resumen_ejecutivo | ley_presupuestos | otro",
    "confianza_clasificacion": 0.95,
    "patrones_cabecera": ["regex de líneas de cabecera repetidas en cada página"]
}}

Reglas:
- comunidad_autonoma: extrae el nombre EXACTAMENTE como aparece en títulos, encabezados
  o textos oficiales del propio documento. Usa la denominación oficial completa
  (ej: si el documento dice "Junta de Extremadura", busca el nombre oficial
  de esa comunidad, que es "Extremadura"). Si el documento es estatal, pon "Estado".
  Si cubre varias comunidades, pon "Varias". Si no puedes determinarlo, pon "Desconocida".
- anio_fiscal: extrae el año del ejercicio presupuestario del texto. Si no aparece, pon 0.
- tipo_documento: elige el que mejor describe el contenido predominante.
- confianza_clasificacion: 0.0 a 1.0 según qué tan claro está en el texto.
- patrones_cabecera: regex de cadenas que aparecen repetidas en múltiples páginas
  (encabezados, pies, títulos de sección). Lista vacía si no detectas ninguna.

JSON:"""

    client = _get_client()
    respuesta = client.chat.completions.create(
        model=MODELO,
        messages=[{"role": "user", "content": prompt}],
        temperature=0.0,
        max_tokens=500
    )

    texto_respuesta = respuesta.choices[0].message.content.strip()
    texto_respuesta = texto_respuesta.replace("```json", "").replace("```", "").strip()

    ficha = json.loads(texto_respuesta)

    campos_requeridos = ["comunidad_autonoma", "anio_fiscal", "tipo_documento",
                         "confianza_clasificacion", "patrones_cabecera"]
    for campo in campos_requeridos:
        if campo not in ficha:
            raise ValueError(f"Campo '{campo}' ausente en respuesta del LLM")

    ficha["anio_fiscal"] = int(ficha["anio_fiscal"])
    ficha["confianza_clasificacion"] = float(ficha["confianza_clasificacion"])
    if not isinstance(ficha["patrones_cabecera"], list):
        ficha["patrones_cabecera"] = []

    return ficha


# ---------------------------------------------------------------------------
# Receta por defecto (fallback si todo falla)
# ---------------------------------------------------------------------------

def _receta_por_defecto(ruta_pdf: str, estructura: dict = None) -> dict:
    """
    Receta genérica cuando el LLM no puede clasificar el documento.
    Intenta inferir CCAA y año del nombre del archivo antes de rendirse.
    """
    ccaa_inferida = _inferir_ccaa_por_nombre(ruta_pdf) or "Desconocida"
    anio_inferido = _inferir_anio_por_nombre(ruta_pdf)
    confianza = 0.5 if ccaa_inferida != "Desconocida" else 0.0

    receta = {
        "comunidad_autonoma": ccaa_inferida,
        "anio_fiscal": anio_inferido,
        "tipo_documento": "desconocido",
        "confianza_clasificacion": confianza,
        "patrones_cabecera": [],
        "fuente": ruta_pdf
    }
    if estructura:
        receta["estructura"] = estructura

    if ccaa_inferida != "Desconocida":
        print(f"   → CCAA inferida del nombre de archivo: {ccaa_inferida}")

    return receta


# ---------------------------------------------------------------------------
# Función principal: analizar_documento
# ---------------------------------------------------------------------------

def analizar_documento(ruta_pdf: str) -> dict:
    """
    Analiza un PDF en dos pasos y devuelve su ficha técnica para el pipeline.

    Paso 1: Escaneo estructural (Python puro, todo el documento, gratis)
    Paso 2: Clasificación semántica (LLM, primeras páginas con texto)
    Paso 2.5: Si el LLM devuelve "Desconocida", fallback por nombre de archivo
    """
    # --- Paso 1: Escaneo estructural ---
    print(f"   Escaneando estructura del documento...")
    estructura = escanear_estructura(ruta_pdf)
    print(f"   → {estructura['total_paginas']} páginas | "
          f"{estructura['paginas_con_texto']} con texto | "
          f"{estructura['total_tablas']} tablas | "
          f"composición: {estructura['complejidad_estimada']}")

    if estructura["paginas_sin_texto"] > 0:
        print(f"   ⚠ {estructura['paginas_sin_texto']} páginas sin texto "
              f"(escaneadas/imagen): {estructura['paginas_sin_texto_nums']}")

    # --- Construir texto muestra para el LLM ---
    paginas_texto = estructura.get("primeras_paginas_con_texto", [])
    if not paginas_texto:
        print(f"   ⚠ No se pudo extraer texto de ninguna página — usando fallback")
        return _receta_por_defecto(ruta_pdf, estructura)

    texto_muestra = "\n\n".join(
        f"--- PÁGINA {p['numero']} ---\n{p['texto']}"
        for p in paginas_texto
    )

    # --- Paso 2: Clasificación con LLM ---
    try:
        print(f"   Clasificando con {MODELO} (páginas {', '.join(str(p['numero']) for p in paginas_texto)})...")
        ficha = _clasificar_con_llm(texto_muestra, estructura, ruta_pdf)

        # Paso 2.5: Si el LLM devolvió "Desconocida", intentar fallback por nombre
        if ficha.get("comunidad_autonoma") in ("Desconocida", "", None):
            ccaa_nombre = _inferir_ccaa_por_nombre(ruta_pdf)
            if ccaa_nombre:
                print(f"   ⚠ LLM devolvió CCAA desconocida — corregido por nombre: {ccaa_nombre}")
                ficha["comunidad_autonoma"] = ccaa_nombre
                ficha["confianza_clasificacion"] = min(ficha["confianza_clasificacion"], 0.5)

        # Combinar ficha del LLM con datos estructurales
        ficha["fuente"] = ruta_pdf
        ficha["estructura"] = {
            "total_paginas": estructura["total_paginas"],
            "paginas_con_texto": estructura["paginas_con_texto"],
            "paginas_sin_texto": estructura["paginas_sin_texto"],
            "paginas_sin_texto_nums": estructura["paginas_sin_texto_nums"],
            "total_tablas": estructura["total_tablas"],
            "paginas_con_tablas": estructura["paginas_con_tablas"],
            "ratio_tablas": estructura["ratio_tablas"],
            "complejidad_estimada": estructura["complejidad_estimada"]
        }

        return ficha

    except json.JSONDecodeError as e:
        print(f"   ⚠ Error parseando respuesta del LLM: {e}")
        return _receta_por_defecto(ruta_pdf, estructura)

    except Exception as e:
        print(f"   ⚠ Error en clasificación LLM: {e}")
        return _receta_por_defecto(ruta_pdf, estructura)


# ---------------------------------------------------------------------------
# Reparación de metadatos inválidos en ChromaDB
# ---------------------------------------------------------------------------

_CCAA_INVALIDAS = {"Desconocida", "", None}
_BATCH_SIZE = 500


def reparar_metadatos_invalidos(
    coleccion,
    ruta_fichas: str = "data/processed/fichas_triage.json",
    dry_run: bool = False,
) -> dict:
    """
    Corrige el campo 'ccaa' de chunks con CCAA inválida en ChromaDB,
    inferiendo el valor correcto desde el nombre del archivo fuente.

    También actualiza fichas_triage.json para mantener consistencia.
    Reutiliza _inferir_ccaa_por_nombre — única fuente de verdad para la inferencia.

    Args:
        coleccion:    Objeto de colección ChromaDB ya conectado.
        ruta_fichas:  Ruta al JSON de fichas de triage.
        dry_run:      Si True, calcula los cambios sin aplicarlos.

    Returns:
        Dict con resumen: {"chromadb": {fuente: n_chunks}, "fichas": n_fichas}
    """
    # ── ChromaDB ────────────────────────────────────────────────────────────────────
    datos = coleccion.get(include=["metadatas"])
    ids, metadatas = datos["ids"], datos["metadatas"]

    por_fuente: dict[str, list[tuple[str, dict]]] = {}
    for chunk_id, meta in zip(ids, metadatas):
        if meta.get("ccaa") not in _CCAA_INVALIDAS:
            continue
        fuente = meta.get("fuente", "")
        ccaa_inferida = _inferir_ccaa_por_nombre(fuente)
        if not ccaa_inferida:
            continue
        if fuente not in por_fuente:
            por_fuente[fuente] = []
        meta_nueva = dict(meta)
        meta_nueva["ccaa"] = ccaa_inferida
        por_fuente[fuente].append((chunk_id, meta_nueva))

    resumen_chromadb: dict[str, int] = {}
    for fuente, items in por_fuente.items():
        nombre = os.path.basename(fuente)
        ccaa = items[0][1]["ccaa"]
        print(f"  {nombre}: {len(items)} chunks → '{ccaa}'" + (" [dry-run]" if dry_run else ""))
        resumen_chromadb[nombre] = len(items)

        if not dry_run:
            ids_b = [i for i, _ in items]
            meta_b = [m for _, m in items]
            for i in range(0, len(ids_b), _BATCH_SIZE):
                coleccion.update(
                    ids=ids_b[i:i + _BATCH_SIZE],
                    metadatas=meta_b[i:i + _BATCH_SIZE],
                )

    # ── fichas_triage.json ────────────────────────────────────────────────────
    n_fichas = 0
    if os.path.exists(ruta_fichas):
        with open(ruta_fichas, "r", encoding="utf-8") as f:
            fichas = json.load(f)

        modificadas = False
        for ficha in fichas:
            if ficha.get("comunidad_autonoma") not in _CCAA_INVALIDAS:
                continue
            ccaa_inferida = _inferir_ccaa_por_nombre(ficha.get("fuente", ""))
            if not ccaa_inferida:
                continue
            anio_inferido = _inferir_anio_por_nombre(ficha.get("fuente", ""))
            nombre = os.path.basename(ficha.get("fuente", ""))
            print(f"  ficha {nombre}: '{ficha.get('comunidad_autonoma')}' → '{ccaa_inferida}'" + (" [dry-run]" if dry_run else ""))
            if not dry_run:
                ficha["comunidad_autonoma"] = ccaa_inferida
                ficha["anio_fiscal"] = anio_inferido or ficha.get("anio_fiscal", 0)
                ficha["confianza_clasificacion"] = 0.5
                modificadas = True
            n_fichas += 1

        if not dry_run and modificadas:
            with open(ruta_fichas, "w", encoding="utf-8") as f:
                json.dump(fichas, f, ensure_ascii=False, indent=2)

    return {"chromadb": resumen_chromadb, "fichas": n_fichas}


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.agente_triage
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        raw_dir = "data/raw"
        pdfs = [f for f in os.listdir(raw_dir) if f.endswith(".pdf")] if os.path.exists(raw_dir) else []
        if not pdfs:
            print("Uso: python -m src.agente_triage <ruta_pdf>")
            sys.exit(1)
        rutas = [os.path.join(raw_dir, f) for f in sorted(pdfs)]
    else:
        rutas = [sys.argv[1]]

    for ruta in rutas:
        print(f"\n{'='*60}")
        print(f"Analizando: {ruta}")
        print(f"{'='*60}")

        ficha = analizar_documento(ruta)

        print(f"\n--- Ficha técnica ---")
        print(f"  CCAA:        {ficha['comunidad_autonoma']}")
        print(f"  Año fiscal:  {ficha['anio_fiscal']}")
        print(f"  Tipo:        {ficha['tipo_documento']}")
        print(f"  Confianza:   {ficha['confianza_clasificacion']}")
        print(f"  Patrones:    {len(ficha.get('patrones_cabecera', []))}")

        est = ficha.get("estructura", {})
        if est:
            print(f"\n--- Estructura ---")
            print(f"  Páginas:     {est.get('total_paginas', '?')} "
                  f"({est.get('paginas_con_texto', '?')} con texto, "
                  f"{est.get('paginas_sin_texto', '?')} sin texto)")
            print(f"  Tablas:      {est.get('total_tablas', '?')} "
                  f"en {est.get('paginas_con_tablas', '?')} páginas")
            print(f"  Composición: {est.get('complejidad_estimada', '?')}")

            if est.get("paginas_sin_texto_nums"):
                print(f"  ⚠ Sin texto:  páginas {est['paginas_sin_texto_nums']}")
