from sqlalchemy.orm import Session

from app.domains.documents.model import Document
from app.domains.study.model import StudyAttempt, StudyIndex, StudyPart, StudyQuiz, StudySection

from .test_study_workflow import workspace  # noqa: F401


def _add_review_sections(db, owner_id, title, sections):
    document = Document(owner_id=owner_id, original_filename=title, stored_filename="notes.pdf")
    db.add(document)
    db.flush()
    db.add(StudyIndex(
        document_id=document.id, status="ready", page_count=len(sections), unreadable_pages=[], pages=[],
    ))
    db.flush()
    targets = {}
    for page, (name, misses) in enumerate(sections.items(), 1):
        section = StudySection(document_id=document.id, title=name, start_page=page, end_page=page)
        db.add(section)
        db.flush()
        parts = []
        for number, missed_count in enumerate(misses, 1):
            part = StudyPart(section_id=section.id, number=number, start_page=page, end_page=page, source=[])
            db.add(part)
            db.flush()
            parts.append(part.id)
            quiz = StudyQuiz(part_id=part.id, kind="initial", questions=[
                {"topic_id": topic, "correct_choice_index": 0} for topic in (1, 2, 3)
            ])
            db.add(quiz)
            db.flush()
            db.add(StudyAttempt(
                quiz_id=quiz.id, answers=[1] * missed_count + [0] * (3 - missed_count),
                total_questions=3, correct_answers=3 - missed_count,
            ))
        targets[name] = (section.id, parts)
    return document.id, targets


def test_dashboard_focus_ranks_at_most_three_owned_sections_and_picks_a_review_part(workspace):
    client, engine = workspace
    with Session(engine) as db:
        sql, sections = _add_review_sections(db, 1, "SQL.pdf", {
            "Joins": [1, 3], "Filters": [1], "Views": [0],
        })
        _add_review_sections(db, 1, "Other.pdf", {"Aggregation": [2, 1], "Nulls": [2]})
        _add_review_sections(db, 2, "Private.pdf", {"Private section": [3, 3]})
        db.commit()
        sql_public_id = str(db.get(Document, sql).public_id)

    path = "/analytics/study"
    response = client.get(path)
    assert response.status_code == 200, response.text
    targets = response.json()["review_targets"]
    assert [(row["section_title"], row["missed_concepts"]) for row in targets] == [
        ("Joins", 4), ("Aggregation", 3), ("Nulls", 2),
    ]
    section_id, parts = sections["Joins"]
    assert targets[0] == {
        "document_id": sql, "document_public_id": sql_public_id,
        "document_title": "SQL.pdf", "section_id": section_id,
        "section_title": "Joins", "part_id": parts[1], "missed_concepts": 4,
    }

    filtered = client.get(path, params={"document_id": sql}).json()["review_targets"]
    assert [(row["section_title"], row["missed_concepts"]) for row in filtered] == [("Joins", 4), ("Filters", 1)]
    assert client.get(path, headers={"X-Test-User": "2"}, params={"document_id": sql}).status_code == 404
