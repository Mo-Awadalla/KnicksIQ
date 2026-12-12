CREATE SCHEMA IF NOT EXISTS radar;

CREATE TABLE IF NOT EXISTS radar.game_stats (
    season text NOT NULL,
    game_id text NOT NULL,
    game_date date NOT NULL,
    phase text NOT NULL CHECK (phase IN ('regular', 'playoffs')),
    entity_type text NOT NULL CHECK (entity_type IN ('player', 'team')),
    entity_id text NOT NULL,
    team_id text NOT NULL,
    opponent_team_id text NOT NULL CHECK (team_id <> opponent_team_id),
    minutes double precision NOT NULL CHECK (minutes > 0),
    points smallint NOT NULL, fga smallint NOT NULL, fgm smallint NOT NULL,
    fg3a smallint NOT NULL, fg3m smallint NOT NULL, fta smallint NOT NULL,
    ftm smallint NOT NULL, oreb smallint NOT NULL, dreb smallint NOT NULL,
    ast smallint NOT NULL, tov smallint NOT NULL, stl smallint NOT NULL,
    blk smallint NOT NULL, pf smallint NOT NULL,
    PRIMARY KEY (season, game_id, entity_type, entity_id),
    CHECK (fg3m <= fg3a AND fg3a <= fga AND fgm <= fga AND ftm <= fta)
);
CREATE INDEX IF NOT EXISTS radar_team_date ON radar.game_stats(season, team_id, game_date);
CREATE INDEX IF NOT EXISTS radar_entity_date ON radar.game_stats(season, entity_id, game_date);
CREATE INDEX IF NOT EXISTS radar_opponent_date ON radar.game_stats(season, opponent_team_id, game_date);

CREATE TABLE IF NOT EXISTS radar.knicks_matchups (
    season text NOT NULL, game_id text NOT NULL, team_id text NOT NULL,
    person_id text NOT NULL, matchup_person_id text NOT NULL,
    seconds double precision NOT NULL, partial_possessions double precision NOT NULL,
    points smallint NOT NULL, fga smallint NOT NULL, fgm smallint NOT NULL,
    fg3a smallint NOT NULL, fg3m smallint NOT NULL, ast smallint NOT NULL, tov smallint NOT NULL,
    PRIMARY KEY (season, game_id, team_id, person_id, matchup_person_id)
);
CREATE TABLE IF NOT EXISTS radar.knicks_pbp (
    season text NOT NULL, game_id text NOT NULL, action_number integer NOT NULL,
    period smallint NOT NULL, clock text NOT NULL, team_id text, person_id text NOT NULL,
    action_type text NOT NULL, description text NOT NULL,
    home_score smallint NOT NULL, away_score smallint NOT NULL,
    PRIMARY KEY (season, game_id, action_number)
);
CREATE TABLE IF NOT EXISTS radar.embedding_models (
    season text NOT NULL, side text NOT NULL CHECK (side IN ('player','offense','defense')),
    generation text NOT NULL, collection text NOT NULL, archive_version text,
    model jsonb NOT NULL, metadata jsonb NOT NULL,
    PRIMARY KEY (season, side)
);
