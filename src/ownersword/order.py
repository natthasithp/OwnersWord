# SPDX-License-Identifier: MIT
"""order.py - is this text the owner's order for THIS action, and for this draft?

Looking for the word "send" anywhere in a text is not enough: "send me the picture", "did you send it?" and "don't send it"
all hold it. A list of bad words never ends, so the rule is the other way round:
  - a line counts only when it STARTS with a go word for this kind of action and nothing in it asks, waits, takes back,
    reports or adds a condition; next to the go words only a closed list of words, numbers and what the draft itself shows
  - the quote must be whole words the owner typed, and the whole LINE around it is judged, never the quote alone
  - every other line of the message is judged too: one that takes the word back stops it
  - text that was pasted, quoted ("> ...") or written by another machine is not the owner's.

The rule holds no language and no tool names. `Rule(words)` takes them from any object with the attributes listed in WORDS
(a module of your settings, for example). Pure: no database, no network.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import logging
import re
from decimal import Decimal

LOG = logging.getLogger(__name__)

# what `words` must hold. (str) = a regex source, (re) = a compiled regex, the rest as described
WORDS = {
    "ANY": "(str) go words that answer any draft", "KIND": "{kind of action: (str) its go words}", "SEND": "(str) go words for sending",
    "TOOL_KIND": "{tool: kind, or a tuple of kinds}", "SENDS": "tools that send", "CHANGE_KINDS": "kinds whose words never stand beside another order",
    "SIGN_TOOL": "the signing tool", "VOID_TOOL": "the cancelling tool", "ORDER_TOOLS": "one tool of each kind an order beside this one may be for",
    "EDIT_TOOLS": "tools whose text may be edited in the order", "GO": "(re) a go word anywhere", "NO_GO": "(re) a refusal anywhere",
    "TOOL_GO": "{tool: (re go, re refusal)} for a tool whose go word means stop elsewhere",
    "POLITE": "(re) endings and spaces that never matter", "POLITE_END": "(re) the same at the end of a line", "QUOTE_POLITE": "(re) the same for a quote",
    "POLITE_WORDS": "(str) polite words", "FILL": "(str) the closed list of words beside a go word", "LEAD": "(re) what may stand before the go word",
    "NO_WAIT": "(re) a lead that is no order alone", "NOT_ORDER": "(re) question, condition, later, report", "HOLD_LINE": "(re) a line that takes the word back",
    "BACK": "(re) the same, inside a line beside the order", "SAID": "(re) the next line is somebody else's words", "EDIT": "(re) 'change X to Y, then send'",
    "BARE": "(re) one bare go word", "THEN_DRAFT": "(re) an order, then more to draft", "DONE_END": "(re) 'already' at the end of such a line",
    "SAME_THING": "(re) what may follow a general go word", "REPORT": "(re) 'signed already'", "ELSEWHERE": "(re) 'send it to me'",
    "NOT_THAT": "(re) 'send 5 not 6'", "CLAUSE": "(re) joints between clauses", "WHEN": "(re) time, change or limit", "NOT_WHEN": "(re) harmless words WHEN would catch",
    "CLOCK": "(re) a clock time or date", "AMOUNT_KINDS": "kinds where 14.30 is an amount, not a time", "NOTE": "(re) go word + one note word",
    "MORE_WORK": "(re) a line that gives more work", "TAKE_BACK": "(re) a whole line that only cancels", "CANCEL_WORD": "(re) taken out before NOT_ORDER for the void kind",
    "DOC": "(re) document number: group 1 whole, group 2 end of a range", "DRAFT_NO": "(re) a draft number", "DRAFT_NAMED": "(re) a number called a draft",
}
# may be left out
OPTIONAL = {"UNIT": "(re) what follows a quantity of goods: such a number is never a draft number, except when sending",
            "AMOUNTS": "for AMOUNT_KINDS: a function, draft text -> the amounts it states (none = nothing to compare). Without it every "
                       "number in a draft that shows money counts",
            "CURRENCY": "(re) what follows an amount: 'dollars', 'thousand'", "SUM": "(re) what stands before an amount: 'total', '$'"}

_TIME_NOTE = re.compile(r"\s*<system-reminder>\s*Message sent at [^<]{0,80}</system-reminder>\s*")
_PASTED = re.compile(r"<pasted_content\b[^>]*>.*?</pasted_content\b[^>]*>", re.S | re.I)
_FOREIGN = re.compile(r"<\s*/?\s*(?:pasted_content|system-reminder|webhook|task-notification|cross-session|wake|event)\b", re.I)
_CARD = re.compile(r"^Send draft \d+ of the drafted-message card \S+ \(card as first posted\)\.?$", re.I)      # the Claude app's own button
_MONEY = re.compile(r"(?<![\d.,])\d{1,3}(?:,\d{3})+(?![\d,]*\d)|\d\.\d{2}(?!\d)|[$\u20ac\u00a3\u00a5\u0e3f]\s?\d")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_PLAIN = re.compile(r"(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?")
_NO_AMOUNT = re.compile(r"^\s*\d{1,3}[.)](?!\d)|(?<![\d,.])\d{1,2}/\d{1,2}(?:/\d{2,4})?(?![\d/,.]*\d)|(?<!\d)(?:19|2[05])\d\d-\d\d(?:-\d\d)?(?!\d)|\d+(?:\.\d+)?\s?%")
_RANGE = re.compile(r"(?<!\d)(\d{5,7})\s?-\s?(\d{5,7})(?!\d)")
CONTROL_KEYS = ("draft_id", "owner_confirm")
EDIT_SHORT = 4          # a changed piece shorter than this must follow the order "old ... new" (a lone digit matches by chance)


def typed_text(msg) -> str:
    """what the owner typed: the app's time note, pasted blocks and quoted lines are taken out; a message that still carries a
    machine tag = nothing of it counts"""
    s = _PASTED.sub("\n", _TIME_NOTE.sub("\n", str(msg or "")))
    if _FOREIGN.search(s):
        return ""
    return "\n".join(ln.strip() for ln in s.splitlines() if ln.strip() and not ln.lstrip().startswith((">", "&gt;")))


def args_hash(args: dict) -> str:
    """the same hash = the same action; the gate's own two keys do not count"""
    clean = {k: v for k, v in (args or {}).items() if k not in CONTROL_KEYS}
    return hashlib.sha256(json.dumps(clean, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


class Rule:
    def __init__(self, words):
        missing = [k for k in WORDS if not hasattr(words, k)]
        if missing:
            raise ValueError("ownersword.order: settings missing: %s" % ", ".join(missing))
        self.w = words
        self.verb_any = re.compile(r"(?:%s)" % words.ANY, re.I)
        self.verb_all = re.compile(r"(?:%s)" % "|".join(words.KIND.values()), re.I)

    # ---- one line ------------------------------------------------------------------------------------
    def flat(self, s) -> str:
        return self.w.POLITE.sub("", str(s or "")).casefold()

    def own(self, tool: str) -> str:
        kind = self.w.TOOL_KIND.get(tool)
        if kind:
            return "|".join(self.w.KIND[k] for k in ((kind,) if isinstance(kind, str) else kind))
        return self.w.SEND if tool in self.w.SENDS or not tool else "|".join(self.w.KIND.values())

    def _clause_ok(self, clause: str, own) -> bool:
        """the clause starts with this action's go word, or with a general one that no other action's word follows"""
        s = self.w.LEAD.sub("", clause)
        if own.match(s):
            return True
        lead = self.w.LEAD.match(clause)
        m = self.verb_any.match(s)
        if not m:                                   # "ok" alone was taken as the lead
            return bool(lead and not s and self.verb_any.search(lead.group(0)))
        rest = self.w.LEAD.sub("", self.w.POLITE.sub(" ", s[m.end():]).strip(" :"))
        if own.match(rest):
            return True
        return not self.verb_all.match(rest) and (not rest or bool(self.w.SAME_THING.match(rest)))

    def is_edit_order(self, line, tool: str) -> bool:
        """"change X to Y, then send": only an edited text may go out on it (edit_of proves the edit)"""
        return tool in self.w.EDIT_TOOLS and bool(self.w.EDIT.match(" ".join(self.w.POLITE_END.sub("", str(line or "")).split())))

    def leftover(self, line: str, tool: str = "", about: str = "") -> str:
        """what the closed list does not know; "" = nothing but an order"""
        known = " ".join(str(about or "").split()).casefold()

        def shown(w):                               # the draft shows this word (a party, a note), never a time or a change
            return len(w) >= 3 and w.casefold() in known and not self.w.WHEN.search(w)
        line = self.w.NOTE.sub(r"\1", str(line or ""))
        s = " ".join(w for w in re.sub(r"\bcmsg_\w+", " ", str(line or "")).split() if not shown(w))
        # verbs that change something count only for the tool that does that change ("send, change the name" is not a plain "send")
        verbs = "|".join([self.own(tool)] + [v for k, v in self.w.KIND.items() if k not in self.w.CHANGE_KINDS])
        s = re.sub(r"%s|%s|%s|%s" % (self.w.POLITE_WORDS, self.w.ANY, verbs, self.w.FILL), " ", s, flags=re.I)
        return "".join(w for w in re.sub(r"[\d.,/#()\-+:·\"'“”&!\u200b]+", " ", s).split() if not shown(w))

    def line_is_order(self, line: str, tool: str = "", about: str = "", closed: bool = True) -> bool:
        w, kind = self.w, self.w.TOOL_KIND.get(tool)
        s = w.POLITE_END.sub("", " ".join(str(line or "").split()))
        if not s:
            return False
        if self.is_edit_order(s, tool):
            return True
        own = re.compile(r"(?:%s)" % self.own(tool), re.I)
        body = w.NO_WAIT.sub("", s)
        if closed and not _CARD.match(s) and not w.THEN_DRAFT.match(body) and self.leftover(w.NOT_THAT.sub(" ", body), tool, about):
            return False
        if w.THEN_DRAFT.match(body):                # the rest tells the agent what to draft
            body = w.DONE_END.sub("", body)
        body = w.LEAD.sub("", body) or body
        probe = w.CANCEL_WORD.sub(" ", body) if kind == "void" else body
        if w.CLOCK.search(body) or (kind not in w.AMOUNT_KINDS and re.search(r"(?<![\d.,])\d{1,2}\.\d{2}(?![\d.])", body)) \
                or w.NOT_ORDER.search(probe) or w.ELSEWHERE.search(body) or w.REPORT.match(w.LEAD.sub("", body)):
            return False
        bare = body.split()
        if len(bare) > 1 and all(w.BARE.fullmatch(x) for x in bare):               # "sign send" = two orders on one line
            return any(own.fullmatch(x) for x in bare)
        first, *more = [c for c in w.CLAUSE.split(body) if c] or [""]
        if not first:
            return False
        if not (self.verb_any.match(w.LEAD.sub("", first)) or self.verb_all.match(w.LEAD.sub("", first)) or self._clause_ok(first, own)):
            return False                            # the line itself must open with an order
        return any(self._clause_ok(c, own) for c in [first] + more)

    # ---- the whole message ---------------------------------------------------------------------------
    def _side_line_ok(self, ln: str, tool: str, about: str) -> bool:
        """a line beside the order: another order, a numbered point or more work; anything else may take the word back"""
        w = self.w
        if w.HOLD_LINE.search(ln) or w.SAID.search(ln):
            return False
        if any(self.line_is_order(ln, t, about) for t in (tool, *w.ORDER_TOOLS)):
            return not (tool != w.VOID_TOOL and w.TAKE_BACK.fullmatch(ln))
        if w.BACK.search(ln) or w.CLOCK.search(ln):
            return False
        if re.fullmatch(r"[\d\s+.,)👍🙏]+", ln):
            return True                             # "+", "2"
        return bool(w.MORE_WORK.match(ln)) and not w.WHEN.search(w.NOT_WHEN.sub("", ln))

    def numbers_named(self, line: str) -> set:
        """the document numbers a line names; "...011-014" names the four between"""
        out = set()
        for m in self.w.DOC.finditer(line):
            a, end = m.group(1), m.group(2)
            out.add(a)
            if end:
                lo, hi = int(a), int(a[:-len(end)] + end)
                out |= {"%0*d" % (len(a), n) for n in range(lo, min(hi, lo + 200) + 1)}
        return out

    def _bare_numbers(self, lines, tool: str, draft: int, docs: set, about: str) -> set:
        """"sign 222222" names a draft too, shown before or not. -> the bare numbers of 5 to 7 digits that are nothing else: empty when the
        draft shows one of them, whole or as the end of a document number"""
        kind = self.w.TOOL_KIND.get(tool)
        strict = tool in self.w.SENDS or kind in (self.w.TOOL_KIND.get(self.w.SIGN_TOOL), self.w.TOOL_KIND.get(self.w.VOID_TOOL))
        shown = about if strict else about + " " + re.sub(r"(?<![\d,.])\d{1,3}(?:,\d{3})+(?![\d,])", lambda m: m[0].replace(",", ""), about)
        papers = docs | self.numbers_named(about)
        out, units = set(), [u for u in (getattr(self.w, k, None) for k in ("UNIT", "CURRENCY")) if u]
        for ln in lines:
            if self.is_edit_order(ln, tool):        # its new figure is not in the draft yet; edit_of proves the edit
                continue
            for lo, hi in _RANGE.findall(ln):
                if int(lo) <= draft <= int(hi):
                    return {draft}
            for m in re.finditer(r"(?<!\d)(?<!\d[.-])(?<!#)(\d{5,7})(?!\d|[.]\d)", ln):
                n = m[1]
                if tool not in self.w.SENDS and any(u.match(ln[m.end():]) for u in units):
                    continue                        # "41300 kg"
                if re.search(r"(?<![\d.,])%s(?!\d|,\d{3}(?!\d))" % n, shown) or any(d.endswith(n) for d in papers):
                    return set()
                out.add(int(n))
        return out

    def _other_amount(self, lines, beside, draft: int, docs: set, about: str) -> bool:
        """the order names amounts, and none is what this draft states. Every number in it is an amount unless something else explains it: a draft,
        a document, a date, a quantity, a count of one or two digits. beside = the other lines of the message: a number alone, or a clear amount"""
        def value(x):
            return Decimal(x.replace(",", "")) if _PLAIN.fullmatch(x) else None
        read, unit, money, total = (getattr(self.w, k, None) for k in ("AMOUNTS", "UNIT", "CURRENCY", "SUM"))
        before = total and re.compile(r"(?:%s)[\s:=]*$" % total.pattern, total.flags)
        whole = {value(x) for x in _NUMBER.findall(about)}
        shows = {Decimal(str(x)) for x in read(about)} if read else whole if _MONEY.search(about) else set()
        if not shows:
            return False                            # nothing to compare with
        papers, named, clean = docs | self.numbers_named(about), set(), []
        for ln in [*lines, *beside]:
            for lo, hi in _RANGE.findall(ln):       # "41300-41302" are drafts
                if not int(lo) <= draft <= int(hi):
                    return True
            text = re.sub(r"(?<=\d{5}),(?=\d{5})", " ", _RANGE.sub(" %d " % draft, _NO_AMOUNT.sub(" ", ln)))
            text = self.w.DOC.sub(lambda m: " " if m[0] == m[1] or re.fullmatch(r"-\d+", m[0][len(m[1]):]) and not re.match(r"[,.]\d", m.string[m.end():])
                                  else " " + m[0][len(m[1]):], text)
            clean.append((ln in lines or not re.search(r"[^\W\d]", ln),
                          self.w.DRAFT_NAMED.sub(lambda m: m[0] if re.match(r"[,.]?\d", m.string[m.end():]) else " %s " % m[1], text)))
        found = [(sure, m, money and money.match(text[m.end():]) or before and before.search(text[:m.start()]), unit and unit.match(text[m.end():])) for sure, text in clean for m in _NUMBER.finditer(text)]
        own = any(m[0].isdigit() and int(m[0]) == draft and not cur for _s, m, cur, _u in found)
        for sure, m, cur, qty in found:
            n = m[0]
            if not cur and (qty or n.isdigit() and (
                    len(n) < 3 or not sure or int(n) == draft or own and 5 <= len(n) <= 7 or any(d.endswith(n) for d in papers) or value(n) in whole - shows)):
                continue
            named.add(value(n))
        return bool(named) and not named & shows

    def problem(self, msg, quote, tool: str = "", **k) -> str:
        """_problem, and any error in it = not an order. Never raises: a crash here must not make the caller skip the gate"""
        try:
            return self._problem(msg, quote, tool, **k)
        except Exception as e:                                         # noqa: BLE001
            LOG.error("ownersword.order.problem %s: %s", tool, type(e).__name__)
            return "check_failed"

    def _problem(self, msg, quote, tool: str = "", *, docs=(), draft_id=0, seen_ids=(), about: str = "", closed: bool = True) -> str:
        """"" = the owner's order for this action, else not_in_owner_message, not_whole_order, owner_said_wait, other_document,
        other_draft (another draft, or an amount this draft does not state). about = what the draft shows. closed=False = only the quote is known: a word the closed list does not
        know may be a name the draft writes differently"""
        text = typed_text(msg)
        lines = text.splitlines()
        q = self.flat(quote)
        if not q or not lines:
            return "not_in_owner_message"
        # whole words only: the quote = consecutive words of the text (spaces and polite endings do not matter)
        words = [(i, self.flat(w)) for i, ln in enumerate(lines) for w in ln.split()]
        words = [(i, w) for i, w in words if w]
        hit = None
        for a in range(len(words)):
            run = ""
            for b in range(a, len(words)):
                run += words[b][1]
                if run == q:
                    hit = {i for i, _w in words[a:b + 1]}
                    break
                if not q.startswith(run):
                    break
            if hit:
                break
        if hit is None:
            if q not in self.flat(text):
                return "not_in_owner_message"
            return "owner_said_wait" if any(self.w.HOLD_LINE.search(ln) for ln in lines) else "not_whole_order"
        good = [ln for ln in (lines[i] for i in sorted(hit)) if self.line_is_order(ln, tool, about, closed)]
        # every other line of the message, inside the quote or not: one that takes the word back or waits stops it
        if not good or not all(self._side_line_ok(ln, tool, about) for ln in lines if ln not in good):
            return "owner_said_wait"
        if any(i and self.w.SAID.search(lines[i - 1]) for i in hit if lines[i] in good):       # somebody else's words
            return "owner_said_wait"
        named, mine = set().union(*(self.numbers_named(ln) for ln in good)), {str(d) for d in docs or ()}
        if named and mine and not named & mine:
            return "other_document"
        seen = {int(x) for x in seen_ids or () if str(x).isdigit()}
        nums = {int(n) for ln in good for n in self.w.DRAFT_NO.findall(ln)} & seen
        nums |= {int(n) for ln in good for n in self.w.DRAFT_NAMED.findall(ln)}
        lines_too = [ln for ln in lines if ln not in good and (re.fullmatch(r"[\d\s,]+", ln) or self.w.DRAFT_NAMED.fullmatch(ln)
                                                               or self.line_is_order(ln, tool, about, closed))]
        nums |= {int(n) for ln in lines_too for n in self.w.DRAFT_NAMED.findall(ln)}
        if self.w.TOOL_KIND.get(tool) in self.w.AMOUNT_KINDS:
            beside = [ln for ln in lines if ln not in good and (self.line_is_order(ln, tool, about, closed)
                                                                or not any(self.line_is_order(ln, t, about) for t in self.w.ORDER_TOOLS))]
            if self._other_amount(good, beside, int(draft_id or 0), mine, str(about or "")):
                return "other_draft"
        else:
            nums |= self._bare_numbers(good + lines_too, tool, int(draft_id or 0), mine, str(about or ""))
        if draft_id and nums and int(draft_id) not in nums:
            return "other_draft"
        return ""

    def tied_unseen(self, msg, tool: str, about: str = "") -> bool:
        """the draft was made after the order: is it still this order's draft? "sign / send" = the mail the signing itself
        drafts, or the order line names something the draft shows. Never a bare "send" for a draft nobody saw"""
        w, lines = self.w, typed_text(msg).splitlines()
        mine = [ln for ln in lines if self.line_is_order(ln, tool, about)]
        if tool in w.SENDS and any(self.line_is_order(ln, w.SIGN_TOOL) and re.match(r"(?:%s)" % self.own(w.SIGN_TOOL), w.LEAD.sub("", ln), re.I)
                                   for ln in lines):
            return bool(mine)
        verbs = r"(?:%s|%s)" % (w.ANY, "|".join(w.KIND.values()))
        return any(x in str(about or "") for ln in mine for x in re.findall(r"[^\s\d.,/#()]{4,}", re.sub(verbs, " ", ln, flags=re.I)))

    def says_hold(self, msg) -> bool:
        return any(self.w.HOLD_LINE.search(ln.strip()) for ln in str(msg or "").splitlines())

    def refuses(self, msg, tool: str = "") -> bool:
        """a refusal stands somewhere in the text"""
        s, special = str(msg or ""), self.w.TOOL_GO.get(tool)
        return bool(self.w.NO_GO.search(s) or (special and special[1].search(s)))

    def says_go(self, msg, tool: str = "") -> bool:
        s, special = str(msg or ""), self.w.TOOL_GO.get(tool)
        return bool(self.w.GO.search(s) or (special and special[0].search(s))) and not self.refuses(s, tool)

    def quote_in(self, quote, msg) -> bool:
        """the quote is a piece of the text (only spaces and polite endings do not matter)"""
        q = self.w.QUOTE_POLITE.sub("", str(quote or ""))
        return bool(q) and q in self.w.QUOTE_POLITE.sub("", str(msg or ""))

    # ---- a chat whose typed messages can be read (hooks.owner_typed_confirm) ---------------------------
    def attest(self, quote: str, candidates: list, tool: str = "", twin_ids=(), docs=(), draft_id=0, about: str = "", outsider_tools=()) -> str:
        """"" = this confirming call carries the owner's typed order for this draft, else why not (problem's codes, and
        no_owner_message, not_typed_by_owner, draft_not_shown).
        candidates = the owner's latest messages, old to new: {text, typed, shown_before, seen_ids, calls_after}. Only the LATEST
        counts, and the draft (or twin_ids: an earlier one with the same text) was shown before it.
        outsider_tools = tools that read an outsider's text: after one of them a draft made later than the order never counts."""
        cands = [c for c in (candidates or []) if isinstance(c, dict) and str(c.get("text") or "").strip()]
        if not cands:
            return "no_owner_message"
        while cands[-1].get("typed") is False:      # a machine's note after the order does not take it back, unless it says hold
            note = str(cands[-1].get("text") or "")
            if len(cands) == 1 or self.says_hold(note) or self.refuses(note, tool):
                return "not_typed_by_owner"
            cands.pop()
        c = cands[-1]
        text = str(c.get("text") or "")
        why = self.problem(text, quote, tool, docs=docs, draft_id=draft_id, seen_ids=c.get("seen_ids") or (), about=about)
        if why:
            return why
        if not self.quote_in(quote, text):
            return "not_in_owner_message"
        polite = self.w.QUOTE_POLITE
        if self.refuses(text, tool) or not (self.says_go(text, tool) or polite.sub("", text) == polite.sub("", str(quote or ""))):
            return "owner_said_wait"
        if c.get("shown_before") or {int(x) for x in (c.get("seen_ids") or ()) if str(x).isdigit()} & set(twin_ids or ()):
            return ""
        if not set(c.get("calls_after") or ()) & set(outsider_tools) and self.tied_unseen(text, tool, about):
            return ""                               # made after the order, and provably for it
        return "draft_not_shown"

    # ---- send once with an edit ------------------------------------------------------------------------
    def edit_check(self, old, new, owner_msg, tool: str = "") -> tuple:
        """did the owner's message write this edit? -> (ok, why, [(removed, added), ...])
        Every removed and every added piece stands in the message, a short pair in the order old, new, and the message says go."""
        msg = " ".join(str(owner_msg or "").split())
        if not self.says_go(msg, tool):
            return False, "no_go_word", []
        a, b = str(old or "").split(), str(new or "").split()
        if a == b:
            return False, "no_written_change", []
        if not b:
            return False, "edit_empties_text", []
        changes = []
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if op == "equal":
                continue
            gone, put = " ".join(a[i1:i2]), " ".join(b[j1:j2])
            changes.append((gone, put))
            pg = msg.find(gone) if gone else -1
            if gone and pg < 0:
                return False, "removed_not_in_owner_message: %s" % gone[:60], changes
            if put and put not in msg:
                return False, "added_not_in_owner_message: %s" % put[:60], changes
            if gone and put and min(len(gone), len(put)) < EDIT_SHORT and msg.find(put, pg + len(gone)) < 0:
                return False, "short_change_not_in_owner_order: %s → %s" % (gone[:20], put[:20]), changes
        return True, "", changes

    def edit_of(self, fields, stored: dict, args: dict, owner_msg: str, tool: str = "", shown=None):
        """the confirming call differs from the shown draft -> None = no edit we may accept, else {"ok", "why", ...}.
        ok = only the text `fields` changed and edit_check passes for each. shown(field) = the text the owner saw."""
        if not fields or not stored:
            return None

        def rest(d):
            return {k: v for k, v in (d or {}).items() if k not in fields}
        if args_hash(rest(args)) != args_hash(rest(stored)):
            return {"ok": False, "why": "other_args_changed"}
        done = []
        for f in fields:
            new = str(args.get(f) or "")
            if new == str(stored.get(f) or ""):
                continue
            base = shown(f) if shown else str(stored.get(f) or "")
            if not base:
                return {"ok": False, "why": "no_shown_text:%s" % f}
            ok, why, ch = self.edit_check(base, new, owner_msg, tool)
            if not ok:
                return {"ok": False, "why": "%s: %s" % (f, why)}
            done.append({"field": f, "changes": ch})
        return {"ok": True, "why": "", "fields": done} if done else None
