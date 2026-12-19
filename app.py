import streamlit as st
import pandas as pd
from modules.database import init_db, add_player, get_players, update_player, delete_player, create_session, get_sessions, get_session_players, set_session_players, get_matches, save_round, save_score, get_player_stats, get_pair_history, clear_session_matches, delete_sessions, get_current_roster_version, get_roster_for_round
from modules.optimizer import generate_round

st.set_page_config(page_title="テニス組み合わせ管理", page_icon="🎾", layout="wide")
try:
    init_db()
except Exception as exc:
    st.error("Googleスプレッドシートに接続できませんでした。Renderの環境変数と共有設定を確認してください。")
    st.code(str(exc))
    st.stop()

st.title("🎾 テニス・ダブルス組み合わせ管理")
st.caption("参加者管理から、男女ペア優先・実力バランスを考慮した組み合わせ作成まで")

tabs = st.tabs(["本日の組み合わせ", "参加者管理", "参加者選択", "試合履歴・成績"])

with tabs[0]:
    st.subheader("試合セッション")
    sessions = get_sessions()
    session_map = {f'{s["session_date"]}（ID: {s["id"]}）': s["id"] for s in sessions}
    c1, c2 = st.columns([3, 1])
    with c1:
        selected_label = st.selectbox("作業するセッション", list(session_map.keys()) or ["セッションがありません"])
    with c2:
        new_date = st.date_input("新しい開催日")
        if st.button("開催日で新規セッション作成", use_container_width=True):
            sid = create_session(str(new_date), 2)
            st.rerun()

    # 削除対象を複数選択し、確認後に選択したセッションだけを削除
    if sessions:
        with st.expander("セッションの削除", expanded=False):
            delete_options = {
                f'{s["session_date"]}（ID: {s["id"]}）': s["id"]
                for s in sessions
            }
            delete_labels = st.multiselect(
                "削除するセッションを選択",
                options=list(delete_options.keys()),
                key="session_delete_selection",
                help="複数のセッションを選択できます。選択していないセッションは削除されません。"
            )
            if delete_labels:
                delete_ids = [delete_options[label] for label in delete_labels]
                st.warning(
                    f"選択した {len(delete_ids)} 件のセッションと、その試合履歴・参加者設定を削除します。"
                )
                confirm_delete = st.checkbox(
                    "選択したセッションを削除することを確認しました",
                    key="session_delete_confirm"
                )
                if st.button(
                    "選択したセッションを削除",
                    type="secondary",
                    disabled=not confirm_delete,
                    use_container_width=True,
                    key="delete_selected_sessions_button"
                ):
                    deleted_count = delete_sessions(delete_ids)
                    st.session_state.pop("session_delete_selection", None)
                    st.session_state.pop("session_delete_confirm", None)
                    st.success(f"{deleted_count} 件のセッションを削除しました。")
                    st.rerun()

    sid = session_map.get(selected_label) if sessions and selected_label in session_map else None
    if sid:
        roster = get_session_players(sid)
        # 各ラウンドを作成した時点の参加者番号を履歴から取得する。
        player_name_by_id = {p["id"]: p["name"] for p in get_players(active_only=False)}

        def display_player(player_id, number_map):
            number = number_map.get(player_id)
            name = player_name_by_id.get(player_id, "不明")
            if number is None:
                return name
            circled_number = chr(9311 + number) if 1 <= number <= 20 else f"{number}."
            return f"{circled_number}{name}"

        current_roster_version = get_current_roster_version(sid)
        version_label = f" ／ 参加者構成ID：**{current_roster_version['id']}**" if current_roster_version else ""
        st.write(f"参加者：**{len(roster)}人** ／ 標準コート数：**2面**{version_label}")
        if len(roster) < 4:
            st.info("組み合わせを作るには、参加者を4人以上登録してください。「参加者選択」タブで本日の参加者を設定できます。")
        else:
            rounds = get_matches(sid)
            round_no = max([m["round_number"] for m in rounds], default=0) + 1
            st.markdown("#### 組み合わせ条件")
            col1, col2 = st.columns(2)
            with col1:
                court_count = st.selectbox("使用コート数", [1, 2], index=1)
            with col2:
                balance_strength = st.checkbox("実力差を考慮する", value=True)
            if st.button("🎲 次のラウンドを自動生成", type="primary", use_container_width=True):
                if len(roster) < court_count * 4:
                    st.error(f"{court_count}面で試合をするには最低{court_count*4}人必要です。")
                else:
                    history = get_pair_history(sid)
                    stats = get_player_stats(sid)
                    use_selection_order = st.session_state.get(f"selection_order_priority_{sid}", False) and round_no == 1
                    result = generate_round(
                        roster, stats, history, court_count, balance_strength,
                        prioritize_selection_order=use_selection_order
                    )
                    current_version = get_current_roster_version(sid)
                    save_round(
                        sid, round_no, result["matches"], result["resting"],
                        roster_version_id=current_version["id"] if current_version else None,
                    )
                    st.success(f"第{round_no}ラウンドを作成しました。")
                    st.rerun()

            if rounds:
                st.markdown("#### これまでの組み合わせ")
                for rn in sorted(set(m["round_number"] for m in rounds), reverse=True):
                    st.markdown(f"**第{rn}ラウンド**")
                    round_matches = [m for m in rounds if m["round_number"] == rn]
                    historical_roster = get_roster_for_round(sid, rn)
                    if historical_roster is not None:
                        round_number_map = {p["id"]: p["selection_number"] for p in historical_roster}
                    else:
                        # 構成履歴を導入する前のラウンドは従来どおり現在名簿順で表示。
                        round_number_map = {p["id"]: i for i, p in enumerate(roster, start=1)}
                    cols = st.columns(max(1, len(round_matches)))
                    for idx, match in enumerate(round_matches):
                        with cols[idx]:
                            st.markdown(f"**{match['court_number']}番コート**")
                            team_a_display = "・".join(display_player(match[key], round_number_map) for key in ("team_a_p1", "team_a_p2"))
                            team_b_display = "・".join(display_player(match[key], round_number_map) for key in ("team_b_p1", "team_b_p2"))
                            st.markdown(f"🔵 {team_a_display}")
                            st.markdown("🆚")
                            st.markdown(f"🟠 {team_b_display}")
                            if match["score_a"] is not None or match["score_b"] is not None:
                                st.caption(f"結果：{match['score_a']} - {match['score_b']}")
                            with st.expander("スコア入力"):
                                with st.form(f"score_{match['id']}"):
                                    sa = st.number_input("チームA", min_value=0, max_value=99, value=int(match["score_a"] or 0), key=f"sa{match['id']}")
                                    sb = st.number_input("チームB", min_value=0, max_value=99, value=int(match["score_b"] or 0), key=f"sb{match['id']}")
                                    if st.form_submit_button("結果を保存"):
                                        save_score(match["id"], sa, sb)
                                        st.rerun()
                st.markdown("#### 直近ラウンドの休憩者")
                last_round = max(m["round_number"] for m in rounds)
                resting = sorted(set(name for m in rounds if m["round_number"] == last_round for name in (m["resting"] or "").split(",") if name))
                if resting:
                    st.write("、".join(resting))
                else:
                    st.caption("休憩者情報はありません。")
    else:
        st.info("まず開催日を選択して、新しいセッションを作成してください。")

with tabs[1]:
    st.subheader("参加者管理")
    with st.expander("新しい参加者を登録", expanded=True):
        with st.form("add_player_form", clear_on_submit=True):
            name = st.text_input("名前")
            a, b, c = st.columns(3)
            gender = a.selectbox("性別", ["男性", "女性", "未設定"])
            level = b.selectbox("テニスレベル", ["初級", "中級", "上級"], index=1)
            rating = c.slider("実力評価（1～5）", 1, 5, 3)
            if st.form_submit_button("参加者を登録"):
                if name.strip():
                    add_player(name.strip(), gender, level, rating)
                    st.success("登録しました。")
                    st.rerun()
                else:
                    st.error("名前を入力してください。")
    players = get_players(active_only=False)
    if players:
        df = pd.DataFrame(players)
        st.dataframe(df[["id", "name", "gender", "level", "rating", "active"]].rename(columns={
            "id":"ID", "name":"名前", "gender":"性別", "level":"レベル", "rating":"実力評価", "active":"有効"
        }), use_container_width=True, hide_index=True)
        with st.expander("参加者情報の編集・削除"):
            ids = {f'{p["name"]}（ID:{p["id"]}）': p for p in players}
            label = st.selectbox("編集する参加者", list(ids.keys()))
            p = ids[label]
            with st.form("edit_player_form"):
                ename = st.text_input("名前", p["name"])
                egender = st.selectbox("性別", ["男性", "女性", "未設定"], index=["男性", "女性", "未設定"].index(p["gender"]))
                elevel = st.selectbox("レベル", ["初級", "中級", "上級"], index=["初級", "中級", "上級"].index(p["level"]))
                erating = st.slider("実力評価", 1, 5, int(p["rating"]))
                eactive = st.checkbox("有効な参加者として登録", value=bool(p["active"]))
                if st.form_submit_button("変更を保存"):
                    update_player(p["id"], ename.strip(), egender, elevel, erating, eactive)
                    st.success("更新しました。")
                    st.rerun()
            if st.button("この参加者を削除", key=f'del{p["id"]}'):
                delete_player(p["id"])
                st.rerun()
    else:
        st.info("参加者を登録してください。")

with tabs[2]:
    st.subheader("本日の参加者選択")
    sessions = get_sessions()
    if not sessions:
        st.info("「本日の組み合わせ」タブでセッションを作成してください。")
    else:
        sid_options = {f'{s["session_date"]}（ID:{s["id"]}）': s["id"] for s in sessions}
        slabel = st.selectbox("開催日", list(sid_options.keys()), key="roster_session")
        sid2 = sid_options[slabel]
        players = get_players(active_only=True)
        current = [p["id"] for p in get_session_players(sid2)]
        selected = st.multiselect("参加する人を選択", options=[p["id"] for p in players],
                                  default=list(current), format_func=lambda x: next((p["name"] for p in players if p["id"] == x), str(x)))
        st.caption(f"選択人数：{len(selected)}人")
        current_version = get_current_roster_version(sid2)
        if current_version:
            st.caption(f"現在の参加者構成ID：{current_version['id']}")
        st.info("途中で帰宅した人のチェックを外して保存すると、残った参加者の番号は最初の番号のまま維持されます。新しく追加した参加者には、これまでに使った番号の次の番号を割り当てます。")
        order_key = f"selection_order_priority_{sid2}"
        st.checkbox(
            "選択した順番を第1ラウンドの出場優先順位にする",
            key=order_key,
            help="有効にすると、選択順の早い人から第1ラウンドに出場します。人数がコート定員を超える場合、選択順の遅い人が控えになります。第2ラウンド以降には適用されません。"
        )
        if st.button("参加者を保存", type="primary"):
            set_session_players(sid2, selected)
            st.success("参加者構成を保存しました。既存参加者の選択番号は維持されています。")
            st.rerun()

with tabs[3]:
    st.subheader("試合履歴・成績")
    sessions = get_sessions()
    if sessions:
        smap = {f'{s["session_date"]}（ID:{s["id"]}）': s["id"] for s in sessions}
        sl = st.selectbox("集計する開催日", list(smap.keys()), key="stats_session")
        stats = get_player_stats(smap[sl])
        if stats:
            st.dataframe(pd.DataFrame(stats).rename(columns={
                "name":"参加者", "played":"出場数", "rested":"休憩数", "wins":"勝利", "losses":"敗北"
            }), use_container_width=True, hide_index=True)
        else:
            st.info("まだ試合データがありません。")
    else:
        st.info("セッションがありません。")
