# SPDX-License-Identifier: MIT
"""words.py - is this text the human's own go-ahead? Shared by send_gate.word_list_check and hooks.owner_typed_confirm.

Looking for a confirm word anywhere in the text is not enough: "don't send it yet", "did you send it?" and "send me the
picture first" all contain "send". So the rule is positive: the quote is a whole line the human typed, with no refusal,
question or condition in the message, and every line typed there holds only known go words plus fillers. A list of forbidden words never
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
_TAG_BLOCK = re.compile(r"<(pasted_content|system-reminder|ide_opened_file|ide_selection)\b[^>]*>.*?</\1\b[^>]*>", re.S | re.I)
_TAG = re.compile(r"<\s*/?\s*(?:pasted_content|system-reminder|ide_opened_file|ide_selection|task-notification|cross-session[\w-]*|webhook[\w-]*)\b", re.I)
CLOCK = re.compile(r"(?<![\d.,])\d{1,2}[.:,]\d{2}(?!\d)")       # "send it 17:30" is an order for later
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


def refuses(text, pattern: str = "") -> bool:
    """The built-in list, plus `pattern` when given. A pattern that does not compile is ignored, the built-in list stays."""
    text = str(text or "")
    if re.search(REFUSAL, text, re.I):
        return True
    try:
        return bool(pattern and re.search(pattern, text, re.I))
    except Exception:  # noqa: BLE001 - re also raises OverflowError and RecursionError; none may skip the check
        return False


def whole_line(quote, message, pattern: str = "", go=None) -> bool:
    """True when every line the human typed in `message` holds only go words, numbers and fillers, and `quote` is one or more
    whole lines of it. Any other line ("tomorrow", "nvm", "and change the price") means: ask again."""
    lines, go = typed_lines(message), go or GO_WORDS
    want = flat(quote) or str(quote or "").strip()
    if not want or len(lines) > 50 or any(refuses(ln, pattern) or not only_words(ln, (*go, *FILLERS)) for ln in lines):
        return False
    if any(re.search(r"cancel|ยกเลิก", ln, re.I) for ln in lines) and not all(only_words(ln, ("cancel", "ยกเลิก")) for ln in lines):
        return False                                         # "send it, cancel": only a plain "cancel" may pass, if you added it
    have = [flat(ln) or ln for ln in lines]
    return any(" ".join(have[a:b]) == want and any(only_words(ln, go) for ln in lines[a:b])
               for a in range(len(have)) for b in range(a + 1, len(have) + 1))


def only_words(text, words, also=()) -> bool:
    """True when `text` holds at least one of `words` and otherwise only fillers, `also` and numbers."""
    if refuses(text) or CLOCK.search(str(text or "")):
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
