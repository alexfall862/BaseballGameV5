"""
Positional familiarity (player "familiarity_penalty") and three fixes:
injury multipliers surviving the per-action attribute rebuild, the
throw/catch order of Error_Throw_Catch, and the steal receiver.

Run from the engine folder:  python -m pytest tests -q

End-to-end checks use a real API payload when SIMBB_SAMPLE_PAYLOAD points to
one (e.g. simBaseball_API/engine_payload_sample.json); skipped otherwise.
"""
import copy
import json
import os
import random
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import Player as player_mod  # noqa: E402
from Team import Team  # noqa: E402
from Steals import Steals  # noqa: E402
from defense import Error_Throw_Catch, TimeCalculator, DefenseDecisionTree  # noqa: E402
from adapter.player_adapter import PlayerAdapter  # noqa: E402

BASELINES = SimpleNamespace(
    familiarity_points_field=25.0, familiarity_points_throwacc=20.0,
    familiarity_points_throwpower=10.0, familiarity_points_catcher=30.0,
    familiarity_decision_sigma=0.25, familiarity_transfer_delay=0.15,
    error_rate=0.05,
)


def make_player(pid, lineup="shortstop", ptype="Position", pen=None, **attrs):
    data = {"id": pid, "ptype": ptype, "firstname": "T", "lastname": str(pid)}
    for k in ("contact", "power", "eye", "discipline", "speed", "baserunning", "basereaction",
              "throwpower", "throwacc", "fieldcatch", "fieldreact", "fieldspot",
              "catchframe", "catchsequence", "pthrowpower", "pgencontrol", "pickoff", "psequencing"):
        data[f"{k}_base"] = attrs.get(k, 60.0)
    p = PlayerAdapter.adapt(data, defense={}, lineup=[pid], available_pitchers=[],
                            bench=[pid], starting_pitcher_id=None, team_name="TST")
    p.lineup = lineup
    p.familiarity_penalty = player_mod.clean_familiarity(pen or {})
    return p


def recalc(players, pitcher):
    team = SimpleNamespace(battinglist=players, currentpitcher=pitcher, baselines=BASELINES)
    Team.AttributeReCalc(team)


# ── familiarity on attributes ──────────────────────────────────────────

def test_clean_familiarity_clamps_and_ignores_junk():
    assert player_mod.clean_familiarity({"ss": 1.7, "c": -2, "lf": "x", "cf": "0.5"}) == {"ss": 1.0, "c": 0.0, "cf": 0.5}
    assert player_mod.clean_familiarity(None) == {}


def test_penalty_hits_only_the_slot_being_played_and_only_fielding():
    ss = make_player(1, "shortstop", pen={"ss": 1.0, "c": 1.0})
    dh = make_player(2, "designatedhitter", pen={"ss": 1.0, "dh": 1.0})
    pit = make_player(3, "starter", ptype="Pitcher", pen={"p": 0.5})
    recalc([ss, dh], pit)
    assert (ss.fieldreact, ss.fieldspot, ss.fieldcatch) == (35.0, 35.0, 35.0)
    assert ss.throwacc == 40.0 and ss.throwpower == 50.0
    assert ss.catchframe == 60.0 and ss.catchsequence == 60.0      # catcher-only attributes
    assert ss.speed == 60.0 and ss.contact == 60.0 and ss.baserunning == 60.0
    assert dh.fieldreact == 60.0 and dh.fielding_pen == 0.0         # DH: no penalty
    assert pit.fielding_pos == "p" and pit.fieldreact == 47.5
    assert pit.pthrowpower == 60.0 and pit.pgencontrol == 60.0 and pit.pitch1.pbrk == 50.0
    assert ss.fam_decision_sigma == pytest.approx(0.25) and ss.fam_transfer_delay == pytest.approx(0.15)


def test_catcher_slot_lowers_framing_and_calling():
    c = make_player(4, "catcher", pen={"c": 0.5})
    recalc([c], make_player(5, "starter", ptype="Pitcher"))
    assert c.catchframe == 45.0 and c.catchsequence == 45.0 and c.fieldreact == 47.5


def test_zero_or_missing_penalty_is_exactly_the_old_rebuild():
    a = make_player(6, "shortstop", pen={"ss": 0.0})
    b = make_player(7, "shortstop")
    for p in (a, b):
        p.abilitymodifierscore = 0.93
    recalc([a, b], make_player(8, "starter", ptype="Pitcher"))
    for p in (a, b):
        assert p.fieldreact == round(60.0 * 0.93, 2) and p.fam_transfer_delay == 0.0


def test_throwpower_penalty_has_a_floor():
    weak = make_player(9, "shortstop", pen={"ss": 1.0}, throwpower=8.0)
    already_low = make_player(10, "leftfield", pen={"lf": 1.0}, throwpower=3.0)
    recalc([weak, already_low], make_player(11, "starter", ptype="Pitcher"))
    assert weak.throwpower == 5.0 and already_low.throwpower == 3.0


def test_non_dh_pitcher_uses_p_not_dh():
    pit = make_player(12, "designatedhitter", ptype="Pitcher", pen={"p": 1.0, "dh": 1.0})
    recalc([pit], pit)
    assert pit.fielding_pos == "p" and pit.fieldreact == 35.0


# ── pitching approach stamina ──────────────────────────────────────────

def _pitcher_with(approach, pendurance):
    data = {"id": 900, "ptype": "Pitcher", "firstname": "T", "lastname": "P",
            "pendurance_base": pendurance, "pitching_approach": approach}
    return PlayerAdapter.adapt(data, defense={}, lineup=[], available_pitchers=[900],
                               bench=[], starting_pitcher_id=None, team_name="TST")


def test_pitching_approach_trades_stamina():
    assert _pitcher_with("power", 60.0).pendurance == 55.0
    assert _pitcher_with("location", 60.0).pendurance == 65.0
    assert _pitcher_with("normal", 60.0).pendurance == 60.0
    assert _pitcher_with("aggressive", 60.0).pendurance == 60.0
    assert _pitcher_with("location", 110.0).pendurance == 115.0     # no cap that lowers it
    assert _pitcher_with("power", 3.0).pendurance == 1.0             # floor
    assert _pitcher_with("power", 0.5).pendurance == 0.5             # already below the floor


# ── injuries survive the rebuild ───────────────────────────────────────

def test_injury_multiplier_survives_every_rebuild_and_composes():
    p = make_player(13, "shortstop", pen={"ss": 0.4})
    old, new = p.apply_injury_multiplier("contact", 0.5)
    assert (old, new) == (60.0, 30.0) and p.contact == 30.0
    p.apply_injury_multiplier("fieldreact", 0.8)
    pit = make_player(14, "starter", ptype="Pitcher")
    for _ in range(3):
        recalc([p], pit)
    assert p.contact == 30.0
    assert p.fieldreact == round(60.0 * 0.8 - 25.0 * 0.4, 2)     # injury x, then familiarity -
    p.apply_injury_multiplier("contact", 0.5)                  # second injury stacks
    recalc([p], pit)
    assert p.contact == 15.0


def test_non_rebuilt_attributes_are_set_directly():
    p = make_player(15, "starter", ptype="Pitcher")
    p.apply_injury_multiplier("pendurance", 0.5)
    p.apply_injury_multiplier("energy", 0.5)
    assert "pendurance" not in p.injury_mult and "energy" not in p.injury_mult
    assert p.pendurance == 25.0 and p.energy == 50.0


# ── defense: transfer delay, decision noise ────────────────────────────

def test_transfer_delay_only_with_a_penalty():
    p = make_player(16, "shortstop", pen={"ss": 1.0})
    base = TimeCalculator.catch_transfer_time(p, True)
    recalc([p], make_player(17, "starter", ptype="Pitcher"))
    assert TimeCalculator.catch_transfer_time(p, True) > base


def test_decision_noise_draws_nothing_without_a_penalty():
    p = make_player(18, "shortstop")
    fielder = SimpleNamespace(player=p, position="shortstop")
    runner = SimpleNamespace(is_out=False, current_base=1, target_base=2, progress=0.0, speed_rating=50)
    state = SimpleNamespace(runners=[runner], force_bases={2})
    random.seed(5)
    DefenseDecisionTree.choose_target(state, fielder)
    after = random.random()
    random.seed(5)
    assert random.random() == after                              # no random draw was consumed


# ── Error_Throw_Catch order and labels ─────────────────────────────────

class _Fake:
    def __init__(self):
        self.errorlist = []
        self.gamestate = SimpleNamespace(game=SimpleNamespace(baselines=BASELINES))


def test_error_throw_catch_returns_throw_then_catch_and_never_both():
    thrower = make_player(19, "shortstop", throwacc=-50000.0)     # error rate > 1: always throws it away
    receiver = make_player(20, "firstbase")
    t, c, _ = Error_Throw_Catch(_Fake(), thrower, receiver)
    assert t is True and c is False
    assert thrower.fieldingstats.throwing_errors == 1 and receiver.fieldingstats.catching_errors == 0
    good = make_player(21, "shortstop", throwacc=50000.0)          # error rate < 0: never throws it away
    butter = make_player(22, "firstbase", fieldcatch=-50000.0, fieldreact=-50000.0, fieldspot=-50000.0)
    t, c, _ = Error_Throw_Catch(_Fake(), good, butter)
    assert t is False and c is True
    assert butter.fieldingstats.catching_errors == 1 and good.fieldingstats.throwing_errors == 0


# ── steal receiver ─────────────────────────────────────────────────────

def test_steal_throw_goes_to_the_base_being_stolen():
    team = SimpleNamespace(catcher="C", firstbase="1B", secondbase="2B", thirdbase="3B", shortstop="SS")
    fake = SimpleNamespace(gamestate=SimpleNamespace(game=SimpleNamespace(pitchingteam=team)))
    assert Steals._receiver(fake, 2) == "SS"
    assert Steals._receiver(fake, 3) == "3B"
    assert Steals._receiver(fake, 4) == "C"
    team.shortstop = None
    assert Steals._receiver(fake, 2) == "2B"


# ── end to end ─────────────────────────────────────────────────────────

SAMPLE = os.getenv("SIMBB_SAMPLE_PAYLOAD")
needs_sample = pytest.mark.skipif(not SAMPLE or not os.path.exists(SAMPLE or ""),
                                  reason="SIMBB_SAMPLE_PAYLOAD not set")


def _run(seed, pen=None):
    import Game
    d = json.load(open(SAMPLE))
    g = copy.deepcopy(d["subweeks"]["a"][0])
    g["random_seed"] = seed
    level = str(g["league_level_id"])
    for side in ("home_side", "away_side"):
        g[side]["pregame_injuries"] = []
        for p in g[side]["players"]:
            if pen is not None:
                p["familiarity_penalty"] = dict(pen)
    return Game.Game.from_endpoint(payload=g, rules=d["rules"][level], level_config=d["level_configs"][level],
                                   game_constants=d["game_constants"], injury_types=None
                                   ).run_simulation(detail_level="minimal")


@needs_sample
def test_all_zero_penalty_matches_no_penalty_exactly():
    zero = {k: 0.0 for k in ("c", "fb", "sb", "tb", "ss", "lf", "cf", "rf", "p", "dh")}
    for seed in range(1, 6):
        a, b = _run(seed), _run(seed, zero)
        assert json.dumps(a.get("result") or a, sort_keys=True, default=str) == \
               json.dumps(b.get("result") or b, sort_keys=True, default=str)


@needs_sample
def test_fielders_report_outs_per_position():
    res = _run(3)
    r = res.get("result") or res
    fielders = (r.get("stats") or res.get("stats"))["fielders"]
    for key, f in fielders.items():
        assert key.endswith("_" + f["position_code"])
        assert f["outs"] >= 1 and f["innings"] == f["outs"] // 3
        assert f["position_code"] != "bench"


# ── endurance has diminishing returns above the knee ───────────────────

def _energy_after(pendurance, pitches, start=100.0):
    import Fatigue
    from types import SimpleNamespace
    base = SimpleNamespace(energytickcap=1.5, energystep=2)
    p = SimpleNamespace(pendurance=pendurance, energy=start, abilitymodifierscore=1.0)
    for _ in range(pitches):
        Fatigue.TickEnergy(base, p)
    return p.energy


def test_pitch_drain_unchanged_at_or_below_knee():
    for pend in (30.0, 50.0, 80.0):
        step = (2 + (1 - pend / 50) * 1.5) * 0.01
        assert abs(_energy_after(pend, 100) - 100 * (1 - step) ** 100) < 1e-9


def test_pitch_drain_flattens_above_knee():
    # 100 pitches always costs a high-endurance starter most of his tank
    cost_110 = 100 - _energy_after(110.655, 100)
    cost_114 = 100 - _energy_after(113.946, 100)
    assert 58 < cost_114 < cost_110 < 62
    # more endurance still helps, and drain can never reach zero
    assert _energy_after(100.0, 100) > _energy_after(90.0, 100) > _energy_after(80.0, 100)
    assert _energy_after(400.0, 50) < 100
