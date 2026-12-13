"""Testes automatizados de integração para a Interface Web FastAPI (tests/test_web.py)."""

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
import subprocess
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from study_agent.core.diagnostician import DiagnosticReport
from study_agent.core.exporter import StudyExporter
from study_agent.core.llm_client import LLMAuthenticationError, LLMClient, LLMConnectionError
from study_agent.core.teacher import GuidedLabPayload, KeyTakeawaysPayload, Teacher
from study_agent.models.curriculum import (
    ActiveRecallEvaluation,
    ActiveRecallQuestion,
    Curriculum,
    ErrorDebugResolution,
    GuidedLab,
    LabMission,
    Topic,
    TopicStatus,
)
from study_agent.models.student import (
    DiagnosticQuestion,
    KnowledgeLevel,
    StudentProfile,
)
from study_agent.storage.session_store import SessionStore
from study_agent.web.app import create_app


@pytest.fixture
def temp_store(tmp_path) -> SessionStore:
    return SessionStore(base_dir=tmp_path / "data")


@pytest.fixture
def mock_services():
    teacher = MagicMock()
    evaluator = MagicMock()
    diag = MagicMock()
    curr_gen = MagicMock()
    return {
        "teacher": teacher,
        "evaluator": evaluator,
        "diag": diag,
        "curr_gen": curr_gen,
    }


@pytest.fixture
def web_client(temp_store: SessionStore, mock_services, tmp_path) -> TestClient:
    exporter = StudyExporter(base_dir=tmp_path / "exports")
    app = create_app(
        store_factory=lambda: temp_store,
        teacher_factory=lambda: mock_services["teacher"],
        evaluator_factory=lambda: mock_services["evaluator"],
        diagnostician_factory=lambda: mock_services["diag"],
        curriculum_gen_factory=lambda: mock_services["curr_gen"],
        exporter_factory=lambda: exporter,
    )
    return TestClient(app)


def test_spa_index_static_assets_and_health(web_client: TestClient):
    """Verifica entrega do HTML principal, arquivos estáticos e health check."""
    res_html = web_client.get("/")
    assert res_html.status_code == 200
    assert "AI Study Agent" in res_html.text
    assert "/static/app.js" in res_html.text
    assert "btn-regenerate-lesson" in res_html.text
    assert "depth-progression-card" in res_html.text

    res_js = web_client.get("/static/app.js")
    assert res_js.status_code == 200
    assert "initApp" in res_js.text
    assert "loadTopicExplanation" in res_js.text
    assert "renderDepthProgressionCard" in res_js.text

    res_css = web_client.get("/static/styles.css")
    assert res_css.status_code == 200

    res_health = web_client.get("/api/health")
    assert res_health.status_code == 200
    assert res_health.json()["status"] == "ok"


def test_dashboard_empty_and_full_onboarding_shared_with_cli_store(
    web_client: TestClient,
    temp_store: SessionStore,
    mock_services,
):
    """Testa dashboard vazio e criação de trilha via Web persistindo no mesmo SessionStore da CLI."""
    empty_dash = web_client.get("/api/dashboard").json()
    assert empty_dash["has_active_session"] is False
    assert len(empty_dash["badges"]) == 18

    q_list = [
        DiagnosticQuestion(id="q1", question="O que é FastAPI?", topic_focus="Intro", difficulty=KnowledgeLevel.BEGINNER),
        DiagnosticQuestion(id="q2", question="O que faz Depends?", topic_focus="DI", difficulty=KnowledgeLevel.INTERMEDIATE),
        DiagnosticQuestion(id="q3", question="Como funciona ASGI?", topic_focus="Async", difficulty=KnowledgeLevel.ADVANCED),
    ]
    mock_services["diag"].generate_questions.return_value = q_list
    mock_services["diag"].evaluate_answers.return_value = DiagnosticReport(
        target_subject="FastAPI",
        assessed_level=KnowledgeLevel.INTERMEDIATE,
        overall_score=72.0,
        answers=[],
        summary_feedback="Boa base assíncrona.",
        strengths=["Rotas"],
        learning_gaps=[" Lifespan"],
    )

    def _fake_gen(student_profile: StudentProfile, diagnostic_report=None):
        c = Curriculum(
            id="curr_web_1",
            student_id=student_profile.id,
            subject=student_profile.target_subject,
            overview="Trilha Web FastAPI",
            topics=[
                Topic(id="t1", title='Rotas "Async"', description="Endpoints", status=TopicStatus.AVAILABLE),
                Topic(id="t2", title="Depends", description="DI", status=TopicStatus.LOCKED, prerequisites=["t1"]),
            ],
        )
        return c

    mock_services["curr_gen"].generate.side_effect = _fake_gen

    res_q = web_client.post("/api/onboarding/questions", json={"target_subject": "FastAPI"})
    assert res_q.status_code == 200
    assert len(res_q.json()["questions"]) == 3

    res_done = web_client.post(
        "/api/onboarding/complete",
        json={
            "name": "Beatriz",
            "target_subject": "FastAPI",
            "target_level": "advanced",
            "pace": "regular",
            "daily_available_minutes": 45,
            "questions": [q.model_dump(mode="json") for q in q_list],
            "answers": ["Framework web", "Injeta dependências", "Protocolo async"],
            "target_days": 7,
            "goal_label": "Sprint API",
        },
    )
    assert res_done.status_code == 200
    body = res_done.json()
    assert body["dashboard"]["has_active_session"] is True
    assert body["dashboard"]["goal_status"]["target_days"] == 7
    assert "flowchart TD" in body["dashboard"]["mermaid_code"]

    # Confirma compartilhamento direto com SessionStore usado pela CLI
    cli_student, cli_curr = temp_store.load_active_session()
    assert cli_student is not None and cli_student.name == "Beatriz"
    assert cli_student.has_badge("adquirindo_conhecimento")
    assert cli_curr is not None and cli_curr.goal_label == "Sprint API"


def test_study_lab_debug_recall_srs_goal_and_export_flow(
    web_client: TestClient,
    temp_store: SessionStore,
    mock_services,
):
    """Exercita o ciclo completo na Web: aula, lab (+XP), debug, Active Recall, fila SRS, metas e export."""
    student = StudentProfile(id="s1", name="Helena", target_subject="Docker")
    curr = Curriculum(
        id="c1",
        student_id="s1",
        subject="Docker",
        overview="Containers na prática",
        topics=[
            Topic(id="t1", title="Imagens", description="Camadas", status=TopicStatus.AVAILABLE),
            Topic(id="t2", title="Volumes", description="Dados", status=TopicStatus.LOCKED, prerequisites=["t1"]),
        ],
    )
    temp_store.save_student(student)
    temp_store.save_curriculum(curr)
    temp_store.set_current_session(student.id, curr.id)

    # Tópico bloqueado deve retornar 400
    res_locked = web_client.post("/api/study/explain", json={"topic_id": "t2", "style": "feynman"})
    assert res_locked.status_code == 400

    # 1. Explicação + Takeaways
    mock_services["teacher"].explain_topic.return_value = "## Imagens Docker\nCamadas imutáveis."
    mock_services["teacher"].summarize_key_takeaways.return_value = ["UnionFS", "Cache de build"]
    res_exp = web_client.post("/api/study/explain", json={"topic_id": "t1", "style": "feynman"})
    assert res_exp.status_code == 200
    assert res_exp.json()["key_takeaways"] == ["UnionFS", "Cache de build"]

    # 2. Tira-dúvidas
    mock_services["teacher"].answer_doubt.return_value = "Cada instrução RUN cria uma nova camada."
    res_doubt = web_client.post("/api/study/doubt", json={"topic_id": "t1", "question": "O que cria camadas?"})
    assert res_doubt.status_code == 200
    assert "camada" in res_doubt.json()["answer"]

    # 3. Laboratório Guiado + Checkpoints (+15 XP por missão inédita)
    mock_services["teacher"].generate_guided_lab.return_value = GuidedLab(
        topic_id="t1",
        intro_brief="Vamos inspecionar imagens.",
        missions=[
            LabMission(
                step_number=1,
                title="Baixar alpine",
                instruction="Faça pull da imagem",
                command_or_code="docker pull alpine",
                expected_outcome="Download concluído",
            )
        ],
    )
    res_lab = web_client.post("/api/study/lab", json={"topic_id": "t1"})
    assert res_lab.status_code == 200

    res_chk = web_client.post("/api/study/lab/checkpoint", json={"topic_id": "t1", "step_number": 1})
    assert res_chk.status_code == 200
    assert res_chk.json()["event"]["xp_gained"] == 15

    # Repetir o mesmo checkpoint não farma XP
    res_chk_dup = web_client.post("/api/study/lab/checkpoint", json={"topic_id": "t1", "step_number": 1})
    assert res_chk_dup.json()["event"]["xp_gained"] == 0

    # 4. Debugging de erro real
    mock_services["teacher"].debug_error.return_value = ErrorDebugResolution(
        error_summary="Daemon desligado.",
        root_cause="Serviço parado.",
        fix_instructions=["Inicie o Docker Desktop"],
        corrected_command_or_code="docker info",
    )
    res_dbg = web_client.post(
        "/api/study/debug",
        json={"topic_id": "t1", "command_attempted": "docker ps", "error_output": "Cannot connect to daemon"},
    )
    assert res_dbg.status_code == 200
    assert res_dbg.json()["resolution"]["corrected_command_or_code"] == "docker info"

    # 5. Active Recall (96% -> +100 + 25 = 125 XP, desbloqueia t2 e conquistas)
    q_obj = ActiveRecallQuestion(id="qr1", question="Como funciona o cache de camadas?", expected_concepts=["Ordem"])
    mock_services["evaluator"].generate_active_recall_question.return_value = q_obj
    mock_services["evaluator"].evaluate_active_recall.return_value = ActiveRecallEvaluation(
        question_id="qr1",
        student_answer="Reaproveita camadas inalteradas.",
        score=96.0,
        understood_concepts=["Cache"],
        missing_or_confused_concepts=[],
        feedback="Impecável!",
        is_passing=True,
    )
    # Usa o método real de update_topic_mastery para validar integração ponta a ponta
    from study_agent.core.evaluator import Evaluator as RealEvaluator

    mock_services["evaluator"].update_topic_mastery.side_effect = RealEvaluator(
        llm_client=MagicMock()
    ).update_topic_mastery

    res_rq = web_client.post("/api/study/recall/question", json={"topic_id": "t1"})
    assert res_rq.status_code == 200

    res_reval = web_client.post(
        "/api/study/recall/evaluate",
        json={
            "topic_id": "t1",
            "question": res_rq.json()["question"],
            "student_answer": "Reaproveita camadas inalteradas.",
        },
    )
    assert res_reval.status_code == 200
    reval_data = res_reval.json()
    assert reval_data["event"]["xp_gained"] == 145  # 100 domínio + 25 excelência + 20 bônus (Feynman + Lab concluído)
    assert reval_data["dashboard"]["student"]["xp"] == 160  # 15 lab checkpoint + 145 recall
    t2_after = next(t for t in reval_data["dashboard"]["curriculum"]["topics"] if t["id"] == "t2")
    assert t2_after["status"] == "available"

    unlocked_ids = {b["id"] for b in reval_data["dashboard"]["badges"] if b["unlocked"]}
    assert {"primeiro_dominio", "maestria_impecavel", "mao_na_massa", "cacador_de_bugs"}.issubset(unlocked_ids)

    # 6. Revisão Espaçada (SRS): força vencimento de t1 e revisa com 0 XP
    reloaded_curr = temp_store.load_curriculum(curr.id)
    assert reloaded_curr is not None
    reloaded_curr.topics[0].next_review_at = datetime.now(timezone.utc) - timedelta(hours=1)
    temp_store.save_curriculum(reloaded_curr)

    res_srs_q = web_client.post("/api/srs/question", json={"topic_id": "t1"})
    assert res_srs_q.status_code == 200

    res_srs_eval = web_client.post(
        "/api/srs/evaluate",
        json={
            "topic_id": "t1",
            "question": res_srs_q.json()["question"],
            "student_answer": "Camadas imutáveis empilhadas.",
        },
    )
    assert res_srs_eval.status_code == 200
    assert res_srs_eval.json()["event"]["xp_gained"] == 0
    assert res_srs_eval.json()["srs_result"]["is_retained"] is True

    # 7. Definir e remover Meta via Web
    res_goal = web_client.post("/api/goal", json={"target_days": 5, "goal_label": "Meta Web"})
    assert res_goal.status_code == 200
    assert res_goal.json()["goal_status"]["goal_label"] == "Meta Web"

    res_del_goal = web_client.delete("/api/goal")
    assert res_del_goal.status_code == 200
    assert res_del_goal.json()["goal_status"]["has_goal"] is False

    # 8. Exportação Markdown & Anki via Web
    res_export = web_client.post("/api/export", json={"format": "both", "include_in_progress": False})
    assert res_export.status_code == 200
    exp_json = res_export.json()
    assert exp_json["topics_exported"] == 1
    assert "#separator:tab" in exp_json["anki_content"]
    assert "Imagens" in exp_json["markdown_content"]


def test_web_llm_exception_handlers_return_friendly_http_codes(
    web_client: TestClient,
    mock_services,
):
    """Verifica tradução limpa de falhas 401 e 503/429 da IA em respostas JSON amigáveis."""
    mock_services["diag"].generate_questions.side_effect = LLMAuthenticationError("Invalid API key")
    res_401 = web_client.post("/api/onboarding/questions", json={"target_subject": "Python"})
    assert res_401.status_code == 401
    assert ".env" in res_401.json()["detail"]

    mock_services["diag"].generate_questions.side_effect = LLMConnectionError(
        "Rate limit", attempts=4, status_code=429, is_rate_limit=True
    )
    res_429 = web_client.post("/api/onboarding/questions", json={"target_subject": "Python"})
    assert res_429.status_code == 429
    assert "4 tentativa(s)" in res_429.json()["detail"]


def test_web_study_explain_and_lab_cache_context_chaining_and_force_regenerate(
    temp_store: SessionStore,
    tmp_path,
):
    """Valida cache instantâneo (0 chamadas LLM na revisita), context chaining entre estilos e regeneração seletiva."""
    student = StudentProfile(id="s_cache", name="Ana", target_subject="Python", current_level=KnowledgeLevel.INTERMEDIATE)
    curr = Curriculum(
        id="c_cache",
        student_id=student.id,
        subject="Python",
        overview="Trilha Python",
        topics=[Topic(id="t1", title="Generators", description="yield e lazy evaluation", status=TopicStatus.AVAILABLE)],
    )
    temp_store.save_student(student)
    temp_store.save_curriculum(curr)
    temp_store.set_current_session(student.id, curr.id)

    mock_llm = MagicMock(spec=LLMClient)
    mock_llm.generate.side_effect = [
        "Analogia Feynman: esteira sob demanda.",
        "Detalhe Técnico: frame suspenso e protocolo iterator.",
        "Nova Analogia Feynman: torneira aberta só quando precisa.",
    ]

    lab_payload = GuidedLabPayload(
        intro_brief="Praticando yield no terminal",
        missions=[
            LabMission(
                step_number=1,
                title="Criar gerador",
                instruction="Use yield",
                command_or_code="python -c \"g = (x for x in range(3)); print(next(g))\"",
                expected_outcome="0",
            )
        ],
    )
    takeaways_payload = KeyTakeawaysPayload(takeaways=["yield pausa o frame local"])

    def _fake_structured(*, response_model, **kwargs):
        if response_model is GuidedLabPayload:
            return lab_payload
        return takeaways_payload

    mock_llm.generate_structured.side_effect = _fake_structured

    real_teacher = Teacher(llm_client=mock_llm)
    app = create_app(
        store_factory=lambda: temp_store,
        teacher_factory=lambda: real_teacher,
        exporter_factory=lambda: StudyExporter(base_dir=tmp_path / "exports"),
    )
    client = TestClient(app)

    # 1. Primeira visita em Feynman -> gera via LLM e grava cache
    r1 = client.post("/api/study/explain", json={"topic_id": "t1", "style": "feynman"})
    assert r1.status_code == 200
    assert r1.json()["from_cache"] is False
    assert r1.json()["explanation"] == "Analogia Feynman: esteira sob demanda."
    assert r1.json()["studied_styles"] == ["feynman"]
    assert mock_llm.generate.call_count == 1

    # 2. Transição para Técnico -> usa Context Chaining com a aula Feynman anterior
    r2 = client.post("/api/study/explain", json={"topic_id": "t1", "style": "technical"})
    assert r2.status_code == 200
    assert r2.json()["from_cache"] is False
    assert r2.json()["explanation"] == "Detalhe Técnico: frame suspenso e protocolo iterator."
    assert r2.json()["studied_styles"] == ["feynman", "technical"]
    assert mock_llm.generate.call_count == 2
    second_prompt = mock_llm.generate.call_args_list[1].kwargs["prompt"]
    assert "esteira sob demanda" in second_prompt
    assert "Ponte de Continuidade" in second_prompt

    # 3. Revisita Feynman -> retorno instantâneo do cache com ZERO novas chamadas ao LLM
    prev_structured_calls = mock_llm.generate_structured.call_count
    r3 = client.post("/api/study/explain", json={"topic_id": "t1", "style": "feynman"})
    assert r3.status_code == 200
    assert r3.json()["from_cache"] is True
    assert r3.json()["explanation"] == "Analogia Feynman: esteira sob demanda."
    assert mock_llm.generate.call_count == 2
    assert mock_llm.generate_structured.call_count == prev_structured_calls

    # 4. Regeneração explícita de Feynman -> renova apenas Feynman sem duplicar studied_styles
    r4 = client.post(
        "/api/study/explain",
        json={"topic_id": "t1", "style": "feynman", "force_regenerate": True},
    )
    assert r4.status_code == 200
    assert r4.json()["from_cache"] is False
    assert r4.json()["explanation"] == "Nova Analogia Feynman: torneira aberta só quando precisa."
    assert r4.json()["studied_styles"] == ["feynman", "technical"]
    assert mock_llm.generate.call_count == 3

    # Revisita Feynman após regenerar -> traz a nova versão cacheada
    r5 = client.post("/api/study/explain", json={"topic_id": "t1", "style": "feynman"})
    assert r5.json()["from_cache"] is True
    assert r5.json()["explanation"] == "Nova Analogia Feynman: torneira aberta só quando precisa."

    # 5. Laboratório Guiado também persiste em cache na 2ª abertura
    lab_calls_before = mock_llm.generate_structured.call_count
    rl1 = client.post("/api/study/lab", json={"topic_id": "t1"})
    assert rl1.status_code == 200
    assert rl1.json()["from_cache"] is False
    assert rl1.json()["studied_styles"] == ["feynman", "technical", "guided_lab"]
    assert mock_llm.generate_structured.call_count == lab_calls_before + 1

    rl2 = client.post("/api/study/lab", json={"topic_id": "t1"})
    assert rl2.status_code == 200
    assert rl2.json()["from_cache"] is True
    assert rl2.json()["lab"]["intro_brief"] == "Praticando yield no terminal"
    assert mock_llm.generate_structured.call_count == lab_calls_before + 1


def test_web_depth_bonus_status_payload_and_four_pillar_aprendiz_360_unlock(
    web_client: TestClient,
    temp_store: SessionStore,
    mock_services,
):
    """Valida exposição de depth_bonus_by_topic no dashboard e conquista aprendiz_360 ao fechar os 4 pilares."""
    student = StudentProfile(id="s_360", name="Lucas", target_subject="Rust")
    curr = Curriculum(
        id="c_360",
        student_id=student.id,
        subject="Rust",
        overview="Ownership e Borrowing",
        topics=[Topic(id="t1", title="Ownership", description="Regras de posse", status=TopicStatus.AVAILABLE)],
    )
    temp_store.save_student(student)
    temp_store.save_curriculum(curr)
    temp_store.set_current_session(student.id, curr.id)

    mock_services["teacher"].explain_topic.side_effect = [
        "Aula Feynman Ownership",
        "Aula Técnica Ownership",
        "Aula Prática Ownership",
    ]
    mock_services["teacher"].summarize_key_takeaways.return_value = ["Um dono por vez"]
    mock_services["teacher"].generate_guided_lab.return_value = GuidedLab(
        topic_id="t1",
        intro_brief="Testando move no cargo",
        missions=[
            LabMission(
                step_number=1,
                title="Compilar move",
                instruction="Teste String move",
                command_or_code="cargo check",
                expected_outcome="Compilado",
            )
        ],
    )

    # Estuda os 3 métodos textuais + conclui missão do Lab -> pote acumula +80 XP
    web_client.post("/api/study/explain", json={"topic_id": "t1", "style": "feynman"})
    r_two = web_client.post("/api/study/explain", json={"topic_id": "t1", "style": "technical"}).json()
    assert r_two["dashboard"]["depth_bonus_by_topic"]["t1"]["pending_bonus_xp"] == 20
    assert r_two["dashboard"]["depth_bonus_by_topic"]["t1"]["next_pillar_bonus_delta"] == 25

    web_client.post("/api/study/explain", json={"topic_id": "t1", "style": "practical"})
    web_client.post("/api/study/lab", json={"topic_id": "t1"})
    r_chk = web_client.post("/api/study/lab/checkpoint", json={"topic_id": "t1", "step_number": 1}).json()

    bonus_info = r_chk["dashboard"]["depth_bonus_by_topic"]["t1"]
    assert bonus_info["completed_pillars_count"] == 4
    assert bonus_info["pending_bonus_xp"] == 80
    assert bonus_info["remaining_pillars"] == []

    # Aprova no Active Recall -> destrava +100 (1º domínio) + 80 (4/4 métodos) = 180 XP + badge aprendiz_360
    q_obj = ActiveRecallQuestion(id="q_own", question="Explique ownership", expected_concepts=["Move"])
    mock_services["evaluator"].generate_active_recall_question.return_value = q_obj
    mock_services["evaluator"].evaluate_active_recall.return_value = ActiveRecallEvaluation(
        question_id="q_own",
        student_answer="Cada valor tem um único dono.",
        score=88.0,
        understood_concepts=["Move"],
        missing_or_confused_concepts=[],
        feedback="Excelente visão 360!",
        is_passing=True,
    )
    from study_agent.core.evaluator import Evaluator as RealEvaluator

    mock_services["evaluator"].update_topic_mastery.side_effect = RealEvaluator(
        llm_client=MagicMock()
    ).update_topic_mastery

    res_eval = web_client.post(
        "/api/study/recall/evaluate",
        json={"topic_id": "t1", "question": q_obj.model_dump(mode="json"), "student_answer": "Um dono por vez."},
    ).json()

    assert res_eval["event"]["xp_gained"] == 180
    assert res_eval["dashboard"]["depth_bonus_by_topic"]["t1"]["pending_bonus_xp"] == 0
    unlocked = {b["id"] for b in res_eval["dashboard"]["badges"] if b["unlocked"]}
    assert "aprendiz_360" in unlocked


class _SemanticDOMInspector(HTMLParser):
    """Inspetor HTML leve para validar contratos estruturais e ARIA na costura HTTP GET /."""

    VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self) -> None:
        super().__init__()
        self.stack: list[tuple[str, dict[str, str]]] = []
        self.by_id: dict[str, dict[str, object]] = {}
        self.stat_cards_count = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k: (v if v is not None else "") for k, v in attrs}
        classes = set(attr_map.get("class", "").split())
        if "stat-card" in classes:
            self.stat_cards_count += 1

        ancestors = [t for t, _ in self.stack]
        ancestor_ids = {a.get("id", "") for _, a in self.stack if a.get("id")}
        el_id = attr_map.get("id")
        if el_id:
            self.by_id[el_id] = {
                "tag": tag,
                "attrs": attr_map,
                "classes": classes,
                "ancestors": ancestors,
                "ancestor_ids": ancestor_ids,
            }

        if tag not in self.VOID_TAGS:
            self.stack.append((tag, attr_map))

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == tag:
                del self.stack[idx:]
                break


def _run_spa_interaction_scenario(html_text: str, js_text: str, scenario_js: str) -> dict:
    """Executa app.js real sobre o HTML real de GET / em um DOM leve via Node local."""
    harness = r"""
const fs = require("fs");
const payload = JSON.parse(fs.readFileSync(0, "utf8"));

const VOID_TAGS = new Set(["area","base","br","col","embed","hr","img","input","link","meta","source","track","wbr"]);

function toCamel(dashName) {
  return dashName.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
}

class ClassList {
  constructor(el) { this.el = el; }
  _set() { return new Set((this.el.attrs.class || "").split(/\s+/).filter(Boolean)); }
  _sync(s) { this.el.attrs.class = Array.from(s).join(" "); }
  add(...names) { const s = this._set(); names.forEach((n) => n && s.add(n)); this._sync(s); }
  remove(...names) { const s = this._set(); names.forEach((n) => s.delete(n)); this._sync(s); }
  contains(name) { return this._set().has(name); }
  toggle(name, force) {
    const s = this._set();
    const shouldHave = force !== undefined ? Boolean(force) : !s.has(name);
    if (shouldHave) s.add(name); else s.delete(name);
    this._sync(s);
    return shouldHave;
  }
}

class FakeElement {
  constructor(tagName, attrs = {}, parent = null) {
    this.tagName = String(tagName || "DIV").toUpperCase();
    this.attrs = { ...attrs };
    this.parentElement = parent;
    this.children = [];
    this.style = {};
    this.value = this.attrs.value || "";
    this._text = "";
    this.onclick = null;
    this.onchange = null;
    this._listeners = {};
    this.classList = new ClassList(this);
    this.dataset = {};
    Object.keys(this.attrs).forEach((k) => {
      if (k.startsWith("data-")) {
        this.dataset[toCamel(k.slice(5))] = this.attrs[k];
      }
    });
  }
  get id() { return this.attrs.id || ""; }
  set id(v) { this.attrs.id = String(v); }
  get className() { return this.attrs.class || ""; }
  set className(v) { this.attrs.class = String(v); }
  get textContent() {
    if (this.children.length === 0) return this._text;
    return this._text + this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this._text = String(v ?? "");
    this.children = [];
  }
  get innerHTML() { return this._rawInner || this.textContent; }
  set innerHTML(v) {
    this._rawInner = String(v ?? "");
    this._text = "";
    this.children = [];
    parseHtmlInto(this._rawInner, this);
  }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k.startsWith("data-")) this.dataset[toCamel(k.slice(5))] = String(v);
  }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    return child;
  }
  remove() {
    if (!this.parentElement) return;
    this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
    this.parentElement = null;
  }
  contains(node) {
    let cur = node;
    while (cur) {
      if (cur === this) return true;
      cur = cur.parentElement;
    }
    return false;
  }
  scrollIntoView() {}
  addEventListener(type, fn) {
    if (!this._listeners[type]) this._listeners[type] = [];
    this._listeners[type].push(fn);
  }
  dispatchEvent(ev) {
    const eventObj = { target: this, preventDefault() {}, stopPropagation() {}, ...ev };
    let cur = this;
    while (cur) {
      const fns = cur._listeners[eventObj.type] || [];
      fns.forEach((fn) => fn(eventObj));
      if (eventObj.type === "click" && cur === this && typeof cur.onclick === "function") {
        cur.onclick(eventObj);
      }
      if (eventObj.bubbles === false) break;
      cur = cur.parentElement;
    }
    if (eventObj.bubbles !== false) {
      (document._listeners[eventObj.type] || []).forEach((fn) => fn(eventObj));
    }
  }
  click() { this.dispatchEvent({ type: "click", target: this, bubbles: true }); }
  querySelectorAll(sel) {
    const out = [];
    const visit = (node) => {
      node.children.forEach((c) => {
        if (matchesSelector(c, sel)) out.push(c);
        visit(c);
      });
    };
    visit(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

function matchesSelector(el, sel) {
  if (sel.startsWith(".")) return el.classList.contains(sel.slice(1));
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  const attrMatch = sel.match(/^\[([a-zA-Z0-9_-]+)="([^"]*)"\]$/);
  if (attrMatch) return el.getAttribute(attrMatch[1]) === attrMatch[2];
  return el.tagName.toLowerCase() === sel.toLowerCase();
}

function parseAttrs(raw) {
  const attrs = {};
  const re = /([a-zA-Z0-9_:-]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;
  let m;
  while ((m = re.exec(raw)) !== null) {
    attrs[m[1]] = m[2] ?? m[3] ?? m[4] ?? "";
  }
  return attrs;
}

function parseHtmlInto(html, rootEl) {
  const tokenRe = /<!--[\s\S]*?-->|<\/([a-zA-Z0-9-]+)\s*>|<([a-zA-Z0-9-]+)([^>]*)>|([^<]+)/g;
  const stack = [rootEl];
  let m;
  while ((m = tokenRe.exec(html)) !== null) {
    if (m[0].startsWith("<!--")) continue;
    if (m[1]) {
      const closeTag = m[1].toUpperCase();
      for (let i = stack.length - 1; i > 0; i--) {
        if (stack[i].tagName === closeTag) {
          stack.length = i;
          break;
        }
      }
    } else if (m[2]) {
      const tag = m[2].toLowerCase();
      const rawAttrs = m[3] || "";
      const selfClosing = VOID_TAGS.has(tag) || /\/\s*$/.test(rawAttrs);
      const el = new FakeElement(tag, parseAttrs(rawAttrs), stack[stack.length - 1]);
      stack[stack.length - 1].appendChild(el);
      if (!selfClosing) {
        if (tag === "script" || tag === "style") {
          const endRe = new RegExp(`</${tag}\\s*>`, "ig");
          endRe.lastIndex = tokenRe.lastIndex;
          const endMatch = endRe.exec(html);
          if (endMatch) tokenRe.lastIndex = endRe.lastIndex;
        } else {
          stack.push(el);
        }
      }
    } else if (m[4]) {
      const txt = m[4];
      if (txt.trim()) {
        const top = stack[stack.length - 1];
        top._text += txt;
      }
    }
  }
}

const docRoot = new FakeElement("document");
parseHtmlInto(payload.html, docRoot);

const document = {
  _listeners: {},
  body: docRoot.querySelector("body") || docRoot,
  createElement: (tag) => new FakeElement(tag),
  getElementById: (id) => docRoot.querySelector(`#${id}`),
  querySelectorAll: (sel) => docRoot.querySelectorAll(sel),
  querySelector: (sel) => docRoot.querySelector(sel),
  addEventListener(type, fn) {
    if (!this._listeners[type]) this._listeners[type] = [];
    this._listeners[type].push(fn);
  },
  dispatchEvent(ev) {
    (this._listeners[ev.type] || []).forEach((fn) => fn(ev));
  }
};

global.window = {};
global.document = document;
global.Blob = class {};
global.URL = { createObjectURL: () => "blob:x", revokeObjectURL: () => {} };

(async () => {
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const runner = new AsyncFunction(payload.js + "\n" + payload.scenario);
  await runner();
  process.exit(0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
"""
    proc = subprocess.run(
        ["node", "-e", harness],
        input=json.dumps({"html": html_text, "js": js_text, "scenario": scenario_js}),
        text=True,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert proc.returncode == 0, f"Falha no cenário JS:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_clean_navbar_profile_capsule_and_mini_pills_progressive_disclosure(
    web_client: TestClient,
    temp_store: SessionStore,
):
    """Fatia 1 (#TASK-18): substitui os 4 cards grandes por cápsula de Perfil expansível + pílulas 🎯 Meta e 🔄 SRS na navbar."""
    res_html = web_client.get("/")
    assert res_html.status_code == 200

    inspector = _SemanticDOMInspector()
    inspector.feed(res_html.text)

    # 1. Costura Estrutural: 4 cards grandes removidos e novos controles presentes dentro do <header>
    assert inspector.stat_cards_count == 0
    for required_id in ("nav-status-cluster", "btn-profile-capsule", "profile-popover", "btn-nav-goal", "btn-nav-srs"):
        assert required_id in inspector.by_id, f"Elemento #{required_id} ausente no HTML"
        assert "header" in inspector.by_id[required_id]["ancestors"], f"#{required_id} deve residir na <header>"

    capsule_attrs = inspector.by_id["btn-profile-capsule"]["attrs"]
    assert capsule_attrs.get("aria-expanded") == "false"
    assert capsule_attrs.get("aria-controls") == "profile-popover"
    assert "hidden" in inspector.by_id["profile-popover"]["classes"]

    # 2. Costura Comportamental: prepara payload sem sessão e payload ativo real via FastAPI
    empty_dash = web_client.get("/api/dashboard").json()

    student = StudentProfile(
        id="s_clean",
        name="Marina",
        target_subject="Kubernetes",
        xp=210,
        level=2,
        current_streak=4,
        longest_streak=6,
        last_study_date=datetime.now(timezone.utc).date().isoformat(),
    )
    curr = Curriculum(
        id="c_clean",
        student_id=student.id,
        subject="Kubernetes",
        overview="Orquestração de containers",
        target_days=10,
        goal_label="Sprint K8s",
        deadline_at=datetime.now(timezone.utc) + timedelta(days=8),
        topics=[
            Topic(
                id="t1",
                title="Pods",
                description="Unidade básica",
                status=TopicStatus.MASTERED,
                mastery_score=92.0,
                next_review_at=datetime.now(timezone.utc) - timedelta(hours=2),
            ),
            Topic(id="t2", title="Services", description="Rede interna", status=TopicStatus.AVAILABLE),
        ],
    )
    temp_store.save_student(student)
    temp_store.save_curriculum(curr)
    temp_store.set_current_session(student.id, curr.id)
    active_dash = web_client.get("/api/dashboard").json()
    js_text = web_client.get("/static/app.js").text

    scenario = f"""
const emptyDash = {json.dumps(empty_dash)};
const activeDash = {json.dumps(active_dash)};
let nextDash = emptyDash;

global.fetch = async (url) => ({{
  ok: true,
  json: async () => nextDash,
}});

await initApp();
const clusterHiddenWhenEmpty = document.getElementById("nav-status-cluster").classList.contains("hidden");

nextDash = activeDash;
applyDashboard(activeDash);

const clusterVisibleWhenActive = !document.getElementById("nav-status-cluster").classList.contains("hidden");
const capsuleSummary = document.getElementById("btn-profile-capsule").textContent;
const goalPillText = document.getElementById("btn-nav-goal").textContent;
const srsPillText = document.getElementById("btn-nav-srs").textContent;

// Abre popover clicando na cápsula
const capsuleBtn = document.getElementById("btn-profile-capsule");
const popover = document.getElementById("profile-popover");
capsuleBtn.click();
const openedByClick = !popover.classList.contains("hidden") && capsuleBtn.getAttribute("aria-expanded") === "true";
const popoverLevelTitle = document.getElementById("hero-level-title").textContent;

// Fecha popover com tecla Escape
document.dispatchEvent({{ type: "keydown", key: "Escape" }});
const closedByEscape = popover.classList.contains("hidden") && capsuleBtn.getAttribute("aria-expanded") === "false";

// Reabre e fecha ao clicar fora da cápsula
capsuleBtn.click();
document.body.click();
const closedByOutsideClick = popover.classList.contains("hidden") && capsuleBtn.getAttribute("aria-expanded") === "false";

// Clicar na pílula 🎯 Meta abre o modal de meta preenchido
document.getElementById("btn-nav-goal").click();
const goalModalOpened = !document.getElementById("modal-goal").classList.contains("hidden");
const goalInputLabel = document.getElementById("goal-label-input").value;
document.getElementById("btn-close-goal-modal").click();

// Clicar na pílula 🔄 SRS navega diretamente para a aba #tab-srs
document.getElementById("btn-nav-srs").click();
const srsTabActive = !document.getElementById("tab-srs").classList.contains("hidden") &&
                     document.getElementById("tab-overview").classList.contains("hidden");

console.log(JSON.stringify({{
  clusterHiddenWhenEmpty,
  clusterVisibleWhenActive,
  capsuleSummary,
  goalPillText,
  srsPillText,
  openedByClick,
  popoverLevelTitle,
  closedByEscape,
  closedByOutsideClick,
  goalModalOpened,
  goalInputLabel,
  srsTabActive,
}}));
"""
    result = _run_spa_interaction_scenario(res_html.text, js_text, scenario)

    assert result["clusterHiddenWhenEmpty"] is True
    assert result["clusterVisibleWhenActive"] is True
    assert "Nv. 2" in result["capsuleSummary"]
    assert "4" in result["capsuleSummary"]
    assert "50%" in result["goalPillText"]
    assert "1" in result["srsPillText"]
    assert result["openedByClick"] is True
    assert "Nv. 2" in result["popoverLevelTitle"]
    assert result["closedByEscape"] is True
    assert result["closedByOutsideClick"] is True
    assert result["goalModalOpened"] is True
    assert result["goalInputLabel"] == "Sprint K8s"
    assert result["srsTabActive"] is True


def test_sticky_support_station_unifies_doubt_and_debug_minitabs(
    web_client: TestClient,
    temp_store: SessionStore,
):
    """Fatia 2 (#TASK-18): unifica Tira-Dúvidas e Debug em Estação Lateral sticky com mini-abas 💬 Dúvidas | 🔧 Debug."""
    res_html = web_client.get("/")
    assert res_html.status_code == 200

    inspector = _SemanticDOMInspector()
    inspector.feed(res_html.text)

    # 1. Costura Estrutural & ARIA: estação única sticky com 💬 Dúvidas ativa por padrão e 🔧 Debug recolhida
    assert "support-station" in inspector.by_id
    station_classes = inspector.by_id["support-station"]["classes"]
    assert any("sticky" in cls for cls in station_classes)
    assert "tab-study" in inspector.by_id["support-station"]["ancestor_ids"]

    for tab_id, panel_id, expected_selected, expected_hidden in (
        ("btn-support-tab-doubt", "support-panel-doubt", "true", False),
        ("btn-support-tab-debug", "support-panel-debug", "false", True),
    ):
        assert tab_id in inspector.by_id
        assert panel_id in inspector.by_id
        assert "support-station" in inspector.by_id[tab_id]["ancestor_ids"]
        assert "support-station" in inspector.by_id[panel_id]["ancestor_ids"]
        assert inspector.by_id[tab_id]["attrs"].get("role") == "tab"
        assert inspector.by_id[tab_id]["attrs"].get("aria-selected") == expected_selected
        assert inspector.by_id[tab_id]["attrs"].get("aria-controls") == panel_id
        assert inspector.by_id[panel_id]["attrs"].get("role") == "tabpanel"
        assert ("hidden" in inspector.by_id[panel_id]["classes"]) is expected_hidden

    for doubt_child in ("doubt-input", "btn-ask-doubt", "doubt-output"):
        assert "support-panel-doubt" in inspector.by_id[doubt_child]["ancestor_ids"]
    for debug_child in ("debug-command-input", "debug-error-input", "btn-run-debug", "debug-output"):
        assert "support-panel-debug" in inspector.by_id[debug_child]["ancestor_ids"]

    # 2. Costura Comportamental: alternância entre mini-abas preservando inputs e saídas de API
    student = StudentProfile(id="s_station", name="Rafael", target_subject="Docker")
    curr = Curriculum(
        id="c_station",
        student_id=student.id,
        subject="Docker",
        overview="Containers",
        topics=[Topic(id="t1", title="Volumes", description="Persistência", status=TopicStatus.AVAILABLE)],
    )
    temp_store.save_student(student)
    temp_store.save_curriculum(curr)
    temp_store.set_current_session(student.id, curr.id)
    active_dash = web_client.get("/api/dashboard").json()
    js_text = web_client.get("/static/app.js").text

    scenario = f"""
const activeDash = {json.dumps(active_dash)};
global.fetch = async (url, opts) => {{
  if (url === "/api/dashboard") {{
    return {{ ok: true, json: async () => activeDash }};
  }}
  if (url === "/api/study/doubt") {{
    return {{ ok: true, json: async () => ({{ answer: "Volumes sobrevivem à remoção do container." }}) }};
  }}
  if (url === "/api/study/debug") {{
    return {{
      ok: true,
      json: async () => ({{
        resolution: {{
          error_summary: "Permissão negada no socket Docker.",
          root_cause: "Usuário fora do grupo docker.",
          fix_instructions: ["Adicione o usuário ao grupo docker"],
          corrected_command_or_code: "docker volume ls",
          prevention_tip: "Reinicie a sessão após usermod."
        }}
      }})
    }};
  }}
  return {{ ok: true, json: async () => ({{}}) }};
}};

await initApp();

const doubtPanel = document.getElementById("support-panel-doubt");
const debugPanel = document.getElementById("support-panel-debug");
const doubtTab = document.getElementById("btn-support-tab-doubt");
const debugTab = document.getElementById("btn-support-tab-debug");

const initialDoubtVisible = !doubtPanel.classList.contains("hidden") && doubtTab.getAttribute("aria-selected") === "true";
const initialDebugHidden = debugPanel.classList.contains("hidden") && debugTab.getAttribute("aria-selected") === "false";

// Envia dúvida na aba padrão 💬 Dúvidas
document.getElementById("doubt-input").value = "Qual a vantagem de named volumes?";
await document.getElementById("btn-ask-doubt").onclick();
const doubtRendered = document.getElementById("doubt-output").textContent;

// Alterna para 🔧 Debug e executa diagnóstico
debugTab.click();
const switchedToDebug = !debugPanel.classList.contains("hidden") &&
                        doubtPanel.classList.contains("hidden") &&
                        debugTab.getAttribute("aria-selected") === "true" &&
                        doubtTab.getAttribute("aria-selected") === "false";

document.getElementById("debug-command-input").value = "docker ps";
document.getElementById("debug-error-input").value = "permission denied while trying to connect";
await document.getElementById("btn-run-debug").onclick();
const debugRendered = document.getElementById("debug-output").textContent;

// Retorna para 💬 Dúvidas e confirma preservação do estado anterior
doubtTab.click();
const switchedBackToDoubt = !doubtPanel.classList.contains("hidden") &&
                            debugPanel.classList.contains("hidden") &&
                            document.getElementById("doubt-input").value === "Qual a vantagem de named volumes?" &&
                            document.getElementById("doubt-output").textContent.includes("Volumes sobrevivem");

console.log(JSON.stringify({{
  initialDoubtVisible,
  initialDebugHidden,
  doubtRendered,
  switchedToDebug,
  debugRendered,
  switchedBackToDoubt,
}}));
"""
    result = _run_spa_interaction_scenario(res_html.text, js_text, scenario)

    assert result["initialDoubtVisible"] is True
    assert result["initialDebugHidden"] is True
    assert "Volumes sobrevivem" in result["doubtRendered"]
    assert result["switchedToDebug"] is True
    assert "Permissão negada" in result["debugRendered"]
    assert result["switchedBackToDoubt"] is True
