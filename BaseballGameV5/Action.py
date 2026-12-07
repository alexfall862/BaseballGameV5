import random
import InteractionEngine as ie
import copy
import Fatigue as f
import defense as d
import Steals as steals
import itertools
import Stats as stats


def player_ref(player):
    """Convert a player object to a serializable reference dict."""
    if player is None:
        return None
    return {
        "player_id": getattr(player, 'id', None),
        "player_name": f"{getattr(player, 'firstname', '')} {getattr(player, 'lastname', '')}"
    }


def player_list_ref(players):
    """Convert a list of players to serializable reference dicts."""
    if not players:
        return []
    return [player_ref(p) for p in players if p is not None]


# ============================================================================
# REPLAY OUTPUT (Play_Events / Runner_Moves / Play_Timing / Viz)
#
# Extra play-by-play fields for the API's visual replay. OUTPUT ONLY. They are
# built from state the engine already holds, after the action is resolved.
# Rules for anything in this section:
#   - never call `random` (an extra draw shifts every later outcome in a
#     seeded game),
#   - never change game state,
#   - never raise (a failure returns None for that field).
# ============================================================================

def _replay_runner_moves(action):
    """
    Where each runner started and ended on this action.

    One entry per runner on base before the action, plus the batter when the
    plate appearance ended on it. `from` is 0 (batter) or 1-3. `to` is 1-3,
    4 for scored, or None when the runner is no longer on the bases.

    `out` is exact for balls in play (taken from the fielding play's own
    record). Off a ball in play, a runner who left the bases is out only as
    far as the outs recorded on the action allow, the batter and the target
    of a steal / pickoff first.

    `dropped` marks a runner who is neither out, on base nor scored. The
    engine does this in two places: a batter who had not reached first when a
    fielding play ended is left off the bases, and a steal of a base that is
    already occupied overwrites the runner who was there.
    """
    try:
        game = action.game

        # Balls in play: which runners the fielding play itself put out.
        outs_known = None
        fielding_obj = getattr(action, '_fielding_obj', None)
        if fielding_obj is not None and game.is_inplay:
            play_state = getattr(fielding_obj, 'play_state', None)
            if play_state is not None:
                outs_known = {id(r.player) for r in play_state.runners if r.is_out}
        scored = list(game.current_runners_home) + list(getattr(game, 'wp_scored', []) or [])
        starters = [(action.pre_r1, 1), (action.pre_r2, 2), (action.pre_r3, 3)]
        if game.ab_over and not game.skip_bool:
            starters.insert(0, (game.battingteam.currentbatter, 0))

        # Off a ball in play: the outs recorded on this action, spent on the
        # batter first, then the runner a steal / pickoff was aimed at.
        out_budget = game.outcount if outs_known is None else 0
        attempt_ids = {a.get("runner_id") for a in (getattr(action, 'baserun_attempts', None) or [])}
        starters.sort(key=lambda rs: (0 if rs[1] == 0 else
                                      1 if getattr(rs[0], 'id', None) in attempt_ids else 2))

        moves = []
        for runner, start in starters:
            if runner is None:
                continue
            if runner is game.on_firstbase:
                end = 1
            elif runner is game.on_secondbase:
                end = 2
            elif runner is game.on_thirdbase:
                end = 3
            elif any(runner is s for s in scored):
                end = 4
            else:
                end = None
            if end is not None:
                is_out = False
            elif outs_known is not None:
                is_out = id(runner) in outs_known
            elif out_budget > 0:
                is_out = True
                out_budget -= 1
            else:
                is_out = False
            move = {
                "runner_id": getattr(runner, 'id', None),
                "from": start,
                "to": end,
                "out": is_out,
                "scored": end == 4,
            }
            if end is None and not is_out:
                move["dropped"] = True
            moves.append(move)
        moves.sort(key=lambda m: m["from"])
        return moves
    except Exception:
        return None


def _replay_play_events(action):
    """
    Structured steps of the play: the fielding sequence for a ball in play
    (recorded by defense.fielding), or the attempt for a steal / pickoff
    (recorded by Steals). None for an ordinary pitch.
    """
    try:
        fielding_obj = getattr(action, '_fielding_obj', None)
        if fielding_obj is not None and action.game.is_inplay:
            return list(getattr(fielding_obj, 'play_events', []) or [])

        attempts = getattr(action, 'baserun_attempts', None)
        if attempts and (action.game.is_pickoff or action.game.is_stealattempt):
            # An attempt normally replaces the pitch (skip_bool). In the rare
            # case where the engine goes on to throw a pitch in the same
            # action, the outcome belongs to the pitch, not the attempt.
            result = None
            if action.game.skip_bool and action.defensiveoutcome is not None:
                result = action.defensiveoutcome[3]
            return [dict(a, seq=i, type=a.get("kind"), result=result)
                    for i, a in enumerate(attempts)]
        return None
    except Exception:
        return None


def _replay_play_timing(action):
    try:
        fielding_obj = getattr(action, '_fielding_obj', None)
        if fielding_obj is not None and action.game.is_inplay:
            return getattr(fielding_obj, 'play_timing', None)
        return None
    except Exception:
        return None


def _replay_viz(action, interaction_data):
    """
    The few values the replay needs to draw a pitch and derive display stats.
    Contains effective ratings: the API keeps this server-side.
    """
    try:
        game = action.game
        batter = game.battingteam.currentbatter
        pitcher = game.pitchingteam.currentpitcher
        viz = {
            "batter_speed": getattr(batter, 'speed', None),
            "pitcher_energy": getattr(pitcher, 'energy', None),
        }
        if interaction_data:
            for key in ("final_location", "batter_hand", "pitcher_hand",
                        "eff_pthrowpower", "eff_power", "eff_contact"):
                viz[key] = interaction_data.get(key)
        return {k: (round(v, 2) if isinstance(v, float) else v)
                for k, v in viz.items() if v is not None}
    except Exception:
        return None


class Action():
    counter = 0
    def __init__(self, game):
        self.id = Action.counter
        Action.counter+=1
        self.game = game
        self.outcome = None
        self.defensiveoutcome = None

        # Capture pre-play state for baserunning analytics
        self.pre_r1 = game.on_firstbase
        self.pre_r2 = game.on_secondbase
        self.pre_r3 = game.on_thirdbase
        self.pre_outs = game.currentouts

        # Replay output: steal / pickoff attempts made on this action
        # (filled by Steals, read by ActionPrint).
        self.baserun_attempts = []

        Action.AttributeInjuryCheck(self)
        Action.PrePitch(self)
        Action.Processing(self)


    def __repr__(self):
        return f"I{self.game.currentinning}{self.game.topofinning}O{self.game.currentouts}HT{self.game.hometeam.name}HS{self.game.hometeam.score}AT{self.game.awayteam.name:<3}AS{self.game.awayteam.score:>2}BT{self.game.battingteam.name:>3}{self.game.battingteam.currentbatspot}PT{self.game.pitchingteam.name}{self.game.pitchingteam.currentbatspot}AB{self.game.currentstrikes}/{self.game.currentballs}"

    def AttributeInjuryCheck(self):
        self.game.hometeam.ActionAdjustments()
        self.game.awayteam.ActionAdjustments()

        # Check for in-game injuries if injury system is available
        if hasattr(self.game, 'injury_adapter') and self.game.injury_adapter:
            from injury_system import InjurySystem
            if not hasattr(self.game, '_injury_system'):
                self.game._injury_system = InjurySystem(self.game.injury_adapter, self.game.ingame_injury_base_rate)

            # Check batter for injury
            batter = self.game.battingteam.currentbatter
            injury = self.game._injury_system.check_for_injury(batter, "atbat")
            if injury:
                if not hasattr(self.game, 'ingame_injury_reports'):
                    self.game.ingame_injury_reports = []
                self.game.ingame_injury_reports.append(injury)

            # Check pitcher for injury
            pitcher = self.game.pitchingteam.currentpitcher
            injury = self.game._injury_system.check_for_injury(pitcher, "pitch")
            if injury:
                if not hasattr(self.game, 'ingame_injury_reports'):
                    self.game.ingame_injury_reports = []
                self.game.ingame_injury_reports.append(injury)

    def PrePitch(self):
        self.game.error_count=0

        # Intentional walk check: if batter is on pitching team's walk list, issue IBB
        walklist = getattr(self.game.pitchingteam.strategy.teamstrategy, 'walklist', [])
        batter = self.game.battingteam.currentbatter
        if batter.id in walklist:
            self.game.skip_bool = False
            self.game.is_walk = True
            self.game.ab_over = True
            batter.battingstats.Adder("walks", 1)
            batter.battingstats.Adder("ibb", 1)
            batter.on_base_pitcher = self.game.pitchingteam.currentpitcher
            batter.earned_bool = True
            self.game.pitchingteam.currentpitcher.pitchingstats.Adder("walks", 1)
            self.game.pitchingteam.currentpitcher.pitchingstats.Adder("ibb", 1)
            ibb_descript = f"{self.game.pitchingteam.currentpitcher.name} intentionally walks {batter.name}"

            # Advance runners (walk pushes forced runners forward)
            if self.game.on_thirdbase is not None and self.game.on_secondbase is not None and self.game.on_firstbase is not None:
                self.game.current_runners_home.append(self.game.on_thirdbase)
                self.game.on_thirdbase.battingstats.Adder("bases", 1)
                self.game.on_thirdbase = self.game.on_secondbase
                self.game.on_thirdbase.battingstats.Adder("bases", 1)
                self.game.on_secondbase = self.game.on_firstbase
                self.game.on_secondbase.battingstats.Adder("bases", 1)
            elif self.game.on_secondbase is not None and self.game.on_firstbase is not None:
                self.game.on_thirdbase = self.game.on_secondbase
                self.game.on_thirdbase.battingstats.Adder("bases", 1)
                self.game.on_secondbase = self.game.on_firstbase
                self.game.on_secondbase.battingstats.Adder("bases", 1)
            elif self.game.on_firstbase is not None:
                self.game.on_secondbase = self.game.on_firstbase
                self.game.on_secondbase.battingstats.Adder("bases", 1)
            self.game.on_firstbase = batter
            batter.battingstats.Adder("bases", 1)

            self.defensiveoutcome = [None, None, None, "walk", [self.game.on_firstbase, self.game.on_secondbase, self.game.on_thirdbase, self.game.current_runners_home], [], [ibb_descript]]
            return

        skip = steals.Steals(self).skippitch
        #print(f"{skip} {self.id}{self.defensiveoutcome}")

        if skip == True:
            self.game.skip_bool = True
        elif skip == False:
            self.game.skip_bool = False
            Action.AtBat(self)
    
    def AtBat(self):
        self.pitch_event = ie.PitchEvent(self)
        self.outcome = self.pitch_event.outcome
        #print(f"{self.game.currentinning:<3}{self.game.topofinning}|{self.game.currentouts:<1}-{self.game.outcount}| {self.game.hometeam.name:<3}{self.game.hometeam.score:>2} / {self.game.awayteam.name:<3}{self.game.awayteam.score:>2} ||| B: {self.game.battingteam.name:>3}{self.game.battingteam.currentbatspot} P: {self.game.pitchingteam.name:>3}{self.game.pitchingteam.currentbatspot}  CAB:{self.game.currentstrikes}/{self.game.currentballs} {self.outcome}")
        #print(self.outcome)
        #outcome = random.choices(['ball', 'strike', 'contact', 'hbp'], [0, 3, 1, 0], k=1)[0]
        AtBatOutcomeParser(self)
        Action.PostPitch(self)
        #print(f"{self.game.skip_bool} {self.id}{self.defensiveoutcome}")

    def ActionPrint(self):
        # Get modifier snapshot if ball was put in play
        at_bat_modifiers = None
        if (hasattr(self, 'pitch_event') and
            self.pitch_event is not None and
            self.pitch_event.batted_ball_event is not None):
            at_bat_modifiers = self.pitch_event.batted_ball_event.get_modifier_snapshot()

        # Get interaction phase data
        interaction_data = None
        if hasattr(self, 'pitch_event') and self.pitch_event is not None:
            interaction_data = self.pitch_event.get_phase_snapshot()

        return {
            "ID": self.id,
            "Inning": self.game.currentinning,
            "Inning Half": "Top" if self.game.topofinning else "Bottom",
            "Home Team": self.game.hometeam.name,
            "Home Score": self.game.hometeam.score,
            "Away Team": self.game.awayteam.name,
            "Away Score": self.game.awayteam.score,
            "Ball Count": self.game.currentballs,
            "Strike Count": self.game.currentstrikes,
            "Out Count": self.game.currentouts,
            "Outs this Action": self.game.outcount,
            "Batter": player_ref(self.game.battingteam.currentbatter),
            "Pitcher": player_ref(self.game.pitchingteam.currentpitcher),
            "Outcomes": str(self.outcome),
            "Batted Ball": str(self.game.batted_ball),
            "Air or Ground": str(self.game.air_or_ground),
            "Hit Depth": str(getattr(self.game, 'hit_depth', None)),
            "Hit Direction": str(getattr(self.game, 'hit_direction', None)),
            "Hit Situation": str(getattr(self.game, 'hit_situation', None)),
            "Catch Probability": getattr(self.game, 'catch_probability', None),
            "Targeted Defender": player_ref(self.game.targeted_defender) if hasattr(self.game.targeted_defender, 'id') else str(self.game.targeted_defender),
            "Defensive Outcome": str(self.defensiveoutcome[3] if self.defensiveoutcome != None else None),
            "Error List": str(self.defensiveoutcome[5] if self.defensiveoutcome != None else None),
            "Defensive Actions": str(self.defensiveoutcome[6] if self.defensiveoutcome != None else None),
            "On First": player_ref(self.game.on_firstbase),
            "On Second": player_ref(self.game.on_secondbase),
            "On Third": player_ref(self.game.on_thirdbase),
            "Home": player_list_ref(self.game.current_runners_home),
            "Is_Walk": self.game.is_walk,
            "Is_Strikeout": self.game.is_strikeout,
            "Is_InPlay": self.game.is_inplay,
            "Is_Hit": self.game.is_hit,
            "Is_HBP": self.game.is_hbp,
            "Is_Pickoff": self.game.is_pickoff,
            "Is_StealAttempt": self.game.is_stealattempt,
            "Is_StealSuccess": self.game.is_stealsuccess,
            "Error_Count": self.game.error_count,
            "Is_Liveball": self.game.is_liveball,
            "Is_WildPitch": getattr(self.game, 'is_wild_pitch', False),
            "WP_Descriptions": getattr(self.game, 'wp_descriptions', []),
            "Is_Foul": self.outcome is not None and len(self.outcome) > 1 and self.outcome[1] == "Foul",
            "Is_Single": self.game.is_single,
            "Is_Double": self.game.is_double,
            "Is_Triple": self.game.is_triple,
            "Is_Homerun": self.game.is_homerun,
            "AB_Over": self.game.ab_over,
            "Catcher": player_ref(self.game.pitchingteam.catcher),
            "First Base": player_ref(self.game.pitchingteam.firstbase),
            "Second Base": player_ref(self.game.pitchingteam.secondbase),
            "Third Base": player_ref(self.game.pitchingteam.thirdbase),
            "Shortstop": player_ref(self.game.pitchingteam.shortstop),
            "Left Field": player_ref(self.game.pitchingteam.leftfield),
            "Center Field": player_ref(self.game.pitchingteam.centerfield),
            "Right Field": player_ref(self.game.pitchingteam.rightfield),
            "At_Bat_Modifiers": at_bat_modifiers,
            "Interaction_Data": interaction_data,
            "Timing_Diagnostics": self.defensiveoutcome[7] if (self.defensiveoutcome is not None and len(self.defensiveoutcome) > 7) else None,
            # Pre-play state for baserunning analytics
            "Pre_R1": player_ref(self.pre_r1),
            "Pre_R2": player_ref(self.pre_r2),
            "Pre_R3": player_ref(self.pre_r3),
            "Pre_Outs": self.pre_outs,
            # Runners who scored this play
            "Runners_Scored": len(self.game.current_runners_home),
            "Runners_Scored_IDs": [getattr(r, 'id', None) for r in self.game.current_runners_home],
            # Double play / Triple play tracking
            "Is_DP_Opportunity": self.pre_r1 is not None and self.pre_outs < 2 and self.game.air_or_ground == "ground",
            "Is_DP": (self.pre_r1 is not None and self.pre_outs < 2 and self.game.air_or_ground == "ground" and self.game.outcount >= 2),
            "Is_TP_Opportunity": self.pre_r1 is not None and self.pre_r2 is not None and self.pre_outs == 0 and self.game.air_or_ground == "ground",
            "Is_TP": (self.pre_r1 is not None and self.pre_r2 is not None and self.pre_outs == 0 and self.game.air_or_ground == "ground" and self.game.outcount >= 3),
            # Replay output (see REPLAY OUTPUT at the top of this file)
            "Play_Events": _replay_play_events(self),
            "Runner_Moves": _replay_runner_moves(self),
            "Play_Timing": _replay_play_timing(self),
            "Viz": _replay_viz(self, interaction_data),
        }




    def PostPitch(self):
        if self.game.is_strikeout == False:
            WalkEval(self) 
            if self.defensiveoutcome != None:
                HitEval(self)        

    def Processing(self):
        self.game.battingteam.score += len(self.game.current_runners_home)
        for runners in self.game.current_runners_home:
            stats.RunScorer(runners)
            # Track inherited runners scored: runner's responsible pitcher differs
            # from the current pitcher, meaning the current pitcher inherited them
            if (runners.on_base_pitcher is not None and
                    runners.on_base_pitcher != self.game.pitchingteam.currentpitcher):
                self.game.pitchingteam.currentpitcher.pitchingstats.Adder(
                    "inherited_runners_scored", 1)
        # Credit RBI to the batter (skip_bool guards against steal/pickoff plays)
        if len(self.game.current_runners_home) > 0 and not self.game.skip_bool:
            self.game.battingteam.currentbatter.battingstats.Adder(
                "rbi", len(self.game.current_runners_home))

        # Sacrifice fly detection: R3 with <2 outs, outfield fly ball out, R3 scores
        if (self.pre_r3 is not None and self.pre_outs < 2 and
                self.defensiveoutcome is not None and
                self.defensiveoutcome[3] == "out" and
                self.game.air_or_ground == "air" and
                getattr(self.game, 'hit_depth', None) in ("deep_of", "middle_of", "shallow_of")):
            pre_r3_id = getattr(self.pre_r3, 'id', None)
            scored_ids = [getattr(r, 'id', None) for r in self.game.current_runners_home]
            if pre_r3_id and pre_r3_id in scored_ids:
                self.game.battingteam.currentbatter.battingstats.Adder("sacrifice_flies", 1)
                self.game.pitchingteam.currentpitcher.pitchingstats.Adder("sacrifice_flies_allowed", 1)

        # GIDP detection: R1 with <2 outs, ground ball, 2+ outs on play
        if (self.pre_r1 is not None and self.pre_outs < 2 and
                self.game.air_or_ground == "ground" and self.game.outcount >= 2):
            self.game.battingteam.currentbatter.battingstats.Adder("gidp", 1)
            self.game.pitchingteam.currentpitcher.pitchingstats.Adder("gidp_induced", 1)
            # Credit fielders involved in the DP
            if hasattr(self, 'defensiveoutcome') and self.defensiveoutcome is not None:
                fielding_obj = getattr(self, '_fielding_obj', None)
                if fielding_obj and hasattr(fielding_obj, 'dp_fielders'):
                    for fielder in fielding_obj.dp_fielders:
                        if hasattr(fielder, 'fieldingstats'):
                            fielder.fieldingstats.Adder("double_plays_turned", 1)

        self.game.actions.append(self.ActionPrint())
        NextAction(self)
        NextAtBat(self)

        if self.game.outcount > 0:
            OutProcessor(self)
        #fi.Fatigue()
        

def HitEval(self):
    self.game.on_firstbase = self.defensiveoutcome[4][0]
    self.game.on_secondbase = self.defensiveoutcome[4][1]
    self.game.on_thirdbase = self.defensiveoutcome[4][2]

    # Process scored runners for hits OR sac flies/tag-ups (runners can score on outs too)
    outcome = self.defensiveoutcome[3]
    if outcome in ("single", "double", "triple", "homerun", "inside_the_park_hr", "out"):
        listofrunners = self.defensiveoutcome[4][3]
        for runner in listofrunners:
            self.game.current_runners_home.append(runner)

def WalkEval(self):
    if self.game.is_walk == True:
        self.game.battingteam.currentbatter.battingstats.Adder("walks", 1)
        self.game.battingteam.currentbatter.on_base_pitcher = self.game.pitchingteam.currentpitcher
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("walks", 1)
        walk_descript = f"{self.game.pitchingteam.currentpitcher.lineup} {self.game.pitchingteam.currentpitcher.name} walks {self.game.battingteam.currentbatter.lineup} {self.game.battingteam.currentbatter.name}"
        outcome = 'walk'

    if self.game.is_hbp == True:
        self.game.battingteam.currentbatter.battingstats.Adder("hbp", 1)        
        self.game.battingteam.currentbatter.on_base_pitcher = self.game.pitchingteam.currentpitcher
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("hbp", 1)
        walk_descript = f"{self.game.pitchingteam.currentpitcher.lineup} {self.game.pitchingteam.currentpitcher.name} hits {self.game.battingteam.currentbatter.lineup} {self.game.battingteam.currentbatter.name}"
        outcome = 'hbp'

    if self.game.is_walk == True or self.game.is_hbp == True:
        if self.game.on_firstbase == None:
            self.game.on_firstbase = self.game.battingteam.currentbatter
            self.game.on_firstbase.battingstats.Adder("bases", 1)
            self.defensiveoutcome = [None, None, None, outcome, [self.game.on_firstbase, self.game.on_secondbase, self.game.on_thirdbase, self.game.current_runners_home], [], [walk_descript]]
            return
        if self.game.on_firstbase != None:
            if self.game.on_secondbase == None:
                self.game.on_secondbase = self.game.on_firstbase
                self.game.on_firstbase = self.game.battingteam.currentbatter
                self.game.on_firstbase.battingstats.Adder("bases", 1)
                self.game.on_secondbase.battingstats.Adder("bases", 1)
                self.defensiveoutcome = [None, None, None, outcome, [self.game.on_firstbase, self.game.on_secondbase, self.game.on_thirdbase, self.game.current_runners_home], [], [walk_descript]]
                return
            if self.game.on_secondbase != None:
                if self.game.on_thirdbase == None:
                    self.game.on_thirdbase = self.game.on_secondbase
                    self.game.on_secondbase = self.game.on_firstbase
                    self.game.on_firstbase = self.game.battingteam.currentbatter
                    self.game.on_thirdbase.battingstats.Adder("bases", 1)
                    self.game.on_secondbase.battingstats.Adder("bases", 1)
                    self.game.on_firstbase.battingstats.Adder("bases", 1)
                    self.defensiveoutcome = [None, None, None, outcome, [self.game.on_firstbase, self.game.on_secondbase, self.game.on_thirdbase, self.game.current_runners_home], [], [walk_descript]]
                    return
                if self.game.on_thirdbase != None:
                    self.game.current_runners_home.append(self.game.on_thirdbase)
                    self.game.on_thirdbase.battingstats.Adder("bases", 1)
                    self.game.on_thirdbase = self.game.on_secondbase
                    self.game.on_secondbase = self.game.on_firstbase
                    self.game.on_firstbase = self.game.battingteam.currentbatter
                    self.game.on_thirdbase.battingstats.Adder("bases", 1)
                    self.game.on_secondbase.battingstats.Adder("bases", 1)
                    self.game.on_firstbase.battingstats.Adder("bases", 1)
                    self.defensiveoutcome = [None, None, None, outcome, [self.game.on_firstbase, self.game.on_secondbase, self.game.on_thirdbase, self.game.current_runners_home], [], [walk_descript]]
                    return

        


    else:
        pass

def WildPitchAdvancement(self):
    """
    Process wild pitch: catcher blocking check, then runner advancement.
    Returns True if runners advanced (WP/PB), False if catcher blocked.
    """
    catcher = self.game.pitchingteam.catcher
    pitcher = self.game.pitchingteam.currentpitcher

    # Catcher blocking check using catchframe
    catchframe = max(getattr(catcher, 'catchframe', 50), 20)
    frame_normalized = (catchframe - 20) / 90  # 0.0 to 1.0

    # Block chance: 70% at low catchframe (20), 95% at high catchframe (110)
    block_floor = 0.70
    block_ceiling = 0.95
    block_chance = block_floor + frame_normalized * (block_ceiling - block_floor)

    if random.random() < block_chance:
        # Catcher blocked it — no advancement, just a normal pitch
        return False

    # --- Catcher failed to block — live ball, runners advance ---

    # Determine WP vs PB attribution
    # If pitcher's blended control < 40, it's a wild pitch (pitcher's fault)
    # Otherwise it's a passed ball (catcher should have caught it)
    blended_control = getattr(self.pitch_event, 'blended_control', 50)
    is_wild_pitch = blended_control < 40

    # Stat tracking
    if is_wild_pitch:
        pitcher.pitchingstats.Adder("wildpitches", 1)
    else:
        if hasattr(catcher, 'fieldingstats'):
            catcher.fieldingstats.Adder("passed_balls", 1)

    # Advance runners one base — score runs directly (not via current_runners_home)
    # to avoid crediting RBI to the batter
    descriptions = []
    event_label = "wild pitch" if is_wild_pitch else "passed ball"

    # R3 scores
    if self.game.on_thirdbase is not None:
        runner = self.game.on_thirdbase
        # Replay output only: this run is scored directly, so it is not in
        # current_runners_home. Remember who it was for Runner_Moves.
        self.game.wp_scored = [runner]
        self.game.battingteam.score += 1
        stats.RunScorer(runner)
        if (runner.on_base_pitcher is not None and
                runner.on_base_pitcher != pitcher):
            pitcher.pitchingstats.Adder("inherited_runners_scored", 1)
        descriptions.append(f"{runner.name} scores on {event_label}")
        self.game.on_thirdbase = None

    # R2 → R3
    if self.game.on_secondbase is not None:
        runner = self.game.on_secondbase
        runner.battingstats.Adder("bases", 1)
        descriptions.append(f"{runner.name} advances to third on {event_label}")
        self.game.on_thirdbase = runner
        self.game.on_secondbase = None

    # R1 → R2
    if self.game.on_firstbase is not None:
        runner = self.game.on_firstbase
        runner.battingstats.Adder("bases", 1)
        descriptions.append(f"{runner.name} advances to second on {event_label}")
        self.game.on_secondbase = runner
        self.game.on_firstbase = None

    # Set game state flags for ActionPrint
    self.game.is_wild_pitch = True
    self.game.wp_descriptions = descriptions

    return True

def NextAction(self):
    self.game.pitchingteam.TickPitcherStamina()
    self.game.is_pickoff = False
    self.game.is_stealattempt = False
    self.game.is_stealsuccess = False
    self.game.is_inplay = False
    self.game.batted_ball = None
    self.game.air_or_ground = None
    self.game.targeted_defender = None
    self.game.hit_depth = None
    self.game.hit_direction = None
    self.game.hit_situation = None
    self.game.catch_probability = None
    self.game.current_runners_home = []
    self.game.is_wild_pitch = False
    self.game.wp_descriptions = []
    self.game.wp_scored = []
  
def NextAtBat(self):
    #print(self.game.ab_over)
    if self.game.ab_over == True:
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("batters_faced", 1)
        if self.game.is_walk  == True or self.game.is_hbp == True:
            pass
        else:
            self.game.battingteam.currentbatter.battingstats.Adder("at_bats", 1)
        self.game.currentstrikes = 0
        self.game.currentballs = 0
        self.game.is_hit = False
        self.game.is_single = False        
        self.game.is_double = False
        self.game.is_triple = False
        self.game.is_homerun = False        
        self.game.is_walk = False
        self.game.is_hbp = False
        self.game.is_strikeout = False
        self.game.ab_over = False
        self.game.pickoff_attempts_this_pa = 0
        if self.game.on_firstbase != None:
            self.game.on_firstbase.earned_bool = True
        if self.game.on_secondbase != None:
            self.game.on_secondbase.earned_bool = True
        if self.game.on_thirdbase != None:
            self.game.on_thirdbase.earned_bool = True
        self.game.current_runners_home = []
        self.game.battingteam.TickBatterStamina()
        self.game.battingteam.TickBatter()
        self.game.pitchingteam.DecidePitchingChange(self.game)

def AtBatOutcomeParser(self):

    if self.outcome[0] == 'Strike':
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("strikes", 1)
        if self.outcome[1] == "Foul":
            if self.game.currentstrikes == self.game.rules.strikes - 1:
                pass
            else:
                self.game.currentstrikes+=1                      
            #print(self.game.currentstrikes)
        else:
            self.game.currentstrikes+=1
            #print(self.game.currentstrikes)

    if self.game.currentstrikes >= self.game.rules.strikes:
        #print("working")
        self.game.ab_over = True
        self.game.is_strikeout = True
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("strikeouts", 1)
        self.game.battingteam.currentbatter.battingstats.Adder("strikeouts", 1)
        so_descript = f"{self.game.pitchingteam.currentpitcher.lineup} {self.game.pitchingteam.currentpitcher.name} strikes out {self.game.battingteam.currentbatter.lineup} {self.game.battingteam.currentbatter.name}"
        self.defensiveoutcome = [None, None, None, "strikeout", [self.game.on_firstbase, self.game.on_secondbase, self.game.on_thirdbase, self.game.current_runners_home], [], [so_descript]]

        self.game.outcount+=1
        
    if self.outcome[0] == 'Ball':
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("balls", 1)
        self.game.currentballs +=1

    # Wild pitch / passed ball check — after count update, before walk/K resolution.
    # Fires on non-foul Strike or Ball pitches when runners are on base.
    if (self.outcome[0] in ('Strike', 'Ball') and self.outcome[1] != 'Foul'
            and hasattr(self, 'pitch_event') and self.pitch_event is not None
            and getattr(self.pitch_event, 'wild_pitch_triggered', False)):
        runners_on = (self.game.on_firstbase is not None or
                      self.game.on_secondbase is not None or
                      self.game.on_thirdbase is not None)
        if runners_on:
            WildPitchAdvancement(self)

    if self.game.currentballs >= self.game.rules.balls:
        stats.SetPitcherStatus(self.game.battingteam.currentbatter, self.game.pitchingteam.currentpitcher, True)
        self.game.ab_over = True
        self.game.is_walk = True

    if self.outcome[0] == 'HBP':
        self.game.ab_over = True
        self.game.is_hbp = True
        stats.SetPitcherStatus(self.game.battingteam.currentbatter, self.game.pitchingteam.currentpitcher, True)

    if self.outcome[1] in ('far left', 'left', 'center left', 'dead center', 'center right', 'right', 'far right'):
        self.game.pitchingteam.currentpitcher.pitchingstats.Adder("strikes", 1)
        fielding_result = d.fielding(self)
        self._fielding_obj = fielding_result  # Preserve for DP fielder tracking
        self.defensiveoutcome = fielding_result.defenseoutcome

        # Set game state fields from fielding result
        self.game.batted_ball = fielding_result.contacttype
        self.game.air_or_ground = "air" if fielding_result.airball_bool else "ground"
        self.game.targeted_defender = fielding_result.fieldingdefender
        self.game.is_inplay = True

        # Additional debugging fields from new catch_rates system
        self.game.hit_depth = fielding_result.depth
        self.game.hit_direction = fielding_result.direction
        self.game.hit_situation = fielding_result.situation
        self.game.catch_probability = getattr(fielding_result, 'catch_probability', None)

        # Set hit type flags based on defensive outcome
        outcome = self.defensiveoutcome[3]
        if outcome == "single":
            self.game.is_hit = True
            self.game.is_single = True
        elif outcome == "double":
            self.game.is_hit = True
            self.game.is_double = True
        elif outcome == "triple":
            self.game.is_hit = True
            self.game.is_triple = True
        elif outcome == "homerun" or outcome == "inside_the_park_hr":
            self.game.is_hit = True
            self.game.is_homerun = True

        # Set error count from error list
        self.game.error_count = len(self.defensiveoutcome[5]) if self.defensiveoutcome[5] else 0

        stats.OutcomeStatAdder(self.game.battingteam.currentbatter, self.game.pitchingteam.currentpitcher, self.defensiveoutcome[3])
        # Track which pitcher is responsible for this batter reaching base
        stats.SetPitcherStatus(self.game.battingteam.currentbatter, self.game.pitchingteam.currentpitcher, True)
        self.game.ab_over = True

        # --- Batted ball type counters ---
        batter = self.game.battingteam.currentbatter
        pitcher = self.game.pitchingteam.currentpitcher

        # Contact type (barrel/solid/flare/burner/under/topped/weak)
        contact_key = f"contact_{fielding_result.contacttype}"
        if hasattr(batter.battingstats, contact_key):
            batter.battingstats.Adder(contact_key, 1)
            pitcher.pitchingstats.Adder(contact_key, 1)

        # Batted ball classification (ground_balls / fly_balls / popups)
        if fielding_result.depth == "homerun":
            batter.battingstats.Adder("fly_balls", 1)
            pitcher.pitchingstats.Adder("fly_balls_allowed", 1)
        elif fielding_result.airball_bool:
            if fielding_result.depth in ("deep_of", "middle_of", "shallow_of"):
                batter.battingstats.Adder("fly_balls", 1)
                pitcher.pitchingstats.Adder("fly_balls_allowed", 1)
            else:
                batter.battingstats.Adder("popups", 1)
                pitcher.pitchingstats.Adder("popups_allowed", 1)
        else:
            batter.battingstats.Adder("ground_balls", 1)
            pitcher.pitchingstats.Adder("ground_balls_allowed", 1)


#GAME STATE
def GameFinishedCheck(self):
    if self.game.currentinning >= self.game.rules.innings and self.game.hometeam.score > self.game.awayteam.score:
        self.game.gamedone = True    
    if self.game.currentinning >= self.game.rules.innings and self.game.hometeam.score != self.game.awayteam.score and self.game.topofinning==False:
        self.game.gamedone = True    
        
def WalkoffCheck(self):
    if self.game.currentinning > self.game.rules.innings and self.game.hometeam.score > self.game.awayteam.score:
        self.game.gamedone = True

def OutProcessor(self):
    # Calculate how many outs can actually be credited this half-inning
    # Can't credit more outs than needed to end the inning (handles double/triple plays)
    outs_remaining_in_inning = self.game.rules.outs - self.game.currentouts
    outs_to_credit = min(self.game.outcount, outs_remaining_in_inning)

    # Credit innings only for outs that "count"
    for _ in range(outs_to_credit):
        self.game.pitchingteam.TickInningsPlayed()

    # Add the actual outs made to the count
    self.game.currentouts += self.game.outcount
    self.game.outcount = 0

    # Check for walkoff
    WalkoffCheck(self)

    # Check if inning should flip (now correctly triggers at 3 outs, not 4)
    if self.game.currentouts >= self.game.rules.outs:
        InningFlip(self)    

def InningFlip(self):
    self.game.pitchingteam.TickDefenderStamina()
    for player in self.game.battingteam.roster.playerlist:
        stats.ResetPitcherStatus(player)

    if self.game.topofinning == True:
        score = self.game.awayteam.score
    else:
        score = self.game.hometeam.score
    self.game.overallresults.append(stats.InningStats(self.game.currentinning, self.game.battingteam.name, score))    
    
    GameFinishedCheck(self)  
    self.game.on_firstbase = None
    self.game.on_secondbase = None
    self.game.on_thirdbase = None
    self.game.currentouts = 0
    self.game.outcount = 0
    if self.game.topofinning == False:
        self.game.currentinning+=1
    self.game.topofinning = not self.game.topofinning
    if not self.game.gamedone:
        self.game.pitchingteam.DecideBetweenInningChange(self.game)

    flipholderbat = self.game.battingteam
    flipholderpitch = self.game.pitchingteam
    self.game.battingteam = flipholderpitch
    self.game.pitchingteam = flipholderbat
    
