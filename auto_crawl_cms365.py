#!/usr/bin/env python3
import argparse
import json
import re
import sys
import time
import urllib.error
from pathlib import Path

from fetch_cms365_question import (
    DEFAULT_URL,
    article_output_base,
    extract_article_from_html,
    extract_article_from_stream,
    extract_class_text,
    fetch_html,
    get_next_url,
    save_outputs,
)


SUMMARY_NAME = "all_questions.json"


def normalize_text(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def is_last_question(article: dict) -> bool:
    navigation_text = normalize_text(article.get("navigation_text", ""))
    return "下一题：没有了" in navigation_text or not article.get("next_url")


def load_existing(summary_path: Path) -> list[dict]:
    if not summary_path.exists():
        return []
    return json.loads(summary_path.read_text(encoding="utf-8-sig"))


def write_summary(summary_path: Path, articles: list[dict]) -> None:
    summary_path.write_text(
        json.dumps(articles, ensure_ascii=False, indent=2),
        encoding="utf-8-sig",
    )


def parse_question(url: str, class_name: str, occurrence: int) -> dict:
    html = fetch_html(url)
    article = extract_article_from_stream(html) or extract_article_from_html(html)
    article["url"] = url
    article["class_name"] = class_name
    article["class_text"] = extract_class_text(
        html,
        class_name,
        occurrence=occurrence,
    )
    article["navigation_text"] = extract_class_text(
        html,
        "flex flex-col gap-6",
        exact=True,
    )
    article["next_url"] = get_next_url(article, url)
    article["has_next_question"] = not is_last_question(article)
    if class_name == "ant-card-body":
        article["card_body_text"] = article["class_text"]
    return article


def next_start_url(start_url: str, articles: list[dict]) -> str:
    if not articles:
        return start_url
    last = articles[-1]
    if is_last_question(last):
        return ""
    return last.get("next_url") or ""


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Auto crawl CMS365 questions, resume if interrupted, and stop at 下一题：没有了."
    )
    parser.add_argument("url", nargs="?", default=DEFAULT_URL, help="Start question URL")
    parser.add_argument("--output-dir", default="cms365_questions", help="Output directory")
    parser.add_argument("--delay", type=float, default=2.0, help="Delay seconds between pages")
    parser.add_argument("--class-name", default="ant-card-body", help="Class to extract as text")
    parser.add_argument("--occurrence", type=int, default=1, help="Class occurrence, starting from 1")
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="Maximum pages to fetch in this run. 0 means unlimited.",
    )
    parser.add_argument(
        "--restart",
        action="store_true",
        help="Ignore existing all_questions.json and crawl from the start URL",
    )
    args = parser.parse_args()

    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    summary_path = output_dir / SUMMARY_NAME

    articles = [] if args.restart else load_existing(summary_path)
    current_url = args.url if args.restart else next_start_url(args.url, articles)
    if not current_url:
        print("Already finished: summary shows 下一题：没有了.")
        return 0

    visited = {item.get("url") for item in articles if item.get("url")}
    index = len(articles) + 1
    fetched_count = 0

    while current_url:
        if args.max_pages and fetched_count >= args.max_pages:
            print(f"Stop: reached --max-pages={args.max_pages}")
            break

        if current_url in visited:
            print(f"Stop: repeated URL detected: {current_url}", file=sys.stderr)
            break

        try:
            article = parse_question(current_url, args.class_name, args.occurrence)
        except urllib.error.URLError as exc:
            print(f"Fetch failed: {exc}", file=sys.stderr)
            return 1

        if not article.get("content"):
            print(f"No article content found: {current_url}", file=sys.stderr)
            return 2

        output_base = article_output_base(output_dir, article, index)
        save_outputs(article, output_base)

        articles.append(article)
        visited.add(current_url)
        fetched_count += 1
        write_summary(summary_path, articles)

        print(f"[{index}] {article.get('title', '').strip()}")
        print(f"[{index}] navigation: {article.get('navigation_text', '').strip()}")

        if is_last_question(article):
            print(f"[{index}] Stop: 下一题：没有了")
            break

        current_url = article["next_url"]
        print(f"[{index}] Next: {current_url}")
        time.sleep(args.delay)
        index += 1

    print(f"Saved summary: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
