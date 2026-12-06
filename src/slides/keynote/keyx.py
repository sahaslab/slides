import math
import json
import pathlib
import tempfile
from slides import color
from slides.keynote import finish, jxa
from slides.keynote import math as equations
from slides.keynote.build import HELPERS, OPEN, Spec, _replace
from slides.model import Deck, Shape
from creator_studio_doc_format.core import (
    CanvasObject,
    CharacterProperties,
    Color,
    Constituent,
    Fill,
    Geometry,
    Image,
    IndirectResource,
    Insets,
    KeynoteTheme,
    KeyxDocument,
    LayoutProperties,
    LineSpacingType,
    Movie,
    Override,
    Paragraph,
    ParagraphProperties,
    PlaybackOptions,
    Position,
    Presentation,
    RGBA,
    Rect,
    Resource,
    Shape as DrawnShape,
    Size,
    Slide,
    SlideBackground,
    SlideObject,
    Stroke,
    Text,
    Textbox,
    TextRun,
    BezierPath,
)
from creator_studio_doc_format.core import Line as StrokeLine
from creator_studio_doc_format.core import Path as ShapePath
from creator_studio_doc_format.validation import validate_document

# The route Keynote documents itself: the deck is written as a Keynote
# Interchange file (.keyx), Keynote opens it and saves a .key, then the
# finishing pass adds builds and slides math adds equations. Keynote's
# scripting adds only what the format has no place for: tables, skipped
# slides and transitions.
ALIGN = {"left": "left", "center": "center", "right": "right", "justify": "justified"}
VALIGN = {"middle": "center"}

SCRIPT = """
var where = "opening";
try {
for (var n = 0; n < spec.slides.length; n++) {
  var want = spec.slides[n];
  var slide = doc.slides[n];
  where = "slide " + (n + 1);
  addTables(slide, want, n);
  wrapUp(doc, slide, want, n);
}
where = "saving";
doc.save({in: Path(%s)});
} catch (error) {
  doc.close({saving: "no"});
  throw new Error(String(error) + " (" + where + ")");
}
var count = doc.slides.length;
doc.close({saving: "no"});
JSON.stringify({slides: count});
"""


def build(
    deck: Deck,
    out: pathlib.Path
) -> dict:
    with tempfile.TemporaryDirectory(prefix="slides-keyx-") as staging:
        work = pathlib.Path(staging)
        spec = Spec(deck, work).build()
        emitter = Emitter(deck, spec)
        keyx = work / "deck.keyx"
        emitter.document().save(str(keyx), pre_save_hooks=[validate_document])
        path = work / "deck.json"
        path.write_text(json.dumps(spec))
        script = OPEN % (
            jxa.literal(str(path)),
            jxa.literal(jxa.app_name()),
            jxa.literal(str(keyx)),
        ) + HELPERS + SCRIPT % (jxa.literal(str(out.resolve())),)
        result = jxa.run_json(script)
        finish.finish(out, emitter.wants)
        if any("$" in t["text"] for s in spec["slides"] for t in s["texts"]):
            converted = work / "equations.key"
            result["equations"] = equations.convert(out, converted)
            _replace(out, converted)
    return result


class Emitter:
    def __init__(
        self,
        deck: Deck,
        spec: dict
    ) -> None:
        self.deck = deck
        self.spec = spec
        self.resources: dict[str, bytes] = {}
        # What the finishing pass needs per slide: the slide's objects in the
        # order Keynote stacks them, then the tables scripting adds after.
        self.wants: list[dict] = []

    def document(self) -> KeyxDocument:
        slides = [self._slide(model, want) for model, want in zip(self.deck.slides, self.spec["slides"])]
        presentation = Presentation(
            theme=KeynoteTheme(name="White", locale="en_US"),
            slide_size=Size(width=self.spec["width"], height=self.spec["height"]),
            slides=slides,
        )
        return KeyxDocument(presentation, resources=self.resources)

    def _slide(
        self,
        model,
        want: dict
    ) -> Slide:
        # DeckWerk's shapes are drawn natively; the spec has a picture of each
        # one, which stands in only where the shape is not one of the deck's.
        shapes = {s.id: s for s in model.shapes}
        made = []
        for image in want["images"]:
            if image.get("id") in shapes and image["z"] == shapes[image["id"]].z:
                made.append((image["z"], self._shape(shapes[image["id"]]), {"id": image["id"]}))
            elif image.get("movie"):
                made.append((image["z"], self._movie(image), image))
            else:
                made.append((image["z"], self._image(image), image))
        for text in want["texts"]:
            made.append((text["z"], self._textbox(text), text))
        made.sort(key=lambda m: m[0])
        self.wants.append({"background": want["background"], "texts": [], "tables": want["tables"], "images": [m[2] for m in made], "builds": want["builds"]})
        return Slide(
            layout="Blank",
            background=SlideBackground(standard=Fill(color=_color(want["background"]))),
            contents=[SlideObject(object=m[1]) for m in made],
            note=Text(string=want["notes"]) if want.get("notes") else None,
        )

    def _textbox(self, t: dict) -> CanvasObject:
        top, right, bottom, left = t["padding"]
        paragraph = ParagraphProperties(
            alignment=ALIGN.get(t["align"], "left"),
            line_spacing=LineSpacingType(kind="relative", value=t["lineSpacing"]) if t.get("lineSpacing") else Override.not_set(),
            space_after=t["spaceAfter"],
            character_properties=_character(t["style"], t),
        )
        box = Textbox(
            geometry=_geometry(t["x"], t["y"], t["w"], t["h"], t.get("rot", 0.0)),
            stroke=Stroke(empty=True),
            opacity=t.get("opacity", 1.0),
            layout_properties=LayoutProperties(
                padding=Insets(top=top, right=right, bottom=bottom, left=left),
                vertical_alignment=VALIGN.get(t["valign"], t["valign"]),
                shrink_to_fit=False,
            ),
            paragraph_properties=paragraph,
            text=Text(paragraphs=_paragraphs(t["text"], t["runs"])),
        )
        return CanvasObject(textbox=box)

    def _image(self, image: dict) -> CanvasObject:
        picture = Image(
            geometry=_geometry(image["x"], image["y"], image["w"], image["h"], image.get("rot", 0.0)),
            aspect_ratio_locked=False,
            resource=self._resource(image["path"]),
            opacity=image.get("opacity", 1.0),
        )
        return CanvasObject(image=picture)

    def _movie(self, image: dict) -> CanvasObject:
        movie = Movie(
            geometry=_geometry(image["x"], image["y"], image["w"], image["h"], 0.0),
            resource=self._resource(image["path"]),
            playback_options=PlaybackOptions(loop_option="repeating" if image.get("loop") else "none"),
        )
        return CanvasObject(movie=movie)

    def _shape(self, s: Shape) -> CanvasObject:
        w, h = max(s.w, 1.0), max(s.h, 1.0)
        space = Rect(position=Position(x=0, y=0), size=Size(width=w, height=h))
        if s.kind == "path" and s.path:
            pw, ph = s.path_size or (w, h)
            d, space = s.path, Rect(position=Position(x=0, y=0), size=Size(width=pw, height=ph))
        elif s.kind == "ellipse":
            d = "M 0,%g A %g,%g 0 1 1 %g,%g A %g,%g 0 1 1 0,%g Z" % (h / 2, w / 2, h / 2, w, h / 2, w / 2, h / 2, h / 2)
        elif s.kind in ("line", "arrow"):
            d = "M 0,%g L %g,%g" % (h / 2, w, h / 2)
        else:
            d = _rounded(w, h, min(s.radius, w / 2, h / 2))
        filled = s.fill and s.fill != "none" and s.kind not in ("line", "arrow")
        stroked = s.stroke and s.stroke != "none" and s.stroke_width > 0
        shape = DrawnShape(
            geometry=_geometry(s.x, s.y, w, h, s.rot),
            path=ShapePath(bezier=BezierPath(path=d, space=space)),
            fill=Fill(color=_color(s.fill)) if filled else Fill(color=Color(rgba=RGBA(alpha=0))),
            stroke=Stroke(line=StrokeLine(color=_color(s.stroke), width=max(s.stroke_width, 0.25))) if stroked else Stroke(empty=True),
            head="filled_arrow" if s.arrow_end or (s.kind == "arrow" and not s.arrow_start) else "none",
            tail="filled_arrow" if s.arrow_start else "none",
            opacity=s.opacity,
        )
        return CanvasObject(shape=shape)

    def _resource(self, path: str) -> Resource:
        source = pathlib.Path(path)
        name = "r%d%s" % (len(self.resources), source.suffix.lower())
        self.resources[name] = source.read_bytes()
        return Resource(indirect=IndirectResource(filename=name))


def _paragraphs(
    text: str,
    runs: list[dict]
) -> list[Paragraph]:
    # Runs index the whole text; paragraphs break at newlines.
    out, offset = [], 0
    for line in text.split("\n"):
        start, end = offset, offset + len(line)
        cuts = sorted({start, end} | {max(start, min(end, c)) for r in runs for c in (r["start"], r["end"])})
        contents = []
        for a, b in zip(cuts, cuts[1:]):
            covering = [r for r in runs if r["start"] <= a and r["end"] >= b]
            style = _character(covering[-1]["style"], {}) if covering else None
            contents.append(Constituent(run=TextRun(string=text[a:b], style=style)))
        out.append(Paragraph(contents=contents or [Constituent(run=TextRun(string=""))]))
        offset = end + 1
    return out


def _character(
    style: dict,
    t: dict
) -> CharacterProperties:
    props = {}
    if style.get("font"):
        props["font_name"] = style["font"]
    if style.get("size"):
        props["font_size"] = float(style["size"])
    if style.get("color"):
        props["character_fill"] = Fill(color=_color(style["color"]))
    if t.get("tracking"):
        props["tracking"] = t["tracking"]
    if t.get("underline") or style.get("underline"):
        props["underline"] = "single"
    return CharacterProperties(**props)


def _color(value: str | list) -> Color:
    # The spec gives JXA's 16-bit channels or a CSS colour.
    if isinstance(value, (list, tuple)):
        r, g, b, a = [c / 65535.0 for c in value[:3]] + [1.0]
    else:
        r, g, b, a = color.to_rgba(value)
    return Color(rgba=RGBA(red=r, green=g, blue=b, alpha=a))


def _geometry(
    x: float,
    y: float,
    w: float,
    h: float,
    rot: float
) -> Geometry:
    # DeckWerk turns clockwise about the centre of the unturned box; the
    # format wants a counterclockwise angle and the turned box's corner.
    a = math.radians(rot)
    bw = abs(w * math.cos(a)) + abs(h * math.sin(a))
    bh = abs(w * math.sin(a)) + abs(h * math.cos(a))
    cx, cy = x + w / 2, y + h / 2
    return Geometry(position=Position(x=cx - bw / 2, y=cy - bh / 2), size=Size(width=w, height=h), angle=-rot % 360)


def _rounded(
    w: float,
    h: float,
    r: float
) -> str:
    if r <= 0:
        return "M 0,0 L %g,0 L %g,%g L 0,%g Z" % (w, w, h, h)
    return "M %g,0 L %g,0 A %g,%g 0 0 1 %g,%g L %g,%g A %g,%g 0 0 1 %g,%g L %g,%g A %g,%g 0 0 1 0,%g L 0,%g A %g,%g 0 0 1 %g,0 Z" % (r, w - r, r, r, w, r, w, h - r, r, r, w - r, h, r, h, r, r, h - r, r, r, r, r)
