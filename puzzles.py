"""Rasmli mantiq savollari generatori. Har chaqiruvda yangi savollar yasaydi."""
import io
import math
import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT = str(Path(__file__).with_name("font.ttf"))
LOGO = str(Path(__file__).with_name("taklif.png"))
INK, MID, BG, CARD, LINE, ACCENT = "#1c2340", "#a9b0cc", "#eef0f8", "#ffffff", "#c9cfe3", "#4b5bd6"
K = 2  # silliq chiqishi uchun 2 baravar katta chizib, keyin kichraytiramiz


@dataclass
class Question:
    draw: object      # katak chizadigan funksiya
    cells: list       # 8 ta ko'rinadigan katak
    options: list     # 6 ta variant (aralashtirilgan)
    answer: int       # to'g'ri variant indeksi
    level: int        # 1 oson, 2 o'rta, 3 qiyin
    kind: str


# ---------- chizish (x, y - katak markazi, s - katak o'lchami) ----------
def _shape(d, kind, x, y, r, fill, w):
    if kind == "circle":
        d.ellipse((x - r, y - r, x + r, y + r), fill=fill, outline=INK, width=w)
        return
    if kind == "square":
        q = r * 0.88
        pts = [(x - q, y - q), (x + q, y - q), (x + q, y + q), (x - q, y + q)]
    else:
        n, start = {"triangle": (3, -90), "diamond": (4, -90), "hexagon": (6, 0)}[kind]
        y += r * 0.2 if kind == "triangle" else 0
        r *= 1.12
        pts = [(x + r * math.cos(math.radians(start + 360 * i / n)),
                y + r * math.sin(math.radians(start + 360 * i / n))) for i in range(n)]
    d.polygon(pts, fill=fill)
    d.line(pts + pts[:2], fill=INK, width=w, joint="curve")


def d_shape(d, v, x, y, s):
    _shape(d, v[0], x, y, s * .32, (CARD, MID, INK)[v[1]], max(2, int(s * .035)))


def d_nested(d, v, x, y, s):
    outer, inner, fill = v
    w = max(2, int(s * .03))
    _shape(d, outer, x, y, s * .38, CARD, w)
    _shape(d, inner, x, y + (s * .07 if outer == "triangle" else 0), s * .125,
           (CARD, MID, INK)[fill], w)


SPOTS = [(0, 0), (-1, -1), (1, 1), (1, -1), (-1, 1), (-1, 0), (1, 0), (0, -1), (0, 1)]


def d_dots(d, n, x, y, s):
    m = abs(n)
    spots = SPOTS[:m] if m % 2 else (SPOTS[1:m + 1])
    r = s * .085
    for a, b in spots:
        cx, cy = x + a * s * .27, y + b * s * .27
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=INK if n > 0 else CARD,
                  outline=INK, width=max(2, int(s * .025)))


def d_arrow(d, a, x, y, s):
    t = math.radians(a)

    def p(u, v):
        return (x + s * (u * math.cos(t) - v * math.sin(t)), y + s * (u * math.sin(t) + v * math.cos(t)))
    w = int(s * .075)
    d.line([p(0, .33), p(0, -.2)], fill=INK, width=w)
    d.polygon([p(0, -.38), p(.2, -.12), p(-.2, -.12)], fill=INK)


SEG = {"T": (-1, -1, 1, -1), "R": (1, -1, 1, 1), "B": (-1, 1, 1, 1), "L": (-1, -1, -1, 1),
       "D": (-1, -1, 1, 1), "E": (1, -1, -1, 1)}


def d_lines(d, v, x, y, s):
    q, w = s * .3, int(s * .055)
    for c in v:
        a, b, e, f = SEG[c]
        d.line((x + a * q, y + b * q, x + e * q, y + f * q), fill=INK, width=w)
        for i, j in ((a, b), (e, f)):
            d.ellipse((x + i * q - w / 2, y + j * q - w / 2, x + i * q + w / 2, y + j * q + w / 2), fill=INK)


def d_tiles(d, v, x, y, s):
    q = s * .24
    for i in range(9):
        a, b = x + (i % 3 - 1.5) * q, y + (i // 3 - 1.5) * q
        d.rectangle((a, b, a + q, b + q), fill=INK if i in v else CARD, outline=MID, width=max(2, int(s * .012)))


RING = [(-1, -1), (0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0)]


def d_ring(d, v, x, y, s):
    q, r = s * .28, s * .105
    d.rectangle((x - q, y - q, x + q, y + q), outline=MID, width=max(2, int(s * .015)))
    for pos, fill in zip(v, (INK, CARD)):
        a, b = RING[pos]
        d.ellipse((x + a * q - r, y + b * q - r, x + a * q + r, y + b * q + r), fill=fill,
                  outline=INK, width=max(2, int(s * .03)))


# ---------- savol generatorlari ----------
SHAPES = ["circle", "square", "triangle", "diamond", "hexagon"]


def _build(rng, draw, cells, distractors, level, kind):
    """cells - 9 ta katak, oxirgisi javob."""
    right = cells[8]
    uniq = []
    for x in distractors:
        if x != right and x not in uniq:
            uniq.append(x)
    if len(uniq) < 5:
        return None
    options = [right] + uniq[:5]
    rng.shuffle(options)
    return Question(draw, cells[:8], options, options.index(right), level, kind)


def _grid(f):
    return [f(r, c) for r in range(3) for c in range(3)]


def _shuffled(rng, xs):
    xs = list(xs)
    rng.shuffle(xs)
    return xs


def q_shape(rng):
    sh, fl = rng.sample(SHAPES, 3), rng.sample(range(3), 3)
    k, by_row = rng.choice([1, 2]), rng.random() < .5
    cells = _grid(lambda r, c: (sh[(r + k * c) % 3], fl[r if by_row else c]))
    return _build(rng, d_shape, cells, _shuffled(rng, [(a, b) for a in sh for b in fl]), 1, "shape")


def q_count(rng):
    dr, dc = rng.choice([(1, 1), (1, 2), (2, 1), (2, 2)])
    top = 2 * dr + 2 * dc
    base = rng.randint(1, 9 - top)
    cells = _grid(lambda r, c: base + r * dr + c * dc)
    if rng.random() < .5:
        cells = [2 * base + top - n for n in cells]
    a = cells[8]
    near = sorted((n for n in range(1, 10) if n != a), key=lambda n: (abs(n - a), rng.random()))
    return _build(rng, d_dots, cells, near, 1, "count")


def q_arrow(rng):
    dc, dr = rng.choice([45, 90, -45, -90, 135]), rng.choice([45, 90, -45, -90, 135])
    base = rng.randrange(0, 360, 45)
    cells = _grid(lambda r, c: (base + r * dr + c * dc) % 360)
    return _build(rng, d_arrow, cells, _shuffled(rng, range(0, 360, 45)), 1, "arrow")


OPS = {"xor": lambda a, b: a ^ b, "and": lambda a, b: a & b, "or": lambda a, b: a | b}


def _set_puzzle(rng, op, universe, sizes, draw, level, kind):
    f, rows = OPS[op], []
    for _ in range(3):
        while True:
            a = frozenset(rng.sample(universe, rng.choice(sizes)))
            b = frozenset(rng.sample(universe, rng.choice(sizes)))
            # har qatorda umumiy va farqli bo'laklar bor: qoida bir ma'noli chiqadi
            if a & b and a - b and b - a and all((a, b) != r[:2] for r in rows):
                rows.append((a, b, f(a, b)))
                break
    a, b, right = rows[2]
    traps = [g(a, b) for g in OPS.values()] + [a - b, b - a]
    for _ in range(40):
        traps.append(right ^ {rng.choice(universe)})
    traps = [t for t in traps if t]
    return _build(rng, draw, [x for r in rows for x in r], traps, level, kind)


def q_xor(rng):
    return _set_puzzle(rng, "xor", list(SEG), (2, 3), d_lines, 2, "xor")


def q_and(rng):
    return _set_puzzle(rng, "and", list(SEG), (3, 4), d_lines, 2, "and")


def q_or(rng):
    return _set_puzzle(rng, "or", list(SEG), (2, 3), d_lines, 2, "or")


def q_nested(rng):
    o, i = rng.sample(SHAPES, 3), rng.sample(SHAPES, 3)
    k = rng.choice([1, 2])
    cells = _grid(lambda r, c: (o[(r + k * c) % 3], i[(r + (3 - k) * c) % 3], 2))
    return _build(rng, d_nested, cells, _shuffled(rng, [(a, b, 2) for a in o for b in i]), 2, "nested")


def q_sum(rng):
    minus, rows = rng.random() < .5, []
    while len(rows) < 3:
        a, b = rng.randint(1, 8), rng.randint(1, 5)
        c = a - b if minus else a + b
        if 1 <= c <= 9 and c - b != b - a and (a, b, c) not in rows:
            rows.append((a, b, c))
    a = rows[2][2]
    near = sorted((n for n in range(1, 10) if n != a), key=lambda n: (abs(n - a), rng.random()))
    return _build(rng, d_dots, [x for r in rows for x in r], near, 2, "sum")


def q_ring(rng):
    while True:
        b0, w0 = rng.randrange(8), rng.randrange(8)
        bc, wc = rng.choice([1, 2, 3]), rng.choice([-1, -2, -3])
        br, wr = rng.choice([1, 2, -1]), rng.choice([1, -1, -2])
        cells = _grid(lambda r, c: ((b0 + r * br + c * bc) % 8, (w0 + r * wr + c * wc) % 8))
        if all(b != w for b, w in cells):
            break
    b, w = cells[8]
    traps = [(w, b)] + _shuffled(rng, [(b, (w + 1) % 8), (b, (w - 1) % 8), ((b + 1) % 8, w),
                                       ((b - 1) % 8, w), ((b + 2) % 8, w), (b, (w + 2) % 8)])
    return _build(rng, d_ring, cells, [t for t in traps if t[0] != t[1]], 3, "ring")


def q_signed(rng):
    rows, vals = [], [-4, -3, -2, -1, 1, 2, 3, 4]
    while len(rows) < 3:
        a, b = rng.choice(vals), rng.choice(vals)
        # kamida ikki qatorda ranglar qarama-qarshi bo'lsin
        if a + b == 0 or (len(rows) != 1 and a * b > 0) or (a, b, a + b) in rows:
            continue
        rows.append((a, b, a + b))
    a, b, c = rows[2]
    traps = [-c, a - b, b - a] + _shuffled(rng, [c + 1, c - 1, c + 2, c - 2, -c + 1, -c - 1])
    return _build(rng, d_dots, [x for r in rows for x in r], [t for t in traps if t], 3, "signed")


def q_triple(rng):
    o, i, f = rng.sample(SHAPES, 3), rng.sample(SHAPES, 3), rng.sample(range(3), 3)
    k = rng.choice([1, 2])
    cells = _grid(lambda r, c: (o[(r + k * c) % 3], i[(r + (3 - k) * c) % 3], f[c]))
    a, b, e = cells[8]
    traps = [(x, b, e) for x in o] + [(a, x, e) for x in i] + [(a, b, x) for x in f]
    return _build(rng, d_nested, cells, _shuffled(rng, traps), 3, "triple")


def q_tiles(rng):
    return _set_puzzle(rng, "xor", list(range(9)), (4, 5), d_tiles, 3, "tiles")


EASY = [q_shape, q_count, q_arrow]
MEDIUM = [q_xor, q_and, q_or, q_nested, q_sum]
HARD = [q_ring, q_signed, q_triple, q_tiles]


def _make(rng, gen):
    while True:
        q = gen(rng)
        if q:
            return q


def make_test(rng=None):
    """3 oson + 4 o'rta + 3 qiyin savol; har guruh ichida tartib aralash."""
    rng = rng or random.SystemRandom()
    gens = rng.sample(EASY, 3) + rng.sample(MEDIUM, 4) + rng.sample(HARD, 3)
    return [_make(rng, g) for g in gens]


# ---------- rasmlar ----------
def _font(size):
    return ImageFont.truetype(FONT, size * K)


def _png(im):
    im = im.resize((im.width // K, im.height // K), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def render_question(q, number, total):
    W, H, cell, gap = 900, 1190, 200, 16
    im = Image.new("RGB", (W * K, H * K), BG)
    d = ImageDraw.Draw(im)
    for i in range(total):
        bw = (W - 80 - 8 * (total - 1)) / total
        x = 40 + i * (bw + 8)
        d.rounded_rectangle([v * K for v in (x, 28, x + bw, 38)], 5 * K, fill=ACCENT if i < number else LINE)

    def card(x, y, size, outline, value=None):
        d.rounded_rectangle([v * K for v in (x, y, x + size, y + size)], 18 * K, fill=CARD,
                            outline=outline, width=(5 if outline == ACCENT else 2) * K)
        if value is not None:
            q.draw(d, value, (x + size / 2) * K, (y + size / 2) * K, size * K)
    left = (W - 3 * cell - 2 * gap) / 2
    for i in range(9):
        x, y = left + (i % 3) * (cell + gap), 64 + (i // 3) * (cell + gap)
        if i < 8:
            card(x, y, cell, LINE, q.cells[i])
        else:
            card(x, y, cell, ACCENT)
            d.text(((x + cell / 2) * K, (y + cell / 2) * K), "?", font=_font(90), fill=ACCENT, anchor="mm")
    d.line([v * K for v in (40, 728, W - 40, 728)], fill=LINE, width=2 * K)
    size, step = 190, 280
    for i, v in enumerate(q.options):
        x, y = 40 + (i % 3) * step + 60, 756 + (i // 3) * (size + 18)
        card(x, y, size, LINE, v)
        d.text(((x - 32) * K, (y + size / 2) * K), "ABCDEF"[i], font=_font(38), fill=ACCENT, anchor="mm")
    return _png(im)


# (eng kam IQ, daraja nomi, emoji, rang)
LEVELS = [(130, "Geniy", "🏆", "#ffd166"), (115, "Juda aqlli", "🔥", "#5ee0b5"),
          (100, "O'rtachadan yuqori", "💪", "#7fb2ff"), (85, "O'rtacha", "👍", "#b9a5ff"),
          (0, "Izlanuvchi", "🌱", "#ffa98a")]


# (eng kam IQ, rasmdagi nom, xabar): ball kimnikiga eng yaqin. Eynshteyn - hazil, u test topshirmagan.
HEROES = [(136, "Eynshteyn", "🤯 Wow! Natijangiz Eynshteynnikiga o'xsharkan!"),
          (128, "Kasparov", "♟ Zo'r! Natijangiz shaxmat chempioni Garri Kasparovniki kabi ekan!"),
          (122, "Feynman", "🤩 Natijangiz Nobel mukofoti sohibi Richard Feynmanniki kabi ekan!"),
          (101, "Kennedi", "😎 Natijangiz AQSH prezidenti Jon Kennediniki kabi ekan!"),
          (0, "Muhammad Ali", "😄 Natijangiz boks afsonasi Muhammad Aliniki kabi ekan!")]


def hero(iq):
    return next(x[1:] for x in HEROES if iq >= x[0])


def level(iq):
    return next(x[1:] for x in LEVELS if iq >= x[0])


def render_result(name, iq, bot_name, story=False):
    """Natija kartasi: 1080x1080, story uchun 1080x1920."""
    S, H, top = 1080, 1920 if story else 1080, 520 if story else 0
    white, soft, track = "#ffffff", "#aeb8f5", "#343d6b"
    label, _, color = level(iq)
    label = label.upper()
    im = Image.new("RGB", (S * K, H * K), INK)
    if story:
        logo = Image.open(LOGO).convert("RGB").resize((420 * K, 420 * K), Image.LANCZOS)
        im.paste(logo, (330 * K, 150 * K))
    d = ImageDraw.Draw(im)

    def text(x, y, s, size, fill, width=920):
        while d.textlength(s, font=_font(size)) > width * K and size > 18:
            size -= 2
        d.text((x * K, (y + top) * K), s, font=_font(size), fill=fill, anchor="mm")
    text(540, 115, name or "Natijam", 60, white)
    text(540, 200, "Sizning IQ darajangiz", 38, soft)

    cx, cy, r, w, a0, a1 = 540, 505, 235, 30, 135, 405
    end = a0 + (a1 - a0) * (min(145, max(70, iq)) - 70) / 75
    box = [v * K for v in (cx - r, cy - r + top, cx + r, cy + r + top)]

    def dot(angle, fill, radius=w / 2):
        x = cx + (r - w / 2) * math.cos(math.radians(angle))
        y = top + cy + (r - w / 2) * math.sin(math.radians(angle))
        d.ellipse([v * K for v in (x - radius, y - radius, x + radius, y + radius)], fill=fill)
    d.arc(box, a0, a1, fill=track, width=w * K)
    dot(a1, track)
    d.arc(box, a0, end, fill=color, width=w * K)
    dot(a0, color)
    dot(end, white, 25)
    dot(end, color, 15)
    text(cx, cy, str(iq), 150, white, 340)
    text(cx - 160, cy + 218, "70", 26, soft)
    text(cx + 160, cy + 218, "145", 26, soft)

    half = d.textlength(label, font=_font(50)) / K / 2 + 50
    d.rounded_rectangle([v * K for v in (540 - half, 785 + top, 540 + half, 875 + top)], 45 * K, fill=color)
    text(540, 830, label, 50, INK)
    text(540, 935, f"{hero(iq)[0]} darajasi", 44, white)
    text(540, 1015, f"@{bot_name}", 32, soft)
    return _png(im)
