"""Build small synthetic packing slips in memory. Never read customer PDFs."""

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject


LINES = {
    "ЦБ-9901": [("VHP600822", 1)],
    "ЦБ-9902": [("VHP600822", 14), ("VHP600826", 4)],
    "ЦБ-9903": [("VHF600085C", 10), ("VHP600801", 2)],
    "УУЦБ-9904": [("VHF600246", 6)],
    "УУЦБ-9905": [("VHF600188", 15)],
    "ЦБ-9906": [("VHP600813", 3)],
}


def packing_pdf(number: str) -> bytes:
    """Use separate text cells so both the 1C column reader and MAX text reader run."""
    rows = LINES[number]
    pdf = PdfWriter()
    page = pdf.add_blank_page(842, 595)
    # Windows-1251 Cyrillic А..я follows the Unicode alphabet in bytes C0..FF.
    encoding = DictionaryObject({
        NameObject("/BaseEncoding"): NameObject("/WinAnsiEncoding"),
        NameObject("/Differences"): ArrayObject([
            NumberObject(192), *(NameObject(f"/uni{code:04X}") for code in range(0x410, 0x450))
        ]),
    })
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
        NameObject("/Encoding"): encoding,
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
    })
    commands = []

    def cell(x, y, value):
        text = str(value).encode("cp1251").hex()
        commands.append(f"BT /F1 10 Tf {x} {y} Td <{text}> Tj ET\n")

    cell(36, 550, f"Упаковочный лист {number}")
    cell(780, 520, "Вес")
    for index, (sku, count) in enumerate(rows, 1):
        y = 520 - index * 22
        cell(36, y, index)
        cell(129, y, f"{sku} Плитка 60х60")
        cell(515, y, f"{1.8 * count:.3f}".replace(".", ","))
        cell(659, y, f"{count},000")
        cell(780, y, f"{count * 36},000")
    packs = sum(count for _, count in rows)
    cell(419, 400, "ИТОГО:")
    cell(36, 375, f"Всего наименований {len(rows)}, паллет 0, упаковок {packs}, штук 0, вес {36 * packs} кг")
    stream = DecodedStreamObject()
    stream.set_data("".join(commands).encode("ascii"))
    page.replace_contents(stream)
    output = BytesIO()
    pdf.write(output)
    return output.getvalue()
