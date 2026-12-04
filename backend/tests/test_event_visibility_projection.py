from app.api._projections import filter_event_visible
from app.domain.enums import Viewpoint


def test_structured_public_event_visible_to_country_view():
    event = {"visibility": {"mode": "public", "country_ids": []}}
    assert filter_event_visible(event, Viewpoint.COUNTRY_VIEW, "asteria")


def test_structured_restricted_event_only_visible_to_listed_country():
    event = {"visibility": {"mode": "restricted", "country_ids": ["asteria"]}}
    assert filter_event_visible(event, Viewpoint.COUNTRY_VIEW, "asteria")
    assert not filter_event_visible(event, Viewpoint.COUNTRY_VIEW, "borea")


def test_structured_god_event_hidden_from_country_view():
    event = {"visibility": {"mode": "god", "country_ids": []}}
    assert not filter_event_visible(event, Viewpoint.COUNTRY_VIEW, "asteria")
    assert filter_event_visible(event, Viewpoint.GOD_VIEW, None)
