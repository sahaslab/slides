import sys
import re
import json
import shutil
import pathlib
import tempfile
import subprocess
from slides import color, theme
from slides.emit import fonts
from slides.keynote import finish, jxa, math
from slides.model import Deck, Image, Run, Shape, Slide, Table, TextItem
from slides.writers import pptx as layout

# Keynote builds the deck itself, so the file it saves is one it can open.
# One osascript run reads a JSON spec and lays out every slide; a headless
# pass then sets what Keynote's scripting cannot (backgrounds, alignment),
# and slides math turns $...$ into native equations.
# Opens the deck at the given path and stops if it was open already.
OPEN = """
ObjC.import("Foundation");
function readSpec(path) {
  var s = $.NSString.stringWithContentsOfFileEncodingError(
    path, $.NSUTF8StringEncoding, null);
  return JSON.parse(ObjC.unwrap(s));
}
var spec = readSpec(%s);
var app = Application(%s);
// The deck is a copy of a blank .key at the output path, opened rather than
// made untitled, so Keynote autosaves into it and never into iCloud.
app.includeStandardAdditions = true;
var before = app.documents.id();
var doc = app.open(Path(%s));
// open returns before the deck has finished loading.
for (var w = 0; w < 100; w++) {
  try { if (doc.slides.length > 0) { break; } } catch (e) {}
  delay(0.1);
}
if (before.indexOf(doc.id()) !== -1) { throw new Error("the output deck was already open"); }
"""

# What both routes share: setting a face, turning, styling text, making a
# slide's tables, and its notes, skip and transition.
HELPERS = """
// A face Keynote will not take (some variable-font instances) falls back
// to its family, then to the default, rather than failing the whole deck.
function face(set, s) {
  var names = [s.font, s.family];
  for (var k = 0; k < names.length; k++) {
    if (!names[k]) { continue; }
    try { set(names[k]); return; } catch (e) {}
  }
}
// Rotation is set after the size, as Keynote turns an item about its centre.
// Keynote turns counterclockwise, DeckWerk clockwise.
function turn(item, t) {
  if (t.rot) { item.rotation = (360 - t.rot % 360) % 360; }
  if (t.opacity !== undefined && t.opacity < 1) { item.opacity = Math.round(t.opacity * 100); }
}
function look(text, s) {
  face(function (name) { text.font = name; }, s);
  if (s.size) { text.size = s.size; }
  if (s.color) { text.color = s.color; }
}
function addTables(slide, want, n) {
  for (var i = 0; i < want.tables.length; i++) {
    var tb = want.tables[i];
    where = "slide " + (n + 1) + ", table " + (i + 1);
    slide.tables.push(app.Table({
      rowCount: tb.rows.length,
      columnCount: tb.columns,
      position: {x: tb.x, y: tb.y},
      width: tb.w,
      height: tb.h
    }));
    var made = slide.tables[slide.tables.length - 1];
    made.headerColumnCount = 0;
    made.footerRowCount = 0;
    var all = made.cellRange;
    face(function (name) { all.fontName = name; }, tb.style);
    all.fontSize = tb.style.size;
    all.textColor = tb.style.color;
    all.backgroundColor = tb.fill;
    if (tb.cells) { all.alignment = tb.align; }
    if (tb.widths) {
      for (var c = 0; c < tb.widths.length; c++) { made.columns[c].width = tb.widths[c]; }
    }
    for (var r = 0; r < tb.rows.length; r++) {
      for (var c = 0; c < tb.rows[r].length; c++) {
        made.rows[r].cells[c].value = tb.rows[r][c];
      }
    }
    // DeckWerk styles each cell itself; Keynote's header row would not match.
    if (tb.cells) {
      made.headerRowCount = 0;
      for (var r = 0; r < tb.cells.length; r++) {
        for (var c = 0; c < tb.cells[r].length; c++) {
          var own = tb.cells[r][c];
          var cell = made.rows[r].cells[c];
          if (own.color) { cell.textColor = own.color; }
          if (own.fill) { cell.backgroundColor = own.fill; }
          if (own.font) { face(function (name) { cell.fontName = name; }, {font: own.font}); }
          if (own.size) { cell.fontSize = own.size; }
          if (own.align) { cell.alignment = own.align === "justify" ? "justify" : own.align; }
        }
      }
    }
  }
}
function wrapUp(doc, slide, want, n) {
  where = "slide " + (n + 1) + ", notes and transition";
  slide.presenterNotes = want.notes;
  if (want.skipped) { slide.skipped = true; }
  if (want.transition && n > 0) {
    doc.slides[n - 1].transitionProperties = {
      transitionEffect: want.transition,
      transitionDuration: want.transitionDuration,
      automaticTransition: false
    };
  }
}
"""

# Lays out every slide of a blank deck from the spec.
SCRIPT = """
doc.width = spec.width;
doc.height = spec.height;
var blank = doc.slideLayouts.byName("Blank");
var where = "opening";
var fitted = [];
try {
for (var n = 0; n < spec.slides.length; n++) {
  var want = spec.slides[n];
  where = "slide " + (n + 1);
  var slide;
  if (n === 0) {
    slide = doc.slides[0];
    slide.baseLayout = blank;
  } else {
    doc.slides.push(app.Slide({baseLayout: blank}));
    slide = doc.slides[doc.slides.length - 1];
  }
  var movies = 0;
  for (var i = 0; i < want.images.length; i++) {
    var img = want.images[i];
    where = "slide " + (n + 1) + ", image " + (i + 1);
    slide.images.push(app.Image({file: Path(img.path), position: {x: img.x, y: img.y}, width: img.w, height: img.h}));
    // A video comes back as a movie. An SVG comes back as shapes, so the
    // builder hands over a picture of any SVG that needs turning or fading.
    if (img.rot || (img.opacity !== undefined && img.opacity < 1)) {
      turn(img.movie ? slide.movies[movies] : slide.images[slide.images.length - 1], img);
    }
    if (img.movie) {
      if (img.loop) slide.movies[movies].repetitionMethod = "loop";
      movies++;
    }
  }
  // New text items land ahead of the layout's hidden placeholders, so the
  // i-th one made here is textItems[i], not the last in the list.
  for (var i = 0; i < want.texts.length; i++) {
    var t = want.texts[i];
    where = "slide " + (n + 1) + ", text " + (i + 1);
    slide.textItems.push(app.TextItem({objectText: t.text, position: {x: t.x, y: t.y}, width: t.w, height: t.h}));
    var item = slide.textItems[i];
    look(item.objectText, t.style);
    // DeckWerk shrinks a fitted box's text until it fits; Keynote's text box
    // grows instead, so shrink it here while it clearly overflows.
    if (t.fit && t.sizes) {
      if (t.measure) { item.objectText = t.measure; look(item.objectText, t.style); }
      var paragraphs = item.objectText.paragraphs;
      var scale = 1;
      var resize = function () {
        for (var p = 0; p < t.sizes.length && p < paragraphs.length; p++) {
          if (t.sizes[p]) { paragraphs[p].size = t.sizes[p] * scale; }
        }
      };
      if (t.sizes.some(function (s) { return s && s !== t.style.size; })) { resize(); }
      // Line spacing is set in the file afterwards; allow for it here.
      var spacing = t.lineSpacing || 1;
      for (var k = 0; k < 8 && item.height() * spacing > t.h * spec.fitSlack; k++) {
        scale = scale * 0.92;
        resize();
      }
      if (scale < 1) { fitted.push([n, i, scale]); }
      if (t.measure) {
        item.objectText = t.text;
        look(item.objectText, t.style);
        paragraphs = item.objectText.paragraphs;
        if (scale < 1) { resize(); }
      }
    }
    // Height and vertical alignment are set in the file afterwards, where
    // Keynote keeps them however the text's size changes.
    turn(item, t);
  }
  addTables(slide, want, n);
  wrapUp(doc, slide, want, n);
}
where = "saving";
doc.save();
} catch (error) {
  doc.close({saving: "no"});
  throw new Error(String(error) + " (" + where + ")");
}
var count = doc.slides.length;
doc.close({saving: "no"});
JSON.stringify({slides: count, fitted: fitted});
"""

FACES_SCRIPT = """
ObjC.import("AppKit");
var families = %s;
var manager = $.NSFontManager.sharedFontManager;
var out = {};
for (var i = 0; i < families.length; i++) {
  var members = manager.availableMembersOfFontFamily(families[i]);
  out[families[i]] = members.isNil() ? null : ObjC.deepUnwrap(members).map(function (m) { return [m[0], m[2], m[3]]; });
}
JSON.stringify(out);
"""

FACE_NAMES_SCRIPT = """
ObjC.import("AppKit");
var names = %s;
JSON.stringify(names.filter(function (n) { return !$.NSFont.fontWithNameSize(n, 12).isNil(); }));
"""

METRICS_SCRIPT = """
ObjC.import("AppKit");
var names = %s;
var out = {};
for (var i = 0; i < names.length; i++) {
  var font = $.NSFont.fontWithNameSize(names[i], 100);
  out[names[i]] = font.isNil() ? null : (font.ascender - font.descender + font.leading) / 100;
}
JSON.stringify(out);
"""
PLAYABLE = (".mp4", ".mov", ".m4v")

# CSS font-weight to AppKit's 0-15 weight scale.
APPKIT_WEIGHT = {100: 2, 200: 3, 300: 4, 400: 5, 500: 6, 600: 8, 700: 9, 800: 10, 900: 11}
ITALIC_TRAIT = 1
BAKE_SCALE = 2.0
BOLD_WEIGHT = 600
WEIGHT_NAMES = {
    "thin": 100, "hairline": 100, "extralight": 200, "ultralight": 200, "light": 300,
    "regular": 400, "roman": 400, "book": 400, "normal": 400, "medium": 500,
    "semibold": 600, "demibold": 600, "bold": 700, "extrabold": 800, "ultrabold": 800,
    "heavy": 900, "black": 900,
}
NOWRAP_SLACK = 0.25
# The browser's root font size, which DeckWerk keeps.
ROOT_FONT_SIZE = 16.0
# SVG features Keynote's import drops: patterns, gradient stop transparency,
# filters, masks and blend modes.
SVG_TROUBLE = re.compile(r"<(pattern|filter|mask)\b|stop-opacity|mix-blend-mode")
# Reusable paths and the <use> elements that draw them, as matplotlib writes
# text glyphs and markers.
REUSABLE_PATH = re.compile(r'<path id="([^"]+)"([^>]*?)/>', re.DOTALL)
USE = re.compile(r'<use (?:xlink:)?href="#([^"]+)"([^>]*?)/>', re.DOTALL)
# Keynote sets text a little larger than the browser: shrink a fitted box
# only once its text runs this far past DeckWerk's box.
FIT_SLACK = 1.12
BLANK = pathlib.Path(__file__).with_name("blank.key")


def build(
    deck: Deck,
    out: pathlib.Path,
    equations: bool = True
) -> dict:
    with tempfile.TemporaryDirectory(prefix="slides-build-") as staging:
        work = pathlib.Path(staging)
        spec = Spec(deck, work).build()
        path = work / "deck.json"
        path.write_text(json.dumps(spec))
        shutil.copyfile(BLANK, out)
        script = OPEN % (
            jxa.literal(str(path)),
            jxa.literal(jxa.app_name()),
            jxa.literal(str(out.resolve())),
        ) + HELPERS + SCRIPT
        result = jxa.run_json(script)
        for n, i, ratio in result.get("fitted", []):
            _shrink(spec["slides"][n]["texts"][i], ratio)
            sys.stderr.write("slide %d: shrank a fitted text box to %d%%\n" % (n + 1, round(ratio * 100)))
        finish.finish(out, spec["slides"])
        if equations and any("$" in t["text"] for s in spec["slides"] for t in s["texts"]):
            converted = work / "equations.key"
            result["equations"] = math.convert(out, converted)
            _replace(out, converted)
    return result


class Spec:
    def __init__(
        self,
        deck: Deck,
        work: pathlib.Path
    ) -> None:
        self.deck = deck
        self.work = work
        self.palette = theme.extract(deck)
        self.faces = Faces(_stacks(deck))
        self.baked = 0

    def build(self) -> dict:
        slides = [self._slide(slide) for slide in self.deck.slides]
        _line_spacing([t for s in slides for t in s["texts"]])
        return {
            "width": int(self.deck.width),
            "height": int(self.deck.height),
            "slides": slides,
            "fitSlack": FIT_SLACK,
        }

    def _slide(self, slide: Slide) -> dict:
        ground = slide.background or self.palette.background
        styles = layout._styles(self.deck, self.palette, ground)
        texts = []
        for index, item in enumerate(slide.items + slide.numbers):
            role = "title" if item.role == "title" else "body"
            fallback = layout._scaled(layout.TITLE_BOX, self.deck) if role == "title" else layout._body_slot(index, max(len(slide.items), 1), self.deck)
            texts.append(dict(self._text(item, layout._geometry(item) or fallback, styles[role]), id=item.id))
        # Shapes go down first, under pictures and text, as DeckWerk's cards
        # and rules sit under what they frame.
        images = [dict(self._shape(shape), id=shape.id, z=shape.z) for shape in slide.shapes]
        for image in slide.images:
            box = self._image(image)
            if box:
                images.append(dict(box, id=image.id, z=image.z, rot=image.rot, opacity=image.opacity))
        for embed in slide.embeds:
            movie = layout._resolve(self.deck, embed.src) if embed.kind == "video" else None
            if movie is not None and movie.suffix.lower() in PLAYABLE:
                # Keynote makes a movie from a video file handed over as an image.
                x, y, w, h = layout._geometry(embed) or layout._scaled(layout.MEDIA_BOX, self.deck)
                images.append({"path": str(movie.resolve()), "x": x, "y": y, "w": w, "h": h, "movie": True, "autoplay": embed.autoplay, "loop": embed.loop, "id": embed.id, "z": embed.z})
                continue
            poster = self._image(Image(path=embed.poster, x=embed.x, y=embed.y, w=embed.w, h=embed.h))
            if poster:
                images.append(dict(poster, id=embed.id, z=embed.z))
            else:
                box = layout._geometry(embed) or layout._scaled(layout.MEDIA_BOX, self.deck)
                texts.append(dict(self._text(TextItem(text=embed.label()), box, styles["body"]), id=embed.id))
        tables = []
        for offset, table in enumerate(slide.tables):
            if not table.rows:
                continue
            if any(math.find_equations(str(cell)) for row in table.rows for cell in row):
                # Keynote tables cannot hold equations; a grid of text boxes can.
                cells, fills = self._grid(table, offset, styles["table"])
                texts.extend(dict(cell, id=table.id, z=table.z) for cell in cells)
                images.extend(dict(self._shape(fill), id=table.id, z=table.z - 0.5) for fill in fills)
            else:
                tables.append(dict(self._table(table, offset, styles["table"], ground), id=table.id, z=table.z))
        return {
            "background": ground,
            "texts": texts,
            "images": images,
            "tables": tables,
            "notes": slide.notes,
            "skipped": slide.skipped,
            "transition": slide.transition,
            "transitionDuration": slide.transition_duration,
            "builds": [
                {"target": b.target, "effect": b.effect, "trigger": b.trigger, "delay": b.delay, "by": b.by, "animation": b.animation, "duration": b.duration}
                for b in slide.builds
            ],
        }

    def _text(
        self,
        item: TextItem,
        box: tuple[float, float, float, float],
        fallback: "layout.TextStyle"
    ) -> dict:
        x, y, w, h = box
        look = self._look(item.style, fallback)
        align = item.style.get("text-align", "left")
        if item.nowrap:
            # DeckWerk never wraps this box; Keynote's metrics can run a few
            # pixels wider, so give it room on the side the text grows to.
            spare = w * NOWRAP_SLACK
            x -= {"center": spare / 2.0, "right": spare}.get(align, 0.0)
            w += spare
        text, runs = _unescaped(_transformed(item.text, item.style.get("text-transform")), [self._run(run, item.style) for run in item.runs])
        return {
            "text": text,
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "style": look,
            "runs": runs,
            "align": align,
            "valign": item.style.get("vertical-align", "top"),
            "lineHeight": _line_height(item.style.get("line-height"), look["size"]),
            "lineHeights": _paragraph_line_heights(text, item.runs, look["size"]),
            "aligns": _paragraph_aligns(text, item.runs, align),
            "spaceAfter": _px(item.style.get("paragraph-spacing")) or 0.0,
            "tracking": _tracking(item.style.get("letter-spacing"), look["size"]),
            "underline": "underline" in (item.style.get("text-decoration") or ""),
            "bold": (_named_weight(look["font"]) or _weight(item.style.get("font-weight"))) >= BOLD_WEIGHT,
            "shadow": _shadow(item.style.get("text-shadow")),
            "padding": list(item.padding) if item.padding else [0.0, 0.0, 0.0, 0.0],
            "fit": item.fit,
            "sizes": _paragraph_sizes(item.text, [self._run(run, item.style) for run in item.runs], look["size"]) if item.fit else None,
            # A box still holds its TeX source when Keynote measures it, so
            # it is measured with plain text about as wide as each equation.
            "measure": _without_math(text) if item.fit and math.find_equations(text) else None,
            "columns": list(item.columns) if item.columns else None,
            "rot": item.rot,
            "opacity": item.opacity,
            "z": item.z,
        }

    def _look(
        self,
        css: dict[str, str],
        fallback: "layout.TextStyle"
    ) -> dict:
        size = _px(css.get("font-size"))
        colour = _css_colour(css.get("color")) or fallback.color
        stack = css.get("font-family") or fallback.font
        return {
            "font": self.faces.name(stack, css.get("font-weight"), css.get("font-style")),
            "family": self.faces.family(stack),
            "size": size if size else fallback.size,
            "color": _jxa_colour(colour),
        }

    def _run(
        self,
        run: Run,
        base: dict[str, str]
    ) -> dict:
        # Only what the run changes: re-sending the item's own look for every
        # character would cost an Apple Event each for nothing.
        merged = dict(base)
        merged.update(run.style)
        look = {}
        if "color" in run.style and _css_colour(run.style["color"]):
            look["color"] = _css_colour(run.style["color"])
        if "font-size" in run.style and _size(run.style["font-size"], _px(base.get("font-size"))):
            look["size"] = _size(run.style["font-size"], _px(base.get("font-size")))
        if "font-weight" in run.style or "font-style" in run.style or "font-family" in run.style:
            look["font"] = self.faces.name(merged.get("font-family") or "", merged.get("font-weight"), merged.get("font-style"))
            # Keynote draws a run's weight and slant from these flags and
            # ignores them in the face name alone.
            look["bold"] = (_named_weight(look["font"]) or _weight(merged.get("font-weight"))) >= BOLD_WEIGHT
            look["italic"] = (merged.get("font-style") or "").strip() == "italic"
        if "letter-spacing" in run.style:
            size = _px(merged.get("font-size")) or _px(base.get("font-size")) or 0.0
            look["tracking"] = _tracking(run.style["letter-spacing"], size)
        if "text-decoration" in run.style:
            look["underline"] = "underline" in run.style["text-decoration"]
        return {"start": run.start, "end": run.end, "style": look}

    def _image(self, image: Image) -> dict | None:
        source = layout._resolve(self.deck, image.path)
        if source is None:
            return None
        x, y, w, h = layout._geometry(image) or layout._scaled(layout.MEDIA_BOX, self.deck)
        if image.mask or image.radius or image.crop or image.fit in ("cover", "fill") or image.adjust:
            baked = self._bake(source, image, w, h)
            if baked is not None:
                return {"path": str(baked), "x": x, "y": y, "w": w, "h": h}
        if layout._is_svg(source):
            source = self._svg(source, image, max(w, h) * BAKE_SCALE)
        width, height = _natural_size(source)
        scale = min(w / width, h / height)
        return {
            "path": str(source.resolve()),
            "x": x + (w - width * scale) / 2.0,
            "y": y + (h - height * scale) / 2.0,
            "w": width * scale,
            "h": height * scale,
        }

    def _svg(
        self,
        source: pathlib.Path,
        image: Image,
        width: float
    ) -> pathlib.Path:
        # Keynote draws most SVG as vector art once each glyph is drawn in
        # place, but drops some features, and cannot turn or fade it. Those
        # files go over as a picture macOS draws instead.
        markup = source.read_text(encoding="utf-8", errors="replace")
        if SVG_TROUBLE.search(markup) or image.rot or image.opacity < 1:
            drawn = _sips(source, self.work, width)
            if drawn is not None:
                return drawn
        self.baked += 1
        staged = self.work / ("vector-%d.svg" % (self.baked,))
        staged.write_text(_inline_uses(markup))
        return staged

    def _shape(self, shape: Shape) -> dict:
        # Keynote's scripting can neither fill a shape nor make an ellipse or
        # arrow, but it places an SVG as vector art: draw the shape as one.
        self.baked += 1
        path = self.work / ("shape-%d.svg" % (self.baked,))
        svg, box = _shape_svg(shape)
        path.write_text(svg)
        x, y, w, h = box
        return {"path": str(path), "x": x, "y": y, "w": w, "h": h}

    def _bake(
        self,
        source: pathlib.Path,
        image: Image,
        w: float,
        h: float
    ) -> pathlib.Path | None:
        # Keynote's scripting can neither crop nor mask, so the picture is
        # drawn as DeckWerk shows it, window, crop and mask included.
        import PIL.Image
        import PIL.ImageDraw
        picture = _raster(source, self.work, max(w, h) * BAKE_SCALE * 2)
        if picture is None:
            return None
        if image.adjust:
            picture = _adjusted(picture, image.adjust)
        pw, ph = picture.size
        if image.crop:
            sx, sy, sw, sh = image.crop
        elif image.fit == "fill":
            sx, sy, sw, sh = 0.0, 0.0, w, h
        else:
            scale = max(w / pw, h / ph) if image.fit == "cover" else min(w / pw, h / ph)
            sw, sh = pw * scale, ph * scale
            sx, sy = (w - sw) / 2.0, (h - sh) / 2.0
        k = BAKE_SCALE
        canvas = PIL.Image.new("RGBA", (int(round(w * k)), int(round(h * k))), (0, 0, 0, 0))
        placed = picture.convert("RGBA").resize((max(1, int(round(sw * k))), max(1, int(round(sh * k)))))
        canvas.paste(placed, (int(round(sx * k)), int(round(sy * k))), placed)
        mask = PIL.Image.new("L", canvas.size, 0)
        draw = PIL.ImageDraw.Draw(mask)
        box = (0, 0, canvas.size[0] - 1, canvas.size[1] - 1)
        if image.mask == "circle":
            draw.ellipse(box, fill=255)
        else:
            draw.rounded_rectangle(box, radius=image.radius * k, fill=255)
        canvas.putalpha(_multiply(canvas.getchannel("A"), mask))
        self.baked += 1
        path = self.work / ("image-%d.png" % (self.baked,))
        canvas.save(path)
        return path

    def _cells(
        self,
        table: Table,
        base: dict
    ) -> list[list[dict]]:
        # Each cell's own look, only where it differs from the table's.
        out = []
        for row in table.looks:
            made = []
            for css in row:
                cell = {}
                if "color" in css and _css_colour(css["color"]):
                    cell["color"] = _jxa_colour(_css_colour(css["color"]))
                if "background-color" in css:
                    cell["fill"] = _jxa_colour(css["background-color"])
                if "font-weight" in css or "font-style" in css or "font-family" in css:
                    stack = ", ".join(s for s in (css.get("font-family"), table.style.get("font-family")) if s)
                    cell["font"] = self.faces.name(stack, css.get("font-weight"), css.get("font-style"))
                if _px(css.get("font-size")):
                    cell["size"] = _px(css["font-size"])
                if css.get("text-align") in ("left", "center", "right", "justify"):
                    cell["align"] = css["text-align"]
                made.append(cell)
            out.append(made)
        return out

    def _grid(
        self,
        table: Table,
        offset: int,
        fallback: "layout.TextStyle"
    ) -> tuple[list[dict], list[Shape]]:
        rows = [[str(cell) for cell in row] for row in (table.lines or table.rows)]
        columns = max(len(row) for row in rows)
        x = table.x if table.x is not None else self.deck.width * layout.MARGIN
        y = table.y if table.y is not None else self.deck.height * (layout.TABLE_TOP + offset * layout.TABLE_STEP)
        w = table.w if table.w is not None else self.deck.width * layout.TABLE_WIDTH
        h = table.h if table.h is not None else len(rows) * fallback.size * layout.ROW_SCALE
        cell_w, cell_h = w / columns, h / len(rows)
        base = dict(table.style)
        base.setdefault("text-align", "center")
        base["vertical-align"] = "middle"
        cells = []
        fills = []
        for r, row in enumerate(rows):
            style = dict(base, **({"font-weight": "700"} if r == 0 and table.looks is None else {}))
            for c, cell in enumerate(row):
                own = table.looks[r][c] if table.looks and c < len(table.looks[r]) else {}
                if own.get("background-color"):
                    fills.append(Shape(kind="rect", x=x + c * cell_w, y=y + r * cell_h, w=cell_w, h=cell_h, fill=own["background-color"]))
                if not cell.strip():
                    continue
                item = TextItem(text=cell, style=dict(style, **{k: v for k, v in own.items() if k != "background-color"}))
                cells.append(self._text(item, (x + c * cell_w, y + r * cell_h, cell_w, cell_h), fallback))
        return cells, fills

    def _table(
        self,
        table: Table,
        offset: int,
        fallback: "layout.TextStyle",
        ground: str
    ) -> dict:
        rows = [[_unescaped(str(cell), [])[0] for cell in row] for row in (table.lines or table.rows)]
        x = table.x if table.x is not None else self.deck.width * layout.MARGIN
        y = table.y if table.y is not None else self.deck.height * (layout.TABLE_TOP + offset * layout.TABLE_STEP)
        w = table.w if table.w is not None else self.deck.width * layout.TABLE_WIDTH
        h = table.h if table.h is not None else len(rows) * fallback.size * layout.ROW_SCALE
        # Keynote will not edit the cells of a table that hangs off the slide.
        w, h = min(w, self.deck.width), min(h, self.deck.height)
        x = max(0.0, min(x, self.deck.width - w))
        y = max(0.0, min(y, self.deck.height - h))
        look = self._look(table.style, fallback)
        if table.looks is None:
            look["size"] = min(look["size"], fallback.size)
        return {
            "rows": rows,
            "columns": max(len(row) for row in rows),
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "style": look,
            # DeckWerk's tables are see-through unless a cell says otherwise.
            "fill": _jxa_colour(ground) if table.looks is not None else _jxa_colour(color.mix(self.palette.foreground, ground, 0.92)),
            "cells": self._cells(table, look) if table.looks is not None else None,
            "align": table.style.get("text-align") if table.style.get("text-align") in ("left", "center", "right", "justify") else "left",
            "widths": [v * w / sum(table.widths) for v in table.widths] if table.widths and sum(table.widths) else None,
        }


class Faces:
    # CSS font stacks, weights and styles to the installed face Keynote
    # should use, looked up once per build through AppKit.
    def __init__(self, stacks: list[str]) -> None:
        families = sorted(set(name for stack in stacks for name in fonts.split_stack(stack)[1]))
        self.members: dict[str, list] = {}
        if families:
            script = FACES_SCRIPT % (json.dumps(families),)
            result = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, check=True)
            self.members = {k: v for k, v in json.loads(result.stdout).items() if v}
        # Stacks written by a Keynote import can name a face, such as
        # "AvenirNext-Bold", where CSS expects a family.
        self.faces: set[str] = set()
        loose = [name for name in families if name not in self.members]
        if loose:
            script = FACE_NAMES_SCRIPT % (json.dumps(loose),)
            result = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, check=True)
            self.faces = set(json.loads(result.stdout))

    def family(self, stack: str) -> str | None:
        return next((f for f in fonts.split_stack(stack)[1] if f in self.members), None)

    def name(
        self,
        stack: str,
        weight: str | None,
        style: str | None
    ) -> str:
        wanted = APPKIT_WEIGHT.get(_weight(weight), 5)
        italic = (style or "").strip() == "italic"
        for family in fonts.split_stack(stack)[1]:
            if family in self.faces:
                return family
            members = self.members.get(family)
            if not members:
                continue
            same = [m for m in members if bool(m[2] & ITALIC_TRAIT) == italic] or members
            # A variable font's named instances can all report one AppKit
            # weight; the weight in the instance's name is the reliable one.
            named = [m for m in same if _named_weight(m[0]) is not None]
            if named:
                target = _weight(weight)
                # CSS breaks a tie toward lighter faces up to 500, heavier above.
                def distance(m: list) -> tuple:
                    gap = _named_weight(m[0]) - target
                    lighter = gap <= 0 if target <= 500 else gap >= 0
                    return (abs(gap), not lighter, m[0])
                return min(named, key=distance)[0]
            return min(same, key=lambda m: (abs(m[1] - wanted), m[0]))[0]
        return "HelveticaNeue"


def _shape_svg(shape: Shape) -> tuple[str, tuple[float, float, float, float]]:
    import math as maths
    w, h = max(shape.w, 1.0), max(shape.h, 1.0)
    fill = shape.fill or "none"
    stroke = shape.stroke or "none"
    width = shape.stroke_width if shape.stroke else 0.0
    ends = None
    if shape.kind == "ellipse":
        body = "<ellipse cx=\"0\" cy=\"0\" rx=\"%s\" ry=\"%s\"/>" % (w / 2.0, h / 2.0)
    elif shape.kind in ("line", "arrow"):
        body = "<line x1=\"%s\" y1=\"0\" x2=\"%s\" y2=\"0\"/>" % (-w / 2.0, w / 2.0)
        ends = ((-w / 2.0, 0.0), (w / 2.0, 0.0), (w / 2.0, 0.0), (-w / 2.0, 0.0))
        fill = "none"
    elif shape.kind == "path" and shape.path:
        sx, sy = (w / shape.path_size[0], h / shape.path_size[1]) if shape.path_size else (1.0, 1.0)
        body = "<path transform=\"translate(%s %s) scale(%s %s)\" d=\"%s\"/>" % (-w / 2.0, -h / 2.0, sx, sy, shape.path)
        found = _path_ends(shape.path)
        if found:
            ends = tuple((x * sx - w / 2.0, y * sy - h / 2.0) for x, y in found)
    else:
        body = "<rect x=\"%s\" y=\"%s\" width=\"%s\" height=\"%s\" rx=\"%s\"/>" % (-w / 2.0, -h / 2.0, w, h, shape.radius)
    reach = 0.0
    if ends and shape.stroke:
        start, after_start, end, before_end = ends
        heads = [(end, before_end, shape.arrow_end_style if shape.arrow_end or (shape.kind == "arrow" and not shape.arrow_start) else None, shape.arrow_end_size)]
        heads.append((start, after_start, shape.arrow_start_style if shape.arrow_start else None, shape.arrow_start_size))
        for tip, toward, style, size in heads:
            if style is None:
                continue
            unit = (size or width * HEAD_UNIT) / HEAD_UNIT
            reach = max(reach, unit * 10.0)
            angle = maths.degrees(maths.atan2(tip[1] - toward[1], tip[0] - toward[0]))
            body += _head(style, tip, angle, unit, stroke)
    pad = max(shape.stroke_width * 3.0, reach) + 2.0
    if shape.rot:
        side = maths.hypot(w, h) + 2.0 * pad
        canvas = (side, side)
    else:
        canvas = (w + 2.0 * pad, h + 2.0 * pad)
    cx, cy = shape.x + shape.w / 2.0, shape.y + shape.h / 2.0
    cap = " stroke-linecap=\"%s\"" % (shape.cap,) if shape.cap else ""
    svg = (
        "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"%s\" height=\"%s\" viewBox=\"0 0 %s %s\">"
        "<g transform=\"translate(%s %s) rotate(%s)\" fill=\"%s\" stroke=\"%s\" stroke-width=\"%s\"%s opacity=\"%s\">%s</g></svg>"
    ) % (canvas[0], canvas[1], canvas[0], canvas[1], canvas[0] / 2.0, canvas[1] / 2.0, shape.rot, fill, stroke, width, cap, shape.opacity, body)
    return svg, (cx - canvas[0] / 2.0, cy - canvas[1] / 2.0, canvas[0], canvas[1])


# DeckWerk's arrowheads in head units, tip toward +x, and the x of their
# frontmost point. "fill" heads are filled, the rest stroked one unit wide.
HEADS = {
    "triangle": ("fill", "M-5,-3 L1,0 L-5,3 Z", 1.0),
    "open": ("stroke", "M-4.5,-3 L0.5,0 L-4.5,3", 1.0),
    "stealth": ("fill", "M1,0 L-5,-3 L-3.5,0 L-5,3 Z", 1.0),
    "open-triangle": ("stroke", "M-5,-3 L0.5,0 L-5,3 Z", 1.0),
    "barbed": ("fill", "M1,0 L-6,-3.5 L-4,0 L-6,3.5 Z", 1.0),
    "curved": ("stroke", "M-5,-3.5 Q-1.5,-0.8 0.5,0 Q-1.5,0.8 -5,3.5", 1.0),
    "circle": ("fill", "M0,0 A2.5,2.5 0 1,0 5,0 A2.5,2.5 0 1,0 0,0 Z", 5.5),
    "dot": ("fill", "M-2,0 A2,2 0 1,0 2,0 A2,2 0 1,0 -2,0 Z", 2.0),
    "bar": ("fill", "M-0.5,-3 L0.5,-3 L0.5,3 L-0.5,3 Z", 0.5),
}
HEAD_UNIT = 6.0


def _head(
    style: str,
    tip: tuple[float, float],
    angle: float,
    unit: float,
    paint: str
) -> str:
    kind, d, front = HEADS.get(style, HEADS["triangle"])
    look = "fill=\"%s\" stroke=\"none\"" % (paint,) if kind == "fill" else "fill=\"none\" stroke=\"%s\" stroke-width=\"1\" stroke-linecap=\"round\" stroke-linejoin=\"round\"" % (paint,)
    return "<path transform=\"translate(%s %s) rotate(%s) scale(%s) translate(%s 0)\" d=\"%s\" %s/>" % (tip[0], tip[1], angle, unit, -front, d, look)


def _path_ends(d: str) -> tuple | None:
    # The first point and the one it heads toward, and the last point and the
    # one it comes from, for absolute M, L, H, V, C, S, Q and T commands.
    tokens = re.findall(r"[MLHVCSQTZmlhvcsqtz]|-?[\d.]+(?:e-?\d+)?", d)
    points: list[tuple[float, float]] = []
    command = ""
    numbers: list[float] = []
    for token in tokens + ["Z"]:
        if token.isalpha():
            if numbers or command in ("Z", "z"):
                points.extend(_segment(command, numbers, points))
            command, numbers = token, []
        else:
            numbers.append(float(token))
    points = [p for p in points if p is not None]
    if len(points) < 2:
        return None
    start = points[0]
    after = next((p for p in points[1:] if p != start), None)
    end = points[-1]
    before = next((p for p in reversed(points[:-1]) if p != end), None)
    if after is None or before is None:
        return None
    return (start, after, end, before)


def _segment(
    command: str,
    numbers: list[float],
    points: list[tuple[float, float]]
) -> list[tuple[float, float]]:
    last = points[-1] if points else (0.0, 0.0)
    if command == "H":
        return [(n, last[1]) for n in numbers]
    if command == "V":
        return [(last[0], n) for n in numbers]
    if command in ("M", "L", "C", "S", "Q", "T"):
        return [(numbers[i], numbers[i + 1]) for i in range(0, len(numbers) - 1, 2)]
    return []


def _line_height(
    value: str | None,
    size: float
) -> float | None:
    # CSS line-height as a multiple of the font size.
    if not value:
        return None
    value = value.strip()
    if value.endswith("px"):
        return float(value[:-2]) / size
    if value.endswith("%"):
        return float(value[:-1]) / 100.0
    return float(value) if re.fullmatch(r"[\d.]+", value) else None


def _line_spacing(texts: list[dict]) -> None:
    # Keynote spaces lines as a multiple of the face's own natural height, CSS
    # as a multiple of the font size; convert with each face's metrics.
    names = sorted(set(t["style"]["font"] for t in texts if t["lineHeight"] or any(t.get("lineHeights") or [])))
    if not names:
        return
    script = METRICS_SCRIPT % (json.dumps(names),)
    result = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, check=True)
    natural = json.loads(result.stdout)
    for text in texts:
        ratio = natural.get(text["style"]["font"])
        text["lineSpacing"] = round(text["lineHeight"] / ratio, 3) if ratio and text["lineHeight"] else None
        if ratio and any(text.get("lineHeights") or []):
            text["lineSpacings"] = [round(height / ratio, 3) if height else None for height in text["lineHeights"]]


def _stacks(deck: Deck) -> list[str]:
    found = [stack for stack in deck.fonts.values()]
    for slide in deck.slides:
        for item in slide.items:
            found.append(item.style.get("font-family", ""))
        for table in slide.tables:
            found.append(table.style.get("font-family", ""))
    return [stack for stack in found if stack]


def _named_weight(face: str) -> int | None:
    # "LibreFranklin-Thin_ExtraLight" is ExtraLight (a variable font's named
    # instance follows the underscore), "AvenirNext-DemiBold" is DemiBold, and
    # a face named only Italic is the regular weight.
    if "_" in face:
        tail = face.rsplit("_", 1)[1]
    else:
        tail = face.split("-", 1)[1] if "-" in face else ""
    tail = re.sub(r"-?Italic$", "", tail)
    if not tail:
        return 400 if face.endswith("Italic") else None
    return WEIGHT_NAMES.get(tail.lower())


def _weight(value: str | None) -> int:
    if not value:
        return 400
    value = value.strip().lower()
    if value == "bold":
        return 700
    if value == "normal":
        return 400
    number = int(float(value)) if re.fullmatch(r"\d+(\.\d+)?", value) else 400
    return min(APPKIT_WEIGHT, key=lambda w: abs(w - number))


def _without_math(text: str) -> str:
    # Each equation as the letters it shows, roughly: its source without
    # commands, braces and sub- and superscript marks.
    out = []
    last = 0
    for start, end, latex in math.find_equations(text):
        shown = re.sub(r"\\[a-zA-Z]+|[{}^_$\\ ]", "", latex)
        out.append(text[last:start] + "x" * max(1, len(shown)))
        last = end
    out.append(text[last:])
    return "".join(out)


def _paragraph_aligns(
    text: str,
    runs: list[Run],
    align: str
) -> list[str | None]:
    # A paragraph's own text-align where it differs from the box's.
    aligns = []
    start = 0
    for line in text.split("\n"):
        own = next((r.style["text-align"] for r in runs if r.start <= start < r.end and "text-align" in r.style), None)
        aligns.append(own if own and own != align else None)
        start += len(line) + 1
    return aligns


def _paragraph_line_heights(
    text: str,
    runs: list[Run],
    base: float
) -> list[float | None]:
    # A paragraph's own CSS line-height, as a multiple of its font size, where
    # the markup sets one on the paragraph itself.
    heights = []
    start = 0
    for line in text.split("\n"):
        own = next((r.style for r in runs if r.start <= start < r.end and "line-height" in r.style), None)
        size = _size(own.get("font-size"), base) or base if own else base
        heights.append(_line_height(own["line-height"], size) if own else None)
        start += len(line) + 1
    return heights


def _paragraph_sizes(
    text: str,
    runs: list[dict],
    base: float
) -> list[float]:
    # Each paragraph's largest font size, the one its height follows.
    sizes = []
    start = 0
    for line in text.split("\n"):
        end = start + len(line)
        inside = [r["style"]["size"] for r in runs if "size" in r["style"] and r["start"] < end and r["end"] > start]
        covered = sum(min(r["end"], end) - max(r["start"], start) for r in runs if "size" in r["style"] and r["start"] < end and r["end"] > start)
        sizes.append(max(inside + ([base] if covered < len(line) else [])) if line.strip() else 0.0)
        start = end + 1
    return sizes


def _unescaped(
    text: str,
    runs: list[dict]
) -> tuple[str, list[dict]]:
    # DeckWerk shows \\$ as a dollar sign. Unescape it only where the box
    # holds no maths, so the equation pass cannot pair two dollars.
    if "\\$" not in text or math.find_equations(text):
        return text, runs
    drop = [i for i in range(len(text) - 1) if text[i] == "\\" and text[i + 1] == "$"]
    def moved(index: int) -> int:
        return index - sum(1 for d in drop if d < index)
    shifted = [dict(run, start=moved(run["start"]), end=moved(run["end"])) for run in runs]
    return text.replace("\\$", "$"), shifted


def _shrink(
    text: dict,
    ratio: float
) -> None:
    # The builder shrank the box's text in Keynote; its runs follow.
    text["style"]["size"] = text["style"]["size"] * ratio
    text["shrunk"] = True
    for run in text["runs"]:
        if "size" in run["style"]:
            run["style"]["size"] = run["style"]["size"] * ratio


def _tracking(
    value: str | None,
    size: float
) -> float:
    # CSS letter-spacing as Keynote's tracking, a fraction of the font size.
    value = (value or "").strip()
    found = re.fullmatch(r"(-?[\d.]+)(em|px)?", value)
    if not found:
        return 0.0
    amount = float(found.group(1))
    if found.group(2) == "px":
        return amount / size if size else 0.0
    return amount if found.group(2) == "em" else 0.0


def _shadow(value: str | None) -> dict | None:
    # The first CSS text-shadow as Keynote's drop shadow: offset and angle
    # (counterclockwise from the right, y up), blur and colour.
    import math as maths
    found = re.match(r"\s*(-?[\d.]+)(?:px)?\s+(-?[\d.]+)(?:px)?\s+([\d.]+)(?:px)?\s+(rgba?\([^)]*\)|#[0-9a-fA-F]{3,6})", value or "")
    if not found:
        return None
    dx, dy, blur = float(found.group(1)), float(found.group(2)), float(found.group(3))
    alpha = re.search(r"rgba\([^)]*,\s*([\d.]+)\s*\)", found.group(4))
    return {
        "offset": maths.hypot(dx, dy),
        "angle": maths.degrees(maths.atan2(-dy, dx)) % 360.0,
        "radius": blur / 2.0,
        "opacity": float(alpha.group(1)) if alpha else 1.0,
        "color": _css_colour(found.group(4)) or "#000000",
    }


def _transformed(
    text: str,
    transform: str | None
) -> str:
    # Uppercasing keeps the length, so run offsets stay valid.
    if (transform or "").strip() != "uppercase":
        return text
    parts = re.split(r"(\$\$.+?\$\$|\$.+?\$)", text)
    upper = "".join(part if part.startswith("$") else part.upper() for part in parts)
    return upper if len(upper) == len(text) else text


def _size(
    value: str | None,
    base: float | None
) -> float | None:
    # A CSS font size in px or rem, or in em against the box's own size.
    found = re.match(r"\s*([\d.]+)em", value or "")
    if found:
        return float(found.group(1)) * base if base else None
    return _px(value)


def _px(value: str | None) -> float | None:
    found = re.match(r"\s*([\d.]+)(px|rem)", value or "")
    if not found:
        return None
    return float(found.group(1)) * (ROOT_FONT_SIZE if found.group(2) == "rem" else 1.0)


def _css_colour(value: str | None) -> str | None:
    from slides.readers.deckwerk import _colors_in
    found = _colors_in(value or "")
    return found[0] if found else None


def _adjusted(
    picture: "PIL.Image.Image",
    effect: dict
) -> "PIL.Image.Image":
    # DeckWerk's adjust effect, in its order: exposure in linear light and
    # temperature as per-channel gains, then the CSS brightness, contrast,
    # saturate and hue-rotate filters.
    import math as maths
    picture = picture.convert("RGBA")
    alpha = picture.getchannel("A")
    rgb = picture.convert("RGB")
    exposure = 2.0 ** float(effect.get("exposure") or 0.0)
    temperature = float(effect.get("temperature") or 0.0)
    warm = (1.0 + 0.2 * temperature, 1.0 + 0.04 * temperature, 1.0 - 0.2 * temperature)
    brightness = 1.0 + float(effect.get("brightness") or 0.0)
    contrast = 1.0 + float(effect.get("contrast") or 0.0)

    def curve(gain: float) -> list[int]:
        out = []
        for value in range(256):
            v = value / 255.0
            linear = v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
            linear = min(1.0, linear * exposure)
            v = linear * 12.92 if linear <= 0.0031308 else 1.055 * linear ** (1.0 / 2.4) - 0.055
            v = min(1.0, v * gain) * brightness
            v = (v - 0.5) * contrast + 0.5
            out.append(int(round(255 * min(1.0, max(0.0, v)))))
        return out

    rgb = rgb.point(curve(warm[0]) + curve(warm[1]) + curve(warm[2]))
    s = 1.0 + float(effect.get("saturation") or 0.0)
    saturate = [
        0.213 + 0.787 * s, 0.715 - 0.715 * s, 0.072 - 0.072 * s,
        0.213 - 0.213 * s, 0.715 + 0.285 * s, 0.072 - 0.072 * s,
        0.213 - 0.213 * s, 0.715 - 0.715 * s, 0.072 + 0.928 * s,
    ]
    a = maths.radians(float(effect.get("hue") or 0.0))
    c, n = maths.cos(a), maths.sin(a)
    hue = [
        0.213 + c * 0.787 - n * 0.213, 0.715 - c * 0.715 - n * 0.715, 0.072 - c * 0.072 + n * 0.928,
        0.213 - c * 0.213 + n * 0.143, 0.715 + c * 0.285 + n * 0.140, 0.072 - c * 0.072 - n * 0.283,
        0.213 - c * 0.213 - n * 0.787, 0.715 - c * 0.715 + n * 0.715, 0.072 + c * 0.928 + n * 0.072,
    ]
    for matrix in (saturate, hue):
        rgb = rgb.convert("RGB", tuple(matrix[0:3] + [0.0] + matrix[3:6] + [0.0] + matrix[6:9] + [0.0]))
    rgb.putalpha(alpha)
    return rgb


def _multiply(one: "PIL.Image.Image", other: "PIL.Image.Image") -> "PIL.Image.Image":
    import PIL.ImageChops
    return PIL.ImageChops.multiply(one, other)


def _raster(
    source: pathlib.Path,
    work: pathlib.Path,
    width: float
) -> "PIL.Image.Image | None":
    import io
    import PIL.Image
    if not layout._is_svg(source):
        return PIL.Image.open(source)
    if shutil.which(layout.RASTERISER) is None:
        drawn = _sips(source, work, width)
        return PIL.Image.open(drawn) if drawn else None
    command = [layout.RASTERISER, "--width", str(int(width)), str(source)]
    return PIL.Image.open(io.BytesIO(subprocess.run(command, capture_output=True, check=True).stdout))


def _inline_uses(markup: str) -> str:
    # macOS draws a path reached through <use> without the path's own
    # transform, so matplotlib's glyphs come out 64 times too large. Draw
    # each such path in place instead.
    paths = {found.group(1): found.group(2) for found in REUSABLE_PATH.finditer(markup)}

    def inline(found: "re.Match") -> str:
        attributes = paths.get(found.group(1))
        if attributes is None:
            return found.group(0)
        place = found.group(2)
        x = re.search(r'\sx="([-\d.e]+)"', place)
        y = re.search(r'\sy="([-\d.e]+)"', place)
        moved = "translate(%s %s) " % (x.group(1) if x else 0, y.group(1) if y else 0) if x or y else ""
        place = re.sub(r'\s[xy]="[-\d.e]+"', "", place)
        turn = re.search(r'\stransform="([^"]*)"', place)
        rest = re.sub(r'\stransform="[^"]*"', "", place)
        return '<g transform="%s%s"%s><path%s/></g>' % (moved, turn.group(1) if turn else "", rest, attributes)

    return USE.sub(inline, markup)


def _sips(
    source: pathlib.Path,
    work: pathlib.Path,
    width: float
) -> pathlib.Path | None:
    # macOS draws SVG itself, at the size the file states, so restate the
    # size before handing it over.
    if shutil.which("sips") is None:
        return None
    markup = source.read_text(encoding="utf-8", errors="replace")
    natural = _svg_size(markup)
    height = width * natural[1] / natural[0]
    opening = re.search(r"<svg\b[^>]*>", markup)
    tag = re.sub(r"\s(width|height)=[\"'][^\"']*[\"']", "", opening.group(0))
    if "viewBox" not in tag:
        tag = tag.replace("<svg", "<svg viewBox=\"0 0 %s %s\"" % natural, 1)
    tag = tag.replace("<svg", "<svg width=\"%d\" height=\"%d\"" % (round(width), round(height)), 1)
    staged = work / ("svg-%d.svg" % (len(list(work.glob("svg-*.svg"))),))
    staged.write_text(markup[:opening.start()] + tag + _inline_uses(markup[opening.end():]))
    drawn = staged.with_suffix(".png")
    subprocess.run(["sips", "-s", "format", "png", str(staged), "--out", str(drawn)], capture_output=True, check=True)
    return drawn


def _natural_size(path: pathlib.Path) -> tuple[float, float]:
    if layout._is_svg(path):
        return _svg_size(path.read_text(encoding="utf-8", errors="replace"))
    import PIL.Image
    with PIL.Image.open(path) as picture:
        return float(picture.size[0]), float(picture.size[1])


def _svg_size(markup: str) -> tuple[float, float]:
    box = re.search(r"viewBox=[\"']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)", markup)
    if box:
        return float(box.group(1)), float(box.group(2))
    width = re.search(r"\swidth=[\"']([\d.]+)", markup)
    height = re.search(r"\sheight=[\"']([\d.]+)", markup)
    return float(width.group(1)), float(height.group(1))


def _jxa_colour(value: str) -> list[int]:
    return [int(round(channel * 65535)) for channel in color.to_rgb(value)]


def _replace(
    target: pathlib.Path,
    replacement: pathlib.Path
) -> None:
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    shutil.move(str(replacement), str(target))
