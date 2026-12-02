"""
Regression tests for the study-plan dialog showing "no study plan was returned".

The provider (DeepSeek flash/v4) answers in two phases: a hidden reasoning
trace first, then the visible content. Both are charged to the same
max_tokens budget, so a 1200-token cap was fully consumed by reasoning and the
call returned HTTP 200 with an empty string. The dialog rendered that empty
string as "no study plan was returned", which hid the real cause.

These tests pin the three guarantees of the fix:
  1. small completion caps are lifted above the reasoning floor;
  2. an empty answer cut short by the budget raises instead of returning "";
  3. the recommendation node never persists an empty plan.
"""
import httpx
import pytest

from app.services import llm_client
from app.services import recommendation_service


def _response(choice: dict) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [choice]},
        request=httpx.Request("POST", "https://example.invalid/v1/chat/completions"),
    )


def test_small_caps_are_lifted_above_the_reasoning_floor():
    assert llm_client._effective_max_tokens(32) == llm_client.MIN_COMPLETION_TOKENS
    assert llm_client._effective_max_tokens(1200) == llm_client.MIN_COMPLETION_TOKENS


def test_generous_caps_are_left_alone():
    generous = llm_client.MIN_COMPLETION_TOKENS + 2000
    assert llm_client._effective_max_tokens(generous) == generous


def test_no_cap_stays_no_cap():
    assert llm_client._effective_max_tokens(None) is None


def test_budget_exhausted_empty_answer_is_an_error_not_a_blank_plan():
    response = _response({
        "message": {"role": "assistant", "content": "", "reasoning_content": "x" * 900},
        "finish_reason": "length",
    })
    with pytest.raises(llm_client.LLMRequestError) as excinfo:
        llm_client._parse_completion_text(response)
    assert "reasoning" in str(excinfo.value).lower()


def test_empty_content_with_a_clean_finish_is_still_an_empty_string():
    response = _response(
        {"message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}
    )
    assert llm_client._parse_completion_text(response) == ""


def test_truncated_but_non_empty_answer_is_returned_as_is():
    response = _response(
        {"message": {"role": "assistant", "content": "# Plan"}, "finish_reason": "length"}
    )
    assert llm_client._parse_completion_text(response) == "# Plan"


async def test_plan_node_never_returns_an_empty_plan(monkeypatch):
    """A blank completion must not reach the dialog as a blank plan."""

    async def blank_completion(*_args, **_kwargs) -> str:
        return "   "

    monkeypatch.setattr(llm_client, "chat_completion", blank_completion)

    state = recommendation_service.RecommendationState(
        chat_id="chat",
        chat_title="Test Space",
        weak_topics=["路由型的主要目标是什么？", "树型主要增强哪项能力？"],
        study_plan="",
    )
    result = await recommendation_service.generate_study_plan_node(state)
    plan = result["study_plan"]

    assert plan.strip(), "an empty plan is what made the dialog say nothing came back"
    assert "- 路由型的主要目标是什么？" in plan


async def test_topicless_chat_reports_success_instead_of_a_blank_plan(monkeypatch):
    async def must_not_be_called(*_args, **_kwargs):
        raise AssertionError("no weak topics means no LLM call")

    monkeypatch.setattr(llm_client, "chat_completion", must_not_be_called)

    state = recommendation_service.RecommendationState(
        chat_id="chat", chat_title="Clean Run", weak_topics=[], study_plan=""
    )
    result = await recommendation_service.generate_study_plan_node(state)
    assert result["study_plan"].strip()