from app.ai.content_generator import _parse_json
from app.ai.schemas import StructuredContent
from app.marketing.formatter import format_content
from app.marketing.reviewer import ContentReviewer, normalized_content_hash


def sample_content(**overrides):
    content = {
        "title": "Proposal planning",
        "category": "educational_tips",
        "objective": "educate",
        "target_audience": "university students",
        "topic": "Planning a research proposal",
        "hook": "Start with a clear research question.",
        "body": "A focused question can help you plan your methods.\n\nWrite down what evidence you need before choosing a method.",
        "call_to_action": "What helps you narrow a topic?",
        "hashtags": ["research", "study_skills"],
        "suggested_media": None,
        "suggested_publication_time": None,
        "campaign_id": None,
        "requires_fact_check": False,
        "quality_notes": [],
    }
    content.update(overrides)
    return content


def test_structured_content_parses_and_rejects_unknown_fields() -> None:
    content = StructuredContent.model_validate(sample_content())
    assert content.category == "educational_tips"
    try:
        StructuredContent.model_validate({**sample_content(), "untrusted": "unexpected"})
    except Exception as exc:
        assert "Extra inputs are not permitted" in str(exc)
    else:
        raise AssertionError("unexpected AI fields must be rejected")


def test_json_parser_accepts_fenced_response_and_rejects_array() -> None:
    assert _parse_json('```json\n{"title":"A"}\n```') == {"title": "A"}
    try:
        _parse_json('[{"title":"A"}]')
    except ValueError as exc:
        assert "JSON object" in str(exc)
    else:
        raise AssertionError("array response must not be accepted as one post")


def test_formatter_escapes_untrusted_text_and_balances_tags() -> None:
    rendered = format_content(sample_content(title="<script>alert(1)</script>"))[0]
    assert "&lt;script&gt;" in rendered
    assert "<script>" not in rendered
    assert rendered.count("<b>") == rendered.count("</b>")
    assert "&amp;" not in rendered


def test_formatter_splits_long_posts_within_telegram_limit() -> None:
    content = sample_content(body=("methodology & design " * 500))
    messages = format_content(content)
    assert len(messages) > 1
    assert all(len(message.encode("utf-16-le")) // 2 <= 4096 for message in messages)
    assert all(message.count("<b>") == message.count("</b>") for message in messages)


def test_reviewer_blocks_guarantees_and_unverified_testimonials() -> None:
    reviewer = ContentReviewer()
    strategy = {"prohibited_claims": []}
    guaranteed = StructuredContent.model_validate(sample_content(body="We guarantee you will get an A."))
    assert reviewer.review(guaranteed, strategy, [])['blocked']
    testimonial = StructuredContent.model_validate(sample_content(category="verified_testimonials", body="A student said our help was perfect."))
    result = reviewer.review(testimonial, strategy, [])
    assert result['blocked']
    assert "authorized source text" in result['blocking_issues'][0]


def test_reviewer_hashes_normalized_content_for_duplicate_detection() -> None:
    first = StructuredContent.model_validate(sample_content())
    second = StructuredContent.model_validate(sample_content(title="Proposal planning!", body="A focused question can help you plan your methods.\n\nWrite down what evidence you need before choosing a method."))
    assert normalized_content_hash(first) == normalized_content_hash(second)
    result = ContentReviewer().review(second, {"prohibited_claims": []}, ["educational_tips: " + " ".join([first.title, first.hook, first.body])])
    assert result["normalized_text_hash"] == normalized_content_hash(second)

