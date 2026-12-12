"""Hand-calculated label-review checks independent of application answer generation."""

import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "draft_labels", Path(__file__).with_name("draft_labels.py")
)
assert spec is not None and spec.loader is not None
labels = importlib.util.module_from_spec(spec)
spec.loader.exec_module(labels)


def fixture():
    games = [
        {
            "nba_game_id": str(i),
            "game_date": f"2026-01-{i:02}",
            "home_team_id": "NYK",
            "away_team_id": "BOS",
            "home_score": 10 + i,
            "away_score": 10,
            "season_type": "regular",
        }
        for i in range(1, 8)
    ]
    return {
        "data": {
            "games": games,
            "players": [{"nba_player_id": 1, "full_name": "Jalen Brunson"}],
            "teams": [{"id": "NYK", "conference": "East"}, {"id": "BOS", "conference": "East"}],
            "player_game_stats": [
                {
                    "nba_game_id": str(i),
                    "nba_player_id": 1,
                    "team_id": "NYK",
                    "minutes": 20 if i != 6 else 0,
                    "points": i if i != 6 else 0,
                }
                for i in range(1, 8)
            ],
        }
    }


def case(id, question, answerable=True, route="table_rag"):
    return {
        "id": id,
        "category": id.rsplit("-", 1)[0],
        "question": question,
        "answerable": answerable,
        "expected_route": route,
    }


def test_player_last_n_counts_appearances_not_team_games():
    rows, _ = labels.review_cases(
        fixture(), [case("date_range_last_n-003", "Brunson last 5 games")]
    )
    fact = rows[0]["proposed_label"]["canonical_facts"][0]
    # Appearances are 1,2,3,4,5,7; last five are 2+3+4+5+7 = 21, not last five team games.
    assert fact["numerator"] == 21
    assert fact["denominator"] == 5
    assert fact["value"] == 4.2
    assert "box:2:1" in fact["canonical_evidence_ids"]
    assert "box:6:1" not in fact["canonical_evidence_ids"]


def test_owner_pending_review_preserves_original_labels_and_input():
    payload = fixture()
    original = case("comparisons-007", "Compare the two Knicks games against Boston.")
    before = labels.digest(payload)
    rows, _ = labels.review_cases(payload, [original])
    result = rows[0]
    for key, value in original.items():
        assert result[key] == value
    assert result["label_status"] == "agent_reviewed_owner_pending"
    assert result["owner_approval"] is None
    assert result["proposed_label"]["disposition"] == "clarify"
    assert labels.digest(payload) == before


def mixed_fixture():
    payload = fixture()
    payload["manifest"] = {"version": "test"}
    payload["data"]["team_game_stats"] = []
    payload["data"]["period_scores"] = []
    playoff = dict(payload["data"]["games"][-1])
    playoff.update(nba_game_id="p1", game_date="2026-05-01", season_type="playoffs", home_score=200)
    payload["data"]["games"].append(playoff)
    payload["data"]["player_game_stats"].append(
        {
            "nba_game_id": "p1",
            "nba_player_id": 1,
            "team_id": "NYK",
            "minutes": 30,
            "points": 100,
        }
    )
    return payload


def test_season_team_and_player_aggregates_default_to_regular_season():
    rows, policy = labels.review_cases(
        mixed_fixture(),
        [
            case("exact_statistics-001", "What was the Knicks record this season?"),
            case("exact_statistics-014", "What was Jalen Brunson's scoring average?"),
        ],
    )
    team, player = [row["proposed_label"]["canonical_facts"][0] for row in rows]
    assert team["value"] == 7
    assert player["value"] == round(22 / 6, 4)
    assert "regular season" in team["scope"]
    assert "regular season" in policy["season_scope"]
    assert "game:p1" not in rows[0]["proposed_label"]["canonical_evidence_ids"]


def test_relative_team_and_player_windows_stop_before_playoffs():
    rows, _ = labels.review_cases(
        mixed_fixture(),
        [
            case("date_range_last_n-001", "What was the Knicks record in their last 5 games?"),
            case("date_range_last_n-003", "Brunson last 5 games"),
            case("comparisons-015", "Compare Brunson's last 5 games with his season average."),
        ],
    )
    assert rows[0]["proposed_label"]["canonical_facts"][0]["value"] == 5
    for row in rows:
        assert not any(":p1" in ref for ref in row["proposed_label"]["canonical_evidence_ids"])
    assert rows[1]["proposed_label"]["canonical_facts"][0]["value"] == 4.2
    assert rows[2]["proposed_label"]["canonical_facts"][1]["value"] == round(22 / 6, 4)


def test_narrative_and_game_comparison_keep_postseason_candidates():
    rows, _ = labels.review_cases(
        mixed_fixture(),
        [
            case("single_game_narrative-001", "How did the Knicks lose the lead against Boston?"),
            case("comparisons-007", "Compare the two Knicks games against Boston."),
        ],
    )
    for row in rows:
        assert "game:p1" in row["proposed_label"]["canonical_evidence_ids"]
        assert row["proposed_label"]["disposition"] == "clarify"


def test_all_star_boundary_excludes_postseason_but_explicit_dates_keep_it():
    payload = mixed_fixture()
    payload["data"]["games"][0]["game_date"] = "2026-03-01"
    payload["data"]["games"][-1]["game_date"] = "2026-03-02"
    rows, _ = labels.review_cases(
        payload,
        [
            case("date_range_last_n-005", "What was their record after the All-Star break?"),
            case("date_range_last_n-009", "How many games between March 1 and March 15?"),
        ],
    )
    assert rows[0]["proposed_label"]["canonical_facts"][0]["value"] == 1
    assert rows[1]["proposed_label"]["canonical_facts"][0]["value"] == 2


def test_approved_bundle_statistics_and_narrative_preservation():
    import gzip
    import json

    root = Path(__file__).resolve().parents[2]
    payload = json.loads(
        gzip.decompress(
            (root / "release-artifacts/2025-26/reliability-approved-20260928.json.gz").read_bytes()
        )
    )
    cases = [
        json.loads(line)
        for line in (root / "apps/api/app/evaluation/questions.jsonl").read_text().splitlines()
    ]
    results, _ = labels.review_cases(payload, cases)
    indexed = {row["id"]: row["proposed_label"] for row in results}
    regular = [g for g in payload["data"]["games"] if g["season_type"] == "regular"]
    ids = {g["nba_game_id"] for g in regular}
    assert [f["value"] for f in indexed["exact_statistics-001"]["canonical_facts"]] == [82, 53, 29]
    for case_id in (
        "exact_statistics-018",
        "date_range_last_n-008",
        "aliases_typos-004",
        "comparisons-009",
        "comparisons-011",
    ):
        for fact in indexed[case_id]["canonical_facts"]:
            assert all(ref.split(":")[1] in ids for ref in fact["canonical_evidence_ids"])
    post_break = {g["nba_game_id"] for g in regular if g["game_date"] > "2026-02-15"}
    bridges = next(
        p["nba_player_id"] for p in payload["data"]["players"] if p["full_name"] == "Mikal Bridges"
    )
    after = [
        r
        for r in payload["data"]["player_game_stats"]
        if r["nba_game_id"] in post_break
        and r["nba_player_id"] == bridges
        and r["team_id"] == "NYK"
        and float(r["minutes"] or 0) > 0
    ]
    fact = indexed["comparisons-011"]["canonical_facts"][1]
    assert fact["denominator"] == len(after)
    assert fact["numerator"] == sum(r["points"] for r in after)


def test_new_pending_proposal_keeps_semantic_identity_and_verified_subjects():
    import json

    reviewed, _ = labels.review_cases(
        mixed_fixture(), [case("exact_statistics-001", "What was the Knicks record this season?")]
    )
    previous = {
        "candidate": "historical",
        "owner_approval": None,
        "frozen": False,
        "cases": [
            {
                "id": reviewed[0]["id"],
                "question": reviewed[0]["question"],
                "original_semantic_member": True,
                "semantic_targets": [],
                "semantic_status": "pending",
                "owner_approved": False,
                "proposed_expectation": {"disposition": "answer", "canonical_facts": []},
            }
        ],
    }
    before = json.dumps(previous, sort_keys=True)
    proposal, summary = labels.pending_proposal(previous, reviewed, "new-digest", mixed_fixture())
    stored = proposal["cases"][0]
    assert stored["proposed_expectation"]["canonical_facts"][0]["subject"] == "team:NYK"
    assert stored["semantic_targets"] == []
    assert stored["original_semantic_member"] is True
    assert proposal["owner_approval"] is None and proposal["frozen"] is False
    assert proposal["candidate"] is None
    assert summary["semantic_case_count"] == 1
    assert not summary["changes"][0]["disposition_requires_adjudication"]
    assert json.dumps(previous, sort_keys=True) == before


def test_numeric_average_keeps_exact_fraction_for_review():
    rows, _ = labels.review_cases(fixture(), [case("exact_statistics-003", "Average points?")])
    fact = rows[0]["proposed_label"]["canonical_facts"][0]
    assert fact["value"] == 14
    assert fact["numerator"] == 98
    assert fact["denominator"] == 7
