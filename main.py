import csv
import datetime
import io
import itertools
import os
import re
import warnings
from functools import partial
from typing import Final

import pandas as pd
import psycopg
from psycopg.rows import TupleRow
from tqdm import tqdm

warnings.simplefilter(action="ignore", category=UserWarning)

POSTGRES_HOST: Final = os.environ.get("POSTGRES_HOST", "localhost")
POSTGRES_PORT: Final = int(os.environ.get("POSTGRES_PORT", "5432"))
POSTGRES_PASSWORD: Final = os.environ.get("POSTGRES_PASSWORD", "postgres")
POSTGRES_USER: Final = os.environ.get("POSTGRES_PASSWORD", "postgres")

# https://regex101.com/r/wYAuW3/1
POSTPONED_MULTIPLE = re.compile(r"^([\d]{8})(?:;(\s?[\d]{8}))*$")

# https://regex101.com/r/I4ZaOc/1
POSTPONED_IN_OTHER_LOCATION = re.compile(r"^([\d]{8}) in .*$")

POSTPONED_RANDOM_BULLSHIT = re.compile(r"^.*;\s?([\d]{8})$")


def get_game_id(
    row: pd.Series,
    *,
    with_date: int | str | None = None,
    with_double_header: int | None = None,
    with_home_team: str | None = None,
) -> str:
    if with_date is None:
        with_date = row["date"].strftime("%Y%m%d")
    if with_double_header is None:
        with_double_header = row["double_header"]
    if with_home_team is None:
        with_home_team = row["home_team"]
    return f"{with_home_team}{with_date}{with_double_header}"


def get_dates_from_postponed(postponed: str | None) -> tuple[int, ...] | None:
    if postponed is None or (isinstance(postponed, float)):
        return None
    elif postponed.isnumeric():
        return (int(postponed),)
    elif (match := POSTPONED_MULTIPLE.match(postponed)) is not None:  # noqa: SIM114
        return tuple(int(m) for m in match.groups())
    elif (match := POSTPONED_RANDOM_BULLSHIT.match(postponed)) is not None:  # noqa: SIM114
        return tuple(int(m) for m in match.groups())
    elif (match := POSTPONED_IN_OTHER_LOCATION.match(postponed)) is not None:
        return tuple(int(m) for m in match.groups())
    else:
        return None


def get_game_info_from_id(game_id: str, *, cur: psycopg.Cursor) -> TupleRow | None:
    cur.execute(t"""
    SELECT home_team_id, away_team_id, home_score_ct, away_score_ct
    FROM retrosheet.game
    WHERE game_id={game_id}
    LIMIT 1
    """)
    return cur.fetchone()


def get_winning_team(row: pd.Series, *, cur: psycopg.Cursor) -> str | None:
    guessed_game_id = get_game_id(row)

    res = get_game_info_from_id(guessed_game_id, cur=cur)

    if res is None:
        # If the game was postponed before the first pitch or a rescheduled game happens that day
        # , the game ID won't be from the scheduled
        # If it's the originally scheduled game, then try double header numbers.
        # If it's rescheduled,
        # there are a couple of formats this can be in:
        # - date1;date2
        # - date in X
        # - bullshit; date
        # - something else (the game was not played)
        # The teams can also switch home and visiting :/
        dates = get_dates_from_postponed(row["makeup_dates"])
        if dates is None:
            for dh_n in (2, 1, 0):
                guessed_game_id = get_game_id(row, with_double_header=dh_n)

                res = get_game_info_from_id(guessed_game_id, cur=cur)
                if res is not None:
                    break
        else:
            ht = row["home_team"]
            vt = row["visiting_team"]
            for d, dh_n, home_team in itertools.product(dates, (0, 1, 2), (ht, vt)):
                guessed_game_id = get_game_id(
                    row, with_date=d, with_double_header=dh_n, with_home_team=home_team
                )

                res = get_game_info_from_id(guessed_game_id, cur=cur)
                if res is not None:
                    break

    if res is None:
        return None

    home_team, away_team, home_score, away_score = res

    if home_score > away_score:
        return home_team
    return away_team


type StreakListType = list[tuple[int, str, datetime.date, datetime.date, bool]]


def get_schedule_best_streak(
    schedule: pd.DataFrame, *, cur: psycopg.Cursor, ignore_one_game_series: bool = False
) -> StreakListType:
    schedule["game_id"] = schedule.apply(get_game_id, axis=1)
    schedule = schedule.sort_values(by=["date"])
    schedule["winner"] = schedule.apply(partial(get_winning_team, cur=cur), axis=1)

    min_game_streak = 1 if ignore_one_game_series else 0

    teams = schedule["winner"].unique()
    streaks: StreakListType = []
    for team in teams:
        if not isinstance(team, str):
            continue

        away_games = schedule[schedule["visiting_team"] == team][
            ["visiting_team_game_number", "winner", "home_team", "date"]
        ].rename(columns={"visiting_team_game_number": "game_number", "home_team": "op"})
        home_games = schedule[schedule["home_team"] == team][
            ["home_team_game_number", "winner", "visiting_team", "date"]
        ].rename(columns={"home_team_game_number": "game_number", "visiting_team": "op"})

        away_games["home"] = False
        home_games["home"] = True

        games_normed = pd.concat((away_games, home_games)).sort_values(by=["game_number"])
        games_normed["is_winner"] = games_normed["winner"] == team
        won_or_tied_series: list[tuple[bool, datetime.date, bool]] = []

        # A series is some number of games against the same opponent in the same location
        # NOTE: This is using itertools' groupby because it's lazy, which is what we want
        for (_op, _at_home), g in itertools.groupby(
            (row for _, row in games_normed.iterrows()), key=lambda r: (r["op"], r["home"])
        ):
            g = list(g)
            if len(g) > min_game_streak:
                win_count = sum(r["is_winner"] for r in g)
                won_or_tied_series.append(
                    (
                        win_count >= len(g) / 2,
                        min(r["date"] for r in g),
                        1 in (r["game_number"] for r in g),
                    )
                )

        for won_or_tied, g in itertools.groupby(won_or_tied_series, key=lambda e: e[0]):
            if won_or_tied:
                g = list(g)
                streak_len = len(g)
                streaks.append(
                    (
                        streak_len,
                        team,
                        min(r[1] for r in g),
                        max(r[1] for r in g),
                        any(r[2] for r in g),
                    )
                )

    return streaks


def main():
    streaks: StreakListType = []

    with (
        psycopg.connect(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
        ) as conn,
        conn.cursor() as cur,
    ):
        for year in tqdm(range(1910, 2026)):
            schedule = pd.read_sql_query(
                f"""
select
    s.date,
    s.double_header,
    s.home_team,
    s.home_team_game_number ,
    s.visiting_team ,
    s.visiting_team_game_number,
    s.makeup_dates
from
    retrosheet.schedule as s
WHERE
extract(year from s.date) = {year}
    """,  # noqa: S608
                con=conn,
            )

            if len(schedule) > 0:
                streaks.extend(
                    get_schedule_best_streak(schedule, cur=cur, ignore_one_game_series=True)
                )

    streaks.sort()
    sio = io.StringIO()
    writer = csv.writer(sio)
    writer.writerow(("Length", "Team Abbrev", "Start Date", "Last Date", "Start of Season"))
    writer.writerows(
        (s[0], s[1], s[2].strftime("%Y-%m-%d"), s[3].strftime("%Y-%m-%d"), s[4])
        for s in reversed(streaks)
    )
    sio.seek(0)
    print(sio.getvalue())


if __name__ == "__main__":
    main()
