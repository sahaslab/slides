import copy
import random
import shutil
import pathlib
import tempfile
from slides import color
from slides.keynote import math

# CSS text-align to TSWP's paragraph alignment values.
ALIGNMENT = {"left": "TATvalue0", "right": "TATvalue1", "center": "TATvalue2", "justify": "TATvalue3"}
NULL_CHARACTER_STYLE = "character-style-null"
# DeckWerk's build animations as Keynote's effects, and DeckWerk's default
# length of each. No animation appears at once; others become a dissolve.
EFFECTS = {"dissolve": "apple:dissolve", "draw": "com.apple.iWork.Keynote.LineDraw", "wipe": "apple:wipe", None: "none"}
DURATIONS = {"dissolve": 1.0, "draw": 0.6, "wipe": 1.0, None: 0.0}
BUILD_TYPE = 8
# CSS vertical-align to the frame alignment of a text box's shape style.
VERTICAL = {"top": "kFrameAlignTop", "middle": "kFrameAlignMiddle", "bottom": "kFrameAlignBottom"}
# Where in DeckWerk's box a growing Keynote text box is anchored: Keynote
# keeps such a box's stored y at its top, middle or bottom, by alignment.
ANCHOR = {"top": 0.0, "middle": 0.5, "bottom": 1.0}
# Geometry flags with the height valid as well as the width: the box keeps
# the height it is given.
FIXED_SIZE = 3
CHUNK_TYPE = 153


def finish(
    deck: pathlib.Path,
    slides: list[dict]
) -> None:
    # What Keynote's scripting cannot set, written into the saved .key:
    # each slide's background, and each text box's alignment and inline runs.
    # slides[n] is {"background", "texts": [{"text", "align", "runs"}]}, texts in
    # the order the boxes were made. Rewrites the deck in place.
    with tempfile.TemporaryDirectory(prefix="slides-finish-") as staging:
        work = pathlib.Path(staging)
        unpacked = work / "deck"
        math.unpack_deck(math.zipped(deck, work), unpacked)
        Finisher(unpacked).run(slides)
        if deck.is_dir():
            shutil.rmtree(deck)
        else:
            deck.unlink()
        math.repack_deck(unpacked, deck)


class Finisher:
    def __init__(self, work: pathlib.Path) -> None:
        self.index = work / "Index"
        self.document = math.load(self.index / "Document.iwa.yaml")
        self.metadata = math.load(self.index / "Metadata.iwa.yaml")
        self.stylesheet = math.load(self.index / "DocumentStylesheet.iwa.yaml")
        self.package = self.metadata["chunks"][0]["archives"][0]["objects"][0]
        self.next_id = math.first_free_id(self.index, self.package)
        self.stylesheet_id = component(self.package, "DocumentStylesheet")["identifier"]
        self.cache: dict[tuple, str] = {}

    def run(self, slides: list[dict]) -> None:
        archives = {a["header"]["identifier"]: a for a in chunk(self.document)}
        show = next(a for a in chunk(self.document) if kind(a) == "KN.ShowArchive")
        nodes = [ref["identifier"] for ref in show["objects"][0]["slideTree"]["slides"]]
        files = self._slide_files()
        for node, want in zip(nodes, slides):
            slide_id = archives[node]["objects"][0]["slide"]["identifier"]
            clicks = self._slide(slide_id, files[slide_id], want)
            if clicks is not None:
                flags = archives[node]["objects"][0]
                flags.update({"hasBuilds": True, "hasExplicitBuilds": True, "buildEventCount": clicks})
        self.package["lastObjectIdentifier"] = str(self.next_id - 1)
        math.dump(self.document, self.index / "Document.iwa.yaml")
        math.dump(self.metadata, self.index / "Metadata.iwa.yaml")
        math.dump(self.stylesheet, self.index / "DocumentStylesheet.iwa.yaml")

    def _slide_files(self) -> dict[str, pathlib.Path]:
        # Keynote names slide files by component, not always by slide id.
        files = {}
        for path in self.index.glob("Slide*.iwa.yaml"):
            for archive in chunk(math.load(path)):
                if kind(archive) == "KN.SlideArchive":
                    files[archive["header"]["identifier"]] = path
        return files

    def _slide(
        self,
        slide_id: str,
        path: pathlib.Path,
        want: dict
    ) -> int | None:
        entry = next(c for c in self.package["components"] if c["identifier"] == slide_id)
        data = math.load(path)
        by_id = {a["header"]["identifier"]: a for a in chunk(data)}
        archive = next(a for a in chunk(data) if kind(a) == "KN.SlideArchive")
        body = archive["objects"][0]
        parent = body["style"]["identifier"]
        fill = {"slideProperties": {"fill": {"color": _colour(want["background"])}}}
        style = self._child(parent, fill, ("slide", parent, want["background"]))
        body["style"] = {"identifier": style}
        _swap(archive, parent, style)
        used = [style]
        boxes = [
            by_id[ref["identifier"]]
            for ref in body.get("drawablesZOrder", [])
            if ref["identifier"] in by_id and by_id[ref["identifier"]]["objects"][0].get("isTextBox")
        ]
        for box, text in zip(boxes, want["texts"]):
            storage = by_id[box["objects"][0]["ownedStorage"]["identifier"]]
            lines = text.get("lineSpacings") or [None] * len(text.get("aligns") or [])
            aligns = text.get("aligns") or [None] * len(lines)
            if any(lines) or any(aligns):
                used += self._paragraph_lines(storage, _paragraph_properties(text), _character_defaults(text), lines, aligns)
            else:
                used += self._paragraphs(storage, _paragraph_properties(text), _character_defaults(text))
            used += self._runs(storage, text["runs"])
            used += self._frame(box, text)
        external = entry.setdefault("externalReferences", [])
        known = set(e.get("objectIdentifier") for e in external)
        external.extend({"componentIdentifier": self.stylesheet_id, "objectIdentifier": i} for i in dict.fromkeys(used) if i not in known)
        clicks = self._builds(data, archive, entry, want)
        _stack(body, want)
        math.dump(data, path)
        return clicks

    def _builds(
        self,
        data: dict,
        archive: dict,
        entry: dict,
        want: dict
    ) -> int | None:
        # Drawables stack in the order the builder made them: images, then
        # text boxes, then tables. That order names each one's DeckWerk id.
        body = archive["objects"][0]
        body.setdefault("builds", [])
        body.setdefault("buildChunks", [])
        if not want.get("builds") and not body["buildChunks"]:
            return None
        made = want["images"] + want["texts"] + want["tables"]
        drawables = [ref["identifier"] for ref in body.get("drawablesZOrder", [])]
        if len(made) != len(drawables):
            raise ValueError("slide has %d drawables but %d were made" % (len(drawables), len(made)))
        by_id = {a["header"]["identifier"]: a for a in data["chunks"][0]["archives"]}
        # Keynote gives each movie it makes a Start Movie build on click; one
        # DeckWerk autoplays starts with the slide instead.
        source = dict(zip(drawables, made))
        for ref in body["buildChunks"]:
            own = by_id[ref["identifier"]]["objects"][0]
            if source[by_id[own["build"]["identifier"]]["objects"][0]["drawable"]["identifier"]].get("autoplay"):
                own["automatic"] = True
        info = archive["header"]["messageInfos"][0].setdefault("objectReferences", [])
        uuids = entry.setdefault("objectUuidMapEntries", [])
        # Keynote makes a movie's own start build; only appearing and
        # disappearing become builds here.
        steps = [step for step in want["builds"] if step["effect"] in ("appear", "disappear")]
        for step in _keynote_timing(steps):
            targets = [d for d in drawables if source[d].get("id") == step["target"]]
            for index, drawable in enumerate(targets):
                trigger = step["trigger"] if index == 0 else "withPrev"
                # A table's archive lives outside the slide's file.
                text = drawable in by_id and kind(by_id[drawable]) == "TSWP.ShapeInfoArchive"
                # Keynote draws only a stroke; DeckWerk wipes in text and
                # pictures it is asked to draw.
                drawn = text and "text" not in source[drawable]
                # DeckWerk reveals a paragraph build one paragraph per click,
                # or as a cascade when the step follows another.
                parts = _paragraph_count(source[drawable].get("text", "")) if text and step.get("by") == "paragraph" else 1
                build, chunks = self._build_pair(drawable, step, trigger, text, drawn, parts)
                data["chunks"][0]["archives"].extend([build] + chunks)
                body["builds"].append({"identifier": build["header"]["identifier"]})
                info.append(build["header"]["identifier"])
                for chunk in chunks:
                    body["buildChunks"].append({"identifier": chunk["header"]["identifier"]})
                    info.append(chunk["header"]["identifier"])
                    by_id[chunk["header"]["identifier"]] = chunk
                # A chunk finds its build by the build's UUID; chunks have none.
                uuids.append({"identifier": build["header"]["identifier"], "uuid": chunks[0]["objects"][0]["buildId"]})
        return sum(not by_id[ref["identifier"]]["objects"][0]["automatic"] for ref in body["buildChunks"])

    def _build_pair(
        self,
        drawable: str,
        step: dict,
        trigger: str,
        text: bool,
        drawn: bool,
        parts: int = 1
    ) -> tuple[dict, list[dict]]:
        animation = step.get("animation")
        if animation == "draw" and not drawn:
            animation = "wipe"
        duration = _duration(step)
        build_id = str(self.next_id)
        self.next_id += 1
        identity = _uuid()
        build = {
            "header": {"_pbtype": "TSP.ArchiveInfo", "identifier": build_id, "messageInfos": [{"type": BUILD_TYPE, "version": [1, 0, 5]}]},
            "objects": [{
                "_pbtype": "KN.BuildArchive",
                "drawable": {"identifier": drawable},
                "delivery": "By Paragraph" if parts > 1 else "All at Once",
                "duration": 0.0,
                "chunkIdSeed": parts,
                "attributes": {
                    "eventTrigger": 1,
                    "ChartRotation3D": 60.0,
                    "animationAttributes": {
                        "animationType": "Out" if step["effect"] == "disappear" else "In",
                        "effect": EFFECTS.get(animation, EFFECTS["dissolve"]),
                        "duration": duration,
                        "delay": 0.0,
                        "randomNumberSeed": random.getrandbits(31),
                        "writingDirectionIsRtl": False,
                    },
                },
            }],
        }
        chunks = []
        for part in range(parts):
            # Later paragraphs come on their own click, or follow the one
            # before when the step itself follows.
            when = trigger if part == 0 else ("click" if trigger == "click" else "afterPrev")
            chunk_id = str(self.next_id)
            self.next_id += 1
            chunks.append({
                "header": {"_pbtype": "TSP.ArchiveInfo", "identifier": chunk_id, "messageInfos": [{"type": CHUNK_TYPE, "version": [1, 0, 5]}]},
                "objects": [{
                    "_pbtype": "KN.BuildChunkArchive",
                    "build": {"identifier": build_id},
                    "automatic": when != "click",
                    # On click and after the previous build both follow it;
                    # starting with the previous one does not.
                    "referent": when != "withPrev",
                    "delay": float(step.get("delay") or 0.0) if part == 0 else 0.0,
                    "duration": duration,
                    "buildChunkIdentifier": {"buildChunkId": part + 1, "buildId": identity},
                    "buildId": identity,
                }],
            })
        if text:
            build["objects"][0]["attributes"].update({"customDeliveryOption": "kDeliveryOptionForward", "customTextDelivery": "kTextDeliveryByObject"})
        return build, chunks

    def _paragraphs(
        self,
        storage: dict,
        props: dict,
        characters: dict
    ) -> list[str]:
        made = []
        signature = tuple(sorted((k, str(v)) for k, v in list(props.items()) + list(characters.items())))
        changes = {"paraProperties": props, "charProperties": characters} if characters else {"paraProperties": props}
        for entry in storage["objects"][0]["tableParaStyle"]["entries"]:
            parent = entry.get("object", {}).get("identifier")
            if parent is None:
                continue
            child = self._child(parent, changes, ("paragraph", parent, signature))
            entry["object"] = {"identifier": child}
            _swap(storage, parent, child)
            made.append(child)
        return made

    def _paragraph_lines(
        self,
        storage: dict,
        props: dict,
        characters: dict,
        spacings: list[float | None],
        aligns: list[str | None]
    ) -> list[str]:
        # Paragraphs that set their own line height or alignment get a style
        # of their own.
        body = storage["objects"][0]
        parent = body["tableParaStyle"]["entries"][0]["object"]["identifier"]
        text = "".join(body.get("text") or [])
        made = []
        rebuilt = []
        start = 0
        for line, spacing, align in zip(text.split("\n"), spacings, aligns):
            own = dict(props, lineSpacing={"amount": float(spacing)}) if spacing else dict(props)
            if align in ALIGNMENT:
                own["alignment"] = ALIGNMENT[align]
            signature = tuple(sorted((k, str(v)) for k, v in list(own.items()) + list(characters.items())))
            changes = {"paraProperties": own, "charProperties": characters} if characters else {"paraProperties": own}
            child = self._child(parent, changes, ("paragraph", parent, signature))
            rebuilt.append({"characterIndex": math.utf16_len(text[:start]), "object": {"identifier": child}})
            made.append(child)
            start += len(line) + 1
        body["tableParaStyle"]["entries"] = rebuilt
        for child in dict.fromkeys(made):
            _swap(storage, parent, child)
        return made

    def _frame(
        self,
        box: dict,
        text: dict
    ) -> list[str]:
        # Keynote grows a text box to fit its text, about the edge or middle
        # its alignment names. Anchor it where DeckWerk anchors the text in
        # its box, so text Keynote sets taller or shorter, equations
        # included, stays where DeckWerk draws it and is never clipped.
        shape = box["objects"][0]["super"]
        geometry = shape["super"]["geometry"]
        valign = text.get("valign") if text.get("valign") in ANCHOR else "top"
        if text.get("columns"):
            # Columns flow only inside a box of fixed height.
            geometry["size"]["height"] = float(text["h"])
            geometry["flags"] = FIXED_SIZE
            if not geometry.get("angle"):
                geometry["position"]["y"] = float(text["y"])
        elif not geometry.get("angle"):
            geometry["position"]["y"] = float(text["y"]) + ANCHOR[valign] * float(text["h"])
        top, right, bottom, left = text.get("padding") or [0.0, 0.0, 0.0, 0.0]
        props = {
            "verticalAlignment": VERTICAL[valign],
            "padding": {"top": float(top), "right": float(right), "bottom": float(bottom), "left": float(left)},
            # Keynote sets text a little larger than the browser, so shrinking
            # to DeckWerk's box would shrink text DeckWerk leaves alone.
            "shrinkToFit": False,
        }
        if text.get("columns"):
            # Keynote keeps the gap between columns as a share of the width.
            count, gap = text["columns"]
            props["columns"] = {"equalColumns": {"count": int(count), "gap": float(gap) / float(text["w"])}}
        parent = shape["style"]["identifier"]
        key = ("frame", parent, tuple(sorted((k, str(v)) for k, v in props.items())))
        child = self._child(parent, {"shapeProperties": props}, key)
        shape["style"] = {"identifier": child}
        _swap(box, parent, child)
        return [child]

    def _runs(
        self,
        storage: dict,
        runs: list[dict]
    ) -> list[str]:
        # Inline spans as character-style runs, at UTF-16 offsets into the text
        # Keynote actually stored.
        if not runs:
            return []
        body = storage["objects"][0]
        text = "".join(body.get("text") or [])
        parent = self._null_character_style()
        entries: list[dict] = []
        made = []
        for run in sorted(runs, key=lambda r: r["start"]):
            start, end = math.utf16_len(text[:run["start"]]), math.utf16_len(text[:run["end"]])
            if end <= start:
                continue
            props = _character_properties(run["style"])
            key = ("run", tuple(sorted((k, str(v)) for k, v in props.items())))
            child = self._child(parent, {"charProperties": props}, key)
            made.append(child)
            if entries and entries[-1]["characterIndex"] == start and "object" not in entries[-1]:
                entries.pop()
            entries.append({"characterIndex": start, "object": {"identifier": child}})
            # Keynote drops a box's whole run table if an entry sits at the
            # very end of its text.
            if end < math.utf16_len(text):
                entries.append({"characterIndex": end})
        if entries and entries[0]["characterIndex"] > 0:
            entries.insert(0, {"characterIndex": 0})
        body["tableCharStyle"] = {"entries": entries}
        info = storage["header"]["messageInfos"][0]
        refs = info.setdefault("objectReferences", [])
        refs.extend(i for i in dict.fromkeys(made) if i not in refs)
        return made

    def _null_character_style(self) -> str:
        for archive in chunk(self.stylesheet):
            if kind(archive) == "TSWP.CharacterStyleArchive":
                if archive["objects"][0].get("super", {}).get("styleIdentifier") == NULL_CHARACTER_STYLE:
                    return archive["header"]["identifier"]
        raise ValueError("the stylesheet has no null character style")

    def _child(
        self,
        parent: str,
        changes: dict,
        key: tuple
    ) -> str:
        # An anonymous child of an existing style, registered the way Keynote
        # registers the overrides it makes itself. Identical overrides share one.
        if key in self.cache:
            return self.cache[key]
        archives = chunk(self.stylesheet)
        child = copy.deepcopy(next(a for a in archives if a["header"]["identifier"] == parent))
        ident = str(self.next_id)
        self.next_id += 1
        child["header"]["identifier"] = ident
        base = child["objects"][0]["super"]
        base.pop("name", None)
        base.pop("styleIdentifier", None)
        base["parent"] = {"identifier": parent}
        base["isVariation"] = True
        for group, values in changes.items():
            child["objects"][0].setdefault(group, {}).update(values)
        # Keynote reads only as many overrides as a style says it has.
        body = child["objects"][0]
        body["overrideCount"] = sum(_overrides(value) for group, value in body.items() if group.endswith("Properties") and isinstance(value, dict))
        refs = child["header"]["messageInfos"][0].setdefault("objectReferences", [])
        if parent not in refs:
            refs.append(parent)
        archives.append(child)
        sheet = next(a for a in archives if kind(a) == "TSS.StylesheetArchive")
        sheet["objects"][0]["styles"].append({"identifier": ident})
        family = sheet["objects"][0].setdefault("parentToChildrenStyleMap", [])
        entry = next((e for e in family if e["parent"]["identifier"] == parent), None)
        if entry is None:
            entry = {"parent": {"identifier": parent}, "children": []}
            family.append(entry)
        entry["children"].append({"identifier": ident})
        sheet["header"]["messageInfos"][0].setdefault("objectReferences", []).append(ident)
        uuids = component(self.package, "DocumentStylesheet").setdefault("objectUuidMapEntries", [])
        uuids.append({"identifier": ident, "uuid": {"lower": str(random.getrandbits(64)), "upper": str(random.getrandbits(64))}})
        self.cache[key] = ident
        return ident


def _paragraph_properties(text: dict) -> dict:
    props = {"alignment": ALIGNMENT.get(text.get("align", "left"), ALIGNMENT["left"])}
    if text.get("lineSpacing"):
        props["lineSpacing"] = {"amount": float(text["lineSpacing"])}
    # DeckWerk puts no space between paragraphs unless the box asks for it;
    # Keynote's default paragraph style does.
    props["spaceBefore"] = 0.0
    props["spaceAfter"] = float(text.get("spaceAfter") or 0.0)
    return props


def _character_properties(style: dict) -> dict:
    props = {}
    if "color" in style:
        # Keynote keeps text colour twice and draws the fill.
        props["fontColor"] = _colour(style["color"])
        props["tsdFill"] = {"color": _colour(style["color"])}
    if "font" in style:
        props["fontName"] = style["font"]
    if "size" in style:
        props["fontSize"] = float(style["size"])
    if "bold" in style:
        props["bold"] = bool(style["bold"])
    if "italic" in style:
        props["italic"] = bool(style["italic"])
    if style.get("tracking"):
        props["tracking"] = float(style["tracking"])
    if "underline" in style:
        props["underline"] = "kSingleUnderline" if style["underline"] else "kNoUnderline"
    return props


def _character_defaults(text: dict) -> dict:
    # What the whole box needs beyond font, size and colour.
    props = {}
    if text.get("tracking"):
        props["tracking"] = float(text["tracking"])
    if text.get("underline"):
        props["underline"] = "kSingleUnderline"
    if text.get("bold"):
        props["bold"] = True
    if text.get("shrunk"):
        props["fontSize"] = float(text["style"]["size"])
    if text.get("shadow"):
        shadow = text["shadow"]
        props["shadow"] = {
            "angle": float(shadow["angle"]),
            "color": _colour(shadow["color"]),
            "isEnabled": True,
            "offset": float(shadow["offset"]),
            "opacity": float(shadow["opacity"]),
            "radius": int(round(shadow["radius"])),
            "type": "TSDDropShadow",
        }
    return props


def _duration(step: dict) -> float:
    if step.get("duration") is not None:
        return float(step["duration"])
    return DURATIONS.get(step.get("animation"), DURATIONS["dissolve"])


def _keynote_timing(steps: list[dict]) -> list[dict]:
    # DeckWerk starts a with-previous step its delay after the click (never
    # before the step above it), and an after-previous step its delay after
    # everything before it ends. Keynote starts every automatic build its
    # delay after the build before it starts, so each becomes that gap.
    timed = []
    anchor = start = latest = 0.0
    for step in steps:
        delay = float(step.get("delay") or 0.0)
        before = start
        if step["trigger"] == "click":
            anchor, start, latest = 0.0, delay, 0.0
            timed.append(dict(step, delay=delay))
        else:
            if step["trigger"] == "afterPrev":
                anchor = latest
                start = anchor + delay
            else:
                start = max(start, anchor + delay)
            timed.append(dict(step, trigger="withPrev", delay=start - before))
        latest = max(latest, start + _duration(step))
    return timed


def _paragraph_count(text: str) -> int:
    return max(1, sum(1 for line in text.split("\n") if line.strip()))


def _overrides(group: dict) -> int:
    # fontColor and tsdFill are one override.
    return len(group) - (1 if "fontColor" in group and "tsdFill" in group else 0)


def _stack(
    body: dict,
    want: dict
) -> None:
    # The builder makes images, then text, then tables; restack them in
    # DeckWerk's order. Equal depths keep the order they were made in.
    made = want["images"] + want["texts"] + want["tables"]
    order = body.get("drawablesZOrder", [])
    if len(order) != len(made):
        return
    ranked = sorted(range(len(made)), key=lambda i: (made[i].get("z", 0.0), i))
    body["drawablesZOrder"] = [order[i] for i in ranked]


def _swap(
    archive: dict,
    old: str,
    new: str
) -> None:
    info = archive["header"]["messageInfos"][0]
    refs = info.get("objectReferences", [])
    info["objectReferences"] = [new if r == old else r for r in refs] if old in refs else refs + [new]


def component(
    package: dict,
    name: str
) -> dict:
    # Slides carry a locator; the document's named parts only a preferred one.
    return next(c for c in package["components"] if (c.get("locator") or c.get("preferredLocator")) == name)


def chunk(data: dict) -> list:
    return data["chunks"][0]["archives"]


def kind(archive: dict) -> str:
    return archive["objects"][0].get("_pbtype", "") if archive.get("objects") else ""


def _uuid() -> dict:
    return {"lower": str(random.getrandbits(64)), "upper": str(random.getrandbits(64))}


def _colour(value: str) -> dict:
    red, green, blue = color.to_rgb(value)
    return {"a": 1.0, "r": red, "g": green, "b": blue, "model": "rgb", "rgbspace": "srgb"}
