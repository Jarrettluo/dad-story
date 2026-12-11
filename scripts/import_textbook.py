#!/usr/bin/env python3
"""把课文 JSON 转换成 dad-story 的 textbook 数据文件。

输入格式（数组）：
[
  {"grade": "一年级上册", "title": "课文标题", "paragraphs": ["第一段", "第二段"]}
]

输出：
  textbook/textbook-index.json   索引（标题、年级、字数）
  textbook/lessons.json          正文

用法：
  python3 scripts/import_textbook.py data.json
  python3 scripts/import_textbook.py data.json --out ./textbook
  python3 scripts/import_textbook.py data.json --exclude-poems
"""
import argparse
import json
import os
import re
import sys

CN_NUM = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6"}
GRADE_ORDER = [
    "一年级上册", "一年级下册", "二年级上册", "二年级下册",
    "三年级上册", "三年级下册", "四年级上册", "四年级下册",
    "五年级上册", "五年级下册", "六年级上册", "六年级下册",
]

# 非正文条目（园地、口语交际等）
NON_TEXT = re.compile(r"^(语文园地|口语交际|习作|快乐读书吧|和大人一起读|综合性学习|复习|单元)")

# 标题开头的序号与略读星号
TITLE_PREFIX = re.compile(r"^\s*(?:\d+\s*[\*＊\.、]?\s*)")

# OCR 常见瑕疵
FIXES = [
    (re.compile(r"一-瞬间"), "一瞬间"),
    (re.compile(r"\s*[\.。]{5,}\s*"), "……"),
]


def clean_title(t: str) -> str:
    return TITLE_PREFIX.sub("", (t or "").strip()).strip()


def clean_para(p: str) -> str:
    p = (p or "").strip()
    for rx, rep in FIXES:
        p = rx.sub(rep, p)
    return p


def is_poem(paras):
    """首段是「作者：…」视为古诗/文言，混有译文需另行处理。"""
    return bool(paras) and re.match(r"^作者[:：]", paras[0].strip())


def grade_key(g: str, seq: int) -> str:
    num = CN_NUM.get(g[0], "0")
    half = "a" if "上" in g else "b"
    return f"tb{num}{half}-{seq}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input", help="输入 JSON 文件")
    ap.add_argument("--out", default="textbook", help="输出目录（默认 ./textbook）")
    ap.add_argument("--exclude-poems", action="store_true",
                    help="排除古诗/文言（首段为「作者：…」的条目）")
    ap.add_argument("--exclude-nontext", action="store_true", default=True,
                    help="排除语文园地/口语交际/习作等非正文条目（默认开启）")
    args = ap.parse_args()

    if not os.path.exists(args.input):
        sys.exit(f"找不到输入文件：{args.input}")

    raw = json.load(open(args.input, encoding="utf-8"))
    if not isinstance(raw, list):
        sys.exit("输入应为数组：[{grade, title, paragraphs}, ...]")

    kept, skipped_poem, skipped_nontext = [], 0, 0
    for item in raw:
        grade = (item.get("grade") or "").strip()
        title = clean_title(item.get("title") or "")
        paras = [clean_para(p) for p in (item.get("paragraphs") or [])]
        paras = [p for p in paras if p]

        if not grade or not title or not paras:
            continue
        if args.exclude_nontext and NON_TEXT.match(title):
            skipped_nontext += 1
            continue
        if args.exclude_poems and is_poem(paras):
            skipped_poem += 1
            continue
        if grade not in GRADE_ORDER:
            print(f"⚠️  跳过未知年级「{grade}」：{title}", file=sys.stderr)
            continue

        kept.append({
            "grade": grade,
            "title": title,
            "content": "\n\n".join(paras),
        })

    if not kept:
        sys.exit("没有可用条目，请检查输入格式")

    # 按年级排序
    grade_pos = {g: i for i, g in enumerate(GRADE_ORDER)}
    kept.sort(key=lambda x: grade_pos.get(x["grade"], 99))

    os.makedirs(args.out, exist_ok=True)

    lessons, index_items, grades = [], [], []
    counter = {}
    for item in kept:
        g = item["grade"]
        seq = counter.get(g, 0)
        counter[g] = seq + 1
        key = grade_key(g, seq)
        n = len(item["content"].replace("\n", ""))

        lessons.append({
            "key": key,
            "title": item["title"],
            "grade": g,
            "content": item["content"],
        })
        index_items.append({
            "key": key, "t": item["title"], "g": g,
            "i": len(lessons) - 1, "n": n,
        })

    for g in GRADE_ORDER:
        if g in counter:
            grades.append({"g": g, "n": counter[g]})

    p1 = os.path.join(args.out, "textbook-index.json")
    p2 = os.path.join(args.out, "lessons.json")
    json.dump({"lessons": index_items, "grades": grades},
              open(p1, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    json.dump(lessons, open(p2, "w", encoding="utf-8"),
              ensure_ascii=False, separators=(",", ":"))

    print(f"✅ 已生成 {len(lessons)} 篇课文")
    for g in grades:
        print(f"   {g['g']:8s} {g['n']:3d} 篇")
    print(f"\n{p1}\n{p2}")
    if skipped_poem:
        print(f"\n跳过古诗/文言：{skipped_poem} 篇")
    if skipped_nontext:
        print(f"跳过非正文条目：{skipped_nontext} 条")


if __name__ == "__main__":
    main()