#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
amayama 図面カタログ 全画面スクリーンショット自動撮影ツール
=================================================================

やること
---------
1. 指定したグレードページ（例: .../epc/toyota/mark2/JZX90/12345）を開く
2. そのグレード配下のセクションページのリンクを、ページに並んでいる順に集める
3. 1セクション = 1枚、全画面（full_page）で 001, 002, ... と連番保存
4. 保存先フォルダに retention_meta.json（1週間保管の記録）と manifest.csv を作る
5. 途中で reCAPTCHA が出たら止まって、人が解除してから再開（自動突破はしない）
6. 途中で落ちても、もう一度実行すれば続きから撮る

使い方
------
    python amayama_auto.py --grade-url "https://www.amayama.com/en/genuine-catalogs/epc/..." \
        --model "TOYOTA Mark2 JZX90" --grade "JZX90" --price 100

主なオプション
--------------
    --out DIR            保存先の親フォルダ（既定: ~/amayama_shots）
    --folder NAME        グレードごとのフォルダ名（既定: --grade か型式）
    --drive-url URL      スプレッドシートF列のDriveフォルダ（記録用。アップロードは手動）
    --list-only          撮影せず、セクション一覧（sections.csv）だけ作る
    --delay SEC          ページ間の待ち時間（既定: 1.5秒。短くしすぎない）
    --limit N            先頭Nセクションだけ撮る（動作確認用）
    --retention-days N   ローカル保管日数（既定: 7）
    --headless           画面を表示しない（reCAPTCHAが出たら止まります）
    --open/--no-open     終了後に保存フォルダを開く（既定: 開く）

必要なもの: Python 3.9+ / playwright（初回に自動インストールされます）
注意: サイトの利用規約と指示された納期・枚数を守り、人の操作と同じ速さで使ってください。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

JST = timezone(timedelta(hours=9))
EPC_MARK = "/genuine-catalogs/epc/"
CAPTCHA_WORDS = (
    "unusual activity",
    "recaptcha",
    "captcha",
    "are you a robot",
    "not a bot",
    "verify you are human",
    "アクセスが集中",
)


# --------------------------------------------------------------------------- #
# 表示まわり
# --------------------------------------------------------------------------- #
def log(msg: str = "") -> None:
    print(msg, flush=True)


def rule(title: str = "") -> None:
    if title:
        log("\n" + "─" * 62)
        log(f"  {title}")
        log("─" * 62)
    else:
        log("─" * 62)


def now_jst() -> datetime:
    return datetime.now(JST)


def sanitize_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", name or "").strip()
    name = re.sub(r"\s+", " ", name)
    return name[:120] or "grade"


# --------------------------------------------------------------------------- #
# セクション抽出
# --------------------------------------------------------------------------- #
def collect_sections(page, grade_url: str):
    """グレードページ配下のセクションリンクを、表示順（DOM順）で重複なく返す。"""
    base = grade_url.split("#")[0].rstrip("/")
    anchors = page.eval_on_selector_all(
        "a[href]",
        "els => els.map(e => [e.getAttribute('href') || '', (e.textContent || '').replace(/\\s+/g,' ').trim()])",
    )
    seen = set()
    sections = []
    for href, label in anchors:
        if not href or EPC_MARK not in href:
            continue
        full = urljoin(base, href).split("#")[0].rstrip("/")
        if not full.startswith(base + "/"):
            continue
        parts = [p for p in urlparse(full).path.split("/") if p]
        if not parts or not parts[-1].isdigit():
            continue
        if full in seen:
            continue
        seen.add(full)
        group = parts[-2] if len(parts) >= 2 else "section"
        code = parts[-1]
        idx = len(sections) + 1
        sections.append(
            {
                "index": idx,
                "seq": f"{idx:03d}",
                "group": group,
                "code": code,
                "label": label or f"{group} {code}",
                "filename": f"{idx:03d}_{group}-{code}.png",
                "url": full,
            }
        )
    return sections


def captcha_visible(page) -> bool:
    """reCAPTCHA / アクセス制限の画面が出ているか。"""
    try:
        html = page.content().lower()
    except Exception:
        return False
    return any(w in html for w in CAPTCHA_WORDS)


def wait_for_human(page, reason: str) -> None:
    if not captcha_visible(page):
        return
    rule("人の確認が必要です（reCAPTCHA）")
    log(f"  {reason}")
    log("  1. いま開いているブラウザ画面で認証（画像選択など）を済ませてください")
    log("  2. 元のページが表示されたら、この黒い画面に戻って Enter を押してください")
    log("  ※ 自動で突破する仕組みは入れていません。人の操作で解除してください。")
    while captcha_visible(page):
        try:
            input("  認証できたら Enter > ")
        except (EOFError, KeyboardInterrupt):
            log("\n  中断しました。次回もう一度実行すると続きから再開します。")
            sys.exit(130)
        page.wait_for_timeout(800)
    log("  再開します。")


# --------------------------------------------------------------------------- #
# 1ページ撮影
# --------------------------------------------------------------------------- #
LAZY_LOAD_JS = """
async () => {
  await new Promise(resolve => {
    let y = 0;
    const step = () => {
      window.scrollTo(0, y);
      y += Math.max(400, Math.floor(window.innerHeight * 0.8));
      if (y < document.body.scrollHeight) setTimeout(step, 60);
      else { window.scrollTo(0, 0); setTimeout(resolve, 300); }
    };
    step();
  });
}
"""


def grab(page, url: str, out_file: Path, delay: float, retries: int = 2) -> None:
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            wait_for_human(page, f"セクションを開くと確認画面が出ました: {url}")
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            try:
                page.evaluate(LAZY_LOAD_JS)
            except Exception:
                pass
            page.wait_for_timeout(int(delay * 400))
            page.screenshot(path=str(out_file), full_page=True)
            return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            log(f"    再試行 {attempt}/{retries}（{type(exc).__name__}: {exc}）")
            page.wait_for_timeout(1500 * attempt)
    raise RuntimeError(str(last_err))


# --------------------------------------------------------------------------- #
# 後片付け（記録ファイル・フォルダを開く）
# --------------------------------------------------------------------------- #
def write_records(
    folder: Path,
    rows,
    args,
    started_at: datetime,
    finished_at: datetime,
    failed,
) -> None:
    delete_after = (finished_at + timedelta(days=args.retention_days)).strftime("%Y-%m-%d")
    meta = {
        "tool": "amayama_auto.py",
        "version": 1,
        "model": args.model,
        "grade": args.grade,
        "grade_url": args.grade_url,
        "drive_folder": args.drive_url or "",
        "unit_price_yen": args.price,
        "shot_count": len(rows),
        "failed_count": len(failed),
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "retention_days": args.retention_days,
        "delete_after": delete_after,
        "note": "このフォルダは指示どおり最低1週間は手元に保管してください。"
                f"（{delete_after} 以降に削除できます）",
        "files": [
            {"seq": r["seq"], "file": r["filename"], "url": r["url"], "captured_at": r["captured_at"]}
            for r in rows
        ],
    }
    (folder / "retention_meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    with (folder / "manifest.csv").open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["連番", "ファイル名", "グループ", "コード", "セクション名", "URL", "撮影日時"])
        for r in rows:
            writer.writerow(
                [r["seq"], r["filename"], r["group"], r["code"], r["label"], r["url"], r["captured_at"]]
            )

    if failed:
        with (folder / "failed.csv").open("w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            writer.writerow(["連番", "ファイル名", "URL", "エラー"])
            for r in failed:
                writer.writerow([r["seq"], r["filename"], r["url"], r["error"]])


def open_folder(path: Path) -> None:
    try:
        system = platform.system()
        if system == "Windows":
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif system == "Darwin":
            import subprocess

            subprocess.Popen(["open", str(path)])
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(path)])
    except Exception as exc:  # noqa: BLE001
        log(f"  （フォルダを自動で開けませんでした: {exc}）")


# --------------------------------------------------------------------------- #
# メイン
# --------------------------------------------------------------------------- #
def parse_args(argv=None):
    p = argparse.ArgumentParser(
        description="amayama 図面ページの全画面スクリーンショットを1グレード1フォルダで保存します。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--grade-url", required=True, help="グレードページのURL")
    p.add_argument("--model", default="", help="車種・型式（表示用。例: TOYOTA Mark2 JZX90）")
    p.add_argument("--grade", default="", help="グレード名（表示用・フォルダ名）")
    p.add_argument("--out", default=str(Path.home() / "amayama_shots"), help="保存先の親フォルダ")
    p.add_argument("--folder", default="", help="グレードごとのフォルダ名を明示する場合")
    p.add_argument("--drive-url", default="", help="F列のDriveフォルダURL（記録用）")
    p.add_argument("--price", type=int, default=100, help="1グレードあたりの単価（円）")
    p.add_argument("--delay", type=float, default=1.5, help="ページ間の待ち時間（秒）")
    p.add_argument("--limit", type=int, default=0, help="先頭N件だけ撮る（動作確認用）")
    p.add_argument("--retention-days", type=int, default=7, help="ローカル保管日数")
    p.add_argument("--list-only", action="store_true", help="撮影せずセクション一覧だけ作る")
    p.add_argument("--headless", action="store_true", help="画面を表示しない")
    p.add_argument("--no-open", action="store_true", help="終了後にフォルダを開かない")
    return p.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    started = now_jst()

    grade_url = args.grade_url.strip()
    if EPC_MARK not in grade_url:
        log("ERROR: --grade-url には amayama のグレードページURL（/genuine-catalogs/epc/...）を指定してください。")
        return 2

    folder_name = sanitize_name(args.folder or args.grade or args.model or "grade")
    out_dir = Path(args.out).expanduser() / folder_name
    out_dir.mkdir(parents=True, exist_ok=True)

    rule("amayama スクショ自動撮影")
    log(f"  型式      : {args.model or '(未入力)'}")
    log(f"  グレード  : {args.grade or '(未入力)'}")
    log(f"  保存先    : {out_dir}")
    log(f"  単価      : {args.price} 円 / グレード")
    log(f"  保管日数  : {args.retention_days} 日")
    log(f"  開始      : {started.strftime('%Y-%m-%d %H:%M:%S')}")

    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        log("\n  playwright が見つからないためインストールします（初回のみ・数分かかります）")
        import subprocess

        subprocess.check_call([sys.executable, "-m", "pip", "install", "--quiet", "playwright"])
        subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
        from playwright.sync_api import sync_playwright  # noqa: F401

    from playwright.sync_api import sync_playwright

    rows, failed = [], []

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=args.headless, args=["--start-maximized"])
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            locale="ja-JP",
            user_agent=None,
        )
        page = context.new_page()
        page.set_default_timeout(60000)

        log("\n  グレードページを開いています …")
        page.goto(grade_url, wait_until="domcontentloaded")
        wait_for_human(page, "グレードページで確認画面が出ました。認証してから続けます。")
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass

        sections = collect_sections(page, grade_url)
        total = len(sections)
        rule("セクション一覧")
        if not total:
            log("  セクションリンクが見つかりませんでした。")
            log("  URLがグレードページ（図面一覧が並ぶページ）か、reCAPTCHAが出ていないか確認してください。")
            browser.close()
            return 3

        log(f"  合計 {total} セクション（1グレードあたり目安 150〜180 枚）")
        for s in sections[:12]:
            log(f"    {s['seq']}  {s['label'][:44]:<46} {s['group']}-{s['code']}")
        if total > 12:
            log(f"    … 以下 {total - 12} 件（sections.csv に全件出力）")

        with (out_dir.parent / f"sections_{folder_name}.csv").open(
            "w", newline="", encoding="utf-8-sig"
        ) as fh:
            writer = csv.writer(fh)
            writer.writerow(["連番", "ファイル名", "グループ", "コード", "セクション名", "URL"])
            for s in sections:
                writer.writerow([s["seq"], s["filename"], s["group"], s["code"], s["label"], s["url"]])

        if args.list_only:
            log(f"\n  一覧を保存しました: {out_dir.parent / f'sections_{folder_name}.csv'}")
            browser.close()
            return 0

        if args.limit:
            sections = sections[: args.limit]
            log(f"  --limit により先頭 {len(sections)} 件のみ撮影します")

        remaining = [s for s in sections if not (out_dir / s["filename"]).exists()]
        done_before = len(sections) - len(remaining)
        if done_before:
            log(f"\n  撮影済み {done_before} 枚はスキップして、残り {len(remaining)} 枚を撮ります。")

        rule("撮影")
        for i, s in enumerate(remaining, 1):
            target = out_dir / s["filename"]
            log(f"  [{done_before + i:>3}/{len(sections)}] {s['filename']}  {s['label'][:30]}")
            try:
                grab(page, s["url"], target, args.delay)
                rows.append(
                    {
                        **s,
                        "captured_at": now_jst().isoformat(timespec="seconds"),
                    }
                )
            except Exception as exc:  # noqa: BLE001
                log(f"    ! 失敗: {exc}")
                failed.append({**s, "error": str(exc)})
            time.sleep(max(0.2, args.delay))

        browser.close()

    # 既存ファイルも含めて記録を作り直す
    all_rows = []
    for s in sections:
        f = out_dir / s["filename"]
        if f.exists():
            all_rows.append({**s, "captured_at": datetime.fromtimestamp(f.stat().st_mtime, JST).isoformat(timespec="seconds")})

    finished = now_jst()
    write_records(out_dir, all_rows, args, started, finished, failed)

    rule("完了")
    log(f"  保存枚数  : {len(all_rows)} / {len(sections)}")
    if failed:
        log(f"  失敗      : {len(failed)} 件 → {out_dir / 'failed.csv'}（再実行で続きから撮れます）")
    price = args.price
    log(f"  報酬目安  : 1グレード {price} 円")
    if 150 <= len(sections) <= 180:
        log("  枚数      : 目安（150〜180枚）の範囲内です。")
    else:
        log(f"  枚数      : 目安の150〜180枚と差があります（{len(sections)}枚）。指示と違う場合は連絡してください。")
    log(f"  保管期限  : {(finished + timedelta(days=args.retention_days)).strftime('%Y-%m-%d')} まで手元に残す")
    log(f"  記録      : {out_dir / 'retention_meta.json'}")
    log(f"  フォルダ  : {out_dir}")
    if args.drive_url:
        log(f"  Drive格納 : {args.drive_url}（アップロードはブラウザから手動で）")
    log("\n  次の手順: 1グレード1フォルダを崩さずにDriveのF列フォルダへ格納 → 完了フラグ更新 → 納品連絡")

    if not args.no_open:
        open_folder(out_dir)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("\n中断しました。もう一度実行すると続きから再開します。")
        sys.exit(130)
