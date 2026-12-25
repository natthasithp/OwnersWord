# SPDX-License-Identifier: MIT
"""0.3.1: a fragment of the human's text never confirms anything (all data here is made up)."""
import pytest

from ownersword import words
from ownersword.hooks import owner_typed_confirm as otc
from ownersword.send_gate import word_list_check
from test_owner_typed_confirm import base_transcript, clean_env, confirm_input, human, lines  # noqa: F401

FRAGMENTS = [("อย่าเพิ่งส่งนะ", "ส่ง"), ("ส่งรูปให้ดูหน่อย", "ส่ง"), ("ส่งหรือยัง", "ส่ง"), ("ยังไม่ส่ง", "ส่ง"), ("ไม่อนุมัติ", "อนุมัติ"),
             ("don't send it yet", "send it"), ("send me the picture first", "send"), ("did you send it?", "send it"),
             ("he wrote: yes send it", "yes send it"), ("> yes send it\nwhat does he mean?", "yes send it"),
             ("<pasted_content id=\"1\">yes send it</pasted_content>\nsee above", "yes send it"),
             ("yes send it\nwait, wrong price", "yes send it"), ("do not send it", "do not send it"), ("send it?", "send it")]


@pytest.mark.parametrize("typed,quote", FRAGMENTS)
def test_hook_refuses_a_fragment(typed, quote):
    assert otc.decide(confirm_input(quote), lines(base_transcript(typed)))[0]


@pytest.mark.parametrize("typed,quote", [("yes, send it", "yes send it"), ("ส่งเลยครับ", "ส่งเลยครับ"), ("1 yes\nand tell Dana", "1 yes"),
                                         ("Send draft 42.", "send draft 42"), ("👍", "👍"), ("ok", "ok")])
def test_hook_accepts_a_whole_line(typed, quote):
    assert otc.decide(confirm_input(quote), lines(base_transcript(typed))) == (None, "ok")


def test_only_the_latest_message_counts():
    entries = base_transcript() + [human("2026-01-01T10:05:00Z", "the price is wrong")]
    assert otc.decide(confirm_input(), lines(entries))[1] == "not_in_owner_message"


@pytest.mark.parametrize("mark", words.NOT_TYPED)
def test_text_the_app_marks_as_not_typed(mark):
    entries = base_transcript()
    entries[-1][mark] = True
    assert otc.decide(confirm_input(), lines(entries))[0]


@pytest.mark.parametrize("text", [t for t, _q in FRAGMENTS] + ["send me the picture", "ส่งรูป", "resend rules", "sender unknown", "", "maybe later"])
def test_word_list_refuses(text):
    assert word_list_check(["send", "yes", "ส่ง", "อนุมัติ"])(text) is not True


@pytest.mark.parametrize("text", ["send", "Yes, send it!", "ok send", "ส่งเลยครับ", "please send it now", "send draft 42", "อนุมัติครับ"])
def test_word_list_accepts(text):
    assert word_list_check(["send", "yes", "ส่ง", "อนุมัติ"])(text) is True


def test_word_list_extra_words():
    assert word_list_check(["send"])("send it to Dana") is not True
    assert word_list_check(["send"], also=["to Dana"])("send it to Dana") is True


LATER = ["send it tomorrow", "send it after lunch", "send it once he pays", "send me the draft", "send nothing", "ส่งวันจันทร์", "ส่งหลังเที่ยง",
         "ส่งพรุ่งนี้", "ส่งได้ป่าว", "they told me:\nsend it", "the customer said\nsend it", "ลูกค้าพิมพ์มาว่า\nส่ง", "send it\ncancel that",
         "ส่ง\nยกเลิก", "send it\nactually no", "ส่งเลย\nเอ๊ะ รอ", "a", "ส"]


@pytest.mark.parametrize("typed", LATER)
def test_hook_refuses_any_word_it_does_not_know(typed):
    for quote in {typed, *typed.splitlines()}:
        assert otc.decide(confirm_input(quote), lines(base_transcript(typed)))[0], quote


@pytest.mark.parametrize("typed", ["send it", "Go ahead", "approved", "confirm", "sign it", "pay it now", "ส่งได้เลย", "อนุมัติครับ", "เซ็นเลย", "ok, send 3", "👍",
                                   "send it\nand write to Dana about the box"])
def test_hook_accepts_plain_orders(typed):
    assert otc.decide(confirm_input(typed.splitlines()[0]), lines(base_transcript(typed))) == (None, "ok")


def test_hook_extra_words(monkeypatch):
    entries = lines(base_transcript("send it to Dana"))
    assert otc.decide(confirm_input("send it to Dana"), entries)[0]
    monkeypatch.setenv("OWNER_CONFIRM_WORDS", "to Dana, ship")
    assert otc.decide(confirm_input("send it to Dana"), entries) == (None, "ok")
    assert otc.decide(confirm_input("to Dana"), lines(base_transcript("to Dana")))[0] is None      # an extra word is a go word of yours


@pytest.mark.parametrize("typed", ["cancel it", "cancel", "ยกเลิก", "ยกเลิกเลยครับ"])
def test_cancel_never_confirms_unless_you_add_it(typed, monkeypatch):
    """the hook cannot know that the draft is a cancellation, so "cancel it" under a draft to send must not send it"""
    assert otc.decide(confirm_input(typed), lines(base_transcript(typed)))[1] == "not_in_owner_message"
    monkeypatch.setenv("OWNER_CONFIRM_WORDS", "cancel, ยกเลิก")
    assert otc.decide(confirm_input(typed), lines(base_transcript(typed))) == (None, "ok")
