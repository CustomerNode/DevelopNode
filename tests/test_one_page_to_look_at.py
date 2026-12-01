"""A card that asks one question opens ONE page (src/engine/handoff_rules.py,
look_pages_problem).

Every page in an Approve or Decide card's needs.look is drawn as its own
button, so two or three pages read as several equal calls to action beside
the one answer the card waits for.  Several pages to judge go on one review
page that frames each of them; that page is the only link.  The names, pages
and pictures below are made up.
"""

import copy

from engine import handoff_rules as hr


def _page(label, path):
    return {"label": label, "kind": "link", "url": f"http://127.0.0.1:7123{path}"}


def _pic(label, name):
    return {"label": label, "kind": "image", "url": f"/static/scratch/{name}.png"}


TWO_PAGES = {
    "type": "needs_you",
    "path": ["Bakery site"], "title": "Spring menu pages",
    "headline": "The bakery site's new spring menu and order pages need an OK before they go live.",
    "needs": {
        "kind": "approve",
        "ask": "OK the new menu and order pages?",
        "why": "They replace the pages customers see.",
        "next": "On OK they go live.",
        "look": [_page("Menu page", "/menu/"), _page("Order page", "/order/"),
                 _pic("Menu page", "menu"), _pic("Order page", "order")],
        "replies": [{"key": "A", "label": "OK them", "reply": "OK them", "recommended": True},
                    {"key": "B", "label": "Not yet", "reply": "Not yet"}],
    },
}


def test_an_approve_opening_two_pages_is_sent_back():
    p = hr.look_pages_problem(TWO_PAGES)
    assert p and "2 pages" in p and "one review page" in p


def test_one_review_page_with_two_pictures_passes():
    c = copy.deepcopy(TWO_PAGES)
    c["needs"]["look"] = [{"label": "Menu and order pages", "kind": "link",
                           "url": "/static/scratch/spring-menu-review.html"},
                          _pic("Menu page", "menu"), _pic("Order page", "order")]
    assert hr.look_pages_problem(c) is None


def test_a_decision_opening_a_second_page_is_sent_back():
    c = copy.deepcopy(TWO_PAGES)
    c["needs"]["kind"] = "decision"
    c["needs"]["look"] = [{"label": "Three directions", "url": "/static/scratch/bakery-v1.html"},
                          {"label": "Copy of the site", "url": "/static/scratch/bakery-copy.html"}]
    assert hr.look_pages_problem(c)


def test_an_action_with_two_pages_is_left_alone():
    c = copy.deepcopy(TWO_PAGES)
    c["needs"]["kind"] = "action"
    assert hr.look_pages_problem(c) is None


def test_pictures_alone_are_not_pages():
    c = copy.deepcopy(TWO_PAGES)
    c["needs"]["look"] = [_pic("Menu page", "menu"), _pic("Order page", "order")]
    assert hr.look_pages_problem(c) is None


def test_the_card_check_reports_it():
    assert any("opens 2 pages" in p for p in hr.format_problems(TWO_PAGES))


def test_both_instructions_say_one_page():
    from engine import smart_termination as st
    flat = lambda t: " ".join(t.split())
    assert flat(hr.INSTRUCTIONS).count("A Decide or Approve card opens ONE page") == 1
    assert flat(st.INSTRUCTIONS).count("A Decide or Approve card opens ONE page") == 2
