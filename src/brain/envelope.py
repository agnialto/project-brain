"""Budget gate and response envelope (R4). Every tool answer passes through fit()."""
import json

from brain.tokens import count_tokens

UNTRACKED = '{"tracked":false}'


def _dumps(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False)


def render(project: str, items: list, more: int, more_via: str | None, extra: dict | None) -> str:
    """Serialize the envelope; its own `tokens` field is the exact size of the text returned."""
    body = {"tracked": True, "project": project, "tokens": 0, "more_available": more}
    if more and more_via:
        body["more_via"] = more_via
    body.update(extra or {})
    body["items"] = items
    for _ in range(4):  # the digits of `tokens` change the length; settle on a fixed point
        text = _dumps(body)
        size = count_tokens(text)
        if body["tokens"] == size:
            return text
        body["tokens"] = size
    return text


def _shrink(item, fits):
    """Trim the longest string in an item by a quarter at a time until fits(item). None if impossible."""
    if isinstance(item, str):
        cur = item
        while not fits(cur):
            if len(cur) <= 8:
                return None
            cur = cur[: int(len(cur) * 0.75)].rstrip() + "…"
        return cur
    cur = json.loads(_dumps(item))
    cur["cut"] = 1
    for _ in range(200):
        if fits(cur):
            return cur
        key, longest = None, 8
        for k, v in cur.items():
            if isinstance(v, str) and len(v) > longest:
                key, longest = k, len(v)
            elif isinstance(v, list) and v:
                joined = max((x for x in v if isinstance(x, str)), key=len, default="")
                if len(joined) > longest:
                    key, longest = k, len(joined)
        if key is None:
            return None
        if isinstance(cur[key], str):
            cur[key] = cur[key][: int(len(cur[key]) * 0.75)].rstrip() + "…"
        else:  # list: drop the last entry, else trim the longest string in it
            if len(cur[key]) > 1:
                cur[key] = cur[key][:-1]
            else:
                cur[key] = [cur[key][0][: int(len(cur[key][0]) * 0.75)] + "…"]
    return None


def fit(project: str, items: list, cap: int, more_via: str | None = None, extra: dict | None = None) -> tuple[str, list, int]:
    """Greedily keep items from the front while the whole answer stays within cap tokens.

    Returns (text, kept_items, more_available). The first item is shrunk rather than dropped,
    so an answer is never empty just because one record is large.
    """
    kept: list = []
    # Cheap running estimate in characters so a 10,000-item list is one pass, not 10,000 renders.
    # The estimate carries a margin; the exact render below is what enforces the cap.
    margin = 24 + len(_dumps(extra or {}))
    budget = cap * 4 - len(render(project, [], len(items), more_via, extra)) - margin
    used = 0
    for item in items:
        cost = len(_dumps(item)) + 1
        if used + cost > budget:
            break
        kept.append(item)
        used += cost

    def exact(k):
        return count_tokens(render(project, k, len(items) - len(k), more_via, extra))

    while kept and exact(kept) > cap:
        kept.pop()
    if not kept and items:  # even the first item is too big: shrink it rather than answer empty
        small = _shrink(items[0], lambda c: exact([c]) <= cap)
        if small is not None:
            kept = [small]
    # the estimate is conservative, so try to reclaim room it left unused
    while len(kept) < len(items) and kept and exact(kept + [items[len(kept)]]) <= cap:
        kept.append(items[len(kept)])
    more = len(items) - len(kept)
    text = render(project, kept, more, more_via, extra)
    if count_tokens(text) > cap:  # nothing fit at all; return the bare envelope
        kept, more = [], len(items)
        text = render(project, [], more, more_via, extra)
    return text, kept, more
