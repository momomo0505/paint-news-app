"""
「過去に載せた記事を除く」処理のオフラインテスト
================================================================

使い方:
    python -X utf8 tests/test_dedup_history.py

確認すること（ネット接続・API キー不要）:
    - 載せた記事の記録（docs/articles-日付.json）に国内ニュースも保存されること
    - 記録にある記事（URL が同じ／見出しがほぼ同じ）が、次の号の候補から外れること
    - 別の記事は外れないこと
    - 型が同じで数字だけ違う見出し（株価・連載の第○回など）は別の記事として残ること
    - 今日の号を作り直すときは、今日の記録とは比べないこと
    - さかのぼる号数（国内は 12 号分）が効くこと
    - 実際の docs/ の記録に、過去の国内ニュースが入っていること
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import scripts.main as main_module
from scripts.collect_news import Article
from scripts.config import DOMESTIC_HISTORY_WEEKS
from scripts.dedup_history import filter_already_published, load_published_history

JST = timezone(timedelta(hours=9))

_passed = 0
_failed = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global _passed, _failed
    if condition:
        _passed += 1
        print(f"  OK   {name}")
    else:
        _failed += 1
        print(f"  FAIL {name}  {detail}")


def art(title: str, url: str, source: str = "テスト媒体") -> Article:
    """テスト用の記事を作る（国内記事と同じく title_ja には title を入れる）。"""
    a = Article(title=title, description="", url=url, source=source, published_at="2026-11-20T09:00:00+09:00")
    a.title_ja = title
    return a


def write_week(docs: Path, date: str, entries: list[dict]) -> None:
    """過去の号の記録ファイルを作る。"""
    (docs / f"articles-{date}.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def test_save_includes_domestic() -> None:
    print("--- 記録ファイルに国内ニュースも保存される ---")
    with tempfile.TemporaryDirectory() as tmp:
        docs = Path(tmp)
        original = main_module.DOCS_DIR
        main_module.DOCS_DIR = docs  # テスト中だけ保存先を一時フォルダに変える
        try:
            main_module._save_articles_json(
                {
                    "海外": [art("PPG launches new coating", "https://example.com/en/1")],
                    "話題": [art("核融合の新型炉が稼働", "https://example.com/topic/1")],
                    "国内": [
                        art("関西ペイント、愛知ステーションを開設", "https://example.com/ja/1"),
                        art("塗料メーカー各社の決算", "https://example.com/ja/2"),
                    ],
                }
            )
        finally:
            main_module.DOCS_DIR = original

        today = datetime.now(JST).strftime("%Y-%m-%d")
        saved = json.loads((docs / f"articles-{today}.json").read_text(encoding="utf-8"))
        sections = [e.get("section") for e in saved]
        check("4 件すべて保存される", len(saved) == 4, str(sections))
        check("国内が 2 件入っている", sections.count("国内") == 2, str(sections))
        check("海外・話題も今までどおり入っている", "海外" in sections and "話題" in sections, str(sections))
        check("URL と見出しが残っている", saved[2]["url"] == "https://example.com/ja/1" and "関西ペイント" in saved[2]["title"])

        # 今日の号を作り直すときは、今日の記録とは比べない（比べると全部消えてしまう）
        same_day = load_published_history(docs, exclude_date=today, n_weeks=4)
        check("今日の記録は照合相手に入らない", same_day == [], str(len(same_day)))
        next_week = load_published_history(docs, exclude_date="2099-01-01", n_weeks=4)
        check("別の日からは照合相手になる", len(next_week) == 4, str(len(next_week)))


def test_filter_domestic() -> None:
    print("--- 過去に載せた国内記事が外れる ---")
    with tempfile.TemporaryDirectory() as tmp:
        docs = Path(tmp)
        write_week(docs, "2026-11-23", [
            {"title": "『ジムニーノマド』の7色を新規収録！ 塗装済みグリル「Su11」全16色を発売",
             "title_ja": "『ジムニーノマド』の7色を新規収録！ 塗装済みグリル「Su11」全16色を発売",
             "url": "https://example.com/jimny", "section": "国内"},
            {"title": "日本ペイント、蘭アクゾの東南アジア事業を買収 2160億円 - Reuters",
             "title_ja": "日本ペイント、蘭アクゾの東南アジア事業を買収 2160億円 - Reuters",
             "url": "https://example.com/akzo", "section": "国内"},
            {"title": "塗料メーカー各社の2026年４～９月期決算",
             "title_ja": "塗料メーカー各社の2026年４～９月期決算",
             "url": "https://example.com/kessan-q2", "section": "国内"},
        ])
        past = load_published_history(docs, exclude_date="2026-11-30", n_weeks=DOMESTIC_HISTORY_WEEKS)
        check("記録を 3 件読み込める", len(past) == 3, str(len(past)))
        check("title と title_ja が同じなら 2 回比べない", all(p.title_ja == "" for p in past))

        candidates = [
            # URL が同じ（末尾スラッシュ・大文字小文字の違いは同じとみなす）
            art("見出しが変わっていても URL が同じなら同じ記事", "https://Example.com/jimny/"),
            # Google ニュース経由で URL は違うが、見出しが同じ（媒体名の付き方だけ違う）
            art("日本ペイント、蘭アクゾの東南アジア事業を買収 2160億円 - ロイター", "https://news.google.com/rss/articles/XXX"),
            # 別の記事（同じ会社の別ニュース）
            art("日本ペイント、水性カラーベース「nax E-CUBE WBX」第二弾を発売", "https://example.com/nax"),
            # 別の記事（新しい話題）
            art("旭サナック、粉体塗装ブースの新型を発表", "https://example.com/sunac"),
        ]
        kept, excluded = filter_already_published(candidates, past, language="ja")
        kept_titles = [a.title[:16] for a in kept]
        check("過去に載せた 2 件が外れる", len(excluded) == 2, str([a.title[:16] for a in excluded]))
        check("URL が同じ記事が外れる", candidates[0] in excluded)
        check("見出しが同じ記事が外れる", candidates[1] in excluded)
        check("同じ会社の別ニュースは残る", candidates[2] in kept, str(kept_titles))
        check("新しい話題は残る", candidates[3] in kept, str(kept_titles))


def test_distinguish_numbers() -> None:
    print("--- 型が同じで数字だけ違う見出しは別の記事として残す ---")
    with tempfile.TemporaryDirectory() as tmp:
        docs = Path(tmp)
        write_week(docs, "2026-09-14", [
            {"title": "【アナリスト評価】日本ペイントＨ、レーティング強気に引上げ、目標株価1,440円に引上げ（日系大手証券）(アイフィス株予報)",
             "url": "https://example.com/analyst-0914", "section": "国内"},
            {"title": "塗装と腐食の関係性 ⑳めっきの基本",
             "url": "https://example.com/column-20", "section": "国内"},
            {"title": "アスエネ、日本ペイントグループにサステナビリティAIプラットフォーム「ASUENE」を導入",
             "url": "https://example.com/asuene", "section": "国内"},
            {"title": "日本ペイント、蘭アクゾの東南アジア事業を買収 2160億円",
             "url": "https://example.com/akzo", "section": "国内"},
        ])
        past = load_published_history(docs, exclude_date="2026-11-30", n_weeks=DOMESTIC_HISTORY_WEEKS)

        analyst = art(
            "【アナリスト評価】日本ペイントＨ、レーティング強気を継続、目標株価1,840円に引上げ（米系大手証券）(アイフィス株予報) - Yahoo!ファイナンス",
            "https://news.google.com/rss/articles/A1",
        )
        column = art("塗装と腐食の関係性 ㉑めっきの種類", "https://example.com/column-21")
        asuene = art(
            "アスエネ、日本ペイントHDの国内グループ会社がサステナビリティAIプラットフォーム「ASUENE」を導入 - 日本経済新聞",
            "https://news.google.com/rss/articles/A2",
        )
        akzo_fullwidth = art("日本ペイント、蘭アクゾの東南アジア事業を買収 ２１６０億円 - Reuters", "https://news.google.com/rss/articles/A3")
        candidates = [analyst, column, asuene, akzo_fullwidth]

        kept, excluded = filter_already_published(list(candidates), past, language="ja", distinguish_numbers=True)
        check("株価の数字が違う記事は残る", analyst in kept)
        check("連載の次の回（⑳→㉑）は残る", column in kept)
        check("数字が無く見出しがほぼ同じ記事は外れる", asuene in excluded)
        check("全角・半角の違いだけなら同じ数字とみなして外れる", akzo_fullwidth in excluded)

        # 数字を見ない今までの動き（海外・話題の欄はこちら）は変えていない
        kept_old, _ = filter_already_published(list(candidates), past, language="ja")
        check("（参考）数字を見ない設定だと株価の記事は外れてしまう", analyst not in kept_old)


def test_history_weeks() -> None:
    print("--- さかのぼる号数 ---")
    with tempfile.TemporaryDirectory() as tmp:
        docs = Path(tmp)
        # 2026-11-23 から 1 週ずつさかのぼって 14 号分の記録を作る
        latest = datetime(2026, 11, 23)
        for i in range(14):
            date = (latest - timedelta(days=7 * i)).strftime("%Y-%m-%d")
            write_week(docs, date, [
                {"title": f"第{i}号の国内記事", "title_ja": f"第{i}号の国内記事",
                 "url": f"https://example.com/week{i}", "section": "国内"},
            ])

        check("国内は 12 号分さかのぼる設定", DOMESTIC_HISTORY_WEEKS == 12, str(DOMESTIC_HISTORY_WEEKS))
        long_history = load_published_history(docs, exclude_date="2026-11-30", n_weeks=DOMESTIC_HISTORY_WEEKS)
        short_history = load_published_history(docs, exclude_date="2026-11-30", n_weeks=4)
        check("12 号分を読み込む", len(long_history) == 12, str(len(long_history)))
        check("他の欄は今までどおり 4 号分", len(short_history) == 4, str(len(short_history)))

        # 8 号前（約 2 か月前）に載せた記事が検索結果に戻ってきた場合
        returned = [art("数週おきに戻ってくる記事", "https://example.com/week8")]
        kept_long, _ = filter_already_published(list(returned), long_history, language="ja")
        kept_short, _ = filter_already_published(list(returned), short_history, language="ja")
        check("12 号分なら 8 号前の記事も外れる", kept_long == [])
        check("（参考）4 号分だと外れず再掲になる", len(kept_short) == 1)

        # 13 号前の記事は対象外（記録が際限なく増えないようにするための区切り）
        old = [art("13号前の記事", "https://example.com/week13")]
        kept_old, _ = filter_already_published(list(old), long_history, language="ja")
        check("13 号前の記事は対象外", len(kept_old) == 1)


def test_real_history_has_domestic() -> None:
    print("--- 実際の docs/ の記録 ---")
    docs = ROOT / "docs"
    files = sorted(docs.glob("articles-*.json"))[-DOMESTIC_HISTORY_WEEKS:]
    if not files:
        print("  SKIP 記録ファイルがありません")
        return
    missing = []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not any(e.get("section") == "国内" and e.get("url") for e in data):
            missing.append(f.name)
    check(f"直近 {len(files)} 号すべてに国内ニュースの記録がある", not missing, str(missing))

    # 実際に 4 回載ってしまった記事が、記録と照合すると外れること
    # （このテストが数か月後に失敗しないよう、ここだけ 1 年分以上さかのぼって確認する）
    past = load_published_history(docs, exclude_date="2099-01-01", n_weeks=60)
    repeat = [art(
        "日本ペイント、2026年1～6月で新規客への水性塗料販売が初の半数超え 中東情勢影響か - 日刊自動車新聞",
        "https://news.google.com/rss/articles/DUMMY",
    )]
    kept, excluded = filter_already_published(repeat, past, language="ja")
    check("何度も載った記事が外れる", len(excluded) == 1 and not kept)


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    test_save_includes_domestic()
    test_filter_domestic()
    test_distinguish_numbers()
    test_history_weeks()
    test_real_history_has_domestic()

    print(f"\n結果: OK {_passed} / FAIL {_failed}")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
