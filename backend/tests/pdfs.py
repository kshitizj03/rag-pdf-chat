import pymupdf


def make_pdf(pages: list[str]) -> bytes:
    with pymupdf.open() as doc:
        for text in pages:
            doc.new_page().insert_text((72, 72), text)
        return doc.tobytes()


def make_page(words, rotation=0, size=(595, 842)) -> bytes:
    """One page with each (x, y, text) written upright at that place of the page as it is shown."""
    with pymupdf.open() as doc:
        width, height = size
        sideways = rotation in (90, 270)
        page = (
            doc.new_page(width=height, height=width)
            if sideways
            else doc.new_page(width=width, height=height)
        )
        page.set_rotation(rotation)
        for x, y, text in words:
            point = pymupdf.Point(x, y) * page.derotation_matrix
            page.insert_text(point, text, rotate=rotation)
        return doc.tobytes()


def make_hanging_pdf() -> bytes:
    """A few kilobytes that keep the parser busy for hours: each form draws the next 10 times."""
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "x")
        inner = 0
        for _ in range(12):
            xref = doc.get_new_xref()
            resources = f"/Resources<</XObject<</F {inner} 0 R>>>>" if inner else ""
            form = f"<</Type/XObject/Subtype/Form/BBox[0 0 99 99]{resources}>>"
            doc.update_object(xref, form)
            doc.update_stream(xref, b"/F Do " * 10 if inner else b"0 0 9 9 re f")
            inner = xref
        resources = doc.xref_get_key(page.xref, "Resources")[1]
        target = int(resources.split()[0]) if resources.endswith("R") else page.xref
        key = "XObject" if target != page.xref else "Resources/XObject"
        doc.xref_set_key(target, key, f"<</F {inner} 0 R>>")
        contents = page.get_contents()[0]
        doc.update_stream(contents, doc.xref_stream(contents) + b" /F Do")
        return doc.tobytes()


def ink(png: bytes) -> tuple[float, float, float, float]:
    """Where the dark pixels of a picture reach: left, right, top, bottom, as fractions of it."""
    image = pymupdf.Pixmap(png)
    reds = image.samples[:: image.n]
    dark = [divmod(i, image.width) for i, red in enumerate(reds) if red < 128]
    ys, xs = zip(*dark, strict=True)
    width, height = image.width, image.height
    return min(xs) / width, max(xs) / width, min(ys) / height, max(ys) / height
