# -*- coding: utf-8 -*-
"""amayama_auto.py ユニットテスト (実サイトには一切アクセスしない)"""
import base64
import json
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import amayama_auto as A  # noqa: E402


def make_png(width, height, pixel_fn):
    """テスト用PNG生成 (RGB, フィルタなし)。pixel_fn(x,y)->(r,g,b)"""
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            raw.extend(pixel_fn(x, y))

    def chunk(ctype, data):
        c = struct.pack(">I", len(data)) + ctype + data
        c += struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)
        return c

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(bytes(raw), level=0))
            + chunk(b"IEND", b""))


def content_png():
    # 図面っぽい「白地に黒線」画像 (十分なサイズ)
    return make_png(800, 600, lambda x, y: (0, 0, 0) if (x % 40 < 3 or y % 40 < 3)
                    else (255, 255, 255))


def blank_png():
    return make_png(800, 600, lambda x, y: (255, 255, 255))


GRADE_URL = "https://www.amayama.com/en/genuine-catalogs/epc/toyota-japan/corolla/ae86/12345"
FIXTURE_HTML = f"""
<html><body>
<nav>
 <a href="/">Home</a>
 <a href="/en/login">Login</a>
 <a href="/en/cart">Cart</a>
 <a href="https://example.com/other">外部</a>
</nav>
<main>
 <a href="{GRADE_URL}">このグレード</a>
 <a href="{GRADE_URL}/engine/1101">ENGINE MECHANICAL</a>
 <a href="{GRADE_URL}/engine/1102">ENGINE MOUNTING</a>
 <a href="{GRADE_URL}/engine/1101">ENGINE MECHANICAL (重複リンク)</a>
 <a href="{GRADE_URL}/fuel/1201">FUEL SYSTEM</a>
 <a href="{GRADE_URL}/engine">グループ一覧 (コードなし・除外)</a>
 <a href="https://www.amayama.com/en/genuine-catalogs/epc/toyota-japan/corolla/ae86/99999/engine/1101">別カタログ (除外)</a>
 <a href="#top">top</a>
 <a href="javascript:void(0)">js</a>
</main>
</body></html>
"""


class TestSanitize(unittest.TestCase):
    def test_traversal_and_illegal(self):
        self.assertNotIn("/", A.sanitize_component("../../etc/passwd"))
        self.assertNotIn("\\", A.sanitize_component("a\\b\\c"))
        self.assertNotIn(":", A.sanitize_component("C:\\Windows"))
        self.assertEqual(A.sanitize_component("..."), "grade")
        self.assertEqual(A.sanitize_component(""), "grade")

    def test_windows_reserved_and_trailing(self):
        self.assertEqual(A.sanitize_component("CON"), "CON_")
        self.assertEqual(A.sanitize_component("name. "), "name")

    def test_folder_name_compat(self):
        # 現行互換: フォルダはグレード名のみ
        self.assertEqual(A.make_folder_name("AE86", "GT"), "GT")
        self.assertEqual(
            A.make_folder_name("AE86", "GT", "https://drive.google.com/x"), "GT")
        self.assertEqual(A.make_folder_name("", "GT"), "GT")
        self.assertEqual(A.make_folder_name("AE86", "GT", "指定名"), "指定名")

    def test_safe_join(self):
        with tempfile.TemporaryDirectory() as d:
            p = A.safe_join(Path(d), "../../evil")
            self.assertTrue(str(p).startswith(str(Path(d).resolve())))


class TestUrlValidation(unittest.TestCase):
    def test_amayama_ok(self):
        self.assertTrue(A.validate_amayama_url(GRADE_URL)[0])
        self.assertTrue(A.validate_amayama_url("https://amayama.com/en/")[0])

    def test_other_domain_rejected(self):
        ok, reason = A.validate_amayama_url("https://example.com/x")
        self.assertFalse(ok)
        self.assertIn("amayama以外", reason)
        self.assertTrue(A.validate_amayama_url(
            "https://example.com/x", allow_other_domain=True)[0])

    def test_bad_schemes(self):
        self.assertFalse(A.validate_amayama_url("javascript:alert(1)")[0])
        self.assertFalse(A.validate_amayama_url("file:///etc/passwd")[0])
        self.assertFalse(A.validate_amayama_url("https://user:pass@www.amayama.com/")[0])
        self.assertFalse(A.validate_amayama_url("")[0])


class TestExtractSections(unittest.TestCase):
    def test_extract_order_dedupe_nav_excluded(self):
        sections = A.extract_sections(FIXTURE_HTML, GRADE_URL)
        self.assertEqual(len(sections), 3)
        self.assertEqual([s.index for s in sections], [1, 2, 3])
        # 現行互換の厳密形式: 001_<group>-<code>.png
        self.assertEqual(sections[0].filename, "001_engine-1101.png")
        self.assertEqual(sections[0].group, "engine")
        self.assertEqual(sections[0].code, "1101")
        self.assertEqual(sections[2].filename, "003_fuel-1201.png")

    def test_filename_format(self):
        name = A.section_filename(7, "0105-0308 ENGINE", GRADE_URL + "/x")
        self.assertRegex(name, r"^007_.+\.png$")

    def test_link_pattern(self):
        sections = A.extract_sections(FIXTURE_HTML, GRADE_URL, r"engine/\d+")
        self.assertEqual(len(sections), 2)

    def test_detect_names(self):
        names = A.detect_names(
            GRADE_URL, heading="", body_head="AE86-1234567 AE86-GTAPQ",
            model_arg="", grade_arg="")
        self.assertEqual(names["chassis"], "AE86")
        self.assertEqual(names["catalog_id"], "12345")
        # 車台番号 (数字のみ) ではなく英字入りグレード記号を採る
        self.assertEqual(names["grade"], "AE86-GTAPQ")
        self.assertEqual(names["folder"], "AE86-GTAPQ")
        self.assertIn("Corolla", names["model"])


class TestQueueParse(unittest.TestCase):
    def test_csv_with_header(self):
        jobs = A.parse_queue_text(
            "型式,グレード,URL\nAE86,GT," + GRADE_URL + "\n")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].folder_name, "GT")
        self.assertEqual(jobs[0].url, GRADE_URL)

    def test_tsv_paste_no_header(self):
        jobs = A.parse_queue_text(f"AE86\tGT\t{GRADE_URL}\nAE85\tSR\t{GRADE_URL}/2\n")
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[1].grade, "SR")

    def test_json(self):
        jobs = A.parse_queue_text(json.dumps(
            [{"model": "AE86", "grade": "GT", "url": GRADE_URL}]))
        self.assertEqual(jobs[0].model, "AE86")

    def test_url_lines(self):
        jobs = A.parse_queue_text(GRADE_URL + "\n")
        self.assertEqual(jobs[0].url, GRADE_URL)

    def test_drive_url_detected(self):
        jobs = A.parse_queue_text(
            f"AE86\tGT\t{GRADE_URL}\thttps://drive.google.com/drive/folders/xyz\n")
        self.assertIn("drive.google", jobs[0].drive_url)


class TestImageQuality(unittest.TestCase):
    def test_content_ok_blank_ng(self):
        with tempfile.TemporaryDirectory() as d:
            good = Path(d) / "good.png"
            good.write_bytes(content_png())
            info = A.analyze_png(good)
            self.assertTrue(info.ok, info.problems)
            self.assertEqual((info.width, info.height), (800, 600))

            blank = Path(d) / "blank.png"
            blank.write_bytes(blank_png())
            info = A.analyze_png(blank)
            self.assertFalse(info.ok)
            self.assertTrue(any(p.startswith("blank") for p in info.problems))

    def test_tiny_and_missing(self):
        with tempfile.TemporaryDirectory() as d:
            tiny = Path(d) / "tiny.png"
            tiny.write_bytes(make_png(10, 10, lambda x, y: (0, 0, 0)))
            self.assertFalse(A.analyze_png(tiny).ok)
            self.assertFalse(A.analyze_png(Path(d) / "none.png").ok)


class TestManifestResume(unittest.TestCase):
    def _setup(self, d):
        job = A.GradeJob(model="AE86", grade="GT", url=GRADE_URL)
        sections = A.extract_sections(FIXTURE_HTML, GRADE_URL)
        folder = Path(d) / job.folder_name
        folder.mkdir(parents=True)
        return job, sections, folder

    def test_resume_skips_done_and_retakes_blank(self):
        with tempfile.TemporaryDirectory() as d:
            job, sections, folder = self._setup(d)
            # 1枚目は撮影済み(正常)、2枚目は空白、3枚目は未撮影
            (folder / sections[0].filename).write_bytes(content_png())
            (folder / sections[1].filename).write_bytes(blank_png())
            before = (folder / sections[0].filename).read_bytes()

            manifest = A.build_manifest(job, sections, existing=None)
            pending = A.reconcile_manifest(folder, manifest)
            pending_names = {e["filename"] for e in pending}
            self.assertNotIn(sections[0].filename, pending_names)
            self.assertIn(sections[1].filename, pending_names)
            self.assertIn(sections[2].filename, pending_names)
            # 撮影済みファイルは一切触られていない
            self.assertEqual((folder / sections[0].filename).read_bytes(), before)
            done = [e for e in manifest["sections"] if e["status"] == "done"]
            self.assertEqual(len(done), 1)
            self.assertTrue(done[0]["sha256"])

    def test_manifest_roundtrip_and_csv(self):
        with tempfile.TemporaryDirectory() as d:
            job, sections, folder = self._setup(d)
            manifest = A.build_manifest(job, sections)
            A.save_manifest(folder, manifest)
            loaded = A.load_manifest(folder)
            self.assertEqual(loaded["expected"], 3)
            self.assertTrue((folder / "manifest.csv").exists())

    def test_duplicates_and_verify(self):
        with tempfile.TemporaryDirectory() as d:
            job, sections, folder = self._setup(d)
            same = content_png()
            for s in sections:
                (folder / s.filename).write_bytes(same)
            manifest = A.build_manifest(job, sections)
            A.reconcile_manifest(folder, manifest)
            A.save_manifest(folder, manifest)
            A.write_retention_meta(folder, job, 3, 3, completed=True)
            self.assertEqual(len(A.find_duplicates(manifest)), 1)
            verify = A.verify_folder(folder, manifest)
            self.assertFalse(verify["all_ok"])  # 重複があるのでNG
            dup_check = [c for c in verify["checks"] if "重複" in c["name"]][0]
            self.assertFalse(dup_check["ok"])

    def test_verify_all_ok(self):
        with tempfile.TemporaryDirectory() as d:
            job, sections, folder = self._setup(d)
            for i, s in enumerate(sections):
                # 全部違う画像にする
                png = make_png(800, 600,
                               lambda x, y, i=i: (0, 0, 0)
                               if (x % (30 + i * 7) < 3 or y % 40 < 3)
                               else (255, 255, 255))
                (folder / s.filename).write_bytes(png)
            manifest = A.build_manifest(job, sections)
            A.reconcile_manifest(folder, manifest)
            A.save_manifest(folder, manifest)
            meta = A.write_retention_meta(folder, job, 3, 3, completed=True, manifest=manifest)
            self.assertIn("retain_until", meta)
            # 現行 retention_meta.json フィールド互換
            for key in ("tool", "version", "drive_folder", "unit_price_yen",
                        "shot_count", "failed_count", "started_at",
                        "finished_at", "retention_days", "delete_after", "files"):
                self.assertIn(key, meta)
            self.assertEqual(meta["version"], 2)
            self.assertEqual(meta["shot_count"], 3)
            self.assertEqual(len(meta["files"]), 3)
            verify = A.verify_folder(folder, manifest)
            self.assertTrue(verify["all_ok"], verify["checks"])
            A.write_reports(folder, job, manifest, verify)
            self.assertTrue((folder / "report.html").exists())
            self.assertTrue((folder / "report.txt").exists())
            z = A.zip_folder(folder)
            self.assertTrue(z.exists())

    def test_retention_preserves_created(self):
        with tempfile.TemporaryDirectory() as d:
            job, sections, folder = self._setup(d)
            first = A.write_retention_meta(folder, job, 3, 1, completed=False)
            second = A.write_retention_meta(folder, job, 3, 3, completed=True)
            self.assertEqual(first["created_at"], second["created_at"])
            self.assertTrue(second["completed_at"])


class TestSheetQueue(unittest.TestCase):
    def test_spreadsheet_paste_columns(self):
        # 担当/型式/…/グレード/F列Drive/完了 の7列貼り付け
        text = "田中\tTOYOTA Corolla AE86\tx\ty\tAE86-GT1234\thttps://drive.google.com/drive/folders/xyz\t"
        jobs = A.parse_queue_text(text)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0].grade, "AE86-GT1234")
        self.assertIn("drive.google", jobs[0].drive_url)
        self.assertEqual(jobs[0].folder_name, "AE86-GT1234")


class TestLauncher(unittest.TestCase):
    def test_config_b64_roundtrip_with_quotes_and_japanese(self):
        config = {"model": 'AE"86', "grade": "グレード 'GT' & %PATH%",
                  "grade_url": GRADE_URL + "?a=1&b=2"}
        encoded = A.config_to_b64(config)
        self.assertNotIn('"', encoded)
        self.assertNotIn("&", encoded)
        self.assertEqual(A.config_from_b64(encoded), config)

    def test_bat_launcher_has_no_raw_config(self):
        config = {"grade": '危険" & del *.*'}
        bat = A.make_bat_launcher(b"print('hi')\n", config)
        self.assertNotIn("危険", bat)
        self.assertIn("--config-b64", bat)
        self.assertIn("certutil -decode", bat)
        # base64部分が復元できる
        chunks = [line.split("echo ", 1)[1] for line in bat.splitlines()
                  if "echo " in line and "B64FILE" in line]
        self.assertEqual(base64.b64decode("".join(chunks)), b"print('hi')\n")

    def test_command_launcher(self):
        cmd = A.make_command_launcher(b"print('hi')\n", {"grade": "GT"})
        self.assertTrue(cmd.startswith("#!/bin/bash"))
        self.assertIn("--config-b64", cmd)
        self.assertIn("GOT_LATEST", cmd)

    def test_command_launcher_bash_syntax(self):
        import shutil, subprocess
        bash = shutil.which("bash")
        if not bash:
            self.skipTest("bashなし")
        cmd = A.make_command_launcher(b"print('hi')\n", {"grade": "GT"})
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "amayama-auto.command"
            path.write_text(cmd, encoding="utf-8")
            result = subprocess.run([bash, "-n", str(path)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)


class TestBackoff(unittest.TestCase):
    def test_grows_and_caps(self):
        import random
        rng = random.Random(42)
        delays = [A.backoff_delay(i, base=2.0, cap=60.0, rng=rng) for i in range(8)]
        self.assertLess(delays[0], delays[3])
        self.assertTrue(all(d <= 60 * 1.3 + 0.1 for d in delays))


class TestEmbeddedPythonSync(unittest.TestCase):
    def test_index_embeds_current_python(self):
        root = Path(__file__).resolve().parent.parent
        index = root / "index.html"
        if not index.exists():
            self.skipTest("index.html 未生成")
        text = index.read_text(encoding="utf-8")
        start = text.index("AMAYAMA_PY_B64_START")
        end = text.index("AMAYAMA_PY_B64_END")
        b64 = "".join(text[start:end].split('"')[1::2])
        embedded = base64.b64decode(b64)
        self.assertEqual(embedded, (root / "amayama_auto.py").read_bytes(),
                         "index.html埋め込みPythonが古い: build_index.py を実行")


if __name__ == "__main__":
    unittest.main(verbosity=2)
