"""
メインスクリプト — 塗装業界ニュース自動まとめツール
=====================================================

全モジュールを統合して以下のパイプラインを実行する:
1. 競合他社ニュース監視 (Webスクレイピング)
2. 国内ニュース収集 (NewsAPI 日本語)
3. 海外ニュース収集 (NewsAPI 英語)
4. 翻訳・要約 (Claude API)
5. HTML生成
6. メール通知 (Gmail SMTP)

使い方:
    python -m scripts.main              # 全パイプライン実行
    python -m scripts.main --no-email   # メール送信なしで実行
    python -m scripts.main --dry-run    # 実際のAPI呼び出しなしでテスト
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.check_competitors import check_all_competitors
from scripts.collect_news import (
    Article,
    collect_domestic_news,
    collect_news,
    collect_self_mention_news,
    resolve_google_news_urls,
)
from scripts.config import (
    DOCS_DIR,
    DOMESTIC_HISTORY_WEEKS,
    LOG_LEVEL,
    MANUAL_DOMESTIC_PATH,
    MAX_ARTICLES,
    MAX_DOMESTIC_ARTICLES,
)
from scripts.dedup_history import filter_already_published, load_published_history

# 自社メンション履歴ファイルパス
SELF_MENTION_HISTORY_PATH = DOCS_DIR / "self_mention_history.json"


def _load_self_mention_history() -> set[str]:
    """過去に報告済みの自社記事URLを読み込む。"""
    if SELF_MENTION_HISTORY_PATH.exists():
        try:
            import json as _json
            data = _json.loads(SELF_MENTION_HISTORY_PATH.read_text(encoding="utf-8"))
            return set(data.get("reported_urls", []))
        except Exception:
            pass
    return set()


def _save_self_mention_history(urls: set[str]) -> None:
    """報告済みURLをファイルに保存する。"""
    import json as _json
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    SELF_MENTION_HISTORY_PATH.write_text(
        _json.dumps({"reported_urls": sorted(urls)}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
from scripts.general_topics import (
    collect_general_topics,
    drop_articles_matching_manual,
    load_manual_domestic_articles,
    load_published_manual_domestic,
    mark_manual_topics_published,
)
from scripts.generate_html import generate_weekly_report
from scripts.quality_gate import filter_untranslatable_articles, run_quality_gate
from scripts.send_email import send_notification
from scripts.translate_summarize import (
    curate_industry_articles,
    deduplicate_articles,
    filter_relevant_articles,
    generate_weekly_digest,
    summarize_domestic_articles,
    translate_and_summarize,
)

# 日本時間
JST = timezone(timedelta(hours=9))

logger = logging.getLogger(__name__)


# ──────────────────────────────────────────────
# ロギング設定
# ──────────────────────────────────────────────
def _setup_logging(level: str = LOG_LEVEL) -> None:
    """ロギングを設定する。"""
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=[logging.StreamHandler(sys.stdout)],
    )


# ──────────────────────────────────────────────
# ドライラン用のダミーデータ
# ──────────────────────────────────────────────
def _create_dummy_articles() -> list[Article]:
    """ドライラン用のサンプル記事を生成する。"""
    samples = [
        {
            "title": "Revolutionary Paint Booth Design Cuts Energy Use by 40%",
            "description": "A new booth design uses advanced airflow patterns to significantly reduce energy consumption while maintaining superior finish quality.",
            "url": "https://example.com/news/1",
            "source": "Coating World",
            "published_at": "2026-02-20T10:00:00Z",
            "title_ja": "革新的な塗装ブース設計がエネルギー使用量を40%削減",
            "summary_ja": "新型ブース設計は先進的な気流パターンを活用し、優れた仕上がり品質を維持しながらエネルギー消費を大幅に削減します。従来の設計と比較して40%の省エネを達成し、塗装業界の持続可能性向上に貢献することが期待されています。自動車製造業を中心に、幅広い産業での採用が見込まれます。",
            "category": "equipment",
        },
        {
            "title": "Global Automotive Coatings Market Expected to Reach $12B by 2030",
            "description": "New market research report highlights strong growth in automotive OEM coatings driven by EV production and sustainability requirements.",
            "url": "https://example.com/news/2",
            "source": "Paint & Coatings Industry",
            "published_at": "2026-02-19T14:30:00Z",
            "title_ja": "世界の自動車用塗料市場が2030年までに120億ドルに到達する見込み",
            "summary_ja": "最新の市場調査レポートによると、自動車OEM用塗料市場はEV生産の拡大と持続可能性要件の強化により力強い成長が見込まれています。水性塗料やパウダーコーティングの需要が特に増加しており、アジア太平洋地域が最大の成長市場となっています。主要メーカーは低VOC製品の開発を加速しています。",
            "category": "market",
        },
        {
            "title": "New EU VOC Regulations to Impact Industrial Coating Operations",
            "description": "European Union announces stricter VOC emission limits for industrial painting facilities, effective 2027.",
            "url": "https://example.com/news/3",
            "source": "European Coatings Journal",
            "published_at": "2026-02-18T09:15:00Z",
            "title_ja": "EU新VOC規制が産業用塗装作業に影響を与える見通し",
            "summary_ja": "欧州連合は産業用塗装施設に対するVOC排出制限を厳格化する新規制を発表しました。2027年から施行予定のこの規制は、現行基準から排出量を25%削減することを求めています。塗装設備メーカーや塗料メーカーは対応技術の開発を急いでおり、日本の塗装業界にも波及する可能性があります。",
            "category": "regulation",
        },
    ]

    articles: list[Article] = []
    for s in samples:
        a = Article(
            title=s["title"],
            description=s["description"],
            url=s["url"],
            source=s["source"],
            published_at=s["published_at"],
        )
        a.title_ja = s["title_ja"]
        a.summary_ja = s["summary_ja"]
        a.category = s["category"]
        articles.append(a)

    return articles


# ──────────────────────────────────────────────
# 結果の保存（デバッグ用）
# ──────────────────────────────────────────────
def _save_articles_json(sections: dict[str, list[Article]]) -> None:
    """
    今回の号に載せた記事を JSON ファイルに保存する。

    このファイルは翌週以降の「過去に載せた記事」の記録として使われる
    （dedup_history.load_published_history が読み込む）。
    ここに保存されていない欄の記事は、翌週また載ってしまうので注意。

    Args:
        sections: 欄の名前（"国内" "海外" "話題"）→ その欄に載せた記事のリスト。
                  欄の名前は "section" として各記事に書き添える（あとで見分けるため）
    """
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    now_jst = datetime.now(JST)
    json_path = DOCS_DIR / f"articles-{now_jst.strftime('%Y-%m-%d')}.json"

    data = [
        {**a.to_dict(), "section": label}
        for label, articles in sections.items()
        for a in articles
    ]
    json_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info("記事データ保存: %s", json_path)


# ──────────────────────────────────────────────
# メインパイプライン
# ──────────────────────────────────────────────
def run_pipeline(
    *,
    send_email: bool = True,
    dry_run: bool = False,
    save_json: bool = True,
) -> None:
    """
    競合監視→国内ニュース→海外ニュース→翻訳→HTML生成→メール送信のパイプラインを実行する。

    Args:
        send_email: メール送信を行うか
        dry_run: ドライラン（API呼び出しなし、ダミーデータ使用）
        save_json: 記事データをJSONに保存するか
    """
    now_jst = datetime.now(JST)
    today_str = now_jst.strftime("%Y-%m-%d")

    logger.info("=" * 60)
    logger.info("塗装業界ニュース自動まとめツール 実行開始")
    logger.info("実行日時: %s (JST)", now_jst.strftime("%Y-%m-%d %H:%M:%S"))
    logger.info("モード: %s", "ドライラン" if dry_run else "本番")
    logger.info("=" * 60)

    # ────────────────────────────────────────
    # 過去掲載済み記事の履歴を先読み（過去4週分）
    # ────────────────────────────────────────
    # Claude API 呼び出しの前段で除外するため、パイプライン冒頭で一度だけ読み込む。
    # dry_run でも履歴読み込みは行う（デバッグのため）。
    past_articles = load_published_history(
        DOCS_DIR,
        exclude_date=today_str,
        n_weeks=4,
    )

    # ────────────────────────────────────────
    # Step 1: 競合他社ニュース監視
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 1/6: 競合他社ニュース監視 ━━━")

    if dry_run:
        competitor_items = []
        logger.info("ドライラン: 競合監視スキップ")
    else:
        try:
            competitor_items = check_all_competitors()
            logger.info("競合監視完了: %d 件", len(competitor_items))
        except Exception as exc:
            logger.error("競合監視エラー: %s", exc)
            competitor_items = []

    # ────────────────────────────────────────
    # Step 1.5: 自社メンション検知
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 1.5/6: 自社メンション検知（アンデックス㈱）━━━")

    if dry_run:
        self_mention_articles: list[Article] = []
        logger.info("ドライラン: 自社メンション検知スキップ")
    else:
        try:
            raw_mentions = collect_self_mention_news()

            # 過去に報告済みの記事をスキップ（初回のみ掲載）
            history_urls = _load_self_mention_history()
            self_mention_articles = [a for a in raw_mentions if a.url not in history_urls]

            if self_mention_articles:
                logger.info("自社関連記事 新着: %d 件 ★（既掲載 %d 件をスキップ）",
                            len(self_mention_articles), len(raw_mentions) - len(self_mention_articles))
                # 履歴を更新して保存
                history_urls.update(a.url for a in self_mention_articles)
                _save_self_mention_history(history_urls)
            else:
                logger.info("自社関連記事: 新着なし（既掲載 %d 件）", len(raw_mentions))

        except Exception as exc:
            logger.error("自社メンション検知エラー: %s", exc)
            self_mention_articles = []

    # ────────────────────────────────────────
    # Step 2: 国内ニュース収集 → フィルタ → 要約
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 2/6: 国内ニュース収集 ━━━")

    # 国内ニュース欄に必ず載せる手動登録記事（docs/manual_domestic.json）
    manual_domestic: list[Article] = []

    if dry_run:
        domestic_articles: list[Article] = []
        logger.info("ドライラン: 国内ニュース収集スキップ")
    else:
        # 手動登録記事を先に読み込む。ここで失敗しても通常の収集は続ける
        try:
            manual_domestic = load_manual_domestic_articles(report_date=today_str)
            if manual_domestic:
                logger.info("国内ニュース手動登録: %d 件", len(manual_domestic))
        except Exception as exc:
            logger.error("国内ニュース手動登録の読み込みエラー: %s", exc)
            manual_domestic = []

        # 自動収集の結果から外す記事 = 今回手動で載せる記事 + 過去の号で手動掲載済みの記事。
        # 後者を含めるのは「1回だけ載せる」と決めた記事が、翌週の自動収集で
        # もう一度拾われて再掲されるのを防ぐため
        try:
            manual_exclusions = manual_domestic + load_published_manual_domestic(
                report_date=today_str
            )
        except Exception as exc:
            logger.error("手動掲載済み記事の読み込みエラー: %s", exc)
            manual_exclusions = list(manual_domestic)

        # 国内ニュース用の「過去に載せた記事」の記録。
        # 他の欄（4号分）より長く、DOMESTIC_HISTORY_WEEKS 号分さかのぼる
        try:
            domestic_past = load_published_history(
                DOCS_DIR,
                exclude_date=today_str,  # 今日の号の作り直しでは今日の分と比べない
                n_weeks=DOMESTIC_HISTORY_WEEKS,
            )
        except Exception as exc:
            logger.error("国内ニュースの掲載履歴の読み込みエラー: %s", exc)
            domestic_past = past_articles

        try:
            domestic_articles = collect_domestic_news()
            logger.info("国内ニュース収集完了: %d 件", len(domestic_articles))

            # 手動登録した記事が自動収集でも見つかった場合は、自動収集側を外す
            # （同じ記事が 2 回載るのを防ぐ。今回載せる手動登録分は後で先頭に足す）
            domestic_articles = drop_articles_matching_manual(
                domestic_articles, manual_exclusions
            )

            # ── 過去週掲載済みを除外（Claude API 呼び出し前に実施してコスト削減）──
            # distinguish_numbers=True: 見出しが似ていても数字が違えば別の記事として残す
            # （株価・決算・連載など、型が同じで数字だけ違う新しい記事を消さないため）
            if domestic_articles and domestic_past:
                logger.info("━━ 過去週重複除外（国内）━━")
                domestic_articles, _ = filter_already_published(
                    domestic_articles,
                    domestic_past,
                    language="ja",
                    distinguish_numbers=True,
                )

            if domestic_articles:
                # skip_filter=True の記事（指定メディア・業界専門サイト）はフィルタをバイパス
                trusted = [a for a in domestic_articles if a.skip_filter]
                to_filter = [a for a in domestic_articles if not a.skip_filter]
                logger.info(
                    "フィルタ対象: %d件 / バイパス（指定メディア）: %d件",
                    len(to_filter),
                    len(trusted),
                )

                # 専門誌（WEB塗料報知・日本塗装時報・COATAZ・CarCare Plus）の
                # 記事は数が多いため、注目度の高いもの・塗装設備に関係する
                # ものだけを選別して1誌あたりの掲載数を絞る
                if trusted:
                    logger.info("専門誌記事の選別中（%d件）...", len(trusted))
                    trusted = curate_industry_articles(trusted)
                    logger.info("専門誌選別後: %d件", len(trusted))

                if to_filter:
                    logger.info("国内ニュース関連性フィルタ実行中（%d件）...", len(to_filter))
                    to_filter = filter_relevant_articles(to_filter, language="ja")
                    logger.info("フィルタ後: %d件", len(to_filter))

                domestic_articles = trusted + to_filter

            if domestic_articles:
                logger.info("国内ニュース重複除去中（%d件）...", len(domestic_articles))
                domestic_articles = deduplicate_articles(domestic_articles, language="ja")
                logger.info("重複除去後: %d件", len(domestic_articles))

            # 手動登録記事を先頭に足す。
            # 関連性フィルタ・過去掲載チェック・重複除去の「後」に足すことで、
            # 途中で外されず必ず残る。先頭に置くのは、下の件数上限で切られないため
            domestic_articles = manual_domestic + domestic_articles

            # 掲載件数の上限はフィルタ通過後に適用する
            # （先に切ると無関係な新着記事で枠が埋まり、関連記事が押し出される）
            if len(domestic_articles) > MAX_DOMESTIC_ARTICLES:
                domestic_articles = domestic_articles[:MAX_DOMESTIC_ARTICLES]
                logger.info("国内ニュース上限適用: %d件", len(domestic_articles))

            # 1記事あたり2リクエスト必要なため、件数を絞り込んだ後に解決する
            if domestic_articles:
                domestic_articles = resolve_google_news_urls(domestic_articles)

            # ここまでは Google ニュース経由の仮の URL だったものが、実際の記事 URL に
            # 変わった。URL での照合がここで初めて効くので、自動収集分をもう一度確認する
            #   1. 手動登録と同じ記事が残っていないか
            #   2. 過去の号に載せた記事（URL が同じ）が残っていないか
            # 手動登録分は「必ず載せる」約束なので、この確認の対象にしない
            auto_only = [a for a in domestic_articles if a not in manual_domestic]
            auto_only = drop_articles_matching_manual(auto_only, manual_exclusions)
            if auto_only and domestic_past:
                auto_only, _ = filter_already_published(
                    auto_only,
                    domestic_past,
                    language="ja",
                    distinguish_numbers=True,
                )
            domestic_articles = manual_domestic + auto_only

            if domestic_articles:
                logger.info("国内ニュース一括要約中...")
                domestic_articles = summarize_domestic_articles(domestic_articles)
                logger.info("国内ニュース要約完了: %d件", len(domestic_articles))

        except Exception as exc:
            logger.error("国内ニュース収集エラー: %s", exc)
            domestic_articles = []

        # 自動収集が途中で失敗しても、手動登録記事だけは必ず載せる
        missing = [m for m in manual_domestic if m not in domestic_articles]
        if missing:
            domestic_articles = missing + domestic_articles
        for m in manual_domestic:
            # 要約が作れなかった場合は、記事ページの説明文をそのまま使う
            if not m.title_ja:
                m.title_ja = m.title
            if not m.summary_ja:
                m.summary_ja = m.description[:150] if m.description else ""

    # ────────────────────────────────────────
    # Step 3: 海外ニュース収集
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 3/6: 海外ニュース収集 ━━━")

    if dry_run:
        logger.info("ドライラン: ダミーデータを使用します")
        overseas_articles = _create_dummy_articles()
    else:
        try:
            overseas_articles = collect_news()
            logger.info("海外ニュース収集完了: %d 件", len(overseas_articles))

            # ── 過去週掲載済みを除外（Claude API 呼び出し前に実施してコスト削減）──
            if overseas_articles and past_articles:
                logger.info("━━ 過去週重複除外（海外）━━")
                overseas_articles, _ = filter_already_published(
                    overseas_articles, past_articles, language="en"
                )
        except Exception as exc:
            logger.error("海外ニュース収集エラー: %s", exc)
            overseas_articles = []

    total_found = len(competitor_items) + len(domestic_articles) + len(overseas_articles)
    logger.info("収集合計: 競合=%d 国内=%d 海外=%d", len(competitor_items), len(domestic_articles), len(overseas_articles))

    if total_found == 0:
        logger.warning("全カテゴリでニュースが見つかりませんでした。「記事なし」通知メールを送信します。")
        # 記事0件でもメール送信（cron実行の確認のため）
        if send_email and not dry_run:
            try:
                send_notification([], f"no-news-{now_jst.strftime('%Y-%m-%d')}.html",
                                  competitor_items=[], domestic_articles=[], no_articles=True)
            except Exception as exc:
                logger.error("通知メール送信エラー: %s", exc)
        return

    # ────────────────────────────────────────
    # Step 4: 関連性フィルタ → 翻訳・要約（海外ニュースのみ）
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 4/6: 関連性フィルタ → 翻訳・要約 ━━━")

    if dry_run:
        logger.info("ドライラン: 翻訳済みダミーデータを使用します")
    else:
        if overseas_articles:
            logger.info("関連性フィルタ実行中（%d件）...", len(overseas_articles))
            overseas_articles = filter_relevant_articles(overseas_articles)
            logger.info("フィルタ後: %d件", len(overseas_articles))

        if overseas_articles:
            logger.info("海外ニュース重複除去中（%d件）...", len(overseas_articles))
            overseas_articles = deduplicate_articles(overseas_articles, language="en")
            logger.info("重複除去後: %d件", len(overseas_articles))

            if len(overseas_articles) > MAX_ARTICLES:
                overseas_articles = overseas_articles[:MAX_ARTICLES]
                logger.info("海外ニュース上限適用: %d件", len(overseas_articles))

            # 1記事あたり2リクエスト必要なため、件数を絞り込んだ後に解決する
            overseas_articles = resolve_google_news_urls(overseas_articles)

            # Google 翻訳プロキシで表示できない記事（Cloudflare 等の
            # Bot 対策でプロキシが弾かれるサイト）を掲載前に除外する
            overseas_articles = filter_untranslatable_articles(overseas_articles)

            logger.info("翻訳・要約開始: %d件", len(overseas_articles))
            overseas_articles = translate_and_summarize(overseas_articles)
        logger.info("翻訳完了: %d 件", len(overseas_articles))

    # ────────────────────────────────────────
    # Step 4.3: 気になる話題（塗装業界外トピック）
    # ────────────────────────────────────────
    # 塗装と直接関係のない話題を毎週 2〜3 件織り交ぜる。
    # docs/manual_topics.json に登録した URL は必ず掲載し、
    # 残りの枠は Google News から Claude が選ぶ。
    logger.info("")
    logger.info("━━━ Step 4.3/6: 気になる話題（業界外トピック）━━━")

    general_articles: list[Article] = []
    manual_topic_urls: list[str] = []
    if dry_run:
        logger.info("ドライラン: 話題ニュース収集スキップ")
    else:
        try:
            # 他セクションと同じ話題を選ばないよう、今週の見出しを渡す
            other_titles = [a.title_ja or a.title for a in domestic_articles] + [
                a.title_ja or a.title for a in overseas_articles
            ]
            general_articles, manual_topic_urls = collect_general_topics(
                past_articles=past_articles,
                exclude_titles=other_titles,
                report_date=today_str,  # 同じ日の再実行でも手動登録分を落とさない
            )
        except Exception as exc:
            logger.error("話題ニュース収集エラー: %s", exc)
            general_articles = []

    # ────────────────────────────────────────
    # Step 4.5: 週次総括生成
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 4.5/6: 週次総括コメント生成 ━━━")

    weekly_digest: str = ""
    if not dry_run:
        try:
            logger.info("週次総括コメント生成中...")
            weekly_digest = generate_weekly_digest(
                competitor_items, domestic_articles, overseas_articles
            )
        except Exception as exc:
            logger.error("週次総括エラー: %s", exc)

    # ────────────────────────────────────────
    # Step 5: HTML生成
    # ────────────────────────────────────────
    logger.info("")
    logger.info("━━━ Step 5/6: HTML生成・メール送信 ━━━")

    report_path = generate_weekly_report(
        overseas_articles,
        competitor_items=competitor_items,
        domestic_articles=domestic_articles,
        self_mention_articles=self_mention_articles,
        general_articles=general_articles,
        weekly_digest=weekly_digest,
    )
    report_filename = report_path.name
    logger.info("HTML生成完了: %s", report_path)

    # 手動登録した話題は掲載済みにしておく（次回の二重掲載を防ぐ）
    if manual_topic_urls and not dry_run:
        mark_manual_topics_published(manual_topic_urls, today_str)

    # ────────────────────────────────────────
    # Step 5.5: 品質ゲート（公開前の最終確認）
    # ────────────────────────────────────────
    # 掲載記事の実公開日が2週間以内であること・重複がないことを最終検証する。
    # 違反記事があれば除外してレポートを再生成する。
    logger.info("")
    logger.info("━━━ Step 5.5/6: 品質ゲート（公開前の最終確認）━━━")

    try:
        gate = run_quality_gate(
            competitor_items=competitor_items,
            domestic_articles=domestic_articles,
            overseas_articles=overseas_articles,
            self_mention_articles=self_mention_articles,
            verify_online=not dry_run,
        )
        if not gate.passed:
            for line in gate.removed:
                logger.warning("品質ゲート除外: %s", line)

            competitor_items = gate.competitor_items
            domestic_articles = gate.domestic_articles
            overseas_articles = gate.overseas_articles
            self_mention_articles = gate.self_mention_articles

            logger.info("品質ゲート: %d 件を除外してレポートを再生成します", len(gate.removed))
            report_path = generate_weekly_report(
                overseas_articles,
                output_filename=report_filename,
                competitor_items=competitor_items,
                domestic_articles=domestic_articles,
                self_mention_articles=self_mention_articles,
                general_articles=general_articles,
                weekly_digest=weekly_digest,
            )
            logger.info("レポート再生成完了: %s", report_path)
    except Exception as exc:
        # ゲート自体の障害でレポート配信を止めない（従来の掲載内容のまま続行）
        logger.error("品質ゲート実行エラー（スキップして続行）: %s", exc)

    # 国内ニュースの手動登録記事を掲載済みにする（次回以降は載せない = 1回きり）。
    # 品質ゲートの後に行うのは、ゲートで外された記事まで「掲載済み」にしないため
    if manual_domestic and not dry_run:
        published_manual_urls = [m.url for m in manual_domestic if m in domestic_articles]
        not_published = [m.title for m in manual_domestic if m not in domestic_articles]
        for title in not_published:
            logger.warning("手動登録した国内記事が掲載されませんでした: %s", title[:60])
        if published_manual_urls:
            mark_manual_topics_published(
                published_manual_urls,
                today_str,
                path=MANUAL_DOMESTIC_PATH,
                # 見出しも書き残す（翌週以降、同じ記事を自動収集で拾わないための照合用）
                titles={m.url: m.title for m in manual_domestic},
            )

    if save_json:
        # 載せた記事を保存しておくと、翌週以降の「過去掲載済み」判定に使われ
        # 同じ記事・同じ話題が繰り返し載るのを防げる。
        # 国内ニュースも保存する（以前は保存しておらず、同じ記事が翌週も載っていた）
        _save_articles_json(
            {
                "海外": overseas_articles,
                "話題": general_articles,
                "国内": domestic_articles,
            }
        )

    # ────────────────────────────────────────
    # Step 6: メール送信
    # ────────────────────────────────────────
    if not send_email:
        logger.info("メール送信はスキップされました (--no-email)")
    elif dry_run:
        logger.info("ドライラン: メール送信をスキップします")
    else:
        try:
            success = send_notification(
                overseas_articles,
                report_filename,
                competitor_items=competitor_items,
                domestic_articles=domestic_articles,
                self_mention_articles=self_mention_articles,
                general_articles=general_articles,
                weekly_digest=weekly_digest,
            )
            if success:
                logger.info("メール送信完了")
            else:
                logger.error("メール送信に失敗しました")
        except Exception as exc:
            logger.error("メール送信エラー: %s", exc)

    logger.info("")
    logger.info("=" * 60)
    logger.info("パイプライン完了")
    logger.info("レポートファイル: %s", report_path)
    logger.info("=" * 60)


# ──────────────────────────────────────────────
# CLI
# ──────────────────────────────────────────────
def main() -> None:
    """コマンドラインインターフェース。"""
    parser = argparse.ArgumentParser(
        description="塗装業界ニュース自動まとめツール",
    )
    parser.add_argument(
        "--no-email",
        action="store_true",
        help="メール送信をスキップする",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="ドライラン（API呼び出しなし、ダミーデータ使用）",
    )
    parser.add_argument(
        "--no-json",
        action="store_true",
        help="記事データのJSON保存をスキップする",
    )
    parser.add_argument(
        "--log-level",
        default=LOG_LEVEL,
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="ログレベル（デフォルト: INFO）",
    )

    args = parser.parse_args()
    _setup_logging(args.log_level)

    try:
        run_pipeline(
            send_email=not args.no_email,
            dry_run=args.dry_run,
            save_json=not args.no_json,
        )
    except KeyboardInterrupt:
        logger.info("中断されました。")
        sys.exit(1)
    except Exception as exc:
        logger.exception("パイプラインエラー: %s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
