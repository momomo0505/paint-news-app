"""
「気になる話題」機能のオフラインテスト
================================================================

使い方:
    python -X utf8 tests/test_general_topics.py

確認すること（ネット接続・API キー不要）:
    - docs/manual_topics.json の読み込み（形式の揺れ・未掲載だけを返す）
    - 掲載済みマーク（published 日付の書き込み）
    - 記事ページ HTML からの見出し・概要・媒体名・日付の取り出し
      （og:title は「｜」を含んでもそのまま使う、<title> だけならサイト名を落とす）
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.collect_news import Article, _is_listing_page_title
from scripts.config import DOMESTIC_SITE_SPECIFIC_KEYWORDS, GENERAL_TOPIC_RSS_KEYWORDS
from scripts.general_topics import (
    _looks_like_market_report,
    drop_articles_matching_manual,
    drop_duplicate_topics,
    is_same_topic,
    is_stale_topic,
    load_manual_topics,
    load_published_manual_domestic,
    mark_manual_topics_published,
    parse_article_metadata,
    strip_source_suffix,
)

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


def test_manual_topics_file() -> None:
    print("--- 手動登録ファイル ---")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "manual_topics.json"

        # 存在しないファイル → 空リスト
        check("ファイル無しは空", load_manual_topics(path) == [])

        # 辞書形式・URL文字列だけ・掲載済み・不正行が混在
        path.write_text(
            json.dumps(
                {
                    "_使い方": "メモ",
                    "topics": [
                        {"url": "https://example.com/a", "note": "A"},
                        "https://example.com/b",
                        {"url": "https://example.com/c", "published": "2026-10-12"},
                        {"url": "not-a-url"},
                        123,
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        pending = load_manual_topics(path)
        urls = [e["url"] for e in pending]
        check("未掲載の2件だけ返る", urls == ["https://example.com/a", "https://example.com/b"], str(urls))
        check("note が保持される", pending[0].get("note") == "A")

        # 掲載済みマーク（末尾スラッシュの違いも同一視）
        mark_manual_topics_published(["https://example.com/a/"], "2026-10-19", path)
        saved = json.loads(path.read_text(encoding="utf-8"))
        a_entry = next(e for e in saved["topics"] if e["url"] == "https://example.com/a")
        check("published が書き込まれる", a_entry.get("published") == "2026-10-19", str(a_entry))
        check("残りは未掲載のまま", [e["url"] for e in load_manual_topics(path)] == ["https://example.com/b"])
        # 同じ日付のレポートを作り直すときは、その日に掲載済みの分も対象に戻す
        same_day = [e["url"] for e in load_manual_topics(path, report_date="2026-10-19")]
        check("同じ日の再生成では掲載済み分も含む", same_day == ["https://example.com/a", "https://example.com/b"], str(same_day))
        other_day = [e["url"] for e in load_manual_topics(path, report_date="2026-10-26")]
        check("別の日なら掲載済み分は含まない", other_day == ["https://example.com/b"], str(other_day))

        # 壊れた JSON でも落ちない
        path.write_text("{ broken", encoding="utf-8")
        check("壊れたJSONは空扱い", load_manual_topics(path) == [])


def test_parse_metadata() -> None:
    print("--- 記事メタ情報の抽出 ---")

    html_og = """
    <html><head>
      <title>テスラの空飛ぶロードスター | TRANS CAR</title>
      <meta property="og:title" content="テスラの空飛ぶロードスター｜飛行デモ動画とRocket仕様の仕組みを解説">
      <meta property="og:description" content="テスラが新型ロードスターの発表会で空中に浮く実演を披露。">
      <meta property="og:site_name" content="TRANS CAR">
      <meta property="article:published_time" content="2026-10-16T22:08:55+09:00">
    </head><body></body></html>
    """
    meta = parse_article_metadata(html_og, "https://transcarweb.com/x/")
    check(
        "og:title は「｜」を含んでもそのまま",
        meta["title"] == "テスラの空飛ぶロードスター｜飛行デモ動画とRocket仕様の仕組みを解説",
        meta["title"],
    )
    check("og:description を取得", meta["description"].startswith("テスラが新型"), meta["description"])
    check("og:site_name を媒体名に", meta["source"] == "TRANS CAR", meta["source"])
    check("公開日を取得", meta["published_at"].startswith("2026-10-16"), meta["published_at"])

    html_title_only = """
    <html><head><title>H3ロケット10号機 打ち上げ成功 - TBS NEWS DIG</title>
    <meta name="description" content="H3ロケット10号機が打ち上げられました。"></head><body></body></html>
    """
    meta = parse_article_metadata(html_title_only, "https://newsdig.tbs.co.jp/articles/1")
    check("<title> のサイト名を落とす", meta["title"] == "H3ロケット10号機 打ち上げ成功", meta["title"])
    check("name=description を取得", "H3ロケット" in meta["description"], meta["description"])
    check("site_name が無ければドメイン", meta["source"] == "newsdig.tbs.co.jp", meta["source"])


def _art(title: str, url: str) -> Article:
    return Article(title=title, description="", url=url, source="test", published_at="2026-10-18T00:00:00+09:00")


def test_duplicate_topics() -> None:
    print("--- 同じ話題の判定 ---")

    # 同じ出来事（媒体違い・言い回し違い）
    check(
        "テスラ空飛ぶロードスター（媒体違い）",
        is_same_topic(
            "テスラの空飛ぶロードスター｜飛行デモ動画とRocket仕様の仕組みを解説",
            "テスラ、新型ロードスターの飛行デモを公開 空飛ぶクルマ時代へ",
        ),
    )
    check(
        "H3ロケット10号機（見出し違い）",
        is_same_topic(
            "H3ロケット10号機 打ち上げ成功 火星衛星探査機MMXを搭載",
            "火星衛星探査機MMXを載せたH3ロケット10号機、打ち上げに成功",
        ),
    )
    # 見出しの文字は似ていなくても、特徴的な語を共有していれば同じ話題
    check(
        "核融合（出資ニュース vs 新理論）は同じ話題",
        is_same_topic(
            "【日本発の次世代エネルギー】富士電機が核融合ベンチャーに出資！「2030年代発電」へ本格始動",
            "核融合炉の常識を覆す新理論、「先に加熱、後から燃料投入」で点火に必要なエネルギーを削減か",
        ),
    )
    check(
        "全固体電池（トヨタ vs 中国動向）は同じ話題",
        is_same_topic(
            "トヨタ、アリーン搭載車拡大 全固体電池も実用化",
            "全固体電池、2027～28年が実用化の節目に 中国は2030年目標、日韓勢も開発加速",
        ),
    )
    check(
        "空飛ぶクルマ（テスラ vs eVTOL実証）は同じテーマ",
        is_same_topic(
            "テスラの空飛ぶロードスター｜飛行デモ動画とRocket仕様の仕組みを解説",
            "空飛ぶクルマ、米26州で社会実装向け実証 中東では2026年にジョビーが商用運航",
        ),
    )
    check(
        "ロケット打ち上げ（JAXA vs スペースX）は同じテーマ",
        is_same_topic(
            "ロケット「イプシロンS」に模擬衛星搭載 JAXA、26年度打ち上げ",
            "スペースXがスターリンク衛星27機を軌道投入 ファルコン9の第1段は20回目の飛行",
        ),
    )
    # 分野が同じだけの別の話題は重複にしない
    check(
        "別の話題（EV同士）は重複にしない",
        not is_same_topic(
            "トヨタ、アリーン搭載車拡大 全固体電池も実用化",
            "日産、新型リーフの航続距離を700kmに延長",
        ),
    )
    check(
        "別の話題（空飛ぶクルマ vs ロケット）は重複にしない",
        not is_same_topic(
            "空飛ぶクルマ、米26州で社会実装向け実証",
            "H3ロケット10号機 打ち上げ成功",
        ),
    )

    # リストから重複を落とす（先頭優先・除外リストも考慮）
    arts = [
        _art("テスラ、新型ロードスターの飛行デモを公開", "https://a/1"),
        _art("H3ロケット10号機 打ち上げ成功 火星衛星探査機MMXを搭載", "https://a/2"),
        _art("火星衛星探査機MMXを載せたH3ロケット10号機、打ち上げに成功", "https://a/3"),
        _art("ヒューマノイドロボットが工場で検品作業を開始", "https://a/4"),
    ]
    kept = drop_duplicate_topics(arts, exclude_titles=["テスラの空飛ぶロードスター｜飛行デモ動画を解説"])
    urls = [a.url for a in kept]
    check("手動登録と同じ話題を除外", "https://a/1" not in urls, str(urls))
    check("同じ出来事は先頭の1件だけ残す", urls == ["https://a/2", "https://a/4"], str(urls))

    print("--- 市場レポートっぽい見出しの除外 ---")
    check(
        "市場規模○○億ドルは除外",
        _looks_like_market_report("産業AIが「工場の頭脳」へ進化―製造業コパイロット市場、2035年に200億米ドル規模へ拡大"),
    )
    check("市場予測レポートは除外", _looks_like_market_report("空飛ぶクルマ市場の予測レポート2035年版を発行"))
    check("普通のニュースは残す", not _looks_like_market_report("トヨタ、アリーン搭載車拡大 全固体電池も実用化"))
    check("「市場」を含む普通の見出しは残す", not _looks_like_market_report("日産、新型リーフを欧州市場に投入"))


def test_stale_topics() -> None:
    print("--- 古くなった話題の除外 ---")
    stale = [
        "テスラの「空飛ぶクルマ」なぜ飛べる？ 新型「ロードスター」の驚きの仕組みとは！",
        "テスラの新型「ロードスター」はなぜ飛べるのか？ その仕組みを物理学で読み解く",
        "テスラが新型ロードスターの発表会で空中に浮く実演を披露",
        "Tesla Roadster flying demo stuns audience",
    ]
    for t in stale:
        check(f"除外: {t[:30]}", is_stale_topic(t), t)

    fresh = [
        "テスラ、ロボタクシーの営業エリアを拡大",
        "テスラ「オプティマス」第3世代を公開",
        "テスラ、新型「モデルY」の国内価格を発表",
        "空飛ぶクルマ、大阪で商用運航に向けた実証開始",
    ]
    for t in fresh:
        check(f"残す: {t[:30]}", not is_stale_topic(t), t)


def test_not_before() -> None:
    print("--- 掲載開始日（not_before）の指定 ---")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "manual_domestic.json"
        path.write_text(
            json.dumps(
                {"topics": [
                    {"url": "https://example.com/next", "not_before": "2026-11-30"},
                    {"url": "https://example.com/now"},
                ]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        before = [e["url"] for e in load_manual_topics(path, report_date="2026-11-26")]
        check("指定日より前の号には載せない", before == ["https://example.com/now"], str(before))
        on_day = [e["url"] for e in load_manual_topics(path, report_date="2026-11-30")]
        check("指定日の号には載せる", "https://example.com/next" in on_day, str(on_day))
        later = [e["url"] for e in load_manual_topics(path, report_date="2026-12-01")]
        check("指定日を過ぎても未掲載なら載せる", "https://example.com/next" in later, str(later))


def test_manual_domestic() -> None:
    print("--- 国内ニュースの手動登録 ---")

    # 見出し末尾の媒体名を落とす
    src = "ニュースイッチ by 日刊工業新聞社"
    base = "山善・YUASA・椿本興業…機械・工具商社8社の通期見通し、全社増収営業増益の理由"
    check("「 - 媒体名」を落とす", strip_source_suffix(f"{base} - {src}", src) == base)
    check("「 媒体名」（空白区切り）を落とす", strip_source_suffix(f"{base} {src}", src) == base)
    check("媒体名が不明でも「｜サイト名」を落とす", strip_source_suffix(f"{base}｜{src}") == base)
    check("媒体名が無い見出しはそのまま", strip_source_suffix(base, src) == base)

    def art(title: str, url: str, source: str = src) -> Article:
        return Article(title=title, description="", url=url, source=source, published_at="2026-11-26T06:01:00+09:00")

    manual = [art(base, "https://newswitch.jp/p/50913")]
    auto = [
        # 同じ記事（Google News 経由なので URL が違い、見出しに媒体名が付く）
        art(f"{base} - {src}", "https://news.google.com/rss/articles/AAA"),
        # 同じ記事（URL が同じ・末尾スラッシュ違い）
        art("別の見出しになっていても URL が同じ", "https://newswitch.jp/p/50913/"),
        # 別の記事（同じ媒体・似た分野）
        art(f"原料高騰に伴う値上げが寄与…塗料3社の通期見通し、全社増収 - {src}", "https://news.google.com/rss/articles/BBB"),
        art(f"三菱自動車が120億円投資、新塗装工場の全容 - {src}", "https://news.google.com/rss/articles/CCC"),
    ]
    kept = drop_articles_matching_manual(auto, manual)
    kept_titles = [a.title[:12] for a in kept]
    check("手動登録と同じ記事は自動収集側から外す", len(kept) == 2, str(kept_titles))
    check("別の記事（塗料3社）は残す", any("塗料3社" in a.title for a in kept), str(kept_titles))
    check("別の記事（塗装工場）は残す", any("塗装工場" in a.title for a in kept), str(kept_titles))
    check("手動登録が無ければ何も外さない", drop_articles_matching_manual(auto, []) == auto)

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "manual_domestic.json"
        path.write_text(
            json.dumps(
                {"topics": [
                    {"url": "https://newswitch.jp/p/50913", "title": base, "not_before": "2026-11-30"},
                    {"url": "https://example.com/no-title"},
                ]},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        check("掲載前は「掲載済み」リストが空", load_published_manual_domestic("2026-11-30", path) == [])

        # 11/30 号に載せた → 掲載済みにする（見出し未記入のものには見出しも書き残す）
        mark_manual_topics_published(
            ["https://newswitch.jp/p/50913", "https://example.com/no-title"],
            "2026-11-30",
            path,
            titles={"https://example.com/no-title": "あとから分かった見出し"},
        )
        saved = json.loads(path.read_text(encoding="utf-8"))["topics"]
        check("見出しが書き残される", saved[1].get("title") == "あとから分かった見出し", str(saved[1]))
        check("登録時の見出しは上書きしない", saved[0].get("title") == base)

        # 同じ日の作り直しでは「今回載せる分」。翌週は「掲載済み」として自動収集から外す
        check("同じ日の作り直しでは掲載対象", len(load_manual_topics(path, report_date="2026-11-30")) == 2)
        check("同じ日は「掲載済み」扱いにしない", load_published_manual_domestic("2026-11-30", path) == [])
        check("翌週は掲載対象から外れる", load_manual_topics(path, report_date="2026-12-07") == [])
        past = load_published_manual_domestic("2026-12-07", path)
        check("翌週は「掲載済み」として返る", [p.url for p in past] == ["https://newswitch.jp/p/50913", "https://example.com/no-title"])
        next_week = drop_articles_matching_manual(auto, past)
        check("翌週の自動収集で同じ記事を拾っても再掲しない", len(next_week) == 2, str([a.title[:12] for a in next_week]))


def test_listing_page() -> None:
    print("--- 記事一覧ページの除外 ---")
    check("「○○のニュース一覧」は除外", _is_listing_page_title("静岡市のニュース一覧｜ニュースイッチ by 日刊工業新聞社"))
    check("「○○の記事一覧」は除外", _is_listing_page_title("デル・テクノロジーズの記事一覧 - ニュースイッチ"))
    check("普通の記事は残す", not _is_listing_page_title("三菱自動車が120億円投資、新塗装工場の全容"))


def test_newswitch_keywords() -> None:
    print("--- ニュースイッチの検索設定 ---")
    domestic = [k for k in DOMESTIC_SITE_SPECIFIC_KEYWORDS if "site:newswitch.jp" in k]
    general = [k for k in GENERAL_TOPIC_RSS_KEYWORDS if "site:newswitch.jp" in k]
    check("国内ニュースの検索にニュースイッチがある", len(domestic) >= 1, str(domestic))
    check("国内ニュース側に「塗装」の検索がある", any("塗装" in k for k in domestic), str(domestic))
    check("気になる話題の検索にニュースイッチがある", len(general) >= 1, str(general))
    check("古い記事を拾わない期間指定がある", all("when:" in k for k in domestic + general), str(domestic + general))


def test_manual_domestic_file() -> None:
    print("--- docs/manual_domestic.json の中身 ---")
    path = ROOT / "docs" / "manual_domestic.json"
    check("ファイルがある", path.exists())
    if not path.exists():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    urls = [e.get("url") for e in data.get("topics", [])]
    check("ニュースイッチの記事が登録されている", "https://newswitch.jp/p/50913" in urls, str(urls))


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    test_manual_topics_file()
    test_parse_metadata()
    test_duplicate_topics()
    test_stale_topics()
    test_not_before()
    test_manual_domestic()
    test_listing_page()
    test_newswitch_keywords()
    test_manual_domestic_file()

    print(f"\n結果: OK {_passed} / FAIL {_failed}")
    sys.exit(1 if _failed else 0)


if __name__ == "__main__":
    main()
