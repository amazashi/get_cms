# get_cms

CMS365 question crawler and JSON-to-Markdown converter.

## Crawl with resume

```powershell
python .\auto_crawl_cms365.py "https://www.cms365.cn/question/niscstnr97j2gnxseyik1wlz"
```

Useful options:

```powershell
python .\auto_crawl_cms365.py "URL" --output-dir cms365_questions
python .\auto_crawl_cms365.py "URL" --restart
python .\auto_crawl_cms365.py "URL" --delay 5
python .\auto_crawl_cms365.py "URL" --max-pages 1
```

## Convert JSON to Markdown

Split one JSON list into multiple Markdown files:

```powershell
python .\json_to_md.py .\cms365_questions\all_questions.json
```

Merge one JSON list into a single Markdown file:

```powershell
python .\json_to_md.py .\cms365_questions\all_questions.json --single -o .\cms365_questions\agent面试题.md
```

