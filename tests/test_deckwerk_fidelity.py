import json
import pathlib
from slides.readers import deckwerk
from slides.readers.deckwerk import read, rich_text
from slides.model import Shape
from slides.keynote import build, finish, math

THEME = """
.slide { font-family: "Libre Franklin", sans-serif; }
.t { font-size: 60px; font-weight: 200; letter-spacing: -0.015em; color: #a5d75f; }
.acc { color: #a5d75f; }
.slide { font-family: "Avenir Next", sans-serif; font-size: 42px; }
.slide .text-content { font-family: "Libre Franklin", sans-serif; }
.slide :is(.eq, .t) .text-content { white-space: nowrap; }
.player-root .bp .text-content > :not(.x) { color: red; }
"""


def a_deck(
    tmp_path: pathlib.Path,
    elements: list[dict],
    **slide: object
) -> pathlib.Path:
    deck = {"title": "T", "canvas": {"w": 1920, "h": 1080}, "slides": [dict({"id": "s1", "elements": elements, "timeline": []}, **slide)]}
    (tmp_path / "deck.json").write_text(json.dumps(deck))
    (tmp_path / "theme.css").write_text(THEME)
    return tmp_path


def a_text(
    html: str,
    **fields: object
) -> dict:
    return dict({"id": "a", "type": "text", "x": 100, "y": 200, "w": 800, "h": 100, "html": html, "class": [], "style": {}}, **fields)


# Reader

def test_a_rule_on_the_inner_text_node_beats_a_later_slide_rule(tmp_path):
    deck = read(a_deck(tmp_path, [a_text("Hi", **{"class": ["t"]})]))
    style = deck.slides[0].items[0].style
    assert style["font-family"].startswith('"Libre Franklin"')
    assert style["font-size"] == "60px"
    assert style["letter-spacing"] == "-0.015em"


def test_a_class_on_an_inner_span_becomes_a_run(tmp_path):
    deck = read(a_deck(tmp_path, [a_text("<p>One</p><p><span class=\"acc\">Two</span></p>")]))
    item = deck.slides[0].items[0]
    assert [(r.start, r.end, r.style.get("color")) for r in item.runs] == [(4, 7, "#a5d75f")]


def test_spaces_inside_math_delimiters_go_the_way_deckwerk_pairs_them():
    assert rich_text("$\\hat{y} = 1 $&nbsp;$= 2x $")[0] == "$\\hat{y} = 1$\xa0$= 2x$"
    assert rich_text("a $$ x $$ b")[0] == "a $$x$$ b"
    assert rich_text("costs \\$5 and $ z$")[0] == "costs \\$5 and $z$"


def test_slide_numbers_are_written_in_and_kept_out_of_the_body(tmp_path):
    deck = read(a_deck(tmp_path, [a_text("Body"), a_text("<span data-slide-number>#</span>", id="n")]))
    slide = deck.slides[0]
    assert [i.text for i in slide.items] == ["Body"]
    assert [i.text for i in slide.numbers] == ["1"]


def test_an_empty_slide_number_marker_is_filled_and_hidden_ones_dropped(tmp_path):
    marker = a_text("<span data-slide-number=\"\"></span>", id="n")
    assert [i.text for i in read(a_deck(tmp_path, [marker])).slides[0].numbers] == ["1"]
    assert read(a_deck(tmp_path, [marker], hideSlideNumber=True)).slides[0].numbers == []


def test_box_fields_the_keynote_builder_needs_are_read(tmp_path):
    element = a_text("Hi", rot=12, opacity=0.5, z=7, autoFit=True, noWrap=True, columns={"count": 2, "gap": 40}, style={"padding": "10px 20px"})
    deck = read(a_deck(tmp_path, [element], skipped=True))
    item = deck.slides[0].items[0]
    assert (item.rot, item.opacity, item.z, item.fit, item.nowrap) == (12.0, 0.5, 7.0, True, True)
    assert item.columns == (2, 40.0)
    assert item.padding == (10.0, 20.0, 10.0, 20.0)
    assert deck.slides[0].skipped


def test_a_text_box_with_a_background_draws_a_card_under_it(tmp_path):
    element = a_text("Hi", z=4, style={"background-color": "#112233", "border-radius": "12px"})
    shapes = read(a_deck(tmp_path, [element])).slides[0].shapes
    assert len(shapes) == 1
    assert (shapes[0].fill, shapes[0].radius) == ("#112233", 12.0)
    assert shapes[0].z < 4


def test_a_text_element_holding_a_table_becomes_a_table(tmp_path):
    html = "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
    slide = read(a_deck(tmp_path, [a_text(html, table={"columnWidths": [300, 500]})])).slides[0]
    assert slide.items == []
    assert slide.tables[0].rows == [["A", "B"], ["1", "2"]]
    assert slide.tables[0].widths == [300.0, 500.0]


def test_a_paragraph_build_keeps_its_unit(tmp_path):
    step = {"trigger": {"on": "click"}, "action": {"type": "appear", "target": "a", "by": "paragraph"}}
    deck = read(a_deck(tmp_path, [a_text("<p>One</p><p>Two</p>")], timeline=[step]))
    assert deck.slides[0].builds[0].by == "paragraph"


# Keynote spec

def test_faces_are_chosen_by_the_weight_in_their_names():
    assert build._named_weight("LibreFranklin-Thin_ExtraLight") == 200
    assert build._named_weight("LibreFranklin-Thin") == 100
    assert build._named_weight("LibreFranklin-ThinItalic_Italic") == 400
    assert build._named_weight("AvenirNext-UltraLightItalic") == 200
    assert build._named_weight("Charter-Italic") == 400


def test_css_letter_spacing_shadow_and_uppercase_convert():
    assert build._tracking("-0.015em", 60) == -0.015
    assert build._tracking("6px", 60) == 0.1
    shadow = build._shadow("0 6px 28px rgba(0,0,0,0.85), 0 2px 6px rgba(0,0,0,0.75)")
    assert (round(shadow["angle"]), shadow["offset"], shadow["opacity"]) == (270, 6.0, 0.85)
    assert build._transformed("a $\\hat{y}$ b", "uppercase") == "A $\\hat{y}$ B"


def test_a_no_wrap_box_gets_room_on_the_side_it_grows_to(tmp_path):
    deck = read(a_deck(tmp_path, [a_text("Hi", noWrap=True, align="center")]))
    text = build.Spec(deck, tmp_path).build()["slides"][0]["texts"][0]
    assert text["w"] > 800 and abs((text["x"] + text["w"] / 2) - 500) < 1e-6


# Finish pass

def a_finisher(tmp_path: pathlib.Path) -> finish.Finisher:
    unpacked = tmp_path / "deck"
    math.unpack_deck(math.zipped(build.BLANK, tmp_path), unpacked)
    return finish.Finisher(unpacked)


def a_storage(text: str) -> dict:
    return {"header": {"identifier": "1", "messageInfos": [{}]}, "objects": [{"text": [text]}]}


def test_no_run_entry_sits_at_the_end_of_the_text(tmp_path):
    finisher = a_finisher(tmp_path)
    storage = a_storage("Goal: go")
    finisher._runs(storage, [{"start": 0, "end": 5, "style": {"bold": True}}, {"start": 5, "end": 8, "style": {"font": "X"}}])
    entries = storage["objects"][0]["tableCharStyle"]["entries"]
    assert max(e["characterIndex"] for e in entries) < len("Goal: go")


def test_a_run_style_counts_its_overrides_and_fills_its_colour(tmp_path):
    finisher = a_finisher(tmp_path)
    storage = a_storage("Hello there")
    made = finisher._runs(storage, [{"start": 0, "end": 5, "style": {"color": "#ff0000", "bold": True}}])
    style = next(a for a in finish.chunk(finisher.stylesheet) if a["header"]["identifier"] == made[0])["objects"][0]
    assert style["charProperties"]["tsdFill"]["color"]["r"] == 1.0
    assert style["overrideCount"] == 2


def test_a_text_box_is_anchored_where_deckwerk_aligns_its_text(tmp_path):
    finisher = a_finisher(tmp_path)
    parent = next(a for a in finish.chunk(finisher.stylesheet) if finish.kind(a) == "TSWP.ShapeStyleArchive")["header"]["identifier"]
    box = {"header": {"identifier": "9", "messageInfos": [{}]}, "objects": [{"super": {"style": {"identifier": parent}, "super": {"geometry": {"position": {"x": 0.0, "y": 0.0}, "size": {"width": 10.0, "height": 0.0}, "flags": 1}}}}]}
    finisher._frame(box, {"y": 200.0, "h": 100.0, "valign": "middle"})
    geometry = box["objects"][0]["super"]["super"]["geometry"]
    assert geometry["position"]["y"] == 250.0 and geometry["flags"] == 1
    child = box["objects"][0]["super"]["style"]["identifier"]
    props = next(a for a in finish.chunk(finisher.stylesheet) if a["header"]["identifier"] == child)["objects"][0]["shapeProperties"]
    assert props["verticalAlignment"] == "kFrameAlignMiddle"
    assert props["shrinkToFit"] is False
    assert props["padding"]["top"] == 0.0


def test_drawables_restack_in_deckwerk_order():
    body = {"drawablesZOrder": [{"identifier": "i"}, {"identifier": "t"}]}
    finish._stack(body, {"images": [{"z": 5}], "texts": [{"z": 1}], "tables": []})
    assert [d["identifier"] for d in body["drawablesZOrder"]] == ["t", "i"]


def test_a_paragraph_build_makes_one_chunk_per_paragraph_and_disappear_builds_out(tmp_path):
    finisher = a_finisher(tmp_path)
    step = {"target": "a", "effect": "appear", "trigger": "click", "delay": 0.0, "by": "paragraph"}
    build_archive, chunks = finisher._build_pair("5", step, "click", True, False, 3)
    assert build_archive["objects"][0]["delivery"] == "By Paragraph"
    assert [c["objects"][0]["buildChunkIdentifier"]["buildChunkId"] for c in chunks] == [1, 2, 3]
    assert not any(c["objects"][0]["automatic"] for c in chunks)
    gone, _ = finisher._build_pair("5", dict(step, effect="disappear", by=None), "click", True, False)
    assert gone["objects"][0]["attributes"]["animationAttributes"]["animationType"] == "Out"


def test_an_empty_paragraph_stays_a_blank_line_and_block_margins_space_paragraphs(tmp_path):
    assert rich_text("<p>A</p><p><br></p><p>B</p>")[0] == "A\n\nB"
    assert rich_text("<p>A<br></p><p>B</p>")[0] == "A\nB"
    deck = read(a_deck(tmp_path, [a_text("<div style=\"margin-bottom:28px\">A</div><div style=\"margin-bottom:28px\">B</div>")]))
    assert deck.slides[0].items[0].style["paragraph-spacing"] == "28.0px"


def test_html_table_markup_in_a_text_box_becomes_a_table(tmp_path):
    html = "<table><tr><th>Word</th><th>p</th></tr><tr><td>doctor</td><td>$\\tfrac12$</td></tr></table>"
    slide = read(a_deck(tmp_path, [a_text(html)])).slides[0]
    assert slide.tables[0].rows == [["Word", "p"], ["doctor", "$\\tfrac12$"]]


def test_an_image_adjustment_is_drawn_into_the_picture():
    import PIL.Image
    picture = PIL.Image.new("RGBA", (2, 2), (200, 100, 50, 255))
    darker = build._adjusted(picture, {"brightness": -0.5})
    assert darker.getpixel((0, 0))[0] < 120
    grey = build._adjusted(picture, {"saturation": -1})
    r, g, b, a = grey.getpixel((0, 0))
    assert max(r, g, b) - min(r, g, b) <= 2 and a == 255


def test_a_path_arrow_gets_its_head_along_its_last_segment():
    from slides.model import Shape
    shape = Shape(kind="path", x=0.0, y=0.0, w=100.0, h=50.0, path="M 0 50 C 20 0 80 0 100 0", path_size=(100.0, 50.0), stroke="#fff", stroke_width=4.0, arrow_end=True, arrow_end_style="open")
    svg, _ = build._shape_svg(shape)
    assert "M-4.5,-3 L0.5,0 L-4.5,3" in svg
    assert "translate(50.0 -25.0) rotate(0.0)" in svg
    assert build._path_ends("M 0 0 L 10 0 L 10 10") == ((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (10.0, 0.0))


def test_em_margins_between_paragraphs_become_spacing_in_px(tmp_path):
    element = a_text("<p>A</p><p style=\"margin-top: 1em\">B</p>", style={"font-size": "40px"})
    deck = read(a_deck(tmp_path, [element]))
    assert deck.slides[0].items[0].style["paragraph-spacing"] == "40.0px"


def test_escaped_dollars_show_as_dollars_when_a_box_holds_no_math():
    text, runs = build._unescaped("A \\$4 B \\$6", [{"start": 6, "end": 10, "style": {}}])
    assert text == "A $4 B $6" and (runs[0]["start"], runs[0]["end"]) == (5, 8)
    assert build._unescaped("\\$5 and $x$", [])[0] == "\\$5 and $x$"


def test_a_table_with_a_lone_dollar_stays_a_table(tmp_path):
    html = "<table><tr><th style=\"background-color: #275f54\">Bill ($)</th></tr><tr><td>4</td></tr></table>"
    spec = build.Spec(read(a_deck(tmp_path, [a_text(html)])), tmp_path).build()["slides"][0]
    assert len(spec["tables"]) == 1
    assert spec["tables"][0]["cells"][0][0]["fill"] == build._jxa_colour("#275f54")


def test_columns_keep_a_fixed_box_and_a_gap_as_a_share_of_the_width(tmp_path):
    finisher = a_finisher(tmp_path)
    parent = next(a for a in finish.chunk(finisher.stylesheet) if finish.kind(a) == "TSWP.ShapeStyleArchive")["header"]["identifier"]
    box = {"header": {"identifier": "9", "messageInfos": [{}]}, "objects": [{"super": {"style": {"identifier": parent}, "super": {"geometry": {"position": {"x": 0.0, "y": 0.0}, "size": {"width": 10.0, "height": 0.0}, "flags": 1}}}}]}
    finisher._frame(box, {"y": 200.0, "h": 600.0, "w": 1000.0, "valign": "top", "columns": [2, 100.0]})
    geometry = box["objects"][0]["super"]["super"]["geometry"]
    assert (geometry["size"]["height"], geometry["flags"]) == (600.0, finish.FIXED_SIZE)
    child = box["objects"][0]["super"]["style"]["identifier"]
    props = next(a for a in finish.chunk(finisher.stylesheet) if a["header"]["identifier"] == child)["objects"][0]["shapeProperties"]
    assert props["columns"]["equalColumns"] == {"count": 2, "gap": 0.1}


def test_a_paragraph_with_its_own_line_height_gets_its_own_style(tmp_path):
    from slides.model import Run
    heights = build._paragraph_line_heights("A\nB", [Run(start=2, end=3, style={"line-height": "1.05", "font-size": "2em"})], 30.0)
    assert heights == [None, 1.05]
    finisher = a_finisher(tmp_path)
    parent = next(a for a in finish.chunk(finisher.stylesheet) if finish.kind(a) == "TSWP.ParagraphStyleArchive")["header"]["identifier"]
    storage = {"header": {"identifier": "1", "messageInfos": [{}]}, "objects": [{"text": ["A\nB"], "tableParaStyle": {"entries": [{"characterIndex": 0, "object": {"identifier": parent}}]}}]}
    made = finisher._paragraph_lines(storage, {"alignment": "TATvalue0"}, {}, [None, 0.9], [None, "center"])
    entries = storage["objects"][0]["tableParaStyle"]["entries"]
    assert [e["characterIndex"] for e in entries] == [0, 2] and len(set(made)) == 2


def test_glyphs_reached_through_use_are_drawn_in_place():
    markup = '<defs><path id="g1" d="M 0 0 L 64 0" transform="scale(0.015625)"/></defs><use xlink:href="#g1" transform="translate(5 0)"/>'
    out = build._inline_uses(markup)
    assert '<g transform="translate(5 0)"><path d="M 0 0 L 64 0" transform="scale(0.015625)"/></g>' in out


def test_the_equation_pass_finds_a_slide_whose_file_is_not_named_by_its_id(tmp_path):
    archive = {"header": {"identifier": "5"}, "objects": [{"_pbtype": "KN.SlideArchive"}]}
    math.dump({"chunks": [{"archives": [archive]}]}, tmp_path / "Slide.iwa.yaml")
    assert math.slide_files(tmp_path) == {"5": tmp_path / "Slide.iwa.yaml"}


def test_a_border_on_one_side_draws_a_line_there(tmp_path):
    element = a_text("Hi", style={"border-top": "2px solid #2c403b"})
    shapes = read(a_deck(tmp_path, [element])).slides[0].shapes
    assert [(s.kind, s.x, s.y, s.w, s.stroke) for s in shapes] == [("line", 100.0, 199.0, 800.0, "#2c403b")]


def test_a_bent_line_becomes_a_curved_path():
    line = Shape(kind="line", x=100.0, y=99.0, w=200.0, h=2.0, stroke="#000", stroke_width=2.0, arrow_end=True, id="a")
    curve = deckwerk._curved(line, {"x": 200, "y": 40})
    assert curve.kind == "path" and curve.id == "a" and curve.arrow_end and curve.rot == 0.0
    assert (curve.x, curve.y, curve.w, curve.h) == (92.0, 32.0, 216.0, 76.0)
    assert curve.path == "M8.00 68.00 Q108.00 8.00 208.00 68.00"
