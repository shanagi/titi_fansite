#!/usr/bin/env python3
"""smoke_test.py — Playwright(ヘッドレスChromium)によるサイトの動作確認。

事前に `python3 -m http.server 8000` でサイトを起動しておくこと。
実行: python3 scripts/smoke_test.py

確認内容:
  - トップは「検索窓 → 最新回のバナー → 最新回の投稿」の順で、検索結果は検索したときだけ出る
  - 冒頭の非公式ファンサイトの説明、一番下のクレジット
  - 全シートが読み込まれ、件数が表示される
  - キーワード検索で件数が絞られ、消すとトップに戻る
  - ラジオネーム検索・シート別・放送回範囲の絞り込みが効く
  - 並び替え(昇順/降順)が効く
  - 放送回のバッジにリンクが付く(整数の回で episodes.json にデータがある場合)
  - ブラウザのコンソールにエラーが出ていない
"""

import json
import os
import re
import sys

BASE_URL = "http://localhost:8000/"


def fail(message):
    print(f"NG: {message}")
    sys.exit(1)


def main():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print(
            "Playwright が見つかりません。`pip install playwright` と "
            "`playwright install chromium` を実行してから再度お試しください。"
        )
        sys.exit(2)

    console_errors = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda exc: console_errors.append(str(exc)))

        page.goto(BASE_URL, wait_until="networkidle")

        # ---- トップページ(検索していない状態) ----
        # 読み込み完了(「読み込み中…」が消える)を待つ
        page.wait_for_function(
            "() => { const t = document.getElementById('result-count').textContent;"
            " return t && !t.includes('読み込み中'); }",
            timeout=30000,
        )
        top_text = (page.text_content("#result-count") or "").strip()
        print(f"OK: トップの表示 ({top_text})")

        # 冒頭に非公式である旨の説明がある
        intro_text = page.text_content(".intro") or ""
        if "非公式" not in intro_text or "関係ありません" not in intro_text:
            fail("冒頭の非公式ファンサイトの説明が見つかりません。")
        if not page.query_selector('.intro a[href="https://x.com/pomp364"]'):
            fail("冒頭の「きゅうり大好きっ子ちゃん」がリンク(https://x.com/pomp364)になっていません。")
        print("OK: 冒頭の説明(提供元はリンク)")

        # デザイン: タイトルは黒、「父」だけ赤 / 背景は格子 / フォント
        title_colors = page.evaluate(
            """() => {
              const h = document.querySelector('h1.site-title');
              const r = h.querySelector('.title-red');
              return { h1: getComputedStyle(h).color, red: getComputedStyle(r).color, redText: r.textContent };
            }"""
        )
        if title_colors["h1"] != "rgb(0, 0, 0)" or title_colors["red"] != "rgb(220, 0, 0)" or title_colors["redText"] != "父":
            fail(f"タイトルの色が仕様(黒、「父」のみ赤 #DC0000)と違います: {title_colors}")
        # 背景の柄はページ全体に敷き、カラム(.page)の中は無地(柄を入れない)。両側に襟の帯がある
        bg = page.evaluate(
            """() => {
              const body = getComputedStyle(document.body);
              const page = document.querySelector('.page');
              const ps = getComputedStyle(page);
              return { bodyImage: body.backgroundImage, pageImage: ps.backgroundImage,
                       left: ps.borderLeftWidth, right: ps.borderRightWidth,
                       leftColor: ps.borderLeftColor,
                       inside: ['.search-bar', 'main', '.site-footer'].every(s => page.contains(document.querySelector(s))) };
            }"""
        )
        if "url(" not in bg["bodyImage"]:
            fail(f"背景の柄が設定されていません: {bg['bodyImage'][:80]!r}")
        if bg["pageImage"] != "none":
            fail(f"カラムの中に柄が入っています(無地にする): {bg['pageImage'][:80]!r}")
        if bg["left"] == "0px" or bg["right"] == "0px" or bg["leftColor"] == "rgba(0, 0, 0, 0)":
            fail(f"カラムの両側に襟の帯がありません: {bg}")
        if not bg["inside"]:
            fail("検索欄・結果・フッターが、無地のカラムの外に出ています。")
        print("OK: タイトルの色 / 柄の背景・無地のカラム・襟の帯")
        fonts_ok = page.evaluate(
            """async () => {
              await document.fonts.ready;
              return [document.fonts.check('700 16px "Zen Maru Gothic"'),
                      document.fonts.check('400 16px "Zen Kaku Gothic New"')];
            }"""
        )
        if all(fonts_ok):
            print("OK: Webフォント (Zen Maru Gothic / Zen Kaku Gothic New)")
        else:
            print(f"WARN: Webフォントが読み込めていません(オフライン環境では標準フォントで表示されます): {fonts_ok}")

        # バナー(Apple Podcasts側)の最新回が、スプレッドシート側の最新回より新しい間(登録待ち)は、
        # 「最新回の折り畳み表示」ごと隠し、代わりに未登録の旨を示す表示を出す仕様。現在の実データで判定する。
        pending_registration = page.get_attribute("#latest-note", "hidden") is None
        if pending_registration:
            print(f"情報: 現在は登録待ちの状態です({(page.text_content('#latest-note') or '').strip()})")

        # 表示順: 最新回のバナー → (登録待ちなら)未登録の旨の表示 → 最新回の投稿の折り畳み表示
        banner_visible = page.is_visible("#latest-episode")
        if banner_visible:
            if not page.query_selector("#latest-episode a.latest-btn"):
                fail("最新回バナーにApple Podcastsへのリンクがありません。")
            y_search = page.eval_on_selector(".search-bar", "e => e.getBoundingClientRect().top")
            y_banner = page.eval_on_selector("#latest-episode", "e => e.getBoundingClientRect().top")
            if not y_search < y_banner:
                fail("表示順が「検索窓 → 最新回のバナー」になっていません。")
            if pending_registration:
                y_note = page.eval_on_selector("#latest-note", "e => e.getBoundingClientRect().top")
                if not y_banner < y_note:
                    fail("表示順が「最新回のバナー → 未登録の旨の表示」になっていません。")
                if page.get_attribute(".results-header", "hidden") is None:
                    fail("登録待ちの間、「最新回の投稿」の折り畳み表示(見出し)が隠れていません。")
                # 未登録の旨の表示は、検索窓・バナーなど他のブロックと同じ幅・位置にそろえる
                note_x = page.eval_on_selector("#latest-note", "e => { const r = e.getBoundingClientRect(); return [r.left, r.right]; }")
                banner_x = page.eval_on_selector(
                    "#latest-episode", "e => { const r = e.getBoundingClientRect(); return [r.left, r.right]; }"
                )
                if note_x != banner_x:
                    fail(f"「未登録の旨の表示」の幅・位置が、最新回のバナーとそろっていません: {note_x}(期待 {banner_x})")
                print("OK: 表示順 (検索窓 → 最新回のバナー → 未登録の旨の表示。折り畳み表示は登録待ちのため非表示。幅も他ブロックとそろう)")
            else:
                y_header = page.eval_on_selector(".results-header", "e => e.getBoundingClientRect().top")
                if not y_banner < y_header:
                    fail("表示順が「最新回のバナー → 最新回の投稿」になっていません。")
                print("OK: 表示順 (検索窓 → 最新回のバナー → 最新回の投稿)")
        else:
            print("WARN: 最新回バナーが表示されていません(episodes.jsonのlatestが空の場合は正常)。")

        if pending_registration:
            print("情報: 登録待ちのため、「最新回の投稿のみ表示」「折り畳みの開閉」の確認はスキップします。")
        else:
            # 検索していないときは、最新回の投稿だけが出る
            if "回の投稿" not in top_text:
                fail(f"トップに最新回の投稿の表示がありません: {top_text!r}")
            episode_labels = set(
                page.eval_on_selector_all(".result-card .badge-episode", "els => els.map(e => e.textContent.trim())")
            )
            if len(episode_labels) > 1:
                fail(f"トップに複数の回の投稿が出ています(検索結果が出ている): {episode_labels}")
            if page.is_visible("#sort-toggle"):
                fail("検索していないのに、並び替えボタンが表示されています。")
            print(f"OK: トップは最新回の投稿のみ ({', '.join(episode_labels) or '投稿なし'})")

            # 最新回の投稿は、初期表示では折りたたまれていて、見出しの行をタップすると開閉する
            def top_state():
                return page.evaluate(
                    """() => ({
                      expanded: document.querySelector('.results-header').getAttribute('aria-expanded'),
                      listVisible: !document.getElementById('results-list').hidden,
                      cardVisible: !!document.querySelector('.result-card') && document.querySelector('.result-card').offsetParent !== null,
                    })"""
                )

            s0 = top_state()
            if s0["expanded"] != "false" or s0["listVisible"] or s0["cardVisible"]:
                fail(f"トップの最新回の投稿が、初期表示で折りたたまれていません: {s0}")
            page.click(".results-header")
            page.wait_for_timeout(200)
            s1 = top_state()
            if s1["expanded"] != "true" or not s1["listVisible"] or not s1["cardVisible"]:
                fail(f"見出しの行をタップしても、最新回の投稿が開きません: {s1}")
            page.click(".results-header")
            page.wait_for_timeout(200)
            s2 = top_state()
            if s2["expanded"] != "false" or s2["listVisible"]:
                fail(f"もう一度タップしても、最新回の投稿が閉じません: {s2}")
            # キーボード(Enter)でも開閉できる
            page.focus(".results-header")
            page.keyboard.press("Enter")
            page.wait_for_timeout(200)
            if not top_state()["listVisible"]:
                fail("Enterキーで、最新回の投稿を開けません。")
            page.keyboard.press("Space")
            page.wait_for_timeout(200)
            if top_state()["listVisible"]:
                fail("Spaceキーで、最新回の投稿を閉じられません。")
            print("OK: 最新回の投稿は折りたたみ(初期は閉じ、タップ・Enter・Spaceで開閉)")

        # ラジ父大喜利 お題一覧(トップページにだけ表示。放送回ごとに1件、降順)
        import collections as _collections
        import csv as _csv
        import io as _io
        import urllib.parse as _urllib_parse
        import urllib.request as _urllib_request

        _sheet_id = "1-PnEwbdiTOfZ3XFLqarqBWe1WMYUfOqVkh3P3Uud-Bo"
        _url = f"https://docs.google.com/spreadsheets/d/{_sheet_id}/gviz/tq?" + _urllib_parse.urlencode(
            {"tqx": "out:csv", "headers": "1", "sheet": "ラジ父大喜利"}
        )
        _rows = list(_csv.reader(_io.StringIO(_urllib_request.urlopen(_url).read().decode("utf-8"))))
        _hdr, _body = _rows[0], _rows[1:]
        _i_ep, _i_odai, _i_neta = _hdr.index("放送回"), _hdr.index("お題"), _hdr.index("ネタ")
        _by_ep = {}
        for _r in _body:
            if len(_r) <= max(_i_ep, _i_odai, _i_neta):
                continue
            _ep = _r[_i_ep].strip()
            if not _ep or not (_r[_i_odai].strip() or _r[_i_neta].strip()):
                continue
            _by_ep.setdefault(_ep, _r[_i_odai].strip())
        _expected_order = sorted(_by_ep.keys(), key=lambda e: float(e), reverse=True)

        odai_items = page.eval_on_selector_all(
            ".odai-item",
            "els => els.map(e => ({ ep: e.querySelector('.odai-episode').textContent.trim(), "
            "text: e.querySelector('.odai-text').textContent.trim() }))",
        )
        odai_eps = [it["ep"].rstrip("回") for it in odai_items]
        if odai_eps != _expected_order:
            fail(
                "お題一覧の並び・件数が、スプレッドシートと一致しません:\n"
                f"  実際: {odai_eps[:5]}…(全{len(odai_eps)}件)\n  期待: {_expected_order[:5]}…(全{len(_expected_order)}件)"
            )
        first_ep = odai_eps[0]
        first_text_shown = odai_items[0]["text"]
        if _by_ep[first_ep].split("\n")[0][:10] not in first_text_shown:
            fail(f"先頭のお題の文言が違います: 表示={first_text_shown!r} / 期待の一部={_by_ep[first_ep]!r}")
        print(f"OK: ラジ父大喜利 お題一覧(放送回降順、全{len(odai_eps)}件、先頭は第{first_ep}回)")

        # ランダム表示(トップページ、最新回の投稿とお題一覧のあいだ): 初期状態は説明文、リロードで投稿が出る
        if not page.is_visible("#random-pick-section"):
            fail("ランダム表示のセクションがトップページに表示されていません。")
        intro_text = (page.text_content("#random-pick-body") or "").strip()
        if "ランダム" not in intro_text or page.query_selector("#random-pick-body .result-card"):
            fail(f"ランダム表示の初期状態が、説明文になっていません: {intro_text!r}")
        seen_sheets = set()
        for _ in range(25):
            page.click("#random-pick-reload")
            page.wait_for_timeout(60)
            card_text = (page.text_content("#random-pick-body") or "")
            if "【】" in card_text:
                fail("ランダム表示に、空のテンプレート文字列(「【】」)の投稿が出ました。")
            sheet = (page.text_content("#random-pick-body .sheet-chip") or "").strip()
            if sheet:
                seen_sheets.add(sheet)
        if "リスナージングル" in seen_sheets or "その他" in seen_sheets:
            fail(f"ランダム表示に、対象外のはずのコーナーが出ました: {seen_sheets}")
        print(f"OK: ランダム表示(初期は説明文、リロードで投稿表示。25回で出たコーナー: {sorted(seen_sheets)})")

        # ランダム表示のカード内の放送回タップでも、通常の検索結果と同様に絞り込みが効く
        ep_btn = page.query_selector("#random-pick-body .badge-episode[data-episode]")
        if ep_btn:
            ep_val = ep_btn.text_content().strip()
            ep_btn.click()
            page.wait_for_timeout(400)
            if page.get_attribute("#random-pick-section", "hidden") is None:
                fail("ランダム表示のカードから絞り込んでも、ランダム表示セクションが隠れません(検索中は隠す仕様)。")
            result_eps = set(
                page.eval_on_selector_all("#results-list .result-card .badge-episode", "els => els.map(e => e.textContent.trim())")
            )
            if result_eps != {ep_val}:
                fail(f"ランダム表示の放送回タップによる絞り込みが効いていません: {result_eps}(期待: {{{ep_val!r}}})")
            page.click("#reset-all")
            page.wait_for_timeout(300)
            # リセットは「最初の画面に戻る」ため、ランダム表示も説明文の初期状態に戻る
            if page.query_selector("#random-pick-body .result-card"):
                fail("リセットしても、ランダム表示が選択済みの投稿のままで、説明文に戻っていません。")
            print(f"OK: ランダム表示カード内の放送回タップで絞り込み ({ep_val})、リセットで説明文に戻る")

        # お題をタップすると、ラジ父大喜利 + その回だけに絞り込まれる
        page.click(".odai-item")
        page.wait_for_timeout(400)
        odai_filtered = page.evaluate(
            """() => ({
              sheets: [...new Set([...document.querySelectorAll('.result-card .sheet-chip')].map(e => e.textContent.trim()))],
              eps: [...new Set([...document.querySelectorAll('.result-card .badge-episode')].map(e => e.textContent.trim()))],
              active: document.querySelector('.filter-btn.is-active').textContent.trim(),
              y: window.scrollY,
              odaiHidden: document.getElementById('odai-section').hidden,
            })"""
        )
        if (
            odai_filtered["sheets"] != ["ラジ父大喜利"]
            or odai_filtered["eps"] != [f"{first_ep}回"]
            or odai_filtered["active"] != "ラジ父大喜利"
            or odai_filtered["y"] != 0
        ):
            fail(f"お題のタップで、想定どおりに絞り込まれていません: {odai_filtered}")
        if not odai_filtered["odaiHidden"]:
            fail("検索・絞り込み中なのに、お題一覧が表示されたままです。")
        print(f"OK: お題のタップで「ラジ父大喜利」+「第{first_ep}回」に絞り込み")
        page.click("#reset-all")
        page.wait_for_timeout(400)
        if page.get_attribute("#odai-section", "hidden") is not None:
            fail("リセット後、お題一覧が表示に戻っていません。")

        # エラーバナーが出ていないか確認(出ていても致命的ではないが警告する)
        if page.is_visible("#error-banner"):
            print(f"WARN: エラーバナーが表示されています: {page.text_content('#error-banner')}")

        # ---- 検索 ----
        # キーワード検索(検索結果が出て、全件数が分かる)
        page.fill("#keyword-input", "ネタ")
        page.wait_for_timeout(400)
        filtered_text = (page.text_content("#result-count") or "").strip()
        m = re.search(r"(\d+)件\s*/\s*全(\d+)件", filtered_text)
        if not m:
            fail(f"検索結果の件数表示の形式が想定と違います: {filtered_text!r}")
        hits, total = int(m.group(1)), int(m.group(2))
        if total == 0:
            fail("全件数が0件です。シートの読み込みに失敗している可能性があります。")
        if hits == 0 or hits >= total:
            fail(f"キーワード検索で件数が絞られていません: {filtered_text!r}")
        print(f"OK: 全シート読み込み・キーワード検索 ({filtered_text})")
        first_radioname = page.get_attribute(".radioname-chip", "data-radioname")
        if banner_visible and page.is_visible("#latest-episode"):
            fail("検索中も最新回バナーが表示されています。")

        # 検索を消すとトップに戻る
        page.fill("#keyword-input", "")
        page.wait_for_timeout(400)
        if "回の投稿" not in (page.text_content("#result-count") or ""):
            fail("検索を消してもトップ(最新回の投稿)に戻りません。")
        if banner_visible and not page.is_visible("#latest-episode"):
            fail("検索を消しても最新回バナーが戻りません。")
        print("OK: 検索を消すとトップに戻る")

        # ラジオネーム検索(キーワード検索と同じ見た目にする。固定の検索窓を高くしないよう、絞り込みパネル側に置く)
        page.click("#filter-panel summary")
        ui_check = page.evaluate(
            """() => ({
              radioClass: document.getElementById('radioname-input').className,
              keywordClass: document.getElementById('keyword-input').className,
              activeFiltersInSearchBar: document.querySelector('.search-bar').contains(document.getElementById('active-filters')),
              overflow: (() => { const i = document.getElementById('radioname-input'); const r = i.getBoundingClientRect();
                return r.right > document.documentElement.clientWidth + 1; })(),
            })"""
        )
        if ui_check["radioClass"] != ui_check["keywordClass"]:
            fail(f"ラジオネーム検索欄が、キーワード検索欄と同じ見た目(クラス)になっていません: {ui_check}")
        if ui_check["overflow"]:
            fail("ラジオネーム検索欄が、画面の右端からはみ出しています。")
        if not ui_check["activeFiltersInSearchBar"]:
            fail("適用中の絞り込み(#active-filters)が、固定の検索窓(.search-bar)の中にありません。")
        print("OK: ラジオネーム検索欄の見た目(キーワードと同じ) / 適用中の絞り込みが検索窓と同様に常に上部表示")
        if first_radioname:
            page.fill("#radioname-input", first_radioname)
            page.wait_for_timeout(400)
            rn_text = (page.text_content("#result-count") or "").strip()
            print(f"OK: ラジオネーム検索 ({rn_text})")
            page.fill("#radioname-input", "")
            page.wait_for_timeout(300)
        else:
            print("WARN: ラジオネームのチップが見つからず、ラジオネーム検索の確認をスキップしました。")

        # コーナーで絞り込み(現行コーナー): 「すべて」+ 現行コーナー(その他は含まない)が、最初から表示されている
        # (ボタン一覧は絞り込み変更のたびに再描画されるため、都度クエリし直す)
        CORNER_FLAT_SELECTOR = "#corner-filter .corner-row-all .filter-btn, #corner-filter .corner-row-current .filter-btn"
        sheet_buttons = page.query_selector_all(CORNER_FLAT_SELECTOR)
        expected_order = [
            "すべて", "ともはるさ～ん", "リスナージングル", "ラジ父大喜利", "ワーキャーのコーナー", "俺にもありました",
            "優しいゴージャスさん", "パンダマン/デービーバックファイト", "みんなで！韻豆", "ガクにもわかりますか？", "エンディングのコーナー",
        ]
        # 投稿の記載順(コーナー順)は、その他も含めた全シートの並び(config.jsのsheetsの並び)どおりになる
        record_order = expected_order + ["その他"]
        actual_order = [b.text_content().strip() for b in sheet_buttons]
        if actual_order != expected_order:
            fail(f"現行コーナーのボタンの並びが仕様と違います:\n  実際: {actual_order}\n  仕様: {expected_order}")
        print("OK: 現行コーナーのボタンの並び順(「すべて」+ その他以外の全コーナー、最初から表示)")
        if len(sheet_buttons) > 1:
            sheet_label = sheet_buttons[1].text_content().strip()
            sheet_buttons[1].click()
            page.wait_for_timeout(400)
            sheet_text = (page.text_content("#result-count") or "").strip()
            if "全" not in sheet_text:
                fail(f"コーナーで絞り込みで検索結果が表示されていません: {sheet_text!r}")
            print(f"OK: コーナーで絞り込み ({sheet_text})")

            # コーナーで絞り込んだときも、放送回・ラジオネームと同様に、検索窓の下にチップ+解除ボタンが出る
            chip_text = (page.text_content("#active-filters") or "").strip()
            if f"コーナー：{sheet_label}" not in chip_text:
                fail(f"コーナーで絞り込み中のチップが表示されていません: {chip_text!r}(期待するコーナー名: {sheet_label!r})")
            page.click('#active-filters .active-chip-clear[data-clear="corner"]')
            page.wait_for_timeout(300)
            if not page.query_selector(CORNER_FLAT_SELECTOR).evaluate("e => e.classList.contains('is-active')"):
                fail("コーナーのチップの「解除」を押しても、「すべて」に戻っていません。")
            print(f"OK: コーナーで絞り込み中のチップ表示・解除 ({sheet_label})")
        else:
            fail("現行コーナーのボタンが見つかりません。")

        # 放送回範囲の絞り込み(直近の回番号を対象にする)
        page.fill("#episode-from", "270")
        page.fill("#episode-to", "280")
        page.wait_for_timeout(400)
        range_text = (page.text_content("#result-count") or "").strip()
        m3 = re.search(r"(\d+)件", range_text)
        if not m3 or int(m3.group(1)) == 0 or int(m3.group(1)) >= total:
            fail(f"放送回範囲の絞り込みが効いていません: {range_text!r}")
        print(f"OK: 放送回範囲の絞り込み ({range_text})")

        # 並び替え(昇順/降順): 検索中のみ表示される。範囲絞り込みを維持したまま確認する
        page.click("#sort-toggle")
        page.wait_for_timeout(200)
        label_asc = page.text_content("#sort-toggle")
        first_asc = page.eval_on_selector(".result-card .badge-episode", "e => e.textContent.trim()")
        page.click("#sort-toggle")
        page.wait_for_timeout(200)
        label_desc = page.text_content("#sort-toggle")
        first_desc = page.eval_on_selector(".result-card .badge-episode", "e => e.textContent.trim()")
        if "放送回昇順" not in label_asc or "放送回降順" not in label_desc:
            fail(f"並び替えボタンの表示が想定と違います: {label_asc!r} / {label_desc!r}")
        if int(first_asc.rstrip("回")) >= int(first_desc.rstrip("回")):
            fail(f"並び替えが効いていません: 昇順の先頭={first_asc} / 降順の先頭={first_desc}")
        print(f"OK: 並び替え (昇順の先頭 {first_asc} / 降順の先頭 {first_desc})")
        page.click("#sort-toggle")  # コーナー順に戻す
        page.fill("#episode-from", "")
        page.fill("#episode-to", "")
        page.wait_for_timeout(300)

        # 投稿の表示順(記載順)も、絞り込みボタンと同じシートの並び(放送回で固まっているので、ラジ父大喜利→エンディングのコーナーの順)
        page.fill("#episode-from", "279")
        page.fill("#episode-to", "279")
        page.wait_for_timeout(500)
        sheet_seq = page.eval_on_selector_all(".result-card .sheet-chip", "els => els.map(e => e.textContent.trim())")
        order_idx = {n: i for i, n in enumerate(record_order[1:])}
        idx = [order_idx[n] for n in sheet_seq]
        if idx != sorted(idx):
            fail(f"投稿の記載順が、絞り込みボタンのシートの並びと違います: {sheet_seq}")
        print(f"OK: 投稿の表示順がボタンの並びと一致 (279回の {len(sheet_seq)} 件)")
        page.fill("#episode-from", "")
        page.fill("#episode-to", "")
        page.wait_for_timeout(300)

        # 免責の文言: 冒頭とフッターで同じ文にそろえる
        disclaimer = "真空ジェシカ様・TBSラジオ様・制作関係者様とは関係ありません。"
        if disclaimer not in (page.text_content(".intro") or "") or disclaimer not in (page.text_content(".site-footer") or ""):
            fail("免責の文言が、冒頭とフッターで「" + disclaimer + "」にそろっていません。")
        print("OK: 免責の文言(冒頭・フッター)")

        # 追加の絞り込み(サブフィルター): シートを選んだときだけ現れる
        import collections
        import csv, io, urllib.parse, urllib.request

        sheet_id = "1-PnEwbdiTOfZ3XFLqarqBWe1WMYUfOqVkh3P3Uud-Bo"

        def fetch_rows(sheet_name):
            url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/gviz/tq?" + urllib.parse.urlencode(
                {"tqx": "out:csv", "headers": "1", "sheet": sheet_name}
            )
            rows = list(csv.reader(io.StringIO(urllib.request.urlopen(url).read().decode("utf-8"))))
            return rows[0], rows[1:]

        if not page.evaluate("document.getElementById('filter-panel').open"):
            page.click("#filter-panel summary")

        # 「すべて」では、追加の絞り込みは出ない
        page.click('.filter-btn[data-corner-all="1"]')
        page.wait_for_timeout(300)
        if page.is_visible("#sub-filter"):
            fail("「すべて」を選んでいるのに、追加の絞り込みが表示されています。")

        def select_sheet(name):
            page.click(f'.filter-btn[data-sheet="{name}"]')
            page.wait_for_timeout(400)

        def sub_count():
            m = re.search(r"(\d+)件", page.text_content("#result-count") or "")
            return int(m.group(1)) if m else None

        # ラジオネームの表記ゆれの手動補正(data/radioname-aliases.json)。
        # 元の表記(variant)と、統一後の表記(canonical)の両方の投稿が、canonical の1人分に統合されて表示される。
        with open(os.path.join(os.path.dirname(__file__), "..", "data", "radioname-aliases.json"), encoding="utf-8") as f:
            aliases = json.load(f)
        if aliases:
            variant, canonical = next(iter(aliases.items()))
            ALIAS_SHEETS = [
                "ともはるさん", "リスナージングル", "ラジ父大喜利", "ワーキャー", "俺にもありました",
                "優しいゴージャスさん", "パンダマン", "韻豆", "ガクにもわかりますか？", "竹富島", "日常RTA", "その他",
            ]
            expect_merged = 0
            for sheet_name in ALIAS_SHEETS:
                a_hdr, a_rows = fetch_rows(sheet_name)
                if "ラジオネーム" not in a_hdr:
                    continue
                i_rn, i_ep = a_hdr.index("ラジオネーム"), a_hdr.index("放送回")
                for r in a_rows:
                    if len(r) <= i_rn or r[i_rn].strip() not in (variant, canonical):
                        continue
                    # そのシートの、放送回・ラジオネーム以外のどれかの列に値があれば、本文ありの投稿とみなす
                    if any(v.strip() for j, v in enumerate(r) if j not in (i_ep, i_rn)):
                        expect_merged += 1
            page.click('.filter-btn[data-corner-all="1"]')  # 「すべて」に戻してから確認する
            page.wait_for_timeout(300)
            page.fill("#radioname-input", canonical)
            page.wait_for_timeout(400)
            chip = page.query_selector(f'.radioname-chip[data-radioname="{canonical}"]')
            if not chip:
                fail(f"ラジオネームの表記ゆれ補正「{variant}」→「{canonical}」が反映されていません(該当チップなし)。")
            chip.click()
            page.wait_for_timeout(400)
            names = set(page.eval_on_selector_all(".radioname-chip", "els => els.map(e => e.dataset.radioname)"))
            got_merged = sub_count()
            if names != {canonical} or got_merged != expect_merged:
                fail(
                    f"ラジオネームの表記ゆれ補正「{variant}」→「{canonical}」の件数が違います: "
                    f"{got_merged}(期待{expect_merged})、表示名: {names}"
                )
            page.fill("#radioname-input", "")
            page.click('#active-filters .active-chip-clear[data-clear="radio"]')
            page.wait_for_timeout(300)
            print(f"OK: ラジオネームの表記ゆれ補正(「{variant}」→「{canonical}」、{expect_merged}件に統合)")
        else:
            print("WARN: data/radioname-aliases.json が空のため、表記ゆれ補正の確認をスキップしました。")

        # ラジ父大喜利 → 「お眼鏡賞のみ表示」(on/off)
        hdr, rows = fetch_rows("ラジ父大喜利")
        i_mark, i_odai, i_neta = hdr.index("お眼鏡賞"), hdr.index("お題"), hdr.index("ネタ")
        expect_marked = sum(1 for r in rows if len(r) > i_mark and r[i_mark].strip() and (r[i_odai].strip() or r[i_neta].strip()))
        select_sheet("ラジ父大喜利")
        all_count = sub_count()
        if not page.is_visible('.filter-btn-sub[data-subfilter="mark"]'):
            fail("「ラジ父大喜利」を選んでも、「お眼鏡賞のみ表示」が現れません。")
        page.click('.filter-btn-sub[data-subfilter="mark"]')
        page.wait_for_timeout(400)
        marked_count = sub_count()
        all_marked = page.evaluate(
            "[...document.querySelectorAll('.result-card')].every(c => [...c.querySelectorAll('.badge-mark')].some(b => b.textContent.trim() === 'お眼鏡賞'))"
        )
        if marked_count != expect_marked or not all_marked or all_count <= marked_count:
            fail(f"「お眼鏡賞のみ表示」が仕様どおりに絞り込めていません: 全体={all_count} お眼鏡賞={marked_count}(期待{expect_marked}) 印のみ={all_marked}")
        # サブフィルター選択時も、検索窓下のチップに表示され、「解除」で元に戻せる
        sub_chip_text = (page.text_content("#active-filters") or "").strip()
        if "お眼鏡賞のみ表示" not in sub_chip_text:
            fail(f"サブフィルター選択時のチップに「お眼鏡賞のみ表示」がありません: {sub_chip_text!r}")
        page.click('#active-filters .active-chip-clear[data-clear="subfilter"]')
        page.wait_for_timeout(300)
        if sub_count() != all_count or page.query_selector('.filter-btn-sub.is-active[data-subfilter="mark"]'):
            fail("サブフィルターのチップの「解除」を押しても、お眼鏡賞のみ表示がoffに戻りません。")
        print(f"OK: ラジ父大喜利「お眼鏡賞のみ表示」({marked_count}件 / 全体{all_count}件、チップ表示・解除も確認)")

        # 俺にもありました → 「おまいは俺かのみ表示」(on/off)
        hdr, rows = fetch_rows("俺にもありました")
        i_mark, i_neta, i_han = hdr.index("おまいは俺か"), hdr.index("ネタ"), hdr.index("反応")
        expect_marked = sum(1 for r in rows if len(r) > i_mark and r[i_mark].strip() and (r[i_neta].strip() or r[i_han].strip()))
        select_sheet("俺にもありました")
        page.click('.filter-btn-sub[data-subfilter="mark"]')
        page.wait_for_timeout(400)
        marked_count = sub_count()
        if marked_count != expect_marked:
            fail(f"俺にもありました「おまいは俺かのみ表示」の件数が違います: {marked_count}(期待{expect_marked})")
        print(f"OK: 俺にもありました「おまいは俺かのみ表示」({marked_count}件)")

        # 韻豆 → 「正解」で絞り込み(韻豆・偽韻豆・その他)
        hdr, rows = fetch_rows("韻豆")
        i_ans, i_neta = hdr.index("正解"), hdr.index("ネタ")
        vals = [r[i_ans].strip() for r in rows if len(r) > i_ans and r[i_ans].strip() and (len(r) > i_neta and r[i_neta].strip())]
        expect = {
            "韻豆": vals.count("韻豆"),
            "偽韻豆": vals.count("偽韻豆"),
            "その他": sum(1 for v in vals if v not in ("韻豆", "偽韻豆")),
        }
        select_sheet("韻豆")
        for label, key in [("韻豆", "韻豆"), ("偽韻豆", "偽韻豆"), ("その他", "__other__")]:
            page.click(f'.filter-btn-sub[data-subfilter="answer"][data-subvalue="{key}"]')
            page.wait_for_timeout(400)
            got = sub_count()
            if got != expect[label]:
                fail(f"韻豆「正解」の絞り込み({label})の件数が違います: {got}(期待{expect[label]})")
            # value型のサブフィルターも、チップに「ラベル：選択肢」の形で表示される(「その他」はoptionsのlabelどおり)
            sub_chip_text = (page.text_content("#active-filters") or "").strip()
            if f"正解：{label}" not in sub_chip_text:
                fail(f"韻豆「正解」({label})選択時のチップが違います: {sub_chip_text!r}")
        page.click('#active-filters .active-chip-clear[data-clear="subfilter"]')  # チップの解除で「すべて」に戻す
        page.wait_for_timeout(300)
        if page.query_selector('.filter-btn-sub.is-active[data-subfilter="answer"]:not([data-subvalue=""])'):
            fail("韻豆「正解」のチップを解除しても、「すべて」に戻っていません。")
        print(f"OK: 韻豆「正解」の絞り込み (韻豆{expect['韻豆']}件 / 偽韻豆{expect['偽韻豆']}件 / その他{expect['その他']}件、チップ表示・解除も確認)")

        # ガクにもわかりますか？ → 「わかりますか？」で絞り込み(わかる・わからない)
        hdr, rows = fetch_rows("ガクにもわかりますか？")
        i_ans, i_neta = hdr.index("わかりますか？"), hdr.index("ネタ")
        expect_yes = sum(1 for r in rows if len(r) > i_ans and r[i_ans].strip() == "わかる" and r[i_neta].strip())
        expect_no = sum(1 for r in rows if len(r) > i_ans and r[i_ans].strip() == "わからない" and r[i_neta].strip())
        select_sheet("ガクにもわかりますか？")
        page.click('.filter-btn-sub[data-subfilter="wakaru"][data-subvalue="わかる"]')
        page.wait_for_timeout(400)
        got_yes = sub_count()
        page.click('.filter-btn-sub[data-subfilter="wakaru"][data-subvalue="わからない"]')
        page.wait_for_timeout(400)
        got_no = sub_count()
        if got_yes != expect_yes or got_no != expect_no:
            fail(f"「わかりますか？」の絞り込みの件数が違います: わかる={got_yes}(期待{expect_yes}) わからない={got_no}(期待{expect_no})")
        print(f"OK: ガクにもわかりますか？「わかりますか？」の絞り込み (わかる{expect_yes}件 / わからない{expect_no}件)")

        # コーナーで絞り込み: 期間限定/終了済み/その他(「その他」シートのテーマ列が対象。選択肢は名前で決め打ち。
        # 「ふつおた革命」は、テーマの件名に「（ふつおた革命）」が含まれる投稿が対象。
        # 竹富島・日常RTAは、専用シートを持つ終了済みコーナーとして別途確認する)
        hdr, rows = fetch_rows("その他")
        i_theme, i_mail = hdr.index("テーマ"), hdr.index("メール")
        body_rows = [r for r in rows if len(r) > max(i_theme, i_mail) and (r[i_theme].strip() or r[i_mail].strip())]
        themes_raw = [r[i_theme].strip() for r in body_rows]

        named_corners = [
            ("uso-matsu", "嘘松大捜査", lambda v: bool(re.match(r"^嘘松大捜査", v))),
            ("kono-yo", "この世は壁だらけ", lambda v: v == "この世は壁だらけ"),
            ("gaku-nasshu", "ガクナッシュ", lambda v: v == "ガクナッシュ"),
            ("kokun-battle", "校訓バトル", lambda v: v == "校訓バトル"),
            ("futsuota", "ふつおた革命", lambda v: "（ふつおた革命）" in v),
        ]
        expect_corner = {key: sum(1 for v in themes_raw if match(v)) for key, _label, match in named_corners}
        expect_other = sum(1 for v in themes_raw if not any(match(v) for _k, _l, match in named_corners))

        # 絞り込みパネルを開いて、入れ子の「期間限定・終了済み・その他のコーナー」も開く
        if not page.evaluate("document.getElementById('filter-panel').open"):
            page.click("#filter-panel summary")
        if not page.evaluate("document.querySelector('.corner-more').open"):
            page.click(".corner-more summary")

        corner_more_summary = (page.text_content(".corner-more summary") or "").strip()
        if corner_more_summary != "期間限定・終了済み・その他のコーナー":
            fail(f"「期間限定・終了済み・その他のコーナー」の見出し文言が違います: {corner_more_summary!r}")

        # ボタンの並びが、期間限定5つ・終了済み(竹富島・日常RTA)2つ・その他1つ、の構成になっている
        limited_labels = page.eval_on_selector_all(
            ".corner-more .corner-subgroup:nth-of-type(1) .filter-btn", "els => els.map(e => e.textContent.trim())"
        )
        ended_labels = page.eval_on_selector_all(
            ".corner-more .corner-subgroup:nth-of-type(2) .filter-btn", "els => els.map(e => e.textContent.trim())"
        )
        other_subgroup_label = page.text_content(".corner-more .corner-subgroup:nth-of-type(3) .corner-subgroup-label")
        other_labels = page.eval_on_selector_all(
            ".corner-more .corner-subgroup:nth-of-type(3) .filter-btn", "els => els.map(e => e.textContent.trim())"
        )
        if limited_labels != ["嘘松大捜査", "この世は壁だらけ", "ガクナッシュ", "校訓バトル", "ふつおた革命"]:
            fail(f"「期間限定」のコーナーの並び・表示が違います: {limited_labels}")
        if ended_labels != ["竹富島", "日常RTA"]:
            fail(f"「終了済み」のコーナーの並び・表示が違います: {ended_labels}")
        if (other_subgroup_label or "").strip() != "その他":
            fail(f"「その他」の見出し(期間限定・終了済みと同じ灰色の小見出し)がありません: {other_subgroup_label!r}")
        if not other_labels or other_labels[0] != "その他全て":
            fail(f"「その他全て」ボタンが先頭にありません: {other_labels}")
        print("OK: 「期間限定・終了済み・その他のコーナー」の並び・表示(終了済みに竹富島・日常RTAが表示される)")

        # 竹富島・日常RTA(専用シートを持つ終了済みコーナー)は、他の現行コーナーと同じ要領で選べる
        for sheet_name in ("竹富島", "日常RTA"):
            s_hdr, s_rows = fetch_rows(sheet_name)
            i_neta = s_hdr.index("ネタ")
            s_expect = sum(1 for r in s_rows if len(r) > i_neta and r[i_neta].strip())
            page.click(f'.corner-more .filter-btn[data-sheet="{sheet_name}"]')
            page.wait_for_timeout(400)
            got = sub_count()
            if got != s_expect:
                fail(f"終了済みコーナー「{sheet_name}」の絞り込みの件数が違います: {got}(期待{s_expect})")
            chip_text = (page.text_content("#active-filters") or "").strip()
            if f"コーナー：{sheet_name}" not in chip_text:
                fail(f"終了済みコーナー「{sheet_name}」選択時のチップが違います: {chip_text!r}")
        page.query_selector(CORNER_FLAT_SELECTOR).click()  # 「すべて」に戻す
        page.wait_for_timeout(300)
        print("OK: 終了済みコーナー(竹富島・日常RTA)の絞り込み・チップ表示")

        if not page.evaluate("document.querySelector('.corner-more').open"):
            page.click(".corner-more summary")

        # 「その他」の中は、個別のテーマでも選べる(選択肢はあらかじめ書かず、データから毎回拾い集める)
        other_theme_counts = collections.Counter(
            "-" if v == "" else v for v in themes_raw if not any(match(v) for _k, _l, match in named_corners)
        )
        other_theme_buttons = page.query_selector_all(
            '.corner-more .corner-subgroup:nth-of-type(3) .filter-btn[data-other-theme]'
        )
        if len(other_theme_buttons) != len(other_theme_counts):
            fail(
                f"「その他」内の個別テーマの選択肢の数が、スプレッドシートの実際の値({len(other_theme_counts)}種類)と合いません"
                f"(ボタン{len(other_theme_buttons)}個)。"
            )
        top_other_theme, top_other_expect = other_theme_counts.most_common(1)[0]
        top_other_label = "-（件名不明）" if top_other_theme == "-" else top_other_theme
        top_other_btn = page.query_selector(f'.filter-btn[data-corner-key="__other__"][data-other-theme="{top_other_theme}"]')
        if not top_other_btn or top_other_btn.text_content().strip() != top_other_label:
            fail(f"「その他」内のテーマ「{top_other_theme}」のボタンが、想定の表示(「{top_other_label}」)と違います。")
        top_other_btn.click()
        page.wait_for_timeout(400)
        got_top_other = sub_count()
        if got_top_other != top_other_expect:
            fail(f"「その他」内のテーマ「{top_other_theme}」の絞り込みの件数が違います: {got_top_other}(期待{top_other_expect})")
        # 「その他」内の個別テーマを選んだときも、検索窓の下にそのテーマ名のチップが出る
        other_chip_text = (page.text_content("#active-filters") or "").strip()
        if f"コーナー：{top_other_label}" not in other_chip_text:
            fail(f"「その他」内の個別テーマ選択時のチップが違います: {other_chip_text!r}(期待するテーマ名: {top_other_label!r})")
        print(f"OK: 「その他」内の個別テーマの絞り込み(選択肢{len(other_theme_counts)}種類、最多「{top_other_label}」{top_other_expect}件、チップ表示あり)")

        # 各コーナーの件数が、スプレッドシートから数えた値と一致する(「嘘松大捜査」は年が変わっても前方一致で拾う)
        for key, label, _match in named_corners:
            page.click(f'.filter-btn[data-corner-key="{key}"]')
            page.wait_for_timeout(400)
            got = sub_count()
            if got != expect_corner[key]:
                fail(f"「{label}」の絞り込みの件数が違います: {got}(期待{expect_corner[key]})")
        print(f"OK: 期間限定コーナーの絞り込み ({', '.join(f'{l}{expect_corner[k]}件' for k, l, _m in named_corners)})")

        # 「その他」シートのカード(期間限定コーナーで絞り込み中)のコーナー名タップは、個別のテーマではなく
        # 「その他」全体への絞り込みに戻る(cornerKeyがnullになっても、「コーナー：その他」のチップが正しく出る)
        page.click("button.sheet-chip")
        page.wait_for_timeout(400)
        other_total_chip = (page.text_content("#active-filters") or "").strip()
        if "コーナー：その他" not in other_total_chip:
            fail(f"「その他」シートのカードのコーナー名タップ後のチップが違います: {other_total_chip!r}")
        if sub_count() != len(themes_raw):
            fail(f"「その他」シートのカードのコーナー名タップ後の件数が違います: {sub_count()}(期待{len(themes_raw)})")
        print(f"OK: 「その他」シートのカード内のコーナー名タップで、「その他」全体に絞り込める({len(themes_raw)}件)")
        # コーナー名タップでcornerKeyがnullに戻ると、入れ子の折りたたみも閉じる(選んだコーナーが無いため)。後続の確認のため開き直す
        if not page.evaluate("document.querySelector('.corner-more').open"):
            page.click(".corner-more summary")

        # 「その他全て」(期間限定のどれにも当てはまらない投稿をまとめたもの)
        page.click('.filter-btn[data-corner-key="__other__"]:not([data-other-theme])')
        page.wait_for_timeout(400)
        got_other = sub_count()
        if got_other != expect_other:
            fail(f"「その他全て」の件数が違います: {got_other}(期待{expect_other})")
        print(f"OK: 「その他全て」の絞り込み ({got_other}件)")

        # その他: 本文(メール)中の「---」は、文字が消えてそこで改行される。
        # 「---」を含む投稿が実際にあるテーマ(ガクナッシュ)を選んで絞り込んでから確認する。
        if any("---" in r[i_mail] for r in body_rows if len(r) > i_mail):
            page.click('.filter-btn[data-corner-key="gaku-nasshu"]')
            page.wait_for_timeout(400)
            dash_check = page.evaluate(
                """() => {
                  const vals = [...document.querySelectorAll('.result-card .field-normal .field-value')];
                  const hit = vals.find(v => v.innerHTML.includes('<br>'));
                  return hit ? { html: hit.innerHTML, text: hit.textContent } : null;
                }"""
            )
            if not dash_check:
                fail("「---」を含む投稿があるのに、改行(<br>)になっているメール本文が見つかりません。")
            if "---" in dash_check["text"]:
                fail(f"「---」が改行に変わらず、文字として残っています: {dash_check['text'][:80]!r}")
            print(f"OK: その他「メール」の「---」が改行になっている (例: {dash_check['text'][:40]}…)")
        else:
            print("WARN: 「---」を含む投稿が見つからず、改行の確認をスキップしました。")

        # その他: 本文の最後がURLの投稿は、「この投稿をみる」のリンクになる(URLの文字は表示に出ない)
        if any(re.search(r"https?://\S+\s*$", r[i_mail]) for r in body_rows if len(r) > i_mail):
            page.click('.filter-btn[data-corner-key="uso-matsu"]')
            page.wait_for_timeout(400)
            url_check = page.evaluate(
                """() => {
                  const card = [...document.querySelectorAll('.result-card')].find(c => c.querySelector('.field-value a'));
                  if (!card) return null;
                  const a = card.querySelector('.field-value a');
                  return { label: a.textContent.trim(), href: a.href, target: a.target, bodyText: card.querySelector('.field-value').textContent };
                }"""
            )
            if not url_check:
                fail("文末にURLがある投稿があるのに、「この投稿をみる」のリンクになっているカードが見つかりません。")
            if url_check["label"] != "この投稿をみる" or not url_check["href"].startswith("http") or url_check["target"] != "_blank":
                fail(f"「この投稿をみる」リンクの表示・リンク先が仕様と違います: {url_check}")
            if "http://" in url_check["bodyText"] or "https://" in url_check["bodyText"]:
                fail(f"URLの文字がそのまま本文に残っています: {url_check['bodyText'][-80:]!r}")
            print(f"OK: その他「メール」の文末URLが「この投稿をみる」のリンクになっている ({url_check['href']})")
        else:
            print("WARN: 文末にURLがある投稿が見つからず、リンク化の確認をスキップしました。")

        page.click('.filter-btn[data-corner-all="1"]')  # すべてに戻す
        page.wait_for_timeout(300)

        # シートを切り替えると、追加の絞り込みは消える(選択も解除される)
        select_sheet("パンダマン")
        if page.is_visible("#sub-filter"):
            fail("追加の絞り込みのない「パンダマン」で、追加の絞り込みが表示されています。")
        page.click('.filter-btn[data-corner-all="1"]')
        page.wait_for_timeout(300)

        # 表記: ページ内(投稿の本文を除く)の「ポッドキャスト」「podcast」は、「Podcast」にそろえる
        notation = page.evaluate(
            """() => {
              const c = document.body.cloneNode(true);
              c.querySelectorAll('.card-body, script').forEach(e => e.remove());
              const text = c.textContent;
              return text.match(/ポッドキャスト|(?<![A-Za-z])podcast(?![A-Za-z])/g) || [];
            }"""
        )
        if notation:
            fail(f"「Podcast」以外の表記が残っています: {notation}")
        print("OK: Podcastの表記(投稿の本文を除く)")

        # ---- 投稿カードの見出し・右下のリンク ----
        page.fill("#keyword-input", "ネタ")
        page.wait_for_timeout(500)
        head = page.evaluate(
            """() => {
              const card = document.querySelector('.result-card');
              const pick = (sel) => { const e = card.querySelector(sel); const s = getComputedStyle(e);
                return { text: e.textContent.trim(), border: s.borderTopWidth + ' ' + s.borderTopColor, radius: s.borderTopLeftRadius,
                         tag: e.tagName, top: Math.round(e.getBoundingClientRect().top) }; };
              return { sheet: pick('.sheet-chip'), episode: pick('.badge-episode'), radio: pick('.radioname-chip'),
                       hasEpisodeAnchor: !!card.querySelector('a.badge-episode') };
            }"""
        )
        same = {(head[k]["border"], head[k]["radius"]) for k in ("sheet", "episode", "radio")}
        if len(same) != 1:
            fail(f"コーナー名・放送回・ラジオネームが同じ丸枠になっていません: {head}")
        if head["sheet"]["top"] != head["episode"]["top"]:
            print("WARN: 見出しの丸枠が折り返して2行になっています(名前が長い場合は正常)。")
        if not head["radio"]["text"].startswith("ラジオネーム："):
            fail(f"ラジオネームの前に「ラジオネーム：」が付いていません: {head['radio']['text']!r}")
        if head["hasEpisodeAnchor"] or head["episode"]["tag"] != "BUTTON":
            fail(f"放送回がリンクのままです(絞り込みボタンにする): {head['episode']}")
        print("OK: 見出しの丸枠(コーナー名・放送回・ラジオネーム)と「ラジオネーム：」の表記")

        # カードの右下に「この回をPodcastで聞く」のリンク
        pod = page.evaluate(
            """() => {
              const card = [...document.querySelectorAll('.result-card')].find(c => c.querySelector('.podcast-link'));
              if (!card) return null;
              const a = card.querySelector('.podcast-link').getBoundingClientRect(); const c = card.getBoundingClientRect();
              return { text: card.querySelector('.podcast-link').textContent.trim(), href: card.querySelector('.podcast-link').href,
                       target: card.querySelector('.podcast-link').target,
                       right: c.right - a.right, bottom: c.bottom - a.bottom, leftHalf: a.left > c.left + c.width / 2 };
            }"""
        )
        if not pod or pod["text"] != "この回をPodcastで聞く" or "podcasts.apple.com" not in pod["href"] or pod["target"] != "_blank":
            fail(f"カード右下のPodcastリンクが仕様と違います: {pod}")
        if pod["right"] > 30 or pod["bottom"] > 30:
            fail(f"Podcastリンクがカードの右下にありません: {pod}")
        print("OK: カード右下の「この回をPodcastで聞く」リンク")

        # 放送回のタップは、その回だけへの絞り込み
        ep_label = page.eval_on_selector("button.badge-episode", "e => e.textContent.trim()")
        page.click("button.badge-episode")
        page.wait_for_timeout(500)
        labels = set(page.eval_on_selector_all(".result-card .badge-episode", "els => els.map(e => e.textContent.trim())"))
        vals = page.evaluate("[document.getElementById('episode-from').value, document.getElementById('episode-to').value]")
        chip_text = page.text_content("#active-filters") or ""
        num = ep_label.rstrip("回")
        if labels != {ep_label} or vals != [num, num] or f"第{num}回" not in chip_text:
            fail(f"放送回のタップで絞り込めていません: labels={labels} inputs={vals} chip={chip_text!r}")
        page.click('.active-chip-clear[data-clear="episode"]')
        page.wait_for_timeout(400)
        vals2 = page.evaluate("[document.getElementById('episode-from').value, document.getElementById('episode-to').value]")
        if vals2 != ["", ""] or page.is_visible('.active-chip-clear[data-clear="episode"]'):
            fail("放送回の絞り込みを「解除」できません。")
        print(f"OK: 放送回のタップで絞り込み・解除 ({ep_label})")

        # コーナー名のタップは、そのコーナー(シート)だけへの絞り込み(放送回・ラジオネームと同じ仕様)
        sheet_label = page.eval_on_selector("button.sheet-chip", "e => e.textContent.trim()")
        page.click("button.sheet-chip")
        page.wait_for_timeout(500)
        sheet_labels = set(page.eval_on_selector_all(".result-card .sheet-chip", "els => els.map(e => e.textContent.trim())"))
        corner_chip_text = page.text_content("#active-filters") or ""
        if sheet_labels != {sheet_label} or f"コーナー：{sheet_label}" not in corner_chip_text:
            fail(f"コーナー名のタップで絞り込めていません: labels={sheet_labels} chip={corner_chip_text!r}")
        page.click('#active-filters .active-chip-clear[data-clear="corner"]')
        page.wait_for_timeout(400)
        if page.is_visible('.active-chip-clear[data-clear="corner"]'):
            fail("コーナー名のタップによる絞り込みを「解除」できません。")
        print(f"OK: コーナー名のタップで絞り込み・解除 ({sheet_label})")

        # ラジオネームのタップは、その人だけへの絞り込み(完全一致)
        name = page.get_attribute(".radioname-chip", "data-radioname")
        page.click(".radioname-chip")
        page.wait_for_timeout(500)
        names = set(page.eval_on_selector_all(".result-card .radioname-chip", "els => els.map(e => e.dataset.radioname)"))
        if names != {name} or f"ラジオネーム：{name}" not in (page.text_content("#active-filters") or ""):
            fail(f"ラジオネームのタップで絞り込めていません: {names}")
        # 「ラジオネームで絞り込み」内にも、コーナー・放送回と同様に、現在の選択状態がその場で見える
        if not page.evaluate("document.getElementById('filter-panel').open"):
            page.click("#filter-panel summary")
        status_text = (page.text_content("#radioname-exact-status-text") or "").strip()
        if page.get_attribute("#radioname-exact-status", "hidden") is not None or status_text != name:
            fail(f"「ラジオネームで絞り込み」内に、選択中のラジオネームが表示されていません: {status_text!r}(期待{name!r})")
        print("OK: ラジオネーム欄内にも選択状態を表示(コーナー・放送回と同様)")
        page.click("#active-filters .active-chip-clear[data-clear=\"radio\"]")
        page.wait_for_timeout(300)
        if page.get_attribute("#radioname-exact-status", "hidden") is None:
            fail("固定の検索窓側で解除しても、「ラジオネームで絞り込み」内の表示が消えません。")
        page.fill("#keyword-input", "")
        page.wait_for_timeout(400)
        print("OK: ラジオネームのタップで絞り込み・解除")

        # リセットボタン: トップでは出ず、検索・絞り込み中だけ出る。押すとすべて初期状態に戻る
        if page.is_visible("#reset-all"):
            fail("検索していないのに、リセットボタンが表示されています。")
        page.fill("#keyword-input", "ネタ")
        page.fill("#radioname-input", "あ")
        page.fill("#episode-from", "270")
        page.query_selector_all(CORNER_FLAT_SELECTOR)[2].click()  # 「すべて」以外のコーナーを選ぶ
        page.click("#sort-toggle")
        page.wait_for_timeout(500)
        if not page.is_visible("#reset-all"):
            fail("検索・絞り込み中なのに、リセットボタンが表示されていません。")
        page.click("#reset-all")
        page.wait_for_timeout(400)
        state = page.evaluate(
            """() => ({
              inputs: ['keyword-input', 'radioname-input', 'episode-from', 'episode-to'].map(id => document.getElementById(id).value),
              active: document.querySelector('.filter-btn.is-active').textContent.trim(),
              sort: document.getElementById('sort-toggle').textContent.trim(),
              count: document.getElementById('result-count').textContent.trim(),
              reset: !document.getElementById('reset-all').hidden,
            })"""
        )
        if any(state["inputs"]) or state["active"] != "すべて" or "コーナー順" not in state["sort"] or "回の投稿" not in state["count"] or state["reset"]:
            fail(f"リセット後に初期状態へ戻っていません: {state}")
        print("OK: リセットボタン(全条件を解除してトップに戻る)")

        # タイトルをタップすると最初の画面に戻る
        page.click("#filter-panel summary") if not page.evaluate("document.getElementById('filter-panel').open") else None
        page.fill("#keyword-input", "川北")
        page.query_selector_all(CORNER_FLAT_SELECTOR)[3].click()
        page.wait_for_timeout(400)
        page.fill("#keyword-input", "")
        page.wait_for_timeout(400)
        page.click(".results-header")  # トップの最新回の投稿を開いておく(タイトルのタップで閉じに戻ることを確認する)
        page.query_selector_all(CORNER_FLAT_SELECTOR)[3].click()
        page.wait_for_timeout(300)
        page.evaluate("window.scrollTo(0, 600)")
        page.click("#site-title-link")
        page.wait_for_timeout(400)
        back = page.evaluate(
            """() => ({
              keyword: document.getElementById('keyword-input').value,
              active: document.querySelector('.filter-btn.is-active').textContent.trim(),
              open: document.getElementById('filter-panel').open,
              y: Math.round(window.scrollY),
              count: document.getElementById('result-count').textContent.trim(),
              url: location.pathname,
            })"""
        )
        back["collapsed"] = page.evaluate("document.getElementById('results-list').hidden")
        if back["keyword"] or back["active"] != "すべて" or back["open"] or back["y"] != 0 or "回の投稿" not in back["count"] or not back["collapsed"]:
            fail(f"タイトルをタップしても最初の画面に戻りません: {back}")
        print("OK: タイトルのタップで最初の画面に戻る")

        # カードのPodcastリンク(整数の回で episodes.json にデータがある場合)
        pod_links = page.query_selector_all(".result-card .podcast-link")
        if pod_links:
            print(f"OK: 「この回をPodcastで聞く」リンクあり ({len(pod_links)}件)")
        else:
            print("WARN: Podcastリンクが見つかりません(episodes.jsonが空の場合は正常)。")

        # ---- フッター(一番下にクレジット) ----
        footer_ps = page.eval_on_selector_all(".site-footer p", "els => els.map(e => e.textContent.trim())")
        footer_text = " ".join(footer_ps).replace("\u2060", "")  # 改行位置の制御用の文字は除く
        if "データ提供：きゅうり大好きっ子ちゃん(@pomp364)様" not in footer_text:
            fail("フッターに「データ提供：きゅうり大好きっ子ちゃん(@pomp364)様」がありません。")
        if "非公式" not in footer_text:
            fail("フッターに非公式ファンサイトの表記がありません。")
        if "投稿内容やラジオネームはラジオを聴いて集計しています" not in footer_text:
            fail("フッターに集計精度についての注記がありません。")
        if not footer_ps or "サイト作成：shanagi(@shanagi314)" not in footer_ps[-1]:
            fail("フッターの一番下に「サイト作成：shanagi(@shanagi314)」がありません。")
        if not page.query_selector('.site-footer a[href*="docs.google.com/spreadsheets"]'):
            fail("フッターに元スプレッドシートへのリンクがありません。")
        print("OK: フッターのクレジット")

        browser.close()

    if console_errors:
        fail("コンソールエラーが出ています:\n" + "\n".join(console_errors))
    print("OK: コンソールエラーなし")

    print("\nすべての確認が完了しました。")


if __name__ == "__main__":
    main()
