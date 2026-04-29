"""
pipeline.py — Orquestador del pipeline de ingesta RAG.

Coordina la secuencia: triage → extracción → chunking → normalización →
narrativización → enriquecimiento → vectorización.

No contiene lógica de procesamiento propia — delega en los módulos de src/.

Uso:
    venv/bin/python pipeline.py              # procesa todos los PDFs en data/raw/
    venv/bin/python pipeline.py --rebuild     # borra la BD y reprocesa todo
    venv/bin/python pipeline.py --repair      # corrige CCAA inválidas sin re-embeber
    venv/bin/python pipeline.py --repair --dry-run  # muestra qué cambiaría
    venv/bin/python pipeline.py --no-triage   # salta el agente (comportamiento legacy)
"""

import os
import sys
import json
import shutil
from dotenv import load_dotenv

# Cargar .env una sola vez aqui — todos los módulos hijos heredan el entorno
load_dotenv()

from src.config_llm import info as llm_info
from src.agente_triage import analizar_documento, reparar_metadatos_invalidos
from src.extractor import extraer
from src.chunker import chunkear
from src.normalizador import normalizar_texto
from src.narrativizador import narrativizar_chunks
from src.enriquecedor import enriquecer_chunks
from src.embedder import vectorizar, contar_vectores


# ---------------------------------------------------------------------------
# Gestión del JSON intermedio (persistencia entre ejecuciones)
# ---------------------------------------------------------------------------

RUTA_JSON = "data/processed/datos_extraidos.json"
RUTA_FICHAS = "data/processed/fichas_triage.json"


def _cargar_json() -> list:
    """Carga el JSON de datos extraídos si existe."""
    if os.path.exists(RUTA_JSON):
        with open(RUTA_JSON, "r", encoding="utf-8") as f:
            return json.load(f)
    return []


def _guardar_json(datos: list) -> None:
    """Guarda el JSON de datos extraídos."""
    os.makedirs(os.path.dirname(RUTA_JSON), exist_ok=True)
    with open(RUTA_JSON, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)


def _fuentes_en_json(datos: list) -> set:
    """Devuelve el conjunto de fuentes ya procesadas en el JSON."""
    return {entrada["fuente"] for entrada in datos}


def _guardar_ficha(ficha: dict) -> None:
    """Acumula la ficha de triage en un JSON para auditoría y transparencia."""
    fichas = []
    if os.path.exists(RUTA_FICHAS):
        with open(RUTA_FICHAS, "r", encoding="utf-8") as f:
            fichas = json.load(f)

    fichas = [f for f in fichas if f.get("fuente") != ficha.get("fuente")]
    fichas.append(ficha)

    with open(RUTA_FICHAS, "w", encoding="utf-8") as f:
        json.dump(fichas, f, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------------
# Procesamiento de un PDF individual
# ---------------------------------------------------------------------------

def procesar_pdf(ruta_pdf: str, datos_json: list, fuentes_procesadas: set,
                 usar_triage: bool = True) -> None:
    """
    Procesa un PDF completo a través del pipeline.

    Flujo:
    0. Triage: clasificar el documento con el agente
    1. Extraer texto y tablas
    2. Generar chunks
    3. Normalizar chunks de texto
    4. Narrativizar chunks de tabla
    5. Enriquecer metadatos por chunk
    6. Vectorizar y subir a ChromaDB
    """
    print(f"\nProcesando: {ruta_pdf}")

    # --- Paso 0: Triage ---
    receta = None
    if usar_triage:
        print(f"   Analizando documento con agente de triage...")
        receta = analizar_documento(ruta_pdf)
        print(f"   → CCAA: {receta['comunidad_autonoma']}")
        print(f"   → Tipo: {receta['tipo_documento']}")
        print(f"   → Año: {receta['anio_fiscal']}")
        print(f"   → Confianza: {receta['confianza_clasificacion']}")
        _guardar_ficha(receta)

    # --- Paso 1: Extracción ---
    if ruta_pdf in fuentes_procesadas:
        print(f"   Ya está en datos_extraidos.json — reutilizando extracción")
        paginas = [e for e in datos_json if e["fuente"] == ruta_pdf]
    else:
        print(f"   Extrayendo texto y tablas...")
        paginas = extraer(ruta_pdf)
        datos_json.extend(paginas)
        _guardar_json(datos_json)
        fuentes_procesadas.add(ruta_pdf)
        print(f"   {len(paginas)} páginas extraídas")

    # --- Paso 2: Chunking ---
    print(f"   Generando chunks...")
    chunks = chunkear(paginas)
    print(f"   {len(chunks)} chunks generados")

    # --- Paso 3: Normalización (solo texto) ---
    patrones = receta.get("patrones_cabecera", []) if receta else []
    for chunk in chunks:
        if chunk["tipo"] == "texto":
            chunk["texto"] = normalizar_texto(chunk["texto"], patrones_cabecera=patrones)

    # --- Paso 4: Narrativización (solo tablas) ---
    print(f"   Narrativizando tablas...")
    chunks_procesados = narrativizar_chunks(chunks)
    print(f"   {len(chunks_procesados)} chunks post-narrativización")

    # --- Paso 5: Enriquecimiento de metadatos por chunk ---
    total_paginas = 0
    if receta and "estructura" in receta:
        total_paginas = receta["estructura"].get("total_paginas", 0)
    elif paginas:
        total_paginas = len(paginas)

    print(f"   Enriqueciendo metadatos por chunk...")
    chunks_enriquecidos = enriquecer_chunks(
        chunks_procesados,
        total_paginas=total_paginas,
        transformaciones_previas=["extraido"]
    )

    # Resumen de enriquecimiento
    capitulos = {}
    con_cifras = 0
    for c in chunks_enriquecidos:
        cap = c.get("capitulo_presupuestario", "General")
        capitulos[cap] = capitulos.get(cap, 0) + 1
        if c.get("contiene_cifras"):
            con_cifras += 1

    print(f"   → {con_cifras}/{len(chunks_enriquecidos)} chunks con cifras")
    top_capitulos = sorted(capitulos.items(), key=lambda x: -x[1])[:3]
    print(f"   → Capítulos principales: {', '.join(f'{c} ({n})' for c, n in top_capitulos)}")

    # --- Paso 6: Vectorización ---
    print(f"   Vectorizando y subiendo a ChromaDB...")
    vectorizar(chunks_enriquecidos, ruta_pdf, metadatos_documento=receta)

    print(f"   ✓ Listo")


# ---------------------------------------------------------------------------
# Punto de entrada principal
# ---------------------------------------------------------------------------

def main():
    usar_triage = "--no-triage" not in sys.argv
    dry_run     = "--dry-run" in sys.argv

    print(f"\n{llm_info()}\n")

    # ── Modo repair: corregir CCAA inválidas sin re-embeber ────────────────
    if "--repair" in sys.argv:
        from src.embedder import _get_coleccion
        coleccion = _get_coleccion()
        modo = "[DRY-RUN] " if dry_run else ""
        print(f"{modo}Reparando metadatos inválidos en ChromaDB...")
        resultado = reparar_metadatos_invalidos(
            coleccion, ruta_fichas=RUTA_FICHAS, dry_run=dry_run
        )
        total = sum(resultado["chromadb"].values())
        print(f"\n  Chunks corregidos: {total}")
        print(f"  Fichas corregidas: {resultado['fichas']}")
        if not dry_run and (total or resultado["fichas"]):
            print("\n✅ Reparación completada. Reinicia el servidor.")
        return

    if "--rebuild" in sys.argv:
        if os.path.exists("data/vectordb"):
            shutil.rmtree("data/vectordb")
            print("   data/vectordb/ eliminado")
        if os.path.exists(RUTA_JSON):
            os.remove(RUTA_JSON)
            print(f"   {RUTA_JSON} eliminado")
        if os.path.exists(RUTA_FICHAS):
            os.remove(RUTA_FICHAS)
            print(f"   {RUTA_FICHAS} eliminado")

    raw_dir = "data/raw"
    if not os.path.exists(raw_dir):
        print(f"No existe el directorio {raw_dir}/")
        return

    pdfs = [f for f in os.listdir(raw_dir) if f.endswith(".pdf")]
    if not pdfs:
        print(f"No hay PDFs en {raw_dir}/")
        return

    datos_json = _cargar_json()
    fuentes_procesadas = _fuentes_en_json(datos_json)

    print(f"PDFs en datos_extraidos.json: {len(fuentes_procesadas)}")
    print(f"PDFs encontrados en data/raw: {len(pdfs)}")
    print(f"Agente de triage: {'ACTIVADO' if usar_triage else 'DESACTIVADO (modo legacy)'}")

    for pdf in sorted(pdfs):
        ruta = os.path.join(raw_dir, pdf)
        procesar_pdf(ruta, datos_json, fuentes_procesadas, usar_triage=usar_triage)

    # Resumen final
    total_vectores = contar_vectores()
    print(f"\n{'='*60}")
    print(f"Pipeline completado.")
    print(f"  Páginas en datos_extraidos.json: {len(datos_json)}")
    print(f"  Vectores en ChromaDB: {total_vectores}")

    if os.path.exists(RUTA_FICHAS):
        with open(RUTA_FICHAS, "r", encoding="utf-8") as f:
            fichas = json.load(f)
        print(f"  Documentos clasificados: {len(fichas)}")
        for ficha in fichas:
            conf = ficha.get('confianza_clasificacion', 0)
            est = ficha.get('estructura', {})
            icono = "✓" if conf >= 0.8 else "⚠" if conf >= 0.5 else "✗"
            print(f"    {icono} {ficha.get('comunidad_autonoma', '?')} "
                  f"| {ficha.get('tipo_documento', '?')} "
                  f"| {est.get('total_paginas', '?')} págs "
                  f"| {est.get('total_tablas', '?')} tablas "
                  f"| confianza {conf}")

    print(f"{'='*60}")


if __name__ == "__main__":
    main()
