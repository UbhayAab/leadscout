from __future__ import annotations

import os
from pathlib import Path
from .team_size import size_signals


def keyword_insights(company: dict, pages: list[dict], services: str = "") -> dict:
    text = " ".join([company.get("name", ""), *(p.get("text", "") for p in pages)]).lower()
    signals = {
        "operations": ("operations", "supply chain", "warehouse", "logistics", "inventory"),
        "growth": ("customers", "growth", "expansion", "marketing", "revenue"),
        "digital transformation": ("digital", "automation", "platform", "software", "technology"),
        "customer experience": ("customer", "support", "service", "experience", "community"),
        "compliance": ("compliance", "regulatory", "privacy", "security", "quality"),
        "hiring and capacity": ("careers", "hiring", "team", "join us", "open roles"),
    }
    matches = [label for label, terms in signals.items() if any(term in text for term in terms)]
    service_terms = [term.strip().lower() for term in services.splitlines() if term.strip() and not term.strip().startswith("#")]
    matched_services = [term for term in service_terms if term in text]
    return {"company_id": company["company_id"], "summary": " ".join((company.get("name", ""), "is a company with public information available on its website.")).strip(),
        "size_signals": size_signals(pages, company["company_id"]),
        "likely_pain_points": matches[:4], "service_matches": matched_services[:8],
        "method": "deterministic_keyword_fallback", "source_pages": [p["url"] for p in pages if p.get("company_id") == company["company_id"]]}


def _llm_text(provider: str, prompt: str, api_key: str) -> str:
    if provider == "openai":
        from openai import OpenAI
        response = OpenAI(api_key=api_key).responses.create(model=os.getenv("LEADSCOUT_OPENAI_MODEL", "gpt-6.3-astra"), input=prompt)
        return response.output_text
    if provider == "anthropic":
        import anthropic
        response = anthropic.Anthropic(api_key=api_key).messages.create(model=os.getenv("LEADSCOUT_ANTHROPIC_MODEL", "claude-sonnet-5"), max_tokens=700, messages=[{"role": "user", "content": prompt}])
        return "\n".join(block.text for block in response.content if getattr(block, "type", "") == "text")
    raise ValueError("LLM provider must be none, openai, or anthropic")


def enrich_companies(companies: list[dict], pages: list[dict], config: dict) -> list[dict]:
    section = config.get("enrich", {})
    provider = section.get("provider", "none")
    services_path = Path(config["_campaign_dir"]) / section.get("services_file", "services.md")
    services = services_path.read_text(encoding="utf-8") if services_path.exists() else ""
    prompt_template = Path(__file__).with_name("company_insights.md").read_text(encoding="utf-8")
    output = []
    for company in companies:
        own_pages = [p for p in pages if p.get("company_id") == company["company_id"]]
        base = keyword_insights(company, own_pages, services)
        if provider == "none":
            output.append(base)
            continue
        env = "LEADSCOUT_OPENAI_API_KEY" if provider == "openai" else "LEADSCOUT_ANTHROPIC_API_KEY"
        key = os.environ.get(env)
        if not key:
            output.append(base)
            continue
        excerpt = "\n".join(f"[{p.get('kind')}] {p.get('url')}\n{p.get('text', '')[:4000]}" for p in own_pages[:8])
        prompt = prompt_template.replace("{{COMPANY}}", company.get("name", "")).replace("{{DOMAIN}}", company.get("domain", "")).replace("{{SERVICES}}", services[:8000]).replace("{{PAGES}}", excerpt[:20000])
        try:
            answer = _llm_text(provider, prompt, key)
            output.append({**base, "summary": answer[:6000], "method": provider})
        except Exception as exc:
            output.append({**base, "llm_error": type(exc).__name__})
    return output
