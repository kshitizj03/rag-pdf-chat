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
