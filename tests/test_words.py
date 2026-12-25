# SPDX-License-Identifier: MIT
"""0.3.1: a fragment of the human's text never confirms anything (all data here is made up)."""
import json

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


@pytest.mark.parametrize("typed,quote", [("yes, send it", "yes send it"), ("ส่งเลยครับ", "ส่งเลยครับ"), ("1 yes\nplease", "1 yes"),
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
                                   "send it\nplease now"])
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


OTHER_LINE = ["send it\n" + x for x in ("tomorrow", "after lunch", "once he pays", "next week", "nevermind", "nvm", "scratch that", "forget it",
              "abort", "please cancel it", "ok cancel", "nope", "dont", "\u274c", "change the price to 500", "and write to Dana about the box")]
OTHER_LINE += ["after lunch\nsend it", "dont\nsend it", "From the customer:\nHello,\nsend it\nthanks", "send it 9.00", "send it at 17:30"]
OTHER_LINE_TH = ["ส่ง\n" + x for x in ("พรุ่งนี้", "ขอยกเลิก", "พักไว้ก่อน", "เปลี่ยนใจแล้ว", "แก้ราคาด้วย")] + ["ส่ง 9.00"]


@pytest.mark.parametrize("typed", OTHER_LINE + OTHER_LINE_TH)
def test_every_typed_line_must_be_a_go_ahead(typed):
    for quote in {typed, *typed.splitlines()}:
        assert otc.decide(confirm_input(quote), lines(base_transcript(typed)))[0], quote


def test_send_and_cancel_in_one_message_is_refused_even_with_cancel_added(monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_WORDS", "cancel")
    assert otc.decide(confirm_input("send it"), lines(base_transcript("send it\ncancel")))[0]
    assert otc.decide(confirm_input("cancel"), lines(base_transcript("send it\ncancel")))[0]


@pytest.mark.parametrize("bad", ["(", "[a-", "*", "(?P<x"])
def test_a_broken_refusal_regex_keeps_the_default(bad, monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_REFUSAL_RE", bad)
    assert otc.decide(confirm_input("send it"), lines(base_transcript("don't send it yet")))[0]
    assert otc.decide(confirm_input("send it"), lines(base_transcript("send it"))) == (None, "ok")


@pytest.mark.parametrize("quote", ["ok.", "ok ok", "send it", "ส่ง"])
def test_min_chars_counts_text_with_spaces_and_marks(quote, monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_MIN_CHARS", "10")
    assert otc.decide(confirm_input(quote), lines(base_transcript(quote)))[1] == "owner_confirm_missing"


@pytest.mark.parametrize("emoji", ["\U0001F44D\U0001F3FB", "\U0001F44D\uFE0F"])
def test_thumbs_up_variants(emoji):
    assert otc.decide(confirm_input(emoji), lines(base_transcript(emoji))) == (None, "ok")


@pytest.mark.parametrize("how", ["copy", "symlink"])
def test_hook_file_outside_the_package_never_opens_the_lock(how, tmp_path):
    import os, shutil, subprocess, sys
    src, dst = os.path.abspath(otc.__file__), str(tmp_path / "a" / "b" / "hook.py")
    os.makedirs(os.path.dirname(dst))
    (shutil.copy if how == "copy" else os.symlink)(src, dst)
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(lines(base_transcript("don't send it yet"))))
    inp = {**confirm_input("send it"), "transcript_path": str(t)}
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    r = subprocess.run([sys.executable, "-I", dst], input=json.dumps(inp), capture_output=True, text=True, env=env)
    assert r.returncode == 0 and '"deny"' in r.stdout, r.stderr


def test_many_open_tags_stay_fast():
    import time
    t0 = time.monotonic()
    assert words.typed_lines("<pasted_content>" * 20000) == []
    assert time.monotonic() - t0 < 2


@pytest.mark.parametrize("block", ["<ide_opened_file>The user opened the file /w/app.py in the IDE. This may or may not be related.</ide_opened_file>",
                                   "<ide_selection>The user selected the lines 1 to 2 from /w/app.py:\nsend it\n</ide_selection>"])
def test_ide_notes_are_not_typed_text(block):
    def entry(typed):
        e = base_transcript()
        e[-1]["message"]["content"] = [{"type": "text", "text": block}, {"type": "text", "text": typed}]
        return lines(e)
    assert otc.decide(confirm_input("send it"), entry("send it")) == (None, "ok")
    assert otc.decide(confirm_input("send it"), entry("what is this file"))[0]


@pytest.mark.parametrize("typed", ["send it, cancel", "cancel the send", "ส่ง ยกเลิก", "ยกเลิกส่ง", "send it 9,00"])
def test_cancel_next_to_a_go_word_on_one_line(typed, monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_WORDS", "cancel, ยกเลิก")
    assert otc.decide(confirm_input(typed), lines(base_transcript(typed)))[0]


@pytest.mark.parametrize("bad", ["x{4294967295}", "(" * 3000 + ")" * 3000])
def test_no_regex_value_opens_the_lock(bad, monkeypatch):
    monkeypatch.setenv("OWNER_CONFIRM_REFUSAL_RE", bad)
    assert otc.decide(confirm_input("yes wire it"), lines(base_transcript("hello there")))[0]


def test_a_very_long_message_stays_fast():
    import time
    t0 = time.monotonic()
    assert not words.whole_line("ok", "ok\n" * 3000)
    assert time.monotonic() - t0 < 2
