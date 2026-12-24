"""Deterministic first-fit shelves. All dimensions are millimetres."""
import math

MAX_COPIES = 500
MAX_PLATES = 50


class ItemError(ValueError):
    def __init__(self, key, reason):
        self.key = key
        self.reason = reason
        super().__init__(f"{key} {reason}")


def pack(bed_w, bed_d, items, *, spacing=5.0, margin=5.0, rotate=True):
    if not all(math.isfinite(v) and v >= 0 for v in (bed_w, bed_d, spacing, margin)):
        raise ValueError("Check the bed size, spacing and margin.")
    right, top = bed_w - margin, bed_d - margin
    copies = []
    for key, w, d, count in items:
        if type(count) is not int or count < 1:
            raise ValueError("Choose at least one copy of each item.")
        if len(copies) + count > MAX_COPIES:
            raise ValueError("A plan can have at most 500 copies.")
        if not all(math.isfinite(v) and v > 0 for v in (w, d)):
            raise ItemError(key, "needs a positive width and depth.")
        copies.extend((key, i, w, d) for i in range(1, count + 1))

    plates, shelves = [], []
    for key, number, w, d in sorted(copies, key=lambda c: c[2] * c[3], reverse=True):
        options = [(w, d, False)]
        if rotate and w != d:
            options.append((d, w, True))
        fits = [(a, b, r) for a, b, r in options if margin + a <= right and margin + b <= top]
        if not fits:
            raise ItemError(key, "does not fit on this printer's bed with the chosen margin.")
        # Use the least width in an existing row, or start the shallowest possible row.
        for index in range(len(plates) + 1):
            if index == len(plates):
                if index == MAX_PLATES:
                    raise ValueError("A plan can have at most 50 plates.")
                plates.append([])
                shelves.append([])
            rows = shelves[index]
            for row in rows:
                match = min((option for option in fits if row[0] + option[0] <= right
                             and option[1] <= row[2]), default=None)
                if match:
                    break
            else:
                y = rows[-1][1] + rows[-1][2] + spacing if rows else margin
                match = min(fits, key=lambda option: option[1])
                if y + match[1] > top:
                    continue
                row = [margin, y, match[1]]
                rows.append(row)
            width, depth, rotated = match
            plates[index].append(dict(key=key, copy=number, x=row[0], y=row[1],
                                      w=width, d=depth, rotated=rotated))
            row[0] += width + spacing
            break
    return plates
