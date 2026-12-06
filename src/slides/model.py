import pathlib
from dataclasses import dataclass, field


@dataclass
class Run:
    # A span of an item's text whose look differs from the item's own: CSS
    # properties such as color or font-weight, over characters start..end.
    start: int
    end: int
    style: dict[str, str] = field(default_factory=dict)


@dataclass
class TextItem:
    text: str
    role: str = "body"
    x: float | None = None
    y: float | None = None
    w: float | None = None
    h: float | None = None
    style: dict[str, str] = field(default_factory=dict)
    runs: list[Run] = field(default_factory=list)
    id: str | None = None
    # What DeckWerk draws that a plain text box does not: rotation in degrees
    # clockwise, opacity, stacking order, shrink-to-fit, no wrapping, CSS
    # padding (top, right, bottom, left) and equal columns (count, gap).
    rot: float = 0.0
    opacity: float = 1.0
    z: float = 0.0
    fit: bool = False
    nowrap: bool = False
    padding: tuple[float, float, float, float] | None = None
    columns: tuple[int, float] | None = None


@dataclass
class Table:
    rows: list[list[str]] = field(default_factory=list)
    x: float | None = None
    y: float | None = None
    w: float | None = None
    h: float | None = None
    style: dict[str, str] = field(default_factory=dict)
    id: str | None = None
    z: float = 0.0
    widths: list[float] | None = None
    # Cells with their line breaks, and each cell's own CSS look.
    lines: list[list[str]] | None = None
    looks: list[list[dict[str, str]]] | None = None


@dataclass
class Image:
    path: str | None = None
    x: float | None = None
    y: float | None = None
    w: float | None = None
    h: float | None = None
    fit: str = "contain"
    mask: str | None = None
    radius: float = 0.0
    crop: tuple[float, float, float, float] | None = None
    id: str | None = None
    rot: float = 0.0
    opacity: float = 1.0
    z: float = 0.0
    # DeckWerk's photo adjustment: brightness, contrast, saturation, hue,
    # exposure and temperature.
    adjust: dict | None = None


@dataclass
class Shape:
    # A drawn shape: kind is rect, ellipse, line, arrow or path. Colours are
    # CSS values; rot is degrees clockwise about the box's centre.
    kind: str
    x: float = 0.0
    y: float = 0.0
    w: float = 0.0
    h: float = 0.0
    rot: float = 0.0
    fill: str | None = None
    stroke: str | None = None
    stroke_width: float = 0.0
    radius: float = 0.0
    path: str | None = None
    path_size: tuple[float, float] | None = None
    arrow_start: bool = False
    arrow_end: bool = False
    # DeckWerk's head style at each end (triangle when unset) and size.
    arrow_start_style: str = "triangle"
    arrow_end_style: str = "triangle"
    arrow_start_size: float | None = None
    arrow_end_size: float | None = None
    cap: str | None = None
    opacity: float = 1.0
    id: str | None = None
    z: float = 0.0


@dataclass
class Embed:
    kind: str
    src: str
    title: str | None = None
    poster: str | None = None
    x: float | None = None
    y: float | None = None
    w: float | None = None
    h: float | None = None
    autoplay: bool = False
    loop: bool = False
    id: str | None = None
    z: float = 0.0

    def label(self) -> str:
        name = self.title or pathlib.PurePosixPath(self.src).name
        kind = "Interactive" if self.kind == "web" else "Video"
        return "%s: %s" % (kind, name)


@dataclass
class ColorUse:
    hex: str
    weight: float
    kind: str


@dataclass
class Build:
    # One step of a slide's animation: what appears or goes, and what starts it
    # ("click", "afterPrev" or "withPrev"), after delay seconds.
    target: str
    effect: str
    trigger: str = "click"
    delay: float = 0.0
    # "paragraph" when each paragraph of a text box comes in on its own.
    by: str | None = None
    # How it looks ("dissolve", "draw", "wipe"; None appears at once) and for
    # how many seconds, when the deck says.
    animation: str | None = None
    duration: float | None = None


@dataclass
class Slide:
    number: int
    title: str | None = None
    items: list[TextItem] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)
    images: list[Image] = field(default_factory=list)
    embeds: list[Embed] = field(default_factory=list)
    shapes: list[Shape] = field(default_factory=list)
    notes: str = ""
    background: str | None = None
    transition: str | None = None
    transition_duration: float = 1.0
    builds: list[Build] = field(default_factory=list)
    skipped: bool = False
    # Slide-number boxes, with the number written in; kept out of items.
    numbers: list[TextItem] = field(default_factory=list)

    def body_items(self) -> list[TextItem]:
        seen: set[str] = set()
        if self.title:
            seen.add(self.title.strip())
        out: list[TextItem] = []
        for item in self.items:
            text = item.text.strip()
            if not text or text in seen:
                continue
            seen.add(text)
            out.append(item)
        return out


@dataclass
class Deck:
    title: str
    slides: list[Slide] = field(default_factory=list)
    width: float = 1920.0
    height: float = 1080.0
    source: str = ""
    kind: str = ""
    colors: list[ColorUse] = field(default_factory=list)
    fonts: dict[str, str] = field(default_factory=dict)
