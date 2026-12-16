# -*- coding: utf-8 -*-
"""永続プロファイル・ブロック即停止・穏やかモードのテスト。
実サイト・実ブラウザにはアクセスしない (偽ページ/偽Playwrightのみ)。"""
import asyncio
import builtins
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import amayama_auto as A  # noqa: E402
from test_amayama_auto import make_png, GRADE_URL, FIXTURE_HTML  # noqa: E402


def parse(*args):
    return A.build_parser().parse_args(list(args))


class Resp:
    def __init__(self, status):
        self.status = status


class BlockPage:
    """状態を差し替えられる偽ページ。"""
    def __init__(self, status=200, captcha=False, grade_html=False):
        self.url = "about:blank"
        self.status = status
        self.captcha = captcha
        self.grade_html = grade_html
        self.goto_urls = []
        self.reloads = 0
        self.shots = 0
        self.section_status = None  # セクションURLだけ別ステータスにする

    async def goto(self, url, wait_until=None, timeout=None):
        self.url = url
        self.goto_urls.append(url)
        if self.section_status is not None and url != GRADE_URL:
            return Resp(self.section_status)
        return Resp(self.status)

    async def reload(self, wait_until=None, timeout=None):
        self.reloads += 1
        return Resp(self.status)

    async def content(self):
        if self.grade_html and self.url == GRADE_URL:
            return FIXTURE_HTML
        if self.captcha:
            return ('<html><body><div class="g-recaptcha"></div>'
                    'ロボットではないことを確認</body></html>')
        return "<html><body>diagram AE86-GT1234</body></html>"

    async def evaluate(self, script, arg=None):
        if "getBoundingClientRect" in script:
            return self.captcha
        if "innerText.slice" in script:
            return "AE86-GT1234"
        return ""

    async def wait_for_load_state(self, *a, **k):
        pass

    async def screenshot(self, path, full_page=False):
        self.shots += 1
        n = self.shots
        png = make_png(800, 600, lambda x, y, n=n: (0, 0, 0)
                       if (x % (25 + n * 11) < 3 or y % 40 < 3)
                       else (255, 255, 255))
        Path(path).write_bytes(png)

    async def close(self):
        pass

    def is_closed(self):
        return False


class FakeContext:
    def __init__(self, page):
        self.page = page
        self.pages = [page]
        self.closed = False

    async def new_page(self):
        return self.page

    async def close(self):
        self.closed = True


class TestGentleAndProfileArgs(unittest.TestCase):
    def test_defaults_gentle_on(self):
        opts = parse()
        self.assertTrue(opts.gentle)
        self.assertFalse(opts.no_persistent)
        self.assertEqual(opts.captcha_attempts, 2)
        A.apply_gentle_preset(opts)
        self.assertGreaterEqual(opts.interval, 5.0)
        self.assertEqual(opts.workers, 1)
        self.assertLessEqual(opts.retries, 2)
        self.assertGreaterEqual(opts.backoff_base, 5.0)
        self.assertEqual(opts.scroll_steps, 3)

    def test_gentle_enforces_over_fast_settings(self):
        opts = parse("--interval", "1.5", "--workers", "3",
                     "--retries", "5", "--backoff-base", "1")
        changes = A.apply_gentle_preset(opts)
        self.assertEqual(opts.interval, A.GENTLE_INTERVAL)
        self.assertEqual(opts.workers, 1)
        self.assertEqual(opts.retries, 2)
        self.assertIn("interval", changes)

    def test_no_gentle_keeps_legacy(self):
        opts = parse("--no-gentle", "--interval", "1.5", "--workers", "2")
        self.assertFalse(opts.gentle)
        A.apply_gentle_preset(opts)
        self.assertEqual(opts.interval, 1.5)
        self.assertEqual(opts.workers, 2)
        self.assertEqual(opts.scroll_steps, 0)

    def test_profile_dir_default_outside_output(self):
        with tempfile.TemporaryDirectory() as d:
            opts = parse("--output-root", d)
            profile = A.resolve_profile_dir(opts)
            self.assertEqual(profile, Path(A.DEFAULT_PROFILE_DIR).resolve())
            self.assertNotIn(Path(d).resolve(), profile.parents)

    def test_profile_dir_custom_and_no_persistent(self):
        with tempfile.TemporaryDirectory() as d:
            custom = str(Path(d) / "prof")
            opts = parse("--output-root", str(Path(d) / "shots"),
                         "--profile-dir", custom)
            self.assertEqual(A.resolve_profile_dir(opts),
                             Path(custom).resolve())
            opts2 = parse("--no-persistent")
            self.assertIsNone(A.resolve_profile_dir(opts2))

    def test_profile_inside_output_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            opts = parse("--output-root", d,
                         "--profile-dir", str(Path(d) / "GT" / "profile"))
            with self.assertRaises(ValueError):
                A.resolve_profile_dir(opts)

    def test_config_gentle_profile_persistent(self):
        opts = parse()
        A.apply_config(opts, {"gentle": False, "persistent": False,
                              "profile_dir": "/tmp/x-prof",
                              "captcha_attempts": 1, "interval": 1.5})
        self.assertFalse(opts.gentle)
        self.assertTrue(opts.no_persistent)
        self.assertEqual(opts.profile_dir, "/tmp/x-prof")
        self.assertEqual(opts.captcha_attempts, 1)


class FakeChromium:
    def __init__(self):
        self.persistent_calls = []
        self.launch_calls = []
        self.context = FakeContext(BlockPage())
        self.browser = types.SimpleNamespace(
            new_context=self._new_context, close=self._close_browser)
        self.browser_closed = False

    async def launch_persistent_context(self, user_data_dir, **kwargs):
        self.persistent_calls.append((user_data_dir, kwargs))
        return self.context

    async def launch(self, **kwargs):
        self.launch_calls.append(kwargs)
        return self.browser

    async def _new_context(self, **kwargs):
        self.new_context_kwargs = kwargs
        return self.context

    async def _close_browser(self):
        self.browser_closed = True


class TestLaunchContext(unittest.TestCase):
    def test_persistent_profile_used(self):
        with tempfile.TemporaryDirectory() as d:
            profile = Path(d) / "profile"
            opts = parse("--output-root", str(Path(d) / "shots"),
                         "--profile-dir", str(profile))
            chromium = FakeChromium()
            pw = types.SimpleNamespace(chromium=chromium)
            context, browser = asyncio.run(A.launch_context(pw, opts))
            self.assertIs(context, chromium.context)
            self.assertIsNone(browser)
            self.assertEqual(len(chromium.persistent_calls), 1)
            used_dir, kwargs = chromium.persistent_calls[0]
            self.assertEqual(used_dir, str(profile.resolve()))
            self.assertTrue(profile.is_dir())
            self.assertEqual(kwargs["locale"], "ja-JP")
            self.assertEqual(chromium.launch_calls, [])

    def test_no_persistent_uses_fresh_context(self):
        opts = parse("--no-persistent")
        chromium = FakeChromium()
        pw = types.SimpleNamespace(chromium=chromium)
        context, browser = asyncio.run(A.launch_context(pw, opts))
        self.assertIsNotNone(browser)
        self.assertEqual(len(chromium.launch_calls), 1)
        self.assertEqual(chromium.persistent_calls, [])


class TestBlockedStop(unittest.TestCase):
    def test_403_without_captcha_stops_immediately(self):
        opts = parse("--no-gentle")
        page = BlockPage(status=403, captcha=False)
        with self.assertRaises(A.BlockedError) as cm:
            asyncio.run(A.goto_checked(page, GRADE_URL, opts))
        self.assertEqual(cm.exception.http_status, 403)
        self.assertFalse(cm.exception.captcha_seen)
        self.assertEqual(len(page.goto_urls), 1)  # 再試行で叩かない
        self.assertEqual(page.reloads, 0)

    def test_captcha_unresolved_stops_after_attempts(self):
        page = BlockPage(status=200, captcha=True)
        with mock.patch.object(builtins, "input", return_value=""):
            with self.assertRaises(A.BlockedError) as cm:
                asyncio.run(A.wait_for_human_captcha(page, attempts=2))
        self.assertTrue(cm.exception.captcha_seen)

    def test_captcha_solved_then_one_reload_and_capture(self):
        with tempfile.TemporaryDirectory() as d:
            opts = parse("--no-gentle", "--interval", "0")
            page = BlockPage(status=200, captcha=True)
            entry = {"filename": "001_engine-1101.png",
                     "url": GRADE_URL + "/engine/1101"}

            def solve():
                page.captcha = False
                return ""
            with mock.patch.object(builtins, "input", side_effect=solve):
                ok = asyncio.run(A.capture_one(page, entry, Path(d), opts))
            self.assertTrue(ok)
            self.assertEqual(page.reloads, 1)
            self.assertTrue((Path(d) / entry["filename"]).exists())
            self.assertFalse(entry["captcha_seen"])

    def test_capture_grade_blocked_midway_keeps_resume_state(self):
        with tempfile.TemporaryDirectory() as d:
            opts = parse("--output-root", d, "--interval", "0",
                         "--retries", "3", "--no-open")
            page = BlockPage(status=200, captcha=False, grade_html=True)
            page.section_status = 429
            ctx = FakeContext(page)
            job = A.GradeJob(model="AE86", grade="GT", url=GRADE_URL)
            result = asyncio.run(A.capture_grade(ctx, job, opts))
            self.assertTrue(result["blocked"])
            self.assertFalse(result["all_ok"])
            self.assertEqual(result["captured"], 0)
            # セクションへのアクセスは1回だけ (再試行・残り実行なし)
            section_gotos = [u for u in page.goto_urls if u != GRADE_URL]
            self.assertEqual(len(section_gotos), 1)
            folder = Path(result["folder"])
            manifest = json.loads(
                (folder / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(manifest["last_blocked"]["http_status"], 429)
            self.assertFalse(manifest["last_blocked"]["captcha_seen"])
            statuses = [s["status"] for s in manifest["sections"]]
            self.assertEqual(statuses.count("blocked"), 1)
            self.assertEqual(statuses.count("pending"), 2)
            report = (folder / "report.txt").read_text(encoding="utf-8")
            self.assertIn("HTTPステータス: 429", report)
            self.assertIn("通常のChrome", report)
            self.assertIn("IP", report)

    def test_grade_page_blocked_writes_diagnostic_outside_folder(self):
        with tempfile.TemporaryDirectory() as d:
            opts = parse("--output-root", d, "--interval", "0", "--no-open")
            page = BlockPage(status=403, captcha=False)
            ctx = FakeContext(page)
            job = A.GradeJob(model="AE86", grade="GT", url=GRADE_URL)
            result = asyncio.run(A.capture_grade(ctx, job, opts))
            self.assertTrue(result["blocked"])
            self.assertEqual(result["blocked_info"]["http_status"], 403)
            diag = Path(d) / "blocked_diagnostic.txt"
            self.assertTrue(diag.exists())
            self.assertIn("通常のChrome", diag.read_text(encoding="utf-8"))
            self.assertFalse((Path(d) / "GT" / "blocked_diagnostic.txt").exists())

    def test_guidance_mentions_ip_and_waiting(self):
        text = "\n".join(A.blocked_guidance(403, False))
        self.assertIn("通常のChrome", text)
        self.assertIn("IP", text)
        self.assertIn("時間を置", text)
        self.assertIn("続きから再開", text)


class TestRunJobsStopsQueue(unittest.TestCase):
    def test_blocked_stops_remaining_queue(self):
        with tempfile.TemporaryDirectory() as d:
            opts = parse("--output-root", str(Path(d) / "shots"),
                         "--profile-dir", str(Path(d) / "profile"),
                         "--interval", "0", "--no-open")
            chromium = FakeChromium()

            class FakePW:
                async def __aenter__(self):
                    return types.SimpleNamespace(chromium=chromium)

                async def __aexit__(self, *a):
                    return False

            fake_module = types.ModuleType("playwright.async_api")
            fake_module.async_playwright = lambda: FakePW()
            calls = []

            async def fake_capture(context, job, opts_):
                calls.append(job.grade)
                return {"folder_name": job.folder_name, "blocked": True,
                        "all_ok": False, "expected": 3, "captured": 0}

            jobs = [A.GradeJob(grade="GT1", url=GRADE_URL),
                    A.GradeJob(grade="GT2", url=GRADE_URL)]
            with mock.patch.dict(sys.modules,
                                 {"playwright.async_api": fake_module}), \
                    mock.patch.object(A, "capture_grade", fake_capture):
                results = asyncio.run(A.run_jobs(jobs, opts))
            self.assertEqual(calls, ["GT1"])  # 2件目は実行しない
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["blocked"])
            self.assertEqual(len(chromium.persistent_calls), 1)
            self.assertTrue(chromium.context.closed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
