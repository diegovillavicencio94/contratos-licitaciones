"""
chunker.py — Partición de páginas extraídas en chunks indexables.

Dos estrategias según el tipo de contenido:
- Texto: ventana deslizante de TAMANO palabras con SOLAPE de solapamiento
- Tablas: un chunk por tabla, formato "Cabecera: Valor | Cabecera: Valor"

Entrada: lista de páginas (salida de extractor.extraer)
Salida: lista de chunks con texto, página, fuente y tipo
"""


# Valores por defecto — pueden ser sobreescritos por la receta del agente en Fase 2
TAMANO_DEFAULT = 300
SOLAPE_DEFAULT = 50


def chunkear(paginas: list[dict], chunk_size: int = None, chunk_overlap: int = None) -> list[dict]:
    """
    Divide las páginas extraídas en chunks para indexar.
    Usa chunking semántico por párrafos: primero separa por doble salto de línea,
    luego agrupa párrafos pequeños hasta alcanzar el límite de palabras.
    Si un párrafo excede el límite, aplica ventana deslizante.
    """
    tamano = chunk_size or TAMANO_DEFAULT
    solape = chunk_overlap or SOLAPE_DEFAULT
    chunks = []

    for pagina in paginas:
        numero = pagina["pagina"]
        fuente = pagina["fuente"]
        texto_pagina = pagina["texto"]

        # --- Chunks de texto: por párrafos semánticos ---
        if texto_pagina:
            parrafos = [p.strip() for p in texto_pagina.split("\n\n") if p.strip()]
            # Si no hay doble salto de línea, intentar con salto simple
            if len(parrafos) <= 1:
                parrafos = [p.strip() for p in texto_pagina.split("\n") if p.strip()]

            buffer = ""
            for parrafo in parrafos:
                palabras_parrafo = len(parrafo.split())

                # Si el párrafo solo es demasiado grande, cortarlo con ventana
                if palabras_parrafo > tamano:
                    # Guardar lo acumulado en el buffer antes
                    if buffer.strip():
                        chunks.append({
                            "texto": buffer.strip(),
                            "pagina": numero,
                            "fuente": fuente,
                            "tipo": "texto"
                        })
                        buffer = ""
                    # Ventana deslizante sobre el párrafo largo
                    palabras = parrafo.split()
                    inicio = 0
                    while inicio < len(palabras):
                        fin = inicio + tamano
                        chunks.append({
                            "texto": " ".join(palabras[inicio:fin]),
                            "pagina": numero,
                            "fuente": fuente,
                            "tipo": "texto"
                        })
                        inicio += tamano - solape
                    continue

                # Si añadir este párrafo excede el límite, cerrar el buffer
                palabras_buffer = len(buffer.split()) if buffer else 0
                if palabras_buffer + palabras_parrafo > tamano and buffer.strip():
                    chunks.append({
                        "texto": buffer.strip(),
                        "pagina": numero,
                        "fuente": fuente,
                        "tipo": "texto"
                    })
                    buffer = ""

                buffer += ("\n" if buffer else "") + parrafo

            # Lo que quede en el buffer
            if buffer.strip():
                chunks.append({
                    "texto": buffer.strip(),
                    "pagina": numero,
                    "fuente": fuente,
                    "tipo": "texto"
                })

        # --- Chunks de tabla: un chunk por tabla ---
        for tabla in pagina["tablas"]:
            chunk_tabla = _tabla_a_chunk(tabla, numero, fuente, texto_pagina)
            if chunk_tabla:
                chunks.append(chunk_tabla)

    return chunks


def _tabla_a_chunk(tabla: list, pagina: int, fuente: str, texto_pagina: str) -> dict | None:
    """
    Convierte una tabla (lista de filas) en un chunk de texto plano.
    Formato: "Cabecera1: Valor1 | Cabecera2: Valor2" por cada fila.
    Incluye el texto de la página como contexto para el narrativizador.
    """
    if not tabla or not tabla[0]:
        return None

    cabeceras = tabla[0]
    lineas = []

    for fila in tabla[1:]:
        if not any(fila):
            continue
        partes = []
        for i, celda in enumerate(fila):
            if celda and i < len(cabeceras) and cabeceras[i]:
                cab = str(cabeceras[i]).replace("\n", " ").strip()
                val = str(celda).replace("\n", " ").strip()
                partes.append(f"{cab}: {val}")
        if partes:
            lineas.append(" | ".join(partes))

    if not lineas:
        return None

    return {
        "texto": "\n".join(lineas),
        "pagina": pagina,
        "fuente": fuente,
        "tipo": "tabla",
        "texto_pagina": texto_pagina
    }


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.chunker
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    import json
    import os

    ruta_json = "data/processed/datos_extraidos.json"
    if not os.path.exists(ruta_json):
        print(f"No existe {ruta_json}. Ejecuta primero: python -m src.extractor")
        exit(1)

    with open(ruta_json, "r", encoding="utf-8") as f:
        paginas = json.load(f)

    chunks = chunkear(paginas)

    textos = [c for c in chunks if c["tipo"] == "texto"]
    tablas = [c for c in chunks if c["tipo"] == "tabla"]

    print(f"Chunks de texto: {len(textos)}")
    print(f"Chunks de tabla: {len(tablas)}")
    print(f"Total chunks: {len(chunks)}")

    if textos:
        print(f"\n--- Ejemplo chunk de texto (página {textos[0]['pagina']}) ---")
        print(textos[0]["texto"][:300])

    if tablas:
        print(f"\n--- Ejemplo chunk de tabla (página {tablas[0]['pagina']}) ---")
        print(tablas[0]["texto"][:300])
