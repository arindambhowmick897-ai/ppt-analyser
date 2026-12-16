"""AI coach: slide-level facts, prompt format and the checks used to filter teacher data and score the eval."""

from app import critique
from app.analyzer import analyze_pptx
from app.profiles import get_profile
from test_smoke import make_deck
from training.coach import coach_lib, legacy_prompt


def _report():
    return analyze_pptx(make_deck(), get_profile("hackathon"), time_limit_min=3, visual=False)


def test_facts_list_weak_slides_with_their_own_words():
    rep = _report()
    facts = critique.build_facts(rep)
    coach = facts.split("SLIDES TO COACH:\n")[1]
    assert coach.startswith('Slide 4 "How it works"')  # heaviest flags first
    assert 'Text: "Our platform ingests messy spreadsheets' in coach
    assert "Slide 5 \"Screenshots\"" in coach and "2 images" in coach
    assert "OUTLINE: 1 DataPilot | 2 The Problem" in facts
    assert len(critique.coach_slides(rep)) <= critique.MAX_COACH_SLIDES
    assert len(facts) < 3000


def test_chat_format_is_shared_by_serving_and_training():
    rep = _report()
    msgs = critique.chat_messages(rep)
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "user"]
    assert msgs[-1]["content"] == critique.build_facts(rep)
    teacher = coach_lib.teacher_messages(rep)
    assert teacher[0]["content"].startswith(critique.SYSTEM_PROMPT) and teacher[1:] == msgs[1:]
    assert legacy_prompt.chat_messages(rep)[0]["content"] != critique.SYSTEM_PROMPT


def test_example_obeys_its_own_rules():
    assert coach_lib.invented_numbers(critique.EXAMPLE_ANSWER, critique.EXAMPLE_FACTS) == []
    assert len(critique.EXAMPLE_ANSWER.split()) < 190


def test_invented_numbers_and_slide_refs():
    facts = "Score: 48/100. Slide 2 (64 words). limit 30. Text: \"$9T market\" | \"40% of freight\""
    assert coach_lib.invented_numbers("1. Cut slide 2 to 30 words; keep the $9T and 40% figures.", facts) == []
    assert coach_lib.invented_numbers("Your score is 48/100; aim for 75% growth.", facts) == ["75"]
    assert coach_lib.slide_refs("Merge slides 2 and 3, then fix slide 7.") == {2, 3, 7}


def test_check_and_metrics():
    rep = _report()
    score = rep["scores"]["overall"]
    good = (
        f"Your deck scores {score}/100: contrast is strong, but small font sizes hold it back.\n\n"
        "Slide by slide:\n"
        "- Slide 4: the sentence \"Our platform ingests messy spreadsheets\" repeats; keep it once and split the rest "
        "into three short points in 24 pt. Suggested title: \"Messy spreadsheets in, clean dashboards out\".\n"
        "- Slide 5: replace the blurry screenshot with a sharp, full-width one. Suggested title: \"DataPilot in action\".\n\n"
        "Deck-wide:\n1. Add Impact and Future scope slides after slide 6.\n\nTip: Show the demo before the tech stack."
    )
    assert coach_lib.check(good, rep) == []
    m = coach_lib.metrics(good, rep)
    assert m["slides_covered"] == 2 and m["slides_grounded"] >= 1 and m["new_titles"] == 2
    assert m["invented_numbers"] == 0
    bad = good.replace("24 pt", "18 pt").replace('Suggested title: "DataPilot in action"', 'Suggested title: "A" | "B"')
    problems = coach_lib.check(bad, rep)
    assert any(p.startswith("invented_numbers") for p in problems) and "bad_title" in problems
    assert "missing_slides:4,5" in coach_lib.check(f"Your deck scores {score}/100.\n\nTip: rehearse. " + "word " * 50, rep)
