"""
Generate a sample raw engine play-by-play payload.

Builds a minimal-but-valid game payload (all attributes default to 50),
runs a single 9-inning game, and writes the raw `play_by_play` array
(the list of ActionPrint() dicts) to pbp_sample.json.

Usage:
    python gen_pbp_sample.py
"""
import os
import sys
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import Game

FIRST = ["Alex", "Sam", "Jordan", "Casey", "Riley", "Drew", "Cory", "Pat",
         "Lee", "Max", "Nico", "Ray"]
LAST = ["Stone", "Vance", "Park", "Reed", "Cole", "Hale", "Burns", "Frey",
        "Diaz", "Knox", "Webb", "Lowe"]


def make_player(pid, first, last, bat="R", throw="R", is_pitcher=False):
    """Build a single endpoint-format player dict (stats default to 50)."""
    p = {
        "id": pid,
        "firstname": first,
        "lastname": last,
        "bat_hand": bat,
        "pitch_hand": throw,
        "ptype": "Pitcher" if is_pitcher else "Position",
    }
    # Give pitchers 5 named pitches so selection has variety.
    if is_pitcher:
        for i, name in enumerate(["Fastball", "Slider", "Curveball", "Changeup", "Sinker"], 1):
            p[f"pitch{i}_name"] = name
            p[f"pitch{i}_ovr"] = 55
    return p


def make_team(team_abbrev, base_id):
    """Build one team_side dict: 9 batters (incl. DH) + SP + 2 relievers."""
    players = []
    lineup = []           # 9 batting-order player ids
    defense = {}          # position -> player id

    positions = ["c", "fb", "sb", "tb", "ss", "lf", "cf", "rf"]
    for idx, pos in enumerate(positions):
        pid = base_id + idx
        players.append(make_player(pid, FIRST[idx], LAST[idx]))
        lineup.append(pid)
        defense[pos] = pid

    # Designated hitter (9th batter)
    dh_id = base_id + 8
    players.append(make_player(dh_id, FIRST[8], LAST[8]))
    lineup.append(dh_id)
    defense["dh"] = dh_id

    # Starting pitcher (does not bat under DH)
    sp_id = base_id + 9
    players.append(make_player(sp_id, FIRST[9], LAST[9], is_pitcher=True))
    defense["startingpitcher"] = sp_id

    # Two relievers for potential pitching changes
    rp_ids = [base_id + 10, base_id + 11]
    for j, rp in enumerate(rp_ids):
        players.append(make_player(rp, FIRST[10 + j], LAST[10 + j], is_pitcher=True))

    return {
        "team_abbrev": team_abbrev,
        "team_full_name": team_abbrev,
        "team_id": base_id,
        "players": players,
        "lineup": lineup,
        "defense": defense,
        "available_pitcher_ids": [sp_id] + rp_ids,
        "starting_pitcher_id": sp_id,
        "bench": [],
    }


def main():
    game_data = {
        "game_id": 1,
        "league_level_id": 9,
        "random_seed": "20260622",
        "ballpark": {"power_mod": 1.0, "pitch_break_mod": 1.0},
        "away_side": make_team("AWY", 1000),
        "home_side": make_team("HOM", 2000),
    }

    rules = {"innings": 9, "outs_per_inning": 3, "balls_for_walk": 4,
             "strikes_for_k": 3, "dh": True}

    level_config = {
        "batting": {"inside_contact": 0.87, "inside_swing": 0.65, "modexp": 2,
                    "outside_contact": 0.66, "outside_swing": 0.3},
        "contact_odds": {"barrel": 7, "solid": 12, "flare": 36, "burner": 39,
                         "under": 2.4, "topped": 3.2, "weak": 0.4},
        "distance_weights": {}, "fielding_weights": {}, "game": {},
    }
    game_constants = {"defensive_alignment": {}, "fielding_difficulty": {},
                      "fielding_modifier": {}, "time_to_ground": {}, "field_zones": []}

    game = Game.Game.from_endpoint(
        payload=game_data, rules=rules, level_config=level_config,
        game_constants=game_constants, injury_types=[],
    )
    result = game.run_simulation(detail_level="full")

    pbp = result["play_by_play"]
    out_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pbp_sample.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(pbp, f, indent=2, default=str)

    r = result["result"]
    print(f"Final: {r['away_team']} {r['away_score']} @ {r['home_team']} {r['home_score']}")
    print(f"Total play-by-play records: {len(pbp)}")
    print(f"Raw PBP written to: {out_path}")


if __name__ == "__main__":
    main()
