import shutil
import pathlib
from slides.readers import read
from slides.keynote import build, finish, math
from slides.model import Shape

FIXTURE = pathlib.Path(__file__).parent / "fixtures" / "mini_deckwerk"


def a_spec(tmp_path: pathlib.Path) -> dict:
    return build.Spec(read(FIXTURE), tmp_path).build()


def test_text_takes_the_elements_own_look(tmp_path):
    spec = a_spec(tmp_path)
    title = spec["slides"][0]["texts"][0]
    assert title["text"] == "Opening"
    assert title["style"]["size"] > 0
    assert len(title["style"]["color"]) == 3
    assert title["align"] in ("left", "center", "right", "justify")


def test_every_made_object_carries_its_deckwerk_id(tmp_path):
    spec = a_spec(tmp_path)
    for slide in spec["slides"]:
        for made in slide["images"] + slide["texts"] + slide["tables"]:
            assert "id" in made


def test_a_table_with_math_becomes_text(tmp_path):
    deck = read(FIXTURE)
    deck.slides[1].tables[0].rows = [["Model", "Loss"], ["Linear", "$w^2$"]]
    spec = build.Spec(deck, tmp_path).build()
    assert spec["slides"][1]["tables"] == []
    assert "$w^2$" in [t["text"] for t in spec["slides"][1]["texts"]]


def test_a_rotated_arrow_fits_its_canvas():
    svg, box = build._shape_svg(Shape(kind="arrow", x=10.0, y=20.0, w=300.0, h=6.0, rot=127.0, stroke="#a5d75f", stroke_width=6.0, arrow_end=True))
    assert "<path transform" in svg and "rotate(127.0)" in svg
    x, y, w, h = box
    assert w == h and w > 300.0
    assert abs((x + w / 2.0) - 160.0) < 1e-6 and abs((y + h / 2.0) - 23.0) < 1e-6


def test_finish_paints_backgrounds_into_the_saved_deck(tmp_path):
    deck = tmp_path / "deck.key"
    shutil.copyfile(build.BLANK, deck)
    finish.finish(deck, [{"background": "#0d1e1c", "texts": [], "images": [], "tables": [], "builds": []}])
    assert read(deck).slides[0].background == "#0d1e1c"


def a_slide(tmp_path: pathlib.Path) -> tuple:
    # blank.key's one slide, holding a single stand-in picture as drawable 999.
    unpacked = tmp_path / "deck"
    math.unpack_deck(math.zipped(build.BLANK, tmp_path), unpacked)
    finisher = finish.Finisher(unpacked)
    data = math.load(next(iter(finisher._slide_files().values())))
    slide = next(a for a in finish.chunk(data) if finish.kind(a) == "KN.SlideArchive")
    slide["objects"][0]["drawablesZOrder"] = [{"identifier": "999"}]
    finish.chunk(data).append({"header": {"identifier": "999"}, "objects": [{"_pbtype": "TSD.ImageArchive"}]})
    entry = next(c for c in finisher.package["components"] if c["identifier"] == slide["header"]["identifier"])
    return finisher, data, slide, entry


STEP = {"target": "a", "effect": "appear", "trigger": "click", "delay": 0.0}


def test_each_build_chunk_names_its_builds_uuid(tmp_path):
    # Keynote finds a chunk's build by the build's object UUID; a mismatch
    # leaves the build playing but impossible to edit or delete.
    finisher, data, slide, entry = a_slide(tmp_path)
    finisher._builds(data, slide, entry, {"images": [{"id": "a"}], "texts": [], "tables": [], "builds": [STEP, STEP]})
    uuids = {e["identifier"]: e["uuid"] for e in entry["objectUuidMapEntries"]}
    chunks = [a for a in finish.chunk(data) if finish.kind(a) == "KN.BuildChunkArchive"]
    assert len(chunks) == 2
    for made in chunks:
        assert made["header"]["identifier"] not in uuids
        assert made["objects"][0]["buildId"] == uuids[made["objects"][0]["build"]["identifier"]]


def test_keynotes_own_movie_build_stays_and_autoplays(tmp_path):
    # Keynote gives each movie it makes a Start Movie build on click.
    finisher, data, slide, entry = a_slide(tmp_path)
    own, (own_chunk,) = finisher._build_pair("999", STEP, "click", False, False)
    finish.chunk(data).extend([own, own_chunk])
    slide["objects"][0]["builds"] = [{"identifier": own["header"]["identifier"]}]
    slide["objects"][0]["buildChunks"] = [{"identifier": own_chunk["header"]["identifier"]}]
    clicks = finisher._builds(data, slide, entry, {"images": [{"id": "a", "autoplay": True}], "texts": [], "tables": [], "builds": [STEP]})
    listed = [b["identifier"] for b in slide["objects"][0]["builds"]]
    assert listed[0] == own["header"]["identifier"] and len(listed) == 2
    assert own_chunk["objects"][0]["automatic"] is True
    assert clicks == 1


def test_deckwerk_delays_become_keynote_gaps():
    steps = [
        {"trigger": "click", "target": "a", "delay": 0.0},
        {"trigger": "withPrev", "target": "b", "delay": 0.0},
        {"trigger": "withPrev", "target": "c", "delay": 0.12},
        {"trigger": "withPrev", "target": "d", "delay": 0.12},
        {"trigger": "withPrev", "target": "e", "delay": 0.24},
        {"trigger": "afterPrev", "target": "f", "delay": 0.1},
        {"trigger": "click", "target": "g", "delay": 0.0},
    ]
    timed = finish._keynote_timing([dict(s, duration=0.4) for s in steps])
    assert [s["trigger"] for s in timed] == ["click", "withPrev", "withPrev", "withPrev", "withPrev", "withPrev", "click"]
    assert [round(s["delay"], 6) for s in timed] == [0.0, 0.0, 0.12, 0.0, 0.12, round(0.24 + 0.4 + 0.1 - 0.24, 6), 0.0]


def test_deckwerk_animations_become_keynote_effects(tmp_path):
    finisher, data, slide, entry = a_slide(tmp_path)
    def look(step: dict, drawn: bool) -> tuple:
        build, (chunk,) = finisher._build_pair("5", dict(STEP, **step), "click", True, drawn)
        attributes = build["objects"][0]["attributes"]["animationAttributes"]
        return attributes["effect"], attributes["duration"], chunk["objects"][0]["duration"]
    assert look({"animation": "draw", "duration": 0.9}, True) == ("com.apple.iWork.Keynote.LineDraw", 0.9, 0.9)
    assert look({"animation": "draw"}, False) == ("apple:wipe", 0.6, 0.6)
    assert look({"animation": "dissolve", "duration": 0.45}, False)[0] == "apple:dissolve"
    assert look({"animation": None}, False) == ("none", 0.0, 0.0)


def test_css_colours_are_read_with_their_alpha():
    from slides import color
    assert color.to_rgba("rgb(255, 0, 51)") == (1.0, 0.0, 0.2, 1.0)
    assert color.to_rgba("rgba(0, 0, 0, 0.5)")[3] == 0.5
    assert color.to_rgba("#fff") == (1.0, 1.0, 1.0, 1.0)
    assert color.to_rgb("#336699") == (0.2, 0.4, 0.6)
