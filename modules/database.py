"""Google Sheetsをデータ保存先として使うデータアクセス層。

既存SQLite版 database.py と同じ公開関数を提供し、app.py/optimizer.pyの
呼び出しをできるだけ変更せずに移行できるようにしています。
"""
from __future__ import annotations

import json
import os
import threading
from functools import lru_cache
from typing import Any

import gspread
from google.oauth2.service_account import Credentials

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
SHEET_ID_ENV = "GOOGLE_SHEET_ID"
SERVICE_ACCOUNT_ENV = "GOOGLE_SERVICE_ACCOUNT_JSON"

SHEET_HEADERS = {
    "Players": ["id", "name", "gender", "level", "rating", "active"],
    "Sessions": ["id", "session_date", "court_count"],
    "SessionPlayers": ["session_id", "player_id"],
    "Matches": [
        "id", "session_id", "round_number", "court_number",
        "team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2",
        "team_a", "team_b", "score_a", "score_b", "resting",
    ],
}

_lock = threading.RLock()


def _as_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_optional_int(value: Any) -> int | None:
    return _as_int(value, None)


@lru_cache(maxsize=1)
def _spreadsheet():
    sheet_id = os.getenv(SHEET_ID_ENV, "").strip()
    credentials_json = os.getenv(SERVICE_ACCOUNT_ENV, "").strip()
    if not sheet_id:
        raise RuntimeError(f"環境変数 {SHEET_ID_ENV} が設定されていません。")
    if not credentials_json:
        raise RuntimeError(
            f"環境変数 {SERVICE_ACCOUNT_ENV} が設定されていません。"
        )
    try:
        service_account_info = json.loads(credentials_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"{SERVICE_ACCOUNT_ENV} の内容が正しいJSONではありません。"
        ) from exc

    credentials = Credentials.from_service_account_info(
        service_account_info, scopes=SCOPES
    )
    client = gspread.authorize(credentials)
    return client.open_by_key(sheet_id)


def _worksheet(name: str):
    spreadsheet = _spreadsheet()
    try:
        ws = spreadsheet.worksheet(name)
    except gspread.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(
            title=name,
            rows=max(100, 2),
            cols=len(SHEET_HEADERS[name]),
        )
        ws.append_row(SHEET_HEADERS[name], value_input_option="RAW")
        return ws

    values = ws.row_values(1)
    expected = SHEET_HEADERS[name]
    if not values:
        ws.update(range_name="A1", values=[expected], value_input_option="RAW")
    elif values[:len(expected)] != expected:
        raise RuntimeError(
            f"スプレッドシートの「{name}」シートの1行目が想定した列名と異なります。"
            f"必要な列：{', '.join(expected)}"
        )
    return ws


def _records(name: str) -> list[dict[str, Any]]:
    ws = _worksheet(name)
    values = ws.get_all_values()
    if not values:
        return []
    headers = values[0]
    result = []
    for raw in values[1:]:
        if not raw or not any(str(v).strip() for v in raw):
            continue
        row = {h: (raw[i] if i < len(raw) else "") for i, h in enumerate(headers)}
        result.append(row)
    return result


def _write_records(name: str, records: list[dict[str, Any]]) -> None:
    """シートのデータ部分を置き換える（ヘッダー行は維持）。"""
    ws = _worksheet(name)
    headers = SHEET_HEADERS[name]
    values = [[record.get(h, "") for h in headers] for record in records]
    # データ件数が増えた場合はワークシートの行数を拡張する。
    required_rows = len(values) + 1
    if required_rows > ws.row_count:
        ws.add_rows(required_rows - ws.row_count)
    # 既存データをクリアしてから一括書き込み。小規模な個人用アプリ向け。
    ws.batch_clear([f"A2:{_column_letter(len(headers))}"])
    if values:
        ws.update(
            range_name=f"A2:{_column_letter(len(headers))}{len(values) + 1}",
            values=values,
            value_input_option="RAW",
        )


def _column_letter(n: int) -> str:
    result = ""
    while n:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def _next_id(name: str) -> int:
    records = _records(name)
    return max((_as_int(r.get("id"), 0) or 0 for r in records), default=0) + 1


def init_db() -> None:
    """必要な4シートを初期化。既存データは削除しない。"""
    with _lock:
        for name in SHEET_HEADERS:
            _worksheet(name)


def rows(query, params=()):  # SQLite版との互換用（アプリからは通常呼ばれない）
    raise NotImplementedError("Google Sheets版ではSQLクエリを使用しません。")


def add_player(name, gender, level, rating):
    with _lock:
        records = _records("Players")
        if any(r.get("name", "").strip().casefold() == name.strip().casefold() for r in records):
            raise ValueError("同じ名前の参加者が既に登録されています。")
        records.append({
            "id": _next_id("Players"), "name": name, "gender": gender,
            "level": level, "rating": int(rating), "active": 1,
        })
        _write_records("Players", records)


def get_players(active_only=True):
    with _lock:
        players = []
        for row in _records("Players"):
            item = {
                "id": _as_int(row.get("id")), "name": row.get("name", ""),
                "gender": row.get("gender", "未設定"),
                "level": row.get("level", "中級"),
                "rating": _as_int(row.get("rating"), 3),
                "active": _as_int(row.get("active"), 1),
            }
            if not active_only or item["active"] == 1:
                players.append(item)
        return sorted(players, key=lambda p: p["name"])


def update_player(pid, name, gender, level, rating, active):
    with _lock:
        records = _records("Players")
        for row in records:
            if _as_int(row.get("id")) == int(pid):
                row.update({
                    "name": name, "gender": gender, "level": level,
                    "rating": int(rating), "active": int(bool(active)),
                })
                break
        else:
            raise ValueError("更新対象の参加者が見つかりません。")
        _write_records("Players", records)


def delete_player(pid):
    """履歴参照が残る参加者は削除せず、エラーにする（SQLite版のFK制約相当）。"""
    pid = int(pid)
    with _lock:
        sessions = _records("SessionPlayers")
        matches = _records("Matches")
        referenced = any(_as_int(r.get("player_id")) == pid for r in sessions)
        match_fields = ["team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2"]
        referenced = referenced or any(
            any(_as_int(r.get(field)) == pid for field in match_fields)
            for r in matches
        )
        if referenced:
            raise ValueError("この参加者はセッションまたは試合履歴で使用中です。先に関連データを整理してください。")
        records = [r for r in _records("Players") if _as_int(r.get("id")) != pid]
        _write_records("Players", records)


def create_session(date, courts=2):
    with _lock:
        records = _records("Sessions")
        sid = _next_id("Sessions")
        records.append({"id": sid, "session_date": str(date), "court_count": int(courts)})
        _write_records("Sessions", records)
        return sid


def get_sessions():
    with _lock:
        result = []
        for row in _records("Sessions"):
            result.append({
                "id": _as_int(row.get("id")),
                "session_date": row.get("session_date", ""),
                "court_count": _as_int(row.get("court_count"), 2),
            })
        return sorted(result, key=lambda s: (s["session_date"], s["id"]), reverse=True)


def delete_sessions(session_ids):
    """指定セッションと、その参加者設定・試合履歴だけを削除する。"""
    ids = sorted({int(sid) for sid in (session_ids or [])})
    if not ids:
        return 0
    with _lock:
        sessions = _records("Sessions")
        existing = { _as_int(r.get("id")) for r in sessions }
        targets = set(ids) & existing
        if not targets:
            return 0
        _write_records("Sessions", [r for r in sessions if _as_int(r.get("id")) not in targets])
        _write_records("SessionPlayers", [r for r in _records("SessionPlayers") if _as_int(r.get("session_id")) not in targets])
        _write_records("Matches", [r for r in _records("Matches") if _as_int(r.get("session_id")) not in targets])
        return len(targets)


def get_session_players(sid):
    with _lock:
        player_ids = {
            _as_int(r.get("player_id")) for r in _records("SessionPlayers")
            if _as_int(r.get("session_id")) == int(sid)
        }
        return [p for p in get_players(active_only=False) if p["id"] in player_ids]


def set_session_players(sid, player_ids):
    sid = int(sid)
    selected_ids = list(dict.fromkeys(int(pid) for pid in player_ids))
    with _lock:
        sessions = {_as_int(r.get("id")) for r in _records("Sessions")}
        if sid not in sessions:
            raise ValueError("対象のセッションが見つかりません。")
        valid_players = {_as_int(r.get("id")) for r in _records("Players")}
        missing = set(selected_ids) - valid_players
        if missing:
            raise ValueError("登録されていない参加者が選択されています。")
        records = [r for r in _records("SessionPlayers") if _as_int(r.get("session_id")) != sid]
        records.extend({"session_id": sid, "player_id": pid} for pid in selected_ids)
        _write_records("SessionPlayers", records)


def get_matches(sid):
    with _lock:
        result = []
        for row in _records("Matches"):
            if _as_int(row.get("session_id")) != int(sid):
                continue
            result.append({
                "id": _as_int(row.get("id")), "session_id": _as_int(row.get("session_id")),
                "round_number": _as_int(row.get("round_number"), 0),
                "court_number": _as_int(row.get("court_number"), 0),
                "team_a_p1": _as_int(row.get("team_a_p1")),
                "team_a_p2": _as_int(row.get("team_a_p2")),
                "team_b_p1": _as_int(row.get("team_b_p1")),
                "team_b_p2": _as_int(row.get("team_b_p2")),
                "team_a": row.get("team_a", ""), "team_b": row.get("team_b", ""),
                "score_a": _as_optional_int(row.get("score_a")),
                "score_b": _as_optional_int(row.get("score_b")),
                "resting": row.get("resting", ""),
            })
        return sorted(result, key=lambda m: (m["round_number"], m["court_number"]))


def save_round(sid, round_no, matches, resting):
    rest_names = ",".join(p["name"] for p in resting)
    with _lock:
        records = _records("Matches")
        next_id = _next_id("Matches")
        for court_no, match in enumerate(matches, 1):
            a, b = match["team_a"], match["team_b"]
            records.append({
                "id": next_id, "session_id": int(sid),
                "round_number": int(round_no), "court_number": court_no,
                "team_a_p1": a[0]["id"], "team_a_p2": a[1]["id"],
                "team_b_p1": b[0]["id"], "team_b_p2": b[1]["id"],
                "team_a": f'{a[0]["name"]}・{a[1]["name"]}',
                "team_b": f'{b[0]["name"]}・{b[1]["name"]}',
                "score_a": "", "score_b": "", "resting": rest_names,
            })
            next_id += 1
        _write_records("Matches", records)


def save_score(match_id, score_a, score_b):
    with _lock:
        records = _records("Matches")
        for row in records:
            if _as_int(row.get("id")) == int(match_id):
                row["score_a"] = int(score_a)
                row["score_b"] = int(score_b)
                break
        else:
            raise ValueError("スコアを保存する試合が見つかりません。")
        _write_records("Matches", records)


def get_pair_history(sid):
    with _lock:
        fields = ["team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2"]
        return [
            {field: _as_int(row.get(field)) for field in fields}
            for row in _records("Matches")
            if _as_int(row.get("session_id")) == int(sid)
        ]


def get_player_stats(sid):
    players = get_session_players(sid)
    matches = get_matches(sid)
    result = []
    for player in players:
        played = wins = losses = 0
        rested_rounds = set()
        pid = player["id"]
        for match in matches:
            ids = {
                match["team_a_p1"], match["team_a_p2"],
                match["team_b_p1"], match["team_b_p2"],
            }
            if pid in ids:
                played += 1
                if match["score_a"] is not None and match["score_b"] is not None:
                    team_a = pid in (match["team_a_p1"], match["team_a_p2"])
                    if (team_a and match["score_a"] > match["score_b"]) or (
                        not team_a and match["score_b"] > match["score_a"]
                    ):
                        wins += 1
                    elif match["score_a"] != match["score_b"]:
                        losses += 1
            if player["name"] in (match["resting"] or "").split(","):
                rested_rounds.add(match["round_number"])
        result.append({
            "id": pid, "name": player["name"], "played": played,
            "rested": len(rested_rounds), "wins": wins, "losses": losses,
        })
    return result


def clear_session_matches(sid):
    with _lock:
        records = [r for r in _records("Matches") if _as_int(r.get("session_id")) != int(sid)]
        _write_records("Matches", records)


def clear_connection_cache():
    """Renderの環境変数変更後などに認証・接続キャッシュを破棄する。"""
    _spreadsheet.cache_clear()
