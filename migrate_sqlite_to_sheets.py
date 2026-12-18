r"""旧Windows版のSQLiteデータをGoogle Sheetsへ一度だけ移行する補助スクリプト。

PowerShell例:
  $env:GOOGLE_SHEET_ID = "..."
  $env:GOOGLE_SERVICE_ACCOUNT_JSON = Get-Content .\service-account.json -Raw
  python .\migrate_sqlite_to_sheets.py .\data\tennis.db

移行先4シートにデータがある場合は安全のため中止します。
"""
import json
import os
import sqlite3
import sys
from pathlib import Path

import gspread
from google.oauth2.service_account import Credentials

HEADERS = {
    "Players": ["id", "name", "gender", "level", "rating", "active"],
    "Sessions": ["id", "session_date", "court_count"],
    "SessionPlayers": ["session_id", "player_id"],
    "Matches": [
        "id", "session_id", "round_number", "court_number",
        "team_a_p1", "team_a_p2", "team_b_p1", "team_b_p2",
        "team_a", "team_b", "score_a", "score_b", "resting",
    ],
}


def main():
    db_path = Path(sys.argv[1] if len(sys.argv) > 1 else "data/tennis.db").resolve()
    if not db_path.is_file():
        raise SystemExit(f"SQLiteファイルが見つかりません: {db_path}")
    sheet_id = os.getenv("GOOGLE_SHEET_ID", "").strip()
    service_json = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not sheet_id or not service_json:
        raise SystemExit("GOOGLE_SHEET_ID と GOOGLE_SERVICE_ACCOUNT_JSON を設定してください。")

    info = json.loads(service_json)
    creds = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets"]
    )
    spreadsheet = gspread.authorize(creds).open_by_key(sheet_id)

    with sqlite3.connect(db_path) as con:
        con.row_factory = sqlite3.Row
        data = {
            "Players": [dict(r) for r in con.execute("SELECT * FROM players ORDER BY id")],
            "Sessions": [dict(r) for r in con.execute("SELECT * FROM sessions ORDER BY id")],
            "SessionPlayers": [dict(r) for r in con.execute("SELECT * FROM session_players ORDER BY session_id, player_id")],
            "Matches": [dict(r) for r in con.execute("SELECT * FROM matches ORDER BY id")],
        }

    worksheets = {}
    for title, headers in HEADERS.items():
        try:
            ws = spreadsheet.worksheet(title)
        except gspread.WorksheetNotFound:
            ws = spreadsheet.add_worksheet(title=title, rows=100, cols=len(headers))
            ws.append_row(headers, value_input_option="RAW")
        current = ws.get_all_values()
        if len(current) > 1 and any(any(str(v).strip() for v in row) for row in current[1:]):
            raise SystemExit(
                f"移行先の「{title}」シートに既存データがあります。上書きせず中止しました。"
            )
        if not current:
            ws.update(range_name="A1", values=[headers], value_input_option="RAW")
        elif current[0][:len(headers)] != headers:
            raise SystemExit(f"「{title}」シートの列見出しが一致しません。")
        worksheets[title] = ws

    # データ部分を一括登録。SQLiteのNULLは空欄として保存。
    for title, headers in HEADERS.items():
        ws = worksheets[title]
        values = [[("" if row.get(col) is None else row.get(col)) for col in headers]
                  for row in data[title]]
        if values:
            end_col = _column_letter(len(headers))
            ws.update(range_name=f"A2:{end_col}{len(values) + 1}",
                      values=values, value_input_option="RAW")
        print(f"{title}: {len(values)}件")

    print("移行が完了しました。Googleスプレッドシートの内容を確認してください。")


def _column_letter(n):
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


if __name__ == "__main__":
    main()
