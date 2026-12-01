import base64
import io
import json
from pathlib import Path
import pytest
from pypdf import PdfReader

from app.main import app, load_default_master_resume, tailor_resume_endpoint, get_master_resume, build_download_filename
from app.schemas import (
    MasterResume,
    TailoredResume,
    TailoredResumeResponse,
    DiffItem,
    ExperienceItem,
    ProjectItem,
    Skills,
    Basics,
    Education,
    TailorRequest,
)
from app.latex_service import (
    escape_latex,
    sanitize_for_latex,
    render_latex,
    compile_latex_to_pdf,
    verify_page_count,
)
from app.llm_service import (
    _enforce_response_contract,
    get_mock_tailored_response,
    tailor_resume_with_gemini,
)
from app.reportlab_renderer import generate_reportlab_pdf


def test_latex_special_character_escaping():
    """
    Verifies that special LaTeX characters like C#, 100%, and R&D
    are properly escaped while preserving bold tags.
    """
    raw_texts = [
        ("C#", r"C\#"),
        ("100%", r"100\%"),
        ("R&D", r"R\&D"),
        ("user_id", r"user\_id"),
        ("$120M+", r"\$120M+"),
        ("{nested}", r"\{nested\}"),
        ("~approx", r"\textasciitilde{}approx"),
        ("^pow", r"\textasciicircum{}pow"),
        ("**12+ REST APIs**", r"\textbf{12+ REST APIs}"),
    ]

    for raw, expected in raw_texts:
        escaped = escape_latex(raw)
        assert escaped == expected, f"Expected {expected}, got {escaped}"


def test_recursive_sanitization():
    """
    Verifies recursive sanitization of nested structures.
    """
    sample = {
        "title": "Senior R&D Engineer (C# / $150k)",
        "skills": ["C#", "100% CI/CD", "PostgreSQL_v15"],
        "nested": {"key": "val & more"}
    }
    sanitized = sanitize_for_latex(sample)
    assert sanitized["title"] == r"Senior R\&D Engineer (C\# / \$150k)"
    assert sanitized["skills"] == [r"C\#", r"100\% CI/CD", r"PostgreSQL\_v15"]
    assert sanitized["nested"]["key"] == r"val \& more"


def test_sunny_patel_template_rendering():
    """
    Verifies that Sunny Patel's master resume renders into the new LaTeX template
    without Jinja2 errors and with all sections intact.
    """
    master = load_default_master_resume()
    assert master.basics.name == "SUNNY PATEL"
    assert master.experience[0].company == "Nielsen"

    tailored_response = tailor_resume_with_gemini(
        master_resume=master,
        job_description="Seeking a Senior Backend / Distributed Systems Engineer with FastAPI, Spring Boot, Redis, and RAG.",
        custom_instructions="Emphasize production microservices and vector search."
    )

    rendered_tex = render_latex(tailored_response.tailored_resume)
    assert r"SUNNY PATEL" in rendered_tex
    assert r"TECHNICAL SKILLS" in rendered_tex
    assert r"EXPERIENCE" in rendered_tex
    assert r"Nielsen" in rendered_tex
    assert r"PROJECTS" in rendered_tex
    assert r"ACHIEVEMENTS" in rendered_tex
    assert r"Lovely Professional University" in rendered_tex


def test_compile_pdf_and_page_count():
    """
    Verifies that the compiled PDF can be generated and verified strictly for 1 page.
    """
    master = load_default_master_resume()
    tailored_response = tailor_resume_with_gemini(
        master_resume=master,
        job_description="Seeking a Backend Engineer with experience in Node.js, FastAPI, AWS S3, and microservices.",
        custom_instructions="Highlight REST APIs and distributed architecture."
    )
    
    rendered_tex = render_latex(tailored_response.tailored_resume)
    pdf_bytes = compile_latex_to_pdf(
        rendered_tex,
        tailored_resume=tailored_response.tailored_resume,
    )
    assert len(pdf_bytes) > 0, "PDF bytes should not be empty"

    page_count = verify_page_count(pdf_bytes)
    assert page_count == 1, f"Expected strictly 1 page, got {page_count}"
    extracted_text = PdfReader(io.BytesIO(pdf_bytes)).pages[0].extract_text()
    assert "SUNNY PATEL" in extracted_text


def test_fastapi_tailor_endpoint():
    """
    End-to-end integration test of POST /api/tailor endpoint logic for Sunny Patel.
    """
    master = get_master_resume()
    assert master.basics.name == "SUNNY PATEL"
    assert "Nielsen" in [e.company for e in master.experience]

    payload = TailorRequest(
        job_description="Backend and Full-Stack Engineer with experience in Spring Boot, NestJS, FastAPI, and OpenSearch RAG.",
        custom_instructions="Highlight transferable microservice architecture and semantic retrieval."
    )

    data = tailor_resume_endpoint(payload)
    assert data.page_count == 1
    assert len(data.changes_summary) > 0
    assert data.pdf_base64 is not None
    assert data.tailored_data.basics.name == "SUNNY PATEL"

    # Verify base64 decode
    decoded = base64.b64decode(data.pdf_base64)
    assert decoded.startswith(b"%PDF"), "Decoded output must be a valid PDF binary"


def test_gemini_503_tries_lower_models_before_falling_back(monkeypatch, caplog):
    master = load_default_master_resume()
    attempts = []
    delays = []

    class ServiceUnavailable(Exception):
        code = 503

    class FailingModels:
        def generate_content(self, **kwargs):
            attempts.append(kwargs)
            raise ServiceUnavailable("model overloaded")

    class FakeClient:
        def __init__(self, api_key, http_options=None):
            self.models = FailingModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("google.genai.Client", FakeClient)
    monkeypatch.setattr("app.llm_service.time.sleep", delays.append)
    monkeypatch.setattr("app.llm_service.random.uniform", lambda low, high: 0)
    caplog.set_level("INFO", logger="uvicorn.error")

    result = tailor_resume_with_gemini(master, "Backend engineer")

    assert len(attempts) == 6
    assert [attempt["model"] for attempt in attempts] == [
        "gemini-3.8-flash",
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.6-flash",
        "gemini-3.6-flash",
    ]
    assert len(delays) == 3
    assert "trying next model gemini-3.5-flash-lite" in caplog.text
    assert result.tailored_resume.basics.name == master.basics.name


def test_gemini_uses_flash_lite_when_primary_hits_rate_limit(monkeypatch, caplog):
    master = load_default_master_resume()
    attempts = []
    successful_json = get_mock_tailored_response(master, "Backend engineer").model_dump_json()

    class RateLimitExceeded(Exception):
        code = 429

    class FailingThenSuccessfulModels:
        def generate_content(self, **kwargs):
            attempts.append(kwargs["model"])
            if kwargs["model"] == "gemini-3.8-flash":
                raise RateLimitExceeded("daily request quota exceeded")
            return type("Response", (), {"text": successful_json})()

    class FakeClient:
        def __init__(self, api_key, http_options=None):
            self.models = FailingThenSuccessfulModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("google.genai.Client", FakeClient)
    monkeypatch.setattr("app.llm_service.time.sleep", lambda delay: None)
    monkeypatch.setattr("app.llm_service.random.uniform", lambda low, high: 0)
    caplog.set_level("INFO", logger="uvicorn.error")

    result = tailor_resume_with_gemini(master, "Backend engineer")

    assert attempts == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
    assert "trying next model gemini-3.5-flash-lite" in caplog.text
    assert "Gemini request succeeded with model gemini-3.5-flash-lite" in caplog.text
    assert result.tailored_resume.basics.name == master.basics.name


def test_gemini_overflow_retry_includes_trim_instruction(monkeypatch):
    master = load_default_master_resume()
    captured_payload = {}
    successful_json = get_mock_tailored_response(master, "Backend engineer").model_dump_json()

    class SuccessfulModels:
        def generate_content(self, **kwargs):
            captured_payload.update(json.loads(kwargs["contents"][1].text))
            captured_payload["thinking_budget"] = kwargs["config"].thinking_config.thinking_budget
            captured_payload["include_thoughts"] = kwargs["config"].thinking_config.include_thoughts
            return type("Response", (), {"text": successful_json})()

    class FakeClient:
        def __init__(self, api_key, http_options=None):
            self.models = SuccessfulModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr("google.genai.Client", FakeClient)

    tailor_resume_with_gemini(master, "Backend engineer", trim_percentage=15)

    assert any("approximately 15%" in rule for rule in captured_payload["rules"])
    assert captured_payload["thinking_budget"] == 0
    assert captured_payload["include_thoughts"] is False


def test_download_filename_uses_post_and_organization():
    filename = build_download_filename("Backend Engineer", "Acme Cloud")

    assert filename == "Sunny_Patel_Acme_Cloud_Backend_Engineer_Resume.pdf"


def test_master_resume_contains_verified_github_project_catalog():
    master = load_default_master_resume()

    assert len(master.projects) >= 10
    assert all(project.link.startswith("https://github.com/Sunnyhaebak/") for project in master.projects)


def test_master_resume_saves_new_nielsen_platform_features_for_jd_tailoring():
    master = load_default_master_resume()
    experience_bullets = master.experience[0].bullets

    for evidence in (
        "22 tool definitions",
        "sliding-window rate limiting",
        "React 18/TypeScript micro-frontend modules",
        "improving code coverage",
        "automated **K8s** deployments",
    ):
        assert any(evidence in bullet for bullet in experience_bullets)

    tailored = get_mock_tailored_response(
        master,
        "Platform Engineer: K8s deployment automation, CI/CD releases using KaaS, and production notifications.",
    )
    assert any(
        "CI/CD" in bullet and "KaaS" in bullet
        for bullet in tailored.tailored_resume.experience[0].bullets
    )


def test_mock_tailoring_ranks_spring_project_from_verified_catalog():
    master = load_default_master_resume()

    result = get_mock_tailored_response(
        master,
        "Java 21 Spring Boot backend engineer requiring CRM, JWT, RBAC, and microservices.",
    )

    assert result.tailored_resume.projects[0].id == "proj-jd-concept"
    assert "(Proposed Concept)" not in result.tailored_resume.projects[0].name
    assert result.tailored_resume.projects[1].name == "Multi-Tenant SaaS CRM"
    assert result.tailored_resume.projects[1].link.startswith("https://github.com/Sunnyhaebak/")


def test_gemini_contract_keeps_proposed_project_and_verified_github_projects():
    master = load_default_master_resume()
    job_description = "Java 21 Spring Boot role requiring CRM, JWT, RBAC, and microservices."
    response = get_mock_tailored_response(master, job_description)
    response.tailored_resume.projects[0] = ProjectItem(
        id="invented",
        name="Completed Payment Platform",
        tech_stack="Java, Spring Boot",
        link="github.com/not-verified",
        bullets=["Built a payment platform processing 99% of transactions."],
    )
    response.tailored_resume.summary = master.summary

    result = _enforce_response_contract(response, master, job_description)

    assert result.tailored_resume.projects[0].id == "proj-jd-concept"
    assert "(Proposed Concept)" not in result.tailored_resume.projects[0].name
    assert all(
        project.link.startswith("https://github.com/Sunnyhaebak/")
        for project in result.tailored_resume.projects[1:]
    )
    assert result.tailored_resume.summary != master.summary
    assert "Java 21" in result.tailored_resume.summary


def test_mock_tailoring_limits_nielsen_to_five_jd_matched_bullets():
    master = load_default_master_resume()

    result = get_mock_tailored_response(
        master,
        "Backend engineer role requiring Redis caching, REST APIs, FastAPI, and distributed microservices.",
    )

    assert 5 <= len(result.tailored_resume.experience[0].bullets) <= 8
    assert result.tailored_resume.summary


def test_template_preserves_markdown_bold_for_experience_metrics():
    master = load_default_master_resume()

    rendered_tex = render_latex(master)

    assert r"\textbf{Redis caching}" in rendered_tex
    assert r"\textbf{60\% to 22\%}" in rendered_tex


def test_jd_exclusive_skill_extraction_and_empty_row_hiding():
    master = load_default_master_resume()
    jd = "Backend Engineer needing Python, Kafka, Terraform, Kubernetes, and PostgreSQL."

    result = get_mock_tailored_response(master, jd)
    skills = result.tailored_resume.skills

    assert "Python" in skills.languages
    assert "Kafka" in skills.backend_ai
    assert "FastAPI" in skills.backend_ai
    assert "RabbitMQ" in skills.backend_ai
    assert "Redis" in skills.cloud_data
    assert "Terraform" in skills.cloud_data
    assert "Kubernetes" in skills.cloud_data
    assert "PostgreSQL" in skills.cloud_data
    assert skills.frontend == []
    assert "React" not in skills.frontend

    rendered_tex = render_latex(result.tailored_resume)
    assert r"\textbf{Frontend}" not in rendered_tex
    assert r"\textbf{Languages}" in rendered_tex
    assert r"\textbf{\color{techGray}Tech:}" in rendered_tex
    assert result.tailored_resume.experience[0].tech_stack in rendered_tex

    brief_res = get_mock_tailored_response(master, "Looking for a Backend Engineer with CI/CD.")
    brief_skills = brief_res.tailored_resume.skills
    total_brief = (
        len(brief_skills.backend_ai)
        + len(brief_skills.frontend)
        + len(brief_skills.languages)
        + len(brief_skills.cloud_data)
        + len(brief_skills.practices)
    )
    assert total_brief >= 5
    assert "CI/CD" in brief_skills.practices
    assert brief_res.tailored_resume.experience[0].tech_stack is not None


def test_gemini_compact_schema_expands_and_reuses_client(monkeypatch):
    master = load_default_master_resume()
    client_inits = 0

    compact_payload = {
        "target_organization": "AcmePay",
        "extracted_jd_technologies": ["Go", "Kafka", "Kubernetes", "PostgreSQL", "CI/CD"],
        "summary": "Backend Engineer with **18 months at Nielsen**, specializing in **Go**, **Kafka**, and **Kubernetes**.",
        "skills": {
            "backend_ai": ["Kafka"],
            "frontend": [],
            "languages": ["Go"],
            "cloud_data": ["Kubernetes", "PostgreSQL"],
            "practices": ["CI/CD"],
        },
        "experience_tech_stack": "Go, Kafka, Kubernetes, PostgreSQL, CI/CD",
        "experience_bullets": [
            "Diagnosed and resolved a **Kafka** consumer-group rebalance storm across **15 global markets** by tuning session timeouts and idempotent offsets.",
            "Eliminated an intermittent **CI/CD** pipeline race condition and Docker layer-cache invalidation bottleneck, maintaining **99.95% uptime**.",
            "Resolved **PostgreSQL** connection-pool exhaustion under p99 tail-latency spikes using **Go** worker pools.",
            "Fixed **Kubernetes** zero-downtime rolling-update probe stalls during peak traffic across **12+ REST APIs**.",
            "Mitigated dead-letter poison-pill loops in **Kafka** ingestion pipelines processing **10K+ daily jobs**.",
        ],
        "proposed_project": {
            "name": "Event-Driven Telemetry Gateway",
            "tech_stack": "Go, Kafka, Kubernetes, PostgreSQL",
            "bullets": [
                "Architected a high-throughput telemetry ingestion platform routing multi-tenant event streams with idempotent sinks.",
                "Resolved consumer-group rebalance storms and backpressure lag spikes via bounded worker pools and partition pinning.",
                "Eliminated PostgreSQL connection-pool exhaustion during burst traffic using prepared-statement pooling and circuit breakers.",
            ],
        },
        "skills_reason": "Extracted only Go, Kafka, Kubernetes, PostgreSQL, and CI/CD from the JD.",
        "experience_reason": "Rewrote Nielsen bullets around rare production issues using the JD stack.",
        "project_1_reason": "Proposed a Go/Kafka concept aligned with the JD.",
        "summary_reason": "Focused summary on Go, Kafka, and Nielsen production scale.",
    }

    class CompactModels:
        def generate_content(self, **kwargs):
            return type("Response", (), {"text": json.dumps(compact_payload)})()

    class FakeClient:
        def __init__(self, api_key, http_options=None):
            nonlocal client_inits
            client_inits += 1
            self.models = CompactModels()

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-compact")
    monkeypatch.setattr("google.genai.Client", FakeClient)

    jd = "Looking for a Go and Kafka engineer with Kubernetes, PostgreSQL, and CI/CD."
    res1 = tailor_resume_with_gemini(master, jd)
    res2 = tailor_resume_with_gemini(master, jd)

    assert client_inits == 1
    assert res1.tailored_resume.basics.name == "SUNNY PATEL"
    assert res1.tailored_resume.skills.frontend == []
    assert res1.tailored_resume.skills.languages == ["Go"]
    assert res1.tailored_resume.experience[0].tech_stack == "Go, Kafka, Kubernetes, PostgreSQL, CI/CD"
    assert len(res1.tailored_resume.experience[0].bullets) == 5
    ci_cd_bullets = [
        bullet for bullet in res1.tailored_resume.experience[0].bullets
        if "CI/CD" in bullet
    ]
    assert len(ci_cd_bullets) == 1
    assert "automated **K8s** deployments via **CI/CD** using KaaS" in ci_cd_bullets[0]
    assert all("race condition" not in bullet.lower() for bullet in ci_cd_bullets)
    assert "(Proposed Concept)" not in res1.tailored_resume.projects[0].name
    assert len(res1.tailored_resume.projects[0].bullets) == 3
    assert len(res1.tailored_resume.projects) == 3
    assert res2.tailored_resume.skills.backend_ai == ["Kafka"]

    rendered = render_latex(res1.tailored_resume)
    assert "Go, Kafka, Kubernetes, PostgreSQL, CI/CD" in rendered

    org_mock = get_mock_tailored_response(
        master,
        "Payment platform needing Go, Kafka, PostgreSQL.",
        organization_name="Stripe",
    )
    assert "Stripe-Style" in org_mock.tailored_resume.projects[0].name
    assert "Go" in (org_mock.tailored_resume.experience[0].tech_stack or "")
    assert "Kafka" in (org_mock.tailored_resume.experience[0].tech_stack or "")
    assert "PostgreSQL" in (org_mock.tailored_resume.experience[0].tech_stack or "")


def test_cloud_automation_agent_jd_project_ranking_and_no_blank_skill_rows():
    master = load_default_master_resume()
    jd = (
        "Cloud & Platform Engineer: CI/CD pipelines, AWS infrastructure patching, "
        "disaster recovery, Docker, Kubernetes, RabbitMQ, Redis, PostgreSQL, "
        "AI agents, third-party API connectivity, and SOP technical documentation."
    )

    result = get_mock_tailored_response(master, jd)
    verified_repos = result.tailored_resume.projects[1:3]
    repo_names = [p.name for p in verified_repos]

    assert "Cloud Infrastructure Automation" in result.tailored_resume.projects[0].name
    assert repo_names[0] == "AI Agent Platform"
    assert "AI Agent Platform" in repo_names
    assert "Peppermint Robotics Fleet Command Dashboard" not in repo_names
    assert 5 <= len(result.tailored_resume.experience[0].bullets) <= 8
    assert result.tailored_resume.experience[0].tech_stack
    assert any("CI/CD" in bullet for bullet in result.tailored_resume.experience[0].bullets)
    assert not any("patching" in bullet.lower() for bullet in result.tailored_resume.experience[0].bullets)

    # Verify blank/placeholder strings in frontend never render a blank row
    result.tailored_resume.skills.frontend = ["", "None"]
    contracted = _enforce_response_contract(result, master, jd)
    assert contracted.tailored_resume.skills.frontend == []
    rendered_tex = render_latex(contracted.tailored_resume)
    assert r"\textbf{Frontend}" not in rendered_tex

    reportlab_text = PdfReader(io.BytesIO(generate_reportlab_pdf(contracted.tailored_resume))).pages[0].extract_text()
    assert "Frontend:" not in reportlab_text
    assert "Tech:" in reportlab_text
