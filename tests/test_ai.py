from __future__ import annotations

import json

import httpx
import pytest

from shopstock.ai import ask, gather, get_llm, weekly_summary, weekly_summary_offline
from shopstock.ai.assistant import detect_intent, match_products
from shopstock.config import Settings


@pytest.fixture()
def facts(demo_session):
    return gather(demo_session)


@pytest.mark.parametrize(
    "q,intent",
    [
        ("What should I reorder this week?", "reorder"),
        ("what will run out soon", "stockout"),
        ("Which products lose money?", "losing"),
        ("where is my cash stuck", "cash"),
        ("How did we do this week?", "profit"),
        ("what are my best sellers", "best"),
        ("any purchase orders on the way?", "suppliers"),
        ("forecast for next month", "forecast"),
        ("give me a weekly summary", "summary"),
        ("hi there", "general"),
    ],
)
def test_intents(q, intent):
    assert detect_intent(q) == intent


def test_product_matching(facts):
    t = facts.plan.table
    assert match_products("how many PP-C-CIN-8 left?", t)["sku"].tolist() == ["PP-C-CIN-8"]
    assert "PP-C-BAL-8" in match_products("balsam fir 8oz stock", t)["sku"].tolist()
    assert match_products("hello world", t).empty


def test_offline_summary_uses_real_numbers(facts):
    text = weekly_summary_offline(facts)
    assert facts.settings.store_name in text
    assert f"{facts.week.summary['orders']:,} orders" in text
    assert "Cinnamon Clove Candle 8oz" in text  # out of stock -> in reorder list
    assert "Spa Day Gift Set" in text  # losing money


def test_offline_answers(demo_session, facts):
    off = get_llm(Settings(llm_provider="offline"))
    a = ask(demo_session, "What should I reorder this week?", llm=off, facts=facts)
    assert a.intent == "reorder" and a.table is not None and len(a.table) == len(facts.reorder)
    a = ask(demo_session, "Which products lose money?", llm=off, facts=facts)
    assert "Spa Day Gift Set" in a.text
    a = ask(demo_session, "how is the Patchouli Dream doing?", llm=off, facts=facts)
    assert a.intent == "product" and "Patchouli" in a.text
    a = ask(demo_session, "any purchase orders on the way?", llm=off, facts=facts)
    assert "PO-1001" in a.text
    assert a.provider == "Calculated from your data"


def fake_llm(provider, reply="Polished answer.", status=200):
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content) if request.content else {}
        seen["headers"] = dict(request.headers)
        if status != 200:
            return httpx.Response(status, text="boom")
        if "ollama" in provider or request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": reply}})
        if "openai" in str(request.url):
            return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})
        return httpx.Response(200, json={"content": [{"type": "text", "text": reply}]})

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


@pytest.mark.parametrize(
    "provider,key",
    [("ollama", {}), ("openai", {"openai_api_key": "sk-x"}), ("anthropic", {"anthropic_api_key": "sk-ant"})],
)
def test_llm_only_answers_unrecognised_questions(demo_session, facts, provider, key):
    http, seen = fake_llm(provider)
    llm = get_llm(Settings(llm_provider=provider, **key), http=http)
    a = ask(demo_session, "Any tips to grow my store?", llm=llm, facts=facts)
    assert a.intent == "general" and a.text == "Polished answer." and provider.title() in a.provider
    body = json.dumps(seen["body"])
    assert "Cinnamon Clove Candle 8oz" in body  # the real data is in the prompt
    assert "ONLY the facts" in body
    if provider == "anthropic":
        assert seen["headers"]["x-api-key"] == "sk-ant" and "system" in seen["body"]
    if provider == "ollama":
        assert seen["body"]["stream"] is False


def test_recognised_questions_never_rewritten(demo_session, facts):
    http, seen = fake_llm("openai", reply="All 7 products are out of stock!")
    llm = get_llm(Settings(llm_provider="openai", openai_api_key="sk"), http=http)
    a = ask(demo_session, "What should I reorder this week?", llm=llm, facts=facts)
    assert "out of stock!" not in a.text and "**" in a.text  # exact quantities kept
    assert not seen  # the LLM was not called
    assert a.provider == "Calculated from your data"


def test_llm_failure_falls_back(demo_session, facts):
    http, _ = fake_llm("openai", status=500)
    llm = get_llm(Settings(llm_provider="openai", openai_api_key="sk"), http=http)
    a = ask(demo_session, "Any tips to grow my store?", llm=llm, facts=facts)
    assert "Reorder" in a.text and "unavailable" in a.provider


def test_weekly_summary_llm_adds_intro_only(demo_session):
    http, _ = fake_llm("anthropic", reply="A strong holiday week — get the Balsam Fir reorder out today.")
    llm = get_llm(Settings(llm_provider="anthropic", anthropic_api_key="k"), http=http)
    text, who = weekly_summary(demo_session, llm=llm)
    exact = weekly_summary_offline(gather(demo_session))
    assert "A strong holiday week" in text and "intro only" in who
    assert exact.split("\n", 1)[1].strip() in text  # the exact report body is unchanged


def test_weekly_summary_rejects_intro_with_numbers(demo_session):
    http, _ = fake_llm("ollama", reply="You sold 9,999 candles and made $1M!")
    llm = get_llm(Settings(llm_provider="ollama"), http=http)
    text, who = weekly_summary(demo_session, llm=llm)
    assert "9,999" not in text and "skipped" in who


def test_auto_provider_picks_offline_without_keys_or_ollama():
    http = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503)))
    assert get_llm(Settings(llm_provider="auto", openai_api_key="", anthropic_api_key=""), http=http).provider == "offline"
    assert get_llm(Settings(llm_provider="auto", anthropic_api_key="k")).provider == "anthropic"
