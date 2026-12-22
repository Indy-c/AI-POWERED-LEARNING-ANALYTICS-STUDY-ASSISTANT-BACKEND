import json
from types import SimpleNamespace

import pytest

from app.domains.ai_generation import service as ai_service
from app.domains.ai_generation.service import (
    generate_basic_flashcards,
    generate_basic_quiz,
    generate_basic_summary,
)

def test_generate_basic_summary_cleans_whitespace():
    document_text = "This   is\n\nstudy   material."
    summary = generate_basic_summary(document_text)

    assert summary == "This is study material."

def test_generate_basic_flashcards_returns_question_and_answer():
    flashcards = generate_basic_flashcards("Photosynthesis helps plants make food.")

    assert len(flashcards) == 1
    assert flashcards[0]["question"] == "What is the main idea of this document?"
    assert "Photosynthesis" in flashcards[0]["answer"]

def test_generate_basic_quiz_returns_question_choices_and_answer():
    questions = generate_basic_quiz("Cash flow is important for small businesses.")

    assert len(questions) == 1
    assert questions[0]["question"] == "What is this study material mainly about?"
    assert len(questions[0]["choices"]) == 4
    assert questions[0]["correct_answer"] in questions[0]["choices"]

@pytest.mark.parametrize(
    ("generate", "gemini_result"),
    [
        pytest.param(
            ai_service.generate_gemini_summary,
            {"sections": [
                {"topic": "Planning", "points": ["Start with the deadline.", "  Set\nweekly goals."]},
                {"topic": "Active reading", "points": ["Explain each idea in your own words."]},
            ]},
            id="summary",
        ),
        pytest.param(
            ai_service.generate_gemini_quiz,
            [
                {
                    "question": "What runs automatically after a database event?",
                    "choices": ["Trigger", "View", "Index", "Join"],
                    "correct_answer": "Trigger",
                }
            ],
            id="quiz",
        ),
    ],
)
def test_gemini_generation_covers_long_document(monkeypatch, generate, gemini_result):
    filler = "Study material. " * 625  # 10,000 characters
    document_text = (
        f"START_JOIN\n{filler}\n"
        f"MIDDLE_HAVING\n{filler}\n"
        "END_TRIGGER"
    )
    prompts = []
    def fake_generate_content(model, contents, config=None):
        prompts.append(contents)
        if generate is ai_service.generate_gemini_summary:
            assert config.response_mime_type == "application/json"
            assert config.response_schema is not None
        return SimpleNamespace(text=json.dumps(gemini_result))

    fake_client = SimpleNamespace(
        models=SimpleNamespace(generate_content=fake_generate_content)
    )
    monkeypatch.setattr(ai_service, "get_gemini_client", lambda: fake_client)

    result = generate(document_text)
    if generate is ai_service.generate_gemini_summary:
        assert result == (
            "### Planning\n- Start with the deadline.\n- Set weekly goals.\n\n"
            "### Active reading\n- Explain each idea in your own words."
        )
    else:
        assert result == gemini_result

    assert len(prompts) == 1
    sent_text = prompts[0].split("\nStudy material:\n", 1)[1].removesuffix("\n")
    assert len(sent_text) <= 12_000
    assert "START_JOIN" in sent_text
    assert "MIDDLE_HAVING" in sent_text
    assert "END_TRIGGER" in sent_text


def test_study_context_preserves_text_at_character_limit():
    document_text = " Study material\n" * 750

    assert ai_service._select_study_context(document_text) == document_text


@pytest.mark.parametrize("sections", [
    [],
    [{"topic": "Planning", "points": [" "]}],
    [{"topic": "Planning", "points": ["One tip."] * 4}],
    [{"topic": "Planning", "points": ["One tip."]}] * 5,
])
def test_summary_rejects_empty_or_oversized_notes(monkeypatch, sections):
    response = SimpleNamespace(text=json.dumps({"sections": sections}))
    client = SimpleNamespace(models=SimpleNamespace(generate_content=lambda **_: response))
    monkeypatch.setattr(ai_service, "get_gemini_client", lambda: client)

    with pytest.raises(ValueError):
        ai_service.generate_gemini_summary("Set weekly goals.")
