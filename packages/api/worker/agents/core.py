import json
import logging
from typing import Any

from shared.schemas import AvaliacaoBancaCompleta, TriagemEvidencias

from .prompts import (
    PROMPT_ARBITRO,
    PROMPT_CORRETOR_UNICO,
    PROMPT_GATEKEEPER_EXTRATOR,
)
from .providers import llm_router

logger = logging.getLogger(__name__)

TEMP_CORRETOR_RIGOROSO = 0.15  # Corretor 1: mais determinístico e rigoroso
TEMP_CORRETOR_PADRAO = 0.30    # Corretor 2: padrão da banca
TEMP_ARBITRO = 0.10            # Árbitro: máxima consistência

PERSONAS = {
    "Corretor 1": (
        "Você é um corretor RIGOROSO e técnico do INEP. Aplique a matriz de referência com exatidão "
        "e não hesite em descontar pontos quando faltarem elementos ou houver desvios recorrentes."
    ),
    "Corretor 2": (
        "Você é um corretor EQUILIBRADO do INEP. Aplique a matriz oficial com justiça, avaliando "
        "proporcionalmente a qualidade global e a progressão argumentativa."
    ),
}


async def executar_triagem_e_evidencias_async(texto_redacao: str, tema: str) -> dict[str, Any]:
    """Estágio 1: Gatekeeper de anulação + extração factual de evidências (1 chamada)."""
    resultado = await llm_router.ainvoke_structured(
        PROMPT_GATEKEEPER_EXTRATOR,
        TriagemEvidencias,
        {"tema": tema, "redacao": texto_redacao},
        temperature=0.1,
    )
    return resultado.model_dump()


async def executar_avaliacao_corretor_async(
    id_corretor: str,
    texto_redacao: str,
    tema: str,
    evidencias: dict[str, Any],
) -> dict[str, Any]:
    """Estágio 2: Avalia todas as 5 competências em 1 única chamada estruturada."""
    persona = PERSONAS.get(id_corretor, PERSONAS["Corretor 2"])
    temperatura = TEMP_CORRETOR_RIGOROSO if id_corretor == "Corretor 1" else TEMP_CORRETOR_PADRAO

    resultado = await llm_router.ainvoke_structured(
        PROMPT_CORRETOR_UNICO,
        AvaliacaoBancaCompleta,
        {
            "instrucoes_persona": persona,
            "tema": tema,
            "evidencias_json": json.dumps(evidencias, ensure_ascii=False),
            "redacao": texto_redacao,
        },
        temperature=temperatura,
    )
    data = resultado.model_dump()
    data["competencias"].sort(key=lambda c: c["competencia"])
    data["nota_final"] = sum(c["nota"] for c in data["competencias"])
    data["id_corretor"] = id_corretor
    return data


async def executar_arbitragem_async(
    texto_redacao: str,
    tema: str,
    avaliacao_1: dict[str, Any],
    avaliacao_2: dict[str, Any],
) -> dict[str, Any]:
    """Estágio 4 (condicional): Árbitro contextual resolve discrepâncias entre Corretor 1 e 2."""
    resultado = await llm_router.ainvoke_structured(
        PROMPT_ARBITRO,
        AvaliacaoBancaCompleta,
        {
            "tema": tema,
            "redacao": texto_redacao,
            "avaliacao_1_json": json.dumps(avaliacao_1, ensure_ascii=False),
            "avaliacao_2_json": json.dumps(avaliacao_2, ensure_ascii=False),
        },
        temperature=TEMP_ARBITRO,
    )
    data = resultado.model_dump()
    data["competencias"].sort(key=lambda c: c["competencia"])
    data["nota_final"] = sum(c["nota"] for c in data["competencias"])
    data["id_corretor"] = "Arbitro"
    return data
