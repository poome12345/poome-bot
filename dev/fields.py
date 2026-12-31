"""Which parts of its questions Metaculus sends this bot. Prints names and counts, never a text.

    METACULUS_TOKEN=... python dev/fields.py bot-testing-area minibench

Or on GitHub: Actions > Replay, with `dry_run` and `list_only` ticked and the tournaments under `rounds`.
"""

import os
import sys

import requests

API = "https://www.metaculus.com/api"
ASKS = {
    "asked plainly": {},
    "with_cp": {"with_cp": "true"},
    "include_descriptions": {"include_descriptions": "true"},
    "both": {"with_cp": "true", "include_descriptions": "true"},
}


def questions(posts: list[dict]) -> list[dict]:
    groups = [(post.get("group_of_questions") or {}).get("questions", []) for post in posts]
    return [post["question"] for post in posts if post.get("question")] + [q for group in groups for q in group]


def parts(found: list[dict]) -> str:
    have = {
        "rules": [(q.get("resolution_criteria") or "").strip() for q in found],
        "background": [(q.get("description") or "").strip() for q in found],
        "crowd": [any((way or {}).get("latest") for way in (q.get("aggregations") or {}).values()) for q in found],
        "answer": [q.get("resolution") is not None for q in found],
        "own forecast": [(q.get("my_forecasts") or {}).get("latest") for q in found],
    }
    return f"{len(found)} questions, with " + ", ".join(f"{name} {sum(map(bool, all_))}" for name, all_ in have.items())


def main(tournaments: list[str]) -> None:
    session = requests.Session()
    session.headers.update({"Authorization": f"Token {os.environ['METACULUS_TOKEN']}", "Accept-Language": "en"})

    def get(path: str, params: dict) -> dict:
        response = session.get(f"{API}{path}", params=params, timeout=60)
        if response.status_code != 200:
            print(f"  {path} HTTP {response.status_code}")
        return response.json() if response.status_code == 200 else {}

    for tournament in tournaments:
        for status in ("open", "closed", "resolved"):
            print(f"\n{tournament}, {status}")
            first = None
            for name, params in ASKS.items():
                asked = {"tournaments": tournament, "statuses": status, "order_by": "-open_time", "limit": 20}
                listed = get("/posts/", {**asked, **params})
                posts = listed.get("results", [])
                first = first or next(iter(posts), None)
                print(f"  list, {name}: {parts(questions(posts))} (of {listed.get('count')} posts)")
            for name, params in ASKS.items() if first else ():
                post = get(f"/posts/{first['id']}/", params)
                print(f"  page of post {first['id']}, {name}: {parts(questions([post]))}")
                if name == "asked plainly":
                    asked = (questions([post]) or [{}])[0]
                    print("    empty:", ", ".join(sorted(k for k, v in asked.items() if v in (None, "", [], {}))))
                    print("    filled:", ", ".join(sorted(k for k, v in asked.items() if v not in (None, "", [], {}))))


if __name__ == "__main__":
    main(" ".join(sys.argv[1:]).split() or ["bot-testing-area", "minibench"])
