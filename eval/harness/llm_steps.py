"""
Single-shot answer generation (configs 1-3) and the LLM judge.

Both use temperature 0, prompts stored in eval/prompts/, and pydantic validation with
one retry on malformed output.
"""

import json
import re
from pathlib import Path
from typing import Any, List, Literal, Optional

from google.genai import types as genai_types
from pydantic import BaseModel, Field, ValidationError

from app.agent.schemas import Analysis

PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"
GENERATE_PROMPT = (PROMPTS_DIR / "generate.txt").read_text(encoding="utf-8")
JUDGE_PROMPT = (PROMPTS_DIR / "judge.txt").read_text(encoding="utf-8")

MAX_EVIDENCE_CHARS = 8000
STEP_NUMBER = re.compile(r"^\s*\d+[.)]\s*")  # strips "1. " / "2) " prefixes before renumbering
JSON_CONFIG = genai_types.GenerateContentConfig(temperature=0.0, response_mime_type="application/json")


def _fill(template: str, **values: str) -> str:
    for key, value in values.items():
        template = template.replace("{" + key + "}", value)
    return template


def _clean(text: str) -> str:
    text = re.sub(r"^```(?:json)?\s*", "", (text or "").strip(), flags=re.IGNORECASE)
    return re.sub(r"\s*```$", "", text).strip()


def _text(response: Any) -> str:
    try:
        return response.text or ""
    except Exception:
        return ""


# ------------------------------------------------------------------ generation

class GenerationResult(BaseModel):
    analysis: Optional[Analysis] = None
    schema_valid: bool = False
    schema_retried: bool = False
    error: Optional[str] = None


def format_context(chunks: List[Any]) -> str:
    return "\n\n".join(f"[article_id={c.article_id}] {c.content}" for c in chunks) or "(no excerpts retrieved)"


def generate_answer(client: Any, model: str, title: str, description: str, chunks: List[Any]) -> GenerationResult:
    prompt = _fill(GENERATE_PROMPT, title=title, description=description, context=format_context(chunks))
    contents: List[Any] = [prompt]
    result = GenerationResult()
    for attempt in range(2):
        response = client.models.generate_content(model=model, contents=contents, config=JSON_CONFIG)
        raw = _text(response)
        try:
            result.analysis = Analysis.model_validate_json(_clean(raw))
            result.schema_valid = True
            return result
        except (ValidationError, json.JSONDecodeError, ValueError) as e:
            result.error = f"schema validation failed: {str(e)[:300]}"
            if attempt == 0:
                result.schema_retried = True
                contents = [prompt, raw[:400], f"That response failed validation: {str(e)[:300]}. Return ONLY the corrected JSON object."]
    return result


# ------------------------------------------------------------------ judge

class StepJudgement(BaseModel):
    index: int
    supported: bool


class JudgeOutput(BaseModel):
    verdict: Literal["correct", "partially_correct", "wrong"]
    rationale: str = ""
    steps: List[StepJudgement] = Field(default_factory=list)


class JudgeResult(BaseModel):
    verdict: Optional[str] = None
    rationale: str = ""
    steps_total: int = 0
    steps_unsupported: int = 0
    unsupported_step_indexes: List[int] = Field(default_factory=list)
    error: Optional[str] = None


def judge_answer(
    client: Any,
    model: str,
    title: str,
    description: str,
    reference_resolution: str,
    analysis: Analysis,
    evidence: str,
) -> JudgeResult:
    steps = analysis.suggested_steps
    prompt = _fill(
        JUDGE_PROMPT,
        title=title,
        description=description,
        reference_resolution=reference_resolution,
        root_cause=analysis.root_cause,
        steps="\n".join(f"{i}. {STEP_NUMBER.sub('', s)}" for i, s in enumerate(steps, start=1)) or "(no steps)",
        evidence=(evidence or "(no evidence retrieved)")[:MAX_EVIDENCE_CHARS],
    )
    last_error = ""
    for _ in range(2):
        response = client.models.generate_content(model=model, contents=prompt, config=JSON_CONFIG)
        try:
            out = JudgeOutput.model_validate_json(_clean(_text(response)))
        except (ValidationError, json.JSONDecodeError, ValueError) as e:
            last_error = str(e)[:300]
            continue
        supported = {s.index: s.supported for s in out.steps}
        # A step the judge did not return a decision for counts as unsupported.
        unsupported = [i for i in range(1, len(steps) + 1) if not supported.get(i, False)]
        return JudgeResult(
            verdict=out.verdict,
            rationale=out.rationale,
            steps_total=len(steps),
            steps_unsupported=len(unsupported),
            unsupported_step_indexes=unsupported,
        )
    return JudgeResult(error=f"judge output invalid after retry: {last_error}")
