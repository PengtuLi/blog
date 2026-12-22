#!/usr/bin/env python3
"""每日推荐的 AI 去重状态工具（SQLite）。

状态库：与本脚本同目录的 state.sqlite。
所有命令默认就地操作 state.sqlite；测试时可加 --db /tmp/test.sqlite。

常用：
  python3 content/paper/每日推荐/reference/state.py summary
  python3 content/paper/每日推荐/reference/state.py check-paper --id 2612.27534
  python3 content/paper/每日推荐/reference/state.py check-paper --title "Paper Title"
  python3 content/paper/每日推荐/reference/state.py check-news --key news:example
  python3 content/paper/每日推荐/reference/state.py check-news --title "事件标题"
  python3 content/paper/每日推荐/reference/state.py add-paper --date 2026-12-22 \\
      --key arxiv:2612.12345 --title "Title" --section "AI Infra 论文" \\
      --link https://arxiv.org/abs/2612.12345 --note "中文要点"
  python3 content/paper/每日推荐/reference/state.py add-news --date 2026-12-22 \\
      --key news:example --title "事件标题" --url https://...
  python3 content/paper/每日推荐/reference/state.py add-run --date 2026-12-22 \\
      --status 成功 --week 2026-W52 --note "覆盖、来源、结果摘要"

不要手工编辑 state.sqlite。每次运行只需要 summary + 对候选做 check；
不要把整个状态库读进上下文。
"""
from __future__ import annotations

import argparse
import difflib
import os
import re
import sqlite3
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
DEFAULT_DB = HERE / "state.sqlite"
SCHEMA = """
CREATE TABLE IF NOT EXISTS papers (
    key TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    section TEXT NOT NULL,
    link TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_papers_norm_title ON papers(norm_title);
CREATE TABLE IF NOT EXISTS news (
    key TEXT PRIMARY KEY,
    date TEXT NOT NULL,
    title TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    status TEXT NOT NULL,
    iso_week TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def norm_title(title: str) -> str:
    """小写、去标点、压缩空白。"""
    t = unicodedata.normalize("NFKC", title).lower()
    t = re.sub(r"[\W_]+", " ", t, flags=re.UNICODE)
    return " ".join(t.split())


def normalize_paper_key(raw: str) -> str:
    """把裸 arXiv ID / arXiv URL / arxiv:xxxvN 归一成 arxiv:<裸ID>。"""
    s = raw.strip()
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+)", s)
    if m:
        s = m.group(1)
        if s.endswith(".pdf"):
            s = s[:-4]
    if s.lower().startswith("arxiv:"):
        s = s.split(":", 1)[1]
    s = re.sub(r"v\d+$", "", s)
    if re.fullmatch(r"\d{4}\.\d{4,5}", s):
        return "arxiv:" + s
    if raw.strip().lower().startswith("title:"):
        return raw.strip()
    if raw.strip().lower().startswith("arxiv:"):
        return "arxiv:" + s
    raise ValueError(f"无法识别的 arXiv ID：{raw!r}")


def connect(db: str) -> sqlite3.Connection:
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    con.executescript(SCHEMA)
    return con


def cmd_summary(con: sqlite3.Connection, args: argparse.Namespace) -> None:
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    counts = {
        "papers": con.execute("SELECT count(*) FROM papers").fetchone()[0],
        "news": con.execute("SELECT count(*) FROM news").fetchone()[0],
        "runs": con.execute("SELECT count(*) FROM runs").fetchone()[0],
    }
    print(f"last_success: {meta.get('last_success', '（未记录）')}")
    print("counts: " + " ".join(f"{k}={v}" for k, v in counts.items()))
    rows = con.execute(
        "SELECT date, status, iso_week, note FROM runs ORDER BY id DESC LIMIT ?",
        (args.last,),
    ).fetchall()
    if rows:
        print("last_runs:")
        for r in reversed(rows):
            print(f"- {r['date']} | {r['status']} | {r['iso_week']} | {r['note']}")
    if args.watchlist:
        print("（动态观察名单与来源规则在 要求.md；这里只存去重状态。）")


def cmd_check_paper(con: sqlite3.Connection, args: argparse.Namespace) -> None:
    if not args.id and not args.title:
        raise SystemExit("check-paper 需要 --id 或 --title")

    hits = 0
    total = 0
    for raw in args.id or []:
        total += 1
        key = normalize_paper_key(raw)
        r = con.execute(
            "SELECT key, date, title FROM papers WHERE key = ?", (key,)
        ).fetchone()
        if r is None:
            print(f"NEW {key}")
        else:
            hits += 1
            print(f"HIT {r['key']} | {r['date']} | {r['title']}")

    if args.title:
        rows = con.execute("SELECT key, date, title, norm_title FROM papers").fetchall()
        for title in args.title:
            total += 1
            nt = norm_title(title)
            exact = [r for r in rows if r["norm_title"] == nt]
            if exact:
                for r in exact:
                    hits += 1
                    print(f"HIT-TITLE {r['key']} | {r['date']} | {r['title']}")
                continue
            scored = sorted(
                (
                    (difflib.SequenceMatcher(None, nt, r["norm_title"]).ratio(), r)
                    for r in rows
                ),
                key=lambda x: x[0],
                reverse=True,
            )
            similar = [(s, r) for s, r in scored[:5] if s >= args.fuzzy]
            if similar:
                for score, r in similar:
                    print(f"SIMILAR {score:.2f} {r['key']} | {r['date']} | {r['title']}")
            else:
                print(f"NEW-TITLE {title}")

    print(f"checked {total} candidate(s), {hits} hit(s)")


def cmd_check_news(con: sqlite3.Connection, args: argparse.Namespace) -> None:
    if not args.key and not args.title:
        raise SystemExit("check-news 需要 --key 或 --title")

    hits = 0
    total = 0
    for key in args.key or []:
        total += 1
        r = con.execute(
            "SELECT key, date, title FROM news WHERE key = ?", (key,)
        ).fetchone()
        if r is None:
            print(f"NEW {key}")
        else:
            hits += 1
            print(f"HIT {r['key']} | {r['date']} | {r['title']}")

    if args.title:
        rows = con.execute("SELECT key, date, title, norm_title FROM news").fetchall()
        for title in args.title:
            total += 1
            nt = norm_title(title)
            scored = sorted(
                (
                    (difflib.SequenceMatcher(None, nt, r["norm_title"]).ratio(), r)
                    for r in rows
                ),
                key=lambda x: x[0],
                reverse=True,
            )
            similar = [(s, r) for s, r in scored[:5] if s >= args.fuzzy]
            if similar:
                for score, r in similar:
                    print(f"SIMILAR {score:.2f} {r['key']} | {r['date']} | {r['title']}")
            else:
                print(f"NEW-TITLE {title}")

    print(f"checked {total} candidate(s), {hits} hit(s)")


def cmd_add_paper(con: sqlite3.Connection, args: argparse.Namespace) -> None:
    nt = norm_title(args.title)
    key = normalize_paper_key(args.key) if args.key else "title:" + nt
    existing = con.execute("SELECT * FROM papers WHERE key = ?", (key,)).fetchone()

    if existing is not None and existing["date"] != args.date and not args.force:
        raise SystemExit(
            f"拒绝：{key} 已在 {existing['date']} 推荐过（{existing['title']}）。"
            " 同一篇论文不能再次推荐；如确为误录才用 --force。"
        )

    same_title = con.execute(
        "SELECT key, date, title FROM papers WHERE norm_title = ? AND key != ?",
        (nt, key),
    ).fetchone()
    if same_title is not None and not args.force:
        raise SystemExit(
            f"拒绝：标题与已推荐论文完全相同（视为同一篇）：{same_title['key']}"
            f" | {same_title['date']} | {same_title['title']}。如确需录入用 --force。"
        )

    if existing is not None:
        con.execute(
            "UPDATE papers SET date=?, title=?, norm_title=?, section=?, link=?, note=?"
            " WHERE key=?",
            (args.date, args.title, nt, args.section, args.link, args.note, key),
        )
        print(f"UPDATED {key} | {args.date}")
    else:
        con.execute(
            "INSERT INTO papers(key, date, title, norm_title, section, link, note)"
            " VALUES (?,?,?,?,?,?,?)",
            (key, args.date, args.title, nt, args.section, args.link, args.note),
        )
        print(f"ADDED {key} | {args.date}")
    con.commit()


def cmd_add_news(con: sqlite3.Connection, args: argparse.Namespace) -> None:
    nt = norm_title(args.title)
    existing = con.execute("SELECT * FROM news WHERE key = ?", (args.key,)).fetchone()
    if existing is not None and existing["date"] != args.date and not args.force:
        raise SystemExit(
            f"拒绝：{args.key} 已在 {existing['date']} 收录过（{existing['title']}）。"
            " 同一事件不能重复收录；如确为误录才用 --force。"
        )
    if existing is not None:
        con.execute(
            "UPDATE news SET date=?, title=?, norm_title=?, url=? WHERE key=?",
            (args.date, args.title, nt, args.url, args.key),
        )
        print(f"UPDATED {args.key} | {args.date}")
    else:
        con.execute(
            "INSERT INTO news(key, date, title, norm_title, url) VALUES (?,?,?,?,?)",
            (args.key, args.date, args.title, nt, args.url),
        )
        print(f"ADDED {args.key} | {args.date}")
    con.commit()


def cmd_add_run(con: sqlite3.Connection, args: argparse.Namespace) -> None:
    con.execute(
        "INSERT INTO runs(date, status, iso_week, note) VALUES (?,?,?,?)",
        (args.date, args.status, args.week, args.note),
    )
    if args.status == "成功":
        at = args.at
        if not at:
            now = datetime.now(ZoneInfo("Asia/Shanghai"))
            at = now.strftime("%Y-%m-%d %H:%M（Asia/Shanghai）")
        con.execute(
            "INSERT INTO meta(key, value) VALUES ('last_success', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (at,),
        )
        print(f"last_success = {at}")
    con.commit()
    print(f"ADDED run {args.date} | {args.status} | {args.week}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--db", default=os.environ.get("DAILY_REC_STATE_DB", str(DEFAULT_DB))
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("summary", help="显示 last_success、计数、最近运行日志")
    p.add_argument("--last", type=int, default=2)
    p.add_argument("--watchlist", action="store_true")
    p.set_defaults(func=cmd_summary)

    p = sub.add_parser("check-paper", help="检查候选论文是否已推荐")
    p.add_argument("--id", action="append", help="arXiv ID / arxiv:xxx / arXiv URL")
    p.add_argument("--title", action="append", help="论文标题（规范化后比对，含近似）")
    p.add_argument("--fuzzy", type=float, default=0.9)
    p.set_defaults(func=cmd_check_paper)

    p = sub.add_parser("check-news", help="检查候选新闻事件是否已收录")
    p.add_argument("--key", action="append", help="事件键，如 news:example")
    p.add_argument("--title", action="append", help="事件标题（近似比对）")
    p.add_argument("--fuzzy", type=float, default=0.75)
    p.set_defaults(func=cmd_check_news)

    p = sub.add_parser("add-paper", help="写入一篇已推荐论文（同键同日可更新）")
    p.add_argument("--date", required=True)
    p.add_argument("--key", help="缺省用 title:<norm_title>")
    p.add_argument("--title", required=True)
    p.add_argument("--section", required=True)
    p.add_argument("--link", default="")
    p.add_argument("--note", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_add_paper)

    p = sub.add_parser("add-news", help="写入一条已收录新闻（同键同日可更新）")
    p.add_argument("--date", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--url", default="")
    p.add_argument("--force", action="store_true")
    p.set_defaults(func=cmd_add_news)

    p = sub.add_parser("add-run", help="追加运行日志；status=成功 时更新 last_success")
    p.add_argument("--date", required=True)
    p.add_argument("--status", required=True)
    p.add_argument("--week", required=True)
    p.add_argument("--note", default="")
    p.add_argument("--at", help="成功时间字符串；缺省用当前 Asia/Shanghai 时间")
    p.set_defaults(func=cmd_add_run)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    con = connect(args.db)
    try:
        args.func(con, args)
    finally:
        con.close()


if __name__ == "__main__":
    main()
