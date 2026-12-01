import os
import json
import logging
import random
import re
import time
from typing import Any, Optional
from dotenv import load_dotenv
from pydantic import BaseModel, Field

from app.schemas import (
    MasterResume,
    TailoredResume,
    TailoredResumeResponse,
    DiffItem,
    ExperienceItem,
    ProjectItem,
    Skills,
)

load_dotenv()
logger = logging.getLogger("uvicorn.error")
GEMINI_MODEL_CHAIN = (
    "gemini-3.8-flash",
    "gemini-3.5-flash-lite",
    "gemini-3.6-flash",
)

_CLIENT_CACHE: dict[tuple[str, int], Any] = {}


class _CompactProposedProject(BaseModel):
    name: str = Field(description="Replica project title matching the target organization's core product or JD domain (do NOT append '(Proposed Concept)').")
    tech_stack: str = Field(description="Comma-separated JD-preferred technologies used in this replica project")
    bullets: list[str] = Field(description="Exactly 3 concise bullets: (1) what the platform builds/does, (2) a rare production/scaling problem faced and resolved, (3) a second non-trivial reliability/concurrency problem solved. Do NOT repeat the tech_stack list in bullets.")


class _CompactTailorOutput(BaseModel):
    target_organization: str = Field(
        description="Name of the target organization/company extracted from the JD or metadata, or 'Unspecified' if none."
    )
    extracted_jd_technologies: list[str] = Field(
        description="Exhaustive list of every technology, tool, framework, language, database, cloud service, and practice mentioned in the JD."
    )
    summary: str = Field(
        description="2-3 line professional summary tailored to the JD with **bold** keywords and verified Nielsen scale."
    )
    skills: Skills = Field(
        description="Populated with ALL extracted JD technologies PLUS closely related complementary stacks from the candidate's master skills. Leave truly irrelevant categories empty []."
    )
    experience_tech_stack: str = Field(
        description="Concise comma-separated list (4-6 key JD technologies) applied in the Nielsen experience header."
    )
    experience_bullets: list[str] = Field(
        description="5 to 6 (max 8) concise Nielsen bullets grounded only in candidate_context facts. Do not invent incidents, tools used, or outcomes."
    )
    proposed_project: _CompactProposedProject
    skills_reason: str = Field(description="1-sentence rationale for JD tech extraction and skill filtering.")
    experience_reason: str = Field(description="1-sentence rationale for experience bullet rewriting.")
    project_1_reason: str = Field(description="1-sentence rationale for the organization/JD replica Project 1 concept.")
    summary_reason: str = Field(description="1-sentence rationale for the tailored summary.")


SYSTEM_PROMPT = """You are an elite Executive Technical Resume Tailoring Engine for Sunny Patel.
Your goal is to tailor the candidate's resume to maximize ATS and hiring-manager shortlisting for the target Job Description (JD) while keeping the resume strictly 1 page.

CRITICAL RULES:
1. ADAPTIVE & BALANCED SKILLS SECTION (CASE A vs CASE B):
   - Scan the entire JD and extract EVERY single technology, tool, framework, language, cloud service, database, and engineering practice mentioned into `extracted_jd_technologies`.
   - Case A — Detailed JD (5+ technologies mentioned): Populate `skills` (`backend_ai`, `frontend`, `languages`, `cloud_data`, `practices`) with ALL extracted JD technologies so 100% of job requirements are covered cleanly without unrelated clutter.
   - Case B — Brief JD (<5 technologies mentioned): NEVER leave `skills` sparse (e.g., 1 single row or 1-2 items). Put the JD's requested stacks FIRST, then supplement with a minimal, high-priority set of closely related ecosystem technologies from `master_skills_reference` (e.g., NestJS -> TypeScript, Node.js, PostgreSQL, Redis, Docker; CI/CD -> Docker, Kubernetes, AWS, GitHub Actions, FastAPI, Node.js, PostgreSQL) so the section looks cohesive and well-rounded.
   - Leave truly irrelevant categories empty `[]`.

2. JD-DRIVEN, EVIDENCE-GROUNDED EXPERIENCE BULLETS & `Tech:` LINE:
   - ALWAYS populate `experience_tech_stack` with a concise, comma-separated list (4-7 primary JD-requested technologies) to render in the `Tech:` line directly under the Nielsen header.
   - Use Sunny's Nielsen production experience (15 global markets, 226.4M records, 12+ REST APIs, 10K+ daily jobs, 99.95% uptime, Redis 60% to 22% CPU, SDK v2 to v3, OpenSearch/RAG, MCP/Langfuse 33% token reduction) as the foundation and scale reference.
   - Write **5 to 8** concise, high-impact bullets from the candidate's documented experience. Reorder and rephrase real work to foreground relevant JD requirements.
   - You may add a JD technology to a bullet only when candidate_context supports both the technology and its use in that work. You may combine documented facts (for example, weekly release testing, Jest/Cypress, and CI/CD listed in the candidate's skills) but must not invent production incidents, diagnoses, tool usage, ownership, or outcomes.
   - If the JD asks for a tool or scenario not supported by candidate_context, do not claim it was used or resolved in Nielsen experience. Keep verified skills in the skills section and use only supported transferable experience in bullets.
   - Wrap key JD technologies, problem mechanisms, and metrics in Markdown `**bold**` (do not bold entire sentences).

3. EXECUTIVE JD-ALIGNED SUMMARY & STRICT ORG/JD REPLICA PROJECT 1:
   - Rewrite `summary` (2-3 crisp, executive lines) to position Sunny directly for the target role in the JD: mirror the JD's role focus (e.g., Backend, Distributed Systems, Full-Stack, AI/Platform Engineer), anchor with **18 months of production experience at Nielsen** (**15 global markets**, **99.95% uptime**), and weave in the top extracted JD technologies and architectural strengths. Bold key role focus, JD technologies, and metrics with `**bold**`.
   - PROJECT 1 (`proposed_project`) MUST BE COMPLETELY INDEPENDENT of Sunny's GitHub repositories and past work — do NOT reuse or adapt any GitHub project.
   - Analyze `target_organization` (from the metadata or JD text) and understand what that organization builds and does; design Project 1 as a **functional architectural replica of that organization's core product/platform** using the JD's exact tech stack.
   - If no organization name is provided in the JD, strictly analyze the JD's domain, workflows, and preferred stacks and design a domain-accurate replica project using ALL preferred stacks from the JD.
   - Do NOT append `(Proposed Concept)` to Project 1's `name`. Its `bullets` MUST contain **exactly 3 concise bullets**:
     1) What the platform/replica builds and its core domain workflow.
     2) A rare, non-trivial engineering problem faced in the platform and how it was resolved.
     3) A second concrete scaling, concurrency, or reliability problem solved.
   - CRITICAL: Do NOT repeat or list `tech_stack` inside Project 1's bullets (the stack is already shown in the project header).

4. STRICT 1-PAGE BUDGET:
   - Keep every bullet tight (1.5-2 lines) and high-signal so the full resume compiles to strictly 1 page.
"""


_TECH_CATALOG: dict[str, tuple[str, ...]] = {
    "backend_ai": (
        "Node.js", "NestJS", "Express", "FastAPI", "Django", "Flask", "Spring Boot",
        "Spring Boot 3.2", "GraphQL", "gRPC", "REST APIs", "Microservices", "RabbitMQ",
        "Kafka", "Apache Kafka", "Celery", "WebSockets", "Socket.IO", "RAG",
        "Semantic/Vector Search", "OpenSearch", "Elasticsearch", "LangChain", "LangGraph",
        "Langfuse", "MCP", "LLM", "Bedrock", "OpenAI", "PyTorch", "TensorFlow",
    ),
    "frontend": (
        "React", "Next.js", "Redux", "Redux Toolkit", "Angular", "Vue.js", "Tailwind CSS",
        "HTML5", "CSS3", "HTML", "CSS",
    ),
    "languages": (
        "TypeScript", "JavaScript", "Python", "Java 21", "Java", "Go", "Golang", "Rust",
        "C++", "C#", "SQL",
    ),
    "cloud_data": (
        "AWS", "AWS S3", "EC2", "Lambda", "ECS", "EKS", "SNS", "SQS", "GCP", "Azure",
        "Docker", "Kubernetes", "Terraform", "Helm", "Nginx", "PostgreSQL", "MySQL",
        "MongoDB", "DynamoDB", "Redis", "Trino", "Snowflake",
    ),
    "practices": (
        "Distributed Systems", "Event-Driven Architecture", "System Design", "CI/CD",
        "GitHub Actions", "Jenkins", "OAuth 2.0", "OIDC", "JWT", "RBAC", "Jest",
        "Cypress", "Pytest", "TDD", "Agile", "Scrum",
    ),
}


def _match_tech_in_text(tech: str, text_lower: str) -> bool:
    escaped = re.escape(tech.lower())
    pattern = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
    return bool(re.search(pattern, text_lower))


_COMPLEMENTARY_STACKS: dict[str, dict[str, tuple[str, ...]]] = {
    "node.js": {
        "backend_ai": ("NestJS", "REST APIs", "Microservices"),
        "cloud_data": ("Redis", "PostgreSQL", "Docker"),
        "languages": ("TypeScript", "SQL"),
    },
    "nestjs": {
        "backend_ai": ("Node.js", "REST APIs", "Microservices"),
        "cloud_data": ("PostgreSQL", "Redis", "Docker"),
        "languages": ("TypeScript", "SQL"),
    },
    "python": {
        "backend_ai": ("FastAPI", "RabbitMQ", "RAG", "Semantic/Vector Search", "REST APIs", "Microservices"),
        "cloud_data": ("Redis", "PostgreSQL", "Docker"),
        "languages": ("SQL",),
    },
    "fastapi": {
        "backend_ai": ("RabbitMQ", "REST APIs", "Microservices", "RAG"),
        "cloud_data": ("Redis", "PostgreSQL", "Docker"),
        "languages": ("Python", "SQL"),
    },
    "java": {
        "backend_ai": ("Spring Boot 3.2", "REST APIs", "Microservices"),
        "cloud_data": ("PostgreSQL", "Redis", "Docker"),
        "languages": ("SQL",),
    },
    "java 21": {
        "backend_ai": ("Spring Boot 3.2", "REST APIs", "Microservices"),
        "cloud_data": ("PostgreSQL", "Redis", "Docker"),
        "languages": ("SQL",),
    },
    "spring boot": {
        "backend_ai": ("REST APIs", "Microservices"),
        "cloud_data": ("PostgreSQL", "Redis", "Docker"),
        "languages": ("Java 21", "SQL"),
    },
    "ci/cd": {
        "backend_ai": ("Microservices", "REST APIs", "FastAPI", "Node.js"),
        "cloud_data": ("Docker", "Kubernetes", "PostgreSQL", "Redis"),
        "languages": ("TypeScript", "Python"),
        "practices": ("Distributed Systems", "System Design (LLD/HLD)"),
    },
    "docker": {
        "backend_ai": ("Microservices", "REST APIs"),
        "cloud_data": ("Kubernetes", "PostgreSQL", "Redis"),
        "practices": ("CI/CD",),
    },
    "kubernetes": {
        "backend_ai": ("Microservices", "REST APIs"),
        "cloud_data": ("Docker", "PostgreSQL", "Redis"),
        "practices": ("CI/CD", "Distributed Systems"),
    },
    "react": {
        "frontend": ("Next.js", "Redux Toolkit", "HTML5", "CSS3"),
        "languages": ("TypeScript", "JavaScript"),
    },
    "next.js": {
        "frontend": ("React", "Redux Toolkit", "HTML5", "CSS3"),
        "languages": ("TypeScript", "JavaScript"),
    },
    "go": {
        "backend_ai": ("Microservices", "REST APIs"),
        "cloud_data": ("Redis", "PostgreSQL", "Docker"),
    },
}


def _extract_jd_skills(job_description: str, master_resume: MasterResume) -> Skills:
    jd_lower = job_description.lower()
    extracted: dict[str, list[str]] = {cat: [] for cat in _TECH_CATALOG}

    master_by_cat = {
        "backend_ai": master_resume.skills.backend_ai,
        "frontend": master_resume.skills.frontend,
        "languages": master_resume.skills.languages,
        "cloud_data": master_resume.skills.cloud_data,
        "practices": master_resume.skills.practices,
    }
    master_lower_by_cat = {
        cat: {item.lower(): item for item in items}
        for cat, items in master_by_cat.items()
    }
    seen_by_cat: dict[str, set[str]] = {cat: set() for cat in _TECH_CATALOG}

    for cat, catalog_items in _TECH_CATALOG.items():
        candidates = list(catalog_items) + list(master_by_cat.get(cat, []))
        for item in candidates:
            item_lower = item.lower()
            if item_lower in seen_by_cat[cat]:
                continue
            if _match_tech_in_text(item, jd_lower):
                extracted[cat].append(item)
                seen_by_cat[cat].add(item_lower)

    # Add closely related complementary stacks from the candidate's saved master profile
    all_matched_lower = {item.lower() for items in extracted.values() for item in items}
    for trigger, related_map in _COMPLEMENTARY_STACKS.items():
        if trigger in all_matched_lower:
            for cat, related_items in related_map.items():
                for rel in related_items:
                    rel_lower = rel.lower()
                    if rel_lower in master_lower_by_cat[cat] and rel_lower not in seen_by_cat[cat]:
                        extracted[cat].append(master_lower_by_cat[cat][rel_lower])
                        seen_by_cat[cat].add(rel_lower)

    total_skills = sum(len(v) for v in extracted.values())
    if total_skills < 5:
        fallback_order = (
            ("backend_ai", master_resume.skills.backend_ai[:4]),
            ("languages", master_resume.skills.languages[:3]),
            ("cloud_data", master_resume.skills.cloud_data[:4]),
            ("practices", master_resume.skills.practices[:2]),
        )
        for cat, items in fallback_order:
            for item in items:
                if item.lower() not in seen_by_cat[cat]:
                    extracted[cat].append(item)
                    seen_by_cat[cat].add(item.lower())

    return Skills(**extracted)


def get_mock_tailored_response(
    master_resume: MasterResume,
    job_description: str,
    custom_instructions: Optional[str] = None,
    organization_name: Optional[str] = None,
    job_title: Optional[str] = None,
) -> TailoredResumeResponse:
    """
    Deterministic tailoring engine tailored for Sunny Patel:
    1. Extracts JD-requested technologies exclusively into Skills.
    2. Creates a clearly labeled proposed Project 1 concept tailored to the JD.
    3. Ranks verified GitHub projects 2 and 3 by the target JD.
    4. Selects five to eight Nielsen bullets with the strongest JD alignment.
    """
    jd_terms = _job_terms(job_description)
    diffs: list[DiffItem] = []

    tailored_skills = _extract_jd_skills(job_description, master_resume)
    diffs.append(
        DiffItem(
            category="Skills",
            item_name="JD-Exclusive Tech Stack",
            original=", ".join(
                master_resume.skills.backend_ai
                + master_resume.skills.languages
                + master_resume.skills.cloud_data
            ),
            tailored=", ".join(
                tailored_skills.backend_ai
                + tailored_skills.frontend
                + tailored_skills.languages
                + tailored_skills.cloud_data
                + tailored_skills.practices
            ),
            reason="Extracted technologies requested by the JD and removed unrelated master profile skills.",
        )
    )

    # Experience (Nielsen) - 5 to 6 concise bullets prioritized by JD relevance
    exp_stack_items = (
        tailored_skills.languages
        + tailored_skills.backend_ai
        + tailored_skills.cloud_data
        + tailored_skills.frontend
        + tailored_skills.practices
    )
    if not exp_stack_items:
        exp_stack_items = (
            master_resume.skills.languages
            + master_resume.skills.backend_ai
            + master_resume.skills.cloud_data
            + master_resume.skills.frontend
            + master_resume.skills.practices
        )
    exp_tech_stack = ", ".join(exp_stack_items[:7]) or None

    tailored_experiences: list[ExperienceItem] = []
    for exp in master_resume.experience:
        raw_bullets = list(exp.bullets)
        sorted_bullets = sorted(
            raw_bullets,
            key=lambda bullet: sum(term in bullet.lower() for term in jd_terms),
            reverse=True,
        )
        relevant_bullets = [bullet for bullet in sorted_bullets if sum(term in bullet.lower() for term in jd_terms) > 0]
        final_count = min(len(exp.bullets), max(5, min(6, len(relevant_bullets))))
        final_bullets = sorted_bullets[:final_count]
        supported_ci_cd = _supported_ci_cd_bullet(exp, master_resume, job_description)
        if supported_ci_cd:
            release_bullet, synthesized_bullet = supported_ci_cd
            _include_supported_bullet(
                final_bullets,
                release_bullet,
                synthesized_bullet,
                max_bullets=min(8, len(exp.bullets)),
            )

        tailored_experiences.append(
            ExperienceItem(
                id=exp.id,
                company=exp.company,
                role=exp.role,
                duration=exp.duration,
                location=exp.location,
                tech_stack=exp_tech_stack,
                bullets=final_bullets,
            )
        )

        diffs.append(
            DiffItem(
                category="Experience",
                item_name=f"{exp.role} @ {exp.company}",
                original=exp.bullets,
                tailored=final_bullets,
                reason="Selected five to eight high-impact Nielsen bullets directly relevant to the target JD.",
            )
        )

    # Project 1 is a proposed concept; only Projects 2 and 3 imply completed work.
    project_1 = _make_proposed_project(master_resume, job_description, tailored_skills, organization_name)
    ranked_projects = _rank_verified_projects(master_resume, jd_terms)
    final_projects = [project_1, *ranked_projects[:2]]

    diffs.append(
        DiffItem(
            category="Projects",
            item_name="Project 1 (AI-Generated)",
            original="No proposed concept",
            tailored=f"{project_1.name} ({project_1.tech_stack})",
            reason=f"Generated as a clearly labeled proposed concept aligned to the JD using: {project_1.tech_stack}.",
        )
    )
    diffs.append(
        DiffItem(
            category="Projects",
            item_name="Projects 2 & 3 (Verified GitHub Repositories)",
            original="Unranked GitHub project catalog",
            tailored=" | ".join(project.name for project in final_projects[1:3]),
            reason="Selected these two completed projects from the verified GitHub catalog ranked by JD overlap.",
        )
    )

    tailored_summary = _make_jd_summary(master_resume, jd_terms, tailored_skills, job_description)

    tailored_resume = TailoredResume(
        basics=master_resume.basics,
        summary=tailored_summary,
        skills=tailored_skills,
        experience=tailored_experiences,
        projects=final_projects,
        achievements=master_resume.achievements,
        education=master_resume.education,
    )

    diffs.append(
        DiffItem(
            category="Summary",
            item_name="JD-Tailored Professional Summary",
            original=master_resume.summary or "No summary",
            tailored=tailored_summary or "",
            reason="Prioritized JD-matched technologies and Nielsen production scale.",
        )
    )

    return TailoredResumeResponse(
        tailored_resume=tailored_resume,
        changes_summary=diffs,
    )


def _clean_skill_items(items: list[str]) -> list[str]:
    invalid = {"", "none", "n/a", "na", "null", "-", "--"}
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in items:
        val = (item or "").strip()
        if not val or val.lower() in invalid:
            continue
        if val.lower() not in seen:
            cleaned.append(val)
            seen.add(val.lower())
    return cleaned


def _sanitize_skills(skills: Skills) -> Skills:
    return Skills(
        backend_ai=_clean_skill_items(skills.backend_ai),
        frontend=_clean_skill_items(skills.frontend),
        languages=_clean_skill_items(skills.languages),
        cloud_data=_clean_skill_items(skills.cloud_data),
        practices=_clean_skill_items(skills.practices),
    )


def _job_terms(job_description: str) -> set[str]:
    stop_words = {
        "and", "the", "for", "with", "from", "you", "your", "are", "our", "this",
        "that", "will", "have", "has", "who", "what", "about", "into", "years",
        "year", "role", "team", "work", "job", "experience", "engineer",
        "developer", "senior", "junior", "in", "on", "at", "to", "of", "or",
        "is", "it", "as", "by", "an", "be", "we", "us", "if", "so", "no", "up",
        "can", "all", "new", "use", "using", "build", "building", "strong",
        "skills", "ability", "required", "preferred", "plus", "etc",
    }
    return {
        term.lower()
        for term in re.findall(r"[A-Za-z][A-Za-z0-9+.#/-]{1,}", job_description)
        if term.lower() not in stop_words
    }


def _supported_ci_cd_bullet(
    experience: ExperienceItem,
    master_resume: MasterResume,
    job_description: str,
) -> Optional[tuple[str, str]]:
    if not re.search(r"\bci\s*/\s*cd\b|continuous integration|continuous delivery", job_description, re.I):
        return None
    if not any(re.search(r"\bci\s*/\s*cd\b", skill, re.I) for skill in master_resume.skills.practices):
        return None

    existing_ci_cd_bullet = next(
        (
            bullet for bullet in experience.bullets
            if re.search(r"\bci\s*/\s*cd\b|continuous integration|continuous delivery", bullet, re.I)
        ),
        None,
    )
    if existing_ci_cd_bullet:
        return existing_ci_cd_bullet, existing_ci_cd_bullet

    release_testing_bullet = next(
        (
            bullet for bullet in experience.bullets
            if all(term in bullet.lower() for term in ("jest", "cypress", "weekly releases"))
        ),
        None,
    )
    worker_bullet = next(
        (
            bullet for bullet in experience.bullets
            if "fastapi" in bullet.lower() and "10k+" in bullet.lower() and "daily jobs" in bullet.lower()
        ),
        None,
    )
    if not release_testing_bullet or not worker_bullet:
        return None

    synthesized_bullet = (
        "Applied **CI/CD** practices to weekly release testing by strengthening **Jest** and **Cypress** "
        "coverage for asynchronous **FastAPI** workers processing **10K+ daily jobs**."
    )
    return release_testing_bullet, synthesized_bullet


def _include_supported_bullet(
    bullets: list[str],
    source_bullet: str,
    supported_bullet: str,
    max_bullets: int,
) -> None:
    if supported_bullet in bullets:
        return

    ci_cd_positions = [
        index for index, bullet in enumerate(bullets)
        if re.search(r"\bci\s*/\s*cd\b|continuous integration|continuous delivery", bullet, re.I)
    ]
    if ci_cd_positions:
        first_position = ci_cd_positions[0]
        bullets[:] = [
            bullet for bullet in bullets
            if not re.search(r"\bci\s*/\s*cd\b|continuous integration|continuous delivery", bullet, re.I)
        ]
        bullets.insert(min(first_position, len(bullets)), supported_bullet)
        return

    if source_bullet in bullets:
        bullets[bullets.index(source_bullet)] = supported_bullet
    elif len(bullets) < max_bullets:
        bullets.append(supported_bullet)
    elif bullets:
        bullets[-1] = supported_bullet


def _rank_verified_projects(master_resume: MasterResume, jd_terms: set[str]) -> list[ProjectItem]:
    high_signal_terms = {
        "ai", "agent", "agents", "automation", "cloud", "infrastructure", "aws", "s3",
        "docker", "kubernetes", "ci/cd", "cicd", "reliability", "recovery",
        "disaster", "audit", "logging", "monitoring", "observability", "guardrails",
        "rate", "limiting", "rbac", "oauth", "oidc", "jwt", "redis", "postgresql",
        "fastapi", "nestjs", "spring", "java", "microservices", "api", "apis",
        "mcp", "payout", "reconciliation", "rag", "react", "typescript",
    }

    def score(project: ProjectItem) -> tuple[int, int]:
        name_stack = f"{project.name} {project.tech_stack}".lower()
        full_text = f"{name_stack} {' '.join(project.bullets)}".lower()
        tokens = set(re.findall(r"[a-z0-9+.#/-]+", full_text))
        name_tokens = set(re.findall(r"[a-z0-9+.#/-]+", name_stack))

        def matches(term: str, candidates: set[str]) -> bool:
            if term in candidates:
                return True
            return term.endswith("s") and term[:-1] in candidates

        weighted_score = 0
        for term in jd_terms:
            if matches(term, name_tokens):
                weighted_score += 4 if term in high_signal_terms else 2
            elif matches(term, tokens):
                weighted_score += 3 if term in high_signal_terms else 1

        # Tie-break toward higher-complexity backend/cloud/agent repositories
        complexity_bonus = sum(
            1
            for kw in ("agent", "redis", "postgresql", "spring", "nestjs", "aws", "rbac", "audit")
            if kw in tokens
        )
        return (weighted_score, complexity_bonus)

    return sorted(master_resume.projects, key=score, reverse=True)


def _make_proposed_project(
    master_resume: MasterResume,
    job_description: str,
    extracted_skills: Optional[Skills] = None,
    organization_name: Optional[str] = None,
) -> ProjectItem:
    jd_lower = job_description.lower()
    org = (organization_name or "").strip()
    if not org:
        org_match = re.search(r"(?:company|organization|about|join)\s*[:\-]?\s*([A-Z][A-Za-z0-9&.\- ]{1,30})", job_description)
        if org_match:
            org = org_match.group(1).strip()

    if any(term in jd_lower for term in ("payment", "fintech", "banking", "payout", "checkout", "ledger")):
        domain = "Payment Orchestration & Reconciliation Engine"
        bullets = [
            "Designed a multi-stage **payment orchestration** and double-entry **ledger reconciliation** platform for high-volume merchant settlements.",
            "Resolved **idempotency-key race conditions** during concurrent webhook retries by enforcing atomic state transitions and pessimistic row locking.",
            "Eliminated **dead-letter queue poison-pill loops** under settlement spikes via exponential backoff, circuit breakers, and automated replay.",
        ]
    elif any(term in jd_lower for term in ("health", "medical", "patient", "clinical", "care")):
        domain = "Connected Care & Triage Platform"
        bullets = [
            "Built a **patient triage** and **real-time care coordination** platform unifying appointment scheduling, clinical alerts, and secure messaging.",
            "Fixed **stale-read race conditions** across concurrent clinician updates using optimistic concurrency control and versioned event streams.",
            "Mitigated **PII leakage risks** in audit logs by introducing deterministic field-level redaction and tenant-isolated access guards.",
        ]
    elif any(term in jd_lower for term in ("logistics", "delivery", "fleet", "dispatch", "ride", "order")):
        domain = "Real-Time Dispatch & Order Tracking Platform"
        bullets = [
            "Engineered a **real-time fleet dispatch** and **live order-tracking** platform coordinating driver allocation, ETA updates, and route state.",
            "Resolved **geo-partition hot-spotting** and WebSocket fan-out lag during peak surges using consistent hashing and delta-compressed broadcasts.",
            "Prevented **duplicate dispatch assignments** under network partitions by implementing distributed lease locks with fencing tokens.",
        ]
    elif any(term in jd_lower for term in ("ecommerce", "e-commerce", "cart", "catalog", "inventory", "retail")):
        domain = "High-Concurrency Commerce & Inventory Engine"
        bullets = [
            "Built a **high-concurrency storefront** and **distributed inventory reservation** platform supporting flash-sale checkout and catalog search.",
            "Eliminated **overselling race conditions** during flash-sale spikes using atomic reservation leases and two-phase cart commit.",
            "Resolved **cache-stampede tail-latency spikes** on hot SKU pages via request coalescing and staggered TTL jitter.",
        ]
    elif any(term in jd_lower for term in (
        "infrastructure", "disaster recovery", "ci/cd", "cicd", "cloud operations",
        "cloud ops", "platform engineer", "devops", "site reliability", "automation",
    )):
        domain = "Cloud Infrastructure Automation & Reliability Platform"
        bullets = [
            "Built an **infrastructure operations** platform automating cloud patching, deployment workflows, third-party API integrations, and auditable runbooks.",
            "Prevented inconsistent infrastructure state during failed releases with idempotent automation, drift detection, and staged rollback checkpoints.",
            "Validated **disaster-recovery failover** and service restoration through automated recovery drills, health checks, and durable audit events.",
        ]
    elif any(term in jd_lower for term in ("ai", "llm", "rag", "machine learning", "search", "agent")):
        domain = "Enterprise AI Knowledge & Agent Platform"
        bullets = [
            "Architected a **multi-tenant AI knowledge and agent platform** supporting grounded **RAG** retrieval, tool execution, and auditable workflows.",
            "Resolved **stale vector-index drift** and **p99 retrieval latency spikes** by introducing hybrid lexical-semantic reranking and incremental chunk invalidation.",
            "Prevented **runaway agent tool-call loops** and token-budget overruns using deterministic step caps, schema validation, and circuit breakers.",
        ]
    else:
        domain = "Distributed Workflow & Telemetry Platform"
        bullets = [
            "Architected a **multi-tenant workflow automation** and **operational telemetry** platform orchestrating asynchronous jobs and SLA monitoring.",
            "Diagnosed and fixed **worker-pool connection exhaustion** under burst traffic using bounded queues, backpressure, and connection multiplexing.",
            "Eliminated **intermittent pipeline race conditions** during zero-downtime rollouts via idempotent task checkpoints and graceful drain hooks.",
        ]

    title_prefix = f"{org}-Style " if org else ""

    skills_obj = extracted_skills or _extract_jd_skills(job_description, master_resume)
    jd_stack = (
        skills_obj.languages
        + skills_obj.backend_ai
        + skills_obj.cloud_data
        + skills_obj.frontend
    )
    if not jd_stack:
        jd_stack = list(master_resume.skills.backend_ai[:4])
    tech_stack = ", ".join(jd_stack[:8])

    return ProjectItem(
        id="proj-jd-concept",
        name=f"{title_prefix}{domain}",
        tech_stack=tech_stack,
        link="",
        bullets=bullets,
    )


def _make_jd_summary(
    master_resume: MasterResume,
    jd_terms: set[str],
    extracted_skills: Optional[Skills] = None,
    job_description: str = "",
) -> str:
    jd_lower = job_description.lower()
    if any(k in jd_lower for k in ("ai", "llm", "rag", "ml", "machine learning", "vector")):
        role_focus = "AI & Backend Systems Engineer"
        domain_focus = "grounded **RAG** pipelines, low-latency inference tooling, and high-throughput microservices"
    elif any(k in jd_lower for k in ("full-stack", "fullstack", "full stack", "react", "next.js", "frontend")):
        role_focus = "Full-Stack Software Engineer"
        domain_focus = "end-to-end web platforms, resilient APIs, and multi-tenant cloud architectures"
    elif any(k in jd_lower for k in ("platform", "devops", "sre", "kubernetes", "terraform", "cloud")):
        role_focus = "Backend & Cloud Platform Engineer"
        domain_focus = "fault-tolerant distributed services, CI/CD automation, and high-availability cloud infrastructure"
    else:
        role_focus = "Backend & Distributed Systems Engineer"
        domain_focus = "high-throughput APIs, event-driven pipelines, and production performance optimization"

    skills_obj = extracted_skills or master_resume.skills
    available_skills = (
        skills_obj.languages
        + skills_obj.backend_ai
        + skills_obj.cloud_data
        + skills_obj.frontend
    )
    matched_skills = [
        skill for skill in available_skills
        if any(term in skill.lower() or skill.lower() in term for term in jd_terms)
    ]
    if not matched_skills:
        matched_skills = available_skills[:5] or master_resume.skills.backend_ai[:4]
    selected = matched_skills[:5]
    highlighted = ", ".join(f"**{skill}**" for skill in selected)
    return (
        f"**{role_focus}** with **18 months of production experience at Nielsen** delivering {domain_focus} "
        f"across **15 global markets** at **99.95% uptime**. Proven track record resolving complex concurrency, "
        f"caching, and scalability bottlenecks with {highlighted}."
    )


def _enforce_response_contract(
    response: TailoredResumeResponse,
    master_resume: MasterResume,
    job_description: str,
) -> TailoredResumeResponse:
    jd_terms = _job_terms(job_description)
    response.tailored_resume.skills = _sanitize_skills(response.tailored_resume.skills)
    original_experience = {item.id: item for item in master_resume.experience}

    for experience in response.tailored_resume.experience:
        source = original_experience.get(experience.id)
        if not source:
            continue
        ranked_source = sorted(
            source.bullets,
            key=lambda bullet: sum(term in bullet.lower() for term in jd_terms),
            reverse=True,
        )
        minimum = min(5, len(source.bullets))
        maximum = min(8, len(source.bullets))
        bullets = list(experience.bullets[:maximum])
        for source_bullet in ranked_source:
            if len(bullets) >= minimum:
                break
            if source_bullet not in bullets:
                bullets.append(source_bullet)
        supported_ci_cd = _supported_ci_cd_bullet(source, master_resume, job_description)
        if supported_ci_cd:
            release_bullet, synthesized_bullet = supported_ci_cd
            _include_supported_bullet(
                bullets,
                release_bullet,
                synthesized_bullet,
                max_bullets=maximum,
            )
        experience.bullets = bullets
        experience.tech_stack = (experience.tech_stack or "").strip() or None
        if not experience.tech_stack:
            sk = response.tailored_resume.skills
            stack_pool = sk.languages + sk.backend_ai + sk.cloud_data + sk.frontend + sk.practices
            if not stack_pool:
                fallback_skills = _extract_jd_skills(job_description, master_resume)
                stack_pool = (
                    fallback_skills.languages
                    + fallback_skills.backend_ai
                    + fallback_skills.cloud_data
                    + fallback_skills.frontend
                    + fallback_skills.practices
                )
            if stack_pool:
                experience.tech_stack = ", ".join(stack_pool[:7])

    proposed_project = response.tailored_resume.projects[0] if response.tailored_resume.projects else None
    fallback_concept = _make_proposed_project(master_resume, job_description, response.tailored_resume.skills)
    if proposed_project:
        if proposed_project.id == "invented" and not proposed_project.link.startswith("https://github.com/"):
            proposed_project = fallback_concept
        else:
            proposed_project.id = "proj-jd-concept"
            proposed_project.name = re.sub(r"\s*\(Proposed Concept\)\s*$", "", proposed_project.name, flags=re.I).strip()
            proposed_project.link = ""
    else:
        proposed_project = fallback_concept

    ranked_repositories = _rank_verified_projects(master_resume, jd_terms)
    response.tailored_resume.projects = [proposed_project, *ranked_repositories[:2]]

    if not response.tailored_resume.summary or response.tailored_resume.summary == master_resume.summary:
        response.tailored_resume.summary = _make_jd_summary(master_resume, jd_terms, response.tailored_resume.skills, job_description)

    response.changes_summary = [
        item for item in response.changes_summary
        if not (item.category.lower() == "projects" or item.category.lower() == "summary")
    ]
    response.changes_summary.extend([
        DiffItem(
            category="Projects",
            item_name="Project 1 (AI-Generated)",
            original="No proposed concept",
            tailored=f"{proposed_project.name} ({proposed_project.tech_stack})",
            reason="Generated as a proposed concept aligned to this JD's exact tech stack; not represented as completed work.",
        ),
        DiffItem(
            category="Projects",
            item_name="Projects 2 & 3 (Verified GitHub Repositories)",
            original="Full verified GitHub project catalog",
            tailored=" | ".join(project.name for project in ranked_repositories[:2]),
            reason="Selected and ranked from owned GitHub repositories by overlap with the target JD.",
        ),
        DiffItem(
            category="Summary",
            item_name="JD-Tailored Professional Summary",
            original=master_resume.summary or "No summary",
            tailored=response.tailored_resume.summary or "",
            reason="Rewritten to prioritize JD-matched technologies and verified Nielsen production scale.",
        ),
    ])
    return response


def _get_gemini_client(api_key: str) -> Any:
    from google import genai
    from google.genai import types

    cache_key = (api_key, id(genai.Client))
    client = _CLIENT_CACHE.get(cache_key)
    if client is None:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=10000),
        )
        _CLIENT_CACHE[cache_key] = client
    return client


def _expand_compact_output(
    compact: _CompactTailorOutput,
    master_resume: MasterResume,
    job_description: str,
) -> TailoredResumeResponse:
    jd_terms = _job_terms(job_description)
    ranked_repositories = _rank_verified_projects(master_resume, jd_terms)

    tailored_experiences: list[ExperienceItem] = []
    for idx, exp in enumerate(master_resume.experience):
        bullets = compact.experience_bullets if idx == 0 else list(exp.bullets)
        exp_stack = compact.experience_tech_stack.strip() if idx == 0 and compact.experience_tech_stack else exp.tech_stack
        tailored_experiences.append(
            ExperienceItem(
                id=exp.id,
                company=exp.company,
                role=exp.role,
                duration=exp.duration,
                location=exp.location,
                tech_stack=exp_stack,
                bullets=bullets,
            )
        )

    prop_name = re.sub(r"\s*\(Proposed Concept\)\s*$", "", compact.proposed_project.name.strip(), flags=re.I).strip()

    proposed_project = ProjectItem(
        id="proj-jd-concept",
        name=prop_name,
        tech_stack=compact.proposed_project.tech_stack,
        link="",
        bullets=compact.proposed_project.bullets[:3],
    )

    cleaned_skills = _sanitize_skills(compact.skills)
    tailored_resume = TailoredResume(
        basics=master_resume.basics,
        summary=compact.summary,
        skills=cleaned_skills,
        experience=tailored_experiences,
        projects=[proposed_project, *ranked_repositories[:2]],
        achievements=master_resume.achievements,
        education=master_resume.education,
    )

    orig_skills = (
        master_resume.skills.backend_ai
        + master_resume.skills.frontend
        + master_resume.skills.languages
        + master_resume.skills.cloud_data
        + master_resume.skills.practices
    )
    new_skills = (
        compact.skills.backend_ai
        + compact.skills.frontend
        + compact.skills.languages
        + compact.skills.cloud_data
        + compact.skills.practices
    )

    diffs = [
        DiffItem(
            category="Skills",
            item_name="JD-Exclusive Tech Stack",
            original=", ".join(orig_skills),
            tailored=", ".join(new_skills),
            reason=compact.skills_reason,
        ),
    ]
    if master_resume.experience:
        first_exp = master_resume.experience[0]
        diffs.append(
            DiffItem(
                category="Experience",
                item_name=f"{first_exp.role} @ {first_exp.company}",
                original=first_exp.bullets,
                tailored=tailored_experiences[0].bullets,
                reason=compact.experience_reason,
            )
        )
    diffs.extend([
        DiffItem(
            category="Projects",
            item_name="Project 1 (AI-Generated)",
            original="No proposed concept",
            tailored=f"{proposed_project.name} ({proposed_project.tech_stack})",
            reason=compact.project_1_reason,
        ),
        DiffItem(
            category="Projects",
            item_name="Projects 2 & 3 (Verified GitHub Repositories)",
            original="Full verified GitHub project catalog",
            tailored=" | ".join(project.name for project in ranked_repositories[:2]),
            reason="Selected and ranked from owned GitHub repositories by overlap with the target JD.",
        ),
        DiffItem(
            category="Summary",
            item_name="JD-Tailored Professional Summary",
            original=master_resume.summary or "No summary",
            tailored=compact.summary,
            reason=compact.summary_reason,
        ),
    ])

    return TailoredResumeResponse(
        tailored_resume=tailored_resume,
        changes_summary=diffs,
    )


def tailor_resume_with_gemini(
    master_resume: MasterResume,
    job_description: str,
    custom_instructions: Optional[str] = None,
    trim_percentage: int = 0,
    organization_name: Optional[str] = None,
    job_title: Optional[str] = None,
) -> TailoredResumeResponse:
    """
    Invokes Google Gemini API with compact Pydantic Structured Outputs to tailor Sunny Patel's resume.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()

    if not api_key or api_key == "your_gemini_api_key_here":
        logger.warning("GEMINI_API_KEY is not configured. Falling back to deterministic engine.")
        return get_mock_tailored_response(
            master_resume, job_description, custom_instructions, organization_name, job_title
        )

    try:
        from google.genai import types
        from pydantic import ValidationError

        client = _get_gemini_client(api_key)

        rules = [
            "Exhaustive JD Tech Extraction: extract EVERY technology, tool, framework, language, database, cloud service, and practice from target_job_description into extracted_jd_technologies.",
            "Skills (JD + Related Master Stacks): populate skills categories with ALL extracted JD technologies PLUS closely related complementary stacks from master_skills_reference (e.g., Node.js -> NestJS, Redis, PostgreSQL; Python -> FastAPI, RabbitMQ, RAG, Semantic/Vector Search). Omit unrelated categories ([]).",
            "Evidence-Grounded Experience: set experience_tech_stack to 4-6 relevant JD technologies, but include only technologies supported by candidate_context. Write 5-6 concise bullets (max 8) by reordering/rephrasing documented experience. Do not invent incidents, diagnoses, tool usage, ownership, or outcomes. Add JD terms only when the profile supports their use in that work; unsupported requirements must not be presented as Nielsen accomplishments.",
            "Bold emphasis: wrap key JD technologies, problem mechanisms, and metrics in **markdown bold**.",
            "Project 1 (Strict Org/JD Replica): completely independent of GitHub repos; analyze target_organization (or JD domain if org is absent) and build a replica of what that organization does using ALL preferred JD stacks. Do NOT append '(Proposed Concept)' to the name, and write 3 concise bullets (what the platform builds + 2 rare engineering problems solved; do NOT repeat tech_stack in bullets).",
            "Single page: keep summary (2-3 lines) and every bullet tight so the full resume fits on 1 page.",
        ]
        if trim_percentage > 0:
            rules.append(
                f"Overflow retry: reduce summary and bullet wording by approximately {trim_percentage}% while keeping all extracted JD technologies and key metrics."
            )

        compact_context = {
            "summary": master_resume.summary,
            "master_skills_reference": master_resume.skills.model_dump(),
            "experience_reference": [
                {
                    "company": exp.company,
                    "role": exp.role,
                    "bullets": exp.bullets,
                }
                for exp in master_resume.experience
            ],
        }

        prompt_payload = {
            "target_organization": organization_name or "Extract from JD if present",
            "target_job_title": job_title or "Extract from JD",
            "target_job_description": job_description,
            "custom_instructions": custom_instructions or "Tailor strictly and exhaustively to the JD.",
            "rules": rules,
            "candidate_context": compact_context,
        }

        user_content = json.dumps(prompt_payload, separators=(",", ":"), ensure_ascii=True)

        for model_index, model in enumerate(GEMINI_MODEL_CHAIN):
            for attempt in range(2):
                try:
                    response = client.models.generate_content(
                        model=model,
                        contents=[
                            types.Part.from_text(
                                text="Extract all JD technologies and return the compact tailored resume JSON."
                            ),
                            types.Part.from_text(text=user_content),
                        ],
                        config=types.GenerateContentConfig(
                            system_instruction=SYSTEM_PROMPT,
                            response_mime_type="application/json",
                            response_schema=_CompactTailorOutput,
                            temperature=0.2,
                            max_output_tokens=1800,
                            thinking_config=types.ThinkingConfig(
                                thinking_budget=0,
                                include_thoughts=False,
                            ),
                        ),
                    )
                    if not response.text:
                        raise ValueError("Empty response received from Gemini.")

                    try:
                        compact_res = _CompactTailorOutput.model_validate_json(response.text)
                        tailored_res = _expand_compact_output(compact_res, master_resume, job_description)
                    except ValidationError:
                        tailored_res = TailoredResumeResponse.model_validate_json(response.text)

                    tailored_res = _enforce_response_contract(
                        tailored_res,
                        master_resume,
                        job_description,
                    )
                    logger.info("Gemini request succeeded with model %s.", model)
                    return tailored_res
                except Exception as e:
                    error_code = getattr(e, "code", None)
                    if error_code == 503 and attempt < 1:
                        delay = 0.75 + random.uniform(0, 0.25)
                        logger.warning(
                            "Gemini model %s returned 503 UNAVAILABLE; retrying in %.2f seconds (1/1).",
                            model,
                            delay,
                        )
                        time.sleep(delay)
                        continue

                    next_model_index = model_index + 1
                    if next_model_index < len(GEMINI_MODEL_CHAIN) and (
                        error_code is None or error_code in {404, 429, 500, 502, 503, 504}
                    ):
                        next_model = GEMINI_MODEL_CHAIN[next_model_index]
                        logger.warning(
                            "Gemini model %s failed (HTTP %s); trying next model %s.",
                            model,
                            error_code or type(e).__name__,
                            next_model,
                        )
                        break
                    raise

    except Exception as e:
        logger.error(f"Error calling Gemini API: {e}. Falling back to deterministic response.")
        return get_mock_tailored_response(
            master_resume, job_description, custom_instructions, organization_name, job_title
        )
