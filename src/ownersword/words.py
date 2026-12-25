# SPDX-License-Identifier: MIT
"""words.py - is this text the human's own go-ahead? Shared by send_gate.word_list_check and hooks.owner_typed_confirm.

Looking for a confirm word anywhere in the text is not enough: "don't send it yet", "did you send it?" and "send me the
picture first" all contain "send". So the rule is positive: the quote is a whole line the human typed, with no refusal,
question or condition in the message, and the line holds only known go words plus fillers. A list of forbidden words never
ends ("send it tomorrow", "send it once he pays"), so any word that is not known means: ask the human again.
"""
from __future__ import annotations

import re

# marks a Claude app puts on a message the human did not type (another AI, a schedule, a ready-made text)
NOT_TYPED = ("fromConnector", "textNotTyped", "mayNotBeTyped")

REFUSAL = (r"\?|？|\b(?:no(?!\.?\s*\d)|not|never|cannot|stop|wait|hold|later|unless|until|if|but|before|first|did|why|when|what|"
           r"which|who|how|should|could|would|wrote|says|said)\b|n['’]t\b"
           r"|ไม่|อย่า(?!ง)|ห้าม|หยุด|เดี๋ยว|ถ้า|หาก(?!ัน)|ไหม|มั้ย|หรือ|ยัง(?!ไง)|ทำไม|เมื่อไ|เท่าไ|ให้ดู|ดูก่อน|รอก่อน|แต่(?!ละ|ง)")
FILLERS = ("it", "this", "that", "them", "now", "please", "ok", "okay", "yes", "go", "ahead", "draft", "the", "all", "both",
           "ครับผม", "ครับ", "ค่ะ", "คะ", "นะ", "เลย", "ได้")

GO_WORDS = ("send", "approve", "approved", "confirm", "confirmed", "sign", "pay", "ok", "okay", "yes", "go ahead", "do it", "👍",
            "ส่ง", "อนุมัติ", "ยืนยัน", "เซ็น", "จ่าย", "โอเค", "ตกลง")   # no "cancel": under a draft to send it means stop; add it with OWNER_CONFIRM_WORDS
# another line of the same message that takes the order back, or a line before it that says whose words follow
TAKES_BACK = r"^(?:cancel|actually|ยกเลิก)|\brather\b|ผิด|ล้อเล่น|เอ๊ะ|^รอ"
SAID = r":$|\b(?:said|says|wrote|writes|told|replied)\b|ว่า$|(?:พิมพ์|ตอบ|บอก|เขียน|แจ้ง)มา"

_TAG_BLOCK = re.compile(r"<(pasted_content|system-reminder)\b[^>]*>.*?</\1\b[^>]*>", re.S | re.I)
_TAG = re.compile(r"<\s*/?\s*(?:pasted_content|system-reminder|task-notification|cross-session[\w-]*|webhook[\w-]*)\b", re.I)
_EDGE = " \t.,!·:;\"'“”‘’()"


def typed_lines(text) -> list:
    """The lines the human wrote: pasted blocks, app notes and quoted ("> ...") lines are taken out."""
    text = _TAG_BLOCK.sub("\n", str(text or ""))
    if _TAG.search(text):
        return []
    return [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith(">")]


def flat(text) -> str:
    return " ".join(re.sub(r"[.,!·:;\"'“”‘’()]+", " ", str(text or "")).split()).casefold()


def refuses(text, pattern: str = "") -> bool:
    return bool(re.search(pattern or REFUSAL, str(text or ""), re.I))


def whole_line(quote, message, pattern: str = "", go=None) -> bool:
    """True when `quote` is one or more whole lines of `message`, those lines hold only go words and fillers, and nothing else
    the human typed there refuses, asks or takes it back."""
    lines = typed_lines(message)
    want = flat(quote) or str(quote or "").strip()
    if not want or any(refuses(ln, pattern) for ln in lines):
        return False
    have = [flat(ln) or ln for ln in lines]
    for a in range(len(have)):
        for b in range(a + 1, len(have) + 1):
            if " ".join(have[a:b]) != want or not all(only_words(ln, go or GO_WORDS) for ln in lines[a:b]):
                continue
            if a and re.search(SAID, lines[a - 1], re.I):
                continue
            others = lines[:a] + lines[b:] + lines[a + 1:b]
            if any(only_words(ln, ("cancel", "ยกเลิก")) for ln in lines[a:b]) and any(only_words(ln, go or GO_WORDS) for ln in others):
                continue                                     # "send it" and "cancel" in one message: ask again
            if not any(re.search(TAKES_BACK, ln, re.I) for ln in others):
                return True
    return False


def only_words(text, words, also=()) -> bool:
    """True when `text` holds at least one of `words` and otherwise only fillers, `also` and numbers."""
    if refuses(text):
        return False
    rest, found = flat(text) or str(text or "").strip(), False
    for w in sorted({flat(w) for w in words if flat(w)}, key=len, reverse=True):
        rest, n = re.subn(_whole(w), " ", rest)
        found = found or bool(n)
    for w in sorted({flat(w) for w in (*also, *FILLERS) if flat(w)}, key=len, reverse=True):
        rest = re.sub(_whole(w), " ", rest)
    return found and not re.sub(r"[\d#\s]+", "", rest)


def _whole(w: str) -> str:
    """whole words for scripts that separate words; Thai and others do not, there the leftover check decides"""
    return r"(?<![a-z0-9])%s(?![a-z0-9])" % re.escape(w) if w.isascii() else re.escape(w)
