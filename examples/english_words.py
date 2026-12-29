# SPDX-License-Identifier: MIT
"""A small made-up set of words for ownersword.order.Rule: English, four tools. Copy it and put in your own words and tool names.
What each name means: ownersword.order.WORDS. Whatever is not listed here makes the agent ask once more."""
import re

I = re.I
ANY = r"yes\b|ok(?:ay)?\b|approved?\b|confirm(?:ed)?\b|go ahead\b|do it\b"
SEND = r"send\b|reply\b"
KIND = {"send": SEND, "sign": r"sign\b", "pay": r"pay\b", "void": r"cancel\b|void\b", "data": r"save\b|update\b"}
TOOL_KIND = {"sign_contract": "sign", "pay_invoice": "pay", "cancel_order": "void", "save_contact": "data", "close_deal": ("send", "sign")}
SENDS = frozenset({"send_email", "send_chat"})
CHANGE_KINDS = ("data",)
AMOUNT_KINDS = ("pay",)
SIGN_TOOL, VOID_TOOL = "sign_contract", "cancel_order"
ORDER_TOOLS = (SIGN_TOOL, "send_email", VOID_TOOL, "pay_invoice")
EDIT_TOOLS = ("send_email", "send_chat")

GO = re.compile(r"\b(?:%s|%s|sign|pay)" % (ANY, SEND), I)
NO_GO = re.compile(r"\b(?:don'?t|do not|not yet|never|wait|hold on)\b", I)
TOOL_GO = {VOID_TOOL: (re.compile(r"\bcancel\b", I), re.compile(r"\bdon'?t cancel\b", I))}

POLITE = re.compile(r"\b(?:please|thanks)\b|[\s\"'.,!]+", I)
QUOTE_POLITE = re.compile(r"\bplease\b|\s+", I)
POLITE_END = re.compile(r"(?:\s|please\b|thanks\b|[.!])+$", I)
POLITE_WORDS = r"\bplease\b|\bthanks\b"
FILL = r"\b(?:it|this|that|now|the|all|both|draft|and|invoice|contract|email|to|order|kg|bags?|dollars?|total)\b"
LEAD = re.compile(r"^(?:\d{1,3}[.)]\s*|(?:ok(?:ay)?|yes|good|please)\b[\s,]*)+", I)
NO_WAIT = re.compile(r"^no need to wait[\s,]*", I)

NOT_ORDER = re.compile(r"\?|\b(?:don'?t|not|never|wait|hold|later|if|when|why|did|stop|cancel|until|unless|except|after|before|once|tomorrow|"
                       r"tonight|week|month|\w+day)\b", I)
CANCEL_WORD = re.compile(r"\bcancel\b", I)
HOLD_LINE = re.compile(r"^(?:wait|hold|stop|don'?t|no)\b|\bdon'?t (?:send|sign|pay)\b", I)
BACK = re.compile(r"\b(?:cancel|wait|hold|stop|don'?t|not|never|wrong|actually)\b", I)
TAKE_BACK = re.compile(r"cancel(?: (?:that|it|this))?", I)
SAID = re.compile(r":$|\b(?:said|wrote|told|says|from)\b", I)
WHEN = re.compile(r"\b(?:not|no|after|before|when|if|once|tomorrow|until|unless|except|only|change|add|remove|\w+day)\b", I)
NOT_WHEN = re.compile(r"\btoday\b", I)
CLOCK = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?!\d)|\b\d{1,2}\s*[ap]m\b", I)

EDIT = re.compile(r"^(?:change|replace|add|remove)\b.+\b(?:and|then)\s+(?:%s)(?: it)?$" % SEND, I | re.S)
BARE = re.compile(r"sign|send|pay|cancel", I)
THEN_DRAFT = re.compile(r"^(?:sign|send)\s+and\s+draft\b", I)
DONE_END = re.compile(r"\s*already$", I)
SAME_THING = re.compile(r"^(?:[\d#(]|all\b|draft\b|it\b|this\b|both\b|%s)" % ANY, I)
REPORT = re.compile(r"^(?:sent|signed|paid)\b", I)
ELSEWHERE = re.compile(r"\bme\b", I)
NOT_THAT = re.compile(r",?\s+not\s+\d+", I)
CLAUSE = re.compile(r"\s*(?:\band\b|\+|,|/)\s*", I)
NOTE = re.compile(r"^(confirm\s+note)\s+\S+$", I)
MORE_WORK = re.compile(r"^(?:\d{1,2}[.)]|(?:draft|list|close|open|find)\b)", I)

DOC = re.compile(r"\b(\d{9})(?:-(\d{1,3}))?\b")                      # our made-up document numbers have nine digits
DRAFT_NO = re.compile(r"\b(\d{2,6})\b")
DRAFT_NAMED = re.compile(r"(?:#|\bdraft\s*#?)\s*(\d{1,6})\b", I)
UNIT = re.compile(r"\s*(?:kg|bags?)\b", I)                                  # may be left out
CURRENCY = re.compile(r"\s*(?:dollars?|thousand|k)\b", I)                     # may be left out
SUM = re.compile(r"\btotal|\$", I)                                            # may be left out
