#!/usr/bin/env python3
import argparse
import ast
import json
import re
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin
from html import unescape
from html.parser import HTMLParser
from pathlib import Path


# DEFAULT_URL = "https://www.cms365.cn/question/niscstnr97j2gnxseyik1wlz"
# DEFAULT_URL = "https://www.cms365.cn/question/niscstnr97j2gnxseyik1wlz"
DEFAULT_URL = "https://www.cms365.cn/question/yev22sk9we4ylaemapz9r5w1"

def fetch_html(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
    return raw.decode(charset, errors="replace")


def decode_react_router_payload(encoded_json: str):
    raw = json.loads(encoded_json)
    seen = {}

    def resolve(value):
        if isinstance(value, int):
            if value < 0:
                return None
            if value in seen:
                return seen[value]
            return decode(raw[value], value)
        return decode(value, None)

    def decode(value, index):
        if isinstance(value, dict):
            out = {}
            if index is not None:
                seen[index] = out
            for key_ref, value_ref in value.items():
                if isinstance(key_ref, str) and re.fullmatch(r"_\d+", key_ref):
                    key = resolve(int(key_ref[1:]))
                else:
                    key = key_ref
                out[str(key)] = resolve(value_ref)
            return out
        if isinstance(value, list):
            out = []
            if index is not None:
                seen[index] = out
            out.extend(resolve(item) for item in value)
            return out
        return value

    return resolve(0)


def extract_article_from_stream(html: str) -> dict | None:
    pattern = re.compile(
        r"__reactRouterContext\.streamController\.enqueue\((\"(?:\\.|[^\"\\])*\")\)",
        re.S,
    )
    for match in pattern.finditer(html):
        js_string = match.group(1)
        try:
            payload = ast.literal_eval(js_string)
            decoded = decode_react_router_payload(payload)
        except (SyntaxError, ValueError, json.JSONDecodeError, TypeError):
            continue

        article = (
            decoded.get("loaderData", {})
            .get("pages/question/detail", {})
            .get("article")
        )
        if isinstance(article, dict) and article.get("content"):
            return article
    return None


class ProseTextParser(HTMLParser):
    block_tags = {"h1", "h2", "h3", "h4", "p", "ol", "ul", "li", "blockquote", "pre", "div"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.capture = False
        self.depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        class_name = attrs_dict.get("class", "")
        if not self.capture and tag == "div" and "prose" in class_name.split():
            self.capture = True
            self.depth = 1
            return
        if not self.capture:
            return
        self.depth += 1
        if tag in self.block_tags or tag == "br":
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_endtag(self, tag):
        if not self.capture:
            return
        if tag in self.block_tags:
            self.parts.append("\n")
        self.depth -= 1
        if self.depth <= 0:
            self.capture = False

    def handle_data(self, data):
        if self.capture:
            text = data.strip()
            if text:
                self.parts.append(text)

    def text(self) -> str:
        text = unescape(" ".join(self.parts))
        text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


class ClassTextParser(HTMLParser):
    block_tags = {
        "article",
        "blockquote",
        "br",
        "div",
        "footer",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
    ignored_tags = {"script", "style", "svg"}

    def __init__(self, target_class: str, occurrence: int = 1, exact: bool = False):
        super().__init__(convert_charrefs=True)
        self.target_class = target_class
        self.target_classes = target_class.split()
        self.exact = exact
        self.occurrence = occurrence
        self.seen = 0
        self.capture = False
        self.depth = 0
        self.ignore_depth = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        classes = attrs_dict.get("class", "").split()
        if self.exact:
            class_matched = classes == self.target_classes
        else:
            class_matched = all(target in classes for target in self.target_classes)
        if (
            not self.capture
            and tag == "div"
            and class_matched
        ):
            self.seen += 1
            if self.seen == self.occurrence:
                self.capture = True
                self.depth = 1
            return

        if not self.capture:
            return

        self.depth += 1
        if tag in self.ignored_tags:
            self.ignore_depth += 1
            return
        if tag in self.block_tags:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if not self.capture:
            return

        if self.ignore_depth:
            if tag in self.ignored_tags:
                self.ignore_depth -= 1
        elif tag in self.block_tags:
            self.parts.append("\n")

        self.depth -= 1
        if self.depth <= 0:
            self.capture = False

    def handle_data(self, data):
        if self.capture and not self.ignore_depth:
            text = data.strip()
            if text:
                self.parts.append(text)

    def text(self) -> str:
        text = unescape(" ".join(self.parts))
        text = re.sub(r"[ \t]*\n[ \t]*", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        text = re.sub(r" {2,}", " ", text)
        return text.strip()


def extract_class_text(
    html: str,
    class_name: str,
    occurrence: int = 1,
    exact: bool = False,
) -> str:
    parser = ClassTextParser(class_name, occurrence, exact=exact)
    parser.feed(html)
    return parser.text()


def get_next_url(article: dict, current_url: str) -> str:
    next_article = article.get("nextArticle")
    if isinstance(next_article, dict) and next_article.get("id"):
        return urljoin(current_url, f"/question/{next_article['id']}")
    return ""


def safe_filename(value: str, fallback: str) -> str:
    value = re.sub(r"[^0-9A-Za-z._-]+", "_", value).strip("._-")
    return value or fallback


def article_output_base(output_dir: Path, article: dict, index: int) -> Path:
    article_id = safe_filename(str(article.get("id") or ""), f"page_{index:03d}")
    return output_dir / f"{index:03d}_{article_id}"


def extract_article_from_html(html: str) -> dict:
    title_match = re.search(r"<title>(.*?)</title>", html, flags=re.S | re.I)
    title = re.sub(r"\s+-\s+问题详情.*$", "", unescape(title_match.group(1))).strip() if title_match else ""

    parser = ProseTextParser()
    parser.feed(html)
    content = parser.text()
    return {"title": title, "content": content}


def save_outputs(article: dict, output_base: Path) -> None:
    title = (article.get("title") or "").strip()
    content = (article.get("content") or "").strip()

    md_text = f"# {title}\n\n{content}\n" if title else f"{content}\n"
    output_base.with_suffix(".md").write_text(md_text, encoding="utf-8-sig")
    output_base.with_suffix(".json").write_text(
        json.dumps(article, ensure_ascii=False, indent=2),
        encoding="utf-8-sig",
    )
    class_text = (article.get("class_text") or "").strip()
    if class_text:
        output_base.with_suffix(".class.txt").write_text(
            class_text + "\n",
            encoding="utf-8-sig",
        )

    card_body_text = (article.get("card_body_text") or "").strip()
    if card_body_text:
        output_base.with_suffix(".card.txt").write_text(
            card_body_text + "\n",
            encoding="utf-8-sig",
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch a CMS365 question page.")
    parser.add_argument("url", nargs="?", default=DEFAULT_URL, help="Question page URL")
    parser.add_argument(
        "-o",
        "--output",
        default="cms365_question",
        help="Output file base name, without extension",
    )
    parser.add_argument(
        "--output-dir",
        default="cms365_questions",
        help="Directory used when crawling multiple questions",
    )
    parser.add_argument(
        "--class-name",
        default="ant-card-body",
        help="CSS class name to extract as plain text",
    )
    parser.add_argument(
        "--occurrence",
        type=int,
        default=1,
        help="Which matching class occurrence to extract, starting from 1",
    )
    parser.add_argument(
        "--crawl-next",
        action="store_true",
        help="Follow the next-question link until no next question is found",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=2.0,
        help="Seconds to wait before fetching the next question",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=50,
        help="Maximum number of questions to crawl when --crawl-next is enabled",
    )
    args = parser.parse_args()

    if args.max_pages < 1:
        print("--max-pages must be at least 1.", file=sys.stderr)
        return 1

    current_url = args.url
    visited = set()
    articles = []

    for index in range(1, args.max_pages + 1):
        if current_url in visited:
            print(f"Stop: repeated URL detected: {current_url}", file=sys.stderr)
            break
        visited.add(current_url)

        try:
            html = fetch_html(current_url)
        except urllib.error.URLError as exc:
            print(f"Fetch failed: {exc}", file=sys.stderr)
            return 1

        article = extract_article_from_stream(html) or extract_article_from_html(html)
        article["url"] = current_url
        article["class_name"] = args.class_name
        article["class_text"] = extract_class_text(
            html,
            args.class_name,
            occurrence=args.occurrence,
        )
        article["navigation_text"] = extract_class_text(
            html,
            "flex flex-col gap-6",
            exact=True,
        )
        article["next_url"] = get_next_url(article, current_url)
        article["has_next_question"] = bool(article["next_url"])
        if args.class_name == "ant-card-body":
            article["card_body_text"] = article["class_text"]

        if not article.get("content"):
            print("No article content found.", file=sys.stderr)
            return 2

        articles.append(article)

        if args.crawl_next:
            output_dir = Path(args.output_dir)
            output_dir.mkdir(parents=True, exist_ok=True)
            output_base = article_output_base(output_dir, article, index)
        else:
            output_base = Path(args.output)
        save_outputs(article, output_base)

        print(f"[{index}] Title: {article.get('title', '').strip()}")
        print(f"[{index}] Has next question: {article['has_next_question']}")
        if not args.crawl_next or not article["next_url"]:
            break

        print(f"[{index}] Next URL: {article['next_url']}")
        time.sleep(args.delay)
        current_url = article["next_url"]

    if args.crawl_next:
        output_dir = Path(args.output_dir)
        all_json = output_dir / "all_questions.json"
        all_json.write_text(
            json.dumps(articles, ensure_ascii=False, indent=2),
            encoding="utf-8-sig",
        )
        print(f"All questions saved to: {all_json}")
    else:
        print(f"Markdown saved to: {Path(args.output).with_suffix('.md')}")
        print(f"JSON saved to: {Path(args.output).with_suffix('.json')}")
        if articles and articles[0].get("class_text"):
            print(f"Class text saved to: {Path(args.output).with_suffix('.class.txt')}")
        if articles and articles[0].get("card_body_text"):
            print(f"Card text saved to: {Path(args.output).with_suffix('.card.txt')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
