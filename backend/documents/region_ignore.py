"""Pure helpers for ignoring / restoring falsely detected regions.

Design:
- `Page.raw_text` is NEVER mutated (Raw OCR immutable rule).
- Ignored flag lives in `Page.regions[idx]["ignored"]` (same JSON metadata slot as
  `llmText` / `manual`) -> ZERO DB schema migration and rollback-safe (`0007` whitelist).
- `edited_text` (the user transcript) has ignored region text removed / restored at
  its exact reading-order position using the same span locator as region_add.
- Exports, combined_text and PDF export use `page_transcript_text(page)` so ignored
  content never leaks back even if ALL regions on a page are ignored.
"""
from .worker import _locate_spans


def page_has_ignored(regions: list) -> bool:
    return any(isinstance(r, dict) and bool(r.get("ignored")) for r in (regions or []))


def page_transcript_text(page) -> str:
    edited = page.edited_text or ""
    if edited:
        return edited
    # Empty transcript with ignored regions means user ignored everything on the page;
    # only fall back to raw_text when no regions are ignored (unmodified transcript).
    return "" if page_has_ignored(page.regions or []) else (page.raw_text or "")


def remove_span_cleanly(text: str, start: int, end: int) -> str:
    if start < 0 or end < start or end > len(text):
        return text
    before, after = text[:start], text[end:]

    # Whole-line match: swallow trailing newline so a blank line isn't left behind.
    if (start == 0 or before.endswith("\n")) and after.startswith("\n"):
        after = after[1:]
        out = before + after
        return "" if not out.strip() else out

    # Space-separated words: swallow one adjacent space (never glue words together).
    if after.startswith(" "):
        after = after[1:]
    elif before.endswith(" ") and after and not after.startswith(("\n", " ")):
        before = before[:-1]

    out = before + after
    return "" if not out.strip() else out


def _insert_for_region(text: str, regions: list, idx: int, reg_text: str) -> str:
    reg_text = reg_text.strip()
    if not reg_text:
        return text
    if not text.strip():
        return reg_text

    # Spans of ONLY other non-ignored regions so already-ignored text never skews positions.
    others = [j for j, r in enumerate(regions) if j != idx and not r.get("ignored")]
    spans_list = _locate_spans(text, [regions[j].get("text", "") for j in others])
    by_idx = {orig_j: spans_list[k] for k, orig_j in enumerate(others)}

    prev_sp = next((by_idx[j] for j in reversed(others) if j < idx and by_idx[j][0] >= 0), None)
    next_sp = next((by_idx[j] for j in others if j > idx and by_idx[j][0] >= 0), None)

    if prev_sp is not None and next_sp is not None and prev_sp[1] <= next_sp[0]:
        sep = text[prev_sp[1]:next_sp[0]]
        sep_char = "\n" if "\n" in sep else " "
        at = next_sp[0]
        return text[:at] + reg_text + sep_char + text[at:]
    if prev_sp is not None:
        at = prev_sp[1]
        bsep = "" if text[at - 1:at] in (" ", "\n") else " "
        asep = "" if at >= len(text) or text[at:at + 1] in (" ", "\n") else " "
        return text[:at] + bsep + reg_text + asep + text[at:]
    if next_sp is not None:
        at = next_sp[0]
        bsep = "" if at == 0 or text[at - 1:at] in (" ", "\n") else " "
        asep = "" if at >= len(text) or text[at:at + 1] in (" ", "\n") else " "
        return text[:at] + bsep + reg_text + asep + text[at:]
    bsep = "" if text.endswith((" ", "\n")) else " "
    return text + bsep + reg_text


def apply_region_ignored(regions: list, edited_text: str, idx: int, ignore: bool) -> tuple:
    """Returns (new_regions, new_edited_text). Idempotent: repeating same action is a no-op."""
    regs = [dict(r) if isinstance(r, dict) else r for r in (regions or [])]
    if idx < 0 or idx >= len(regs) or not isinstance(regs[idx], dict):
        raise ValueError("invalid region index")
    cur = bool(regs[idx].get("ignored"))
    ignore = bool(ignore)
    edited_text = edited_text or ""
    if cur == ignore:
        return regs, edited_text

    if ignore:
        active = [j for j, r in enumerate(regs) if j == idx or not r.get("ignored")]
        spans_list = _locate_spans(edited_text, [regs[j].get("text", "") for j in active])
        pos = active.index(idx)
        s, e = spans_list[pos]
        regs[idx]["ignored"] = True
        if s >= 0 and e > s:
            edited_text = remove_span_cleanly(edited_text, s, e)
        return regs, edited_text

    # Unignore
    regs[idx].pop("ignored", None)
    reg_text = str(regs[idx].get("text") or "").strip()
    edited_text = _insert_for_region(edited_text, regs, idx, reg_text)
    return regs, edited_text


def strip_ignored_flags(regions: list) -> list:
    out = []
    for r in regions or []:
        if isinstance(r, dict) and "ignored" in r:
            r2 = dict(r)
            r2.pop("ignored", None)
            out.append(r2)
        else:
            out.append(dict(r) if isinstance(r, dict) else r)
    return out
