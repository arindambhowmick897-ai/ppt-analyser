"""Purpose profiles: what "good" looks like for each kind of deck."""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace


@dataclass(frozen=True)
class Section:
    name: str
    # Natural-language description used for semantic matching.
    description: str
    # Lower-case keywords; a hit in a slide title counts as a strong match.
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    max_words_per_slide: int
    min_font_pt: float
    slides_per_min: float
    expected_sections: tuple[Section, ...] = field(default_factory=tuple)
    purpose_note: str = ""

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "max_words_per_slide": self.max_words_per_slide,
            "min_font_pt": self.min_font_pt,
            "slides_per_min": self.slides_per_min,
            "expected_sections": [s.name for s in self.expected_sections],
        }


def _s(name: str, description: str, *keywords: str) -> Section:
    return Section(name, description, tuple(k.lower() for k in keywords))


PROFILES: dict[str, Profile] = {
    "hackathon": Profile(
        key="hackathon",
        label="Hackathon pitch",
        max_words_per_slide=40,
        min_font_pt=24,
        slides_per_min=1.0,
        expected_sections=(
            _s("Problem", "The problem or pain point being solved and who has it", "problem", "pain", "challenge"),
            _s("Solution", "Our solution, product or idea and how it solves the problem", "solution", "idea", "our product", "introducing"),
            _s("Demo", "Product demo, screenshots, walkthrough or how it works", "demo", "walkthrough", "how it works", "screenshot"),
            _s("Tech stack & architecture", "Technology stack, system architecture, APIs, models and implementation", "tech stack", "architecture", "built with", "technology", "implementation"),
            _s("Impact", "Impact, benefits, users helped, metrics or use cases", "impact", "benefit", "use case", "results"),
            _s("Future scope", "Future scope, roadmap, next steps and planned features", "future", "roadmap", "next steps", "scope"),
            _s("Team", "Team members, roles and who built it", "team", "about us", "members"),
        ),
    ),
    "college": Profile(
        key="college",
        label="College / class",
        max_words_per_slide=60,
        min_font_pt=20,
        slides_per_min=1.0,
        expected_sections=(
            _s("Introduction", "Introduction, topic overview, agenda and objectives", "introduction", "intro", "overview", "agenda", "objective"),
            _s("Background", "Background, context, definitions and key concepts", "background", "context", "definition", "concept"),
            _s("Main content", "Main discussion, analysis, examples and key points", "analysis", "discussion", "example", "case study"),
            _s("Conclusion", "Conclusion, summary and key takeaways", "conclusion", "summary", "takeaway"),
            _s("References", "References, bibliography, sources and citations", "references", "bibliography", "sources", "citations"),
        ),
    ),
    "viva": Profile(
        key="viva",
        label="Project review / viva",
        max_words_per_slide=50,
        min_font_pt=20,
        slides_per_min=1.0,
        expected_sections=(
            _s("Introduction", "Introduction to the project, motivation and objectives", "introduction", "motivation", "objective"),
            _s("Problem statement", "Problem statement and project scope", "problem statement", "problem", "scope"),
            _s("Literature review", "Literature survey, existing systems and related work", "literature", "survey", "existing system", "related work"),
            _s("Methodology", "Proposed methodology, system design, block diagram and workflow", "methodology", "proposed", "system design", "block diagram", "workflow"),
            _s("Implementation", "Implementation details, modules, hardware or software used", "implementation", "modules", "hardware", "software"),
            _s("Results", "Results, outputs, testing, performance and discussion", "results", "output", "testing", "performance"),
            _s("Conclusion & future work", "Conclusion and future enhancements", "conclusion", "future work", "future scope", "enhancement"),
            _s("References", "References and citations", "references", "bibliography", "citations"),
        ),
    ),
    "investor": Profile(
        key="investor",
        label="Investor pitch",
        max_words_per_slide=30,
        min_font_pt=28,
        slides_per_min=0.5,
        expected_sections=(
            _s("Problem", "Customer problem and pain point", "problem", "pain"),
            _s("Solution", "Product or solution and value proposition", "solution", "product", "value proposition"),
            _s("Market size", "Market size, TAM SAM SOM and opportunity", "market", "tam", "sam", "som", "opportunity"),
            _s("Business model", "Business model, revenue, pricing and monetization", "business model", "revenue", "pricing", "monetization"),
            _s("Traction", "Traction, users, growth, customers and milestones", "traction", "growth", "customers", "milestones", "users"),
            _s("Competition", "Competitive landscape, competitors and differentiation", "competition", "competitors", "landscape", "differentiation"),
            _s("Go-to-market", "Go-to-market strategy, distribution and customer acquisition", "go-to-market", "gtm", "distribution", "acquisition", "marketing"),
            _s("Team", "Founding team and advisors", "team", "founders", "advisors"),
            _s("Financials", "Financial projections, unit economics and runway", "financials", "projections", "unit economics", "runway"),
            _s("The ask", "Funding ask, use of funds and investment", "ask", "raising", "use of funds", "investment", "funding"),
        ),
    ),
    "research": Profile(
        key="research",
        label="Research / conference",
        max_words_per_slide=50,
        min_font_pt=20,
        slides_per_min=1.0,
        expected_sections=(
            _s("Motivation", "Introduction, motivation and research question", "introduction", "motivation", "research question"),
            _s("Related work", "Related work and prior art", "related work", "prior work", "background", "literature"),
            _s("Method", "Proposed method, approach and model", "method", "approach", "model", "framework"),
            _s("Experiments", "Experimental setup, datasets and baselines", "experiment", "setup", "dataset", "baseline", "evaluation"),
            _s("Results", "Results, quantitative and qualitative findings", "results", "findings", "ablation"),
            _s("Conclusion", "Conclusion, limitations and future work", "conclusion", "limitations", "future work"),
            _s("References", "References and citations", "references", "bibliography"),
        ),
    ),
    "custom": Profile(
        key="custom",
        label="Custom purpose / rubric",
        max_words_per_slide=50,
        min_font_pt=20,
        slides_per_min=1.0,
        expected_sections=(
            _s("Introduction", "Introduction, overview and objectives", "introduction", "overview", "objective"),
            _s("Main content", "Main points, analysis and supporting evidence", "analysis", "details", "evidence"),
            _s("Conclusion", "Conclusion, summary and takeaways", "conclusion", "summary", "takeaway"),
        ),
    ),
}

_BULLET_RE = re.compile(r"^\s*(?:[-*•●▪>]+|\(?\d+[.)]|\(?[a-zA-Z][.)])\s*")
_MARKS_RE = re.compile(r"[\(\[]?\s*\d+(?:\.\d+)?\s*(?:marks?|pts?|points?|%)\s*[\)\]]?", re.IGNORECASE)
_STOPWORDS = {"the", "and", "of", "a", "an", "to", "in", "for", "on", "with", "is", "are", "be", "how", "well", "clear", "clarity"}


def parse_rubric(rubric: str, max_criteria: int = 15) -> list[Section]:
    """Turn a pasted grading rubric into section criteria (one per line / bullet / semicolon)."""
    if not rubric or not rubric.strip():
        return []
    parts: list[str] = []
    for line in rubric.replace(";", "\n").splitlines():
        line = _MARKS_RE.sub("", _BULLET_RE.sub("", line)).strip(" :-\t")
        if len(line) >= 3:
            parts.append(line)
    sections: list[Section] = []
    seen: set[str] = set()
    for text in parts[:max_criteria]:
        name = text.split(":")[0].strip()[:60] or text[:60]
        if name.lower() in seen:
            continue
        seen.add(name.lower())
        words = [w for w in re.findall(r"[a-zA-Z][a-zA-Z\-]+", name.lower()) if w not in _STOPWORDS]
        sections.append(Section(name=name, description=text, keywords=tuple(words[:4])))
    return sections


def get_profile(key: str, custom_purpose: str | None = None, rubric: str | None = None) -> Profile:
    """Resolve a profile; `custom` uses the rubric's criteria as expected sections when given."""
    key = (key or "").strip().lower()
    if key not in PROFILES:
        raise KeyError(f"Unknown profile '{key}'. Choose one of: {', '.join(PROFILES)}")
    profile = PROFILES[key]
    if key == "custom":
        criteria = parse_rubric(rubric or "")
        if criteria:
            profile = replace(profile, expected_sections=tuple(criteria))
        if custom_purpose:
            profile = replace(profile, purpose_note=custom_purpose.strip()[:500])
    return profile


def list_profiles() -> list[dict]:
    return [p.to_dict() for p in PROFILES.values()]
