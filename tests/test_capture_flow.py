# -*- coding: utf-8 -*-
"""撮影フロー統合テスト: 偽ページで capture_grade 全体を回す。
実サイト・実ブラウザにはアクセスしない。"""
import asyncio
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import amayama_auto as A  # noqa: E402
from test_amayama_auto import make_png, GRADE_URL, FIXTURE_HTML  # noqa: E402


class FakeResponse:
    status = 200


class FakePage:
    def __init__(self):
        self.url = "about:blank"
        self.shots = 0

    async def goto(self, url, wait_until=None, timeout=None):
        self.url = url
        return FakeResponse()

    async def content(self):
        if self.url == GRADE_URL:
            return FIXTURE_HTML
        return "<html><body>diagram</body></html>"

    async def title(self):
        return "GT"

    async def evaluate(self, script, arg=None):
        if "innerText.slice" in script:
            return "AE86-GT1234"
        return ""

    async def screenshot(self, path, full_page=False):
        self.shots += 1
        n = self.shots
        png = make_png(800, 600, lambda x, y, n=n: (0, 0, 0)
                       if (x % (25 + n * 11) < 3 or y % 40 < 3)
                       else (255, 255, 255))
        Path(path).write_bytes(png)

    async def close(self):
        pass


class FakeContext:
    def __init__(self):
        self.page = FakePage()

    async def new_page(self):
        return self.page


class TestCaptureFlow(unittest.TestCase):
    def test_capture_then_resume_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            opts = A.build_parser().parse_args([
                "--output-root", d, "--interval", "0", "--retries", "1",
                "--zip", "--no-open"])
            job = A.GradeJob(model="AE86", grade="GT", url=GRADE_URL)
            ctx = FakeContext()
            result = asyncio.run(A.capture_grade(ctx, job, opts))
            self.assertEqual(result["expected"], 3)
            self.assertEqual(result["captured"], 3)
            self.assertTrue(result["all_ok"], result["verify"]["checks"])
            folder = Path(result["folder"])
            for name in ("manifest.json", "manifest.csv", "retention_meta.json",
                         "report.html", "report.txt"):
                self.assertTrue((folder / name).exists(), name)
            self.assertTrue(Path(result["zip"]).exists())
            pngs = sorted(folder.glob("*.png"))
            self.assertEqual(len(pngs), 3)
            self.assertEqual(pngs[0].name, "001_engine-1101.png")
            self.assertEqual(folder.name, "GT")  # 現行互換: グレード名フォルダ
            self.assertTrue((Path(d) / "sections_GT.csv").exists())
            header = (folder / "manifest.csv").read_text(encoding="utf-8-sig").splitlines()[0]
            self.assertTrue(header.startswith("連番,ファイル名,グループ,コード,セクション名,URL,撮影日時"))
            before = {p.name: p.read_bytes() for p in pngs}
            shots_before = ctx.page.shots

            # 再実行: 続きから = 1枚も撮り直さず、上書きもしない
            ctx2 = FakeContext()
            result2 = asyncio.run(A.capture_grade(
                ctx2, A.GradeJob(model="AE86", grade="GT", url=GRADE_URL), opts))
            self.assertEqual(result2["captured"], 3)
            self.assertEqual(ctx2.page.shots, 0)
            after = {p.name: p.read_bytes() for p in sorted(folder.glob("*.png"))}
            self.assertEqual(before, after)
            self.assertEqual(shots_before, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
