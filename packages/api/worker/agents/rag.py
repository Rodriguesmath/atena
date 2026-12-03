import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

EMBEDDING_MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_DIM = 384

_embedder_instance: Any = None


def _get_embedder() -> Any:
    """Lazy singleton do modelo ONNX multilingual-e5-small (~90 MB RAM, sem PyTorch)."""
    global _embedder_instance
    if _embedder_instance is None:
        from fastembed import TextEmbedding

        logger.info("Carregando modelo de embedding local %s...", EMBEDDING_MODEL_NAME)
        _embedder_instance = TextEmbedding(
            model_name=EMBEDDING_MODEL_NAME,
            cache_dir="/home/appuser/.cache/fastembed",
        )
    return _embedder_instance


def embed_texts(texts: list[str], is_query: bool = False) -> list[list[float]]:
    """Gera embeddings normalizados (384 dims) via fastembed ONNX local."""
    _ = is_query
    embedder = _get_embedder()
    truncated = [t[:3000] for t in texts]
    return [vec.tolist() for vec in embedder.embed(truncated)]


def format_vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"


def ensure_essay_anchors_table(db: Session) -> None:
    """Cria extensão pgvector e tabela essay_anchors (idempotente)."""
    db.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    db.execute(
        text(
            f"""
            CREATE TABLE IF NOT EXISTS essay_anchors (
                id SERIAL PRIMARY KEY,
                tema TEXT NOT NULL,
                texto TEXT NOT NULL,
                c1 INTEGER NOT NULL,
                c2 INTEGER NOT NULL,
                c3 INTEGER NOT NULL,
                c4 INTEGER NOT NULL,
                c5 INTEGER NOT NULL,
                score INTEGER NOT NULL,
                embedding vector({EMBEDDING_DIM}) NOT NULL
            )
            """
        )
    )
    db.execute(
        text(
            """
            CREATE INDEX IF NOT EXISTS idx_essay_anchors_embedding_hnsw
            ON essay_anchors USING hnsw (embedding vector_cosine_ops)
            """
        )
    )
    db.commit()


def _round_20(val: float) -> int:
    return int(round(val / 20.0) * 20)


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(y * y for y in b) ** 0.5
    return round(dot / (na * nb), 3) if na > 0 and nb > 0 else 0.0


def _extrair_amostra_ancora(texto: str, max_inicio: int = 340, max_fim: int = 340) -> str:
    """Preserva introdução (tese/C2) e conclusão completa (proposta/C5) da âncora humana."""
    limpo = texto.strip()
    if len(limpo) <= max_inicio + max_fim + 20:
        return limpo
    paragrafos = [p.strip() for p in limpo.splitlines() if p.strip()]
    conclusao = paragrafos[-1][-max_fim:] if paragrafos else limpo[-max_fim:]
    return f"{limpo[:max_inicio].rstrip()} [...] {conclusao}"


def buscar_contexto_rag(
    db: Session,
    tema: str,
    texto: str,
    k_neighbors: int = 15,
) -> dict[str, Any] | None:
    """
    Recupera prior estatístico k-NN (top-15) e 3 âncoras estratificadas (baixa/média/alta)
    no domínio semântico (top-40) para calibração pairwise (Anchor-Referenced Scoring).
    """
    try:
        dialect = db.bind.dialect.name if db.bind is not None else ""
        if dialect != "postgresql":
            return None

        exists = db.execute(
            text(
                "SELECT EXISTS ("
                "  SELECT 1 FROM information_schema.tables WHERE table_name = 'essay_anchors'"
                ")"
            )
        ).scalar()
        if not exists:
            return None

        # Batch único (3 embeddings em ~15ms): consulta combinada + tema isolado + texto isolado
        vecs = embed_texts([f"{tema}\n\n{texto}", tema, texto], is_query=True)
        query_vec, tema_vec, texto_vec = vecs[0], vecs[1], vecs[2]
        sim_tema_redacao = _cosine_similarity(tema_vec, texto_vec)
        vec_lit = format_vector_literal(query_vec)

        # Hybrid RAG — Canal 1: busca exata/lexical no MESMO TEMA (prioridade para ancoragem C2/C5)
        same_theme_rows = db.execute(
            text(
                """
                SELECT tema, texto, c1, c2, c3, c4, c5, score,
                       1 - (embedding <=> CAST(:qvec AS vector)) AS similarity
                FROM essay_anchors
                WHERE LOWER(TRIM(tema)) = LOWER(TRIM(:tema))
                  AND texto <> :texto_exato
                ORDER BY embedding <=> CAST(:qvec AS vector)
                LIMIT 30
                """
            ),
            {"qvec": vec_lit, "tema": tema, "texto_exato": texto},
        ).mappings().all()

        # Hybrid RAG — Canal 2: busca vetorial densa global (top-40)
        pool_k = max(k_neighbors, 40)
        rows = db.execute(
            text(
                """
                SELECT tema, texto, c1, c2, c3, c4, c5, score,
                       1 - (embedding <=> CAST(:qvec AS vector)) AS similarity
                FROM essay_anchors
                WHERE texto <> :texto_exato
                ORDER BY embedding <=> CAST(:qvec AS vector)
                LIMIT :k
                """
            ),
            {"qvec": vec_lit, "k": pool_k, "texto_exato": texto},
        ).mappings().all()

        if not rows and not same_theme_rows:
            return None

        # Prior k-NN usa preferencialmente vizinhos do mesmo tema quando há >= 5 exemplos
        prior_pool = same_theme_rows[:k_neighbors] if len(same_theme_rows) >= 5 else rows[:k_neighbors]
        weights = [max(0.05, float(r["similarity"])) for r in prior_pool]
        total_w = sum(weights)
        prior_comps = [
            _round_20(sum(float(r[f"c{i}"]) * w for r, w in zip(prior_pool, weights)) / total_w)
            for i in range(1, 6)
        ]
        prior_total = sum(prior_comps)

        # Âncoras estratificadas híbridas: prioriza mesmo tema por faixa, com fallback vetorial global
        def _pick_band(pred_fn: Any) -> Any:
            return next((r for r in same_theme_rows if pred_fn(int(r["score"]))), None) or next(
                (r for r in rows if pred_fn(int(r["score"]))), None
            )

        ancora_baixa = _pick_band(lambda s: s <= 480)
        ancora_media = _pick_band(lambda s: 520 <= s <= 720)
        ancora_alta = _pick_band(lambda s: s >= 800)

        selecionadas: list[tuple[str, Any]] = []
        for faixa, row in (("baixa", ancora_baixa), ("media", ancora_media), ("alta", ancora_alta)):
            if row is not None:
                selecionadas.append((faixa, row))
        fallback_rows = same_theme_rows or rows
        if len(selecionadas) < 2 and fallback_rows:
            selecionadas = [("proxima", fallback_rows[0])]
            if len(fallback_rows) > 1:
                selecionadas.append(("contraste", fallback_rows[1]))

        ancoras = [
            {
                "faixa": faixa,
                "mesmo_tema": r["tema"].strip().lower() == tema.strip().lower(),
                "tema": r["tema"],
                "score_humano": int(r["score"]),
                "notas_humanas_c1_c5": [int(r[f"c{i}"]) for i in range(1, 6)],
                "trecho_redacao": _extrair_amostra_ancora(r["texto"]),
            }
            for faixa, r in selecionadas
        ]

        return {
            "knn_prior_total": prior_total,
            "knn_prior_c1_c5": prior_comps,
            "vizinhos_consultados": len(prior_pool),
            "mesmo_tema_encontrados": len(same_theme_rows),
            "similaridade_tema_redacao": sim_tema_redacao,
            "ancoras_estratificadas": ancoras,
        }
    except Exception:
        logger.exception("Falha não-fatal ao consultar RAG pgvector; prosseguindo sem RAG.")
        return None
