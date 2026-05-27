#!/usr/bin/env python3
import argparse
import json
import re
import sys
from pathlib import Path


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def safe_filename(value: str, fallback: str) -> str:
    value = re.sub(r"[^0-9A-Za-z._-]+", "_", value or "").strip("._-")
    return value or fallback


def markdown_from_article(article: dict, content_field: str = "content") -> str:
    title = (article.get("title") or "").strip()
    content = (article.get(content_field) or article.get("content") or "").strip()

    if title and content.startswith("#"):
        return f"# {title}\n\n{content}\n"
    if title:
        return f"# {title}\n\n{content}\n"
    return f"{content}\n"


def markdown_from_articles(articles: list[dict], content_field: str = "content") -> str:
    parts = []
    for index, article in enumerate(articles, start=1):
        if not isinstance(article, dict):
            continue
        parts.append(markdown_from_article(article, content_field).strip())
    return "\n\n---\n\n".join(part for part in parts if part).strip() + "\n"


def output_path_for_article(output_dir: Path, article: dict, index: int) -> Path:
    article_id = safe_filename(str(article.get("id") or ""), f"page_{index:03d}")
    return output_dir / f"{index:03d}_{article_id}.md"


def convert_article(article: dict, output_path: Path, content_field: str) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        markdown_from_article(article, content_field),
        encoding="utf-8-sig",
    )


def convert_articles_to_single_md(
    articles: list[dict],
    output_path: Path,
    content_field: str,
) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        markdown_from_articles(articles, content_field),
        encoding="utf-8-sig",
    )
    return output_path


def convert_json_file(
    input_path: Path,
    output: Path | None,
    content_field: str,
    single: bool = False,
) -> list[Path]:
    data = read_json(input_path)
    written = []

    if isinstance(data, list):
        if single:
            md_path = output or input_path.with_suffix(".md")
            written.append(convert_articles_to_single_md(data, md_path, content_field))
            return written

        output_dir = output or input_path.with_suffix("")
        output_dir.mkdir(parents=True, exist_ok=True)
        for index, article in enumerate(data, start=1):
            if not isinstance(article, dict):
                continue
            md_path = output_path_for_article(output_dir, article, index)
            convert_article(article, md_path, content_field)
            written.append(md_path)
        return written

    if isinstance(data, dict):
        md_path = output or input_path.with_suffix(".md")
        convert_article(data, md_path, content_field)
        written.append(md_path)
        return written

    raise ValueError(f"Unsupported JSON root type: {type(data).__name__}")


def convert_directory(
    input_dir: Path,
    output: Path,
    content_field: str,
    single: bool = False,
) -> list[Path]:
    written = []
    json_files = sorted(
        path for path in input_dir.glob("*.json") if path.name != "all_questions.json"
    )
    if single:
        articles = []
        for json_path in json_files:
            data = read_json(json_path)
            if isinstance(data, dict):
                articles.append(data)
            elif isinstance(data, list):
                articles.extend(item for item in data if isinstance(item, dict))
        written.append(convert_articles_to_single_md(articles, output, content_field))
        return written

    for json_path in json_files:
        md_path = output / f"{json_path.stem}.md"
        written.extend(convert_json_file(json_path, md_path, content_field))
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description="Convert CMS365 JSON files to Markdown.")
    parser.add_argument(
        "input",
        nargs="?",
        default="cms365_questions/all_questions.json",
        help="Input JSON file or directory",
    )
    parser.add_argument(
        "-o",
        "--output",
        help="Output Markdown file for single JSON, or output directory for list/directory input",
    )
    parser.add_argument(
        "--field",
        default="content",
        choices=["content", "class_text", "card_body_text"],
        help="JSON field used as Markdown body",
    )
    parser.add_argument(
        "--single",
        action="store_true",
        help="Merge a JSON list or directory into one Markdown file",
    )
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output) if args.output else None

    try:
        if input_path.is_dir():
            if args.single:
                output = output_path or input_path / "all.md"
            else:
                output = output_path or input_path / "md"
            written = convert_directory(input_path, output, args.field, args.single)
        else:
            written = convert_json_file(input_path, output_path, args.field, args.single)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"Convert failed: {exc}", file=sys.stderr)
        return 1

    print(f"Converted {len(written)} markdown file(s).")
    for path in written[:10]:
        print(path)
    if len(written) > 10:
        print(f"... and {len(written) - 10} more")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
