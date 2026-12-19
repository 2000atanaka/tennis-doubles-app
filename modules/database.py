"""Google Sheets backend with batched reads, short-lived cache and retry.

Public functions are compatible with the Streamlit application. All four data
sheets are fetched with one Sheets values.batchGet request and cached in-process.
"""
from __future__ import annotations

import copy
import json
import os
import random
import threading
import time
from typing import Any, Callable, TypeVar

import gspread
from gspread.exceptions import APIError
from google.oauth2.service_account import Credentials

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
SHEET_ID_ENV = "GOOGLE_SHEET_ID"
SERVICE_ACCOUNT_ENV = "GOOGLE_SERVICE_ACCOUNT_JSON"
CACHE_TTL_SECONDS = max(1, int(os.getenv("SHEETS_CACHE_TTL_SECONDS", "5")))
RETRY_MAX_ATTEMPTS = max(1, int(os.getenv("SHEETS_RETRY_MAX_ATTEMPTS", "5")))
RETRY_BASE_SECONDS = max(0.5, float(os.getenv("SHEETS_RETRY_BASE_SECONDS", "1")))

SHEET_HEADERS = {
    "Players": ["id", "name", "gender", "level", "rating", "active"],
    "Sessions": ["id", "session_date", "court_count"],
    "SessionPlayers": ["session_id", "player_id"],
    "Matches": [
        "id", "session_id", "round_number", "court_number",
        "team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2",
        "team_a", "team_b", "score_a", "score_b", "resting",
    ],
    "RosterVersions": ["id", "session_id", "created_at", "player_ids", "selection_numbers"],
    "RoundVersions": ["session_id", "round_number", "roster_version_id"],
}

T = TypeVar("T")
_lock = threading.RLock()
_spreadsheet_obj = None
_worksheet_cache: dict[str, Any] = {}
_initialized = False
_records_cache: dict[str, list[dict[str, Any]]] | None = None
_records_cache_at = 0.0


def _retryable_status(exc: Exception) -> tuple[bool, int | None, float | None]:
    if not isinstance(exc, APIError):
        return False, None, None
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if status not in (429, 500, 502, 503, 504):
        return False, status, None
    retry_after = None
    headers = getattr(response, "headers", {}) or {}
    try:
        retry_after = float(headers.get("Retry-After")) if headers.get("Retry-After") else None
    except (TypeError, ValueError):
        retry_after = None
    return True, status, retry_after


def _api_call(fn: Callable[[], T], operation: str) -> T:
    """Retry transient Google API failures using exponential backoff."""
    for attempt in range(RETRY_MAX_ATTEMPTS):
        try:
            return fn()
        except Exception as exc:
            retryable, status, retry_after = _retryable_status(exc)
            if not retryable or attempt >= RETRY_MAX_ATTEMPTS - 1:
                raise
            delay = retry_after if retry_after is not None else RETRY_BASE_SECONDS * (2 ** attempt)
            delay = min(max(delay, 0.5), 30.0) + random.uniform(0, 0.25)
            print(
                f"Google Sheets API {status} ({operation}); "
                f"{delay:.1f}秒待機して再試行します ({attempt + 1}/{RETRY_MAX_ATTEMPTS - 1})。"
            )
            time.sleep(delay)
    raise RuntimeError("Google Sheets APIの再試行に失敗しました。")


def _spreadsheet():
    global _spreadsheet_obj
    if _spreadsheet_obj is not None:
        return _spreadsheet_obj
    sheet_id = os.getenv(SHEET_ID_ENV, "").strip()
    credentials_json = os.getenv(SERVICE_ACCOUNT_ENV, "").strip()
    if not sheet_id:
        raise RuntimeError(f"環境変数 {SHEET_ID_ENV} が設定されていません。")
    if not credentials_json:
        raise RuntimeError(f"環境変数 {SERVICE_ACCOUNT_ENV} が設定されていません。")
    try:
        info = json.loads(credentials_json)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{SERVICE_ACCOUNT_ENV} の内容が正しいJSONではありません。") from exc
    credentials = Credentials.from_service_account_info(info, scopes=SCOPES)
    client = gspread.authorize(credentials)
    _spreadsheet_obj = _api_call(lambda: client.open_by_key(sheet_id), "スプレッドシートを開く")
    return _spreadsheet_obj


def _column_letter(n: int) -> str:
    result = ""
    while n:
        n, rem = divmod(n - 1, 26)
        result = chr(65 + rem) + result
    return result


def _ensure_initialized() -> None:
    """Cache worksheet handles and create missing tabs/headers only once per process."""
    global _initialized
    if _initialized:
        return
    with _lock:
        if _initialized:
            return
        spreadsheet = _spreadsheet()
        existing = _api_call(lambda: spreadsheet.worksheets(), "シート一覧の取得")
        by_title = {ws.title: ws for ws in existing}
        for name, headers in SHEET_HEADERS.items():
            ws = by_title.get(name)
            if ws is None:
                ws = _api_call(
                    lambda n=name, h=headers: spreadsheet.add_worksheet(
                        title=n, rows=max(100, 2), cols=len(h)
                    ),
                    f"{name}シートの作成",
                )
                _api_call(
                    lambda w=ws, h=headers: w.update(
                        range_name="A1", values=[h], value_input_option="RAW"
                    ),
                    f"{name}ヘッダーの作成",
                )
            _worksheet_cache[name] = ws
        # One batched read checks all four headers. Missing headers are repaired.
        ranges = [f"'{name}'!A1:{_column_letter(len(headers))}1" for name, headers in SHEET_HEADERS.items()]
        response = _api_call(
            lambda: spreadsheet.values_batch_get(ranges), "4シートのヘッダー一括取得"
        )
        value_ranges = response.get("valueRanges", [])
        for index, (name, headers) in enumerate(SHEET_HEADERS.items()):
            values = value_ranges[index].get("values", []) if index < len(value_ranges) else []
            current = values[0] if values else []
            if not current:
                _api_call(
                    lambda n=name, h=headers: _worksheet_cache[n].update(
                        range_name="A1", values=[h], value_input_option="RAW"
                    ),
                    f"{name}ヘッダーの設定",
                )
            elif current[:len(headers)] != headers:
                raise RuntimeError(
                    f"スプレッドシートの「{name}」シートの1行目が想定した列名と異なります。"
                    f"必要な列：{', '.join(headers)}"
                )
        _initialized = True


def _load_all_records(force: bool = False) -> dict[str, list[dict[str, Any]]]:
    global _records_cache, _records_cache_at
    _ensure_initialized()
    now = time.monotonic()
    if not force and _records_cache is not None and now - _records_cache_at < CACHE_TTL_SECONDS:
        return copy.deepcopy(_records_cache)
    with _lock:
        now = time.monotonic()
        if not force and _records_cache is not None and now - _records_cache_at < CACHE_TTL_SECONDS:
            return copy.deepcopy(_records_cache)
        spreadsheet = _spreadsheet()
        ranges = [
            f"'{name}'!A2:{_column_letter(len(headers))}"
            for name, headers in SHEET_HEADERS.items()
        ]
        response = _api_call(
            lambda: spreadsheet.values_batch_get(ranges), "4シートのデータ一括取得"
        )
        value_ranges = response.get("valueRanges", [])
        loaded: dict[str, list[dict[str, Any]]] = {}
        for index, (name, headers) in enumerate(SHEET_HEADERS.items()):
            values = value_ranges[index].get("values", []) if index < len(value_ranges) else []
            rows: list[dict[str, Any]] = []
            for raw in values:
                if not raw or not any(str(v).strip() for v in raw):
                    continue
                rows.append({h: (raw[i] if i < len(raw) else "") for i, h in enumerate(headers)})
            loaded[name] = rows
        _records_cache = loaded
        _records_cache_at = time.monotonic()
        return copy.deepcopy(loaded)


def _invalidate_records_cache() -> None:
    global _records_cache, _records_cache_at
    _records_cache = None
    _records_cache_at = 0.0


def _records(name: str) -> list[dict[str, Any]]:
    return _load_all_records()[name]


def _write_records(name: str, records: list[dict[str, Any]]) -> None:
    """Replace a sheet's data rows; header is preserved."""
    _ensure_initialized()
    ws = _worksheet_cache[name]
    headers = SHEET_HEADERS[name]
    end_col = _column_letter(len(headers))
    values = [[record.get(h, "") for h in headers] for record in records]
    # Clear stale rows then write all rows in one update request.
    _api_call(lambda: ws.batch_clear([f"A2:{end_col}"]), f"{name}データのクリア")
    if values:
        required_rows = len(values) + 1
        if required_rows > ws.row_count:
            _api_call(lambda: ws.add_rows(required_rows - ws.row_count), f"{name}行数の拡張")
        _api_call(
            lambda: ws.update(
                range_name=f"A2:{end_col}{len(values) + 1}",
                values=values,
                value_input_option="RAW",
            ),
            f"{name}データの書き込み",
        )
    _invalidate_records_cache()


def _as_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_optional_int(value: Any) -> int | None:
    return _as_int(value, None)


def _next_id_from(records: list[dict[str, Any]]) -> int:
    return max((_as_int(row.get("id"), 0) or 0 for row in records), default=0) + 1


def init_db() -> None:
    """Initialize the four sheets once; existing data is never deleted."""
    _ensure_initialized()


def rows(query, params=()):
    raise NotImplementedError("Google Sheets版ではSQLクエリを使用しません。")


def add_player(name, gender, level, rating):
    with _lock:
        records = _records("Players")
        if any(r.get("name", "").strip().casefold() == name.strip().casefold() for r in records):
            raise ValueError("同じ名前の参加者が既に登録されています。")
        records.append({
            "id": _next_id_from(records), "name": name, "gender": gender,
            "level": level, "rating": int(rating), "active": 1,
        })
        _write_records("Players", records)


def get_players(active_only=True):
    players = []
    for row in _records("Players"):
        item = {
            "id": _as_int(row.get("id")), "name": row.get("name", ""),
            "gender": row.get("gender", "未設定"), "level": row.get("level", "中級"),
            "rating": _as_int(row.get("rating"), 3), "active": _as_int(row.get("active"), 1),
        }
        if not active_only or item["active"] == 1:
            players.append(item)
    return sorted(players, key=lambda p: p["name"])


def update_player(pid, name, gender, level, rating, active):
    with _lock:
        records = _records("Players")
        for row in records:
            if _as_int(row.get("id")) == int(pid):
                row.update({"name": name, "gender": gender, "level": level,
                            "rating": int(rating), "active": int(bool(active))})
                break
        else:
            raise ValueError("更新対象の参加者が見つかりません。")
        _write_records("Players", records)


def delete_player(pid):
    pid = int(pid)
    with _lock:
        all_data = _load_all_records()
        sessions = all_data["SessionPlayers"]
        matches = all_data["Matches"]
        referenced = any(_as_int(r.get("player_id")) == pid for r in sessions)
        for version_row in all_data.get("RosterVersions", []):
            try:
                if pid in [int(x) for x in json.loads(version_row.get("player_ids") or "[]")]:
                    referenced = True
                    break
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
        match_fields = ["team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2"]
        referenced = referenced or any(any(_as_int(r.get(f)) == pid for f in match_fields) for r in matches)
        if referenced:
            raise ValueError("この参加者はセッションまたは試合履歴で使用中です。先に関連データを整理してください。")
        _write_records("Players", [r for r in all_data["Players"] if _as_int(r.get("id")) != pid])


def create_session(date, courts=2):
    with _lock:
        records = _records("Sessions")
        sid = _next_id_from(records)
        records.append({"id": sid, "session_date": str(date), "court_count": int(courts)})
        _write_records("Sessions", records)
        return sid


def get_sessions():
    result = [{"id": _as_int(r.get("id")), "session_date": r.get("session_date", ""),
               "court_count": _as_int(r.get("court_count"), 2)} for r in _records("Sessions")]
    return sorted(result, key=lambda s: (s["session_date"], s["id"]), reverse=True)


def delete_sessions(session_ids):
    ids = sorted({int(sid) for sid in (session_ids or [])})
    if not ids:
        return 0
    with _lock:
        data = _load_all_records()
        existing = {_as_int(r.get("id")) for r in data["Sessions"]}
        targets = set(ids) & existing
        if not targets:
            return 0
        _write_records("Sessions", [r for r in data["Sessions"] if _as_int(r.get("id")) not in targets])
        _write_records("SessionPlayers", [r for r in data["SessionPlayers"] if _as_int(r.get("session_id")) not in targets])
        _write_records("Matches", [r for r in data["Matches"] if _as_int(r.get("session_id")) not in targets])
        _write_records("RosterVersions", [r for r in data["RosterVersions"] if _as_int(r.get("session_id")) not in targets])
        _write_records("RoundVersions", [r for r in data["RoundVersions"] if _as_int(r.get("session_id")) not in targets])
        return len(targets)


def _roster_version_rows(sid):
    return [r for r in _records("RosterVersions")
            if _as_int(r.get("session_id")) == int(sid)]


def _decode_roster_version(row):
    try:
        player_ids = [int(x) for x in json.loads(row.get("player_ids") or "[]")]
        raw_numbers = json.loads(row.get("selection_numbers") or "{}")
        selection_numbers = {int(k): int(v) for k, v in raw_numbers.items()}
    except (TypeError, ValueError, json.JSONDecodeError):
        player_ids, selection_numbers = [], {}
    return {"id": _as_int(row.get("id")), "session_id": _as_int(row.get("session_id")),
            "player_ids": player_ids, "selection_numbers": selection_numbers}


def get_current_roster_version(sid):
    versions = [_decode_roster_version(r) for r in _roster_version_rows(sid)]
    return max(versions, key=lambda v: v["id"] or 0) if versions else None


def get_roster_version_for_round(sid, round_no):
    links = [r for r in _records("RoundVersions")
             if _as_int(r.get("session_id")) == int(sid)
             and _as_int(r.get("round_number")) == int(round_no)]
    if not links:
        return None
    version_id = _as_int(links[-1].get("roster_version_id"))
    for row in _roster_version_rows(sid):
        if _as_int(row.get("id")) == version_id:
            return _decode_roster_version(row)
    return None


def get_session_players(sid):
    data = _load_all_records()
    current_version = get_current_roster_version(sid)
    if current_version:
        ordered_ids = sorted(current_version["player_ids"],
                             key=lambda pid: current_version["selection_numbers"].get(pid, 10**9))
    else:
        ordered_ids = []
        for row in data["SessionPlayers"]:
            if _as_int(row.get("session_id")) == int(sid):
                pid = _as_int(row.get("player_id"))
                if pid not in ordered_ids:
                    ordered_ids.append(pid)
    player_map = {}
    for row in data["Players"]:
        pid = _as_int(row.get("id"))
        player_map[pid] = {"id": pid, "name": row.get("name", ""),
                           "gender": row.get("gender", "未設定"), "level": row.get("level", "中級"),
                           "rating": _as_int(row.get("rating"), 3), "active": _as_int(row.get("active"), 1)}
    return [player_map[pid] for pid in ordered_ids if pid in player_map]


def set_session_players(sid, player_ids):
    """Save a roster revision; existing players retain their original selection numbers."""
    sid = int(sid)
    requested_ids = list(dict.fromkeys(int(pid) for pid in player_ids))
    with _lock:
        data = _load_all_records()
        if sid not in {_as_int(r.get("id")) for r in data["Sessions"]}:
            raise ValueError("対象のセッションが見つかりません。")
        valid_players = {_as_int(r.get("id")) for r in data["Players"]}
        if set(requested_ids) - valid_players:
            raise ValueError("登録されていない参加者が選択されています。")
        previous_ids = list(dict.fromkeys(
            _as_int(r.get("player_id")) for r in data["SessionPlayers"]
            if _as_int(r.get("session_id")) == sid
        ))
        previous_ids = [pid for pid in previous_ids if pid is not None]
        current_version = get_current_roster_version(sid)
        # 過去の構成履歴も確認し、一度付与した番号は退場後も再参加時も維持する。
        number_map = {}
        for version_row in _roster_version_rows(sid):
            historical = _decode_roster_version(version_row)
            for pid, number in historical["selection_numbers"].items():
                number_map.setdefault(pid, number)
        if number_map:
            next_number = max(number_map.values(), default=0) + 1
            for pid in requested_ids:
                if pid not in number_map:
                    number_map[pid] = next_number
                    next_number += 1
        else:
            number_map = {pid: index for index, pid in enumerate(requested_ids, start=1)}

        changed = set(requested_ids) != set(previous_ids) or not current_version
        if changed:
            version_records = _records("RosterVersions")
            version_id = _next_id_from(version_records)
            retained_numbers = {pid: number_map[pid] for pid in requested_ids}
            ordered_ids = sorted(requested_ids, key=lambda pid: retained_numbers[pid])
            version_records.append({
                "id": version_id, "session_id": sid,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "player_ids": json.dumps(ordered_ids, ensure_ascii=False),
                "selection_numbers": json.dumps({str(pid): retained_numbers[pid] for pid in ordered_ids}, ensure_ascii=False),
            })
            _write_records("RosterVersions", version_records)
        else:
            retained_numbers = {pid: number_map[pid] for pid in requested_ids}
            ordered_ids = sorted(requested_ids, key=lambda pid: retained_numbers[pid])
        session_records = [r for r in data["SessionPlayers"] if _as_int(r.get("session_id")) != sid]
        session_records.extend({"session_id": sid, "player_id": pid} for pid in ordered_ids)
        _write_records("SessionPlayers", session_records)


def get_roster_for_round(sid, round_no):
    version = get_roster_version_for_round(sid, round_no)
    if version is None:
        return None
    data = _load_all_records()
    player_map = {}
    for row in data["Players"]:
        pid = _as_int(row.get("id"))
        player_map[pid] = {"id": pid, "name": row.get("name", ""),
                           "gender": row.get("gender", "未設定"), "level": row.get("level", "中級"),
                           "rating": _as_int(row.get("rating"), 3), "active": _as_int(row.get("active"), 1)}
    roster = []
    for pid in version["player_ids"]:
        if pid in player_map:
            player = dict(player_map[pid])
            player["selection_number"] = version["selection_numbers"].get(pid)
            roster.append(player)
    return roster


def get_matches(sid):
    result = []
    for row in _records("Matches"):
        if _as_int(row.get("session_id")) != int(sid):
            continue
        result.append({
            "id": _as_int(row.get("id")), "session_id": _as_int(row.get("session_id")),
            "round_number": _as_int(row.get("round_number"), 0), "court_number": _as_int(row.get("court_number"), 0),
            "team_a_p1": _as_int(row.get("team_a_p1")), "team_a_p2": _as_int(row.get("team_a_p2")),
            "team_b_p1": _as_int(row.get("team_b_p1")), "team_b_p2": _as_int(row.get("team_b_p2")),
            "team_a": row.get("team_a", ""), "team_b": row.get("team_b", ""),
            "score_a": _as_optional_int(row.get("score_a")), "score_b": _as_optional_int(row.get("score_b")),
            "resting": row.get("resting", ""),
        })
    return sorted(result, key=lambda m: (m["round_number"], m["court_number"]))


def save_round(sid, round_no, matches, resting, roster_version_id=None):
    rest_names = ",".join(p["name"] for p in resting)
    with _lock:
        records = _records("Matches")
        next_id = _next_id_from(records)
        for court_no, match in enumerate(matches, 1):
            a, b = match["team_a"], match["team_b"]
            records.append({
                "id": next_id, "session_id": int(sid), "round_number": int(round_no), "court_number": court_no,
                "team_a_p1": a[0]["id"], "team_a_p2": a[1]["id"],
                "team_b_p1": b[0]["id"], "team_b_p2": b[1]["id"],
                "team_a": f'{a[0]["name"]}・{a[1]["name"]}', "team_b": f'{b[0]["name"]}・{b[1]["name"]}',
                "score_a": "", "score_b": "", "resting": rest_names,
            })
            next_id += 1
        _write_records("Matches", records)
        if roster_version_id is not None:
            links = _records("RoundVersions")
            links = [r for r in links if not (
                _as_int(r.get("session_id")) == int(sid)
                and _as_int(r.get("round_number")) == int(round_no)
            )]
            links.append({"session_id": int(sid), "round_number": int(round_no),
                          "roster_version_id": int(roster_version_id)})
            _write_records("RoundVersions", links)


def save_score(match_id, score_a, score_b):
    with _lock:
        records = _records("Matches")
        for row in records:
            if _as_int(row.get("id")) == int(match_id):
                row["score_a"], row["score_b"] = int(score_a), int(score_b)
                break
        else:
            raise ValueError("スコアを保存する試合が見つかりません。")
        _write_records("Matches", records)


def get_pair_history(sid):
    fields = ["team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2"]
    return [{field: _as_int(row.get(field)) for field in fields}
            for row in _records("Matches") if _as_int(row.get("session_id")) == int(sid)]


def get_player_stats(sid):
    matches = get_matches(sid)
    all_players = {p["id"]: p for p in get_players(active_only=False)}
    relevant_ids = {p["id"] for p in get_session_players(sid)}
    for match in matches:
        relevant_ids.update(match[key] for key in ("team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2"))
    players = [all_players[pid] for pid in relevant_ids if pid in all_players]
    result = []
    for player in players:
        played = wins = losses = 0
        rested_rounds = set()
        pid = player["id"]
        for match in matches:
            ids = {match["team_a_p1"], match["team_a_p2"], match["team_b_p1"], match["team_b_p2"]}
            if pid in ids:
                played += 1
                if match["score_a"] is not None and match["score_b"] is not None:
                    team_a = pid in (match["team_a_p1"], match["team_a_p2"])
                    if (team_a and match["score_a"] > match["score_b"]) or (not team_a and match["score_b"] > match["score_a"]):
                        wins += 1
                    elif match["score_a"] != match["score_b"]:
                        losses += 1
            if player["name"] in (match["resting"] or "").split(","):
                rested_rounds.add(match["round_number"])
        result.append({"id": pid, "name": player["name"], "played": played,
                       "rested": len(rested_rounds), "wins": wins, "losses": losses})
    return result


def clear_session_matches(sid):
    with _lock:
        records = [r for r in _records("Matches") if _as_int(r.get("session_id")) != int(sid)]
        _write_records("Matches", records)


def clear_connection_cache():
    """Reset in-process connection/worksheet/data caches (for tests or reconfiguration)."""
    global _spreadsheet_obj, _initialized, _records_cache, _records_cache_at
    with _lock:
        _spreadsheet_obj = None
        _worksheet_cache.clear()
        _initialized = False
        _records_cache = None
        _records_cache_at = 0.0
