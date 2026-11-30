from __future__ import annotations

import contextlib
import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from scorepipe.cli import main
from scorepipe.omr import build_command, run_omr, split_command

PAGES = Path(__file__).parent / "fixtures" / "pages"


class OmrFrontEndTest(unittest.TestCase):
    def test_external_omr_command_produces_pages_and_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            script = work / "fake_omr.py"
            script.write_text(
                "import shutil, sys\n"
                "from pathlib import Path\n"
                "pdf, outdir = sys.argv[1], Path(sys.argv[2])\n"
                "outdir.mkdir(parents=True, exist_ok=True)\n"
                f'shutil.copyfile(r"{PAGES / "page1.musicxml"}", outdir / "p01.musicxml")\n'
                f'shutil.copyfile(r"{PAGES / "page2.musicxml"}", outdir / "p02.musicxml")\n',
                encoding="utf-8",
            )
            pdf = work / "score.pdf"
            pdf.write_bytes(b"%PDF-1.4 fake")
            command = f'"{sys.executable}" "{script}" {{pdf}} {{outdir}}'
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(
                    [
                        str(pdf),
                        "--omr",
                        command,
                        "--omr-dir",
                        str(work / "pages"),
                        "--check",
                    ]
                )
        output = buffer.getvalue()
        self.assertEqual(code, 0, output)
        self.assertIn("omr: 2 page files", output)
        self.assertIn("verifier: clean", output)

    def test_failing_omr_command_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "bad.pdf"
            pdf.write_bytes(b"%PDF-1.4 fake")
            with self.assertRaises(RuntimeError):
                main([str(pdf), "--omr", "exit 3", "--omr-dir", str(work / "none")])


class OmrCommandSafetyTest(unittest.TestCase):
    """The template becomes an argv list: no shell, no hand quoting, no lexical page order."""

    @staticmethod
    def _fake_run(outdir: Path, pages: tuple[str, ...]):
        calls: list[tuple[list[str], dict]] = []

        def run(args, **kwargs):
            calls.append((list(args), kwargs))
            for name in pages:
                (outdir / name).write_text("<score-partwise/>", encoding="utf-8")
            return Mock(returncode=0, stdout="", stderr="")

        return run, calls

    def test_a_hard_path_reaches_the_converter_as_one_argument_without_a_shell(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "My Score (draft) & 'quoted'.pdf"
            pdf.write_bytes(b"%PDF-1.4 fake")
            outdir = work / "out dir & (1)"
            template = f'"{sys.executable}" -m fake_omr "{{pdf}}" {{outdir}}'
            fake_run, calls = self._fake_run(outdir, ("score_p01.musicxml",))
            with patch("scorepipe.omr.subprocess.run", side_effect=fake_run):
                pages = run_omr(template, pdf, outdir)
        self.assertEqual([page.name for page in pages], ["score_p01.musicxml"])
        args, kwargs = calls[0]
        self.assertIsInstance(args, list)
        self.assertEqual(args, [sys.executable, "-m", "fake_omr", str(pdf), str(outdir)])
        self.assertIs(kwargs["shell"], False)
        self.assertGreater(kwargs["timeout"], 0)

    def test_shell_metacharacters_in_a_path_do_not_become_extra_arguments(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "a & calc.exe & `x` $HOME; rm -rf.pdf"
            args = build_command('converter -in {pdf} --out {outdir}', pdf, work / "out")
        self.assertEqual(args, ["converter", "-in", str(pdf), "--out", str(work / "out")])

    def test_a_placeholder_inside_a_word_is_substituted_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pdf = work / "a b.pdf"
            args = build_command('converter {pdf} --out={outdir}/raw', pdf, work / "out")
        self.assertEqual(args, ["converter", str(pdf), f"--out={work / 'out'}/raw"])

    def test_quoted_windows_paths_keep_their_backslashes(self):
        self.assertEqual(
            split_command(r'"C:\Python312\python.exe" -m copisteria.pipeline'),
            [r"C:\Python312\python.exe", "-m", "copisteria.pipeline"],
        )

    def test_an_unknown_placeholder_is_a_clear_error(self):
        with self.assertRaises(ValueError):
            build_command("converter {pdf} {outdir} {bogus}", "score.pdf", "out")

    def test_an_unbalanced_quote_is_a_clear_error(self):
        with self.assertRaises(ValueError):
            build_command('converter "unterminated {pdf}', "score.pdf", "out")

    def test_an_empty_command_is_rejected(self):
        with self.assertRaises(ValueError):
            build_command("   ", "score.pdf", "out")

    def test_page_files_are_ordered_by_page_number_not_lexicographically(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            outdir = work / "pages"
            fake_run, _ = self._fake_run(
                outdir, ("score_p10.musicxml", "score_p2.musicxml", "score_p1.musicxml")
            )
            with patch("scorepipe.omr.subprocess.run", side_effect=fake_run):
                pages = run_omr("converter {pdf} {outdir}", work / "score.pdf", outdir)
        # One page file per PDF page is the normal result, so all of them come back -- in page
        # order, not in the "p1, p10, p2" order plain sorted() would give.
        self.assertEqual(
            [page.name for page in pages],
            ["score_p1.musicxml", "score_p2.musicxml", "score_p10.musicxml"],
        )

    def test_a_nonzero_exit_reports_the_converter_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            completed = Mock(returncode=3, stdout="", stderr="boom")
            with patch("scorepipe.omr.subprocess.run", return_value=completed):
                with self.assertRaisesRegex(RuntimeError, r"OMR command failed \(3\): boom"):
                    run_omr("converter {pdf} {outdir}", Path(tmp) / "a.pdf", Path(tmp) / "out")

    def test_a_missing_executable_is_reported_as_an_omr_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch("scorepipe.omr.subprocess.run", side_effect=FileNotFoundError(2, "not found")):
                with self.assertRaisesRegex(RuntimeError, "could not start"):
                    run_omr("no_such_converter {pdf} {outdir}", Path(tmp) / "a.pdf", Path(tmp) / "out")

    def test_a_wedged_converter_hits_the_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            expired = subprocess.TimeoutExpired(["converter"], 5)
            with patch("scorepipe.omr.subprocess.run", side_effect=expired):
                with self.assertRaisesRegex(RuntimeError, "timed out after 5s"):
                    run_omr("converter {pdf} {outdir}", Path(tmp) / "a.pdf", Path(tmp) / "out", timeout=5)


if __name__ == "__main__":
    unittest.main()
