"""Start/sit recommendations for the current week's matchup."""
from collections import Counter
from dataclasses import dataclass

from espn_api.football import League

from . import player_util as pu

# A change must beat standing pat by more than this many points to be suggested.
STAY_BONUS = 0.5


@dataclass
class SwapRecommendation:
    bench_player: str
    starter_player: str | None  # None when the slot is empty
    slot: str
    reason: str
    projected_gain: float


def _lineup_from_boxes(boxes, team_id: int):
    # league.box_scores() replaces home_team/away_team with Team objects once
    # resolved, so compare by id rather than the raw attribute.
    for box in boxes:
        if pu.team_id_of(box.home_team) == team_id:
            return box.home_lineup
        if pu.team_id_of(box.away_team) == team_id:
            return box.away_lineup
    return None


def find_my_lineup(league: League, team_id: int, week: int):
    return _lineup_from_boxes(league.box_scores(week), team_id)


def _required_starting_slots(boxes) -> Counter:
    # The league's lineup shape, inferred from the fullest lineup per slot
    # across every matchup this week rather than parsing league settings.
    required: Counter = Counter()
    for box in boxes:
        for lineup in (box.home_lineup, box.away_lineup):
            required |= Counter(
                pu.slot(p) for p in lineup if pu.slot(p) and not pu.is_bench(p)
            )
    return required


def _best_assignment(slot_names: list[str], players: list) -> dict[str, str]:
    """Highest-scoring way to fill the starting slots: {player name: slot}.

    Considers every player for every eligible slot at once, so a starter can
    move between slots (e.g. a WR into FLEX) when that frees a better player
    for the slot he leaves. Standing pat in a slot earns STAY_BONUS, which
    stops near-ties from producing churn.
    """
    # best[mask] = (score, ((player_index, slot_index), ...)) for the slots in mask.
    best = {0: (0.0, ())}
    for i, p in enumerate(players):
        eligible = pu.eligible_slots(p)
        current = None if pu.is_bench(p) else pu.slot(p)
        updated = dict(best)
        for mask, (score, picks) in best.items():
            for j, slot_name in enumerate(slot_names):
                if mask & (1 << j) or slot_name not in eligible:
                    continue
                value = pu.projected_points(p) + (STAY_BONUS if slot_name == current else 0.0)
                new_mask = mask | (1 << j)
                if new_mask not in updated or score + value > updated[new_mask][0]:
                    updated[new_mask] = (score + value, picks + ((i, j),))
        best = updated

    _, picks = max(best.values(), key=lambda entry: entry[0])
    return {players[i].name: slot_names[j] for i, j in picks}


def recommend_lineup(league: League, team_id: int, week: int) -> list[SwapRecommendation]:
    boxes = league.box_scores(week)
    lineup = _lineup_from_boxes(boxes, team_id)
    if lineup is None:
        return []

    starters = [p for p in lineup if not pu.is_bench(p)]
    current_slot = {p.name: pu.slot(p) for p in starters}

    slot_names = list(_required_starting_slots(boxes).elements())
    # Never start someone who is out, however they project.
    available = [p for p in lineup if not pu.is_inactive(p)]
    assigned = _best_assignment(slot_names, available)
    by_name = {p.name: p for p in lineup}

    recommendations: list[SwapRecommendation] = []
    for slot_name in set(slot_names):
        entering = [
            by_name[name] for name, slot in assigned.items()
            if slot == slot_name and current_slot.get(name) != slot_name
        ]
        leaving = [
            p for p in starters
            if pu.slot(p) == slot_name and assigned.get(p.name) != slot_name
        ]
        entering.sort(key=pu.projected_points, reverse=True)
        leaving.sort(key=pu.projected_points)

        for k, player in enumerate(entering):
            replaced = leaving[k] if k < len(leaving) else None
            gain = pu.projected_points(player) - (pu.projected_points(replaced) if replaced else 0.0)
            if replaced is None:
                reason = f"an empty slot scores 0; projected {pu.projected_points(player):.1f} pts"
            elif pu.is_inactive(replaced):
                reason = f"{replaced.name} is {pu.injury_status(replaced)}"
            else:
                reason = (
                    f"projected {pu.projected_points(player):.1f} "
                    f"vs {pu.projected_points(replaced):.1f} pts"
                )
            if player.name in current_slot:
                reason += f" (moves from {current_slot[player.name]})"
            recommendations.append(SwapRecommendation(
                bench_player=player.name,
                starter_player=replaced.name if replaced else None,
                slot=slot_name,
                reason=reason,
                projected_gain=gain,
            ))

    recommendations.sort(key=lambda r: r.projected_gain, reverse=True)
    return recommendations
