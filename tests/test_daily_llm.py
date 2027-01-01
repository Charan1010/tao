from __future__ import annotations

import json
from datetime import date

import pytest

from backend.providers.azure_llm import LlmResponse, Usage
from backend.storage.daily_budget import LocalDailyBudget
from backend.storage.workflow_state import StateConflict
from backend.workflows.daily_approval import JudgeRequest
from backend.workflows.daily_budget import BudgetExceeded, BudgetPolicy
from backend.workflows.daily_llm import (
    BoundedDailyText,
    DailyIndependentJudge,
    DailyTopicGenerator,
    TextLimit,
    TextPrice,
)

DAY = date(2027, 1, 1)
POLICY = BudgetPolicy(
    policy_id="tao-test",
    version="test-rates",
    daily_microusd=1000,
    monthly_microusd=3000,
)
PRICE = TextPrice(
    version="test-rates", input_microusd_per_million=10_000, output_microusd_per_million=20_000
)
LIMIT = TextLimit(max_input_tokens=8192, max_output_tokens=512)
TOPICS = {
    "candidates": [
        {
            "question": "How can we respond wisely to uncertainty?",
            "theme": "action",
            "corpus_hint": "gita",
        },
        {
            "question": "How should we choose lasting good?",
            "theme": "choice",
            "corpus_hint": "katha",
        },
        {
            "question": "How does attention shape a decision?",
            "theme": "attention",
            "corpus_hint": "yoga",
        },
    ]
}


class FakeModel:
    offline_only = True

    def __init__(self, response=TOPICS, *, usage=None, error=False):
        self.response, self.error = response, error
        self.usage = usage or Usage(calls=1, input_tokens=500, output_tokens=150)
        self.calls = []

    async def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.error:
            raise TimeoutError
        return LlmResponse(json.dumps(self.response), usage=self.usage, finish_reason="stop")


def adapter(tmp_path, model, *, enabled=True, policy=POLICY):
    return BoundedDailyText(
        model, LocalDailyBudget(tmp_path), policy, PRICE, LIMIT, enabled=enabled
    )


async def test_disabled_and_budget_rejected_before_model_call(tmp_path):
    model = FakeModel()
    with pytest.raises(StateConflict, match="disabled"):
        await DailyTopicGenerator(adapter(tmp_path, model, enabled=False)).propose(DAY, [])
    with pytest.raises(BudgetExceeded):
        await DailyTopicGenerator(
            adapter(tmp_path, model, policy=POLICY.model_copy(update={"daily_microusd": 1}))
        ).propose(DAY, [])
    assert not model.calls


async def test_bounded_topic_output_and_duplicate_call(tmp_path):
    model = FakeModel()
    text = adapter(tmp_path, model)
    result = await DailyTopicGenerator(text).propose(DAY, [])
    assert len(result) == 3
    assert model.calls[0][1]["max_output_tokens"] == LIMIT.max_output_tokens
    assert "response_schema" in model.calls[0][1]
    assert await text.ledger.exposure(POLICY.policy_id, DAY) == (8, 8)
    with pytest.raises(StateConflict, match="already reserved"):
        await DailyTopicGenerator(text).propose(DAY, [])
    assert len(model.calls) == 1


async def test_unknown_outcome_retains_full_reservation(tmp_path):
    model = FakeModel(error=True)
    text = adapter(tmp_path, model)
    with pytest.raises(StateConflict, match="uncertain"):
        await DailyTopicGenerator(text).propose(DAY, [])
    expected = PRICE.cost(LIMIT.max_input_tokens, LIMIT.max_output_tokens)
    assert await text.ledger.exposure(POLICY.policy_id, DAY) == (expected, expected)
    with pytest.raises(StateConflict, match="already reserved"):
        await DailyTopicGenerator(text).propose(DAY, [])
    assert len(model.calls) == 1


async def test_independent_judge_uses_exact_request_and_distinct_call(tmp_path):
    request = JudgeRequest(
        script_sha256="a" * 64,
        context_sha256="b" * 64,
        central_question="Why act?",
        script={"opening": "Can we act without certainty?"},
        context={"evidence": {"id": "E01", "translation": "source text"}},
    )
    model = FakeModel(
        {
            "script_sha256": request.script_sha256,
            "context_sha256": request.context_sha256,
            "source_alignment": 4,
            "hook_and_payoff": 4,
            "accessible_narrative": 4,
            "relevance": 4,
            "evidence_ids": ["E01"],
            "blocking_issues": [],
            "rationale": "Offline test: supported quote and specific source-backed interpretation.",
        }
    )
    judge = DailyIndependentJudge(
        adapter(tmp_path, model),
        day=DAY,
        episode_identity="episode-test",
        evaluator_version="judge-test-1",
    )
    assessed = await judge.assess(request)
    assert assessed.script_sha256 == request.script_sha256
    assert json.loads(model.calls[0][0][1]["content"]) == request.model_dump(mode="json")
    assert judge.version == "judge-test-1"


async def test_missing_usage_and_invalid_response_do_not_retry(tmp_path):
    model = FakeModel(usage=Usage(calls=1))
    text = adapter(tmp_path, model)
    with pytest.raises(StateConflict, match="usage unavailable"):
        await DailyTopicGenerator(text).propose(DAY, [])
    assert len(model.calls) == 1


async def test_unmarked_real_model_refused_before_reservation(tmp_path):
    model = FakeModel()
    model.offline_only = False
    text = adapter(tmp_path, model)
    with pytest.raises(StateConflict, match="Actual paid daily model transport"):
        await DailyTopicGenerator(text).propose(DAY, [])
    assert not model.calls
    assert await text.ledger.exposure(POLICY.policy_id, DAY) == (0, 0)
