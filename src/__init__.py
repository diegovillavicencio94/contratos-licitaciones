# src/ — Módulos del pipeline de ingesta RAG
#
# Cada módulo es independiente y testeable en aislamiento:
#   python -m src.extractor
#   python -m src.chunker
#   python -m src.normalizador
#   python -m src.narrativizador
#   python -m src.embedder
