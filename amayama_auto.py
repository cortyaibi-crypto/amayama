#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
amayama 図面スクショ 鬼強化版 (amayama_auto.py)

現行仕様との互換性:
  - 1グレード = 1フォルダ (~/amayama_shots/<グレード名>/)
  - ファイル名 001_グループ-コード.png 形式
  - retention_meta.json (1週間保管)
  - 途中終了したら再実行で「続きから」(撮影済みは上書きしない)
  - reCAPTCHA は自動突破しない。人が画面で解除して Enter。
  - 既定は穏やかモード (間隔5秒以上・並列1)。実機でロボット判定が
    出たため、速さより「判定されない・止まったら叩き続けない」を優先。
    従来の速さに戻す場合は --no-gentle を明示する。

鬼強化ポイント:
  - 専用ブラウザプロファイル (既定 ~/.amayama-auto/profile) に
    Cookie/セッションを保持。人が一度通したロボット確認やログイン状態が
    次回以降も残る (--profile-dir / --no-persistent で変更可)。
    プロファイルは納品フォルダには混ぜない。
  - 403/429 や解除できないロボット確認では再試行で叩き続けず即停止し、
    理由 (HTTPステータス・判定画面の有無) と切り分け案内を report に残す。
    撮影済みと manifest は保持され、再実行で続きから再開できる。
  - 固定sleep依存を減らし「描画完了待ち」(画像ロード完了・フォント・
    ネットワーク静止・遅延読み込みスクロール) で撮る
    (穏やかモードではスクロール量を減らす)
  - ブロック以外の失敗は指数バックオフ + ジッタで自動再試行
  - 空白/真っ白・極小・重複(ハッシュ)画像を自動検出して再撮影キューへ
  - manifest.json / manifest.csv / 完了レポート(html+txt) を自動生成
  - 複数グレードのキュー連続処理 (CSV/TSV貼り付け/JSON)
  - 並列撮影は設定可能 (既定1。全体の最小間隔は並列でも守る)
  - 納品チェック自動判定、zip化、進捗とETA表示
  - ファイル名サニタイズ / パストラバーサル防止 / URLドメイン検証
  - .bat / .command ランチャーを自分自身から生成可能 (base64埋め込みで
    引用符エスケープ事故を構造的に回避)

標準ライブラリのみで動く部分 (抽出・検証・manifest・キュー解析) と、
撮影時のみ必要な Playwright 部分を分離している。Playwright が無い環境では
初回に自動導入を試みる (--no-bootstrap で無効化)。
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import csv
import hashlib
import html as html_mod
import io
import json
import os
import random
import re
import struct
import subprocess
import sys
import time
import unicodedata
import zipfile
import zlib
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

VERSION = "2.1.0-oni"
DEFAULT_INTERVAL = 1.5          # --no-gentle 時の既定 (現行互換)
GENTLE_INTERVAL = 5.0           # 穏やかモードの最小間隔・秒
DEFAULT_PROFILE_DIR = str(Path.home() / ".amayama-auto" / "profile")
DEFAULT_OUTPUT_ROOT = str(Path.home() / "amayama_shots")  # 現行互換
RETENTION_DAYS = 7
AMAYAMA_HOSTS = ("amayama.com",)  # サブドメインも許可
EPC_MARK = "/genuine-catalogs/epc/"
EPC_HOME = "https://www.amayama.com/en/genuine-catalogs/epc"
HOME_URL = EPC_HOME
MIN_SECTIONS = 10  # これ未満はグレードページではないとみなす (現行互換)
JST = timezone(timedelta(hours=9))
SCRIPT_URL_DEFAULT = "https://cortyaibi-crypto.github.io/amayama/amayama_auto.py"

# ---------------------------------------------------------------------------
# 基本ユーティリティ
# ---------------------------------------------------------------------------

def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_ILLEGAL_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')


def sanitize_component(value: str, fallback: str = "grade", max_len: int = 80) -> str:
    """フォルダ名/ファイル名の1要素を安全化する。

    - パス区切り・制御文字・Windows禁止文字を除去 (トラバーサル防止)
    - 先頭/末尾のドットと空白を除去 (Windowsで消える名前を避ける)
    - Windows予約名 (CON 等) は末尾に _ を付ける
    - 長すぎる名前は切り詰める (拡張子は呼び出し側で付ける前提)
    """
    s = unicodedata.normalize("NFKC", str(value or ""))
    s = _ILLEGAL_CHARS.sub("_", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = s.replace("..", "_")
    if not s:
        s = fallback
    if s.upper() in _WINDOWS_RESERVED:
        s += "_"
    if len(s) > max_len:
        s = s[:max_len].rstrip(" .") or fallback
    return s


def safe_join(root: Path, *parts: str) -> Path:
    """root の外に出るパスを絶対に返さない join。"""
    root_resolved = Path(root).expanduser().resolve()
    candidate = root_resolved
    for part in parts:
        candidate = candidate / sanitize_component(part)
    candidate = candidate.resolve()
    if candidate != root_resolved and root_resolved not in candidate.parents:
        raise ValueError(f"安全でないパスです: {parts!r}")
    return candidate


def make_folder_name(model: str = "", grade: str = "", explicit: str = "") -> str:
    """現行互換のフォルダ名: 明示指定 > グレード名 > 型式。

    現行版は ~/amayama_shots/<グレード名>/ に保存する。明示指定が
    URL (シートのF列Drive URL等) の場合はフォルダ名として使わない。
    """
    explicit = (explicit or "").strip()
    if explicit and not explicit.lower().startswith(("http://", "https://")):
        return sanitize_component(explicit)
    grade = (grade or "").strip()
    model = (model or "").strip()
    if grade:
        return sanitize_component(grade)
    if model:
        return sanitize_component(model)
    return "grade"


def validate_amayama_url(url: str, allow_other_domain: bool = False) -> tuple[bool, str]:
    """URL検証。amayama ドメイン以外は既定で拒否する。"""
    url = (url or "").strip()
    if not url:
        return False, "URLが空です"
    try:
        p = urlparse(url)
    except ValueError:
        return False, "URLとして読めません"
    if p.scheme not in ("http", "https"):
        return False, f"http/https 以外のURLです: {p.scheme or '(なし)'}"
    host = (p.hostname or "").lower()
    if not host:
        return False, "ホスト名がありません"
    if p.username or p.password:
        return False, "認証情報を含むURLは使えません"
    is_amayama = any(host == h or host.endswith("." + h) for h in AMAYAMA_HOSTS)
    if not is_amayama and not allow_other_domain:
        return False, f"amayama以外のドメインです: {host} (--allow-other-domain で許可)"
    return True, ""


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def backoff_delay(attempt: int, base: float = 2.0, cap: float = 60.0,
                  jitter: float = 0.3, rng: random.Random | None = None) -> float:
    """指数バックオフ。attempt は 0 始まり。"""
    delay = min(cap, base * (2 ** max(0, attempt)))
    if jitter > 0:
        r = (rng or random).random()
        delay *= 1.0 + jitter * (r * 2 - 1)
    return max(0.1, delay)


# ---------------------------------------------------------------------------
# PNG 解析 (標準ライブラリのみ): サイズ・空白判定
# ---------------------------------------------------------------------------

@dataclass
class ImageInfo:
    path: str
    bytes: int = 0
    width: int = 0
    height: int = 0
    sha256: str = ""
    nonwhite_ratio: float = 0.0
    unique_sampled: int = 0
    ok: bool = False
    problems: list = field(default_factory=list)


def _png_pixels_sample(data: bytes, max_samples: int = 20000):
    """PNGをデコードして画素を間引きサンプリングする。

    対応: bit depth 8, color type 0/2/3/4/6, interlace なし。
    対応外は None を返す (判定不能として扱い、誤って落とさない)。
    """
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    palette = b""
    idat = bytearray()
    while pos + 8 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        ctype = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _c, _f, interlace = struct.unpack(
                ">IIBBBBB", chunk[:13])
        elif ctype == b"PLTE":
            palette = chunk
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    if width is None or bit_depth != 8 or interlace != 0:
        return None
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color_type)
    if channels is None:
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    stride = width * channels
    if len(raw) < (stride + 1) * height:
        return None
    # 行フィルタ解除 (サンプリング行だけでも全行の復元が必要)
    prev = bytearray(stride)
    rows = []
    offset = 0
    step_y = max(1, height // 200)
    for y in range(height):
        ftype = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if ftype == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pred = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pred) & 0xFF
        elif ftype != 0:
            return None
        prev = line
        if y % step_y == 0:
            rows.append(bytes(line))
    samples = []
    step_x = max(1, width // 200)
    for line in rows:
        for x in range(0, width, step_x):
            i = x * channels
            if color_type == 0:
                v = line[i]
                samples.append((v, v, v))
            elif color_type == 3:
                idx = line[i] * 3
                if idx + 2 < len(palette):
                    samples.append((palette[idx], palette[idx + 1], palette[idx + 2]))
            elif color_type in (2, 6):
                samples.append((line[i], line[i + 1], line[i + 2]))
            elif color_type == 4:
                v = line[i]
                samples.append((v, v, v))
            if len(samples) >= max_samples:
                return width, height, samples
    return width, height, samples


def analyze_png(path: Path, min_bytes: int = 8000, min_width: int = 400,
                min_height: int = 300, blank_threshold: float = 0.001) -> ImageInfo:
    """撮影画像の品質判定: 極小・空白/真っ白を検出する。"""
    info = ImageInfo(path=str(path))
    if not Path(path).exists():
        info.problems.append("missing")
        return info
    data = Path(path).read_bytes()
    info.bytes = len(data)
    info.sha256 = hashlib.sha256(data).hexdigest()
    if info.bytes < min_bytes:
        info.problems.append(f"tiny_bytes({info.bytes}<{min_bytes})")
    parsed = _png_pixels_sample(data)
    if parsed is None:
        # PNGとして読めない/対応外形式。サイズだけ見て判定不能を明示。
        if data[:8] != b"\x89PNG\r\n\x1a\n":
            info.problems.append("not_png")
        else:
            info.problems.append("png_unparsed")
        info.ok = not info.problems
        return info
    width, height, samples = parsed
    info.width, info.height = width, height
    if width < min_width or height < min_height:
        info.problems.append(f"tiny_size({width}x{height})")
    if samples:
        nonwhite = sum(1 for r, g, b in samples if r < 245 or g < 245 or b < 245)
        info.nonwhite_ratio = nonwhite / len(samples)
        info.unique_sampled = len({(r >> 4, g >> 4, b >> 4) for r, g, b in samples})
        # 図面は白黒2色が普通なので「色数」だけでは空白判定しない。
        # 非白画素がほぼ無いときだけ空白とみなす。
        if info.nonwhite_ratio < blank_threshold or info.unique_sampled <= 1:
            info.problems.append(
                f"blank(nonwhite={info.nonwhite_ratio:.4f},unique={info.unique_sampled})")
    info.ok = not info.problems
    return info


# ---------------------------------------------------------------------------
# セクション抽出
# ---------------------------------------------------------------------------

@dataclass
class Section:
    index: int
    url: str
    title: str
    filename: str
    group: str = ""
    code: str = ""

    @property
    def seq(self) -> str:
        return f"{self.index:03d}"

    @property
    def label(self) -> str:
        return self.title


@dataclass
class GradeJob:
    model: str = ""
    grade: str = ""
    url: str = ""
    folder: str = ""
    drive_url: str = ""

    @property
    def folder_name(self) -> str:
        return make_folder_name(self.model, self.grade, self.folder)


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors: list[tuple[str, str]] = []
        self._href = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._text)).strip()
            self.anchors.append((self._href, text))
            self._href = None
            self._text = []


_NAV_WORDS = (
    "login", "sign in", "sign up", "cart", "checkout", "help", "contact",
    "about", "privacy", "terms", "home", "back", "ログイン", "カート",
    "お問い合わせ", "会社概要", "プライバシー", "戻る",
)
_CODE_RE = re.compile(r"\b(\d{2,4}[-_]\d{2,4}[A-Z]?|\d{4,6}[A-Z]?)\b")


def section_filename(index: int, title: str, url: str) -> str:
    """001_グループ-コード.png 形式 (現行互換・厳密)。

    EPC URL .../<catalog_id>/<group>/<code> では group/code をそのまま使う。
    それ以外はタイトル中のコード、最後はURL末尾から生成する。
    """
    parts = [x for x in urlparse(url).path.split("/") if x]
    if EPC_MARK in url and len(parts) >= 2 and parts[-1].isdigit():
        group, code = parts[-2], parts[-1]
        return f"{index:03d}_{sanitize_component(group)}-{sanitize_component(code)}.png"
    title = (title or "").strip()
    group_code = ""
    m = re.match(r"^\s*([0-9A-Za-z]+[-_][0-9A-Za-z]+)\b", title)
    if m:
        group_code = m.group(1)
    else:
        m = _CODE_RE.search(title)
        if m:
            group_code = m.group(1)
    if not group_code:
        tail = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1])
        tail = re.sub(r"\.(html?|php|aspx?)$", "", tail, flags=re.I)
        group_code = tail or title or "section"
    return f"{index:03d}_{sanitize_component(group_code, fallback='section', max_len=90)}.png"


def parts_from_url(url: str) -> dict:
    """/en/genuine-catalogs/epc/<market>/<model>/<chassis>/<catalog_id>[/...] を分解。"""
    parts = [x for x in urlparse(url).path.split("/") if x]
    rest = parts[parts.index("epc") + 1:] if "epc" in parts else []
    out = {"market": "", "model_slug": "", "chassis": "", "catalog_id": ""}
    if len(rest) > 0:
        out["market"] = rest[0]
    if len(rest) > 1:
        out["model_slug"] = rest[1]
    if len(rest) > 2:
        out["chassis"] = rest[2]
    if len(rest) > 3 and rest[3].isdigit():
        out["catalog_id"] = rest[3]
    return out


def grade_code_from_text(text: str, chassis: str) -> str:
    """ページ文字から JZX90-ATPQF のようなグレード記号を拾う。

    車台番号 (数字だけの後半) は除外し、英字を含むものだけ採る。
    """
    if not chassis:
        return ""
    pat = re.compile(re.escape(chassis.upper()) + r"[A-Z0-9]{0,3}-[A-Z0-9]{4,6}", re.I)
    for m in pat.finditer(text or ""):
        code = m.group(0).upper()
        suffix = code.split("-", 1)[1]
        if sum(1 for ch in suffix if ch.isalpha()) >= 3:
            return code
    return ""


def detect_names(url: str, heading: str = "", body_head: str = "",
                 model_arg: str = "", grade_arg: str = "") -> dict:
    """URLとページ見出しから型式・グレード名・フォルダ名を決める (現行互換)。"""
    info = parts_from_url(url)
    market, model_slug = info["market"], info["model_slug"]
    chassis, catalog_id = info["chassis"].upper(), info["catalog_id"]
    maker = market.split("-")[0].upper() if market else ""
    model_text = model_slug.replace("_", " ").replace("-", " ").title() if model_slug else ""
    code = grade_code_from_text(body_head, chassis)
    model = model_arg.strip() or " ".join(
        x for x in (maker, model_text, chassis) if x)
    if grade_arg.strip():
        grade = grade_arg.strip()
    elif code:
        grade = code
    elif heading and re.search(r"[A-Z0-9]{3,}-[A-Z0-9]{3,}", heading.upper()):
        grade = heading.strip().split("\n")[0]
    elif catalog_id:
        grade = f"{chassis}-{catalog_id}" if chassis else catalog_id
    else:
        grade = chassis or model or "grade"
    return {"model": model, "grade": grade,
            "folder": sanitize_component(grade),
            "market": market, "chassis": chassis,
            "catalog_id": catalog_id, "heading": heading}


def extract_sections(html_text: str, base_url: str,
                     link_pattern: str | None = None) -> list[Section]:
    """グレードページHTMLから図面セクションリンクを抽出する。

    現行互換の厳密ルール (EPCページ):
      - href に /genuine-catalogs/epc/ を含む
      - グレードURL配下で、末尾が数字コード
      - group=末尾の1つ前、filename=001_<group>-<code>.png
      - DOM順・重複なし
    EPCで1件も取れない場合だけ、汎用ヒューリスティックに緩める
    (link_pattern 指定時はそれを優先)。
    """
    parser = _AnchorParser()
    try:
        parser.feed(html_text or "")
    except Exception:
        pass
    base = (base_url or "").split("#")[0].split("?")[0].rstrip("/")
    pattern = re.compile(link_pattern) if link_pattern else None

    def build(rows):
        sections = []
        for url, text in rows:
            idx = len(sections) + 1
            parts = [x for x in urlparse(url).path.split("/") if x]
            group = parts[-2] if len(parts) >= 2 else "section"
            code = parts[-1] if parts else ""
            label = text or f"{group} {code}"
            sections.append(Section(
                index=idx, url=url, title=label,
                filename=section_filename(idx, label, url),
                group=group, code=code))
        return sections

    # --- 厳密EPC抽出 ---
    if pattern is None:
        seen, rows = set(), []
        for href, text in parser.anchors:
            if not href or EPC_MARK not in href:
                continue
            full = urljoin(base + "/", href).split("#")[0]
            key = full.split("?")[0].rstrip("/")
            if base and not key.startswith(base + "/"):
                continue
            parts = [x for x in urlparse(key).path.split("/") if x]
            if not parts or not parts[-1].isdigit():
                continue
            if key in seen:
                continue
            seen.add(key)
            rows.append((full, text))
        if rows:
            return build(rows)

    # --- 汎用フォールバック ---
    base_p = urlparse(base_url)
    base_path = base_p.path.rstrip("/")
    candidates, seen = [], set()
    for href, text in parser.anchors:
        if not href or href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        absolute = urljoin(base_url, href)
        p = urlparse(absolute)
        if p.scheme not in ("http", "https"):
            continue
        if (p.hostname or "").lower() != (base_p.hostname or "").lower():
            continue
        normalized = p._replace(fragment="").geturl()
        if normalized.rstrip("/") == (base_url or "").rstrip("/"):
            continue
        if normalized in seen:
            continue
        lowered = f"{text} {p.path}".lower()
        if any(w in lowered for w in _NAV_WORDS) and not _CODE_RE.search(text):
            continue
        if pattern is not None:
            if EPC_MARK in base:
                key = normalized.split("?")[0].rstrip("/")
                parts = [x for x in urlparse(key).path.split("/") if x]
                if not key.startswith(base + "/") or not parts or not parts[-1].isdigit():
                    continue
            if not pattern.search(normalized) and not pattern.search(text):
                continue
            strong = True
        else:
            under = bool(base_path) and p.path.startswith(base_path + "/")
            has_code = bool(_CODE_RE.search(text))
            deeper = len([x for x in p.path.split("/") if x]) > len(
                [x for x in base_path.split("/") if x])
            strong = under or (has_code and deeper)
        seen.add(normalized)
        candidates.append((normalized, text, strong))
    chosen = [(u, t) for u, t, strong in candidates if strong] or \
        [(u, t) for u, t, _s in candidates]
    sections = build(chosen)
    used = {}
    for sec in sections:
        if sec.filename in used:
            sec.filename = f"{sec.filename[:-4]}_{sec.index:03d}.png"
        used[sec.filename] = sec.index
    return sections


# ---------------------------------------------------------------------------
# キュー取込 (CSV / TSV貼り付け / JSON / URL行)
# ---------------------------------------------------------------------------

_HEADER_ALIASES = {
    "model": ("model", "車種", "型式", "車種・型式", "車種/型式", "type"),
    "grade": ("grade", "グレード", "グレード名"),
    "url": ("url", "amayama", "グレードurl", "ページurl", "link", "リンク"),
    "folder": ("folder", "フォルダ名", "保存フォルダ", "保存フォルダ名"),
    "drive_url": ("drive", "driveurl", "f列", "driveフォルダurl", "保存先url",
                  "フォルダ", "格納先"),
}


def _header_key(cell: str) -> str | None:
    c = re.sub(r"[\s　_]", "", (cell or "").strip().lower())
    for key, aliases in _HEADER_ALIASES.items():
        for a in aliases:
            if c == re.sub(r"[\s　_]", "", a.lower()):
                return key
    return None


def _job_from_row(row: list[str], header: list[str | None] | None) -> GradeJob | None:
    cells = [(c or "").strip() for c in row]
    if not any(cells):
        return None
    job = GradeJob()
    if header and any(header):
        for key, value in zip(header, cells):
            if key:
                setattr(job, key, value)
    elif (len(cells) >= 7 or (len(cells) >= 6 and "drive.google" in cells[5].lower())) and not any(
            c.lower().startswith(("http://", "https://")) and EPC_MARK in c
            for c in cells):
        # スプレッドシート貼り付け (現行advancedの列位置):
        # 担当 / 型式 / … / グレード(5列目) / F列Drive(6列目) / 完了(7列目)
        job.model = cells[1]
        job.grade = cells[4]
        if cells[5].lower().startswith(("http://", "https://")):
            job.drive_url = cells[5]
        elif cells[5]:
            job.folder = cells[5]
    else:
        # ヘッダなし: URLらしいセルを特定し、残りを 型式,グレード,フォルダ 順に
        rest = []
        for c in cells:
            if c.lower().startswith(("http://", "https://")) and not job.url:
                if "drive.google" in c.lower():
                    job.drive_url = c
                else:
                    job.url = c
            elif c.lower().startswith(("http://", "https://")) and "drive.google" in c.lower():
                job.drive_url = c
            elif c:
                rest.append(c)
        if rest:
            job.model = rest[0]
        if len(rest) > 1:
            job.grade = rest[1]
        if len(rest) > 2:
            job.folder = rest[2]
    if job.folder and job.folder.lower().startswith(("http://", "https://")):
        if not job.drive_url:
            job.drive_url = job.folder
        job.folder = ""
    if not (job.url or job.model or job.grade):
        return None
    return job


def parse_queue_text(text: str) -> list[GradeJob]:
    """CSV / スプレッドシート貼り付け(TSV) / JSON / URL1行ずつ を自動判別。"""
    text = (text or "").strip().lstrip("\ufeff")
    if not text:
        return []
    if text[0] in "[{":
        data = json.loads(text)
        if isinstance(data, dict):
            data = data.get("jobs") or data.get("queue") or data.get("grades") or [data]
        jobs = []
        for item in data:
            if isinstance(item, str):
                jobs.append(GradeJob(url=item.strip()))
            elif isinstance(item, dict):
                jobs.append(GradeJob(
                    model=str(item.get("model") or item.get("型式") or item.get("車種") or ""),
                    grade=str(item.get("grade") or item.get("グレード") or ""),
                    url=str(item.get("url") or item.get("URL") or ""),
                    folder=str(item.get("folder") or item.get("フォルダ") or ""),
                    drive_url=str(item.get("drive_url") or item.get("drive") or ""),
                ))
        return [j for j in jobs if j.url or j.model or j.grade]

    sample = text.splitlines()[0] if text.splitlines() else ""
    delimiter = "\t" if "\t" in sample else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    rows = [r for r in rows if any((c or "").strip() for c in r)]
    if not rows:
        return []
    header = [_header_key(c) for c in rows[0]]
    if any(header):
        rows = rows[1:]
    else:
        header = None
    jobs = []
    for row in rows:
        job = _job_from_row(row, header)
        if job:
            jobs.append(job)
    return jobs


def load_queue_file(path: Path) -> list[GradeJob]:
    return parse_queue_text(Path(path).read_text(encoding="utf-8-sig"))


# ---------------------------------------------------------------------------
# manifest / retention / 検証 / レポート
# ---------------------------------------------------------------------------

MANIFEST_NAME = "manifest.json"
MANIFEST_CSV_NAME = "manifest.csv"
RETENTION_NAME = "retention_meta.json"
REPORT_HTML_NAME = "report.html"
REPORT_TXT_NAME = "report.txt"


def load_manifest(folder: Path) -> dict | None:
    path = Path(folder) / MANIFEST_NAME
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None
    return None


def save_manifest(folder: Path, manifest: dict) -> None:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    manifest["updated_at"] = now_iso()
    tmp = folder / (MANIFEST_NAME + ".tmp")
    tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, folder / MANIFEST_NAME)
    # CSV版 (スプレッドシートで開けるようBOM付き)
    buf = io.StringIO()
    writer = csv.writer(buf)
    # 先頭7列は現行 manifest.csv と同じ並び・見出し (互換)。後ろに強化列を追加。
    writer.writerow(["連番", "ファイル名", "グループ", "コード", "セクション名",
                     "URL", "撮影日時", "状態", "bytes", "幅", "高さ",
                     "sha256", "試行回数", "問題"])
    for s in manifest.get("sections", []):
        writer.writerow([f"{s.get('index', 0):03d}", s.get("filename"),
                         s.get("group", ""), s.get("code", ""),
                         s.get("title"), s.get("url"),
                         s.get("captured_at") or s.get("updated_at"),
                         s.get("status"), s.get("bytes"), s.get("width"),
                         s.get("height"), s.get("sha256"), s.get("attempts"),
                         ";".join(s.get("problems") or [])])
    (folder / MANIFEST_CSV_NAME).write_text("\ufeff" + buf.getvalue(), encoding="utf-8")


def build_manifest(job: GradeJob, sections: list[Section],
                   existing: dict | None = None) -> dict:
    """既存manifestを引き継ぎつつ、今回のセクション一覧で更新する。"""
    old_by_url = {}
    old_by_name = {}
    if existing:
        for s in existing.get("sections", []):
            if s.get("url"):
                old_by_url[s["url"]] = s
            if s.get("filename"):
                old_by_name[s["filename"]] = s
    entries = []
    for sec in sections:
        old = old_by_url.get(sec.url) or old_by_name.get(sec.filename) or {}
        entries.append({
            "index": sec.index,
            "seq": sec.seq,
            "group": sec.group,
            "code": sec.code,
            "url": sec.url,
            "title": sec.title,
            "label": sec.title,
            "filename": sec.filename,
            "captured_at": old.get("captured_at", ""),
            "status": old.get("status", "pending"),
            "sha256": old.get("sha256", ""),
            "bytes": old.get("bytes", 0),
            "width": old.get("width", 0),
            "height": old.get("height", 0),
            "attempts": old.get("attempts", 0),
            "problems": old.get("problems", []),
            "error": old.get("error", ""),
            "updated_at": old.get("updated_at", ""),
        })
    return {
        "version": VERSION,
        "model": job.model,
        "grade": job.grade,
        "grade_url": job.url,
        "folder": job.folder_name,
        "drive_url": job.drive_url,
        "expected": len(sections),
        "created_at": (existing or {}).get("created_at") or now_iso(),
        "updated_at": now_iso(),
        "sections": entries,
    }


def reconcile_manifest(folder: Path, manifest: dict,
                       quality_kwargs: dict | None = None) -> list[dict]:
    """実ファイルと突き合わせ、再撮影が必要なエントリ一覧を返す。

    - 撮影済みで品質OKのファイルは絶対に上書き対象にしない (再開の要)
    - manifestが無い既存フォルダでも、ファイル名が一致すれば引き継ぐ
    - 空白/極小/欠落は pending に戻して再撮影キューへ
    """
    folder = Path(folder)
    quality_kwargs = quality_kwargs or {}
    pending = []
    for entry in manifest.get("sections", []):
        path = folder / entry["filename"]
        if path.exists():
            info = analyze_png(path, **quality_kwargs)
            entry.update(bytes=info.bytes, width=info.width, height=info.height,
                         sha256=info.sha256, problems=info.problems)
            if info.ok:
                entry["status"] = "done"
                entry["error"] = ""
                continue
            entry["status"] = "needs_retake"
            pending.append(entry)
        else:
            entry["status"] = "pending"
            entry["problems"] = ["missing"]
            pending.append(entry)
    return pending


def find_duplicates(manifest: dict) -> list[list[dict]]:
    by_hash: dict[str, list[dict]] = {}
    for s in manifest.get("sections", []):
        if s.get("status") == "done" and s.get("sha256"):
            by_hash.setdefault(s["sha256"], []).append(s)
    return [group for group in by_hash.values() if len(group) > 1]


def write_retention_meta(folder: Path, job: GradeJob, expected: int,
                         captured: int, completed: bool,
                         price: int = 100, retention_days: int = RETENTION_DAYS,
                         failed_count: int = 0, started_at: str = "",
                         manifest: dict | None = None) -> dict:
    """retention_meta.json。現行フィールドを全て含む上位互換。

    現行: tool/version/model/grade/grade_url/drive_folder/unit_price_yen/
    shot_count/failed_count/started_at/finished_at/retention_days/
    delete_after/note/files[{seq,file,url,captured_at}]
    """
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / RETENTION_NAME
    old = {}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            old = {}
    created = old.get("created_at") or old.get("started_at") or now_iso()
    finished = now_iso() if completed else (old.get("finished_at") or "")
    base = finished or created
    try:
        delete_after_dt = datetime.fromisoformat(base) + timedelta(days=retention_days)
    except ValueError:
        delete_after_dt = datetime.now().astimezone() + timedelta(days=retention_days)
    files = []
    if manifest:
        for e in manifest.get("sections", []):
            if e.get("status") == "done":
                files.append({"seq": f"{e.get('index', 0):03d}",
                              "file": e.get("filename"), "url": e.get("url"),
                              "captured_at": e.get("captured_at") or e.get("updated_at", "")})
    meta = {
        "tool": "amayama_auto.py",
        "version": 2,
        "tool_version": VERSION,
        "model": job.model,
        "grade": job.grade,
        "grade_url": job.url,
        "drive_folder": job.drive_url or "",
        "drive_url": job.drive_url or "",
        "folder": job.folder_name,
        "unit_price_yen": price,
        "expected": expected,
        "captured": captured,
        "shot_count": captured,
        "failed_count": failed_count,
        "created_at": created,
        "started_at": started_at or old.get("started_at") or created,
        "completed_at": finished,
        "finished_at": finished,
        "retention_days": retention_days,
        "retain_days": retention_days,
        "delete_after": delete_after_dt.strftime("%Y-%m-%d"),
        "retain_until": delete_after_dt.isoformat(timespec="seconds"),
        "note": "このフォルダは指示どおり最低1週間は手元に保管してください。"
                f"（{delete_after_dt.strftime('%Y-%m-%d')} 以降に削除できます）",
        "files": files,
    }
    path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def write_sections_csv(output_root: Path, folder_name: str,
                       sections: list[Section]) -> Path:
    """sections_<フォルダ>.csv を保存先の親に作る (現行互換)。"""
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    path = output_root / f"sections_{sanitize_component(folder_name)}.csv"
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["連番", "ファイル名", "グループ", "コード", "セクション名", "URL"])
        for sec in sections:
            writer.writerow([sec.seq, sec.filename, sec.group, sec.code,
                             sec.title, sec.url])
    return path


def write_failed_csv(folder: Path, manifest: dict) -> Path | None:
    """failed.csv (現行互換)。失敗ゼロなら古いファイルを消す。"""
    folder = Path(folder)
    failed = [e for e in manifest.get("sections", []) if e.get("status") != "done"]
    path = folder / "failed.csv"
    if not failed:
        if path.exists():
            path.unlink()
        return None
    with path.open("w", newline="", encoding="utf-8-sig") as fh:
        writer = csv.writer(fh)
        writer.writerow(["連番", "ファイル名", "URL", "エラー"])
        for e in failed:
            writer.writerow([f"{e.get('index', 0):03d}", e.get("filename"),
                             e.get("url"),
                             e.get("error") or ",".join(e.get("problems") or [])])
    return path


def verify_folder(folder: Path, manifest: dict | None = None,
                  expected: int | None = None,
                  quality_kwargs: dict | None = None) -> dict:
    """納品チェック自動判定。"""
    folder = Path(folder)
    manifest = manifest or load_manifest(folder) or {"sections": []}
    if expected is None:
        expected = manifest.get("expected") or len(manifest.get("sections", []))
    pngs = sorted(p for p in folder.glob("*.png")) if folder.exists() else []
    quality_kwargs = quality_kwargs or {}
    bad, hashes = [], {}
    for p in pngs:
        info = analyze_png(p, **quality_kwargs)
        if not info.ok:
            bad.append({"filename": p.name, "problems": info.problems})
        if info.sha256:
            hashes.setdefault(info.sha256, []).append(p.name)
    duplicates = [names for names in hashes.values() if len(names) > 1]
    naming_bad = [p.name for p in pngs if not re.match(r"^\d{3}_.+\.png$", p.name)]
    retention = folder / RETENTION_NAME
    checks = [
        {"name": "枚数が図面一覧と一致", "ok": expected > 0 and len(pngs) >= expected,
         "detail": f"{len(pngs)} / {expected} 枚"},
        {"name": "空白・極小画像なし", "ok": not bad,
         "detail": "なし" if not bad else ", ".join(b["filename"] for b in bad)},
        {"name": "重複画像なし", "ok": not duplicates,
         "detail": "なし" if not duplicates else " / ".join(", ".join(d) for d in duplicates)},
        {"name": "ファイル名形式 001_…png", "ok": not naming_bad,
         "detail": "OK" if not naming_bad else ", ".join(naming_bad)},
        {"name": "retention_meta.json あり", "ok": retention.exists(),
         "detail": "あり" if retention.exists() else "なし"},
        {"name": "manifest あり", "ok": (folder / MANIFEST_NAME).exists(),
         "detail": "あり" if (folder / MANIFEST_NAME).exists() else "なし"},
    ]
    return {
        "folder": str(folder),
        "expected": expected,
        "png_count": len(pngs),
        "bad": bad,
        "duplicates": duplicates,
        "checks": checks,
        "all_ok": all(c["ok"] for c in checks),
        "verified_at": now_iso(),
    }


def write_reports(folder: Path, job: GradeJob, manifest: dict, verify: dict) -> None:
    folder = Path(folder)
    done = sum(1 for s in manifest.get("sections", []) if s.get("status") == "done")
    total = manifest.get("expected", 0)
    lines = [
        f"amayama 図面スクショ 完了レポート ({VERSION})",
        f"型式: {job.model or '-'} / グレード: {job.grade or '-'}",
        f"フォルダ: {job.folder_name}",
        f"URL: {job.url or '-'}",
        f"撮影: {done} / {total} 枚 (PNG実数 {verify['png_count']} 枚)",
        f"判定: {'納品OK' if verify['all_ok'] else '要確認'} ({verify['verified_at']})",
        "",
        "納品チェック:",
    ]
    for c in verify["checks"]:
        lines.append(f"  [{'OK' if c['ok'] else 'NG'}] {c['name']}: {c['detail']}")
    blocked = manifest.get("last_blocked")
    if blocked:
        lines += ["", "ブロックにより停止 (再試行で叩き続けないため即停止しました):",
                  f"  理由: {blocked.get('reason', '')}",
                  f"  HTTPステータス: {blocked.get('http_status') or '不明'}",
                  f"  ロボット判定画面: {'あり' if blocked.get('captcha_seen') else 'なし'}",
                  f"  停止時刻: {blocked.get('at', '')}",
                  "  切り分け・対処:"]
        lines += [f"    - {g}" for g in blocked.get("guidance", [])]
    failed = [s for s in manifest.get("sections", []) if s.get("status") != "done"]
    if failed:
        lines += ["", "未完了セクション (再実行で続きから撮れます):"]
        for s in failed:
            lines.append(f"  {s['filename']} status={s['status']} "
                         f"problems={','.join(s.get('problems') or [])} {s.get('error','')}")
    (folder / REPORT_TXT_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")

    rows = "".join(
        f"<tr><td>{s['index']}</td><td>{html_mod.escape(s['filename'])}</td>"
        f"<td>{html_mod.escape(s.get('title',''))}</td><td>{s.get('status','')}</td>"
        f"<td>{s.get('bytes',0)}</td><td>{html_mod.escape(','.join(s.get('problems') or []))}</td></tr>"
        for s in manifest.get("sections", []))
    check_rows = "".join(
        f"<tr><td>{'OK' if c['ok'] else 'NG'}</td><td>{html_mod.escape(c['name'])}</td>"
        f"<td>{html_mod.escape(str(c['detail']))}</td></tr>" for c in verify["checks"])
    blocked = manifest.get("last_blocked")
    blocked_html = ""
    if blocked:
        guidance = "".join(f"<li>{html_mod.escape(g)}</li>"
                           for g in blocked.get("guidance", []))
        blocked_html = (
            "<h2>ブロックにより停止</h2>"
            f"<p>理由: {html_mod.escape(str(blocked.get('reason', '')))}<br>"
            f"HTTPステータス: {blocked.get('http_status') or '不明'}<br>"
            f"ロボット判定画面: {'あり' if blocked.get('captcha_seen') else 'なし'}<br>"
            f"停止時刻: {html_mod.escape(str(blocked.get('at', '')))}</p>"
            f"<ul>{guidance}</ul>")
    doc = f"""<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8">
<title>完了レポート {html_mod.escape(job.folder_name)}</title>
<style>body{{font-family:system-ui,sans-serif;margin:2rem;line-height:1.6}}
table{{border-collapse:collapse}}td,th{{border:1px solid #ccc;padding:.3rem .6rem}}
.ok{{color:#0a7d2c;font-weight:700}}.ng{{color:#c00;font-weight:700}}</style></head>
<body><h1>amayama 図面スクショ 完了レポート</h1>
<p>型式: {html_mod.escape(job.model or '-')} / グレード: {html_mod.escape(job.grade or '-')}<br>
フォルダ: {html_mod.escape(job.folder_name)}<br>撮影: {done} / {total} 枚<br>
判定: <span class="{'ok' if verify['all_ok'] else 'ng'}">{'納品OK' if verify['all_ok'] else '要確認'}</span>
({html_mod.escape(verify['verified_at'])})</p>
<h2>納品チェック</h2><table>{check_rows}</table>
{blocked_html}
<h2>セクション一覧</h2><table><tr><th>#</th><th>ファイル</th><th>タイトル</th>
<th>状態</th><th>bytes</th><th>問題</th></tr>{rows}</table></body></html>"""
    (folder / REPORT_HTML_NAME).write_text(doc, encoding="utf-8")


def zip_folder(folder: Path, zip_path: Path | None = None) -> Path:
    folder = Path(folder)
    zip_path = Path(zip_path) if zip_path else folder.with_suffix(".zip")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(folder.rglob("*")):
            if p.is_file() and "_failed" not in p.parts and not p.name.endswith(".tmp"):
                z.write(p, arcname=f"{folder.name}/{p.relative_to(folder)}")
    return zip_path


# ---------------------------------------------------------------------------
# 撮影エンジン (Playwright / 非同期)
# ---------------------------------------------------------------------------

class RateLimiter:
    """並列でも全体の最小アクセス間隔を守る。"""

    def __init__(self, interval: float):
        self.interval = max(0.0, interval)
        self._lock = asyncio.Lock()
        self._next_at = 0.0

    async def wait(self):
        if self.interval <= 0:
            return
        async with self._lock:
            now = time.monotonic()
            delay = max(0.0, self._next_at - now)
            self._next_at = max(now, self._next_at) + self.interval
        if delay > 0:
            await asyncio.sleep(delay)


CAPTCHA_HINTS = ("recaptcha", "g-recaptcha", "ロボット", "captcha",
                 "are you a robot", "verify you are human")


def blocked_guidance(http_status: int = 0, captcha_seen: bool = False) -> list[str]:
    """ブロック時の切り分け案内 (回避策ではなく正規の確認手順)。"""
    lines = [
        "まず通常のChromeで amayama を開いてみてください。"
        "そちらでもロボット確認や403が出る場合は、この回線/IP自体が"
        "制限されている可能性が高く、ツールの設定では直せません。",
        "通常のChromeでは開けるのにツールだけ止まる場合は、"
        "ツールが開いたブラウザ画面でロボット確認を手で解除してから"
        "Enterを押してください。解除できた状態は専用プロファイルに残り、"
        "次回以降はそのまま使えます。",
        "解除できない・何度も判定される場合は、短時間に繰り返し実行せず、"
        "数時間〜半日ほど時間を置いてから再実行してください。"
        "叩き続けるほど制限が長引くことがあります。",
        "再実行すれば撮影済みの続きから再開します (撮り直しにはなりません)。",
        "職場・共有回線やVPN経由の場合は、回線管理者や依頼元に"
        "アクセス制限の有無を確認してください。",
    ]
    if http_status == 429:
        lines.insert(0, "HTTP 429 はアクセス過多への制限です。"
                        "時間を置くのが先で、間隔を短くしないでください。")
    elif http_status == 403:
        lines.insert(0, "HTTP 403 はアクセス拒否です。ロボット判定画面が"
                        "無いまま403の場合は、IP単位の制限の可能性が"
                        "あります。")
    if captcha_seen:
        lines.insert(0, "ロボット判定画面が表示されています。"
                        "自動突破はしません。人が解除できた場合だけ進みます。")
    return lines


class BlockedError(RuntimeError):
    """403/429・解除できないロボット確認。再試行せず全体を止める。"""

    def __init__(self, reason: str, http_status: int = 0,
                 captcha_seen: bool = False, url: str = ""):
        super().__init__(reason)
        self.reason = reason
        self.http_status = int(http_status or 0)
        self.captcha_seen = bool(captcha_seen)
        self.url = url

    def to_dict(self) -> dict:
        return {
            "reason": self.reason,
            "http_status": self.http_status,
            "captcha_seen": self.captcha_seen,
            "url": self.url,
            "at": now_iso(),
            "guidance": blocked_guidance(self.http_status, self.captcha_seen),
        }


def print_diagnostic_intro(opts) -> None:
    """開始時の切り分け案内。"""
    profile = resolve_profile_dir(opts)
    print("\n--- ロボット判定の切り分け (開始前に確認) ---")
    print("1. 通常のChromeで amayama が開けるか確認してください。")
    print("   そちらでも判定される場合は回線/IP側の制限の可能性があり、")
    print("   ツール側では直せません。時間を置いてください。")
    print("2. ツールのブラウザでロボット確認が出たら、画面で手で解除して")
    print("   Enterを押してください (自動突破はしません)。")
    if profile is not None:
        print(f"3. 解除できた状態は専用プロファイルに残ります: {profile}")
        print("   (納品フォルダには入らないので、そのまま納品して大丈夫です)")
    else:
        print("3. --no-persistent のため、解除状態は次回に残りません。")
    print("4. 解除できない場合は自動で止まります。繰り返し実行せず、")
    print("   時間を置いてから再実行してください (続きから再開します)。")
    if getattr(opts, "gentle", False):
        print(f"穏やかモード: 間隔{opts.interval}秒・並列{opts.workers}・"
              "スクロール少なめで進みます。")
    print("------------------------------------------")


def resolve_profile_dir(opts) -> Path | None:
    """専用プロファイルの場所。納品フォルダ配下は拒否する。"""
    if getattr(opts, "no_persistent", False):
        return None
    raw = getattr(opts, "profile_dir", "") or DEFAULT_PROFILE_DIR
    profile = Path(raw).expanduser()
    if not profile.is_absolute():
        profile = (Path.cwd() / profile)
    profile = profile.resolve()
    output_root = Path(getattr(opts, "output_root", DEFAULT_OUTPUT_ROOT)
                       ).expanduser()
    if not output_root.is_absolute():
        output_root = Path.cwd() / output_root
    output_root = output_root.resolve()
    if profile == output_root or output_root in profile.parents:
        raise ValueError(
            "ブラウザプロファイルは納品フォルダ配下に置けません: "
            f"{profile} (保存先 {output_root} の外を指定してください)")
    return profile


def apply_gentle_preset(opts) -> dict:
    """穏やかモードの実効値を適用し、変更内容を返す。"""
    changes = {}
    if not getattr(opts, "gentle", False):
        opts.scroll_steps = getattr(opts, "scroll_steps", 0) or 0
        return changes
    if float(opts.interval) < GENTLE_INTERVAL:
        changes["interval"] = (opts.interval, GENTLE_INTERVAL)
        opts.interval = GENTLE_INTERVAL
    if int(opts.workers) != 1:
        changes["workers"] = (opts.workers, 1)
        opts.workers = 1
    if int(opts.retries) > 2:
        changes["retries"] = (opts.retries, 2)
        opts.retries = 2
    if float(opts.backoff_base) < 5.0:
        changes["backoff_base"] = (opts.backoff_base, 5.0)
        opts.backoff_base = 5.0
    opts.scroll_steps = 3
    changes["scroll_steps"] = (0, 3)
    return changes


async def launch_context(pw, opts):
    """(context, browser|None) を返す。既定は永続プロファイル。"""
    launch_args = [] if opts.headless else ["--start-maximized"]
    context_kwargs = dict(
        viewport={"width": opts.viewport_width, "height": opts.viewport_height},
        device_scale_factor=opts.scale,
        locale="ja-JP",
    )
    profile = resolve_profile_dir(opts)
    if profile is not None:
        profile.mkdir(parents=True, exist_ok=True)
        try:
            context = await pw.chromium.launch_persistent_context(
                str(profile), headless=opts.headless, args=launch_args,
                **context_kwargs)
        except Exception as exc:
            raise RuntimeError(
                "専用ブラウザプロファイルを開けませんでした。"
                "前回のツール用ブラウザが開いたままの場合は閉じてから"
                f"再実行してください (プロファイル: {profile})。詳細: {exc}"
            ) from exc
        print(f"専用ブラウザプロファイルを使用します: {profile}")
        return context, None
    browser = await pw.chromium.launch(headless=opts.headless, args=launch_args)
    context = await browser.new_context(**context_kwargs)
    return context, browser


async def page_has_captcha(page) -> bool:
    try:
        content = (await page.content()).lower()
    except Exception:
        return False
    if "g-recaptcha" in content or "recaptcha/api" in content:
        # 通常ページにもスクリプトが含まれる場合があるため、
        # 表示中の iframe / チェックボックスがある時だけ認証中とみなす
        try:
            visible = await page.evaluate(
                """() => {
                  const els = document.querySelectorAll(
                    'iframe[src*=\"recaptcha\"], .g-recaptcha, [class*=\"captcha\"]');
                  return [...els].some(e => {
                    const r = e.getBoundingClientRect();
                    const s = getComputedStyle(e);
                    return r.width > 50 && r.height > 30 &&
                           s.visibility !== 'hidden' && s.display !== 'none';
                  });
                }""")
            if visible:
                return True
        except Exception:
            pass
    words = ("ロボットではない", "are you a robot", "verify you are human",
             "unusual activity", "not a bot", "アクセスが集中", "セキュリティ検証")
    if any(h in content for h in words):
        return True
    return False


async def wait_for_human_captcha(page, label: str = "",
                                 attempts: int = 2,
                                 http_status: int = 0) -> bool:
    """reCAPTCHA は自動突破しない。人が解除して Enter を押すまで待つ。

    解除できないまま attempts 回 Enter されたら、叩き続けず
    BlockedError で安全に止める。解除できたら True。
    """
    if not await page_has_captcha(page):
        return True
    for attempt in range(1, max(0, int(attempts)) + 1):
        print(f"\n⚠ ロボット確認が出ています{(' (' + label + ')') if label else ''}。"
              "ブラウザ画面で認証を済ませてから、ここで Enter を押してください。"
              f" (解除確認 {attempt}/{attempts} 回目)")
        print("  解除できない場合は、そのまま Enter を押すと安全に停止します。"
              "繰り返し実行せず、時間を置いてください。")
        try:
            await asyncio.get_running_loop().run_in_executor(None, input)
        except (EOFError, KeyboardInterrupt) as exc:
            raise BlockedError(
                "ロボット確認を解除できませんでした (入力待ちを中断)",
                http_status=http_status, captcha_seen=True,
                url=getattr(page, "url", "") or "") from exc
        await asyncio.sleep(1.0)
        if not await page_has_captcha(page):
            print("  ロボット確認が解除できました。続けます。")
            return True
    raise BlockedError(
        "ロボット確認を解除できませんでした",
        http_status=http_status, captcha_seen=True,
        url=getattr(page, "url", "") or "")


def _captcha_attempts(opts) -> int:
    """headless では人が解除できないため即停止にする。"""
    if getattr(opts, "headless", False):
        return 0
    return max(0, int(getattr(opts, "captcha_attempts", 2)))


async def goto_checked(page, url: str, opts, label: str = "") -> int:
    """ページを開き、ブロックなら再試行せず BlockedError。

    ロボット確認がある場合だけ人が解除し、解除後に1回だけ再読み込みする。
    判定画面なしの403/429はIP制限の可能性として即停止する。
    """
    response = await page.goto(url, wait_until="domcontentloaded",
                               timeout=opts.timeout * 1000)
    status = response.status if response else 0
    captcha = await page_has_captcha(page)
    if status in (403, 429) and not captcha:
        raise BlockedError(
            f"HTTP {status} (アクセス制限の可能性)",
            http_status=status, captcha_seen=False, url=url)
    if captcha:
        await wait_for_human_captcha(
            page, label or url, attempts=_captcha_attempts(opts),
            http_status=status)
        # 人が解除できた場合だけ、内容を取り直すために1回再読み込み
        reload_fn = getattr(page, "reload", None)
        if reload_fn is not None:
            response = await reload_fn(wait_until="domcontentloaded",
                                       timeout=opts.timeout * 1000)
        else:
            response = await page.goto(url, wait_until="domcontentloaded",
                                       timeout=opts.timeout * 1000)
        status = response.status if response else 0
        captcha = await page_has_captcha(page)
        if status in (403, 429) or captcha:
            raise BlockedError(
                f"ロボット確認の後もアクセスできません (HTTP {status or '不明'})",
                http_status=status, captcha_seen=captcha, url=url)
    if status >= 400:
        raise RuntimeError(f"HTTP {status}")
    return status


async def wait_rendered(page, timeout_ms: int = 15000,
                        scroll_steps: int = 0) -> None:
    """固定sleepではなく描画完了を待つ。

    scroll_steps>0 のときは遅延読み込み用スクロールをその回数までに
    抑える (穏やかモード)。0 は従来どおり下まで順にスクロールする。
    """
    try:
        await page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 8000))
    except Exception:
        pass  # 広告等で静止しないページでも先に進む
    try:
        await page.evaluate(
            """async (arg) => {
              const timeout = arg.timeout;
              const maxSteps = arg.scrollSteps || 0;
              const deadline = Date.now() + timeout;
              // 遅延読み込み対策: 下までスクロールして戻る
              // (穏やかモードでは回数を抑え、数か所だけ見る)
              const h = document.body ? document.body.scrollHeight : 0;
              if (maxSteps > 0) {
                for (let i = 1; i <= maxSteps; i++) {
                  scrollTo(0, Math.floor(h * i / maxSteps));
                  await new Promise(r => setTimeout(r, 120));
                  if (Date.now() > deadline) break;
                }
              } else {
                for (let y = 0; y < h; y += Math.max(400, innerHeight)) {
                  scrollTo(0, y);
                  await new Promise(r => setTimeout(r, 60));
                  if (Date.now() > deadline) break;
                }
              }
              scrollTo(0, 0);
              if (document.fonts && document.fonts.ready) {
                await Promise.race([document.fonts.ready,
                  new Promise(r => setTimeout(r, 2000))]);
              }
              const imgs = [...document.images].filter(i => !i.complete);
              await Promise.race([
                Promise.all(imgs.map(i => new Promise(r => {
                  i.addEventListener('load', r, {once: true});
                  i.addEventListener('error', r, {once: true});
                }))),
                new Promise(r => setTimeout(r, Math.max(0, deadline - Date.now())))
              ]);
            }""", {"timeout": timeout_ms, "scrollSteps": int(scroll_steps or 0)})
    except Exception:
        pass
    await asyncio.sleep(0.25)  # 最後の描画の落ち着きだけ短く待つ


async def capture_one(page, entry: dict, folder: Path, opts) -> bool:
    """1セクション撮影。成功で True。品質NGは再撮影キュー行き (False)。"""
    tmp_path = folder / (entry["filename"] + ".tmp.png")
    final_path = folder / entry["filename"]
    try:
        status = await goto_checked(page, entry["url"], opts,
                                    label=entry["filename"])
    except BlockedError as exc:
        entry.update(http_status=exc.http_status,
                     captcha_seen=exc.captcha_seen, updated_at=now_iso())
        raise
    entry.update(http_status=status, captcha_seen=False,
                 updated_at=now_iso())
    await wait_rendered(page, timeout_ms=opts.timeout * 1000,
                        scroll_steps=getattr(opts, "scroll_steps", 0))
    if opts.hide_banners:
        try:
            await page.evaluate(
                """() => {
                  document.querySelectorAll(
                    '[id*=\"cookie\" i],[class*=\"cookie\" i],' +
                    '[id*=\"consent\" i],[class*=\"consent\" i]'
                  ).forEach(e => { e.style.display = 'none'; });
                }""")
        except Exception:
            pass
    await page.screenshot(path=str(tmp_path), full_page=True)
    info = analyze_png(tmp_path, min_bytes=opts.min_bytes,
                       min_width=opts.min_width, min_height=opts.min_height)
    entry.update(bytes=info.bytes, width=info.width, height=info.height,
                 sha256=info.sha256, problems=info.problems,
                 updated_at=now_iso())
    if not info.ok:
        # 悪い画像は納品フォルダに残さず退避し、再撮影対象にする
        failed_dir = folder / "_failed"
        failed_dir.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%H%M%S")
        os.replace(tmp_path, failed_dir / f"{entry['filename']}.{stamp}.png")
        entry["status"] = "needs_retake"
        entry["error"] = "品質NG: " + ",".join(info.problems)
        return False
    os.replace(tmp_path, final_path)  # 原子的置換 (途中終了で壊れない)
    entry["captured_at"] = now_iso()
    entry["status"] = "done"
    entry["error"] = ""
    return True


async def _page_heading_and_body(page):
    heading, body = "", ""
    try:
        heading = await page.evaluate(
            "() => { const h = document.querySelector('h1,h2');"
            " return h ? h.innerText.split('\\n')[0].trim() : ''; }") or ""
    except Exception:
        pass
    try:
        body = await page.evaluate(
            "() => document.body ? document.body.innerText.slice(0, 6000) : ''") or ""
    except Exception:
        pass
    return heading, body


def write_blocked_diagnostic(output_root: Path, job: GradeJob,
                             exc: BlockedError) -> dict:
    """セクション取得前に止まった場合の診断を保存先直下に残す。

    納品フォルダ (1グレード1フォルダ) には混ぜない。
    """
    output_root = Path(output_root)
    output_root.mkdir(parents=True, exist_ok=True)
    info = exc.to_dict()
    info.update(folder_name=job.folder_name, grade_url=job.url or exc.url)
    json_path = output_root / "blocked_diagnostic.json"
    txt_path = output_root / "blocked_diagnostic.txt"
    json_path.write_text(json.dumps(info, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    lines = [
        "amayama ブロック診断 (再試行で叩き続けないため即停止しました)",
        f"グレード/フォルダ: {job.folder_name}",
        f"URL: {job.url or exc.url or '-'}",
        f"理由: {info['reason']}",
        f"HTTPステータス: {info['http_status'] or '不明'}",
        f"ロボット判定画面: {'あり' if info['captcha_seen'] else 'なし'}",
        f"停止時刻: {info['at']}",
        "",
        "切り分け・対処:",
    ] + [f"  - {g}" for g in info["guidance"]]
    txt_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"info": info, "json": str(json_path), "txt": str(txt_path)}


def print_blocked(exc: BlockedError) -> None:
    print(f"\n⛔ ブロックのため停止しました: {exc.reason}")
    print(f"   HTTPステータス: {exc.http_status or '不明'} / "
          f"ロボット判定画面: {'あり' if exc.captcha_seen else 'なし'}")
    for g in blocked_guidance(exc.http_status, exc.captcha_seen):
        print(f"   - {g}")


async def capture_grade(context, job: GradeJob, opts) -> dict:
    """1グレード分: セクション取得 → 未撮影だけ撮影 → 検証・レポート。"""
    folder = safe_join(Path(opts.output_root), job.folder_name)
    folder.mkdir(parents=True, exist_ok=True)
    started_at = now_iso()
    page = await context.new_page()
    manifest = None
    blocked_info = None
    try:
        sections = None
        if job.url:
            ok, reason = validate_amayama_url(job.url, opts.allow_other_domain)
            if not ok:
                raise ValueError(f"URL検証NG: {reason}")
            if EPC_MARK not in job.url and not opts.allow_other_domain:
                raise ValueError(
                    "amayamaのグレードページURL"
                    "（/genuine-catalogs/epc/...）を指定してください")
            print(f"\n▶ {job.folder_name}: グレードページを開きます")
            await goto_checked(page, job.url, opts, label="グレードページ")
            await wait_rendered(page, timeout_ms=opts.timeout * 1000,
                                scroll_steps=getattr(opts, "scroll_steps", 0))
            sections = extract_sections(await page.content(), page.url,
                                        opts.link_pattern or None)
        else:
            print(f"\n▶ かんたんモード: ブラウザで 車種 → 型式 → グレード を"
                  "選んで図面一覧を開いてください。")
            print("  URLのコピペは不要です。型式・グレード名は自動で読み取ります。")
            try:
                response = await page.goto(
                    EPC_HOME, wait_until="domcontentloaded",
                    timeout=opts.timeout * 1000)
                status = response.status if response else 0
                if status in (403, 429) or await page_has_captcha(page):
                    print(f"  ⚠ 最初のページでロボット判定/制限が出ています"
                          f" (HTTP {status or '不明'})。ブラウザ画面で"
                          "手で解除できるか試してください。解除できない場合は"
                          "通常のChromeでも開けるか確認し、時間を置いて"
                          "ください (IP制限の可能性)。")
            except Exception as exc:
                print(f"  （最初のページを開けませんでした: {exc}）")
            while True:
                print("図面一覧が開いたら、ここで Enter を押してください。")
                await asyncio.get_running_loop().run_in_executor(None, input)
                # 別タブで開かれた場合も拾う
                pages = [pg for pg in context.pages if not pg.is_closed()]
                epc_pages = [pg for pg in pages if EPC_MARK in (pg.url or "")]
                if epc_pages:
                    page = epc_pages[-1]
                url = (page.url or "").split("#")[0]
                if EPC_MARK not in url:
                    print("  まだamayamaのカタログページではないようです。"
                          "車種 → 型式 → グレード と進んでから、もう一度Enterを押してください。")
                    continue
                await wait_for_human_captcha(
                    page, "グレードページ",
                    attempts=_captcha_attempts(opts))
                await wait_rendered(page, timeout_ms=opts.timeout * 1000,
                                    scroll_steps=getattr(opts, "scroll_steps", 0))
                sections = extract_sections(await page.content(), url,
                                            opts.link_pattern or None)
                if len(sections) < MIN_SECTIONS:
                    print(f"  このページの図面リンクは {len(sections)} 件でした。"
                          "図面一覧が並ぶグレードページを開いてから、もう一度Enterを押してください。")
                    continue
                job.url = url
                break

        if not sections:
            raise RuntimeError(
                "図面のリンクが見つかりません。型式一覧ではなく、"
                "車種 → 型式 → グレード と進んで図面が並ぶページを開いてください。")

        # 型式・グレード名の自動読取 (未指定分だけ)
        if not job.model or not job.grade:
            heading, body = await _page_heading_and_body(page)
            names = detect_names(job.url or page.url, heading, body,
                                 job.model, job.grade)
            job.model = job.model or names["model"]
            job.grade = job.grade or names["grade"]
            folder = safe_join(Path(opts.output_root), job.folder_name)
            folder.mkdir(parents=True, exist_ok=True)
        print(f"  型式: {job.model or '(未取得)'} / グレード: {job.grade or '(未取得)'}")
        print(f"  セクション {len(sections)} 件を検出"
              f"（目安150〜180枚） / 保存先: {folder}")
        write_sections_csv(Path(opts.output_root), job.folder_name, sections)

        if opts.list_only:
            print(f"  一覧を保存しました: sections_{job.folder_name}.csv")
            return {"folder": str(folder), "folder_name": job.folder_name,
                    "expected": len(sections), "captured": 0,
                    "all_ok": True, "list_only": True}
        if opts.limit:
            sections = sections[:opts.limit]
            print(f"  --limit により先頭 {len(sections)} 件のみ撮影します")

        manifest = build_manifest(job, sections, load_manifest(folder))
        quality = dict(min_bytes=opts.min_bytes, min_width=opts.min_width,
                       min_height=opts.min_height)
        pending = reconcile_manifest(folder, manifest, quality)
        already = len(sections) - len(pending)
        if already:
            print(f"  撮影済み {already} 件はそのまま使います (続きから再開)")
        save_manifest(folder, manifest)

        limiter = RateLimiter(opts.interval)
        semaphore = asyncio.Semaphore(max(1, opts.workers))
        blocked_event = asyncio.Event()
        started = time.monotonic()
        done_count = already
        total = len(sections)

        async def worker(entry: dict):
            nonlocal done_count, blocked_info
            async with semaphore:
                if blocked_event.is_set():
                    return  # 未実施のまま残し、再実行で続きから
                work_page = page if opts.workers == 1 else await context.new_page()
                try:
                    for attempt in range(opts.retries + 1):
                        if blocked_event.is_set():
                            return
                        entry["attempts"] = entry.get("attempts", 0) + 1
                        try:
                            await limiter.wait()
                            ok = await capture_one(work_page, entry, folder, opts)
                            if ok:
                                done_count += 1
                                elapsed = time.monotonic() - started
                                rate = max(1, done_count - already)
                                eta = elapsed / rate * max(0, total - done_count)
                                print(f"  [{done_count}/{total}] {entry['filename']} "
                                      f"OK (残り目安 {eta:.0f}秒)")
                                save_manifest(folder, manifest)
                                return
                            raise RuntimeError(entry.get("error") or "品質NG")
                        except BlockedError as exc:
                            # 403/429・解除不可の判定では再試行しない。
                            # 残りも止め、manifest/reportに理由を残す。
                            blocked_info = exc.to_dict()
                            blocked_event.set()
                            entry["status"] = "blocked"
                            entry["error"] = str(exc)[:300]
                            entry["http_status"] = exc.http_status
                            entry["captcha_seen"] = exc.captcha_seen
                            manifest["last_blocked"] = blocked_info
                            save_manifest(folder, manifest)
                            print_blocked(exc)
                            return
                        except Exception as exc:  # noqa: BLE001 - 再試行して記録
                            entry["error"] = str(exc)[:300]
                            if attempt >= opts.retries:
                                entry["status"] = (
                                    "needs_retake" if entry.get("problems")
                                    else "failed")
                                print(f"  [{entry['index']}/{total}] "
                                      f"{entry['filename']} 失敗: {exc}")
                                save_manifest(folder, manifest)
                                return
                            delay = backoff_delay(attempt, base=opts.backoff_base)
                            print(f"  再試行 {attempt + 1}/{opts.retries}: "
                                  f"{entry['filename']} ({exc}) {delay:.1f}秒待機")
                            await asyncio.sleep(delay)
                finally:
                    if work_page is not page:
                        await work_page.close()

        await asyncio.gather(*(worker(e) for e in pending))

        # 重複検出: 同一ハッシュが複数あれば1回だけ再撮影を試み、
        # それでも同じなら「本当に同じ図面」として記録して受け入れる。
        dup_groups = find_duplicates(manifest)
        if dup_groups and not opts.no_retake_duplicates and not blocked_event.is_set():
            retake = [e for group in dup_groups for e in group[1:]]
            print(f"  重複の疑い {len(retake)} 件を再撮影します")
            for entry in retake:
                entry["status"] = "needs_retake"
                entry["problems"] = ["duplicate_suspect"]
            await asyncio.gather(*(worker(e) for e in retake))
            still = find_duplicates(manifest)
            for group in still:
                for e in group:
                    if "duplicate_confirmed" not in (e.get("problems") or []):
                        e.setdefault("problems", []).append("duplicate_confirmed")

        captured = sum(1 for s in manifest["sections"] if s["status"] == "done")
        if blocked_info:
            manifest["last_blocked"] = blocked_info
        elif captured == len(sections):
            manifest.pop("last_blocked", None)
        save_manifest(folder, manifest)
        write_retention_meta(
            folder, job, len(sections), captured,
            completed=(captured == len(sections)),
            price=opts.price, retention_days=opts.retention_days,
            failed_count=len(sections) - captured,
            started_at=started_at, manifest=manifest)
        write_failed_csv(folder, manifest)
        verify = verify_folder(folder, manifest, quality_kwargs=quality)
        write_reports(folder, job, manifest, verify)
        result = {"folder": str(folder), "folder_name": job.folder_name,
                  "expected": len(sections), "captured": captured,
                  "all_ok": verify["all_ok"] and not blocked_info,
                  "verify": verify, "blocked": bool(blocked_info)}
        if blocked_info:
            result["blocked_info"] = blocked_info
            result["error"] = blocked_info["reason"]
        if opts.zip and not blocked_info:
            result["zip"] = str(zip_folder(folder))
            print(f"  zip: {result['zip']}")
        elif opts.zip and blocked_info:
            print("  ブロック停止のためzip化はしません (未完了のため)。")
        if blocked_info:
            print(f"  ブロック停止: {captured}/{len(sections)} 枚まで撮影済み。"
                  "時間を置いて再実行すると続きから撮ります。")
        else:
            print(f"  完了: {captured}/{len(sections)} 枚 "
                  f"({'納品OK' if verify['all_ok'] else '要確認: report.txt 参照'})")
        print(f"  フォルダ: {folder}")
        return result
    except BlockedError as exc:
        # セクション取得前に止まった場合。診断を残して安全に終了する。
        diag = write_blocked_diagnostic(Path(opts.output_root), job, exc)
        print_blocked(exc)
        print(f"  診断: {diag['txt']}")
        return {"folder": str(Path(opts.output_root)),
                "folder_name": job.folder_name, "expected": 0, "captured": 0,
                "all_ok": False, "blocked": True,
                "blocked_info": diag["info"], "error": exc.reason,
                "diagnostic": diag}
    finally:
        await page.close()


async def run_jobs(jobs: list[GradeJob], opts) -> list[dict]:
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        if opts.no_bootstrap:
            raise RuntimeError("Playwright がありません。"
                               "pip install playwright && playwright install chromium")
        bootstrap_playwright()
        from playwright.async_api import async_playwright

    apply_gentle_preset(opts)
    print_diagnostic_intro(opts)
    results = []
    async with async_playwright() as pw:
        context, browser = await launch_context(pw, opts)
        try:
            for i, job in enumerate(jobs, start=1):
                if len(jobs) > 1:
                    print(f"\n=== キュー {i}/{len(jobs)} ===")
                try:
                    result = await capture_grade(context, job, opts)
                    results.append(result)
                    if result.get("blocked"):
                        print("ブロックのため、残りのキューは実行せず停止します。"
                              "時間を置いて再実行してください。")
                        break
                except BlockedError as exc:
                    print_blocked(exc)
                    results.append({"folder_name": job.folder_name,
                                    "error": exc.reason, "all_ok": False,
                                    "blocked": True,
                                    "blocked_info": exc.to_dict(),
                                    "expected": 0, "captured": 0})
                    break
                except Exception as exc:  # noqa: BLE001 - 次のグレードへ進む
                    print(f"✗ {job.folder_name}: {exc}")
                    results.append({"folder_name": job.folder_name,
                                    "error": str(exc), "all_ok": False,
                                    "expected": 0, "captured": 0})
        finally:
            await context.close()
            if browser is not None:
                await browser.close()
    return results


def bootstrap_playwright() -> None:
    """初回だけ Playwright + Chromium を自動導入する (現行仕様を継承)。"""
    print("初回準備: Playwright を導入します (数分かかります)…")
    attempts = [
        [sys.executable, "-m", "pip", "install", "--quiet", "playwright"],
        [sys.executable, "-m", "pip", "install", "--quiet", "--user", "playwright"],
        [sys.executable, "-m", "pip", "install", "--quiet",
         "--break-system-packages", "playwright"],
    ]
    last = None
    for cmd in attempts:
        try:
            subprocess.check_call(cmd)
            last = None
            break
        except subprocess.CalledProcessError as exc:
            last = exc
    if last is not None:
        raise last
    subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
    print("準備完了。再実行します…")
    os.execv(sys.executable, [sys.executable] + sys.argv)


# ---------------------------------------------------------------------------
# ランチャー生成 (.bat / .command)
# 設定もPython本体も base64 で埋め込むため、引用符・日本語・特殊文字で
# 壊れる余地を構造的に無くす。
# ---------------------------------------------------------------------------

def config_to_b64(config: dict) -> str:
    raw = json.dumps(config, ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def config_from_b64(text: str) -> dict:
    return json.loads(base64.b64decode(text.encode("ascii")).decode("utf-8"))


def _b64_chunks(data: bytes, width: int = 1000) -> list[str]:
    encoded = base64.b64encode(data).decode("ascii")
    return [encoded[i:i + width] for i in range(0, len(encoded), width)]


def make_bat_launcher(python_source: bytes, config: dict) -> str:
    """Windows用ランチャー。

    現行方式 (Pagesから最新 amayama_auto.py を取得) を維持しつつ、
    取得できない/古い場合は埋め込み版にフォールバックする。
    設定は base64 渡しなので引用符・日本語で壊れない。
    """
    script_url = config.get("script_url") or SCRIPT_URL_DEFAULT
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        "setlocal",
        "title amayama auto capture",
        "rem amayama 図面スクショ 鬼強化版ランチャー (自動生成)",
        'set "WORK=%USERPROFILE%\\amayama-auto"',
        f'set "SCRIPT_URL={script_url}"',
        'if not exist "%WORK%" mkdir "%WORK%" >nul 2>nul',
        'cd /d "%WORK%"',
        'set "PY="',
        'python -c "import sys; sys.exit(0)" >nul 2>nul && set "PY=python"',
        'if not defined PY py -3 -c "import sys; sys.exit(0)" >nul 2>nul && set "PY=py -3"',
        "if not defined PY (",
        "  echo Python was not found. Trying automatic install with winget ...",
        "  where winget >nul 2>nul",
        "  if errorlevel 1 (",
        "    echo Install Python from https://www.python.org/downloads/ and run this file again.",
        '    start "" "https://www.python.org/downloads/"',
        "    pause & exit /b 1",
        "  )",
        "  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements",
        '  set "PATH=%PATH%;%LOCALAPPDATA%\\Programs\\Python\\Python312;%LOCALAPPDATA%\\Programs\\Python\\Python312\\Scripts"',
        '  set "PY=python"',
        ")",
        'if exist "%WORK%\\.installed" goto GETSCRIPT',
        "echo [1/2] First-time setup (may take a few minutes)...",
        "%PY% -m pip install --quiet --upgrade pip",
        "%PY% -m pip install --quiet playwright",
        "%PY% -m playwright install chromium",
        '> "%WORK%\\.installed" echo ok',
        ":GETSCRIPT",
        "echo [2/2] Getting the capture script ...",
        'set "PYFILE=%WORK%\\amayama_auto.py"',
        "powershell -NoProfile -ExecutionPolicy Bypass -Command \"try { Invoke-WebRequest -UseBasicParsing -Uri '%SCRIPT_URL%' -OutFile '%WORK%\\amayama_auto_latest.py' } catch { exit 1 }\"",
        'set "GOT_LATEST="',
        'if exist "%WORK%\\amayama_auto_latest.py" findstr /C:"config-b64" "%WORK%\\amayama_auto_latest.py" >nul 2>nul && copy /Y "%WORK%\\amayama_auto_latest.py" "%PYFILE%" >nul && set "GOT_LATEST=1"',
        'if defined GOT_LATEST goto RUN',
        "echo Download failed. Using the embedded copy ...",
        'set "B64FILE=%WORK%\\amayama_auto.py.b64"',
        'del "%B64FILE%" 2>nul',
    ]
    for chunk in _b64_chunks(python_source):
        lines.append(f'>>"%B64FILE%" echo {chunk}')
    lines += [
        'certutil -decode "%B64FILE%" "%PYFILE%" >nul',
        "if errorlevel 1 (echo Failed to extract the embedded script. & pause & exit /b 1)",
        ":RUN",
        f'%PY% "%PYFILE%" --config-b64 {config_to_b64(config)} %*',
        "set RC=%ERRORLEVEL%",
        'if not "%RC%"=="0" (echo. & echo Exit code %RC% - check the messages above. Run again to resume.)',
        "pause",
        "exit /b %RC%",
        "",
    ]
    return "\r\n".join(lines)


def make_command_launcher(python_source: bytes, config: dict) -> str:
    """Mac用ランチャー (最新取得 + 埋め込みフォールバック)。"""
    script_url = config.get("script_url") or SCRIPT_URL_DEFAULT
    chunks = "\n".join(_b64_chunks(python_source))
    return f"""#!/bin/bash
# amayama 図面スクショ 鬼強化版ランチャー (自動生成)
set -u
WORK="$HOME/amayama-auto"
SCRIPT_URL="{script_url}"
mkdir -p "$WORK"
cd "$WORK" || exit 1
if ! command -v python3 >/dev/null 2>&1; then
  echo "Python3 が見つかりません。案内ページを開きます。"
  open "https://www.python.org/downloads/macos/" || true
  read -r -p "インストール後、Enterで続行 / Ctrl+Cで終了 > " _
fi
if [ ! -f "$WORK/.installed" ]; then
  echo "[準備 1/2] はじめての準備をしています（数分かかります）..."
  python3 -m pip install --quiet --upgrade pip 2>/dev/null || true
  python3 -m pip install --quiet playwright || python3 -m pip install --quiet --user playwright || python3 -m pip install --quiet --break-system-packages playwright
  python3 -m playwright install chromium
  : > "$WORK/.installed"
fi
echo "[準備 2/2] 撮影ツールを取得しています..."
PYFILE="$WORK/amayama_auto.py"
GOT_LATEST=""
if curl -fsSL "$SCRIPT_URL" -o "$WORK/amayama_auto_latest.py" 2>/dev/null && grep -q "config-b64" "$WORK/amayama_auto_latest.py"; then
  cp "$WORK/amayama_auto_latest.py" "$PYFILE"
  GOT_LATEST=1
fi
if [ -z "$GOT_LATEST" ]; then
  echo "取得できなかったため、埋め込み版を使います..."
  cat > "$WORK/amayama_auto.py.b64" <<'AMAYAMA_B64'
{chunks}
AMAYAMA_B64
  base64 -D -i "$WORK/amayama_auto.py.b64" -o "$PYFILE" 2>/dev/null || base64 -d "$WORK/amayama_auto.py.b64" > "$PYFILE"
fi
python3 "$PYFILE" --config-b64 {config_to_b64(config)} "$@"
RC=$?
echo ""
if [ "$RC" -ne 0 ]; then echo "終了コード $RC。再実行すると続きから撮ります。"; fi
read -r -p "Enterで閉じます > " _
exit $RC
"""


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="amayama 図面スクショ 鬼強化版")
    p.add_argument("--grade-url", default="", help="グレードページURL (空ならブラウザで選ぶ)")
    p.add_argument("--model", default="", help="車種・型式")
    p.add_argument("--grade", default="", help="グレード名")
    p.add_argument("--folder", default="", help="保存フォルダ名 (空ならグレード名)")
    p.add_argument("--drive-url", default="", help="Drive保存先URL (記録用)")
    p.add_argument("--queue", default="", help="キューCSV/TSV/JSONファイル")
    p.add_argument("--queue-text", default="", help="キュー文字列 (CSV/TSV/JSON貼り付け)")
    p.add_argument("--config", default="", help="設定JSONファイル")
    p.add_argument("--config-b64", default="", help="設定JSONのbase64 (ランチャー用)")
    p.add_argument("--output-root", "--out", dest="output_root",
                   default=DEFAULT_OUTPUT_ROOT, help="保存先の親フォルダ (既定 ~/amayama_shots)")
    p.add_argument("--interval", "--delay", dest="interval", type=float,
                   default=DEFAULT_INTERVAL,
                   help="ページ間の待ち時間・秒 (穏やかモード既定では最低5秒)")
    p.add_argument("--workers", type=int, default=1,
                   help="並列タブ数 (既定1=安全側。最大3。穏やかモードでは1固定)")
    p.add_argument("--gentle", action=argparse.BooleanOptionalAction,
                   default=True,
                   help="穏やかモード (既定ON: 間隔5秒以上・並列1・"
                        "再試行少なめ・スクロール少なめ)。--no-gentleで従来動作")
    p.add_argument("--profile-dir", default="",
                   help="専用ブラウザプロファイルの場所 "
                        f"(既定 {DEFAULT_PROFILE_DIR}。納品フォルダ配下は不可)")
    p.add_argument("--no-persistent", action="store_true",
                   help="プロファイルを保持しない (解除状態が次回に残らない)")
    p.add_argument("--captcha-attempts", type=int, default=2,
                   help="ロボット確認の解除確認回数 (超えたら安全に停止)")
    p.add_argument("--retries", type=int, default=3,
                   help="ブロック以外の失敗の再試行回数 (穏やかモードでは最大2)")
    p.add_argument("--backoff-base", type=float, default=2.0,
                   help="再試行間隔の基準秒 (穏やかモードでは最低5秒)")
    p.add_argument("--timeout", type=int, default=45, help="ページ読み込みタイムアウト秒")
    p.add_argument("--scroll-steps", type=int, default=0,
                   help="描画待ちスクロール回数の上限 (0=従来どおり全域。"
                        "穏やかモードでは3)")
    p.add_argument("--scale", type=float, default=1.0,
                   help="撮影解像度倍率 (既定1=現行互換。2で高解像度)")
    p.add_argument("--viewport-width", type=int, default=1440)
    p.add_argument("--viewport-height", type=int, default=900)
    p.add_argument("--price", type=int, default=100, help="1グレードあたりの単価（円）")
    p.add_argument("--limit", type=int, default=0, help="先頭N件だけ撮る（動作確認用）")
    p.add_argument("--list-only", action="store_true", help="撮影せずセクション一覧だけ作る")
    p.add_argument("--retention-days", type=int, default=RETENTION_DAYS,
                   help="ローカル保管日数（既定7）")
    p.add_argument("--no-open", action="store_true", help="終了後にフォルダを開かない")
    p.add_argument("--open", dest="no_open", action="store_false",
                   help="終了後にフォルダを開く（既定）")
    p.add_argument("--min-bytes", type=int, default=8000)
    p.add_argument("--min-width", type=int, default=400)
    p.add_argument("--min-height", type=int, default=300)
    p.add_argument("--link-pattern", default="", help="セクションリンク判定の正規表現")
    p.add_argument("--allow-other-domain", action="store_true")
    p.add_argument("--hide-banners", action="store_true",
                   help="Cookieバナー等を隠して撮る")
    p.add_argument("--no-retake-duplicates", action="store_true")
    p.add_argument("--zip", action="store_true", help="完了後にフォルダをzip化")
    p.add_argument("--headless", action="store_true",
                   help="画面なし (reCAPTCHA対応ができないため非推奨)")
    p.add_argument("--no-bootstrap", action="store_true")
    p.add_argument("--dry-run-html", default="",
                   help="HTMLファイルからセクション抽出だけ行う (撮影しない)")
    p.add_argument("--verify-only", default="",
                   help="既存フォルダの納品チェックだけ行う")
    p.add_argument("--make-launcher", choices=["bat", "command"], default="",
                   help="自分自身を埋め込んだランチャーを生成して終了")
    p.add_argument("--version", action="store_true")
    return p


def apply_config(opts, config: dict) -> None:
    """設定JSON (ランチャー/画面から) をCLIオプションへ反映。CLI明示が優先
    ではない単純化: config はランチャー生成時の意図なので上書きする。"""
    mapping = {
        "grade_url": "grade_url", "url": "grade_url", "model": "model",
        "grade": "grade", "folder": "folder", "drive_url": "drive_url",
        "output_root": "output_root", "interval": "interval",
        "workers": "workers", "retries": "retries", "timeout": "timeout",
        "scale": "scale", "zip": "zip", "hide_banners": "hide_banners",
        "allow_other_domain": "allow_other_domain",
        "link_pattern": "link_pattern", "price": "price",
        "retention_days": "retention_days", "limit": "limit",
        "list_only": "list_only", "no_open": "no_open",
        "delay": "interval", "out": "output_root",
        "gentle": "gentle", "profile_dir": "profile_dir",
        "no_persistent": "no_persistent",
        "captcha_attempts": "captcha_attempts",
        "scroll_steps": "scroll_steps", "backoff_base": "backoff_base",
    }
    for key, attr in mapping.items():
        if key in config and config[key] not in (None, ""):
            setattr(opts, attr, config[key])
    if "persistent" in config and config["persistent"] is not None:
        opts.no_persistent = not bool(config["persistent"])
    if config.get("queue"):
        opts._config_queue = config["queue"]


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    opts = parser.parse_args(argv)
    opts._config_queue = None
    if opts.version:
        print(VERSION)
        return 0
    if opts.config:
        apply_config(opts, json.loads(Path(opts.config).read_text(encoding="utf-8")))
    if opts.config_b64:
        apply_config(opts, config_from_b64(opts.config_b64))
    opts.workers = max(1, min(3, int(opts.workers)))
    opts.interval = max(0.0, float(opts.interval))
    opts.retries = max(0, int(opts.retries))
    opts.captcha_attempts = max(0, int(opts.captcha_attempts))
    # 穏やかモードを実効値へ (画面から interval=1.5 等が来ても安全側に寄せる)
    apply_gentle_preset(opts)
    if opts.interval < 0.5:
        print("⚠ 間隔が0.5秒未満です。レート制限/reCAPTCHAを誘発しやすいため注意してください。")
    try:
        resolve_profile_dir(opts)  # 納品フォルダ配下指定を撮影前に弾く
    except ValueError as exc:
        print(f"✗ {exc}")
        return 2

    if opts.make_launcher:
        source = Path(__file__).read_bytes()
        config = {"grade_url": opts.grade_url, "model": opts.model,
                  "grade": opts.grade, "folder": opts.folder,
                  "drive_url": opts.drive_url, "interval": opts.interval,
                  "workers": opts.workers, "zip": opts.zip,
                  "gentle": opts.gentle, "profile_dir": opts.profile_dir,
                  "no_persistent": opts.no_persistent,
                  "captcha_attempts": opts.captcha_attempts,
                  "price": opts.price, "retention_days": opts.retention_days,
                  "script_url": SCRIPT_URL_DEFAULT}
        if opts.make_launcher == "bat":
            out = Path("amayama-auto.bat")
            out.write_bytes(make_bat_launcher(source, config).encode("utf-8"))
        else:
            out = Path("amayama-auto.command")
            out.write_text(make_command_launcher(source, config), encoding="utf-8")
            out.chmod(0o755)
        print(f"生成しました: {out}")
        return 0

    if opts.verify_only:
        folder = Path(opts.verify_only)
        manifest = load_manifest(folder)
        verify = verify_folder(folder, manifest, quality_kwargs=dict(
            min_bytes=opts.min_bytes, min_width=opts.min_width,
            min_height=opts.min_height))
        for c in verify["checks"]:
            print(f"[{'OK' if c['ok'] else 'NG'}] {c['name']}: {c['detail']}")
        print("判定:", "納品OK" if verify["all_ok"] else "要確認")
        return 0 if verify["all_ok"] else 2

    if opts.dry_run_html:
        html_text = Path(opts.dry_run_html).read_text(encoding="utf-8", errors="replace")
        base = opts.grade_url or HOME_URL
        sections = extract_sections(html_text, base, opts.link_pattern or None)
        for s in sections:
            print(f"{s.filename}\t{s.title}\t{s.url}")
        print(f"合計 {len(sections)} 件")
        return 0 if sections else 2

    jobs: list[GradeJob] = []
    if opts.queue:
        jobs.extend(load_queue_file(Path(opts.queue)))
    if opts.queue_text:
        jobs.extend(parse_queue_text(opts.queue_text))
    if getattr(opts, "_config_queue", None):
        q = opts._config_queue
        jobs.extend(parse_queue_text(q if isinstance(q, str) else json.dumps(q)))
    if not jobs:
        jobs = [GradeJob(model=opts.model, grade=opts.grade, url=opts.grade_url,
                         folder=opts.folder, drive_url=opts.drive_url)]

    # フォルダ名の重複は撮影前に警告 (混ざる事故防止)
    seen: dict[str, int] = {}
    for job in jobs:
        seen[job.folder_name] = seen.get(job.folder_name, 0) + 1
    dups = [name for name, n in seen.items() if n > 1]
    if dups:
        print(f"⚠ フォルダ名が重複しています: {', '.join(dups)}")
        print("  同じフォルダに混ざるため、グレード名/フォルダ名を分けてください。")
        return 2

    print(f"amayama 図面スクショ 鬼強化版 {VERSION}")
    print(f"対象 {len(jobs)} グレード / 間隔 {opts.interval}秒 / 並列 {opts.workers}"
          f" / 穏やかモード {'ON' if opts.gentle else 'OFF'}")
    results = asyncio.run(run_jobs(jobs, opts))

    summary_path = Path(opts.output_root) / "queue_report.json"
    summary_path.parent.mkdir(parents=True, exist_ok=True)
    summary_path.write_text(json.dumps(
        {"version": VERSION, "finished_at": now_iso(), "results": results},
        ensure_ascii=False, indent=2), encoding="utf-8")
    ok_all = all(r.get("all_ok") for r in results)
    total_expected = sum(r.get("expected", 0) for r in results)
    total_captured = sum(r.get("captured", 0) for r in results)
    blocked_any = any(r.get("blocked") for r in results)
    print(f"\n総括: {total_captured}/{total_expected} 枚 / "
          f"{'全グレード納品OK' if ok_all else '要確認あり (各 report.txt 参照)'}")
    if blocked_any:
        print("ブロックで停止しました。繰り返し実行せず、時間を置いてから"
              "再実行してください (続きから再開します)。")
    if not opts.no_open and results:
        target = (Path(results[0]["folder"]) if len(results) == 1
                  and results[0].get("folder") else Path(opts.output_root))
        if target.exists():
            open_folder(target)
    if blocked_any:
        return 4  # ブロック停止 (時間を置いて再実行)
    if results and all(r.get("expected", 0) == 0 and r.get("error")
                       for r in results):
        return 3
    return 0 if ok_all else 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n中断しました。再実行すると続きから撮ります。")
        sys.exit(130)
