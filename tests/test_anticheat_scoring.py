import math
import unittest

import anticheat_scoring


class AnticheatScoringTests(unittest.TestCase):
    def build_match(
        self,
        *,
        damage: float,
        kills: float,
        placement: int = 10,
        weapon: str = "Beryl M762",
        damage_taken: float = 180,
        knocks: int | None = None,
        walk_distance: float = 1200,
    ) -> dict[str, object]:
        return {
            "placement": placement,
            "map_name": "Erangel",
            "kills": kills,
            "assists": 0,
            "damage_dealt": damage,
            "headshot_kills": 1 if kills else 0,
            "walk_distance": walk_distance,
            "ride_distance": 0,
            "swim_distance": 0,
            "telemetry": {
                "damage_dealt": damage,
                "damage_taken": damage_taken,
                "knocks": int(kills if knocks is None else knocks),
                "kills_by_weapon": {weapon: kills},
                "damage_by_weapon": {weapon: damage},
            },
        }

    def test_to_float_rejects_bool_and_non_finite_values(self) -> None:
        self.assertIsNone(anticheat_scoring.to_float(True))
        self.assertIsNone(anticheat_scoring.to_float(float("nan")))
        self.assertIsNone(anticheat_scoring.to_float(float("inf")))
        self.assertIsNone(anticheat_scoring.to_float("nan"))
        self.assertIsNone(anticheat_scoring.to_float("inf"))
        self.assertEqual(anticheat_scoring.to_float("42,5%"), 42.5)

    def test_ban_status_can_score_without_stats(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(None, "permanently banned")

        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["probability"], 92)
        self.assertEqual(verdict["label"], "высокая")
        self.assertIn("перманентный бан", verdict["reasons"][0])

    def test_ranked_history_is_sorted_before_season_dynamics(self) -> None:
        stats = {
            "full_history_stats": [
                {
                    "season_id": "division.bro.official.pc-2018-08",
                    "rounds_played": 80,
                    "avg_damage": 230,
                    "kda": 1.4,
                    "win_rate": 6,
                    "kills": 100,
                    "headshot_kills": 20,
                },
                {
                    "season_id": "division.bro.official.pc-2018-10",
                    "rounds_played": 24,
                    "avg_damage": 620,
                    "kda": 8.5,
                    "win_rate": 38,
                    "kills": 120,
                    "headshot_kills": 58,
                },
                {
                    "season_id": "division.bro.official.pc-2018-09",
                    "rounds_played": 70,
                    "avg_damage": 250,
                    "kda": 1.7,
                    "win_rate": 7,
                    "kills": 90,
                    "headshot_kills": 18,
                },
            ],
        }

        history = anticheat_scoring.parse_ranked_history(stats)
        self.assertEqual(history[0]["season_id"], "division.bro.official.pc-2018-10")

        dynamics = anticheat_scoring.calculate_season_dynamics(
            stats,
            level=90,
            lifetime_rounds=100,
            ban_status=None,
        )
        self.assertGreater(dynamics["score"], 0)
        self.assertGreaterEqual(dynamics["floor"], 38)

    def test_score_ignores_non_finite_metrics(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(
            {
                "total_overall_stats": {
                    "rounds_played": 500,
                    "kills": 100,
                    "headshot_kills": math.nan,
                    "avg_damage": "inf",
                    "kda": "nan",
                    "win_rate": 5,
                    "longest_kill": 100,
                },
            }
        )

        self.assertIsNotNone(verdict)
        self.assertLess(verdict["probability"], 20)
        self.assertEqual(verdict["reasons"], [])

    def test_normal_experienced_player_stays_low_or_moderate(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(
            {
                "total_overall_stats": {
                    "rounds_played": 900,
                    "kills": 1400,
                    "headshot_kills": 350,
                    "avg_damage": 285,
                    "kda": 2.2,
                    "win_rate": 9,
                    "longest_kill": 410,
                },
                "latest_stats": {
                    "rounds_played": 130,
                    "avg_damage": 310,
                    "kda": 2.4,
                    "win_rate": 12,
                },
                "survival_mastery": {"level": 430},
                "match_history": [
                    self.build_match(damage=260, kills=2),
                    self.build_match(damage=410, kills=3, placement=4),
                    self.build_match(damage=180, kills=1),
                    self.build_match(damage=330, kills=2),
                    self.build_match(damage=95, kills=0),
                ],
                "weapon_breakdown": [
                    {"weapon_id": "Beryl M762", "kills": 8, "damage": 1200, "matches": 4},
                    {"weapon_id": "Mini 14", "kills": 4, "damage": 720, "matches": 3},
                ],
            }
        )

        self.assertIsNotNone(verdict)
        self.assertLess(verdict["probability"], 40)
        self.assertIn("peer", verdict["components"])
        self.assertIn("weapon", verdict["components"])
        self.assertIn("volatility", verdict["components"])
        self.assertIn("telemetry", verdict["components"])

    def test_fresh_account_with_recent_peaks_is_elevated_but_capped(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(
            {
                "total_overall_stats": {
                    "rounds_played": 8,
                    "kills": 55,
                    "headshot_kills": 28,
                    "avg_damage": 510,
                    "kda": 7.1,
                    "win_rate": 22,
                    "longest_kill": 620,
                },
                "survival_mastery": {"level": 26},
                "match_history": [
                    self.build_match(damage=1250, kills=9, placement=1, damage_taken=120),
                    self.build_match(damage=780, kills=6, placement=3, damage_taken=160),
                    self.build_match(damage=240, kills=1, placement=20, damage_taken=200),
                ],
                "weapon_breakdown": [
                    {"weapon_id": "Beryl M762", "kills": 11, "damage": 1850, "matches": 2},
                    {"weapon_id": "M416", "kills": 5, "damage": 680, "matches": 2},
                ],
            }
        )

        self.assertIsNotNone(verdict)
        self.assertGreaterEqual(verdict["probability"], 35)
        self.assertLess(verdict["probability"], 90)

    def test_ranked_jump_plus_peer_outlier_raises_floor(self) -> None:
        stats = {
            "total_overall_stats": {
                "rounds_played": 90,
                "kills": 520,
                "headshot_kills": 210,
                "avg_damage": 560,
                "kda": 6.6,
                "win_rate": 31,
                "longest_kill": 700,
            },
            "survival_mastery": {"level": 88},
            "latest_stats": {
                "rounds_played": 24,
                "avg_damage": 620,
                "kda": 8.5,
                "win_rate": 38,
            },
            "full_history_stats": [
                {
                    "season_id": "division.bro.official.pc-2018-10",
                    "rounds_played": 24,
                    "avg_damage": 620,
                    "kda": 8.5,
                    "win_rate": 38,
                    "kills": 120,
                    "headshot_kills": 58,
                },
                {
                    "season_id": "division.bro.official.pc-2018-09",
                    "rounds_played": 70,
                    "avg_damage": 250,
                    "kda": 1.7,
                    "win_rate": 7,
                    "kills": 90,
                    "headshot_kills": 18,
                },
            ],
        }

        verdict = anticheat_scoring.score_anticheat_probability(stats)

        self.assertIsNotNone(verdict)
        self.assertGreaterEqual(verdict["probability"], 45)
        self.assertGreater(verdict["components"]["peer"], 0)
        self.assertGreater(verdict["components"]["season"], 0)

    def test_weapon_dominance_small_sample_does_not_create_high_risk_alone(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(
            {
                "total_overall_stats": {
                    "rounds_played": 420,
                    "kills": 700,
                    "headshot_kills": 180,
                    "avg_damage": 300,
                    "kda": 2.4,
                    "win_rate": 10,
                    "longest_kill": 430,
                },
                "survival_mastery": {"level": 330},
                "weapon_breakdown": [
                    {"weapon_id": "AWM", "kills": 8, "damage": 1300, "matches": 2},
                    {"weapon_id": "Beryl M762", "kills": 1, "damage": 120, "matches": 1},
                ],
            }
        )

        self.assertIsNotNone(verdict)
        self.assertGreater(verdict["components"]["weapon"], 0)
        self.assertLess(verdict["probability"], 40)

    def test_weapon_recent_and_low_level_can_create_high_risk(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(
            {
                "total_overall_stats": {
                    "rounds_played": 55,
                    "kills": 310,
                    "headshot_kills": 150,
                    "avg_damage": 590,
                    "kda": 7.2,
                    "win_rate": 34,
                    "longest_kill": 760,
                },
                "latest_stats": {
                    "rounds_played": 32,
                    "avg_damage": 610,
                    "kda": 8.1,
                    "win_rate": 42,
                },
                "survival_mastery": {"level": 58},
                "match_history": [
                    self.build_match(damage=980, kills=8, placement=1, weapon="Mini 14", damage_taken=80, knocks=7),
                    self.build_match(damage=870, kills=7, placement=2, weapon="Mini 14", damage_taken=120, knocks=6),
                    self.build_match(damage=760, kills=6, placement=3, weapon="Mini 14", damage_taken=140, knocks=5),
                    self.build_match(damage=690, kills=5, placement=5, weapon="Mini 14", damage_taken=130, knocks=5),
                    self.build_match(damage=1150, kills=10, placement=1, weapon="Mini 14", damage_taken=90, knocks=9),
                ],
                "weapon_breakdown": [
                    {"weapon_id": "Mini 14", "kills": 36, "damage": 4450, "matches": 5},
                    {"weapon_id": "Beryl M762", "kills": 4, "damage": 360, "matches": 2},
                ],
            }
        )

        self.assertIsNotNone(verdict)
        self.assertGreaterEqual(verdict["probability"], 65)
        self.assertGreaterEqual(verdict["components"]["weapon"], 55)
        self.assertGreaterEqual(verdict["components"]["recent"], 50)
        self.assertGreater(verdict["components"]["level"], 0)

    def test_missing_weapon_and_telemetry_data_does_not_break_scoring(self) -> None:
        verdict = anticheat_scoring.score_anticheat_probability(
            {
                "total_overall_stats": {
                    "rounds_played": 300,
                    "kills": 600,
                    "headshot_kills": 180,
                    "avg_damage": 340,
                    "kda": 2.8,
                    "win_rate": 13,
                    "longest_kill": 390,
                },
                "survival_mastery": {"level": 250},
                "match_history": [
                    {"placement": 6, "map_name": "Erangel", "kills": 3, "damage_dealt": 390},
                    {"placement": 12, "map_name": "Miramar", "kills": 1, "damage_dealt": 180},
                    {"placement": 4, "map_name": "Taego", "kills": 4, "damage_dealt": 460},
                ],
            }
        )

        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["components"]["weapon"], 0)
        self.assertEqual(verdict["components"]["telemetry"], 0)


if __name__ == "__main__":
    unittest.main()
