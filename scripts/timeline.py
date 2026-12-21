"""Local, append-only ledger for wenjun. Uses only the Python standard library."""
import argparse
from datetime import date, timedelta
import calendar
import json
import os
from pathlib import Path
import re
import sys

DEFAULT = Path(__file__).resolve().parents[1] / "private"
KINDS = "提案 回引 预告 现场 约束 反馈 决定 效果 预测 复盘 修正".split()
FIELDS = "id meeting year task scene kind at known actor fact source group limit".split()
OPTIONAL = "logged reason inference next refs".split()


def end_date(value):
    """Upper bound, so a partial date never slips through a historical cutoff."""
    if value == "?":
        return date.max
    if not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", value):
        raise ValueError("日期需为 YYYY、YYYY-MM、YYYY-MM-DD 或 ?")
    parts = list(map(int, value.split("-")))
    if len(parts) == 1:
        return date(parts[0], 12, 31)
    if len(parts) == 2:
        return date(*parts, calendar.monthrange(*parts)[1])
    return date(*parts)


def day(value):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("需要完整日期 YYYY-MM-DD")
    return date.fromisoformat(value)


def check(rows):
    ids, seen = set(), set()
    for x in rows:
        if not isinstance(x, dict):
            raise ValueError("每条记录须为 JSON 对象")
        ident = x.get("id", "?")
        missing = set(FIELDS + ["logged"]) - x.keys()
        extra = x.keys() - set(FIELDS + OPTIONAL)
        if missing or extra:
            raise ValueError(f"{ident} 缺少 {sorted(missing)}，未知字段 {sorted(extra)}")
        for key, value in x.items():
            if key in ("year", "refs"):
                continue
            if not isinstance(value, str) or not value.strip() or "\n" in value or "\r" in value:
                raise ValueError(f"{ident} {key} 须为单行文字")
        if not re.fullmatch(r"T\d{3,}", ident) or ident in ids:
            raise ValueError(f"{ident} 编号无效或重复")
        if type(x["year"]) is not int or not 1000 <= x["year"] <= 9999:
            raise ValueError(f"{ident} 届次需为四位年份")
        if x["kind"] not in KINDS:
            raise ValueError(f"{ident} 类型应选自 {'、'.join(KINDS)}")
        refs = x.get("refs", [])
        if not isinstance(refs, list) or any(not isinstance(r, str) or r not in ids for r in refs):
            raise ValueError(f"{ident} 只能关联已经录入的编号")
        if x["kind"] == "修正" and not refs:
            raise ValueError(f"{ident} 修正必须指向旧记录")
        if x["kind"] == "预测" and not x.get("next"):
            raise ValueError(f"{ident} 预测必须写明验证办法")
        logged, known, at = day(x["logged"]), end_date(x["known"]), end_date(x["at"])
        for value, when in [(x["known"], known), (x["at"], at)]:
            if value != "?" and when > end_date(logged.isoformat()[:len(value)]):
                raise ValueError(f"{ident} 时间晚于入档日，未来计划请在预告或提案正文写明")
        if (at != date.max and known != date.max and
                x["at"][:len(x["known"])] > x["known"] and
                x["kind"] in ("现场", "效果", "决定", "反馈")):
            raise ValueError(f"{ident} 资料早于事件，预告不能证明事情已经发生")
        signature = tuple(x[k] for k in ("meeting", "year", "task", "scene", "kind", "fact"))
        if signature in seen:
            raise ValueError(f"{ident} 已有同一记录，可另记新增佐证或修正")
        seen.add(signature)
        ids.add(ident)


def read_rows(filename):
    if not filename.exists():
        return []
    lines = filename.read_text(encoding="utf-8-sig").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    check(rows)
    return rows


def select(rows, opt):
    for x in rows:
        if any(getattr(opt, k) is not None and x[k] != getattr(opt, k)
               for k in ("year", "meeting", "task", "kind")):
            continue
        if opt.query and opt.query.casefold() not in json.dumps(x, ensure_ascii=False).casefold():
            continue
        if opt.as_of and day(x["logged"]) > opt.as_of:
            continue
        cutoff = opt.as_of or opt.source_by
        if cutoff and (end_date(x["known"]) > cutoff or
                       (x["at"] != "?" and end_date(x["at"]) > cutoff)):
            continue
        if opt.source_by:
            # Do not carry our retrospective interpretations into a source-only view.
            x = {k: v for k, v in x.items() if k not in ("inference", "next", "limit", "refs")}
        yield x


def render(rows, compare=False):
    ids = {x["id"] for x in rows}
    def ref(ident):
        return f"[{ident}](#{ident.lower()})" if ident in ids else ident
    def order(x):
        if compare:
            return x["meeting"], x["task"], x["year"], x["scene"], x["id"]
        if x["at"] == "?":
            return date.max, x["year"], x["meeting"], x["id"]
        return end_date(x["at"]), 0, x["known"], x["id"]
    items = sorted(rows, key=order)
    title = "同会对照" if compare else "事件时间线"
    out = [f"# {title} · 本地记录", "",
           f"共 {len(rows)} 条，覆盖 {len(set((x['meeting'], x['year']) for x in rows))} 个会议届次。"
           "同一来源组不重复计证。资料日是载体日期，入档日是写入本库的日期。问号表示时间待核。", "",
           "按会议和任务分组，先比同类任务再看同届差异。" if compare else
           "先列已知发生时间，精度不足时按区间末日排序。日期未知的记录另列在末尾。不要从展示顺序推断因果或同月内的先后。",
           "", "## 快速定位", ""]
    for meeting in sorted(set(x["meeting"] for x in items)):
        for year in sorted(set(x["year"] for x in items if x["meeting"] == meeting)):
            links = "　".join(ref(x["id"]) + " " + x["scene"] + "（" + x["kind"] + "）" for x in items
                              if x["meeting"] == meeting and x["year"] == year)
            out += [f"- **{meeting} {year}**　{links}"]
    last = None
    for x in items:
        group = (f"{x['meeting']} · {x['task']}" if compare else
                 (x["at"][:4] if x["at"] != "?" else "发生时间待核"))
        if group != last:
            out += ["", "## " + group]
            last = group
        out += ["", "### " + x["id"], "",
                f"**{x['meeting']} {x['year']} · {x['scene']}**　{x['task']} · {x['kind']}", "",
                f"发生 {x['at']}　资料 {x['known']}　入档 {x['logged']}　来源组 {x['group']}", "",
                f"**{x['actor']}**　{x['fact']}", ""]
        for key, label in [("reason", "资料明示的理由"), ("inference", "推断"), ("limit", "证据边界"),
                           ("next", "下次验证"), ("source", "出处")]:
            if key in x:
                out += [f"- {label}　{x[key]}"]
        if x.get("refs"):
            out += ["- 对照　" + " · ".join(ref(r) for r in x["refs"])]
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=DEFAULT, help="个人资料目录，默认技能内 private")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("check")
    sub.add_parser("render")
    add = sub.add_parser("add")
    add.add_argument("input", help="UTF-8 JSON 对象或数组，- 表示标准输入")
    for name in ("show", "compare"):
        view = sub.add_parser(name)
        for arg in ("meeting", "task", "query"):
            view.add_argument("--" + arg)
        view.add_argument("--kind", choices=KINDS)
        view.add_argument("--year", type=int)
        cut = view.add_mutually_exclusive_group()
        cut.add_argument("--as-of", type=day, help="截至当日已入档且有日期的证据")
        cut.add_argument("--source-by", type=day, help="按资料日期复盘，含后补记录")
    opt = parser.parse_args()
    base = opt.store
    filename = base / "events.jsonl"
    if opt.action == "add":
        incoming = json.loads((sys.stdin.buffer.read() if opt.input == "-" else
                               Path(opt.input).read_bytes()).decode("utf-8-sig"))
        if isinstance(incoming, dict):
            incoming = [incoming]
        if not isinstance(incoming, list) or not incoming or not all(isinstance(r, dict) for r in incoming):
            raise ValueError("请传入一条记录或非空数组")
        today = date.today().isoformat()
        if any(x.get("logged", today) != today for x in incoming):
            raise ValueError("新增记录不能回填入档日期，原始时间请写在 at 与 known")
        for x in incoming:
            x["logged"] = today
    if opt.action in ("add", "render"):
        base.mkdir(parents=True, exist_ok=True)
        lock = base / ".timeline.lock"
        with lock.open("x") as guard:
            guard.write(str(os.getpid()))
        try:
            rows = read_rows(filename)
            if opt.action == "add":
                check(rows + incoming)
                rows.extend(incoming)
                content = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
                tmp = base / ".events.tmp"
                tmp.write_bytes(content.encode("utf-8"))
                tmp.replace(filename)
            tmp = base / ".timeline.tmp"
            tmp.write_bytes(render(rows).encode("utf-8"))
            tmp.replace(base / "timeline.md")
        finally:
            lock.unlink()
        print(f"{len(rows)} 条 · {base / 'timeline.md'}")
        return
    rows = read_rows(filename)
    if opt.action == "check":
        print(f"{len(rows)} 条记录通过校验")
        if rows and (not (base / "timeline.md").exists() or
                     (base / "timeline.md").read_text(encoding="utf-8") != render(rows)):
            raise ValueError("视图未同步，请执行 render")
    else:
        if opt.source_by:
            print("按资料日期事后重建。只看当时有载体的陈述，不显示后加的推断、边界和验证建议。不能证明作者当时已经知道。")
        if opt.as_of:
            print("按入档日和资料日截断。")
        print(render(list(select(rows, opt)), opt.action == "compare"))


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except (ValueError, OSError) as err:
        sys.exit(f"未完成 · {err}")
