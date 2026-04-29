"""
config_llm.py — Configuración centralizada de modelos LLM y embeddings.

Soporta dos modos según el .env:

MODO PRODUCCIÓN (OpenAI):
    OPENAI_BASE_URL=https://api.openai.com/v1
    OPENAI_API_KEY=sk-...
    MODEL_LLM=gpt-4o-mini
    MODEL_NARRATIVIZADOR=gpt-4o
    MODEL_EMBEDDING=text-embedding-3-small
    EMBEDDING_DIMS=1536

MODO DESARROLLO LOCAL (Ollama):
    OPENAI_BASE_URL=http://localhost:11434/v1
    OPENAI_API_KEY=ollama
    MODEL_LLM=llama3.2
    MODEL_NARRATIVIZADOR=llama3.2
    MODEL_EMBEDDING=nomic-embed-text
    EMBEDDING_DIMS=768

Ollama expone la misma API que OpenAI — el cliente Python no cambia.
Instalar: brew install ollama
Modelos:  ollama pull llama3.2 && ollama pull nomic-embed-text
Arrancar: ollama serve
"""

import os
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

# ── Configuración de modelos ─────────────────────────────────────────────────

BASE_URL       = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
API_KEY        = os.getenv("OPENAI_API_KEY", "")
MODEL_LLM      = os.getenv("MODEL_LLM", "gpt-4o-mini")
MODEL_NARR     = os.getenv("MODEL_NARRATIVIZADOR", "gpt-4o")
MODEL_EMBED    = os.getenv("MODEL_EMBEDDING", "text-embedding-3-small")
EMBEDDING_DIMS = int(os.getenv("EMBEDDING_DIMS", "1536"))

# Modo activo (para logging)
MODO = "ollama" if "11434" in BASE_URL else "openai"


def get_client() -> OpenAI:
    """
    Devuelve un cliente OpenAI apuntando al proveedor configurado.
    Compatible con OpenAI y con Ollama (API idéntica).
    """
    if not API_KEY:
        raise ValueError(
            "OPENAI_API_KEY no está configurada.\n"
            "  Para OpenAI:  añade tu clave en .env\n"
            "  Para Ollama:  pon OPENAI_API_KEY=ollama en .env"
        )
    return OpenAI(api_key=API_KEY, base_url=BASE_URL)


def info() -> str:
    """Devuelve un resumen del modo activo para logging."""
    return (
        f"Modo: {MODO.upper()} | "
        f"LLM: {MODEL_LLM} | "
        f"Narrativizador: {MODEL_NARR} | "
        f"Embedding: {MODEL_EMBED} ({EMBEDDING_DIMS}d)"
    )
