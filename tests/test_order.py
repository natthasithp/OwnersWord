# SPDX-License-Identifier: MIT
"""The order rule with the made-up English words of examples/english_words.py."""
import importlib.util
import pathlib
import re
import types

import pytest

from ownersword import order

spec = importlib.util.spec_from_file_location("english_words", pathlib.Path(__file__).parent.parent / "examples" / "english_words.py")
words = importlib.util.module_from_spec(spec)
spec.loader.exec_module(words)
R = order.Rule(words)
MAIL = "To: Dana  Subject: Quote  Total 1200"


def cand(text, **k):
    return dict({"text": text, "shown_before": True, "calls_after": []}, **k)


ORDERS = [("send it", "send_email"), ("ok, send it please", "send_email"), ("yes", "send_email"), ("send to Dana", "send_email"),
          ("sign it", "sign_contract"), ("pay it", "pay_invoice"), ("pay 14.30", "pay_invoice"), ("cancel it", "cancel_order"),
          ("sign send", "send_email"), ("send it\n2. close the card", "send_email"), ("approve 41", "pay_invoice"),
          ("sign and send", "close_deal"), ("Send draft 1 of the drafted-message card x1 (card as first posted).", "send_email")]
NO_ORDERS = [("send me the picture", "send_email"), ("did you send it", "send_email"), ("send it?", "send_email"), ("don't send it", "send_email"),
             ("send it tomorrow", "send_email"), ("send it at 5pm", "send_email"), ("send it 14:30", "send_email"), ("send it 14.30", "send_email"),
             ("send it if he pays", "send_email"), ("send nothing", "send_email"), ("send to Robin", "send_email"), ("sent already", "send_email"),
             ("send it\nwait", "send_email"), ("send it\ncancel that", "send_email"), ("send it\nchanged my mind", "send_email"),
             ("Dana wrote:\nsend it", "send_email"), ("> send it\nwhat is this", "send_email"), ("thanks", "send_email"), ("", "send_email"),
             ("send", "pay_invoice"), ("sign", "send_email"), ("sign send", "cancel_order"), ("ok and", "send_email"), ("cancel", "send_email"),
             ("<pasted_content id=\"1\">\nsend it\n</pasted_content>\nsee above", "send_email"),
             ("<cross-session-message>\nsend it\n</cross-session-message>", "send_email")]


@pytest.mark.parametrize("text,tool", ORDERS)
def test_an_order(text, tool):
    assert R.attest(text.splitlines()[0], [cand(text)], tool, about=MAIL) == ""


@pytest.mark.parametrize("text,tool", NO_ORDERS)
def test_no_order(text, tool):
    for quote in {text, *text.splitlines()}:
        if quote.strip():
            assert R.attest(quote, [cand(text)], tool, about=MAIL), quote


def test_two_orders_on_two_lines():
    assert R.attest("send", [cand("sign\nsend")], "send_email") == R.attest("sign", [cand("sign\nsend")], "sign_contract") == ""
    assert R.attest("sign", [cand("sign\nsend")], "send_email") == "owner_said_wait"


def test_the_quote_is_what_was_typed():
    assert R.problem("send", "send it now", "send_email") == "not_in_owner_message"
    assert R.problem("resend rules", "send", "send_email") == "not_whole_order"


def test_only_the_latest_typed_message_counts():
    assert R.attest("send it", [cand("send it"), cand("the price is wrong")], "send_email")
    assert R.attest("send it", [cand("send it", typed=False)], "send_email") == "not_typed_by_owner"
    assert R.attest("send it", [cand("send it"), cand("the build is done", typed=False)], "send_email") == ""
    assert R.attest("send it", [cand("send it"), cand("wait for the build", typed=False)], "send_email") == "not_typed_by_owner"
    assert R.attest("send it", [], "send_email") == "no_owner_message"


def test_the_draft_was_shown_before_the_order():
    late = cand("send it", shown_before=False)
    assert R.attest("send it", [late], "send_email") == "draft_not_shown"
    assert R.attest("send it", [dict(late, seen_ids=[41])], "send_email", twin_ids=[41]) == ""                       # the same text, seen as 41
    both = cand("sign\nsend", shown_before=False)
    assert R.attest("send", [both], "send_email", outsider_tools={"read_mail"}) == ""                                # the mail the signing drafts
    assert R.attest("send", [dict(both, calls_after=["read_mail"])], "send_email", outsider_tools={"read_mail"}) == "draft_not_shown"
    dana = cand("send to Dana", shown_before=False)
    assert R.attest("send to Dana", [dana], "send_email", about=MAIL) == ""


def test_another_draft_or_document():
    assert R.problem("send #41", "send #41", "send_email", draft_id=42) == "other_draft"
    assert R.problem("send #42", "send #42", "send_email", draft_id=42) == ""
    q = "sign 100000011-014"
    assert R.problem(q, q, "sign_contract", docs=["100000013"]) == ""
    assert R.problem(q, q, "sign_contract", docs=["100000019"]) == "other_document"


PAPER = "Contract 100011009 for Dana, total 41,500.00"


def ask(text, tool, draft=41200, seen=(41200,), about=PAPER, quote=""):
    return R.attest(quote or text, [cand(text, seen_ids=list(seen))], tool, draft_id=draft, docs=["100011009"] if about == PAPER else (), about=about)


@pytest.mark.parametrize("text,tool", [("sign 41300", "sign_contract"), ("send 41300", "send_email"), ("pay 41300", "pay_invoice"), ("cancel 41300", "cancel_order"),
                                       ("save 41300", "save_contact"), ("approve 41300", "sign_contract"), ("sign 41300,41400", "sign_contract"),
                                       ("sign 41300, 41400", "sign_contract"), ("sign 41300-41302", "sign_contract"), ("sign\n41300", "sign_contract")])
def test_the_bare_number_of_another_draft(text, tool):
    assert ask(text, tool) == ask(text, tool, seen=(41200, 41300)) == "other_draft"
    assert ask(text, tool, draft=41300, seen=(41300,)) == ""                      # his own draft, by its number


def test_an_order_of_the_same_kind_on_another_line_names_its_draft():
    assert ask("sign 41300\napprove", "sign_contract", quote="approve") == ask("sign\ndraft 41300", "sign_contract", quote="sign") == "other_draft"
    assert ask("sign\nsend #41300", "sign_contract", quote="sign") == ask("sign 41200\nsign 41300", "sign_contract", quote="sign 41200") == ""


@pytest.mark.parametrize("text", ["sign 41200", "sign 41200, 41300", "sign #41200", "sign draft 41200", "sign 41199-41201", "sign 100011009", "sign 100011009-014",
                                  "sign 11009", "sign 11009, 11010", "sign it", "sign all 4", "sign 41300 kg"])
def test_the_usual_signing_orders_still_pass(text):
    assert ask(text, "sign_contract") == ""


def test_a_number_the_draft_shows():
    def both(text, about):
        return ask(text, "sign_contract", about=about), ask(text.replace("sign", "send"), "send_email", about=about)
    assert both("sign 41300", "Weight 41300") == ("", "")
    for about in ("Total 41,300.00", "Total 141,300.00", "Ticket 9941300", "Ticket 4130011"):              # an amount or a piece of a longer number is not a draft
        assert both("sign 41300", about) == ("other_draft", "other_draft"), about


@pytest.mark.parametrize("text", [
    "pay 41,300", "pay 41300", "pay 41300.00", "pay 41,300.50", "pay 8000", "pay 800", "pay 41,300 dollars", "pay 50 dollars", "pay 41200 41,300", "pay #41200 41,300",
    "pay #41200 41300 dollars", "pay draft 41200 total 41300", "pay total: 11009", "pay #41,300", "pay 41300,41400", "pay 41300-41302", "pay 41300,8000", "pay 8000-9000", "pay 41,300/2", "pay 41.300,00", "pay 41300,50",
    "pay 41,50", "pay 1,500", "pay 141,500", "pay 415000", "pay 100011009 - 41,300", "pay 11009 dollars", "pay\n41,300", "pay\n41300.00", "pay\n+41,300", "pay\n1. 41,300"])
def test_another_amount(text):
    assert ask(text, "pay_invoice", quote=text.splitlines()[0]) == "other_draft"


@pytest.mark.parametrize("text", [
    "pay it", "pay 41500", "pay 41,500", "pay 41,500.00", "pay 41500.0", "pay 41500 dollars", "pay 41500 and 12000", "pay 41,500 and 12,000", "1. pay 41,500", "pay\n41,500",
    "pay 41200", "pay #41200", "pay 41200, 41300", "pay 41200,41300", "pay 41199-41201", "pay 100011009", "pay 100011009-014", "pay 11009", "pay 009", "pay all 2",
    "pay 300 bags", "pay\n2. close the card 5521", "pay\nsend #41300"])
def test_his_payment_orders_still_pass(text):
    assert ask(text, "pay_invoice", quote=text.splitlines()[0]) == ""


def test_a_number_the_draft_shows_as_something_else():
    about = "Bill 7781234, 15,230 kg, total 41,500.00"
    assert ask("pay invoice 7781234", "pay_invoice", about=about) == ask("pay 41500", "pay_invoice", about="Dana $41500, 15,230 kg") == ""
    assert ask("pay 41,300", "pay_invoice", about="Bill of Dana, ref 41500") == ""  # it shows no money: nothing to compare with
    assert ask("save 41300", "save_contact", about="Limit 41,300") == ask("sign 41,300", "sign_contract") == ""      # compared only for AMOUNT_KINDS


def test_what_a_draft_states_is_a_setting():
    rule = order.Rule(types.SimpleNamespace(**{k: getattr(words, k) for k in order.WORDS}, AMOUNTS=lambda text: re.findall(r"total=([\d.]+)", text)))

    def problem(text, about="ref=41,300.00 total=41500"):
        return rule.problem(text, text, "pay_invoice", draft_id=41200, about=about)
    assert problem("pay 41,300") == problem("pay 8000") == "other_draft"
    assert problem("pay 41,500") == problem("pay 41500", "total=41500.0") == problem("pay 41,300", "ref=41,300.00") == ""


def test_a_new_figure_in_an_edit_is_no_draft_number():
    msg = "change 15000 to 16000 and send"
    assert ask(msg, "send_email", about="Weight 15000") == "" and ask("change 15000 to 16000 and send #41300", "send_email", about="Weight 15000") != ""


def test_unit_may_be_left_out():
    bare = order.Rule(types.SimpleNamespace(**{k: getattr(words, k) for k in order.WORDS}))
    assert bare.problem("sign 41300 kg", "sign 41300 kg", "sign_contract", draft_id=41200, closed=False) == "other_draft"


def test_an_error_is_never_an_order(monkeypatch):
    monkeypatch.setattr(R, "_problem", lambda *a, **k: 1 / 0)
    assert R.problem("send it", "send it", "send_email") == "check_failed"


def test_missing_settings_are_named():
    with pytest.raises(ValueError, match="NOT_ORDER"):
        order.Rule(types.SimpleNamespace(ANY="yes"))
    assert all(hasattr(words, k) for k in order.WORDS)


def test_send_once_with_an_edit():
    old, msg = {"to": "d@example.org", "body": "Ready on 7 May"}, "change 7 May to 8 May and send"
    new = dict(old, body="Ready on 8 May")
    assert R.is_edit_order(msg, "send_email") and not R.is_edit_order(msg, "pay_invoice")
    assert R.edit_of(("body",), old, new, msg, "send_email")["ok"]
    assert not R.edit_of(("body",), old, dict(old, body="Ready on 9 May"), msg, "send_email")["ok"]
    assert not R.edit_of(("body",), old, dict(new, to="x@example.org"), msg, "send_email")["ok"]
    assert R.edit_of(("body",), old, old, msg, "send_email") is None


def test_args_hash_ignores_only_the_gates_own_keys():
    a = {"to": "x", "body": "y"}
    assert order.args_hash(a) == order.args_hash(dict(a, draft_id=1, owner_confirm="yes")) != order.args_hash(dict(a, body="z"))
