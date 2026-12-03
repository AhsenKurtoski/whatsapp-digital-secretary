"""Un comando solo per la prova dal telefono: stato, esito e file reale.

I test usano motori e canali finti: dimostrano che il comando dice la verità
(manca questo, fai quello) senza rete e senza stampare segreti. Non dimostrano
che Groq, Google o tesseract rispondano sulla macchina del titolare.
"""
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from unittest import mock

import support  # noqa: F401

import phone_check

EMPTY_PROVIDERS = {
    "transcribe": {"local": False, "groq": False, "gemini": False},
    "ocr": {"tesseract": False, "gemini": False},
    "pdf_ocr": {"local": False, "gemini": False},
    "ffmpeg": False,
    "whisper_bin": False,
    "whisper_model": False,
}

READY_PROVIDERS = {
    "transcribe": {"local": True, "groq": False, "gemini": False},
    "ocr": {"tesseract": True, "gemini": False},
    "pdf_ocr": {"local": True, "gemini": False},
    "ffmpeg": True,
    "whisper_bin": True,
    "whisper_model": True,
}


def channel(configured: bool = False) -> dict:
    return {"active": "openclaw", "channels": {"openclaw": {"configured": configured}}}


def collect(providers: dict, configured: bool = False, pdf: bool = False) -> dict:
    with mock.patch.object(phone_check, "pdf_reader_ready", return_value=pdf):
        return phone_check.collect(providers, channel(configured))


class CollectTests(unittest.TestCase):
    def test_without_engines_nothing_is_ready(self):
        report = collect(EMPTY_PROVIDERS)
        self.assertEqual(report["ready"], {"audio": "manca", "image": "manca", "pdf": "manca",
                                           "pdf_scan": "manca"})
        self.assertEqual(report["engines"]["transcribe"]["groq"], "manca")

    def test_ready_installation_marks_every_part(self):
        report = collect(READY_PROVIDERS, configured=True, pdf=True)
        self.assertTrue(all(state == phone_check.OK for state in report["ready"].values()))
        self.assertEqual(report["engines"]["ocr"]["tesseract"], "ok")
        self.assertEqual(report["channel"]["configured"], "ok")

    def test_report_holds_labels_not_booleans(self):
        report = collect(EMPTY_PROVIDERS)
        self.assertEqual(report["engines"]["ffmpeg"], "manca")
        self.assertIsInstance(report["engines"]["transcribe"]["local"], str)

    def test_collect_never_exposes_secret_values(self):
        with mock.patch.dict("os.environ", {"GROQ_API_KEY": "gsk-segreto-123"}):
            report = phone_check.collect(EMPTY_PROVIDERS, channel())
        dumped = json.dumps(report)
        self.assertNotIn("gsk-segreto-123", dumped)
        self.assertIn("secrets.env", report["secrets_file"])


class FixesTests(unittest.TestCase):
    def test_missing_everything_lists_each_free_path(self):
        text = " ".join(collect(EMPTY_PROVIDERS)["fixes"])
        for expected in ("ffmpeg", "GINA_WHISPER_BIN", "GROQ_API_KEY", "GEMINI_API_KEY",
                         "tesseract-ocr", "pypdf", "scripts/install.sh"):
            self.assertIn(expected, text)

    def test_gemini_hint_appears_once(self):
        gemini = [step for step in collect(EMPTY_PROVIDERS)["fixes"] if "GEMINI_API_KEY" in step]
        self.assertEqual(len(gemini), 1)

    def test_ready_installation_has_no_steps(self):
        self.assertEqual(collect(READY_PROVIDERS, configured=True, pdf=True)["fixes"], [])

    def test_pdf_reader_missing_is_a_step(self):
        text = " ".join(collect(READY_PROVIDERS, configured=True, pdf=False)["fixes"])
        self.assertIn("pypdf", text)
        self.assertNotIn("tesseract-ocr", text)

    def test_windows_without_wsl_is_told_where_to_run(self):
        with mock.patch.object(phone_check.platform, "system", return_value="Windows"), \
                mock.patch.dict("os.environ", {}, clear=False):
            phone_check.os.environ.pop("WSL_DISTRO_NAME", None)
            report = collect(READY_PROVIDERS, configured=True, pdf=True)
        self.assertTrue(report["os"].startswith("Windows"))
        self.assertIn("wsl -e", " ".join(report["fixes"]))

    def test_wsl_is_reported_as_linux(self):
        with mock.patch.object(phone_check.platform, "system", return_value="Linux"), \
                mock.patch.dict("os.environ", {"WSL_DISTRO_NAME": "Ubuntu"}):
            self.assertEqual(phone_check._system_label(), "Linux su WSL (Windows)")

    def test_unknown_system_is_not_invented(self):
        with mock.patch.object(phone_check.platform, "system", return_value=""):
            self.assertEqual(phone_check._system_label(), "sconosciuto")


class RenderTests(unittest.TestCase):
    def test_not_ready_says_what_is_missing(self):
        text = phone_check.render(collect(EMPTY_PROVIDERS))
        self.assertIn("Vocali (trascrizione): NON PRONTO", text)
        self.assertIn("Foto (OCR): NON PRONTO", text)
        self.assertIn("non ancora pronto", text)
        self.assertIn("Cosa fare adesso, in ordine:", text)
        self.assertIn("[ ] locale whisper.cpp + ffmpeg", text)

    def test_ready_says_ready_and_shows_the_folder(self):
        text = phone_check.render(collect(READY_PROVIDERS, configured=True, pdf=True))
        self.assertIn("Esito: pronto", text)
        self.assertIn("[x] tesseract locale", text)
        self.assertIn(str(phone_check.ROOT), text)
        self.assertNotIn("Cosa fare adesso", text)

    def test_secrets_file_presence_is_reported_without_content(self):
        text = phone_check.render(collect(EMPTY_PROVIDERS))
        self.assertIn("Segreti:", text)
        self.assertIn("assente", text)


class ReadFileTests(unittest.TestCase):
    def test_clean_file_is_read(self):
        verdict = {"status": "clean", "kind": "audio", "engine": "groq", "chars": 42,
                   "blocked": False, "read": True, "name": "vocale.ogg"}
        with mock.patch.object(phone_check.media, "process", return_value=verdict):
            result = phone_check.read_file("vocale.ogg")
        self.assertTrue(result["read"])
        self.assertEqual(result["chars"], 42)
        self.assertIn("vocale.ogg", result["summary"])

    def test_blocked_file_is_reported_as_blocked(self):
        verdict = {"status": "blocked", "kind": "pdf", "engine": "pypdf", "chars": 10,
                   "blocked": True, "read": True, "signals": ["istruzioni"], "name": "x.pdf"}
        with mock.patch.object(phone_check.media, "process", return_value=verdict):
            result = phone_check.read_file("x.pdf")
        self.assertTrue(result["blocked"])
        self.assertIn("istruzioni", result["summary"])


class MainTests(unittest.TestCase):
    def run_main(self, argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = phone_check.main(argv)
        return code, out.getvalue()

    def test_json_without_engines_exits_one(self):
        report = collect(EMPTY_PROVIDERS)
        with mock.patch.object(phone_check, "collect", return_value=report):
            code, out = self.run_main(["--json"])
        self.assertEqual(code, 1)
        self.assertIn('"pdf": "manca"', out)

    def test_json_ready_exits_zero(self):
        report = collect(READY_PROVIDERS, configured=True, pdf=True)
        with mock.patch.object(phone_check, "collect", return_value=report):
            code, out = self.run_main(["--json"])
        self.assertEqual(code, 0)
        self.assertIn('"audio": "ok"', out)

    def test_file_read_ok_exits_zero(self):
        report = collect(READY_PROVIDERS, configured=True, pdf=True)
        good = {"path": "a.ogg", "status": "clean", "summary": "letto", "read": True,
                "blocked": False}
        with mock.patch.object(phone_check, "collect", return_value=dict(report)), \
                mock.patch.object(phone_check, "read_file", return_value=good):
            code, out = self.run_main(["a.ogg"])
        self.assertEqual(code, 0)
        self.assertIn("File a.ogg: letto", out)

    def test_blocked_file_exits_one(self):
        report = collect(EMPTY_PROVIDERS)
        blocked = {"path": "x.pdf", "status": "blocked", "summary": "bloccato",
                   "read": True, "blocked": True}
        with mock.patch.object(phone_check, "collect", return_value=dict(report)), \
                mock.patch.object(phone_check, "read_file", return_value=blocked):
            code, _ = self.run_main(["x.pdf"])
        self.assertEqual(code, 1)

    def test_unreadable_path_exits_one_without_crashing(self):
        report = collect(EMPTY_PROVIDERS)
        with mock.patch.object(phone_check, "collect", return_value=dict(report)), \
                mock.patch.object(phone_check.media, "process",
                                  side_effect=ValueError("file inesistente")):
            code, out = self.run_main(["manca.ogg"])
        self.assertEqual(code, 1)
        self.assertIn("non leggibile", out)

    def test_self_test_passes(self):
        code, out = self.run_main(["--self-test"])
        self.assertEqual(code, 0)
        self.assertIn("self-test ok", out)


class PdfReaderTests(unittest.TestCase):
    def test_missing_pypdf_is_reported_without_crashing(self):
        with mock.patch.dict(sys.modules, {"pypdf": None}):
            self.assertFalse(phone_check.pdf_reader_ready())

    def test_present_pypdf_is_reported_ready(self):
        with mock.patch.dict(sys.modules, {"pypdf": mock.MagicMock()}):
            self.assertTrue(phone_check.pdf_reader_ready())


if __name__ == "__main__":
    unittest.main()
