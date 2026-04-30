# DEVLOG — Contratos y Licitaciones v2

> Registro técnico de todas las modificaciones al pipeline RAG.
> Cada fase documenta: cambios, decisiones, justificaciones, métricas de mejora y aprendizajes.

---

## Contexto inicial

El proyecto **Contratos y Licitaciones** es una plataforma RAG de transparencia presupuestaria ciudadana desarrollada en el marco del AI Challenge · Sprint 2 · Equipo 1 (ISDI Master IA 2026). Permite a ciudadanos consultar documentos presupuestarios de comunidades autónomas españolas en lenguaje natural.

### Estado previo a las modificaciones

El pipeline estaba funcional pero con problemas estructurales:

- **`pipeline.py` monolítico** (~200 líneas): contenía toda la lógica de extracción, chunking, narrativización y vectorización. Los módulos en `src/` eran legacy muerto (absorbidos por pipeline.py pero nunca eliminados).
- **Normalización hardcodeada**: `src/normalizador.py` solo limpiaba cabeceras del PDF de Madrid (`PROYECTO PRESUPUESTOS GENERALES 2026`). Los PDFs de Andalucía y Castilla y León pasaban con cabeceras sucias.
- **Sin metadatos semánticos**: los chunks en ChromaDB solo llevaban `pagina`, `fuente` y `tipo`. No había forma de filtrar por CCAA, año fiscal o tipo de documento.
- **Chunking uniforme**: todo documento recibía el mismo tratamiento (500 palabras, 50 solapamiento) sin considerar su composición.
- **Sin trazabilidad**: imposible saber qué transformaciones sufrió un chunk entre el PDF original y ChromaDB.

### Stack tecnológico (sin cambios)

| Componente | Herramienta |
|---|---|
| LLM chat | GPT-4o-mini (temperature=0.3) |
| LLM narrativización | GPT-4o (temperature=0.1) |
| Embeddings | OpenAI text-embedding-3-small (1536 dims) |
| Vector DB | ChromaDB local (SQLite) |
| Extracción PDF | pdfplumber |
| Backend | FastAPI + Uvicorn |
| Frontend | React 19 + Vite 8 + Tailwind 4 |

---

## Fase 1 — Reestructura modular del pipeline

**Fecha:** 2026-04-29
**Objetivo:** Desmontar el monolito `pipeline.py` en módulos independientes, testeables y reutilizables.

### Diagnóstico del problema

`pipeline.py` contenía 6 funciones de procesamiento (`extraer`, `chunkear`, `narrativizar_tabla`, `narrativizar_chunks`, `vectorizar`, `main`) más 3 de gestión de JSON. Los archivos de `src/` existían con nombres correctos (`extractor.py`, `chunker.py`, `narrativizador.py`, `embedder.py`) pero eran versiones legacy cuyos contenidos habían sido absorbidos y mejorados dentro de `pipeline.py`. El resultado: código duplicado inactivo en `src/` y un orquestador que hacía demasiado.

### Decisión arquitectónica

**Opción evaluada: reescribir desde cero con nueva estructura de carpetas.**
Descartada. Los nombres de archivo en `src/` ya eran correctos y el equipo los conoce. Cambiar estructura añade fricción sin beneficio.

**Opción elegida: resucitar los módulos de `src/` con la lógica evolucionada de `pipeline.py`.**
Cada módulo recibe la versión más reciente de su función (la de `pipeline.py`, no la legacy) y se convierte en importable. `pipeline.py` pasa a ser un orquestador delgado que solo coordina.

**Justificación:**
- Cero riesgo funcional: la lógica es exactamente la misma, solo cambia dónde vive.
- Cada módulo se puede testear en aislamiento (`python -m src.extractor`).
- Prepara la base para inyectar el agente de triage sin inflar el orquestador.
- El equipo puede trabajar en módulos individuales sin tocar el flujo general.

### Modificaciones realizadas

#### `src/__init__.py` — CREADO
```
Contenido: comentario con instrucciones de test por módulo.
Motivo: sin este archivo, Python no reconoce src/ como paquete y los
imports desde pipeline.py fallan en algunos entornos.
```

#### `src/extractor.py` — REESCRITO
```
Antes (legacy): script que corría al importarlo, con lista de PDFs hardcodeada,
sin filtrado de tablas.

Después: módulo importable con función extraer(ruta_pdf) → list[dict].
Incluye filtrado de tablas basura del pipeline.py evolucionado:
- Descarta filas donde todas las celdas están vacías
- Descarta tablas con < 2 filas válidas
- Descarta tablas con > 15 columnas (artefactos de pdfplumber)
Bloque if __name__ incluido para test aislado.
```

**Cambio clave respecto al legacy:**
```python
# Legacy: sin filtrado, todas las tablas pasaban
tablas = pagina.extract_tables()
contenido["tablas"] = tablas if tablas else []

# Nuevo: filtrado de tablas basura
tablas_limpias = []
for tabla in (tablas_raw or []):
    filas_validas = [fila for fila in tabla
                     if any(c for c in fila if c and str(c).strip())]
    if len(filas_validas) < 2:
        continue
    if len(filas_validas[0]) > MAX_COLUMNAS:
        continue
    tablas_limpias.append(filas_validas)
```

#### `src/chunker.py` — REESCRITO
```
Antes (legacy): script con funciones texto_a_chunks() y tabla_a_chunk(),
ejecutaba procesar_todo() al importar.

Después: módulo importable con función chunkear(paginas) → list[dict].
Lógica idéntica al pipeline.py evolucionado.
Acepta parámetros opcionales chunk_size y chunk_overlap (preparación
para parametrización futura, con defaults de 500/50).
```

**Cambio clave — preparación para Fase 2:**
```python
# Los defaults se pueden sobreescribir por la receta del agente
def chunkear(paginas, chunk_size=None, chunk_overlap=None):
    tamano = chunk_size or TAMANO_DEFAULT   # 500
    solape = chunk_overlap or SOLAPE_DEFAULT  # 50
```

#### `src/normalizador.py` — MODIFICADO
```
Antes: función normalizar_texto(texto) con patrón hardcodeado solo para Madrid.

Después: función normalizar_texto(texto, patrones_cabecera=None).
El patrón de Madrid se mantiene como fallback (siempre activo).
Los patrones dinámicos del agente se suman sin reemplazar.
Los patrones se compilan una sola vez por llamada (rendimiento).
Si un patrón del agente tiene regex inválido, se ignora sin romper.
```

**Cambio clave:**
```python
# Antes: solo un patrón, hardcodeado
if re.search(r'PROYECTO PRESUPUESTOS GENERALES 2026\s*\d*', linea):
    continue

# Después: patrón original + dinámicos del agente
if re.search(_PATRON_CABECERA_MADRID, linea):
    continue
if patrones_compilados:
    if any(p.search(linea) for p in patrones_compilados):
        continue
```

#### `src/narrativizador.py` — REESCRITO
```
Antes (legacy): narrativizar_tabla() sin contexto de página,
procesar_chunks() leía de archivo JSON fijo.

Después: narrativizar_tabla() recibe texto_pagina como contexto.
El prompt incluye el texto de la página para que GPT-4o identifique
CCAA, año, unidades monetarias y tema al narrativizar.
narrativizar_chunks() recibe lista en memoria, no lee de archivo.
Cliente OpenAI inicializado bajo demanda (_get_client).
```

**Cambio clave — contexto de página en el prompt:**
```python
# Antes: solo los datos de la tabla
prompt = f"""... Datos de la tabla: {texto_tabla} ..."""

# Después: tabla + contexto de la página
prompt = f"""...
TEXTO COMPLETO DE LA PÁGINA (úsalo para identificar la comunidad
autónoma, el año, las unidades monetarias y el tema):
{texto_pagina[:800]}

DATOS DE LA TABLA: {texto_tabla} ..."""
```

#### `src/embedder.py` — REESCRITO
```
Antes (legacy): generar_embedding() + procesar_embeddings() que leía
de chunks_narrativizados.json, sin detección de duplicados.

Después: vectorizar(chunks, fuente, metadatos_documento=None).
Detección de duplicados por fuente (del pipeline.py evolucionado).
Acepta metadatos_documento del agente de triage (Fase 2).
Los metadatos anidados se aplanan para compatibilidad con ChromaDB.
Función auxiliar contar_vectores() para el resumen del pipeline.
```

#### `pipeline.py` — SIMPLIFICADO
```
Antes: ~200 líneas monolíticas con toda la lógica de procesamiento.

Después: ~100 líneas de orquestación pura.
Solo imports, gestión de JSON intermedio, y la función procesar_pdf()
que llama a los módulos de src/ en secuencia.
Añadido flag --rebuild para reconstruir desde cero.
```

**Cambio clave — de monolito a orquestador:**
```python
# Antes: todo dentro de pipeline.py
def extraer(ruta_pdf): ...      # 30 líneas
def chunkear(paginas): ...      # 40 líneas
def narrativizar_tabla(): ...   # 25 líneas
def narrativizar_chunks(): ...  # 30 líneas
def vectorizar(): ...           # 25 líneas

# Después: imports + coordinación
from src.extractor import extraer
from src.chunker import chunkear
from src.normalizador import normalizar_texto
from src.narrativizador import narrativizar_chunks
from src.embedder import vectorizar, contar_vectores
```

### Métricas de mejora

| Métrica | Antes | Después |
|---|---|---|
| Líneas en pipeline.py | ~200 | ~100 |
| Módulos testeables aisladamente | 1 (normalizador) | 5 (todos) |
| Módulos legacy muertos en src/ | 4 | 0 |
| Duplicación de lógica | Sí (src/ vs pipeline.py) | No |
| Riesgo de regresión al modificar | Alto (todo acoplado) | Bajo (módulos independientes) |
| Funcionalidad del pipeline | Idéntica | Idéntica |

### Aprendizajes

1. **Los monolitos crecen cuando hay presión de tiempo.** El pipeline.py original absorbió los módulos durante iteraciones rápidas. Es un patrón natural pero hay que revertirlo cuando se estabiliza.

2. **Los nombres de archivo ya eran correctos.** No fue necesario inventar nueva estructura — los módulos legacy tenían los nombres justos. La reestructura fue mover lógica evolucionada a contenedores que ya existían.

3. **La parametrización preventiva tiene que ser barata.** Añadir `patrones_cabecera=None` al normalizador o `metadatos_documento=None` al embedder cuesta una línea y no cambia el comportamiento default. Parametrizar chunk_size o crear clases abstractas habría sido sobreingeniería.

4. **El `__init__.py` importa.** Python 3.11 puede funcionar sin él en algunos contextos (namespace packages), pero falla silenciosamente en otros. Una línea de prevención que ahorra horas de debug.

---

## Fase 2 — Agente de triage documental

**Fecha:** 2026-04-29
**Objetivo:** Crear un agente que clasifique automáticamente cada PDF antes de procesarlo, generando metadatos que mejoren la calidad del pipeline y del retrieval.

### Diagnóstico del problema

El pipeline trataba todos los PDFs de forma idéntica: misma normalización, mismo chunking, mismos metadatos. Esto causaba tres problemas concretos:

1. **Normalización incompleta**: las cabeceras de Andalucía y Castilla y León no se limpiaban porque el normalizador solo conocía el patrón de Madrid.
2. **Retrieval impreciso**: sin metadatos de CCAA, una pregunta sobre Andalucía podía traer chunks de Madrid por similitud semántica.
3. **Opacidad documental**: el sistema no sabía (ni podía comunicar) qué documentos tenía, de qué tipo eran, ni qué limitaciones tenían (páginas escaneadas).

### Decisión arquitectónica

**Opción evaluada: clasificación manual por configuración.**
Un archivo YAML donde se mapea cada PDF a su CCAA, tipo, etc. Descartada porque no escala (cada PDF nuevo requiere edición manual) y no detecta patrones de cabecera ni páginas escaneadas.

**Opción evaluada: clasificación por nombre de archivo.**
Inferir CCAA del nombre (andalucia.pdf → Andalucía). Descartada porque es frágil (¿qué pasa con "presupuestos_generales_2026.pdf"?), no detecta tipo de documento, y no aporta patrones de limpieza.

**Opción elegida: agente de triage en dos pasos.**
Paso 1 (Python puro) escanea todo el documento sin LLM. Paso 2 (GPT-4o-mini) clasifica con las primeras páginas que tengan texto + el resumen estructural.

**Justificación:**
- El escaneo estructural es gratis y da información que ningún LLM puede dar (conteo exacto de tablas, detección de páginas escaneadas).
- El LLM solo lee 3 páginas (no 5, no 9) porque la portada e introducción son suficientes para clasificar.
- Si el LLM falla, los datos estructurales siguen disponibles. Si las primeras páginas son imagen, el escaneo encuentra la primera con texto. Doble capa de resiliencia.
- Coste: ~$0.001 por documento (una llamada a GPT-4o-mini con ~1500 tokens de entrada).

### Evolución del diseño durante la fase

**Diseño inicial:** Leer las primeras 5 páginas del PDF y enviarlas al LLM.

**Objeción (de Diego):** ¿No sería mejor leer páginas del principio, medio y final para tener visión completa?

**Análisis:** Mandar más páginas al LLM tiene rendimiento decreciente para clasificación. Las primeras páginas contienen el 99% de la información de identificación (CCAA, año, tipo). Las páginas del medio y final aportan información sobre composición (tablas vs texto), pero eso se obtiene mejor con un escaneo Python que recorre todo el documento sin coste.

**Diseño final (implementado):** Dos pasos separados, cada uno óptimo para lo suyo:
- Paso 1: escaneo Python de TODAS las páginas → radiografía estructural
- Paso 2: LLM con las primeras 3 páginas CON TEXTO (resiliente a portadas escaneadas) + resumen estructural

### Modificaciones realizadas

#### `src/agente_triage.py` — CREADO (Fase 2), luego REESCRITO (mejora de escaneo)

**Primera versión (descartada):**
```python
# Leía las primeras 5 páginas directamente
def _extraer_texto_muestra(ruta_pdf):
    with pdfplumber.open(ruta_pdf) as pdf:
        for i, pagina in enumerate(pdf.pages[:5]):  # fijo, sin resiliencia
            texto = pagina.extract_text()
            ...
```

**Versión final (implementada):**

Función `escanear_estructura(ruta_pdf) → dict`:
```python
# Recorre TODAS las páginas con Python puro
# Genera: total_paginas, paginas_con_texto, paginas_sin_texto,
#         paginas_sin_texto_nums, total_tablas, paginas_con_tablas,
#         ratio_tablas, complejidad_estimada, primeras_paginas_con_texto
```

Mejoras sobre la primera versión:
- Recorre todo el documento (no solo las primeras 5 páginas)
- Detecta páginas sin texto (escaneadas/imagen) con sus números
- Calcula ratio de tablas y composición (narrativo/tabular/mixto)
- Guarda las primeras páginas CON TEXTO (resiliente a portadas escaneadas)
- Coste: cero (Python puro)

Función `_clasificar_con_llm(texto_muestra, estructura, ruta_pdf) → dict`:
```python
# El LLM recibe:
# 1. Resumen estructural (una frase con conteos)
# 2. Texto de las primeras 3 páginas con texto
# Devuelve: comunidad_autonoma, anio_fiscal, tipo_documento,
#           confianza_clasificacion, patrones_cabecera
```

Función `analizar_documento(ruta_pdf) → dict`:
```python
# Orquesta los dos pasos:
# 1. estructura = escanear_estructura(ruta_pdf)
# 2. ficha = _clasificar_con_llm(texto, estructura, ruta)
# 3. Combina ficha + estructura en un solo dict
# Si falla: devuelve receta por defecto con datos estructurales
```

Función `_receta_por_defecto(ruta_pdf, estructura) → dict`:
```python
# Fallback seguro: valores genéricos + datos estructurales si existen.
# El pipeline funciona con estos valores exactamente igual que antes
# de la Fase 2 (sin filtros, sin patrones dinámicos).
```

**Resiliencia implementada:**
```
Si el PDF no tiene texto en ninguna página → receta por defecto con estructura
Si las primeras páginas son imagen → busca la primera con texto automáticamente
Si el LLM devuelve JSON inválido → receta por defecto con estructura
Si el LLM no devuelve campos requeridos → receta por defecto con estructura
Si la API de OpenAI falla → receta por defecto con estructura
Si se pasa --no-triage → receta = None, pipeline funciona como antes
```

#### `src/embedder.py` — ACTUALIZADO

Añadida función `_extraer_metadatos_planos(receta) → dict`:
```python
# ChromaDB no acepta dicts anidados como metadatos.
# La receta del agente tiene estructura:
# { "comunidad_autonoma": "...", "estructura": { "complejidad_estimada": "..." } }
#
# Esta función aplana los campos relevantes:
# { "ccaa": "...", "complejidad_estimada": "...", "total_paginas": 50, ... }
```

Metadatos ahora almacenados por chunk en ChromaDB:
```python
{
    # Base (ya existían)
    "pagina": 12,
    "fuente": "data/raw/andalucia.pdf",
    "tipo": "tabla_narrativizada",
    # Del agente - clasificación (nuevos)
    "ccaa": "Comunidad Autónoma de Andalucía",
    "anio_fiscal": 2026,
    "tipo_documento": "presupuesto_narrativo",
    "confianza_clasificacion": 0.95,
    # Del agente - estructura (nuevos)
    "complejidad_estimada": "mixto",
    "total_paginas": 50,
    "total_tablas": 28
}
```

#### `pipeline.py` — ACTUALIZADO

Cambios:
1. Import de `analizar_documento` desde `src.agente_triage`
2. Paso 0 añadido en `procesar_pdf()`: llama al agente y pasa la receta a normalización y vectorización
3. Flag `--no-triage` para desactivar el agente
4. Persistencia de fichas de triage en `data/processed/fichas_triage.json`
5. Resumen final muestra documentos clasificados con confianza

**Integración del agente en el flujo:**
```python
def procesar_pdf(ruta_pdf, datos_json, fuentes_procesadas, usar_triage=True):
    # Paso 0: Triage (NUEVO)
    receta = None
    if usar_triage:
        receta = analizar_documento(ruta_pdf)
        _guardar_ficha(receta)

    # Paso 1: Extracción (sin cambios)
    paginas = extraer(ruta_pdf)

    # Paso 2: Chunking (sin cambios)
    chunks = chunkear(paginas)

    # Paso 3: Normalización (MEJORADA — patrones dinámicos)
    patrones = receta.get("patrones_cabecera", []) if receta else []
    for chunk in chunks:
        if chunk["tipo"] == "texto":
            chunk["texto"] = normalizar_texto(chunk["texto"], patrones_cabecera=patrones)

    # Paso 4: Narrativización (sin cambios)
    chunks_procesados = narrativizar_chunks(chunks)

    # Paso 5: Vectorización (MEJORADA — metadatos enriquecidos)
    vectorizar(chunks_procesados, ruta_pdf, metadatos_documento=receta)
```

**Fichas de triage (`data/processed/fichas_triage.json`):**
```python
# Se acumulan para auditoría. Si se reprocesa un PDF, su ficha se reemplaza.
# Estructura por ficha:
{
    "comunidad_autonoma": "Comunidad Autónoma de Andalucía",
    "anio_fiscal": 2026,
    "tipo_documento": "presupuesto_narrativo",
    "confianza_clasificacion": 0.95,
    "patrones_cabecera": ["PRESUPUESTO DE LA COMUNIDAD AUTÓNOMA DE ANDALUCÍA"],
    "fuente": "data/raw/andalucia.pdf",
    "estructura": {
        "total_paginas": 50,
        "paginas_con_texto": 47,
        "paginas_sin_texto": 3,
        "paginas_sin_texto_nums": [48, 49, 50],
        "total_tablas": 28,
        "paginas_con_tablas": 15,
        "ratio_tablas": 0.30,
        "complejidad_estimada": "mixto"
    }
}
```

### Métricas de mejora

| Métrica | Antes (Fase 1) | Después (Fase 2) |
|---|---|---|
| Metadatos por chunk en ChromaDB | 3 (pagina, fuente, tipo) | 8 (+ccaa, anio_fiscal, tipo_documento, confianza, complejidad, total_paginas, total_tablas) |
| Cabeceras limpiadas | Solo Madrid | Todas las CCAA (dinámico) |
| Detección de páginas escaneadas | No | Sí, con números de página |
| Información de composición documental | No | Sí (narrativo/tabular/mixto) |
| Filtrado por CCAA en retrieval | Imposible | Posible (metadato `ccaa` en ChromaDB) |
| Coste adicional por documento | $0 | ~$0.001 (1 llamada GPT-4o-mini) |
| Resiliencia ante fallos del LLM | N/A | Receta por defecto con datos estructurales |
| Resiliencia ante PDFs escaneados | Falla silenciosamente | Detecta y busca primera página con texto |
| Auditoría de clasificación | No | Sí (fichas_triage.json) |

### Aprendizajes

1. **Separar lo que es gratis de lo que cuesta.** El escaneo estructural con Python da más información que mandar 9 páginas al LLM, y cuesta $0. La tentación de "mandar más datos al LLM" es casi siempre inferior a "procesar más datos localmente y mandar un resumen al LLM".

2. **La resiliencia se diseña en capas.** No basta con un try/except genérico. Cada punto de fallo (PDF sin texto, primeras páginas escaneadas, LLM devuelve basura, API caída) necesita su propia estrategia de fallback. El resultado es que el pipeline nunca se detiene — solo degrada su calidad de metadatos.

3. **Los metadatos planos ganan.** ChromaDB no acepta dicts anidados. La tentación de almacenar la estructura completa como JSON serializado en un campo string existe, pero pierde la capacidad de filtrar por esos campos. Aplanar los metadatos relevantes es más trabajo de implementación pero permite queries como `where={"ccaa": "Andalucía"}`.

4. **El fallback `--no-triage` es imprescindible.** No solo para testing — sirve para que el equipo pueda correr el pipeline sin gastar API si están probando otras cosas. El agente es un upgrade graceful, nunca una dependencia obligatoria.

5. **La confianza de clasificación es honestidad, no debilidad.** Decir "clasificamos este documento con 95% de confianza" es más valioso para transparencia ciudadana que decir "es de Andalucía" sin matices. Si la confianza es baja, el ciudadano sabe que debe verificar.

---

## Fase 3 — Trazabilidad y metadatos enriquecidos por chunk

**Fecha:** 2026-04-29
**Objetivo:** Añadir metadatos a nivel de chunk que mejoren la precisión del retrieval y la transparencia del proceso.

### Diagnóstico del problema

Después de las Fases 1 y 2, cada chunk tiene metadatos de documento (CCAA, año fiscal, tipo) pero nada que describa el chunk en sí. El retriever busca por similitud semántica pura sin poder distinguir entre un chunk de introducción y uno de partida presupuestaria concreta, ni entre uno que tiene cifras y uno que es prosa genérica. Tampoco hay registro de qué transformaciones sufrió cada chunk, lo cual es opaco para auditoría.

### Decisión arquitectónica

**Opción evaluada: clasificación temática con LLM por chunk.**
Mandar cada chunk a GPT-4o-mini para clasificar su capítulo presupuestario. Descartada: coste prohibitivo (N llamadas por documento × M documentos) y la clasificación por keywords es suficiente para presupuestos, que usan vocabulario estandarizado.

**Opción evaluada: clasificación piggy-backing en la narrativización.**
Añadir al prompt de narrativización "devuelve también el capítulo presupuestario". Solo aplicaría a chunks de tabla, dejando los de texto sin clasificar.

**Opción elegida: módulo de enriquecimiento con heurísticas Python puras.**
Un módulo nuevo (`src/enriquecedor.py`) que recorre todos los chunks post-narrativización y añade metadatos usando regex y heurísticas posicionales. Coste: cero. Cobertura: 100% de los chunks.

**Justificación:**
- Los presupuestos españoles usan vocabulario estandarizado por capítulos. "Sanidad", "hospital", "sanitario" siempre indican el mismo capítulo.
- Las cifras presupuestarias tienen patrones claros (millones, miles de euros, porcentajes). Un regex es más fiable que un LLM para detectarlas.
- La posición en el documento es un proxy razonable del nivel de detalle.
- Al ser coste cero, no hay fricción para re-ejecutar el pipeline completo.

### Modificaciones realizadas

#### `src/enriquecedor.py` — CREADO

Cuatro funciones de enriquecimiento, todas heurísticas Python:

**`_detectar_capitulo(texto) → str`**: Diccionario de 14 capítulos presupuestarios (vs 10 en server.py). Puntuación por coincidencias múltiples: si un chunk menciona "hospital", "sanitario" y "urgencias", Sanidad gana con 3 puntos. Fallback: "General".

**`_contiene_cifras(texto) → bool`**: 8 patrones regex compilados (cifras con unidades monetarias, porcentajes, formato numérico español, cifras en contexto presupuestario). No basta un número suelto — exige contexto financiero.

**`_detectar_nivel_detalle(pagina, total_paginas) → str`**: Primer 10% = "introduccion", último 10% = "anexo", resto = "partida". Documentos cortos (<10 págs) usan primera/última página. Usa total_paginas del escaneo estructural (Fase 2).

**`enriquecer_chunks(chunks, total_paginas, transformaciones_previas) → chunks`**: Orquesta las tres anteriores y añade transformaciones como string comma-separated.

#### `src/embedder.py` — ACTUALIZADO

Añadida constante `_CAMPOS_ENRIQUECIMIENTO` con los 4 campos nuevos. `vectorizar()` lee estos campos directamente del chunk e los incluye en metadatos de ChromaDB.

#### `pipeline.py` — ACTUALIZADO

Paso 5 (enriquecimiento) añadido entre narrativización (paso 4) y vectorización (paso 6). Imprime resumen: chunks con cifras y capítulos principales. El resumen final muestra documentos con estructura completa.

### Esquema completo de metadatos por chunk en ChromaDB

```python
{
    # --- Base (Fase 1) ---
    "pagina": 12,
    "fuente": "data/raw/andalucia.pdf",
    "tipo": "tabla_narrativizada",

    # --- Agente de triage (Fase 2) ---
    "ccaa": "Comunidad Autónoma de Andalucía",
    "anio_fiscal": 2026,
    "tipo_documento": "presupuesto_narrativo",
    "confianza_clasificacion": 0.95,
    "complejidad_estimada": "mixto",
    "total_paginas": 50,
    "total_tablas": 28,

    # --- Enriquecedor (Fase 3) ---
    "capitulo_presupuestario": "Sanidad",
    "contiene_cifras": True,
    "nivel_detalle": "partida",
    "transformaciones": "extraido,narrativizado,enriquecido"
}
```

Total: 14 campos por chunk (vs 3 originales).

### Métricas de mejora

| Métrica | Antes (Fase 2) | Después (Fase 3) |
|---|---|---|
| Metadatos por chunk en ChromaDB | 8 | 14 |
| Filtrado por capítulo presupuestario | Imposible | Posible |
| Filtrado por chunks con cifras | Imposible | Posible |
| Filtrado por nivel de detalle | Imposible | Posible |
| Trazabilidad de transformaciones | No existía | Cada chunk registra qué módulos lo procesaron |
| Categorías temáticas reconocidas | 10 (solo en query time) | 14 (indexadas en ChromaDB) |
| Coste del enriquecimiento | N/A | $0 (Python puro) |

### Aprendizajes

1. **Las heurísticas por keywords funcionan en dominios con vocabulario estandarizado.** Los presupuestos públicos usan terminología oficial consistente. No hay ambigüedad semántica que justifique un LLM para esta tarea.

2. **La puntuación por coincidencias supera a la primera coincidencia.** Un chunk que menciona "hospital", "sanitario" y "urgencias" es más claramente de Sanidad que uno que solo menciona "hospital".

3. **`contiene_cifras` es sorprendentemente útil.** "¿Cuánto se gasta en X?" necesita chunks con números, no párrafos de introducción.

4. **Las fases se construyen una sobre otra.** `nivel_detalle` necesita `total_paginas` del escaneo estructural (Fase 2). Sin la Fase 2, este campo no podría existir.

---

## Fase 4 — Mejoras RAG y endpoint de cobertura

**Fecha:** 2026-04-29
**Objetivo:** Aprovechar los metadatos enriquecidos (Fases 2-3) para mejorar la precisión del retrieval y exponer un endpoint público de transparencia.

### Diagnóstico del problema

El retrieval en `server.py` buscaba por similitud semántica pura. Con los 14 metadatos por chunk ya en ChromaDB, el potencial de filtrado existía pero no se utilizaba. Una pregunta sobre "sanidad en Andalucía" podía traer chunks de Madrid sobre educación si la similitud semántica era alta.

### Decisión arquitectónica

**Opción evaluada: filtrado siempre activo.**
Siempre aplicar filtros por CCAA y capítulo detectados. Descartada porque preguntas comparativas ("compara el gasto de Madrid y Andalucía") necesitan chunks de múltiples CCAA.

**Opción elegida: filtrado inteligente con fallback.**
Detectar CCAA y capítulo en la pregunta. Si hay exactamente una CCAA, filtrar. Si hay varias (comparativa), no filtrar. Si el filtro devuelve menos de 2 resultados (demasiado restrictivo), retry automático sin filtro.

**Justificación:**
- El fallback garantiza que nunca devolvemos respuestas vacías por culpa del filtro.
- Las comparativas se detectan porque mencionan múltiples CCAA.
- Los filtros se loguean en SQLite para poder analizar su efectividad.

### Modificaciones realizadas

#### `api/server.py` — ACTUALIZADO

**Nuevas funciones de detección:**
- `detectar_ccaa(pregunta)`: diccionario de 25+ variantes coloquiales → nombre oficial. Busca variantes largas primero ("Comunidad de Madrid" antes de "Madrid"). Si detecta 2+ CCAA, devuelve None (comparativa).
- `detectar_capitulo(pregunta)`: mismos 14 capítulos del enriquecedor, con puntuación por coincidencias.
- `construir_filtro(pregunta)`: combina CCAA + capítulo + detección de "pide cifras" en un dict `$and` para ChromaDB. Devuelve None si no hay señales.

**Retrieval filtrado con fallback:**
```python
filtro = construir_filtro(req.pregunta)
resultados = coleccion.query(..., where=filtro)

# Si el filtro es demasiado restrictivo (< 2 resultados), retry sin filtro
if n_resultados < 2 and filtro is not None:
    resultados = coleccion.query(..., where=None)
    filtro_aplicado = None
```

**Chunks enriquecidos en respuesta:**
Cada chunk en la respuesta JSON ahora incluye: ccaa, capitulo, contiene_cifras, nivel_detalle, transformaciones. Esto permite al frontend mostrar la trazabilidad.

**Prompt mejorado:**
El contexto del LLM ahora incluye la CCAA en cada fragmento. El prompt pide citar CCAA y página.

**Logging de filtros:**
Nueva columna `filtros_aplicados` en SQLite. Se registra qué filtro se usó (o None si se cayó al fallback) para análisis posterior.

**Endpoint `/api/cobertura` — NUEVO:**
```
GET /api/cobertura
→ {
    resumen: { total_documentos, total_vectores, comunidades_cubiertas },
    documentos: [{ nombre, ccaa, tipo, paginas, tablas, chunks, limitaciones... }],
    distribucion: { por_ccaa, por_capitulo, por_tipo_chunk },
    limitaciones: ["3 páginas son imágenes escaneadas..."],
    no_indexados: ["castillalamancha.pdf"]
}
```
Lee de `fichas_triage.json` (Fase 2) y de ChromaDB. Expone públicamente qué sabe y qué no sabe el sistema.

**`/api/vectores` enriquecido:**
Cada punto ahora incluye ccaa, capitulo y tipo. La visualización 3D puede colorear por CCAA o por capítulo.

### Métricas de mejora

| Métrica | Antes (Fase 3) | Después (Fase 4) |
|---|---|---|
| Precisión retrieval para preguntas específicas | Similitud pura | Filtrado facetado + similitud |
| Preguntas "cuánto gasta X en Y" | Puede traer chunks irrelevantes | Filtra por CCAA + capítulo + cifras |
| Transparencia pública del sistema | No existía | Endpoint /api/cobertura |
| Trazabilidad en respuesta API | Solo página y fuente | +ccaa, capítulo, cifras, detalle, transformaciones |
| Logging de filtros | No existía | Filtros registrados en SQLite |
| Resiliencia ante filtros restrictivos | N/A | Fallback automático a búsqueda sin filtro |

### Aprendizajes

1. **Las comparativas son el caso borde más importante.** Si el usuario dice "compara Madrid y Andalucía", filtrar por una CCAA rompería la respuesta. Detectar 2+ CCAA y no filtrar es la solución correcta.

2. **El fallback de < 2 resultados es imprescindible.** Un filtro de CCAA + capítulo + cifras puede ser demasiado específico para documentos con pocos chunks. Mejor dar resultados imperfectos que ninguno.

3. **Los filtros aplicados deben loguearse.** Sin logging, no podemos saber si los filtros mejoran o empeoran las respuestas. Con el campo `filtros_aplicados` en SQLite, podemos comparar scores de similitud con y sin filtro.

---

## Fase 5 — Frontend: previsualización de documentos y transparencia

**Fecha:** 2026-04-29
**Objetivo:** Permitir al ciudadano verificar las fuentes haciendo clic en las citas para ver la página original del PDF, y mostrar metadatos enriquecidos en el panel técnico.

### Modificaciones realizadas

#### `api/server.py` — ENDPOINT `/api/pagina` AÑADIDO
Renderiza una página de un PDF como imagen PNG usando `pypdfium2` (ya en requirements.txt). La imagen se genera al vuelo a 150 DPI sin almacenar nada. Cache-Control de 1 hora para evitar re-renders innecesarios.

La respuesta de `/api/chat` ahora incluye `filename` en cada fuente para que el frontend pueda construir la URL de previsualización.

#### `frontend/src/components/ChatPanel.jsx` — CITAS CLICABLES + MODAL
Componente `PreviewModal` añadido: al hacer clic en un número de página en las citas de fuente, se abre un modal con la imagen de esa página del documento original. El modal muestra: nombre del documento, número de página, imagen renderizada, y un footer recordando que es el documento oficial.

#### `frontend/src/components/TechPanel.jsx` — METADATOS ENRIQUECIDOS
Cada chunk card ahora muestra etiquetas visuales de: CCAA (🏠), capítulo presupuestario (📋), si contiene cifras (📊), nivel de detalle (intro/anexo), y trazabilidad de transformaciones (🔗).

### Métricas de mejora

| Métrica | Antes | Después |
|---|---|---|
| Verificación de fuentes por el ciudadano | Imposible (solo texto de cita) | Clic → ve la página original del PDF |
| Metadatos visibles en panel técnico | Solo similitud + página | +CCAA, capítulo, cifras, detalle, transformaciones |
| Transparencia del proceso RAG | Parcial (timeline de pasos) | Completa (cada chunk muestra su trazabilidad) |

### Aprendizajes

1. **`pypdfium2` ya estaba en requirements.txt.** No fue necesario añadir dependencias. Renderizar una página toma ~200ms a 150 DPI, suficiente para una experiencia fluida.

2. **El `filename` en la respuesta de fuentes es crítico.** Sin él, el frontend no puede construir la URL del endpoint `/api/pagina`. Los nombres legibles ("Presupuestos Andalucía 2026") no sirven como parámetro de API.

3. **Las etiquetas visuales de metadatos hacen tangible lo que antes era invisible.** Ver "🏠 Andalucía · 📋 Sanidad · 📊 Cifras" en cada chunk es más poderoso que un JSON de 14 campos.

---

## Estado final del proyecto

### Las 5 fases completadas

| Fase | Qué | Impacto principal |
|---|---|---|
| 1 | Reestructura modular | Pipeline mantenible, testeable, extensible |
| 2 | Agente de triage | Clasificación automática + escaneo estructural |
| 3 | Enriquecimiento de chunks | 14 metadatos por chunk, filtrado facetado posible |
| 4 | Mejoras RAG | Retrieval filtrado inteligente + endpoint de cobertura |
| 5 | Frontend de transparencia | Previsualización de fuentes + trazabilidad visible |

---

## Estructura actual del proyecto

```
contratos_licitaciones-main/
├── src/
│   ├── __init__.py              ← Fase 1: creado
│   ├── agente_triage.py         ← Fase 2: clasificación + escaneo estructural
│   ├── extractor.py             ← Fase 1: extracción PDF
│   ├── chunker.py               ← Fase 1: partición en chunks
│   ├── normalizador.py          ← Fase 1: limpieza con patrones dinámicos
│   ├── narrativizador.py        ← Fase 1: tablas → prosa
│   ├── enriquecedor.py          ← Fase 3: metadatos por chunk (capítulo, cifras, detalle)
│   ├── embedder.py              ← Fase 1+3: vectorización + metadatos completos
│   ├── chatbot.py               ← legacy (no usado)
│   └── procesador_tablas.py     ← utilidad debug
├── pipeline.py                  ← Fase 1+2+3: orquestador con triage + enriquecimiento
├── api/
│   └── server.py                ← Fase 4: filtrado inteligente + /api/cobertura
├── data/
│   ├── raw/                     ← PDFs originales
│   ├── processed/
│   │   ├── datos_extraidos.json ← JSON intermedio de extracción
│   │   ├── chunks.json          ← legacy (ya no se genera)
│   │   ├── chunks_narrativizados.json  ← legacy (ya no se genera)
│   │   └── fichas_triage.json   ← Fase 2: nuevo (auditoría de clasificación)
│   ├── vectordb/                ← ChromaDB
│   └── logs/                    ← SQLite de conversaciones
├── frontend/                    ← Fase 5: citas clicables + modal previsualización + TechPanel enriquecido
├── requirements.txt
├── start_api.sh
├── CONTEXT.md
└── devlog-contratos-v2.md       ← este archivo
```

### Flujo del pipeline actual

```
PDF nuevo en data/raw/
  │
  ├─ Paso 0: agente_triage.analizar_documento()
  │    ├─ escanear_estructura() → radiografía Python (gratis, todo el doc)
  │    └─ _clasificar_con_llm() → ficha técnica (GPT-4o-mini, ~$0.001)
  │    → genera receta + guarda ficha en fichas_triage.json
  │
  ├─ Paso 1: extractor.extraer()
  │    → texto + tablas por página (pdfplumber)
  │
  ├─ Paso 2: chunker.chunkear()
  │    → ventana deslizante (texto) + chunk por tabla
  │
  ├─ Paso 3: normalizador.normalizar_texto()
  │    → limpieza con patrones dinámicos del agente
  │
  ├─ Paso 4: narrativizador.narrativizar_chunks()
  │    → tablas convertidas a prosa (GPT-4o)
  │
  ├─ Paso 5: enriquecedor.enriquecer_chunks()          ← NUEVO Fase 3
  │    → capitulo_presupuestario, contiene_cifras,
  │      nivel_detalle, transformaciones (Python puro, $0)
  │
  └─ Paso 6: embedder.vectorizar()
       → embeddings + 14 campos de metadatos → ChromaDB
```

### Comandos de operación

```bash
# Pipeline completo con agente
venv/bin/python pipeline.py

# Reconstruir todo desde cero
venv/bin/python pipeline.py --rebuild

# Pipeline sin agente (modo legacy)
venv/bin/python pipeline.py --rebuild --no-triage

# Testear agente solo
venv/bin/python -m src.agente_triage data/raw/andalucia.pdf

# Testear todos los PDFs con el agente
venv/bin/python -m src.agente_triage

# Testear enriquecedor (con datos simulados, sin API)
venv/bin/python -m src.enriquecedor

# Testear módulos individuales
venv/bin/python -m src.extractor data/raw/andalucia.pdf
venv/bin/python -m src.normalizador
venv/bin/python -m src.embedder

# Arrancar backend
bash start_api.sh

# Arrancar frontend
cd frontend && npm run dev
```

---

## Fase 6 — Optimización del cerebro RAG + refactor modular del servidor

**Fecha:** 2026-04-29
**Objetivo dual:** (A) Corregir fallas en las métricas de evaluación y mejorar precisión, eficiencia, fiabilidad, cercanía semántica y coherencia del sistema RAG. (B) Extraer la lógica de negocio de `server.py` a módulos independientes.

### Diagnóstico (auditoría del sistema de evaluación)

**Falla 1 — Métrica de distancia incorrecta.** La fórmula `(2 - dist) / 2 * 100` asumía distancia coseno, pero ChromaDB se creó sin métrica explícita (defecto = L2). Los scores podían ser negativos o sin sentido.

**Falla 2 — Evaluación circular.** `evaluacion = "coherente" if score >= 80` usa similitud de retrieval como proxy de calidad de respuesta. Un LLM que alucina con chunks perfectos se marca como "coherente".

**Falla 3 — `pregunta_respondida` miente.** Una respuesta honesta de "no tengo información" con chunks de alta similitud se marcaba como respondida.

### 10 mejoras implementadas

1. **Cosine distance explícito.** `metadata={"hnsw:space": "cosine"}` + fórmula `max(0, (1-dist))*100`. Scores `mejor` y `peor` además del promedio.
2. **System prompt con roles.** Separación system/user, anti-alucinación explícita, temperatura 0.2.
3. **Filtrado de chunks irrelevantes.** Umbral cosine 1.2. Fallback al mejor chunk si todos superan.
4. **Evaluación post-respuesta con LLM.** "¿Está fundamentada?" → fundamentada / parcial / no_fundamentada.
5. **Contexto agrupado por documento.** Chunks organizados por CCAA en el prompt.
6. **Detección "no sé" honesto.** Frases de "no dispongo" → `evaluacion = "sin_datos"`.
7. **Re-ranking (10→5).** Recuperar 10, filtrar, deduplicar, enviar mejores 5.
8. **Chunking semántico.** Por párrafos (300 palabras) en vez de ventana fija (500).
9. **Historial conversacional.** Últimos 3 turnos en el prompt para preguntas de seguimiento.
10. **Deduplicación Jaccard.** Chunks con >60% palabras compartidas → eliminar duplicado.

### Refactor arquitectónico

Las mejoras se implementaron inline en `server.py` primero, violando la modularidad. Se corrigió extrayendo en tres módulos:

- **`src/query_analyzer.py`** — Detección de CCAA, capítulo, cifras. `construir_filtro(pregunta) → dict|None`.
- **`src/reranker.py`** — Filtrado + dedup + cap. `rerank(chunks) → list[dict]`.
- **`src/evaluador.py`** — Scores retrieval + "no sé" + fundamentación LLM. `evaluar_respuesta(...) → dict`.

`server.py` quedó como coordinador HTTP puro, misma filosofía que `pipeline.py`.

### Métricas de mejora

| Métrica | Antes | Después |
|---|---|---|
| Fórmula de score | `(2-dist)/2*100` (asume L2=cosine) | `max(0,(1-dist))*100` con cosine explícito |
| Evaluación de coherencia | Solo similitud (circular) | Similitud + "no sé" + evaluación LLM |
| Chunks enviados al LLM | 6 sin filtrar | 10 recuperados → filtrar → dedup → top 5 |
| Tamaño de chunk | 500 palabras fija | 300 palabras semánticos |
| Historial | No | Últimos 3 turnos |
| Contexto LLM | Bloque monolítico | Agrupado por CCAA/documento |
| Lógica en server.py | ~200 líneas inline | Delegada a 3 módulos |
| Módulos en src/ | 8 | 11 |

### Aprendizajes

1. **Las métricas que miden mal son peores que no medir.** Un score de 85% que es basura da falsa confianza.
2. **La evaluación circular es trampa común en RAG.** Similitud de retrieval ≠ calidad de respuesta.
3. **El refactor modular debe hacerse durante la mejora, no después.** Implementar inline y extraer cuesta doble.
4. **Deduplicación Jaccard es efectiva.** Con solapamiento de 50 palabras, muchos chunks eran casi idénticos.
5. **Historial conversacional es imprescindible.** El ciudadano explora datos progresivamente.

---

## Estructura final del proyecto (post Fase 6)

```
contratos_licitaciones-main/
├── src/
│   ├── __init__.py              ← Fase 1
│   ├── config_llm.py            ← Bug fix: config centralizada LLM (Ollama/OpenAI)
│   ├── agente_triage.py         ← Fase 2: clasificación + escaneo estructural
│   ├── extractor.py             ← Fase 1: extracción PDF
│   ├── chunker.py               ← Fase 1+6: chunking semántico por párrafos
│   ├── normalizador.py          ← Fase 1: limpieza con patrones dinámicos
│   ├── narrativizador.py        ← Fase 1: tablas → prosa
│   ├── enriquecedor.py          ← Fase 3: metadatos por chunk
│   ├── embedder.py              ← Fase 1+6: vectorización + cosine explícito
│   ├── query_analyzer.py        ← Fase 6: análisis de pregunta + filtros
│   ├── reranker.py              ← Fase 6: filtrado + dedup + re-ranking
│   └── evaluador.py             ← Fase 6: evaluación multi-capa
├── pipeline.py                  ← Orquestador ingesta (Fases 1-3)
├── api/
│   └── server.py                ← Coordinador HTTP (Fases 4-6, delega a módulos)
├── frontend/
│   └── index.html               ← App React (Fases 5-6)
├── data/
│   ├── raw/                     ← PDFs originales
│   ├── processed/               ← JSONs + fichas triage
│   ├── vectordb/                ← ChromaDB (cosine distance)
│   └── logs/                    ← SQLite conversaciones
├── .env                         ← Configuración Ollama/OpenAI
└── devlog-contratos-v2.md       ← Este archivo
```

### Flujo completo

**Ingesta (pipeline.py):**
```
PDF → triage → extracción → chunking semántico → normalización → narrativización → enriquecimiento → vectorización (ChromaDB cosine)
```

**Query (server.py):**
```
Pregunta → query_analyzer → ChromaDB(n=10) → reranker(top 5) → contexto agrupado → LLM(system+historial+user) → evaluador → response
```

---

## Sesión 2026-04-30 — Diagnóstico profundo + Fixes RAG + Escalabilidad

### Completado

**Diagnóstico de capturas**
- Analizadas 3 capturas de respuestas deficientes con evidencia directa en código
- Identificados 6 problemas reales:
  1. `andalucia.pdf` → `ccaa = "Desconocida"` en ChromaDB (llama3.2 falló en triage)
  2. Galicia/Asturias en respuestas = misatribución de tablas comparativas internas de docs de CyL, no alucinación inventada
  3. Keyword collision: "seguridad alimentaria" → capítulo "Seguridad" policial en vez de "Agricultura"
  4. `NOMBRES_DOCUMENTOS` hardcodeado — no escala con nuevas comunidades
  5. Lógica de reparación de CCAA en script externo — lugar arquitectónicamente incorrecto
  6. Prompt de triage con ejemplos fijos que sesgan el modelo hacia comunidades conocidas

**`src/enriquecedor.py`**
- Añadido `_NEGATIVOS_KEYWORDS: dict[str, list[str]]` — anti-keywords por capítulo
- `"Seguridad": ["alimentaria", "alimentario", "vial"]` resuelve colisión de substring
- `_detectar_capitulo()` usa puntuación neta (positivos − negativos) en lugar de solo positivos
- Añadidos `"alimentaria"`, `"alimentario"` a keywords de Agricultura

**`src/query_analyzer.py`** (confirmados en código — ya estaban implementados)
- `CCAA_VARIANTES` sincronizado con valores exactos del triage (`"Comunidad de Castilla y León"`, `"Comunidad Autónoma de Andalucía"`, `"Comunidad de Madrid"`)
- `es_comparativa(pregunta)` con lista `_PALABRAS_COMPARATIVAS`

**`src/reranker.py`** (confirmado — ya estaba implementado)
- `rerank()` acepta `max_chunks` dinámico; constante renombrada a `MAX_CHUNKS_DEFAULT`

**`api/server.py`** — confirmados + nuevos cambios
- `_retrieval_con_fallback_progresivo()`: 3 pasos (filtro completo → solo capítulo → sin filtro)
- `_obtener_ccaa_indexadas()`: lista dinámica de CCAA desde ChromaDB inyectada en system prompt
- `max_chunks_llm` dinámico: 5 / 10 según tipo de pregunta
- `n_retrieval` dinámico: 10 / 15 según tipo de pregunta
- Límite de palabras dinámico: 200 / 400 según tipo de pregunta
- Reglas 6 y 7 en system prompt: guardrail CCAA no indexadas + cross-references
- Eliminado `NOMBRES_DOCUMENTOS` (5 entradas hardcodeadas)
- Añadido `_NOMBRES_OVERRIDE` (1 entrada para caso genuinamente ambiguo)
- Añadida `_nombre_documento(basename, ccaa, anio) → str`: nombre desde metadatos reales
- `anio_fiscal` añadido al dict de chunks en `/api/chat`
- `/api/documentos` actualizado con `chunks_por_doc_meta` para ccaa + anio por archivo
- Variable `ccaa_detectada` y import `detectar_ccaa` sin usar → eliminados

**`src/agente_triage.py`**
- Prompt de `_clasificar_con_llm()` reescrito: sin ejemplos hardcodeados; extrae nombre del texto del documento; funciona con cualquier CCAA, municipio o entidad
- Añadida función pública `reparar_metadatos_invalidos(coleccion, ruta_fichas, dry_run)`:
  - Corrige `ccaa` inválidas en ChromaDB usando `_inferir_ccaa_por_nombre`
  - Actualiza `fichas_triage.json` en el mismo paso
  - Batches de 500, soporte dry_run
  - Reutiliza `_inferir_ccaa_por_nombre` — sin duplicar lógica

**`pipeline.py`**
- Importado `reparar_metadatos_invalidos`
- Añadido modo `--repair [--dry-run]` en `main()`

**`scripts/`**
- `patch_ccaa_andalucia.py` y `reparar_ccaa_desconocidas.py`: marcados deprecados

### Decisiones tomadas
- **No parches, soluciones generalizadas**: cualquier fix debe funcionar para el caso actual y futuros sin nueva intervención de código
- **Lógica de reparación en `agente_triage.py`**: el módulo que sabe de CCAA e inferencia es el responsable natural. Scripts externos son parches; funciones del módulo correcto son arquitectura
- **`_nombre_documento()` sobre dict hardcodeado**: cualquier PDF nuevo se nombra desde sus metadatos reales. Override mínimo solo para casos genuinamente ambiguos
- **Prompt de triage sin ejemplos específicos**: evita sesgar modelos pequeños hacia comunidades conocidas
- **`--repair` en `pipeline.py`**: mantenimiento del pipeline vive en el orquestador
- **`_NEGATIVOS_KEYWORDS` como patrón extensible**: agregar colisiones = añadir entrada al dict

### Flujo actualizado

**Ingesta (pipeline.py):**
```
PDF → triage (LLM + fallback por nombre) → extracción → chunking semántico 300p → normalización → narrativización → enriquecimiento (puntuación neta) → vectorización
```

**Reparación (pipeline.py --repair):**
```
ChromaDB.get() → filtrar ccaa inválidas → _inferir_ccaa_por_nombre(fuente) → ChromaDB.update() en batches
```

**Query (server.py):**
```
Pregunta → es_comparativa() → query_analyzer → fallback progresivo(3 pasos) → rerank(5 o 10) → _nombre_documento() → LLM(CCAA dinámicas + guardrails) → evaluador → response
```

### Próximo paso
```bash
# Reparar Andalucía en ChromaDB (sin rebuild)
venv/bin/python pipeline.py --repair --dry-run   # verificar
venv/bin/python pipeline.py --repair             # aplicar

# Arrancar y probar
source venv/bin/activate && uvicorn api.server:app --reload --port 8000
```
