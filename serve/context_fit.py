"""serve/context_fit.py - what the web app's chat does when a conversation outgrows the context (POST /chat/fit).

Three policies, chosen in the Chat settings:
  stop     - nothing is cut: a conversation that does not fit is refused with a clear message;
  rolling  - the oldest turns are left out of the request until it fits (a short note says so where they were);
  compact  - once the conversation reaches a share of the context (80% by default), the turns between the head and
             the recent ones are summarized by the model itself, once, into one message that replaces them.

In both rolling and compact the head stays verbatim (the system prompt(s) and the first user message) and so do the
most recent turns (keep_recent messages, always at least the last user message).  The cut points are at user messages,
so the request keeps alternating: head (user) -> note or summary (assistant) -> recent turns (starting with a user).

Token counts are the server's own tokenizer (count(messages) -> tokens of the rendered prompt); while searching how
much to leave out, each message's share is estimated from its characters at the conversation's own ratio and the
result is counted again exactly.
"""
from __future__ import annotations

SUMMARY_SYSTEM = (
    "You compress conversations so they fit in a language model's context. Write a faithful summary of the "
    "conversation excerpt you are given; it will replace the excerpt, so anything you leave out is lost.\n"
    "Keep: the user's goals, constraints and preferences; facts that were established; decisions taken and why; "
    "open questions and pending tasks; and every piece of code, file path, identifier, number, URL, command and error "
    "message that may matter later, VERBATIM (code in fenced blocks).\n"
    "Drop: greetings, repetitions, and reasoning that led nowhere.\n"
    "Format: short Markdown sections - Goals; Facts and decisions; Code and identifiers; Open questions and next "
    "steps (leave a section out when it would be empty). Write in the language of the conversation. Do not add "
    "anything that was not said.")
SUMMARY_PREFIX = "Summary of the earlier part of this conversation (compacted to fit the context):\n\n"
MAX_SUMMARY_TOKENS = 1536


class FitError(ValueError):
    def __init__(self, en: str, it: str):
        super().__init__(en)
        self.en, self.it = en, it


def text_of(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):
        c = "\n".join(p.get("text", "") for p in c if isinstance(p, dict))
    out = c or ""
    for tc in m.get("tool_calls") or []:
        fn = (tc or {}).get("function") or {}
        out += f"\n[tool call {fn.get('name', '')}: {fn.get('arguments', '')}]"
    return out


def split(messages: list[dict], keep_recent: int) -> tuple[int, int]:
    """(head_end, tail_start): messages[:head_end] is the head (the leading system messages and the first user
    message), messages[tail_start:] the recent turns (from a user message, at least the last one); the middle is
    between them (may be empty)."""
    i = 0
    while i < len(messages) and messages[i].get("role") == "system":
        i += 1
    first_user = next((j for j in range(i, len(messages)) if messages[j].get("role") == "user"), None)
    if first_user is None:
        return len(messages), len(messages)
    head_end = first_user + 1
    users = [j for j in range(head_end, len(messages)) if messages[j].get("role") == "user"]
    if not users:
        return head_end, head_end
    want = max(1, keep_recent)
    tail = len(messages)
    for j in reversed(users):                      # the user message that starts the last `want` messages, or earlier
        tail = j
        if len(messages) - j >= want:
            break
    return head_end, max(head_end, tail)


def note(dropped: int) -> dict:
    return {"role": "assistant", "content": f"(The {dropped} earlier message{'s' if dropped != 1 else ''} of this "
                                            "conversation were left out to fit the context.)"}


def rolling(messages: list[dict], count, limit: int) -> tuple[list[dict], int]:
    """The request with the oldest middle messages left out until count(...) <= limit: (messages, how many left
    out).  FitError when even the head and the recent turns alone do not fit."""
    total = count(messages)
    if total <= limit:
        return messages, 0
    head_end, tail_start = split(messages, 1)
    middle = messages[head_end:tail_start]
    chars = sum(len(text_of(m)) + 16 for m in messages) or 1
    ratio = total / chars
    est = [ratio * (len(text_of(m)) + 16) for m in middle]
    cuts = [k for k in range(1, len(middle) + 1) if k == len(middle) or middle[k].get("role") == "user"]
    for k in cuts:                                  # the fewest messages left out whose estimate fits; then exactly
        if total - sum(est[:k]) > limit and k != cuts[-1]:
            continue
        cand = messages[:head_end] + [note(k)] + middle[k:] + messages[tail_start:]
        if count(cand) <= limit:
            return cand, k
    raise FitError("even without the earlier turns, the first message and the last ones do not fit the context",
                   "anche senza i turni precedenti, il primo messaggio e gli ultimi non entrano nel contesto")


def transcript(middle: list[dict]) -> str:
    names = {"user": "User", "assistant": "Assistant", "tool": "Tool result", "system": "System"}
    return "\n\n".join(f"### {names.get(m.get('role'), m.get('role'))}\n{text_of(m)}" for m in middle)


def compact(messages: list[dict], count, limit: int, context: int, summarize, threshold: float = 0.8,
            keep_recent: int = 4) -> tuple[list[dict], dict | None]:
    """When count(messages) >= threshold x context, the middle (between the head and the last keep_recent messages)
    is summarized once - summarize(system, user) -> text - and replaced by one assistant message.  Returns (messages,
    {"start", "end", "summary", "count"} or None).  FitError when what is left still does not fit."""
    total = count(messages)
    if total < threshold * context and total <= limit:
        return messages, None
    head_end, tail_start = split(messages, keep_recent)
    middle = messages[head_end:tail_start]
    if len(middle) < 2:                            # nothing worth summarizing: the recent turns are all there is
        if total <= limit:
            return messages, None
        raise FitError("the conversation does not fit the context and has no earlier turns to compact",
                       "la conversazione non entra nel contesto e non ha turni precedenti da compattare")
    summary = (summarize(SUMMARY_SYSTEM, f"Conversation excerpt ({len(middle)} messages):\n\n" + transcript(middle))
               or "").strip()
    if not summary:
        raise FitError("the model returned an empty summary", "il modello ha restituito un riassunto vuoto")
    out = messages[:head_end] + [{"role": "assistant", "content": SUMMARY_PREFIX + summary}] + messages[tail_start:]
    if count(out) > limit:
        raise FitError("even compacted, the conversation does not fit the context (the recent turns are too long)",
                       "anche compattata, la conversazione non entra nel contesto (gli ultimi turni sono troppo lunghi)")
    return out, {"start": head_end, "end": tail_start, "summary": summary, "count": len(middle)}


def fit(messages: list[dict], policy: str, count, context: int, reserve: int, summarize=None,
        threshold: float = 0.8, keep_recent: int = 4) -> dict:
    """POST /chat/fit's answer: the messages to send, the tokens they take, and what was left out or compacted."""
    if policy not in ("stop", "rolling", "compact"):
        raise ValueError("policy: stop, rolling or compact")
    if not 0.3 <= threshold <= 0.98:
        raise ValueError("threshold: 0.3 to 0.98")
    limit = max(1, context - max(0, reserve))
    total = count(messages)
    out = {"tokens": total, "context": context, "limit": limit, "policy": policy, "dropped": 0, "compacted": None,
           "messages": messages, "fits": total <= limit}
    try:
        if policy == "rolling":
            msgs, dropped = rolling(messages, count, limit)
            out.update(messages=msgs, dropped=dropped)
        elif policy == "compact":
            msgs, info = compact(messages, count, limit, context, summarize, threshold, keep_recent)
            out.update(messages=msgs, compacted=info)
        elif total > limit:
            raise FitError(f"the conversation takes {total:,} tokens and the context leaves {limit:,} for it (with "
                           f"{reserve:,} kept for the answer): start a new chat, or pick the rolling window or "
                           "compaction in the Chat settings",
                           f"la conversazione occupa {total:,} token e il contesto ne lascia {limit:,} (con {reserve:,} "
                           "riservati alla risposta): inizia una nuova chat, o scegli la finestra scorrevole o la "
                           "compattazione nelle impostazioni della chat")
    except FitError as e:
        out.update(fits=False, error={"message": e.en, "message_it": e.it})
        return out
    out["tokens"] = count(out["messages"]) if out["messages"] is not messages else total
    out["fits"] = out["tokens"] <= limit
    return out
