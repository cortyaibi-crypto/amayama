#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""index.html に amayama_auto.py を base64 で埋め込み直す。

amayama_auto.py を編集したら必ず実行すること:
    python3 build_index.py
テスト (test_index_embeds_current_python) が同期漏れを検出する。
"""
import base64
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    source = (ROOT / "amayama_auto.py").read_bytes()
    encoded = base64.b64encode(source).decode("ascii")
    chunks = [encoded[i:i + 1000] for i in range(0, len(encoded), 1000)]
    block = "/*AMAYAMA_PY_B64_START*/\n" + ",\n".join(
        f'"{c}"' for c in chunks) + "\n/*AMAYAMA_PY_B64_END*/"
    index_path = ROOT / "index.html"
    text = index_path.read_text(encoding="utf-8")
    new_text, n = re.subn(
        r"/\*AMAYAMA_PY_B64_START\*/.*?/\*AMAYAMA_PY_B64_END\*/",
        lambda _m: block, text, flags=re.S)
    if n != 1:
        print("エラー: index.html に埋め込みマーカーが見つかりません", file=sys.stderr)
        return 1
    index_path.write_text(new_text, encoding="utf-8")
    print(f"index.html を更新しました (Python {len(source)} bytes → "
          f"base64 {len(encoded)} 文字 / {len(chunks)} チャンク)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
