"""derive_title must match the frontend's generateTitle (frontend/src/__tests__/title.test.ts)."""

from app.services.conversations import FALLBACK_TITLE, derive_title


def test_titles_match_the_frontend_rules():
    assert derive_title("  where is my order?  ") == "Where is my order"
    assert derive_title("Hi there, I want to return my dress") == "I want to return my dress"
    assert derive_title("hello! can I cancel ORD-100005") == "Can I cancel ORD-100005"
    assert derive_title("refund\n\n   status") == "Refund status"
    assert derive_title("My package was marked as delivered yesterday afternoon but I never received it at my "
                        "front door") == "My package was marked as delivered yesterday…"


def test_fallback_title():
    assert derive_title("hi!") == FALLBACK_TITLE
    assert derive_title("   ") == FALLBACK_TITLE
    assert derive_title(None) == FALLBACK_TITLE
