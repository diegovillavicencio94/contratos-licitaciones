"""
server.py — API REST del sistema RAG de transparencia presupuestaria.

Coordina los módulos de src/ para responder preguntas ciudadanas.
No contiene lógica de negocio propia — delega en:
  - query_analyzer: análisis de la pregunta y construcción de filtros
  - reranker: filtrado, deduplicación y re-ranking de chunks
  - evaluador: evaluación de calidad de la respuesta
"""

import os
import sqlite3
import json
import uuid
import time
from datetime import datetime
from fastapi import FastAPI, HTTPException, UploadFile, File, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel
from typing import List, Optional
import numpy as np
from dotenv import load_dotenv
import chromadb
import shutil

load_dotenv()

from src.config_llm import get_client, MODEL_LLM, MODEL_EMBED
from src.query_analyzer import (
    construir_filtro, detectar_tema,
    detectar_capitulo, es_comparativa, pide_cifras,
)
from src.reranker import rerank
from src.evaluador import evaluar_respuesta

app = FastAPI(title="API Presupuestos RAG")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

client = get_client()

chroma = chromadb.PersistentClient(path="data/vectordb")
coleccion = chroma.get_or_create_collection(
    name="presupuestos",
    metadata={"hnsw:space": "cosine"}
)

# Override solo para archivos cuyo nombre no refleja la comunidad o tiene
# una descripción especial. Lo mínimo posible — todo lo demás se infiere
# dinámicamente desde los metadatos del chunk (ccaa + anio_fiscal).
_NOMBRES_OVERRIDE: dict[str, str] = {
    "resumen_ingresos_y_gastos.pdf": "Resumen de Ingresos y Gastos",
}


def _nombre_documento(basename: str, ccaa: str = "", anio: int = 0) -> str:
    """
    Construye el nombre legible de un documento a partir de sus metadatos.
    Prioriza los metadatos reales sobre convenciones de nombre de archivo.
    Solo necesita override para casos que no se pueden inferir automáticamente.
    """
    if basename in _NOMBRES_OVERRIDE:
        base = _NOMBRES_OVERRIDE[basename]
        return f"{base} {anio}" if anio else base
    if ccaa and anio:
        return f"Presupuestos {ccaa} {anio}"
    if ccaa:
        return f"Presupuestos {ccaa}"
    # Último recurso: limpiar el nombre del archivo
    return basename.replace(".pdf", "").replace("_", " ").replace("-", " ").title()

DB_PATH = "data/logs/conversaciones.db"
RUTA_FICHAS = "data/processed/fichas_triage.json"


# ── Init DB ─────────────────────────────────────────────────────────────────

def init_db():
    os.makedirs("data/logs", exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS conversaciones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sesion_id TEXT NOT NULL,
            timestamp DATETIME NOT NULL,
            pregunta TEXT NOT NULL,
            hipotesis_hyde TEXT,
            respuesta TEXT NOT NULL,
            score_medio REAL,
            num_chunks INTEGER,
            fuentes TEXT
        )
    """)
    for col, tipo in [
        ("latencia_ms","INTEGER"), ("tokens_prompt","INTEGER"),
        ("tokens_respuesta","INTEGER"), ("coste_estimado_eur","REAL"),
        ("evaluacion_agente","TEXT"), ("score_evaluacion","REAL"),
        ("tema_detectado","TEXT"), ("pregunta_respondida","INTEGER"),
        ("longitud_respuesta","INTEGER"), ("session_turno","INTEGER"),
        ("feedback_tipo","TEXT"), ("feedback_comentario","TEXT"),
        ("filtros_aplicados","TEXT"), ("eval_fundamentacion","TEXT"),
    ]:
        try:
            conn.execute(f"ALTER TABLE conversaciones ADD COLUMN {col} {tipo}")
        except Exception:
            pass
    conn.commit()
    conn.close()


@app.on_event("startup")
def startup_event():
    init_db()


@app.get("/")
def serve_frontend():
    return FileResponse("frontend/index.html")


# ── Modelos de entrada ──────────────────────────────────────────────────────

class ChatRequest(BaseModel):
    pregunta: str
    historial: List = []
    sesion_id: Optional[str] = None


# ── Utilidades de retrieval ─────────────────────────────────────────────────

def _obtener_ccaa_indexadas() -> list[str]:
    """Devuelve la lista de CCAA únicas que tienen documentos en ChromaDB."""
    todos = coleccion.get(include=["metadatas"])
    ccaas = set()
    for meta in (todos["metadatas"] or []):
        ccaa = meta.get("ccaa", "")
        if ccaa and ccaa != "Desconocida":
            ccaas.add(ccaa)
    return sorted(ccaas)


def _retrieval_con_fallback_progresivo(vector_pregunta, filtro_original, n_results=10):
    """
    Fix 3: Fallback progresivo en lugar de eliminar todos los filtros.

    Estrategia:
    1. Intentar con el filtro completo
    2. Si <2 resultados y hay filtro compuesto ($and): quitar ccaa, mantener capítulo
    3. Si <2 resultados: quitar todo
    """
    # Intento 1: filtro completo
    resultados = coleccion.query(
        query_embeddings=[vector_pregunta],
        n_results=n_results,
        where=filtro_original,
        include=["documents", "metadatas", "distances"]
    )
    n = len(resultados["documents"][0]) if resultados["documents"] else 0

    if n >= 2 or filtro_original is None:
        return resultados, filtro_original

    # Intento 2: si hay filtro compuesto, probar solo con capítulo
    if isinstance(filtro_original, dict) and "$and" in filtro_original:
        condiciones = filtro_original["$and"]
        # Buscar condición de capítulo (la más útil para evitar ruido semántico)
        filtro_capitulo = None
        for cond in condiciones:
            if "capitulo_presupuestario" in cond:
                filtro_capitulo = cond
                break

        if filtro_capitulo:
            resultados = coleccion.query(
                query_embeddings=[vector_pregunta],
                n_results=n_results,
                where=filtro_capitulo,
                include=["documents", "metadatas", "distances"]
            )
            n = len(resultados["documents"][0]) if resultados["documents"] else 0
            if n >= 2:
                return resultados, filtro_capitulo

    # Intento 3: sin filtro
    resultados = coleccion.query(
        query_embeddings=[vector_pregunta],
        n_results=n_results,
        include=["documents", "metadatas", "distances"]
    )
    return resultados, None


# ── POST /chat ──────────────────────────────────────────────────────────────

@app.post("/api/chat")
def chat(req: ChatRequest):
    if not req.pregunta.strip():
        raise HTTPException(status_code=400, detail="La pregunta no puede estar vacía")

    t0 = time.time()

    # 1. Análisis de la pregunta
    pregunta_comparativa = es_comparativa(req.pregunta)

    # 2. Embedding de la pregunta
    embed_resp = client.embeddings.create(input=req.pregunta, model=MODEL_EMBED)
    vector_pregunta = embed_resp.data[0].embedding

    # 3. Filtro inteligente (query_analyzer)
    filtro = construir_filtro(req.pregunta)

    # Fix 5: más chunks para preguntas comparativas
    n_retrieval = 15 if pregunta_comparativa else 10
    max_chunks_llm = 10 if pregunta_comparativa else 5

    # 4. Retrieval con fallback progresivo (Fix 3)
    resultados, filtro_aplicado = _retrieval_con_fallback_progresivo(
        vector_pregunta, filtro, n_results=n_retrieval
    )

    # 5. Extraer chunks del resultado
    chunks = []
    for i in range(len(resultados["documents"][0])):
        meta = resultados["metadatas"][0][i]
        chunks.append({
            "texto": resultados["documents"][0][i],
            "fuente": meta.get("fuente", ""),
            "pagina": meta.get("pagina", 0),
            "distancia": resultados["distances"][0][i],
            "ccaa": meta.get("ccaa", ""),
            "anio_fiscal": meta.get("anio_fiscal", 0),
            "capitulo": meta.get("capitulo_presupuestario", ""),
            "contiene_cifras": meta.get("contiene_cifras", 0),
            "nivel_detalle": meta.get("nivel_detalle", ""),
            "transformaciones": meta.get("transformaciones", ""),
        })

    # 6. Re-ranking con max dinámico (Fix 5)
    chunks_para_llm = rerank(chunks, max_chunks=max_chunks_llm)

    # 7. Construir contexto agrupado por documento
    contexto_por_doc = {}
    for chunk in chunks_para_llm:
        basename = os.path.basename(chunk["fuente"])
        doc_name = _nombre_documento(
            basename, chunk.get("ccaa", ""), chunk.get("anio_fiscal", 0)
        )
        ccaa = chunk.get("ccaa", "")
        key = f"{doc_name} ({ccaa})" if ccaa else doc_name
        if key not in contexto_por_doc:
            contexto_por_doc[key] = []
        contexto_por_doc[key].append(f"[p.{chunk['pagina']}] {chunk['texto']}")

    contexto = ""
    for doc_key, fragmentos in contexto_por_doc.items():
        contexto += f"\nDOCUMENTO: {doc_key}\n"
        for frag in fragmentos:
            contexto += f"  {frag}\n"

    # Fix 7: lista de comunidades con documentos propios
    ccaa_indexadas = _obtener_ccaa_indexadas()
    lista_ccaa = ", ".join(ccaa_indexadas) if ccaa_indexadas else "información no disponible"

    # Fix 6: límite de palabras dinámico para comparativas
    limite_palabras = 400 if pregunta_comparativa else 200

    # 8. System prompt (Fix 8: anti-alucinación reforzada)
    system_prompt = f"""Eres un asistente de transparencia presupuestaria que ayuda a ciudadanos españoles a entender los presupuestos públicos de 2026.

COMUNIDADES CON DOCUMENTOS INDEXADOS: {lista_ccaa}

REGLAS ESTRICTAS:
1. Responde SOLO con información que esté en el CONTEXTO proporcionado.
2. Cita siempre la fuente así: "según el presupuesto de Andalucía (página 12)".
3. Si la información NO está en el contexto, responde EXACTAMENTE: "No dispongo de información suficiente en los documentos indexados para responder esta pregunta."
4. NUNCA inventes cifras, porcentajes ni datos que no aparezcan literalmente en el contexto.
5. NUNCA reproduzcas marcas como [p.12], rutas de archivo, ni corchetes.
6. Si la pregunta pide comparar comunidades, incluye SOLO las que aparezcan en el contexto con datos concretos. NO menciones comunidades que no estén en la lista de COMUNIDADES CON DOCUMENTOS INDEXADOS.
7. Si un documento de una comunidad menciona datos de OTRAS comunidades (por ejemplo, en tablas comparativas nacionales), NO los uses como datos propios de esas otras comunidades. Solo usa datos de los documentos presupuestarios directos de cada comunidad.
8. Responde en máximo {limite_palabras} palabras, en español, con lenguaje claro para un ciudadano no experto."""

    user_prompt = f"""CONTEXTO PRESUPUESTARIO:
{contexto}

PREGUNTA DEL CIUDADANO: {req.pregunta}"""

    # 9. Construir mensajes con historial conversacional
    mensajes = [{"role": "system", "content": system_prompt}]
    if req.historial:
        for turno in req.historial[-3:]:
            if isinstance(turno, dict) and "role" in turno and "content" in turno:
                mensajes.append({"role": turno["role"], "content": turno["content"]})
    mensajes.append({"role": "user", "content": user_prompt})

    # 10. Generar respuesta
    gpt_resp = client.chat.completions.create(
        model=MODEL_LLM,
        messages=mensajes,
        temperature=0.2
    )
    respuesta = gpt_resp.choices[0].message.content
    latencia_ms = int((time.time() - t0) * 1000)

    # 11. Fuentes deduplicadas
    fuentes_dict = {}
    for chunk in chunks:
        basename = os.path.basename(chunk["fuente"])
        doc = _nombre_documento(
            basename, chunk.get("ccaa", ""), chunk.get("anio_fiscal", 0)
        )
        pag = chunk["pagina"]
        if doc not in fuentes_dict:
            fuentes_dict[doc] = {"paginas": set(), "filename": basename}
        fuentes_dict[doc]["paginas"].add(pag)
    fuentes_log = [
        {"documento": d, "paginas": sorted(list(info["paginas"])), "filename": info["filename"]}
        for d, info in fuentes_dict.items()
    ]

    # 12. Evaluación completa (evaluador)
    evaluacion = evaluar_respuesta(
        client, MODEL_LLM, contexto, req.pregunta, respuesta, chunks
    )

    # 13. Métricas adicionales
    tokens_p = gpt_resp.usage.prompt_tokens if gpt_resp.usage else 0
    tokens_r = gpt_resp.usage.completion_tokens if gpt_resp.usage else 0
    tema = detectar_tema(req.pregunta)
    sid = req.sesion_id or str(uuid.uuid4())

    # 14. Logging
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM conversaciones WHERE sesion_id=?", (sid,))
    session_turno = (cur.fetchone()[0] or 0) + 1
    cur.execute("""
        INSERT INTO conversaciones (
            sesion_id, timestamp, pregunta, hipotesis_hyde, respuesta,
            score_medio, num_chunks, fuentes,
            latencia_ms, tokens_prompt, tokens_respuesta, coste_estimado_eur,
            evaluacion_agente, score_evaluacion, tema_detectado,
            pregunta_respondida, longitud_respuesta, session_turno,
            filtros_aplicados, eval_fundamentacion
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, (
        sid, datetime.utcnow().isoformat(), req.pregunta, None, respuesta,
        evaluacion["score_medio"], len(chunks),
        json.dumps(fuentes_log, ensure_ascii=False),
        latencia_ms, tokens_p, tokens_r, 0.0,
        evaluacion["evaluacion"], evaluacion["score_medio"], tema,
        evaluacion["pregunta_respondida"], len(respuesta), session_turno,
        json.dumps(filtro_aplicado, ensure_ascii=False) if filtro_aplicado else None,
        evaluacion["eval_fundamentacion"]
    ))
    conv_id = cur.lastrowid
    conn.commit()
    conn.close()

    return {
        "id": conv_id,
        "sesion_id": sid,
        "respuesta": respuesta,
        "chunks": chunks,
        "fuentes": fuentes_log,
        "score_similitud_media": evaluacion["score_medio"],
        "score_mejor_chunk": evaluacion["score_mejor"],
        "score_peor_chunk": evaluacion["score_peor"],
        "evaluacion": evaluacion["evaluacion"],
        "eval_fundamentacion": evaluacion["eval_fundamentacion"],
        "latencia_ms": latencia_ms,
        "filtros_aplicados": filtro_aplicado,
    }


# ── GET /vectores ───────────────────────────────────────────────────────────

@app.get("/api/vectores")
def vectores():
    datos = coleccion.get(include=["embeddings", "documents", "metadatas"])
    embeddings = datos["embeddings"]
    documentos = datos["documents"]
    metadatas = datos["metadatas"]

    if embeddings is None or len(embeddings) == 0:
        return {"puntos": []}

    from sklearn.decomposition import PCA
    matriz = np.array(embeddings)
    reducer = PCA(n_components=3, random_state=42)
    coords = reducer.fit_transform(matriz)

    puntos = []
    for i in range(len(documentos)):
        meta = metadatas[i] if metadatas else {}
        puntos.append({
            "x": float(coords[i][0]),
            "y": float(coords[i][1]),
            "z": float(coords[i][2]),
            "texto": documentos[i],
            "fuente": meta.get("fuente", ""),
            "pagina": meta.get("pagina", 0),
            "ccaa": meta.get("ccaa", ""),
            "capitulo": meta.get("capitulo_presupuestario", ""),
            "tipo": meta.get("tipo", ""),
        })

    return {"puntos": puntos}


# ── GET /health ─────────────────────────────────────────────────────────────

@app.get("/api/health")
def health():
    from src.config_llm import MODEL_LLM, EMBEDDING_DIMS
    return {
        "status": "ok",
        "vectores": coleccion.count(),
        "modelo_llm": MODEL_LLM,
        "embedding_dims": EMBEDDING_DIMS,
    }


# ── GET /cobertura ──────────────────────────────────────────────────────────

@app.get("/api/cobertura")
def cobertura():
    fichas = []
    if os.path.exists(RUTA_FICHAS):
        with open(RUTA_FICHAS, "r", encoding="utf-8") as f:
            fichas = json.load(f)

    todos = coleccion.get(include=["metadatas"])
    total_vectores = len(todos["ids"]) if todos["ids"] else 0

    ccaa_stats, capitulos_stats, tipos_stats = {}, {}, {}
    for meta in (todos["metadatas"] or []):
        ccaa = meta.get("ccaa", "Sin clasificar")
        ccaa_stats[ccaa] = ccaa_stats.get(ccaa, 0) + 1
        cap = meta.get("capitulo_presupuestario", "General")
        capitulos_stats[cap] = capitulos_stats.get(cap, 0) + 1
        tipo = meta.get("tipo", "desconocido")
        tipos_stats[tipo] = tipos_stats.get(tipo, 0) + 1

    raw_dir = "data/raw"
    pdfs_raw = sorted(f for f in os.listdir(raw_dir) if f.endswith(".pdf")) if os.path.exists(raw_dir) else []

    documentos = []
    for ficha in fichas:
        est = ficha.get("estructura", {})
        basename = os.path.basename(ficha.get("fuente", ""))
        documentos.append({
            "nombre": _nombre_documento(
                basename,
                ficha.get("comunidad_autonoma", ""),
                ficha.get("anio_fiscal", 0)
            ),
            "filename": basename,
            "ccaa": ficha.get("comunidad_autonoma", "Desconocida"),
            "anio_fiscal": ficha.get("anio_fiscal", 0),
            "tipo_documento": ficha.get("tipo_documento", "desconocido"),
            "confianza": ficha.get("confianza_clasificacion", 0),
            "total_paginas": est.get("total_paginas", 0),
            "paginas_sin_texto": est.get("paginas_sin_texto", 0),
            "total_tablas": est.get("total_tablas", 0),
            "complejidad": est.get("complejidad_estimada", "desconocida"),
            "chunks": ccaa_stats.get(ficha.get("comunidad_autonoma", ""), 0),
        })

    fuentes_indexadas = {os.path.basename(f.get("fuente", "")) for f in fichas}
    no_indexados = [f for f in pdfs_raw if f not in fuentes_indexadas]

    limitaciones = []
    total_sin_texto = sum(f.get("estructura", {}).get("paginas_sin_texto", 0) for f in fichas)
    if total_sin_texto > 0:
        limitaciones.append(f"{total_sin_texto} páginas son imágenes escaneadas y no pudieron ser procesadas.")
    if no_indexados:
        limitaciones.append(f"{len(no_indexados)} documentos aún no indexados: {', '.join(no_indexados)}")

    return {
        "resumen": {
            "total_documentos": len(fichas),
            "total_vectores": total_vectores,
            "comunidades_cubiertas": sorted(set(
                f.get("comunidad_autonoma", "") for f in fichas
                if f.get("comunidad_autonoma") not in ("", "Desconocida")
            )),
        },
        "documentos": documentos,
        "distribucion": {
            "por_ccaa": dict(sorted(ccaa_stats.items(), key=lambda x: -x[1])),
            "por_capitulo": dict(sorted(capitulos_stats.items(), key=lambda x: -x[1])),
            "por_tipo_chunk": tipos_stats,
        },
        "limitaciones": limitaciones,
        "no_indexados": no_indexados,
    }


# ── PATCH /feedback/{id} ────────────────────────────────────────────────────

class FeedbackRequest(BaseModel):
    tipo: str
    comentario: Optional[str] = None

@app.patch("/api/feedback/{conv_id}")
def feedback(conv_id: int, req: FeedbackRequest):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE conversaciones SET feedback_tipo=?, feedback_comentario=? WHERE id=?",
                (req.tipo, req.comentario, conv_id))
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="No encontrado")
    conn.commit()
    conn.close()
    return {"ok": True}


# ── GET /metrics ────────────────────────────────────────────────────────────

@app.get("/api/metrics")
def metrics():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) FROM conversaciones")
    total = cur.fetchone()[0]

    cur.execute("SELECT AVG(score_medio) FROM conversaciones WHERE score_medio IS NOT NULL")
    score_avg = round(cur.fetchone()[0] or 0, 1)

    cur.execute("SELECT AVG(latencia_ms) FROM conversaciones WHERE latencia_ms IS NOT NULL")
    lat = cur.fetchone()[0]
    latencia_avg = round(lat) if lat else 0

    cur.execute("SELECT COUNT(*) FROM conversaciones WHERE pregunta_respondida=0")
    sin_respuesta = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM conversaciones WHERE evaluacion_agente='coherente'")
    coherentes = cur.fetchone()[0]
    pct_coherentes = round(coherentes / total * 100, 1) if total > 0 else 0

    cur.execute("""
        SELECT tema_detectado, COUNT(*) as cnt FROM conversaciones
        WHERE tema_detectado IS NOT NULL
        GROUP BY tema_detectado ORDER BY cnt DESC LIMIT 8
    """)
    temas = [{"tema": r[0], "count": r[1]} for r in cur.fetchall()]

    cur.execute("""
        SELECT id, timestamp, pregunta, score_medio, evaluacion_agente,
               feedback_tipo, tema_detectado, latencia_ms, filtros_aplicados
        FROM conversaciones ORDER BY id DESC LIMIT 20
    """)
    cols = ["id", "timestamp", "pregunta", "score_medio", "evaluacion_agente",
            "feedback_tipo", "tema_detectado", "latencia_ms", "filtros_aplicados"]
    logs = [dict(zip(cols, row)) for row in cur.fetchall()]

    cur.execute("SELECT COUNT(*) FROM conversaciones WHERE timestamp > datetime('now','-1 day') AND score_medio < 60")
    alertas_baja = cur.fetchone()[0]

    cur.execute("SELECT COUNT(*) FROM conversaciones WHERE feedback_tipo='negativo' AND timestamp > datetime('now','-7 day')")
    feedbacks_negativos = cur.fetchone()[0]

    conn.close()
    return {
        "total_consultas": total,
        "score_medio_global": score_avg,
        "latencia_media_ms": latencia_avg,
        "sin_respuesta_suficiente": sin_respuesta,
        "pct_coherentes": pct_coherentes,
        "temas_top": temas,
        "logs_recientes": logs,
        "alertas": {"baja_similitud_24h": alertas_baja, "feedbacks_negativos_7d": feedbacks_negativos},
    }


# ── GET /pagina ─────────────────────────────────────────────────────────────

@app.get("/api/pagina")
def get_pagina_pdf(
    doc: str = Query(..., description="Nombre del archivo PDF"),
    pagina: int = Query(..., description="Número de página (1-indexed)"),
):
    import pypdfium2 as pdfium
    from io import BytesIO

    ruta = os.path.join("data/raw", doc)
    if not os.path.exists(ruta):
        raise HTTPException(status_code=404, detail=f"Documento no encontrado: {doc}")

    try:
        pdf = pdfium.PdfDocument(ruta)
    except Exception:
        raise HTTPException(status_code=500, detail="Error al abrir el PDF")

    if pagina < 1 or pagina > len(pdf):
        raise HTTPException(status_code=400,
                            detail=f"Página {pagina} fuera de rango (1-{len(pdf)})")

    page = pdf[pagina - 1]
    bitmap = page.render(scale=150 / 72)
    pil_image = bitmap.to_pil()

    buffer = BytesIO()
    pil_image.save(buffer, format="PNG", optimize=True)
    buffer.seek(0)

    return Response(
        content=buffer.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600",
                 "Content-Disposition": f"inline; filename={doc}_p{pagina}.png"},
    )


# ── GET /documentos ─────────────────────────────────────────────────────────

@app.get("/api/documentos")
def documentos():
    todos = coleccion.get(include=["metadatas"])
    chunks_por_doc: dict[str, int] = {}
    # Metadata representativa por archivo: primera aparición de ccaa y anio_fiscal
    chunks_por_doc_meta: dict[str, dict] = {}
    for meta in (todos["metadatas"] or []):
        fname = os.path.basename(meta.get("fuente", ""))
        chunks_por_doc[fname] = chunks_por_doc.get(fname, 0) + 1
        if fname not in chunks_por_doc_meta:
            chunks_por_doc_meta[fname] = {
                "ccaa": meta.get("ccaa", ""),
                "anio": meta.get("anio_fiscal", 0),
            }

    docs = []
    raw_dir = "data/raw"
    if os.path.exists(raw_dir):
        for filename in sorted(os.listdir(raw_dir)):
            if not filename.endswith(".pdf"):
                continue
            filepath = os.path.join(raw_dir, filename)
            size_mb = round(os.path.getsize(filepath) / (1024 * 1024), 1)
            nombre = _nombre_documento(
                filename,
                chunks_por_doc_meta.get(filename, {}).get("ccaa", ""),
                chunks_por_doc_meta.get(filename, {}).get("anio", 0)
            )
            n_chunks = chunks_por_doc.get(filename, 0)
            docs.append({
                "filename": filename, "nombre": nombre, "size_mb": size_mb,
                "chunks": n_chunks, "indexado": n_chunks > 0,
            })
    return {"documentos": docs}


# ── POST /upload ────────────────────────────────────────────────────────────

@app.post("/api/upload")
async def upload_pdf(file: UploadFile = File(...)):
    if not file.filename.endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Solo se aceptan PDFs")
    dest = os.path.join("data/raw", file.filename)
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)
    return {"ok": True, "filename": file.filename}
