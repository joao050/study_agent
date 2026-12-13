"""Modelos de dados Pydantic para a trilha pedagógica, tópicos e avaliações."""

from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional
from uuid import uuid4

from pydantic import BaseModel, Field


class TopicStatus(str, Enum):
    """Estado de progresso de um tópico na trilha."""
    LOCKED = "locked"           # Bloqueado por haver pré-requisitos pendentes
    AVAILABLE = "available"     # Desbloqueado e pronto para estudo
    IN_PROGRESS = "in_progress" # Sessão iniciada, ainda sem domínio consolidado
    MASTERED = "mastered"       # Concluído com nota de domínio atingida (>= 70%)


class ExplanationStyle(str, Enum):
    """Estilo pedagógico adotado pelo tutor durante a explicação."""
    FEYNMAN = "feynman"         # Analogias simples, linguagem do cotidiano, foco no conceito nuclear
    TECHNICAL = "technical"     # Rigor formal, terminologia exata e detalhes de baixo nível
    PRACTICAL = "practical"     # Foco 'mão na massa', exemplos práticos de código e casos de uso reais
    GUIDED_LAB = "guided_lab"   # Laboratório guiado passo a passo com missões e checkpoints práticos


class LabMission(BaseModel):
    """Passo prático executável (missão) dentro de um laboratório guiado."""
    step_number: int = Field(ge=1, description="Número sequencial da missão prática")
    title: str = Field(description="Título curto e acionável da missão")
    instruction: str = Field(description="Instrução didática do que fazer e o porquê deste passo")
    command_or_code: str = Field(
        description="Comando de terminal ou trecho de código exato para o aluno executar"
    )
    expected_outcome: str = Field(
        description="O que deve aparecer ou acontecer se o passo funcionar (checkpoint)"
    )
    verification_hint: Optional[str] = Field(
        default=None,
        description="Dica rápida de verificação ou alerta de armadilha comum no ambiente",
    )


class GuidedLab(BaseModel):
    """Roteiro completo de laboratório prático guiado com scaffolding progressivo."""
    topic_id: str = Field(description="ID do tópico associado")
    intro_brief: str = Field(
        description="Breve contextualização conceitual antes de iniciar a prática"
    )
    prerequisites_check: Optional[str] = Field(
        default=None,
        description="Checagem rápida de ambiente ou ferramenta antes da Missão 1",
    )
    missions: List[LabMission] = Field(
        min_length=1,
        description="Sequência ordenada de missões práticas passo a passo",
    )


class ErrorDebugResolution(BaseModel):
    """Diagnóstico pedagógico estruturado para erros de execução ou stack traces."""
    error_summary: str = Field(
        description="Tradução didática e direta do que a mensagem de erro significa"
    )
    root_cause: str = Field(
        description="Explicação clara da causa raiz no ambiente, comando ou código do aluno"
    )
    fix_instructions: List[str] = Field(
        min_length=1,
        description="Passos objetivos e ordenados para corrigir o problema imediatamente",
    )
    corrected_command_or_code: str = Field(
        description="Comando ou trecho de código corrigido pronto para testar"
    )
    prevention_tip: Optional[str] = Field(
        default=None,
        description="Dica prática para reconhecer ou evitar esse erro no futuro",
    )


class ActiveRecallQuestion(BaseModel):
    """Pergunta formulada para checagem ativa de absorção (Active Recall)."""
    id: str = Field(default_factory=lambda: str(uuid4())[:8])
    question: str = Field(description="Pergunta aberta para testar raciocínio e retenção")
    expected_concepts: List[str] = Field(
        default_factory=list,
        description="Conceitos-chave que uma resposta exemplar deve contemplar"
    )
    hint: Optional[str] = Field(
        default=None,
        description="Dica sutil caso o estudante encontre dificuldades"
    )


class ActiveRecallEvaluation(BaseModel):
    """Resultado da correção de uma resposta de Active Recall pelo avaliador."""
    question_id: str
    student_answer: str
    score: float = Field(ge=0.0, le=100.0, description="Nota de 0 a 100")
    understood_concepts: List[str] = Field(
        default_factory=list,
        description="Pontos e ideias que o aluno demonstrou dominar bem"
    )
    missing_or_confused_concepts: List[str] = Field(
        default_factory=list,
        description="Lacunas conceituais ou equívocos identificados"
    )
    feedback: str = Field(description="Retorno pedagógico construtivo")
    is_passing: bool = Field(
        description="True se o estudante atingiu a nota mínima para progredir"
    )


class RecallRecord(BaseModel):
    """Registro histórico de uma pergunta e resposta de Active Recall para revisão e exportação."""
    question: str = Field(description="Pergunta aberta formulada na sessão")
    student_answer: str = Field(default="", description="Resposta fornecida pelo estudante")
    expected_concepts: List[str] = Field(
        default_factory=list,
        description="Conceitos-chave esperados como referência",
    )
    feedback: str = Field(default="", description="Comentário avaliativo do professor")
    score: float = Field(default=0.0, ge=0.0, le=100.0, description="Nota obtida (0 a 100)")
    recorded_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Topic(BaseModel):
    """Unidade atômica de aprendizado dentro de uma trilha."""
    id: str = Field(description="Identificador único (ex: 'mod1_topico01' ou uuid)")
    title: str = Field(description="Título direto e claro do tópico")
    description: str = Field(description="Breve síntese do que será aprendido")
    estimated_minutes: int = Field(
        default=30,
        ge=5,
        description="Tempo estimado em minutos para absorver e praticar"
    )
    prerequisites: List[str] = Field(
        default_factory=list,
        description="Lista de IDs de tópicos que devem ser dominados antes deste"
    )
    status: TopicStatus = Field(
        default=TopicStatus.LOCKED,
        description="Estado atual do tópico na trilha"
    )
    mastery_score: float = Field(
        default=0.0,
        ge=0.0,
        le=100.0,
        description="Nota de retenção atual (0 a 100)"
    )
    review_count: int = Field(
        default=0,
        ge=0,
        description="Quantas vezes o tópico foi revisado ou testado"
    )
    last_reviewed_at: Optional[datetime] = None
    key_takeaways: List[str] = Field(
        default_factory=list,
        description="Pontos centrais e resumos salvos após as sessões"
    )
    completed_lab_steps: int = Field(
        default=0,
        ge=0,
        description="Quantidade de missões práticas concluídas no laboratório guiado",
    )
    total_lab_missions: int = Field(
        default=0,
        ge=0,
        description="Total de missões do laboratório guiado gerado para este tópico",
    )
    rewarded_lab_steps: int = Field(
        default=0,
        ge=0,
        description="Quantidade de missões práticas deste tópico que já concederam XP",
    )
    used_debug_assistant: bool = Field(
        default=False,
        description="Indica se o assistente de debugging foi acionado durante este tópico",
    )
    mastery_xp_awarded: bool = Field(
        default=False,
        description="Indica se o XP base (+100) de primeiro domínio já foi concedido",
    )
    excellence_xp_awarded: bool = Field(
        default=False,
        description="Indica se o bônus de excelência (+25 por nota >= 90%) já foi concedido",
    )
    rewarded_depth_bonus_xp: int = Field(
        default=0,
        ge=0,
        description="Total acumulado de XP bônus multi-método (4 pilares) já creditado neste tópico",
    )
    easiness_factor: float = Field(
        default=2.5,
        ge=1.3,
        le=5.0,
        description="Fator de facilidade (EF) do algoritmo SM-2 de repetição espaçada",
    )
    interval_days: int = Field(
        default=0,
        ge=0,
        description="Intervalo atual em dias até a próxima revisão espaçada",
    )
    srs_repetitions: int = Field(
        default=0,
        ge=0,
        description="Quantidade de revisões espaçadas consecutivas aprovadas (SM-2)",
    )
    next_review_at: Optional[datetime] = Field(
        default=None,
        description="Data/hora agendada para a próxima revisão espaçada (UTC)",
    )
    recall_history: List[RecallRecord] = Field(
        default_factory=list,
        description="Histórico de avaliações de Active Recall realizadas neste tópico",
    )
    cached_explanations: Dict[str, str] = Field(
        default_factory=dict,
        description="Cache persistente de aulas Markdown geradas por estilo pedagógico",
    )
    studied_styles: List[str] = Field(
        default_factory=list,
        description="Ordem cronológica sem duplicatas dos métodos pedagógicos visitados neste tópico",
    )
    cached_guided_lab: Optional[GuidedLab] = Field(
        default=None,
        description="Cache persistente do roteiro de Laboratório Guiado gerado para este tópico",
    )

    def _register_visited_style(self, style_key: str) -> None:
        """Registra a visita ao método preservando a ordem cronológica sem duplicatas."""
        if style_key not in self.studied_styles:
            self.studied_styles.append(style_key)

    def record_explanation(self, style: ExplanationStyle, content: str) -> None:
        """Armazena ou atualiza a aula de um estilo pedagógico e registra sua visita."""
        style_key = style.value if isinstance(style, ExplanationStyle) else str(style)
        self.cached_explanations[style_key] = content
        self._register_visited_style(style_key)

    def record_guided_lab(self, lab: GuidedLab) -> None:
        """Armazena ou atualiza o roteiro de Laboratório Guiado e registra sua visita."""
        self.cached_guided_lab = lab
        self._register_visited_style(ExplanationStyle.GUIDED_LAB.value)

    def get_completed_study_pillars(self) -> List[str]:
        """
        Retorna os pilares de estudo efetivamente cumpridos neste tópico (até 4):
        - Textuais ('feynman', 'technical', 'practical'): aula gerada/estudada;
        - Prático ('guided_lab'): exige ao menos 1 missão prática concluída (anti-farming).
        """
        text_pillars = {
            ExplanationStyle.FEYNMAN.value,
            ExplanationStyle.TECHNICAL.value,
            ExplanationStyle.PRACTICAL.value,
        }
        eligible = set()
        for style_key in text_pillars:
            if style_key in self.cached_explanations or style_key in self.studied_styles:
                eligible.add(style_key)
        if self.completed_lab_steps >= 1:
            eligible.add(ExplanationStyle.GUIDED_LAB.value)

        ordered: List[str] = [s for s in self.studied_styles if s in eligible]
        canonical_order = (
            ExplanationStyle.FEYNMAN.value,
            ExplanationStyle.TECHNICAL.value,
            ExplanationStyle.PRACTICAL.value,
            ExplanationStyle.GUIDED_LAB.value,
        )
        for pillar in canonical_order:
            if pillar in eligible and pillar not in ordered:
                ordered.append(pillar)
        return ordered


class Curriculum(BaseModel):
    """Trilha completa de aprendizado personalizada para o estudante."""
    id: str = Field(default_factory=lambda: str(uuid4()))
    student_id: str = Field(description="ID do estudante proprietário desta trilha")
    subject: str = Field(description="Assunto geral da trilha")
    overview: str = Field(description="Descrição panorâmica do percurso de aprendizado")
    topics: List[Topic] = Field(
        default_factory=list,
        description="Lista ordenada de tópicos a serem cursados"
    )
    goal_label: Optional[str] = Field(
        default=None,
        description="Descrição personalizada da meta com prazo desta trilha",
    )
    target_days: Optional[int] = Field(
        default=None,
        ge=1,
        le=3650,
        description="Prazo alvo em dias corridos para concluir a trilha",
    )
    goal_created_at: Optional[datetime] = Field(
        default=None,
        description="Momento em que a meta com prazo foi definida",
    )
    deadline_at: Optional[datetime] = Field(
        default=None,
        description="Data/hora limite calculada para cumprimento da meta",
    )
    goal_completed_at: Optional[datetime] = Field(
        default=None,
        description="Data/hora em que todos os tópicos da trilha foram dominados",
    )
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    def get_topic(self, topic_id: str) -> Optional[Topic]:
        """Recupera um tópico pelo seu identificador."""
        for topic in self.topics:
            if topic.id == topic_id:
                return topic
        return None

    def update_topic_statuses(self) -> None:
        """
        Atualiza automaticamente o status de cada tópico com base nos pré-requisitos:
        - Se não tiver pré-requisitos ou todos estiverem MASTERED, e o tópico estiver LOCKED,
          torna-o AVAILABLE.
        """
        mastered_ids = {t.id for t in self.topics if t.status == TopicStatus.MASTERED}
        for topic in self.topics:
            if topic.status == TopicStatus.LOCKED:
                if not topic.prerequisites or all(prereq in mastered_ids for prereq in topic.prerequisites):
                    topic.status = TopicStatus.AVAILABLE

    def calculate_overall_progress(self) -> float:
        """Calcula o percentual (0.0 a 100.0) de tópicos dominados na trilha."""
        if not self.topics:
            return 0.0
        mastered_count = sum(1 for t in self.topics if t.status == TopicStatus.MASTERED)
        return round((mastered_count / len(self.topics)) * 100.0, 2)
