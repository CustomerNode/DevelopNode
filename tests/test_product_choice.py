"""A pick between things to buy shows every choice: its picture, price and
shop page, each on its own section of one comparison page.  A card that
links or pictures only the recommended choice is sent back, because the
user would have to look the others up.  Every card here is made up."""

from engine import handoff_rules as R
from engine import smart_termination as S


def _card(replies, look=None):
    return {
        "type": "needs_you",
        "path": ["Garden", "Watering"],
        "title": "Watering kit",
        "headline": "Three watering kits for the back garden, one recommended.",
        "needs": {
            "kind": "decision",
            "ask": "Which watering kit for the back garden?",
            "why": "The drip kit wastes the least water.",
            "look": look if look is not None else [
                {"label": "Drip kit at the shop", "kind": "link", "url": "https://shop.example.com/drip"}],
            "replies": replies,
        },
    }


def _reply(key, label, screens=None, rec=False):
    r = {"key": key, "label": label, "reply": f"Going with {label}.",
         "what": "A kit that waters the beds on a timer.",
         "gain": "Less hose dragging every summer evening.",
         "verdict": "Cheaper to run than the others in dry weeks."}
    if screens:
        r["screens"] = screens
    if rec:
        r["recommended"] = True
    return r


def _screen(key):
    return [{"label": "Kit", "url": f"/static/scratch/watering-kits.html#{key}", "device": "web"}]


def test_priced_choices_with_one_shared_link_are_sent_back():
    card = _card([_reply("A", "Drip kit, about $60", rec=True),
                  _reply("B", "Sprinkler set, $35"),
                  _reply("C", "Soaker hoses, £20")])
    p = R.product_choice_problem(card)
    assert p and "things to buy" in p
    assert "Sprinkler set" in p
    assert any("things to buy" in x for x in R.format_problems(card))


def test_only_some_choices_with_screens_is_still_sent_back():
    card = _card([_reply("A", "Drip kit, about $60", _screen("A"), rec=True),
                  _reply("B", "Sprinkler set, $35")])
    p = R.product_choice_problem(card)
    assert p and "Sprinkler set" in p and "Drip kit" not in p


def test_every_priced_choice_with_its_own_section_passes():
    card = _card([_reply("A", "Drip kit, about $60", _screen("A"), rec=True),
                  _reply("B", "Sprinkler set, $35", _screen("B")),
                  _reply("C", "Soaker hoses, 20 dollars", _screen("C"))])
    assert R.product_choice_problem(card) is None


def test_a_monthly_plan_counts_as_a_price():
    card = _card([_reply("A", "Basic plan at 9/mo", rec=True),
                  _reply("B", "Family plan at 15/month")])
    assert R.product_choice_problem(card)


def test_choices_without_prices_are_left_to_the_other_checks():
    card = _card([_reply("A", "Keep the current timer", rec=True),
                  _reply("B", "Move the timer to mornings")])
    assert R.product_choice_problem(card) is None


def test_one_priced_choice_is_not_a_shopping_pick():
    card = _card([_reply("A", "Buy a new valve for $8", rec=True),
                  _reply("B", "Patch the old valve myself")])
    assert R.product_choice_problem(card) is None


def test_not_a_decision_is_ignored():
    card = _card([_reply("A", "Drip kit, about $60"), _reply("B", "Sprinkler set, $35")])
    card["needs"]["kind"] = "approve"
    assert R.product_choice_problem(card) is None


def test_a_shopping_page_needs_no_now_section(tmp_path, monkeypatch):
    page = tmp_path / "watering-kits.html"
    page.write_text('<section data-option="A">Drip</section><section data-option="B">Spray</section>')
    monkeypatch.setattr(R, "_SCRATCH_DIR", tmp_path)
    card = _card([_reply("A", "Drip kit, about $60", _screen("A"), rec=True),
                  _reply("B", "Sprinkler set, $35", _screen("B"))],
                 look=[{"label": "Kits", "kind": "link", "url": "/static/scratch/watering-kits.html"}])
    assert R.screens_like_now_problem(card) is None


def test_both_instruction_texts_name_the_rule():
    assert "things to buy" in R.INSTRUCTIONS
    assert "things to buy" in S.INSTRUCTIONS
