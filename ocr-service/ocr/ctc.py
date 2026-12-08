"""Greedy CTC decode: argmax, drop blank(0) + consecutive duplicates. Port of CtcDecoder."""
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
