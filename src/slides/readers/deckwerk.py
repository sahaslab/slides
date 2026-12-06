import re
import json
import math
import pathlib
import dataclasses
from collections.abc import Callable
from html.parser import HTMLParser
from slides.model import Build, Run, Shape, ColorUse, Deck, Embed, Image, Slide, Table, TextItem

BREAK_TAGS = {"br", "p", "div", "li", "tr"}
SOFT_BREAK = "\x00"
BLOCK_STYLE = re.compile(r"display\s*:\s*(block|flex|grid)")
RGB = re.compile(r"rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)")
HEX6 = re.compile(r"#([0-9a-fA-F]{6})\b")
HEX3 = re.compile(r"#([0-9a-fA-F]{3})\b")
SLIDE_NUMBER_MARKER = "data-slide-number"
# DeckWerk writes the number over whatever the marker holds: "#" or nothing.
SLIDE_NUMBER = re.compile(r"(<[^>]*data-slide-number[^>]*>)[^<]*")
TITLE_ROLE_CLASS = "role-title"
CSS_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_AT_RULE = re.compile(r"@(?:media|supports)\b[^{]*\{")
CSS_BLOCK = re.compile(r"([^{}]+)\{([^{}]*)\}")
CSS_DECLARATION = re.compile(r"([a-zA-Z-]+)\s*:\s*([^;]+)")
ROOT_SELECTOR = ".slide"
KATEX_CLASS = "katex"
KATEX_DISPLAY_CLASS = "katex-display"
TEX_ANNOTATION_ENCODING = "application/x-tex"
FONT_SIZE = re.compile(r"font-size:\s*([\d.]+)px")
TEXT_PROPERTIES = ("color", "font-family", "font-size", "font-weight", "font-style", "text-align", "line-height", "letter-spacing", "text-transform", "text-decoration", "text-shadow")
# Classes on the nodes around every text element, and on the node inside it
# that holds the text, as DeckWerk's player draws them.
ANCESTOR_CLASSES = {"slide", "player-root"}
INNER_CLASSES = {"text-content", "element-text"}
UNSUPPORTED_SELECTOR = re.compile(r"[\[#>+~*]|::?(?!is\()")
EMPHASIS = {"b": {"font-weight": "700"}, "strong": {"font-weight": "700"}, "i": {"font-style": "italic"}, "em": {"font-style": "italic"}, "u": {"text-decoration": "underline"}}


def _classes(attrs: list) -> set[str]:
    for name, value in attrs:
        if name == "class" and value:
            return set(value.split())
    return set()


def _attr_value(
    attrs: list,
    name: str
) -> str | None:
    for key, value in attrs:
        if key == name:
            return value
    return None


def _collapse_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _KatexAware:
    # A rendered KaTeX span nests three things inside one `<span
    # class="katex">`: the MathML tree (readable-ish glyph text via <mi>/
    # <mo>/...), an <annotation encoding="application/x-tex"> holding the
    # author's real TeX source, and a `katex-html` tree of positioned glyph
    # spans. Only the annotation is real content; the rest is dropped.
    # _Stripper and _TableParser both mix this in so the state machine for
    # "am I inside a katex span, and is it display or inline" lives once.
    def _katex_init(self) -> None:
        self._span_classes: list[set[str]] = []
        self._katex_depth = 0
        self._display = False
        self._in_annotation = False
        self._tex_parts: list[str] = []

    def _katex_starttag(
        self,
        tag: str,
        attrs: list
    ) -> bool:
        if tag == "span":
            classes = _classes(attrs)
            self._span_classes.append(classes)
            if self._katex_depth == 0 and KATEX_CLASS in classes:
                self._katex_depth = 1
                self._display = any(
                    KATEX_DISPLAY_CLASS in c for c in self._span_classes
                )
            elif self._katex_depth > 0:
                self._katex_depth += 1
            return self._katex_depth > 0
        if tag == "annotation" and self._katex_depth > 0:
            if _attr_value(attrs, "encoding") == TEX_ANNOTATION_ENCODING:
                self._in_annotation = True
                self._tex_parts = []
            return True
        return self._katex_depth > 0

    def _katex_endtag(
        self,
        tag: str
    ) -> str | None:
        if tag == "annotation" and self._in_annotation:
            self._in_annotation = False
            tex = "".join(self._tex_parts)
            wrapper = "$$%s$$" if self._display else "$%s$"
            return wrapper % (tex,)
        if tag == "span":
            if self._span_classes:
                self._span_classes.pop()
            if self._katex_depth > 0:
                self._katex_depth -= 1
        return None

    def _katex_data(
        self,
        data: str
    ) -> bool:
        if self._in_annotation:
            self._tex_parts.append(data)
            return True
        return self._katex_depth > 0


class _Stripper(HTMLParser, _KatexAware):
    # Collects the text, and beside each piece the inline style in force
    # there, so a coloured or bold span survives as a Run.
    def __init__(
        self,
        classes: "Callable[[set[str]], dict[str, str]] | None" = None
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.styles: list[dict[str, str]] = []
        # The theme's look for an inner node's classes, such as a span.acc.
        self._classes = classes
        # The margins between blocks, as (amount, "px" or "em"), and blocks
        # of fixed height, as (height, characters).
        self.margins: list[tuple[float, str]] = []
        self.blocks: list[tuple[float, int]] = []
        # Open lists, as [tag, items so far].
        self._lists: list[list] = []
        self._tall: tuple[float, int] | None = None
        # Whether each open tag lays out as a block, such as a
        # span with display: block.
        self._blocks: list[bool] = []
        self._open: list[tuple[str, dict[str, str]]] = []
        self._katex_init()

    def _style(self) -> dict[str, str]:
        merged: dict[str, str] = {}
        for _, style in self._open:
            merged.update(style)
        return merged

    def _add(
        self,
        text: str
    ) -> None:
        self.parts.append(text)
        self.styles.append(self._style())

    def handle_data(
        self,
        data: str
    ) -> None:
        if self._katex_data(data):
            return
        if not data.strip() and (not self.parts or self.parts[-1] == SOFT_BREAK):
            return
        self._add(data)

    def handle_starttag(
        self,
        tag: str,
        attrs: list
    ) -> None:
        if self._katex_starttag(tag, attrs):
            return
        block = tag in BREAK_TAGS or bool(BLOCK_STYLE.search(_attr_value(attrs, "style") or ""))
        if tag == "br":
            self._add("\n")
        elif block and self.parts:
            self._add(SOFT_BREAK)
        # DeckWerk draws list markers itself; write them into the text.
        if tag in ("ol", "ul"):
            self._lists.append([tag, 0])
        if tag == "li" and self._lists:
            self._lists[-1][1] += 1
            kind, count = self._lists[-1]
            self._add("%d. " % (count,) if kind == "ol" else "\u2022 ")
        if tag in BREAK_TAGS:
            gap = re.search(r"margin-(?:bottom|top)\s*:\s*([\d.]+)(px|em)", _attr_value(attrs, "style") or "")
            if gap:
                self.margins.append((float(gap.group(1)), gap.group(2)))
            tall = re.search(r"(?<![-\w])height\s*:\s*([\d.]+)px", _attr_value(attrs, "style") or "")
            if tall:
                self._tall = (float(tall.group(1)), len("".join(self.parts)))
        style = dict(EMPHASIS.get(tag, {}))
        if self._classes is not None and _classes(attrs):
            style.update(self._classes(_classes(attrs)))
        style.update(_inline_style(_attr_value(attrs, "style") or ""))
        if tag not in ("br", "img", "hr"):
            self._open.append((tag, style))
            self._blocks.append(block)

    def handle_endtag(
        self,
        tag: str
    ) -> None:
        wrapped = self._katex_endtag(tag)
        if wrapped is not None:
            self._add(wrapped)
            return
        if self._katex_depth:
            return
        if tag in ("ol", "ul") and self._lists:
            self._lists.pop()
        block = tag in BREAK_TAGS
        if block and self._tall is not None:
            height, start = self._tall
            self.blocks.append((height, len("".join(self.parts)) - start))
            self._tall = None
        for index in range(len(self._open) - 1, -1, -1):
            if self._open[index][0] == tag:
                block = block or self._blocks[index]
                del self._open[index:]
                del self._blocks[index:]
                break
        if block and tag != "br" and self.parts:
            self._add(SOFT_BREAK)


class _TableParser(HTMLParser, _KatexAware):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        # The same cells with their line breaks kept, and each cell's own
        # look: colour, background, weight, alignment and size.
        self.lines: list[list[str]] = []
        self.looks: list[list[dict[str, str]]] = []
        self._cell: list[str] | None = None
        self._cell_lines: list[str] = []
        self._cell_looks: list[dict[str, str]] = []
        self._text: list[str] = []
        self._look: dict[str, str] = {}
        self._katex_init()

    def handle_starttag(
        self,
        tag: str,
        attrs: list
    ) -> None:
        if self._katex_starttag(tag, attrs):
            return
        if tag == "tr":
            self._cell = []
            self._cell_lines = []
            self._cell_looks = []
        elif tag in ("td", "th"):
            self._text = []
            declared = _attr_value(attrs, "style") or ""
            self._look = _inline_style(declared)
            fill = re.search(r"background(?:-color)?\s*:\s*([^;]+)", declared)
            if fill and _colors_in(fill.group(1)):
                self._look["background-color"] = _colors_in(fill.group(1))[0]
            if tag == "th":
                self._look.setdefault("font-weight", "700")
        elif tag == "br" or (tag in BREAK_TAGS and self._text):
            self._text.append("\n")
        elif tag in ("span", "b", "strong", "em", "i") and self._cell is not None:
            # Text styled inside the cell takes that style.
            inner = dict(EMPHASIS.get(tag, {}))
            inner.update(_inline_style(_attr_value(attrs, "style") or ""))
            for key in ("color", "font-weight", "font-style", "font-size"):
                if key in inner:
                    self._look.setdefault(key, inner[key])

    def handle_endtag(
        self,
        tag: str
    ) -> None:
        wrapped = self._katex_endtag(tag)
        if wrapped is not None:
            self._text.append(wrapped)
            return
        if self._katex_depth:
            return
        if tag in ("td", "th") and self._cell is not None:
            self._cell.append(_collapse_ws("".join(self._text)))
            lines = [_collapse_ws(line) for line in "".join(self._text).split("\n")]
            self._cell_lines.append("\n".join(line for line in lines if line))
            self._cell_looks.append(self._look)
        elif tag == "tr" and self._cell is not None:
            self.rows.append(self._cell)
            self.lines.append(self._cell_lines)
            self.looks.append(self._cell_looks)
            self._cell = None

    def handle_data(
        self,
        data: str
    ) -> None:
        if self._katex_data(data):
            return
        self._text.append(data)


def strip_html(markup: str) -> str:
    return rich_text(markup)[0]


def rich_text(
    markup: str,
    classes: "Callable[[set[str]], dict[str, str]] | None" = None
) -> tuple[str, list[Run]]:
    text, runs, _ = _rich(markup, classes)
    return text, runs


def _rich(
    markup: str,
    classes: "Callable[[set[str]], dict[str, str]] | None" = None
) -> tuple[str, list[Run], list[tuple[float, str]]]:
    # The text as strip_html has always produced it, plus the spans whose
    # inline style differs; both come from one per-character pass so the
    # spans' offsets survive the whitespace clean-up.
    stripper = _Stripper(classes)
    stripper.feed(markup)
    chars: list[str] = []
    styles: list[dict[str, str]] = []
    for part, style in zip(stripper.parts, stripper.styles):
        for char in part:
            # A block boundary ends the line unless it already ended; a <br>
            # always does, so an empty paragraph stays a blank line.
            if char == SOFT_BREAK:
                if not chars or chars[-1] == "\n":
                    continue
                char = "\n"
            chars.append(char)
            styles.append(style)
    start = 0
    while start < len(chars) and chars[start].isspace():
        start += 1
    end = len(chars)
    while end > start and chars[end - 1].isspace():
        end -= 1
    chars, styles = _tidy_math(chars[start:end], styles[start:end])
    runs: list[Run] = []
    for index, style in enumerate(styles):
        if not style:
            continue
        if runs and runs[-1].end == index and runs[-1].style == style:
            runs[-1].end = index + 1
        else:
            runs.append(Run(start=index, end=index + 1, style=style))
    return "".join(chars), runs, stripper.margins + [(height, "tall%d" % (count,)) for height, count in stripper.blocks]


def _tidy_math(
    chars: list[str],
    styles: list[dict[str, str]]
) -> tuple[list[str], list[dict[str, str]]]:
    # DeckWerk renders any $...$ (and $$...$$) pair, spaces inside the
    # delimiters included, and reads \\$ as a literal dollar. Equation finders
    # that follow TeX's stricter rule skip "$x = 1 $", so drop the spaces
    # just inside each pair the way DeckWerk pairs them.
    text = "".join(chars)
    marks = [i for i, c in enumerate(text) if c == "$" and (i == 0 or text[i - 1] != "\\")]
    drop: set[int] = set()
    index = 0
    while index < len(marks):
        at = marks[index]
        wide = index + 1 < len(marks) and marks[index + 1] == at + 1
        width = 2 if wide else 1
        rest = [m for m in marks[index + width:] if not wide or m + 1 in marks]
        if wide:
            close = next((m for m in rest if m + 1 < len(text) and text[m + 1] == "$"), None)
        else:
            close = rest[0] if rest else None
        if close is None:
            break
        inside = range(at + width, close)
        for i in inside:
            if not text[i].isspace():
                break
            drop.add(i)
        for i in reversed(inside):
            if not text[i].isspace():
                break
            drop.add(i)
        index = marks.index(close) + width
    kept = [i for i in range(len(chars)) if i not in drop]
    return [chars[i] for i in kept], [styles[i] for i in kept]


def _inline_style(declarations: str) -> dict[str, str]:
    found = {}
    for prop, value in CSS_DECLARATION.findall(declarations):
        prop = prop.strip().lower()
        if prop in TEXT_PROPERTIES:
            found[prop] = value.strip()
    return found


def _computed(
    element: dict,
    rules: dict[str, dict[str, str]]
) -> dict[str, str]:
    # The element's own look, cascaded the way the browser does it for the
    # text inside the box. Values the box inherits from the slide lose to
    # rules that name the box; the box's own style beats those; and rules that
    # name the node inside the box that holds the text beat everything,
    # because that node inherits all the rest.
    classes = set(element.get("class") or [])
    tiers: dict[int, list[tuple[int, int, dict[str, str]]]] = {0: [], 1: [], 3: []}
    for order, (selector, declarations) in enumerate(rules.items()):
        found = _match(selector, classes)
        if found is not None:
            tier, specificity = found
            tiers[tier].append((specificity, order, declarations))
    style: dict[str, str] = {}
    own = {k: str(v) for k, v in (element.get("style") or {}).items() if k in TEXT_PROPERTIES}
    for tier in (0, 1, 2, 3):
        if tier == 2:
            style.update(own)
            continue
        for _, _, declarations in sorted(tiers[tier], key=lambda t: (t[0], t[1])):
            style.update({k: v for k, v in declarations.items() if k in TEXT_PROPERTIES})
    # The box's own alignment is what DeckWerk lays the text out by.
    if element.get("align"):
        style["text-align"] = element["align"]
    if element.get("valign"):
        style["vertical-align"] = element["valign"]
    if element.get("paragraphSpacing") is not None:
        style["paragraph-spacing"] = "%spx" % (element["paragraphSpacing"],)
    return style


def _inner_style(
    inner: set[str],
    outer: set[str],
    rules: dict[str, dict[str, str]]
) -> dict[str, str]:
    # Rules that name a node inside a text box by its own classes, such as
    # ".acc" on a span, in specificity order.
    found = []
    for order, (selector, declarations) in enumerate(rules.items()):
        for part in _split(selector, ","):
            if UNSUPPORTED_SELECTOR.search(part.replace(":is(", "")):
                continue
            *rest, last = _split(part, " ")
            score = _compound(last, inner)
            if score is None or not _classes_of(last) & inner:
                continue
            context = [_compound(c, outer | ANCESTOR_CLASSES | INNER_CLASSES) for c in rest]
            if any(c is None for c in context):
                continue
            found.append((score + sum(context), order, declarations))
    style: dict[str, str] = {}
    for _, _, declarations in sorted(found, key=lambda f: (f[0], f[1])):
        style.update({k: v for k, v in declarations.items() if k in TEXT_PROPERTIES and k != "text-align"})
    return style


def _applies(
    selector: str,
    classes: set[str]
) -> bool:
    return _match(selector, classes) is not None


def _match(
    selector: str,
    classes: set[str]
) -> tuple[int, int] | None:
    # Which tier of the cascade a rule reaches a text box in, and its
    # specificity there, or None. Tier 0: the rule names an ancestor and the
    # box inherits it. Tier 1: the rule names the box. Tier 3: the rule names
    # the node inside the box that holds the text.
    best = None
    for part in _split(selector, ","):
        if UNSUPPORTED_SELECTOR.search(part.replace(":is(", "")):
            continue
        compounds = _split(part, " ")
        if not compounds:
            continue
        *outer, last = compounds
        if _compound(last, INNER_CLASSES) is not None and not (_classes_of(last) - INNER_CLASSES):
            tier, scope = 3, classes | ANCESTOR_CLASSES
        elif _compound(last, classes) is not None:
            tier, scope = 1, ANCESTOR_CLASSES
        elif not outer and _compound(last, ANCESTOR_CLASSES) is not None:
            tier, scope = 0, ANCESTOR_CLASSES
        else:
            continue
        scores = [_compound(c, scope) for c in outer]
        if any(score is None for score in scores):
            continue
        found = (tier, sum(scores) + _compound(last, classes | INNER_CLASSES | ANCESTOR_CLASSES))
        if best is None or found > best:
            best = found
    return best


def _split(
    text: str,
    separator: str
) -> list[str]:
    # Split at top level only, so ":is(.a, .b)" stays whole.
    parts, depth, current = [], 0, []
    for char in text:
        depth += (char == "(") - (char == ")")
        if depth == 0 and (char == separator or (separator == " " and char.isspace())):
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    return [p.strip() for p in parts if p.strip()]


def _classes_of(compound: str) -> set[str]:
    return set(re.findall(r"\.([\w-]+)", re.sub(r":is\([^)]*\)", "", compound)))


def _compound(
    compound: str,
    classes: set[str]
) -> int | None:
    # Specificity of a compound such as ".a.b:is(.c, .d)" if every class it
    # needs is in classes, else None.
    if re.sub(r":is\([^)]*\)|\.[\w-]+", "", compound):
        return None
    own = _classes_of(compound)
    if not own <= classes:
        return None
    score = len(own)
    for group in re.findall(r":is\(([^)]*)\)", compound):
        options = [_compound(o, classes) for o in _split(group, ",")]
        options = [o for o in options if o is not None]
        if not options:
            return None
        score += max(options)
    return score


def read(path: str | pathlib.Path) -> Deck:
    root = pathlib.Path(path)
    data = json.loads((root / "deck.json").read_text())
    canvas = data.get("canvas", {})
    deck = Deck(
        title=data.get("title", root.name),
        width=float(canvas.get("w", 1920)),
        height=float(canvas.get("h", 1080)),
        source=str(root),
        kind="deckwerk",
        fonts=_fonts(data),
    )
    colors: dict[tuple[str, str], float] = {}
    rules = _theme_rules(root, data)
    # A slide's number is its place in the talk as presented: skipped slides
    # take none, and a hidden number is not shown.
    shown = 0
    for number, raw in enumerate(data.get("slides", []), start=1):
        shown += not raw.get("skipped")
        hidden = raw.get("skipped") or raw.get("hideSlideNumber") or data.get("slideNumbers") is False
        deck.slides.append(_slide(number, raw, colors, rules, None if hidden else shown))
    _harvest_theme_colors(colors, rules, deck.slides)
    deck.colors = [
        ColorUse(hex=key[0], weight=weight, kind=key[1])
        for key, weight in sorted(colors.items(), key=lambda kv: -kv[1])
    ]
    return deck


def _fonts(data: dict) -> dict[str, str]:
    fonts = (data.get("themeStyle") or {}).get("fonts") or {}
    return {
        role: spec["family"]
        for role, spec in fonts.items()
        if isinstance(spec, dict) and "family" in spec
    }


def _slide(
    number: int,
    raw: dict,
    colors: dict,
    rules: dict[str, dict[str, str]],
    shown: int | None
) -> Slide:
    background = _background(raw)
    if background:
        _add_color(colors, background, "background", 10.0)
    slide = Slide(
        number=number,
        notes=raw.get("notes") or "",
        background=background,
        transition="magic move" if raw.get("morphFromPrevious") else None,
        transition_duration=float(raw.get("morphDuration") or 1000) / 1000.0,
        builds=[_build(step) for step in raw.get("timeline") or []],
        skipped=bool(raw.get("skipped")),
    )
    elements = sorted(
        raw.get("elements", []),
        key=lambda e: (e.get("y", 0.0), e.get("z", 0.0)),
    )
    title_item: TextItem | None = None
    largest_item: TextItem | None = None
    largest_size = -1.0
    for element in elements:
        kind = element.get("type")
        if kind == "text" and (element.get("table") or "<table" in (element.get("html") or "")):
            table = _text_table(element, rules)
            if table is not None:
                slide.tables.append(table)
            continue
        if kind == "text":
            # DeckWerk writes the slide's position into the marker.
            if SLIDE_NUMBER_MARKER in (element.get("html") or "") and shown is None:
                continue
            markup = SLIDE_NUMBER.sub(r"\g<1>%s" % (shown,), element.get("html") or "")
            card = _card(element)
            if card is not None:
                slide.shapes.append(card)
            slide.shapes.extend(_edges(element))
            text, runs, margins = _rich(markup, lambda inner, outer=set(element.get("class") or []): _inner_style(inner, outer, rules))
            if not text:
                continue
            for value in _colors_in(markup):
                _add_color(colors, value, "text", 1.0)
            item = TextItem(
                text=text,
                x=element.get("x"),
                y=element.get("y"),
                w=element.get("w"),
                h=element.get("h"),
                style=_spaced(_computed(element, rules), margins, float(element.get("w") or 0.0)),
                runs=runs,
                id=element.get("id"),
                rot=float(element.get("rot") or 0.0),
                opacity=_opacity(element),
                z=float(element.get("z") or 0.0),
                fit=bool(element.get("autoFit")),
                nowrap=bool(element.get("noWrap")),
                padding=_padding((element.get("style") or {}).get("padding")),
                columns=_columns(element.get("columns")),
            )
            if SLIDE_NUMBER_MARKER in element.get("html", ""):
                slide.numbers.append(item)
                continue
            slide.items.append(item)
            if title_item is None and _is_title(element):
                title_item = item
            size = _max_font_size(markup)
            if size is not None and size > largest_size:
                largest_size = size
                largest_item = item
        elif kind == "image":
            box = element.get("sourceBox")
            slide.images.append(Image(
                path=element.get("src"),
                x=element.get("x"),
                y=element.get("y"),
                w=element.get("w"),
                h=element.get("h"),
                fit=element.get("fit") or "contain",
                mask=element.get("maskShape") if element.get("maskShape") == "circle" else None,
                radius=float(element.get("borderRadius") or 0.0),
                crop=(box["x"], box["y"], box["w"], box["h"]) if box else None,
                id=element.get("id"),
                rot=float(element.get("rot") or 0.0),
                opacity=_opacity(element),
                z=float(element.get("z") or 0.0),
                adjust=next((dict(e) for e in element.get("effects") or [] if e.get("type") == "adjust"), None),
            ))
        elif kind == "table":
            slide.tables.append(Table(rows=element.get("rows", [])))
        elif kind == "shape":
            for key in ("fill", "stroke"):
                value = element.get(key)
                if isinstance(value, str):
                    _add_color(colors, value, "fill", 0.5)
            size = element.get("pathSize") or {}
            shape = Shape(
                kind=element.get("shape") or "rect",
                x=float(element.get("x") or 0.0),
                y=float(element.get("y") or 0.0),
                w=float(element.get("w") or 0.0),
                h=float(element.get("h") or 0.0),
                rot=float(element.get("rot") or 0.0),
                fill=element.get("fill"),
                stroke=element.get("stroke"),
                stroke_width=float(element.get("strokeWidth") or 0.0),
                radius=float(element.get("radius") or 0.0),
                path=element.get("path"),
                path_size=(size["w"], size["h"]) if size else None,
                arrow_start=bool(element.get("arrowStart")),
                arrow_end=bool(element.get("arrowEnd")),
                arrow_start_style=element.get("arrowStartStyle") or "triangle",
                arrow_end_style=element.get("arrowEndStyle") or "triangle",
                arrow_start_size=_number(element.get("arrowStartSize") or element.get("arrowSize")),
                arrow_end_size=_number(element.get("arrowEndSize") or element.get("arrowSize")),
                cap=element.get("lineCap"),
                opacity=float(element.get("opacity") if element.get("opacity") is not None else 1.0),
                id=element.get("id"),
                z=float(element.get("z") or 0.0),
            )
            if element.get("control") and shape.kind in ("line", "arrow"):
                shape = _curved(shape, element["control"])
            slide.shapes.append(shape)
        elif kind in ("web", "video"):
            slide.embeds.append(Embed(
                kind=kind,
                src=element.get("src") or "",
                title=element.get("title"),
                poster=element.get("poster"),
                x=_number(element.get("x")),
                y=_number(element.get("y")),
                w=_number(element.get("w")),
                h=_number(element.get("h")),
                autoplay=bool(element.get("autoplay")),
                loop=bool(element.get("loop")),
                id=element.get("id"),
                z=float(element.get("z") or 0.0),
            ))
        elif kind == "html":
            markup = element.get("html") or ""
            table = _text_table(element, rules)
            if table is not None:
                slide.tables.append(table)
            elif SLIDE_NUMBER_MARKER not in markup:
                text = strip_html(markup)
                if text:
                    slide.items.append(TextItem(
                        text=text,
                        x=element.get("x"),
                        y=element.get("y"),
                        w=element.get("w"),
                        h=element.get("h"),
                    ))
    chosen = (
        title_item
        or largest_item
        or (slide.items[0] if slide.items else None)
    )
    if chosen is not None:
        slide.title = chosen.text
        chosen.role = "title"
    return slide


def _build(step: dict) -> Build:
    trigger = step.get("trigger") or {}
    action = step.get("action") or {}
    return Build(
        target=action.get("target") or "",
        effect=action.get("type") or "appear",
        trigger=trigger.get("on") or "click",
        delay=float(trigger.get("delay") or 0) / 1000.0,
        by=action.get("by"),
        animation=action.get("value"),
        duration=float(action["duration"]) / 1000.0 if action.get("duration") is not None else None,
    )


def _spaced(
    style: dict[str, str],
    margins: list[tuple[float, str]],
    width: float = 0.0
) -> dict[str, str]:
    # The largest margin between the blocks inside a box acts as its
    # paragraph spacing, unless the box sets its own.
    size = re.match(r"\s*([\d.]+)px", style.get("font-size") or "")
    em = float(size.group(1)) if size else 0.0
    spacing = max([amount * (em if unit == "em" else 1.0) for amount, unit in margins if unit in ("px", "em")] or [0.0])
    # A block of fixed height leaves the room its lines do not fill; the
    # lines are estimated at half an em per character.
    line = em * (float(style["line-height"]) if re.fullmatch(r"[\d.]+", style.get("line-height") or "") else 1.2)
    gaps = []
    for height, unit in margins:
        if unit.startswith("tall") and em and width:
            lines = max(1, -(-int(unit[4:]) * em * 0.5 // width))
            gaps.append(max(0.0, height - lines * line))
    if gaps:
        spacing = max(spacing, sorted(gaps)[len(gaps) // 2])
    if spacing and "paragraph-spacing" not in style:
        style["paragraph-spacing"] = "%spx" % (spacing,)
    return style


def _opacity(element: dict) -> float:
    value = element.get("opacity")
    return float(value) if value is not None else 1.0


def _padding(value: str | None) -> tuple[float, float, float, float] | None:
    # CSS padding shorthand in px: one to four values.
    sizes = [float(v) for v in re.findall(r"([\d.]+)px", value or "")]
    if not sizes:
        return None
    sizes = (sizes * 4)[:4] if len(sizes) == 1 else sizes
    if len(sizes) == 2:
        sizes = sizes * 2
    if len(sizes) == 3:
        sizes = sizes + [sizes[1]]
    return (sizes[0], sizes[1], sizes[2], sizes[3])


def _columns(value: dict | None) -> tuple[int, float] | None:
    if not value or int(value.get("count") or 1) < 2:
        return None
    return (int(value["count"]), float(value.get("gap") or 0.0))


def _card(element: dict) -> Shape | None:
    # A text box with a background or border draws as a rectangle under it.
    style = element.get("style") or {}
    fill = _colors_in(style.get("background-color") or "")
    border = style.get("border") or ""
    stroke = _colors_in(border)
    width = re.search(r"([\d.]+)px", border)
    if not fill and not (stroke and width and float(width.group(1)) > 0):
        return None
    radius = re.search(r"([\d.]+)px", style.get("border-radius") or "")
    return Shape(
        kind="rect",
        x=float(element.get("x") or 0.0),
        y=float(element.get("y") or 0.0),
        w=float(element.get("w") or 0.0),
        h=float(element.get("h") or 0.0),
        rot=float(element.get("rot") or 0.0),
        fill=fill[0] if fill else None,
        stroke=stroke[0] if stroke and width and float(width.group(1)) > 0 else None,
        stroke_width=float(width.group(1)) if width else 0.0,
        radius=float(radius.group(1)) if radius else 0.0,
        opacity=_opacity(element),
        id=(element.get("id") or "") + "-card",
        z=float(element.get("z") or 0.0) - 0.5,
    )


def _edges(element: dict) -> list[Shape]:
    # A border on one side of a text box draws as a line along that side.
    style = element.get("style") or {}
    x, y = float(element.get("x") or 0.0), float(element.get("y") or 0.0)
    w, h = float(element.get("w") or 0.0), float(element.get("h") or 0.0)
    sides = {
        "top": (x, y, w, 0.0),
        "bottom": (x, y + h, w, 0.0),
        "left": (x - h / 2.0, y + h / 2.0, h, 90.0),
        "right": (x + w - h / 2.0, y + h / 2.0, h, 90.0),
    }
    lines = []
    for side, (lx, ly, length, turn) in sides.items():
        value = style.get("border-%s" % (side,)) or ""
        width = re.search(r"([\d.]+)px", value)
        colour = _colors_in(value)
        if not width or not colour or float(width.group(1)) <= 0 or "none" in value:
            continue
        lines.append(Shape(
            kind="line",
            x=lx,
            y=ly - float(width.group(1)) / 2.0,
            w=length,
            h=float(width.group(1)),
            rot=turn,
            stroke=colour[0],
            stroke_width=float(width.group(1)),
            opacity=_opacity(element),
            id="%s-%s" % (element.get("id") or "", side),
            z=float(element.get("z") or 0.0) - 0.5,
        ))
    return lines


def _text_table(
    element: dict,
    rules: dict[str, dict[str, str]]
) -> Table | None:
    parsed = _parsed_table(element.get("html") or "")
    if not parsed.rows:
        return None
    widths = (element.get("table") or {}).get("columnWidths")
    table_style = re.search(r"<table[^>]*style=\"([^\"]*)\"", element.get("html") or "")
    style = _computed(element, rules)
    if table_style:
        style.update(_inline_style(table_style.group(1)))
    return Table(
        rows=parsed.rows,
        lines=parsed.lines,
        looks=parsed.looks,
        x=_number(element.get("x")),
        y=_number(element.get("y")),
        w=_number(element.get("w")),
        h=_number(element.get("h")),
        style=style,
        id=element.get("id"),
        z=float(element.get("z") or 0.0),
        widths=[float(w) for w in widths] if widths else None,
    )


def _is_title(element: dict) -> bool:
    if element.get("morphId") == "title":
        return True
    return TITLE_ROLE_CLASS in (element.get("class") or [])


def _max_font_size(markup: str) -> float | None:
    sizes = [float(v) for v in FONT_SIZE.findall(markup)]
    return max(sizes) if sizes else None


def _background(raw: dict) -> str | None:
    value = raw.get("background")
    if isinstance(value, dict):
        if value.get("image"):
            return None
        value = value.get("color")
    if not isinstance(value, str):
        return None
    found = _colors_in(value)
    return found[0] if found else None


def _number(value: object) -> float | None:
    if value is None:
        return None
    return float(value)


def _html_table(markup: str) -> list[list[str]]:
    return _parsed_table(markup).rows


def _parsed_table(markup: str) -> "_TableParser":
    parser = _TableParser()
    parser.feed(markup)
    return parser


def _hex6(value: str) -> str:
    return "#%s" % (value.lower(),)


def _hex3(value: str) -> str:
    doubled = "".join(ch * 2 for ch in value.lower())
    return "#%s" % (doubled,)


def _colors_in(markup: str) -> list[str]:
    found = ["#%02x%02x%02x" % tuple(int(v) for v in m) for m in RGB.findall(markup)]
    found += [_hex6(m) for m in HEX6.findall(markup)]
    found += [_hex3(m) for m in HEX3.findall(markup)]
    return found


def _add_color(
    colors: dict,
    value: str,
    kind: str,
    weight: float
) -> None:
    match = HEX6.search(value) or RGB.search(value) or HEX3.search(value)
    if match is None:
        return
    if match.re is HEX6:
        normalised = _hex6(match.group(1))
    elif match.re is HEX3:
        normalised = _hex3(match.group(1))
    else:
        normalised = "#%02x%02x%02x" % tuple(int(g) for g in match.groups())
    colors[(normalised, kind)] = colors.get((normalised, kind), 0.0) + weight


def _without_conditional_rules(text: str) -> str:
    # @media/@supports bodies can repeat a selector this file already
    # tracks (most importantly .slide), and the naive block regex below
    # cannot balance their nested braces on its own (it would otherwise
    # mis-parse the block header as a bogus rule and its first nested rule
    # as the real one — see the @keyframes case this already tolerates).
    # Drop each conditional block wholesale via manual brace counting so
    # its declarations never join the unconditional cascade.
    out = []
    pos = 0
    for match in CSS_AT_RULE.finditer(text):
        if match.start() < pos:
            continue
        out.append(text[pos:match.start()])
        depth = 1
        i = match.end()
        while i < len(text) and depth > 0:
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            i += 1
        pos = i
    out.append(text[pos:])
    return "".join(out)


def _theme_rules(
    root: pathlib.Path,
    data: dict
) -> dict[str, dict[str, str]]:
    path = root / (data.get("theme") or "theme.css")
    if not path.exists():
        return {}
    text = CSS_COMMENT.sub("", path.read_text())
    text = _without_conditional_rules(text)
    rules: dict[str, dict[str, str]] = {}
    for selector, body in CSS_BLOCK.findall(text):
        selector = selector.strip()
        if not selector:
            continue
        declarations = rules.setdefault(selector, {})
        for prop, value in CSS_DECLARATION.findall(body):
            declarations[prop.strip().lower()] = value.strip()
    return rules


def _harvest_theme_colors(
    colors: dict,
    rules: dict[str, dict[str, str]],
    slides: list[Slide]
) -> None:
    # The root .slide rule is the base every slide's text inherits, so its
    # `color` is weighted by the slide count; its `background` only counts
    # for slides that set none of their own, and not at all when there are
    # none. Every other rule's declarations get a flat weight of 1.
    root_declarations = rules.get(ROOT_SELECTOR, {})
    bare_count = sum(1 for slide in slides if not slide.background)
    for prop, value in root_declarations.items():
        if prop == "color":
            _add_color(colors, value, "text", float(len(slides)))
        elif prop in ("background", "background-color") and bare_count:
            _add_color(colors, value, "background", float(bare_count))
    for selector, declarations in rules.items():
        if selector == ROOT_SELECTOR:
            continue
        for prop, value in declarations.items():
            if prop == "color":
                _add_color(colors, value, "text", 1.0)
            elif prop in ("background", "background-color"):
                _add_color(colors, value, "fill", 1.0)


def _curved(
    shape: Shape,
    control: dict
) -> Shape:
    # DeckWerk bends a line through a control point in slide coordinates: a
    # quadratic curve from one end to the other. It becomes a path in a box
    # around the three points.
    a = math.radians(shape.rot)
    cx, cy = shape.x + shape.w / 2.0, shape.y + shape.h / 2.0
    dx, dy = shape.w / 2.0 * math.cos(a), shape.w / 2.0 * math.sin(a)
    points = [(cx - dx, cy - dy), (float(control["x"]), float(control["y"])), (cx + dx, cy + dy)]
    margin = 8.0
    left = min(x for x, _ in points) - margin
    top = min(y for _, y in points) - margin
    w = max(x for x, _ in points) - left + margin
    h = max(y for _, y in points) - top + margin
    (sx, sy), (qx, qy), (ex, ey) = ((x - left, y - top) for x, y in points)
    return dataclasses.replace(
        shape,
        kind="path",
        x=left,
        y=top,
        w=w,
        h=h,
        rot=0.0,
        path="M%.2f %.2f Q%.2f %.2f %.2f %.2f" % (sx, sy, qx, qy, ex, ey),
        path_size=(w, h),
        arrow_end=shape.arrow_end or (shape.kind == "arrow" and not shape.arrow_start),
    )
