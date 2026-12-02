import asyncio
import json
import logging

from agents.core import (
    executar_arbitragem_async,
    executar_avaliacao_corretor_async,
    executar_triagem_e_evidencias_async,
)
from banca.rules import _criar_resultado_anulado, get_banca
from celery_app import celery_app
from sqlalchemy.orm import Session

from shared.models import Redacao, SessionLocal

logger = logging.getLogger(__name__)


async def _executar_banca_ou_cache(
    nome_corretor: str,
    cache_json: str | None,
    texto_redacao: str,
    tema: str,
    evidencias: dict,
):
    if cache_json:
        logger.info("Pulando %s (já existe).", nome_corretor)
        return json.loads(cache_json)
    logger.info("Executando %s...", nome_corretor)
    return await executar_avaliacao_corretor_async(nome_corretor, texto_redacao, tema, evidencias)


async def _fluxo_correcao_async(
    redacao_id: int,
    correcao_1_json: str | None = None,
    correcao_2_json: str | None = None,
    correcao_supervisor_json: str | None = None,
):
    from shared.schemas import RedacaoStatusEnum

    db: Session = SessionLocal()
    redacao = None
    banca = get_banca("enem")
    try:
        redacao = db.query(Redacao).filter(Redacao.id == redacao_id).first()
        if not redacao:
            logger.error("Redação com ID %s não encontrada.", redacao_id)
            return

        logger.info("Iniciando correção da redação ID: %s", redacao_id)
        redacao.status = RedacaoStatusEnum.PROCESSANDO
        db.commit()

        # Estágio 0: Check determinístico (0 tokens)
        motivo_det = banca.verificar_anulacao_deterministica(redacao.texto_redacao)
        if motivo_det:
            redacao.resultado_json = _criar_resultado_anulado(motivo_det)
            redacao.status = RedacaoStatusEnum.CONCLUIDO
            db.commit()
            logger.info("Redação ID %s anulada deterministicamente: %s", redacao_id, motivo_det)
            return

        # Estágio 1: Gatekeeper + Extração de Evidências (1 chamada)
        triagem = await executar_triagem_e_evidencias_async(redacao.texto_redacao, redacao.tema)
        if triagem.get("fuga_total_tema") or triagem.get("nao_dissertativo"):
            motivo = triagem.get("motivo_anulacao") or "Fuga total ao tema ou texto não dissertativo."
            redacao.resultado_json = _criar_resultado_anulado(motivo)
            redacao.status = RedacaoStatusEnum.CONCLUIDO
            db.commit()
            logger.info("Redação ID %s anulada no Gatekeeper: %s", redacao_id, motivo)
            return

        # Estágio 2: Banca paralela (2 chamadas únicas)
        c1, c2 = await asyncio.gather(
            _executar_banca_ou_cache("Corretor 1", correcao_1_json, redacao.texto_redacao, redacao.tema, triagem),
            _executar_banca_ou_cache("Corretor 2", correcao_2_json, redacao.texto_redacao, redacao.tema, triagem),
        )

        # Estágio 3 & 4: Consolidação ENEM ou Árbitro Contextual (0 ou 1 chamada)
        if not banca.verificar_discrepancia(c1, c2):
            resultado_final = banca.consolidar(c1, c2, triagem)
        else:
            arbitro = (
                json.loads(correcao_supervisor_json)
                if correcao_supervisor_json
                else await executar_arbitragem_async(redacao.texto_redacao, redacao.tema, c1, c2)
            )
            resultado_final = banca.aplicar_arbitragem(c1, c2, arbitro, triagem)

        redacao.resultado_json = resultado_final
        redacao.status = RedacaoStatusEnum.CONCLUIDO
        db.commit()
        logger.info("Correção da redação ID: %s finalizada com sucesso.", redacao_id)

    except Exception:
        db.rollback()
        logger.exception("Erro fatal na Task ao corrigir redação ID %s", redacao_id)
        if redacao:
            redacao.status = RedacaoStatusEnum.ERRO
            try:
                db.commit()
            except Exception:
                logger.exception("Falha ao persistir status de erro para redação ID %s.", redacao_id)
    finally:
        db.close()


@celery_app.task(name="correct_essay", bind=True)
def correct_essay(
    self,
    redacao_id: int,
    correcao_1_json: str | None = None,
    correcao_2_json: str | None = None,
    correcao_supervisor_json: str | None = None,
):
    """Ponto de entrada orquestrado para a tarefa de correção em background."""
    asyncio.run(
        _fluxo_correcao_async(
            redacao_id,
            correcao_1_json,
            correcao_2_json,
            correcao_supervisor_json,
        )
    )
