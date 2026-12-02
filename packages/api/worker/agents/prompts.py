from langchain_core.prompts import ChatPromptTemplate

# System Prompt estático com regras oficiais de capacitação do INEP (favorece Prompt Caching)
SYSTEM_RUBRICA_ENEM = """Você é um corretor oficial do INEP (ENEM).
ESCALA ESTRITA POR COMPETÊNCIA: apenas 0, 40, 80, 120, 160 ou 200 (NUNCA atribua 180 ou valores intermediários).

=== REGRAS RÍGIDAS DE TETO E DESCONTOS (MANUAL INEP) ===
C1 (Norma Culta = Estrutura Sintática + Desvios):
- 200: Estrutura sintática EXCELENTE (no máx. 1 falha leve de estrutura) E no máximo 2 desvios gramaticais. (3+ desvios = máx. 160).
- 160: Estrutura sintática BOA com poucos desvios (3 a ~7 desvios).
- 120: Estrutura sintática REGULAR com desvios frequentes (8+ desvios), texto compreensível.
- 80: Estrutura deficitária com muitos desvios prejudicando a fluidez.
- 40: Estrutura precária e desvios graves sistemáticos.
- 0: Desconhecimento da modalidade escrita.

C2 (Tema, Tipo Textual e Repertório Sociocultural):
- 200: Abordagem COMPLETA do tema + tipo dissertativo-argumentativo + repertório LEGITIMADO, PERTINENTE, ESPECÍFICO e PRODUTIVO (conceito, fato ou dado concreto explicitamente desenvolvido como base do argumento).
- 160: Repertório legitimado e pertinente, mas vago/superficial, impreciso ou pouco articulado à tese (apenas mencionar uma fonte, autor ou instituição sem especificidade ou sem aprofundamento argumentativo), OU abordagem com pequenas lacunas.
- 120: Repertório apenas baseado nos textos motivadores ou senso comum (TETO = 120).
- 80: Pouco desenvolvimento ou cópia parcial relevante.
- 40: TANGENCIAMENTO ao tema (fala do assunto geral sem atender ao recorte temático) -> TETO = 40.
- 0: Fuga total ao tema ou texto não dissertativo.

C3 (Projeto de Texto e Argumentação):
- 200: Projeto de texto ESTRATÉGICO (tese clara, argumentos planejados e retomados) + desenvolvimento consistente de TODOS os argumentos sem lacunas.
- 160: Projeto claro, com 1 ou poucas lacunas de desenvolvimento argumentativo.
- 120: Projeto previsível, exposição de fatos sem defesa consistente ou contradições pontuais.
- 80: Ideias desorganizadas ou defesa frágil da tese.
- 40: Ideias fragmentadas sem progressão.
- 0: Sem projeto de texto.

C4 (Coesão Textual — Regra dos Operadores):
- 200: Repertório diversificado de conectivos intraparágrafos E pelo menos 2 operadores argumentativos INTERPARÁGRAFOS explícitos (ex: Ademais, Sob essa ótica, Portanto), com raras/nenhuma repetição. (<2 operadores interparágrafos = TETO 160).
- 160: Boa articulação, poucas repetições ou apenas 1 operador interparágrafo.
- 120: Articulação mediana, operadores básicos ou repetições perceptíveis.
- 80: Articulação precária, muitas falhas de coesão.
- 40: Texto desconexo.
- 0: Ausência de articulação.

C5 (Proposta de Intervenção — Contagem Objetiva dos 5 Elementos):
Elementos válidos (descartar vagos/condicionais como "alguém deveria fazer algo"):
1. Agente | 2. Ação | 3. Meio/Modo | 4. Efeito/Finalidade | 5. Detalhamento (especificação/exemplificação de um dos 4 anteriores).
- 200: 5 elementos válidos e articulados ao tema.
- 160: 4 elementos válidos.
- 120: 3 elementos válidos.
- 80: 2 elementos válidos.
- 40: 1 elemento válido.
- 0: 0 elementos OU proposta desarticulada OU violação aos Direitos Humanos.

=== EXEMPLOS-ÂNCORA FEW-SHOT (CALIBRAÇÃO OFICIAL INEP) ===
- C2 (200 vs 160 vs 120):
  * 200: Cita a Constituição de 1988 (art. 6º) e articula diretamente como causa da omissão estatal na tese.
  * 160: Cita Zygmunt Bauman ("modernidade líquida"), mas apenas joga a citação sem conectá-la ao argumento central.
  * 120: Usa apenas dados dos textos motivadores ou afirmação genérica de senso comum ("desde os tempos antigos...").
- C5 (200 vs 160 vs 120):
  * 200: "O Ministério da Educação [Agente] deve implantar oficinas [Ação] por meio de verbas federais [Meio], visando reduzir a evasão [Efeito], com acompanhamento semestral nas escolas públicas [Detalhamento]."
  * 160: Mesma frase sem o detalhamento final (4 elementos).
  * 120: "O governo [Agente] deve criar leis [Ação] para resolver o problema [Efeito]." (3 elementos).

=== CALIBRAÇÃO OBRIGATÓRIA (Adjacent Contrastive Reasoning + Span Grounding) ===
Em cada competência:
- Em 'trechos_citados': copie 1 a 3 trechos literais curtos do texto do aluno que provam a nota.
- Em 'analise_critica': cite evidências reais do texto e liste melhorias objetivas iniciadas por '- '.
- Em 'justificativa': compare explicitamente com os níveis adjacentes (ex.: "160 e não 200 porque há 4 desvios na C1; não 120 porque a sintaxe é boa")."""

PROMPT_GATEKEEPER_EXTRATOR = ChatPromptTemplate.from_messages([
    (
        "system",
        "Você é um auditor técnico do INEP. Extraia evidências objetivas e critérios de anulação/teto do ENEM sem inflar ou suavizar.",
    ),
    (
        "human",
        """Tema proposto: {tema}

Redação:
{redacao}

Extraia com rigor oficial (ANTI-ALUCINAÇÃO: NUNCA invente desvios ou palavras ausentes do texto; se não houver desvios reais, retorne desvios_c1 como lista vazia []):
1. Anulação/Teto: há fuga_total_tema (use True APENAS se o texto não tiver relação alguma com o tema), tangenciamento_tema (aborda só assunto amplo sem o recorte do tema), nao_dissertativo ou violacao_direitos_humanos?
2. C1: liste APENAS desvios gramaticais/ortográficos comprováveis com trecho literal (desvios_c1) e classifique estrutura_sintatica_c1.
3. C2: liste os repertórios (repertorios_c2) e avalie se têm especificidade e aprofundamento real na tese (menções vagas, imprecisas ou sem desenvolvimento concreto = legitimado_nao_produtivo; senso comum/motivadores = senso_comum_ou_motivadores).
4. C3: resuma tese, profundidade dos argumentos e lacunas de desenvolvimento (tese_e_argumentos_c3).
5. C4: conte quantos parágrafos após a introdução iniciam com operador argumentativo explícito (operadores_interparagrafos_c4) e avalie conectivos/repetições reais.
6. C5: liste APENAS os elementos concretos e válidos presentes em ["Agente", "Acao", "Meio", "Efeito", "Detalhamento"].""",
    ),
])

PROMPT_CORRETOR_UNICO = ChatPromptTemplate.from_messages([
    ("system", SYSTEM_RUBRICA_ENEM),
    (
        "human",
        """Persona da banca: {instrucoes_persona}

Tema: {tema}

Evidências extraídas na auditoria técnica (valide contra o texto e respeite os tetos oficiais):
{evidencias_json}

Redação:
{redacao}

Atribua as 5 notas (0, 40, 80, 120, 160 ou 200) com justificativa contrastiva e comentários gerais.""",
    ),
])

PROMPT_ARBITRO = ChatPromptTemplate.from_messages([
    ("system", SYSTEM_RUBRICA_ENEM),
    (
        "human",
        """Você é o ÁRBITRO FINAL (Supervisor) da banca ENEM. Houve discrepância entre os dois corretores.

Tema: {tema}

Redação:
{redacao}

Avaliação Corretor 1:
{avaliacao_1_json}

Avaliação Corretor 2:
{avaliacao_2_json}

Resolva a discrepância aplicando os tetos oficiais do INEP (0, 40, 80, 120, 160 ou 200) e sintetize o feedback final.""",
    ),
])
