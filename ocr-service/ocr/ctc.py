"""CTC decode: greedy (port of CtcDecoder) + prefix beam search (L4, WEB_PLAN §2b)."""
import numpy as np


def decode(logits: np.ndarray, table: list) -> tuple:
    if not table or table[0] != "blank":
        raise ValueError("Decode table must start with the blank class.")
    chars: list = []
    confs: list = []
    prev = -1
    for step in logits:
        best = int(np.argmax(step))
        if best != prev and best != 0:
            if best < 0 or best >= len(table):
                raise ValueError(f"Recognizer emitted class {best} outside the {len(table)}-entry table.")
            chars.append(table[best])
            confs.append(float(step[best]))
        prev = best
    text = "".join(chars)
    score = sum(confs) / len(confs) if confs else 0.0
    return text, score


def beam_decode(logits: np.ndarray, table: list, beam_width: int = 8, top_k: int = 20) -> tuple:
    """CTC prefix beam search. No external LM — pure path probability.

    Input may be raw logits OR the recognizer's already-softmaxed per-frame
    probabilities (PP-OCRv6 rec emits softmaxed output); detection is by range.
    Returns (text, score) where score is the per-frame geometric mean of the
    best path probability, comparable in scale to `decode`'s mean char
    confidence (so DROP_SCORE semantics stay valid).
    """
    if beam_width < 1:
        text, score = decode(logits, table)
        return text, score, 1.0  # greedy fallback: no margin signal
    if not table or table[0] != "blank":
        raise ValueError("Decode table must start with the blank class.")
    n_classes = len(table)
    logits = np.asarray(logits)
    n_frames = logits.shape[0]
    # beams: prefix -> [p_blank, p_nonblank] for paths currently ending blank / non-blank
    beams = {"": [1.0, 0.0]}
    for frame in logits:
        # Top-k approximation: probabilities over the strongest classes only —
        # the omitted tail mass is negligible and ranking is unaffected. The
        # blank class is always included: with 18k+ classes it can drop out of
        # the raw top-k on dense frames, which would forbid the blank path
        # entirely and interleave spurious characters into every hypothesis.
        k = min(top_k, n_classes)
        top = np.argpartition(frame, -k)[-k:]
        if not np.any(top == 0):
            top = np.append(top, 0)
        top = top[np.argsort(frame[top])[::-1]]
        sub = np.asarray(frame[top], dtype=np.float64)
        if float(frame.min()) < 0.0 or float(frame.max()) > 1.0001:
            e = np.exp(sub - float(sub.max()))
            probs = e / float(e.sum())
        else:
            probs = sub / float(sub.sum())  # already per-frame probabilities
        next_beams: dict = {}
        for prefix, (pb, pnb) in beams.items():
            total = pb + pnb
            for j, ci in enumerate(top):
                ci = int(ci)
                if ci < 0 or ci >= n_classes:
                    raise ValueError(f"Recognizer emitted class {ci} outside the {n_classes}-entry table.")
                p = float(probs[j])
                if p <= 0.0:
                    continue
                if ci == 0:
                    cell = next_beams.setdefault(prefix, [0.0, 0.0])
                    cell[0] += total * p
                elif prefix and prefix[-1] == table[ci]:
                    cell = next_beams.setdefault(prefix + table[ci], [0.0, 0.0])
                    cell[1] += pb * p          # previous frame was blank -> extend
                    cell = next_beams.setdefault(prefix, [0.0, 0.0])
                    cell[1] += pnb * p         # repeated char merges into the same prefix
                else:
                    cell = next_beams.setdefault(prefix + table[ci], [0.0, 0.0])
                    cell[1] += total * p
        if not next_beams:
            continue
        # prune to beam_width by total path probability
        ranked = sorted(next_beams.items(), key=lambda kv: kv[1][0] + kv[1][1], reverse=True)
        beams = dict(ranked[:beam_width])
    if not beams or n_frames == 0:
        return "", 0.0, 1.0
    ranked = sorted(beams.items(), key=lambda p: beams[p[0]][0] + beams[p[0]][1], reverse=True)
    best_prefix, best_cells = ranked[0]
    prob = best_cells[0] + best_cells[1]
    second_p = ranked[1][1][0] + ranked[1][1][1] if len(ranked) > 1 else 0.0
    text = best_prefix
    score = float(prob) ** (1.0 / n_frames) if prob > 0 and text else 0.0
    # Margin: how far the winning path is ahead of the runner-up. Small margin
    # = genuinely uncertain even when the score itself is high (confidently
    # wrong frames) — this is the near-miss uncertainty signal.
    margin = (prob - second_p) / prob if prob > 0 else 1.0
    return text, score, max(0.0, margin)
