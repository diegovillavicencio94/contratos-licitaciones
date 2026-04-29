"""
extractor.py — Extracción de texto y tablas desde PDFs con pdfplumber.

Entrada: ruta a un archivo PDF
Salida: lista de diccionarios, uno por página, con texto plano y tablas estructuradas.

Filtros aplicados a las tablas:
- Se descartan filas donde todas las celdas están vacías
- Se descartan tablas con menos de 2 filas válidas (no hay datos reales)
- Se descartan tablas con más de MAX_COLUMNAS columnas (artefactos de pdfplumber)
"""

import pdfplumber


# Límite para filtrar tablas falsas que pdfplumber detecta por error
MAX_COLUMNAS = 15


def extraer(ruta_pdf: str) -> list[dict]:
    """
    Extrae texto y tablas de cada página de un PDF.

    Args:
        ruta_pdf: ruta al archivo PDF (ej: "data/raw/andalucia.pdf")

    Returns:
        Lista de diccionarios con estructura:
        {
            "pagina": int,
            "fuente": str,
            "texto": str,
            "tablas": list[list[list[str]]],
            "tipo": "texto" | "imagen_sin_texto"
        }
    """
    paginas = []

    with pdfplumber.open(ruta_pdf) as pdf:
        for numero, pagina in enumerate(pdf.pages):
            texto = pagina.extract_text()
            tablas_raw = pagina.extract_tables()

            # Filtrar tablas basura: filas vacías, tablas muy pequeñas o muy anchas
            tablas_limpias = []
            for tabla in (tablas_raw or []):
                filas_validas = [
                    fila for fila in tabla
                    if any(c for c in fila if c and str(c).strip())
                ]
                if len(filas_validas) < 2:
                    continue
                if len(filas_validas[0]) > MAX_COLUMNAS:
                    continue
                tablas_limpias.append(filas_validas)

            paginas.append({
                "pagina": numero + 1,
                "fuente": ruta_pdf,
                "texto": texto if texto else "",
                "tablas": tablas_limpias,
                "tipo": "texto" if texto else "imagen_sin_texto"
            })

    return paginas


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.extractor
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import sys
    import os

    if len(sys.argv) < 2:
        # Buscar el primer PDF en data/raw/ como fallback
        raw_dir = "data/raw"
        pdfs = [f for f in os.listdir(raw_dir) if f.endswith(".pdf")] if os.path.exists(raw_dir) else []
        if not pdfs:
            print("Uso: python -m src.extractor <ruta_pdf>")
            sys.exit(1)
        ruta = os.path.join(raw_dir, pdfs[0])
    else:
        ruta = sys.argv[1]

    print(f"Extrayendo: {ruta}")
    resultado = extraer(ruta)

    total_texto = sum(1 for p in resultado if p["tipo"] == "texto")
    total_sin_texto = sum(1 for p in resultado if p["tipo"] == "imagen_sin_texto")
    total_tablas = sum(len(p["tablas"]) for p in resultado)

    print(f"Páginas totales: {len(resultado)}")
    print(f"  Con texto: {total_texto}")
    print(f"  Sin texto (imagen/escaneada): {total_sin_texto}")
    print(f"  Tablas encontradas: {total_tablas}")

    # Mostrar detalle de las primeras 3 páginas
    for p in resultado[:3]:
        print(f"\n--- Página {p['pagina']} ({p['tipo']}) ---")
        print(f"  Texto: {len(p['texto'])} caracteres")
        print(f"  Tablas: {len(p['tablas'])}")
        if p["texto"]:
            print(f"  Preview: {p['texto'][:150]}...")
