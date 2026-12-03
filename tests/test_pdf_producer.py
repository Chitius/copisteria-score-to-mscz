from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scorepipe.producers import resolve
from scorepipe.producers.pdf import (
    PDFTOTEXT_ENV,
    PdfTextProducer,
    assign_measures,
    extract_words,
    find_pdftotext,
)


def make_pdf(path: Path, text: str, x: int = 100, y: int = 700) -> None:
    """A minimal one-page PDF with one line of Helvetica text."""
    content = f"BT /F1 24 Tf {x} {y} Td ({text}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(bytes(out))


def pdftotext_path() -> str | None:
    return shutil.which("pdftotext")


class PdfProducerTest(unittest.TestCase):
    def test_assign_measures_uses_the_box(self):
        words = [
            {"page": 1, "text": "Allegro", "x0": 100, "y0": 700, "x1": 200, "y1": 720},
            {"page": 1, "text": "outside", "x0": 400, "y0": 100, "x1": 460, "y1": 120},
        ]
        layout = {
            "pages": [
                {
                    "page": 1,
                    "measures": [{"number": 9, "x0": 80, "y0": 690, "x1": 260, "y1": 730}],
                }
            ]
        }
        marks = assign_measures(words, layout)
        self.assertEqual(len(marks), 1)
        self.assertEqual(marks[0]["measure"], 9)
        self.assertEqual(marks[0]["text"], "Allegro")

    def test_extract_words_from_a_synthetic_pdf(self):
        binary = pdftotext_path()
        if binary is None:
            self.skipTest("pdftotext is not available")
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "one.pdf"
            make_pdf(pdf, "Allegro")
            try:
                words = extract_words(pdf, binary)
            except RuntimeError as exc:
                if "Usage:" not in str(exc):
                    raise
                self.skipTest("pdftotext does not support -bbox; poppler is required")
            self.assertTrue(any(word["text"] == "Allegro" for word in words), words)

            layout = {"pages": [{"page": 1, "measures": [{"number": 3, "x0": 0, "y0": 0, "x1": 612, "y1": 792}]}]}
            marks = PdfTextProducer(pdf, layout=layout, pdftotext=binary).produce(Path("unused")).marks
            self.assertTrue(any(mark["measure"] == 3 and mark["text"] == "Allegro" for mark in marks))

    def test_resolve_returns_a_pdf_producer(self):
        self.assertIsInstance(resolve("x.pdf", layout={"pages": []}), PdfTextProducer)

    def test_extract_words_requests_utf8_encoding(self):
        completed = mock.Mock(returncode=0, stdout="<html><body></body></html>", stderr="")
        with mock.patch("subprocess.run", return_value=completed) as run:
            extract_words("score.pdf", "pdftotext")
        self.assertEqual(
            run.call_args.args[0],
            ["pdftotext", "-bbox", "-enc", "UTF-8", "score.pdf", "-"],
        )

    def test_environment_variable_beats_which(self):
        env_binary = r"C:\poppler\bin\pdftotext.exe"
        which_binary = r"C:\other\pdftotext.exe"
        with mock.patch.dict(os.environ, {PDFTOTEXT_ENV: env_binary}):
            with mock.patch("scorepipe.producers.pdf.shutil.which", return_value=which_binary) as which:
                self.assertEqual(find_pdftotext(), env_binary)
        which.assert_not_called()

    def test_explicit_path_beats_environment_variable(self):
        with mock.patch.dict(os.environ, {PDFTOTEXT_ENV: "from-env"}):
            self.assertEqual(find_pdftotext("explicit-pdftotext"), "explicit-pdftotext")

    def test_extract_words_supports_page_filter_and_ascii_safe_path(self):
        from scorepipe.core.process import ascii_safe_path

        completed = mock.Mock(
            returncode=0,
            stdout='<html><body><page><word xMin="10" yMin="20" xMax="40" yMax="30">mf</word></page></body></html>',
            stderr="",
        )
        with mock.patch("subprocess.run", return_value=completed) as run:
            rows = extract_words("score.pdf", "pdftotext", page=2)
        self.assertEqual(
            run.call_args.args[0],
            ["pdftotext", "-f", "2", "-l", "2", "-bbox", "-enc", "UTF-8", "score.pdf", "-"],
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["page"], 2)
        self.assertEqual(rows[0]["text"], "mf")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            ascii_pdf = work / "ascii.pdf"
            ascii_pdf.write_bytes(b"%PDF-1.4\n")
            with ascii_safe_path(ascii_pdf) as safe:
                self.assertEqual(safe, ascii_pdf)

            cjk_pdf = work / "示例乐谱.pdf"
            cjk_pdf.write_bytes(b"%PDF-1.4\n%cjk\n")
            alias_dir: Path | None = None
            with mock.patch("scorepipe.core.process._is_windows", return_value=True):
                with ascii_safe_path(cjk_pdf) as safe:
                    self.assertTrue(str(safe).isascii())
                    self.assertTrue(safe.is_file())
                    self.assertEqual(safe.read_bytes(), b"%PDF-1.4\n%cjk\n")
                    alias_dir = safe.parent
            self.assertIsNotNone(alias_dir)
            self.assertFalse(alias_dir.exists())


if __name__ == "__main__":
    unittest.main()
