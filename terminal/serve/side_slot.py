"""The technical session (TaDaMoo): the last batch slot, kept for a harness's small calls (titles, summaries, checks), so they never
take a conversation's slot or its cache.  Start the engine with `--side-context N` (run config "side_context"): the engine gives that
slot N tokens of context and reports INFO side_slot / side_context.

A request chooses with `cache_slot`: "side" (served by an ordinary slot when it does not fit), "side_only" (refused instead: 400), or
"main" (the default).  Its answer says which kind served it."""
from __future__ import annotations

KEY = "cache_slot"
KINDS = ("main", "side", "side_only")
MARGIN = 16                     # tokens the engine keeps at the end of a slot


def check(req: dict, engine=None) -> None:
    """ValueError (a 400) for a `cache_slot` that is no kind, or "side_only" on an engine without a technical session."""
    value = (req or {}).get(KEY)
    if value is None:
        return
    if value not in KINDS:
        raise ValueError(f'{KEY}: "side" (the technical session), "side_only" or "main", not {value!r}')
    if value == "side_only" and engine is not None and getattr(engine, "side_slot", None) is None:
        raise ValueError(f"{KEY}: this engine has no technical session")


def of_info(info: dict, batch: int) -> tuple[int | None, int]:
    """(the technical session's slot or None, its context) from the engine's INFO."""
    slot, ctx = info.get("side_slot"), info.get("side_context")
    if isinstance(slot, int) and isinstance(ctx, int) and 0 < slot < batch and ctx > MARGIN:
        return slot, ctx
    return None, 0


def route(engine, prompt_len: int, max_new: int, sampling: dict | None, images: bool = False) -> tuple[bool, int]:
    """(whether this request runs in the technical session, its max_new).  An answer limit that is only "the rest of the main context"
    (no max_tokens in the request) is cut to the session's room; one the client chose must fit as it is."""
    kind = (sampling or {}).get(KEY)
    if kind not in ("side", "side_only"):
        return False, max_new
    room = engine.side_context - MARGIN - prompt_len if engine.side_slot is not None else 0
    open_ended = max_new + prompt_len >= engine.max_context - 64
    if room >= 1 and not images and (open_ended or max_new <= room):
        return True, min(max_new, room)
    if kind == "side_only":
        raise ValueError(f"{KEY}: the request does not fit the technical session ({prompt_len} tokens and an answer of {max_new}; "
                         f"its context is {engine.side_context})")
    return False, max_new
