# SPDX-License-Identifier: MIT
"""words.py - is this text the human's own go-ahead, and for which drafts? Shared by send_gate and hooks.owner_typed_confirm.

Looking for a confirm word anywhere in the text is not enough: "don't send it yet", "did you send it?" and "send me the
picture first" all contain "send". So the rule is positive: every line the human typed holds only known go words, fillers
and numbers. Any word that is not known ("tomorrow", "not", "once he pays") means: ask the human again.
"""
from __future__ import annotations

import re

# marks a Claude app puts on a message the human did not type (another AI, a schedule, a ready-made text)
NOT_TYPED = ("fromConnector", "textNotTyped", "mayNotBeTyped")

FILLERS = ("it", "this", "that", "them", "now", "please", "ok", "okay", "yes", "go", "ahead", "draft", "the", "all", "both", "and",
           "ครับผม", "ครับ", "ค่ะ", "คะ", "นะ", "เลย", "ได้", "และ")

GO_WORDS = ("send", "approve", "approved", "confirm", "confirmed", "sign", "pay", "ok", "okay", "yes", "go ahead", "do it", "👍",
            "ส่ง", "อนุมัติ", "ยืนยัน", "เซ็น", "จ่าย", "โอเค", "ตกลง")   # no "cancel": under a draft to send it means stop; add it with OWNER_CONFIRM_WORDS
# a word that names an action is an order for that kind of action only; every other go word ("yes", "approve") fits any draft
ACTION_WORDS = {"send": ("send", "ส่ง"), "pay": ("pay", "จ่าย"), "sign": ("sign", "เซ็น")}
# the kind is read from the words of the tool's name: record_payment -> pay, sendEmail -> send
_TOOL_KIND = {"send": "send reply forward email emails mail mails message messages sms", "pay": "pay payment payments payout payouts",
              "sign": "sign", "undo": "cancel void delete remove refund reject revoke stop"}     # "undo" has no word of its own
_TAG_BLOCK = re.compile(r"<(pasted_content|system-reminder|ide_opened_file|ide_selection)\b[^>]*>.*?</\1\b[^>]*>", re.S | re.I)
_TAG = re.compile(r"<\s*/?\s*(?:pasted_content|system-reminder|ide_opened_file|ide_selection|task-notification|cross-session[\w-]*|webhook[\w-]*)\b", re.I)
CLOCK = re.compile(r"(?<![\d.,])\d{1,2}[.:,]\d{2}(?!\d)")       # "send it 17:30" is an order for later
_UNFINISHED = re.compile(r"(?:\b(?:and|the)|และ)\s*(?:ครับผม|ครับ|ค่ะ|คะ|นะ|เลย)?$")      # "ok and": the rest is missing
_SKIN = re.compile("[\ufe0e\ufe0f\U0001F3FB-\U0001F3FF]")         # emoji variants of the same sign


def typed_lines(text) -> list:
    """The lines the human wrote: pasted blocks, app notes and quoted ("> ...") lines are taken out."""
    text = str(text or "")
    if len(_TAG.findall(text)) > 50:                         # nobody types a go-ahead next to that much pasted text
        return []
    text = _TAG_BLOCK.sub("\n", text)
    if _TAG.search(text):
        return []
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(">")]


def flat(text) -> str:
    text = _SKIN.sub("", str(text or ""))
    return " ".join(re.sub(r"[.,!·:;\"'“”‘’()]+", " ", text).split()).casefold()


def numbers(text) -> set:
    """The draft numbers an order names: "send 41, 42" -> {"41", "42"}. Empty when it names none."""
    return {str(int(n)) for n in re.findall(r"\d+", str(text or ""))}


def whole_line(quote, message, go=GO_WORDS) -> bool:
    """True when every line the human typed in `message` holds only go words, numbers and fillers, and `quote` is one or more
    whole lines of it. Any other line ("tomorrow", "nvm", "and change the price") means: ask again."""
    lines = typed_lines(message)
    want = flat(quote)
    if not want or len(lines) > 50 or any(not only_words(ln, (*go, *FILLERS)) for ln in lines):
        return False
    if any(re.search(r"cancel|ยกเลิก", ln, re.I) for ln in lines) and not all(only_words(ln, ("cancel", "ยกเลิก")) for ln in lines):
        return False                                         # "send it, cancel": only a plain "cancel" may pass, if you added it
    have = [flat(ln) for ln in lines]
    return any(" ".join(have[a:b]) == want and any(only_words(ln, go) for ln in lines[a:b])
               for a in range(len(have)) for b in range(a + 1, len(have) + 1))


def only_words(text, words, also=()) -> bool:
    """True when `text` holds at least one of `words` and otherwise only fillers, `also` and numbers."""
    if CLOCK.search(str(text or "")):
        return False
    rest, found = flat(text), False
    if _UNFINISHED.search(rest):
        return False
    for w in sorted({flat(w) for w in words if flat(w)}, key=len, reverse=True):
        rest, n = re.subn(_whole(w), " ", rest)
        found = found or bool(n)
    for w in sorted({flat(w) for w in (*also, *FILLERS) if flat(w)}, key=len, reverse=True):
        rest = re.sub(_whole(w), " ", rest)
    return found and not re.sub(r"[\d#\s]+", "", rest)


def misfit(text, tool, own=()) -> str:
    """The first word of `text` that orders another kind of action than `tool` does ("send" for a payment), or "". A tool whose
    name shows no kind, or two ("cancel_payment"), takes general go words only. `own` = words you added: they fit any tool."""
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(tool or "").split("__")[-1])
    parts = set(re.split(r"[^a-z]+", name.casefold()))
    kinds = [k for k, names in _TOOL_KIND.items() if parts & set(names.split())]
    rest = "\n".join(flat(ln) for ln in typed_lines(text))
    for w in sorted({flat(w) for w in own if flat(w)}, key=len, reverse=True):
        rest = re.sub(_whole(w), " ", rest)
    return next((w for kind, names in ACTION_WORDS.items() if kinds != [kind] for w in names if re.search(_whole(w), rest)), "")


def _whole(w: str) -> str:
    """whole words for scripts that separate words; Thai and others do not, there the leftover check decides"""
    return r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(w) if w.isascii() else re.escape(w)
