"""
normalizador.py — Limpieza de texto plano extraído de PDFs.

Transformaciones aplicadas (en orden):
1. Reunir palabras partidas por guión de fin de línea
2. Colapsar espacios múltiples
3. Eliminar puntos suspensivos de relleno
4. Eliminar líneas que son solo un número de página
5. Eliminar cabeceras repetitivas del documento (patrón fijo + dinámicos)
6. Reunir líneas que no terminan en puntuación (párrafos rotos por el PDF)
7. Strip final

Entrada: texto crudo de un chunk
Salida: texto limpio
"""

import re


# Patrón original hardcodeado — se mantiene como fallback
_PATRON_CABECERA_MADRID = r'PROYECTO PRESUPUESTOS GENERALES 2026\s*\d*'


def normalizar_texto(texto: str, patrones_cabecera: list[str] = None) -> str:
    """
    Limpia texto extraído de un PDF de presupuestos.

    Args:
        texto: texto crudo del chunk
        patrones_cabecera: lista de regex adicionales para eliminar cabeceras
                          repetitivas específicas de este documento.
                          El patrón de Madrid se aplica siempre como fallback.

    Returns:
        Texto limpio
    """
    # 1. Reunir palabras partidas por guión de fin de línea
    texto = re.sub(r'(\w+)-\n(\w+)', r'\1\2', texto)

    # 2. Colapsar espacios múltiples en uno solo
    texto = re.sub(r' {2,}', ' ', texto)

    # 3. Eliminar puntos suspensivos de relleno
    texto = re.sub(r'\.{3,}', ' ', texto)

    # 4 y 5. Procesar línea a línea
    lineas = texto.split('\n')
    lineas_limpias = []

    # Compilar patrones dinámicos una sola vez para rendimiento
    patrones_compilados = []
    if patrones_cabecera:
        for patron in patrones_cabecera:
            try:
                patrones_compilados.append(re.compile(patron))
            except re.error:
                # Si un patrón del agente es inválido, lo ignoramos
                pass

    for linea in lineas:
        # Eliminar líneas que son solo número de página
        if re.match(r'^\s*\d+\s*$', linea):
            continue

        # Patrón fijo de Madrid (fallback, siempre activo)
        if re.search(_PATRON_CABECERA_MADRID, linea):
            continue

        # Patrones dinámicos del agente (si los hay)
        if patrones_compilados:
            if any(p.search(linea) for p in patrones_compilados):
                continue

        lineas_limpias.append(linea)

    # 6. Reunir líneas que no terminan en puntuación
    resultado = []
    i = 0
    while i < len(lineas_limpias):
        linea = lineas_limpias[i]
        while (i + 1 < len(lineas_limpias)
               and linea.strip()
               and not re.search(r'[.,:;]$', linea.rstrip())):
            i += 1
            linea = linea.rstrip() + ' ' + lineas_limpias[i].lstrip()
        resultado.append(linea)
        i += 1

    # 7. Strip final
    return '\n'.join(resultado).strip()


# ---------------------------------------------------------------------------
# Test en aislamiento: python -m src.normalizador
# ---------------------------------------------------------------------------
if __name__ == "__main__":
    texto_prueba = """PROYECTO PRESUPUESTOS GENERALES 2026
    
    12
    
    La dotación presupues-
    taria para el ejercicio 2026 asciende a
    un total de 25.384 millones de euros.......... distribuidos
    entre las diferentes   consejerías.
    
    PRESUPUESTO DE LA COMUNIDAD AUTÓNOMA DE ANDALUCÍA
    
    El gasto sanitario representa el 34% del total."""

    # Test sin patrones dinámicos (solo limpia cabecera de Madrid)
    resultado_base = normalizar_texto(texto_prueba)
    print("--- Sin patrones dinámicos ---")
    print(resultado_base)
    print()

    # Test con patrón dinámico (también limpia cabecera de Andalucía)
    resultado_con_patron = normalizar_texto(
        texto_prueba,
        patrones_cabecera=[r"PRESUPUESTO DE LA COMUNIDAD AUTÓNOMA DE ANDALUCÍA"]
    )
    print("--- Con patrón dinámico ---")
    print(resultado_con_patron)
