from itertools import combinations
from collections import Counter
import random

LEVEL_VALUE = {"初級": 1, "中級": 3, "上級": 5}


def _pair_key(a, b):
    return tuple(sorted((a["id"], b["id"])))


def _history_counts(history, gender_map=None):
    """過去のペア回数・対戦相手回数・女性同士ペア回数を集計する。"""
    partners = Counter()
    opponents = Counter()
    female_partners = Counter()
    gender_map = gender_map or {}

    for h in history or []:
        a1, a2 = h["team_a_p1"], h["team_a_p2"]
        b1, b2 = h["team_b_p1"], h["team_b_p2"]

        pair_a = tuple(sorted((a1, a2)))
        pair_b = tuple(sorted((b1, b2)))
        partners[pair_a] += 1
        partners[pair_b] += 1

        # 現在の参加者一覧に性別が存在する選手について女性同士の履歴を集計
        if gender_map.get(a1) == "女性" and gender_map.get(a2) == "女性":
            female_partners[pair_a] += 1
        if gender_map.get(b1) == "女性" and gender_map.get(b2) == "女性":
            female_partners[pair_b] += 1

        for x in (a1, a2):
            for y in (b1, b2):
                opponents[tuple(sorted((x, y)))] += 1

    return partners, opponents, female_partners


def _team_strength(team):
    return sum(
        int(p.get("rating") or LEVEL_VALUE.get(p.get("level"), 3))
        for p in team
    )


def _repeat_penalty(count, first_weight, extra_weight):
    if count <= 0:
        return 0
    return first_weight + (count - 1) * extra_weight


def _partition_score(group, partner_counts, opponent_counts,
                     female_partner_counts=None, balance_strength=True):
    """4人を2組に分ける3通りを評価し、最良の組み合わせを返す。"""
    female_partner_counts = female_partner_counts or Counter()
    a, b, c, d = group
    splits = [
        ((a, b), (c, d)),
        ((a, c), (b, d)),
        ((a, d), (b, c)),
    ]

    best = None
    for team_a, team_b in splits:
        score = 0
        for team in (team_a, team_b):
            key = _pair_key(*team)
            score += _repeat_penalty(partner_counts[key], 1200, 1800)

            genders = [p.get("gender") for p in team]
            if set(genders) == {"男性", "女性"}:
                score -= 100
            elif genders == ["女性", "女性"] or set(genders) == {"女性"}:
                # 女性同士は強く回避。過去に組んだペアはさらに強く回避
                score += 5000 + female_partner_counts[key] * 6000
            elif set(genders) == {"男性"}:
                score += 50

        for player_a in team_a:
            for player_b in team_b:
                key = tuple(sorted((player_a["id"], player_b["id"])))
                score += _repeat_penalty(opponent_counts[key], 120, 240)

        if balance_strength:
            score += abs(_team_strength(team_a) - _team_strength(team_b)) * 12

        candidate = (score + random.random() * 0.001, team_a, team_b)
        if best is None or candidate[0] < best[0]:
            best = candidate

    return best


def _select_players(players, stats, required):
    """出場回数が少なく、休憩回数が多い人を優先して選ぶ。"""
    stat_map = {s["id"]: s for s in (stats or []) if "id" in s}
    ranked = sorted(
        players,
        key=lambda p: (
            stat_map.get(p["id"], {}).get("played", 0),
            -stat_map.get(p["id"], {}).get("rested", 0),
            random.random(),
        ),
    )
    selected = ranked[:required]
    selected_ids = {p["id"] for p in selected}
    resting = [p for p in players if p["id"] not in selected_ids]
    return selected, resting


def generate_round(players, stats, history, court_count=2,
                   balance_strength=True, prioritize_selection_order=False):
    """
    過去の履歴を使ってペア・対戦相手の重複を抑えたラウンドを生成する。
    女性同士のペアは当日の履歴を通して強く回避する。
    """
    court_count = max(1, min(int(court_count), 4))
    required = court_count * 4

    if len(players) < required:
        raise ValueError(f"{required}人以上必要です。")
    if len({p["id"] for p in players}) != len(players):
        raise ValueError("参加者に重複があります。参加者一覧を確認してください。")

    if prioritize_selection_order:
        # playersの並び順（参加者選択時の順番）を第1ラウンドの優先順位として扱う。
        selected = players[:required]
        resting = players[required:]
    else:
        selected, resting = _select_players(players, stats, required)

    gender_map = {p["id"]: p.get("gender") for p in players}
    partner_counts, opponent_counts, female_partner_counts = _history_counts(
        history, gender_map
    )

    best = None
    if court_count == 1:
        results = [
            _partition_score(
                tuple(selected), partner_counts, opponent_counts,
                female_partner_counts, balance_strength
            )
        ]
        best = (sum(x[0] for x in results), results)

    elif court_count == 2:
        # 8人を4人ずつ2コートに分ける全35通りを評価
        indices = range(required)
        for first_idx in combinations(indices, 4):
            first_set = set(first_idx)
            if 0 not in first_set:
                continue
            second_idx = [i for i in indices if i not in first_set]
            court_groups = [
                tuple(selected[i] for i in first_idx),
                tuple(selected[i] for i in second_idx),
            ]
            results = [
                _partition_score(
                    g, partner_counts, opponent_counts,
                    female_partner_counts, balance_strength
                )
                for g in court_groups
            ]
            score = sum(x[0] for x in results)
            if balance_strength:
                strength_a = sum(
                    int(p.get("rating") or LEVEL_VALUE.get(p.get("level"), 3))
                    for p in court_groups[0]
                )
                strength_b = sum(
                    int(p.get("rating") or LEVEL_VALUE.get(p.get("level"), 3))
                    for p in court_groups[1]
                )
                score += abs(strength_a - strength_b) * 2
            candidate = (score, results)
            if best is None or candidate[0] < best[0]:
                best = candidate

    else:
        for _ in range(250):
            shuffled = selected[:]
            random.shuffle(shuffled)
            court_groups = [
                tuple(shuffled[i:i + 4])
                for i in range(0, required, 4)
            ]
            results = [
                _partition_score(
                    g, partner_counts, opponent_counts,
                    female_partner_counts, balance_strength
                )
                for g in court_groups
            ]
            score = sum(x[0] for x in results)
            candidate = (score, results)
            if best is None or candidate[0] < best[0]:
                best = candidate

    if best is None:
        raise ValueError("組み合わせを作成できませんでした。")

    matches = [
        {"team_a": list(result[1]), "team_b": list(result[2])}
        for result in best[1]
    ]
    return {"matches": matches, "resting": resting}
