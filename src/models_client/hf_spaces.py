"""HF Space Specialist Model Client:
- Space 1: feder-cr/jev (jevos-v5) for <90% classification & routing decisions
- Space 2: GLiNER ONNX INT8 for open-list entity extraction (required_skills, past_companies, education)
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from src.schemas import FounderRecord, JobRecord, StartupRecord

REVIEW_THRESHOLD = 0.45


class SpecialistModelClient:
    def __init__(
        self,
        jevos_url: str | None = None,
        gliner_url: str | None = None,
        hf_token: str | None = None,
    ) -> None:
        self.jevos_url = (jevos_url or os.getenv("JEVOS_SPACE_URL") or "").rstrip("/")
        self.gliner_url = (gliner_url or os.getenv("GLINER_SPACE_URL") or "").rstrip("/")
        self.hf_token = hf_token or os.getenv("HF_TOKEN")

    def _headers(self) -> dict[str, str]:
        h = {"Content-Type": "application/json"}
        if self.hf_token:
            h["Authorization"] = f"Bearer {self.hf_token}"
        return h

    async def ask_jevos(self, client: httpx.AsyncClient, state: dict[str, Any] | str, questions: dict[str, Any]) -> dict[str, Any] | None:
        if not self.jevos_url:
            return None
        endpoint = f"{self.jevos_url}/v1/systemone" if not self.jevos_url.endswith("/v1/systemone") else self.jevos_url
        try:
            r = await client.post(
                endpoint,
                headers=self._headers(),
                json={"model": "jev-latest", "state": state, "questions": questions},
                timeout=45,
            )
            if r.status_code == 200:
                return r.json().get("answers") or {}
        except Exception:
            pass
        return None

    async def extract_gliner_batch(
        self,
        client: httpx.AsyncClient,
        items: list[dict[str, Any]],
        labels: list[str],
        threshold: float = 0.36,
    ) -> list[list[dict[str, Any]]] | None:
        if not self.gliner_url or not items:
            return None
        endpoint = f"{self.gliner_url}/ner/batch" if not self.gliner_url.endswith("/ner/batch") else self.gliner_url
        try:
            r = await client.post(
                endpoint,
                headers=self._headers(),
                json={"items": items, "labels": labels, "threshold": threshold},
                timeout=60,
            )
            if r.status_code == 200:
                return r.json().get("results")
        except Exception:
            pass
        return None

    async def classify_startup(self, client: httpx.AsyncClient, s: StartupRecord) -> StartupRecord:
        if s.liveness_status == "parked":
            return s
        questions = {
            "primary_category": {
                "type": "choice",
                "instructions": "Classify the company into its closest primary sector.",
                "criteria": {
                    "devtools_infra": "Developer tools, APIs, databases, cloud, or software engineering infra",
                    "ai_agents": "AI models, voice/chat agents, or AI-first platforms",
                    "fintech": "Payments, lending, payroll, billing, or financial infrastructure",
                    "b2b_saas": "Enterprise or business workflow SaaS, analytics, CRM, productivity",
                    "health_bio": "Healthcare, pharmacy, biotech, medical, or life sciences",
                    "consumer_marketplace": "Consumer apps, gaming, media, marketplaces, real estate",
                    "civic_nonprofit_edu": "Nonprofit, civic tech, government, or education",
                    "hardware_industrial": "Physical hardware, robotics, electronics, manufacturing",
                },
            },
            "ai_tier": {
                "type": "choice",
                "instructions": "Classify AI adoption based ONLY on explicit evidence.",
                "criteria": {
                    "ai_native": "Core product is an AI model, agent, or AI-first platform",
                    "ai_enabled": "Software/SaaS with explicit AI assistants, copilot, or vector/AI features",
                    "non_ai": "Product does not center on AI",
                },
            },
            "business_model": {
                "type": "choice",
                "instructions": "Classify primary customer and revenue model.",
                "criteria": {
                    "b2b_saas": "Software, APIs, or cloud platform sold to businesses/developers",
                    "fintech_tx": "Financial services, payments, or transaction fee business",
                    "consumer_b2c": "Sold directly to consumers/patients",
                    "hardware_mfg": "Physical hardware or manufacturing",
                    "nonprofit_org": "Nonprofit or foundation",
                },
            },
            "pricing_model": {
                "type": "choice",
                "instructions": "Classify pricing model from evidence.",
                "criteria": {
                    "freemium_usage": "Free tier plus usage-based or tiered pro plans",
                    "subscription": "Paid SaaS seat or flat subscription",
                    "transaction_fee": "Percentage or per-transaction fee",
                    "enterprise_custom": "Custom enterprise quotes or contracts",
                },
            },
        }
        ans = await self.ask_jevos(client, {
            "name": s.name,
            "one_liner": s.one_liner,
            "description": (s.description or "")[:900],
            "tags": s.smart_tags,
        }, questions)
        if not ans:
            return s

        confs = []
        for field_name in ("primary_category", "ai_tier", "business_model", "pricing_model"):
            val = ans.get(field_name) or {}
            choice = val.get("choice")
            conf = float(val.get("confidence") or 0.0)
            if choice:
                setattr(s, field_name, choice)
                s.field_sources[field_name] = f"jevos:{conf:.2f}"
                confs.append(conf)

        avg_conf = sum(confs) / len(confs) if confs else 0.0
        s.classification_confidence = round(avg_conf, 3)
        s.classification_route = "review" if (confs and min(confs) < REVIEW_THRESHOLD) else "auto"
        s.compute_hash()
        return s

    async def enrich_unresolved_job(self, client: httpx.AsyncClient, j: JobRecord) -> JobRecord:
        """ONLY ask jevos-v5 for fields that code normalizer left None (<90% ambiguous cases)."""
        qs: dict[str, Any] = {}
        if not j.role_family:
            qs["role_family"] = {
                "type": "choice",
                "instructions": "Classify job role family. Do NOT classify Sales, Customer Success, Support, or Partnerships as engineering unless writing production code daily.",
                "criteria": {
                    "engineering": "Software, hardware, civil, electrical, or platform engineering",
                    "ai_ml": "ML engineer, AI engineer, data scientist, research scientist",
                    "product_design": "Product manager, program manager, product designer, UX",
                    "gtm_sales": "Account executive, sales, marketing, customer success, support, partnerships",
                    "operations_people": "Finance, legal, compliance, HR, recruiting, admin, operations",
                },
            }
        if not j.seniority:
            qs["seniority"] = {
                "type": "choice",
                "instructions": "Classify seniority from title and experience requirements.",
                "criteria": {
                    "junior_intern": "Intern, junior, new grad, or 0-2 years",
                    "mid": "Standard IC role without Senior/Lead/Manager",
                    "senior": "Senior IC (5+ years)",
                    "staff_lead": "Staff, principal, lead, or architect",
                    "manager_exec": "Manager, head, director, VP, or executive",
                },
            }
        if not j.workplace_type:
            qs["workplace_type"] = {
                "type": "choice",
                "instructions": "Classify workplace policy from location and description.",
                "criteria": {
                    "remote": "Fully remote",
                    "hybrid": "Hybrid on-site + remote",
                    "onsite": "On-site / in-office required",
                },
            }
        if not qs:
            j.classification_confidence = 1.0
            j.classification_route = "auto"
            return j

        ans = await self.ask_jevos(client, {
            "title": j.title,
            "department": j.department,
            "location": j.location_raw,
            "description": (j.description_plain or "")[:1000],
        }, qs)
        if not ans:
            return j

        confs = []
        for field_name in qs:
            val = ans.get(field_name) or {}
            choice = val.get("choice")
            conf = float(val.get("confidence") or 0.0)
            if choice:
                setattr(j, field_name, choice)
                j.field_sources[field_name] = f"jevos:{conf:.2f}"
                confs.append(conf)
        j.is_remote = j.is_remote or (j.workplace_type == "remote")
        j.classification_confidence = round(min(confs), 3) if confs else None
        j.classification_route = "review" if (confs and min(confs) < REVIEW_THRESHOLD) else "auto"
        j.compute_hash()
        return j

    async def extract_jobs_skills(self, client: httpx.AsyncClient, jobs: list[JobRecord], company_name: str) -> None:
        tech_jobs = [j for j in jobs if j.role_family in ("engineering", "ai_ml") and j.description_plain]
        if not tech_jobs or not self.gliner_url:
            return
        payload = [{"id": j.global_id, "text": (j.description_plain or "")[:5600]} for j in tech_jobs]
        res = await self.extract_gliner_batch(
            client, payload,
            labels=["programming language", "cloud service", "database", "software framework", "developer tool"],
            threshold=0.38,
        )
        if not res:
            return
        co_low = company_name.lower()
        for j, ents in zip(tech_jobs, res):
            skills = sorted({
                e["text"].strip() for e in ents
                if len(e.get("text", "").strip()) > 1
                and e["text"].strip().lower() != co_low
                and not e["text"].strip().lower().startswith(("technical ", "strong ", "superior "))
            })
            j.required_skills = skills
            j.field_sources["required_skills"] = "gliner"

    async def extract_founders_entities(self, client: httpx.AsyncClient, founders: list[FounderRecord], company_name: str) -> None:
        if not founders or not self.gliner_url:
            return
        payload = [
            {"id": f.name_key, "text": f"{f.full_name}. Title: {f.title}. Bio: {f.bio or ''}. Past: {', '.join(f.past_companies)}"}
            for f in founders
        ]
        res = await self.extract_gliner_batch(client, payload, labels=["company", "university", "job title"], threshold=0.35)
        if not res:
            return
        co_low = company_name.lower()
        for f, ents in zip(founders, res):
            companies = sorted({e["text"].strip() for e in ents if e["label"] == "company" and e["text"].strip().lower() != co_low})
            unis = sorted({e["text"].strip() for e in ents if e["label"] == "university"})
            if companies and not f.past_companies:
                f.past_companies = companies
                f.field_sources["past_companies"] = "gliner"
            if unis:
                f.education = unis
                f.field_sources["education"] = "gliner"
            if any("founder" in (e.get("text") or "").lower() for e in ents if e["label"] == "job title") and f.past_companies:
                f.is_repeat_founder = True
