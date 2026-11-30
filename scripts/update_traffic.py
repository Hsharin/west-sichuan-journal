#!/usr/bin/env python3
"""Refresh the journal's static traffic snapshot from public official pages."""

from __future__ import annotations

import html
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin


ROOT = Path(__file__).resolve().parents[1]
TRAFFIC_PATH = ROOT / "traffic.json"
ABA_LIST_URL = "https://www.abazhou.gov.cn/abazhou/c109697/bmxxgk_list.shtml"
GANZI_SOURCE_URL = "https://www.ganzitv.com/search/%E4%BA%A4%E9%80%9A%E7%AE%A1%E5%88%B6"
GANZI_ARTICLES = (
    "https://www.ganzitv.com/cms/a/183159167/content",
    "https://www.ganzitv.com/cms/a/184456758/content",
    "https://www.ganzitv.com/cms/a/185426558/content",
)
SHANGHAI = timezone(timedelta(hours=8))


class VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.skip += 1
        if tag in {"p", "div", "br", "li", "tr", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.parts.append(data)


def fetch(url: str) -> str:
    completed = subprocess.run(
        [
            "curl",
            "-fsSL",
            "--retry",
            "2",
            "--retry-delay",
            "2",
            "--max-time",
            "25",
            "-A",
            "WestSichuanJournal/1.0 (+https://hsharin.github.io/west-sichuan-journal/)",
            url,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


def visible_text(source: str) -> str:
    parser = VisibleText()
    parser.feed(source)
    return " ".join("".join(parser.parts).split())


def iso_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def latest_aba_article(list_source: str) -> tuple[str, str]:
    pattern = re.compile(
        r'<a href="(?P<href>/abazhou/c109697/\d{6}/[^"]+\.shtml)"[^>]+title=[\'"](?P<title>[^\'"]+)[\'"]',
        re.IGNORECASE,
    )
    match = pattern.search(list_source)
    if not match:
        raise ValueError("未找到阿坝路况最新文章")
    return html.unescape(match.group("title")).strip(), urljoin(ABA_LIST_URL, match.group("href"))


def aba_effective_time(article_text: str) -> tuple[str, str]:
    match = re.search(
        r"截至\s*(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2})时(\d{1,2})分",
        article_text,
    )
    if not match:
        today = datetime.now(SHANGHAI).date()
        return today.isoformat(), f"{today.isoformat()}T00:00:00+08:00"
    year, month, day, hour, minute = map(int, match.groups())
    effective = datetime(year, month, day, hour, minute, tzinfo=SHANGHAI)
    return effective.date().isoformat(), effective.isoformat()


def refresh_aba(traffic: dict, checked_at: str) -> dict:
    list_source = fetch(ABA_LIST_URL)
    article_title, article_url = latest_aba_article(list_source)
    article_text = visible_text(fetch(article_url))
    report_date, effective_at = aba_effective_time(article_text)

    small_jin_clear = bool(re.search(r"小金县境内\s*[：:]\s*畅通", article_text))
    li_match = re.search(r"理县境内(?P<body>.*?)(?=十[一二三]?、|十一、|十二、|$)", article_text)
    li_body = li_match.group("body") if li_match else ""
    li_clear = "其余路段畅通" in li_body
    direct_block = bool(re.search(r"(小金县|理县)[^。]{0,90}(阻断|断道|禁止通行)", article_text))

    if direct_block:
        title = "阿坝最新路况有直接管制"
        severity = "restricted"
        level = "注意"
    else:
        title = "阿坝：沿线暂未见新的直接阻断"
        severity = "ok"
        level = "路况"

    if small_jin_clear and li_clear:
        summary = (
            f"截至 {report_date} 官方最新路况：小金县境内畅通；"
            "理县除长期封闭的 G317 薛城隧道外，其余路段畅通。"
        )
    else:
        summary = f"{article_title}。出发前请继续核对阿坝州公路管理局原文。"

    valid_through = (date.fromisoformat(report_date) + timedelta(days=7)).isoformat()
    daily = next(event for event in traffic["events"] if event["id"] == "aba-daily-status")
    daily.update(
        {
            "title": title,
            "summary": summary,
            "severity": severity,
            "level": level,
            "validFrom": report_date,
            "validThrough": valid_through,
            "effectiveAt": effective_at,
            "sourceUrl": article_url,
        }
    )

    tunnel = next(event for event in traffic["events"] if event["id"] == "aba-g317-xuecheng-tunnel")
    tunnel["effectiveAt"] = effective_at
    tunnel["sourceUrl"] = article_url

    source = next(source for source in traffic["sources"] if source["id"] == "aba-road")
    source.update({"status": "ok", "checkedAt": checked_at, "url": article_url})
    return {"title": article_title, "url": article_url}


def mark_ganzi_source(traffic: dict, checked_at: str) -> bool:
    try:
        for url in GANZI_ARTICLES:
            fetch(url)
    except (subprocess.CalledProcessError, ValueError):
        source = next(source for source in traffic["sources"] if source["id"] == "ganzi-media")
        source.update({"status": "error", "checkedAt": checked_at, "url": GANZI_SOURCE_URL})
        return False

    source = next(source for source in traffic["sources"] if source["id"] == "ganzi-media")
    source.update({"status": "ok", "checkedAt": checked_at, "url": GANZI_SOURCE_URL})
    return True


def main() -> int:
    traffic = json.loads(TRAFFIC_PATH.read_text())
    itinerary = json.loads((ROOT / "itinerary.json").read_text())
    trip_start = date.fromisoformat(itinerary["days"][0]["date"])
    trip_end = date.fromisoformat(itinerary["days"][-1]["date"])
    today = datetime.now(SHANGHAI).date()
    if (
        os.environ.get("GITHUB_EVENT_NAME") == "schedule"
        and not trip_start - timedelta(days=3) <= today <= trip_end + timedelta(days=2)
    ):
        print("不在本次旅行的定时刷新窗口内，跳过。")
        return 0

    checked_at = iso_now()
    successes = 0

    try:
        latest = refresh_aba(traffic, checked_at)
        print(f"阿坝：{latest['title']} {latest['url']}")
        successes += 1
    except (subprocess.CalledProcessError, ValueError, KeyError) as error:
        source = next(source for source in traffic["sources"] if source["id"] == "aba-road")
        source.update({"status": "error", "checkedAt": checked_at, "url": ABA_LIST_URL})
        print(f"阿坝源失败：{error}", file=sys.stderr)

    if mark_ganzi_source(traffic, checked_at):
        print("甘孜：3 条已核准公告页面可访问")
        successes += 1
    else:
        print("甘孜源失败", file=sys.stderr)

    if not successes:
        print("所有官方源均不可达，保留上次成功快照。", file=sys.stderr)
        return 1

    traffic["generatedAt"] = checked_at
    TRAFFIC_PATH.write_text(json.dumps(traffic, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
