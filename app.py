from __future__ import annotations

import json
import os
import re
import secrets
import unicodedata
from copy import deepcopy
from datetime import date, datetime, timezone
from hmac import compare_digest
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from flask import Flask, jsonify, render_template, request, session
from openpyxl import load_workbook

try:
    import psycopg
    from psycopg.types.json import Jsonb
except ImportError:  # Local file-backed mode does not need Postgres installed.
    psycopg = None
    Jsonb = None


BASE_DIR = Path(__file__).resolve().parent
WORKBOOK_PATH = BASE_DIR / "fantatour2026.xlsx"
POINT_SCALE_WORKBOOKS = {
    ("tour-de-france", 2026): BASE_DIR / "fantatour2026.xlsx",
    ("giro-d-italia", 2026): BASE_DIR / "fantagiro2026.xlsx",
    ("vuelta-a-espana", 2025): BASE_DIR / "fantavuelta2025.xlsx",
}
POINT_SCALE_FALLBACKS = {
    "tour-de-france": BASE_DIR / "fantatour2026.xlsx",
    "giro-d-italia": BASE_DIR / "fantagiro2026.xlsx",
    "vuelta-a-espana": BASE_DIR / "fantavuelta2025.xlsx",
}
DATA_DIR = BASE_DIR / "data"
STATE_PATH = DATA_DIR / "fantasy_state.json"
TOURS_DIR = DATA_DIR / "tours"
HISTORY_DIR = DATA_DIR / "history_sources"
ALBO_CACHE_PATH = DATA_DIR / "albo_doro.json"
DATABASE_URL = os.environ.get("DATABASE_URL")
ADMIN_PASSWORD = os.environ.get("FANTACYCLING_ADMIN_PASSWORD", "fantacycling")
DEFAULT_TARGET_RIDERS = 14
DEFAULT_STARTERS_PER_STAGE = 9
DEFAULT_CAPTAIN_LIMIT = 3
LEGACY_CAPTAIN_LIMIT = 5
CAPTAIN_LIMIT_THREE_FROM_YEAR = 2024
DEFAULT_TEAM_BUDGET = 250
APP_TIMEZONE = ZoneInfo(os.environ.get("FANTACYCLING_TIMEZONE", "Europe/Rome"))
GENERAL_CLASSIFICATIONS_STAGE_ID = "22"
ALBO_CACHE: dict | None = None
POINT_RULE_CACHE: dict[str, list[dict]] = {}
DB_INITIALIZED = False

TEAM_COLUMNS = list(range(2, 22, 2))
STAGE_COLUMNS = list(range(4, 25))
CLASSIFICATION_CODES = {"G", "GN", "B", "BN", "P", "PN", "V", "VN", "COMB", "R", "RN", "A", "AN", "C", "CN"}
CLASSIFICATION_PREFIXES = ("GEN", "BI", "PO", "VE", "AZ", "CI")
SCORING_SOURCE_TYPE_ORDER = {"complementary": 0, "stage": 1, "jersey": 2, "comb": 3, "rit": 4, "manual": 5}
JERSEY_CODE_PAIRS = {"GN": "G", "PN": "P", "VN": "V", "BN": "B"}
JERSEY_CODE_ALTERNATES = {
    **JERSEY_CODE_PAIRS,
    **{current: new for new, current in JERSEY_CODE_PAIRS.items()},
}
RACE_SLUGS = {
    "tour-de-france": "Tour de France",
    "giro-d-italia": "Giro d'Italia",
    "vuelta-a-espana": "Vuelta a Espana",
}

app = Flask(__name__)
app.secret_key = os.environ.get("FANTACYCLING_SECRET_KEY", secrets.token_hex(32))


def normalize_name(value: object) -> str:
    text = "" if value is None else str(value).strip().upper()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text)


def slugify(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^a-z0-9]+", "-", normalized.lower()).strip("-")
    return slug or f"id-{uuid4().hex[:8]}"


def tour_id_for(race_slug: str, year: int | str) -> str:
    return f"{slugify(race_slug)}-{int(year)}"


def race_title(race_slug: str) -> str:
    return {"tour-de-france": "FantaTour", "giro-d-italia": "FantaGiro", "vuelta-a-espana": "FantaVuelta"}.get(race_slug, "FantaTour")


def tour_path(tour_id: str) -> Path:
    return TOURS_DIR / f"{slugify(tour_id)}.json"


def default_captain_limit_for_year(year: int | str | None) -> int:
    try:
        numeric_year = int(year or datetime.now().year)
    except (TypeError, ValueError):
        numeric_year = datetime.now().year
    return DEFAULT_CAPTAIN_LIMIT if numeric_year >= CAPTAIN_LIMIT_THREE_FROM_YEAR else LEGACY_CAPTAIN_LIMIT


def postgres_enabled() -> bool:
    return bool(DATABASE_URL)


def require_postgres_driver() -> None:
    if psycopg is None or Jsonb is None:
        raise RuntimeError("DATABASE_URL is set, but psycopg is not installed. Run `pip install psycopg[binary]`.")


def init_postgres() -> None:
    global DB_INITIALIZED
    if not postgres_enabled() or DB_INITIALIZED:
        return
    require_postgres_driver()
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                create table if not exists fantacycling_state (
                    key text primary key,
                    payload jsonb not null,
                    updated_at timestamptz not null default now()
                )
                """
            )
            cursor.execute(
                """
                create table if not exists fantacycling_tours (
                    tour_id text primary key,
                    payload jsonb not null,
                    updated_at timestamptz not null default now()
                )
                """
            )
    DB_INITIALIZED = True


def decode_json_payload(payload: object) -> dict:
    if isinstance(payload, str):
        return json.loads(payload)
    return deepcopy(payload)


def load_current_state_from_postgres() -> dict | None:
    init_postgres()
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute("select payload from fantacycling_state where key = %s", ("current",))
            row = cursor.fetchone()
    return decode_json_payload(row[0]) if row else None


def load_tour_from_postgres(tour_id: str) -> dict | None:
    init_postgres()
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute("select payload from fantacycling_tours where tour_id = %s", (tour_id,))
            row = cursor.fetchone()
    return decode_json_payload(row[0]) if row else None


def save_tour_to_postgres(state: dict) -> None:
    init_postgres()
    state = migrate_state(state)
    tour_id = state["meta"]["tour_id"]
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                insert into fantacycling_tours (tour_id, payload, updated_at)
                values (%s, %s, now())
                on conflict (tour_id) do update
                set payload = excluded.payload, updated_at = now()
                """,
                (tour_id, Jsonb(state)),
            )


def save_current_state_to_postgres(state: dict) -> None:
    init_postgres()
    state = migrate_state(state)
    save_tour_to_postgres(state)
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """
                insert into fantacycling_state (key, payload, updated_at)
                values ('current', %s, now())
                on conflict (key) do update
                set payload = excluded.payload, updated_at = now()
                """,
                (Jsonb(state),),
            )


def delete_tour_from_postgres(tour_id: str) -> None:
    init_postgres()
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute("delete from fantacycling_tours where tour_id = %s", (tour_id,))


def list_tour_states_from_postgres() -> list[dict]:
    init_postgres()
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute("select payload from fantacycling_tours")
            rows = cursor.fetchall()
    return [migrate_state(decode_json_payload(row[0])) for row in rows]


def postgres_tour_count() -> int:
    init_postgres()
    with psycopg.connect(DATABASE_URL) as connection:
        with connection.cursor() as cursor:
            cursor.execute("select count(*) from fantacycling_tours")
            row = cursor.fetchone()
    return int(row[0] or 0)


def cell_color(cell, fallback: str) -> str:
    color = cell.fill.fgColor
    if color and color.type == "rgb" and color.rgb:
        return "#" + color.rgb[-6:]
    return fallback


def as_iso(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat(timespec="minutes")
    return None


def read_point_rules(workbook) -> list[dict]:
    sheet = workbook["punteggi"]
    rules: list[dict] = []
    for row in range(1, sheet.max_row + 1):
        code = sheet.cell(row, 1).value
        points = sheet.cell(row, 2).value
        if code is None or points is None:
            continue
        try:
            numeric = float(points)
        except (TypeError, ValueError):
            continue
        rules.append({"code": str(code).strip(), "points": numeric})
    return rules


def point_scale_path(race_slug: str, year: int | str | None = None) -> Path | None:
    if year is not None:
        path = POINT_SCALE_WORKBOOKS.get((race_slug, int(year)))
        if path and path.exists():
            return path
    path = POINT_SCALE_FALLBACKS.get(race_slug)
    return path if path and path.exists() else None


def point_scale_source(race_slug: str, year: int | str | None = None) -> str | None:
    path = point_scale_path(race_slug, year)
    return path.name if path else None


def load_point_rules_for(race_slug: str, year: int | str | None = None) -> list[dict]:
    path = point_scale_path(race_slug, year)
    if not path:
        return []
    cache_key = str(path.resolve())
    if cache_key in POINT_RULE_CACHE:
        return deepcopy(POINT_RULE_CACHE[cache_key])
    workbook = load_workbook(path, data_only=True)
    rules = read_point_rules(workbook)
    POINT_RULE_CACHE[cache_key] = rules
    return deepcopy(rules)


def read_stages(workbook) -> list[dict]:
    sheet = workbook["FORMAZIONE"]
    stages: list[dict] = []
    for col in STAGE_COLUMNS:
        number = sheet.cell(10, col).value
        if not isinstance(number, (int, float)):
            continue
        start = sheet.cell(2, col).value
        stages.append(
            {
                "id": int(number),
                "name": f"Stage {int(number)}",
                "start_time": as_iso(start),
                "end_time": None,
                "source_url": "",
                "locked": False,
            }
        )
    return stages


def read_lineups(workbook) -> dict:
    sheet = workbook["FORMAZIONE"]
    stages_by_col = {}
    for col in STAGE_COLUMNS:
        number = sheet.cell(10, col).value
        if isinstance(number, (int, float)):
            stages_by_col[col] = str(int(number))

    lineups: dict[str, dict[str, dict[str, str]]] = {}
    current_owner = None
    for row in range(11, sheet.max_row + 1):
        owner = sheet.cell(row, 1).value
        if owner:
            current_owner = str(owner).strip()
        rider = normalize_name(sheet.cell(row, 2).value)
        if not current_owner or not rider or rider == "FORMAZIONE CORRETTA":
            continue
        owner_id = slugify(current_owner)
        lineups.setdefault(owner_id, {})
        for col, stage_id in stages_by_col.items():
            raw = sheet.cell(row, col).value
            if raw in (None, ""):
                status = ""
            elif isinstance(raw, (int, float)):
                status = str(int(raw))
            else:
                status = str(raw).strip().upper()
            if status:
                lineups[owner_id].setdefault(stage_id, {})[rider] = status
    return lineups


def read_rider_totals(workbook) -> dict[str, float]:
    sheet = workbook["LISTONE"]
    totals = {}
    for row in range(5, sheet.max_row + 1):
        rider = normalize_name(sheet.cell(row, 3).value)
        points = sheet.cell(row, 27).value
        if rider and isinstance(points, (int, float)):
            totals[rider] = float(points)
    return totals


def read_results(workbook) -> dict[str, dict[str, list[str]]]:
    sheet = workbook["basedati"]
    results: dict[str, dict[str, list[str]]] = {}
    for row in range(2, sheet.max_row + 1):
        rider = normalize_name(sheet.cell(row, 1).value)
        stage = sheet.cell(row, 2).value
        code = sheet.cell(row, 4).value
        if not rider or code in (None, ""):
            continue
        stage_id = "GEN" if str(stage).upper() == "GEN" else str(int(stage)) if isinstance(stage, (int, float)) else str(stage)
        results.setdefault(stage_id, {}).setdefault(rider, []).append(str(code).strip().upper())
    return results


def synthetic_points_code(points: object) -> str | None:
    if not isinstance(points, (int, float)):
        return None
    value = float(points)
    if value.is_integer():
        return f"PTS{int(value)}"
    return "PTS" + str(value).replace("-", "M").replace(".", "_")


def read_historical_results(workbook, prefer_assigned_points: bool = False) -> tuple[dict[str, dict[str, list[str]]], dict[str, dict[str, str]], list[dict]]:
    if "basedati" not in workbook.sheetnames:
        return {}, {}, []
    sheet = workbook["basedati"]
    results: dict[str, dict[str, list[str]]] = {}
    comments: dict[str, dict[str, str]] = {}
    inferred_rules: dict[str, float] = {}
    for row in range(2, sheet.max_row + 1):
        rider = normalize_name(sheet.cell(row, 1).value)
        stage = sheet.cell(row, 2).value
        if not rider or stage in (None, ""):
            continue
        raw_code = None if prefer_assigned_points else sheet.cell(row, 4).value
        row_points = sheet.cell(row, 5).value
        if raw_code in (None, ""):
            raw_code = synthetic_points_code(sheet.cell(row, 3).value)
            row_points = sheet.cell(row, 3).value
        if raw_code in (None, ""):
            continue
        code = str(raw_code).strip().upper()
        if isinstance(row_points, (int, float)) and code.startswith("PTS"):
            inferred_rules.setdefault(code, float(row_points))
        stage_id = "22" if str(stage).upper() == "GEN" else str(int(stage)) if isinstance(stage, (int, float)) else str(stage)
        results.setdefault(stage_id, {}).setdefault(rider, []).append(code)
        comment = sheet.cell(row, 6).value
        if comment not in (None, ""):
            existing = comments.setdefault(stage_id, {}).get(rider, "")
            addition = str(comment).strip()
            comments[stage_id][rider] = "; ".join(part for part in [existing, addition] if part)
    return results, comments, [{"code": code, "points": points} for code, points in sorted(inferred_rules.items())]


def read_historical_stages(workbook, results: dict[str, dict[str, list[str]]]) -> list[dict]:
    if "FORMAZIONE" in workbook.sheetnames:
        return read_stages(workbook)
    numeric_stage_ids = sorted(int(stage) for stage in results if str(stage).isdigit() and str(stage) != GENERAL_CLASSIFICATIONS_STAGE_ID)
    return [
        {
            "id": stage_id,
            "name": f"Stage {stage_id}",
            "start_time": None,
            "end_time": None,
            "source_url": "",
            "locked": False,
        }
        for stage_id in numeric_stage_ids
    ]


def historical_state_from_workbook(edition: dict, workbook_path: Path, source_url: str | None = None) -> dict:
    workbook = load_workbook(workbook_path, data_only=True)
    has_formations = "FORMAZIONE" in workbook.sheetnames
    results, result_comments, inferred_rules = read_historical_results(workbook, prefer_assigned_points=not has_formations)
    teams, rider_totals = historical_rosters_from_squadre(workbook_path) if "squadre" in workbook.sheetnames else ([], {})
    standings = standings_from_squadre(workbook_path) if "squadre" in workbook.sheetnames else edition.get("standings", [])
    if not has_formations and inferred_rules:
        rules = inferred_rules
    else:
        rules = read_point_rules(workbook) if "punteggi" in workbook.sheetnames else inferred_rules or load_point_rules_for(edition["race_slug"], edition["year"])
    lineups = read_lineups(workbook) if has_formations else {}
    return migrate_state(
        {
            "meta": {
                "state_version": 2,
                "tour_id": edition["id"],
                "title": race_title(edition["race_slug"]),
                "race_slug": edition["race_slug"],
                "race_name": edition["race_name"],
                "year": edition["year"],
                "historical": True,
                "source_url": source_url or "",
                "source_workbook": workbook_path.name,
            },
            "settings": {
                "team_budget": DEFAULT_TEAM_BUDGET,
                "target_riders_per_team": DEFAULT_TARGET_RIDERS,
                "starters_per_stage": DEFAULT_STARTERS_PER_STAGE,
                "captain_limit": default_captain_limit_for_year(edition["year"]),
            },
            "teams": teams,
            "auction_entries": [],
            "stages": read_historical_stages(workbook, results),
            "point_rules": rules,
            "lineups": lineups,
            "results": results,
            "result_comments": result_comments,
            "scoring_order": {},
            "scoring_source_order": {},
            "rider_seed_totals": rider_totals,
            "final_standings": standings,
        }
    )


def read_teams(workbook) -> list[dict]:
    sheet = workbook["ASTA"]
    fallback_colors = [
        "#F1C232",
        "#6D9EEB",
        "#6AA84F",
        "#E69138",
        "#CC4125",
        "#9B4B07",
        "#D5A6BD",
        "#38761D",
        "#3D85C6",
        "#E06666",
    ]
    teams: list[dict] = []
    for index, col in enumerate(TEAM_COLUMNS):
        owner = sheet.cell(3, col).value
        if not owner:
            continue
        owner_name = str(owner).strip()
        team = {
            "id": slugify(owner_name),
            "name": owner_name,
            "color": cell_color(sheet.cell(4, col), fallback_colors[index % len(fallback_colors)]),
            "budget": 250,
            "riders": [],
        }
        for row in range(4, sheet.max_row + 1):
            rider = normalize_name(sheet.cell(row, col).value)
            price = sheet.cell(row, col + 1).value
            if not rider:
                continue
            if rider == "0":
                continue
            team["riders"].append(
                {
                    "id": f"{team['id']}-{slugify(rider)}",
                    "name": rider,
                    "price": float(price) if isinstance(price, (int, float)) else 0,
                }
            )
        teams.append(team)
    return teams


def race_slug_from_label(label: str) -> str | None:
    text = label.lower()
    if "giro" in text:
        return "giro-d-italia"
    if "tour" in text:
        return "tour-de-france"
    if "vuelta" in text:
        return "vuelta-a-espana"
    return None


def parse_year(label: str) -> int | None:
    match = re.search(r"(20\d{2})", label)
    return int(match.group(1)) if match else None


def read_albo_links() -> list[dict]:
    workbook = load_workbook(WORKBOOK_PATH, data_only=False)
    sheet = workbook["ALBODORO"]
    links = []
    for row in sheet.iter_rows():
        for cell in row:
            value = cell.value
            target = cell.hyperlink.target if cell.hyperlink else None
            label = None
            if isinstance(value, str):
                match = re.match(r'=HYPERLINK\("([^"]+)","([^"]+)"\)', value)
                if match:
                    target, label = match.group(1), match.group(2)
                elif target:
                    label = value
            if not target or not label:
                continue
            race_slug = race_slug_from_label(label)
            year = parse_year(label)
            if race_slug and year:
                links.append({"label": label, "race_slug": race_slug, "year": year, "url": target})
    return links


def albo_edition_from_tour_state(state: dict) -> dict | None:
    summary = tour_summary(state)
    teams = compute_scores(state).get("teams", [])
    if not teams:
        return None
    return {
        "id": summary["id"],
        "label": summary["label"],
        "race_slug": summary["race_slug"],
        "race_name": summary["race_name"],
        "year": summary["year"],
        "standings": [
            {"rank": index + 1, "team": team["name"], "points": float(team.get("points") or 0)}
            for index, team in enumerate(teams)
        ],
    }


def medal_table_from_editions(editions: list[dict]) -> list[dict]:
    rows: dict[str, dict] = {}
    for edition in editions:
        seen_in_edition = set()
        for standing in edition.get("standings", []):
            team = str(standing.get("team") or "").strip()
            if not team:
                continue
            key = team.lower()
            row = rows.setdefault(key, {"name": team, "played": 0, "first": 0, "second": 0, "third": 0})
            if key not in seen_in_edition:
                row["played"] += 1
                seen_in_edition.add(key)
            rank = int(standing.get("rank") or 0)
            if rank == 1:
                row["first"] += 1
            elif rank == 2:
                row["second"] += 1
            elif rank == 3:
                row["third"] += 1
    return sorted(
        rows.values(),
        key=lambda row: (-row["first"], -row["second"], -row["third"], -row["played"], row["name"].lower()),
    )


def merge_saved_tours_into_albo(albo: dict) -> dict:
    merged = deepcopy(albo)
    editions = list(merged.get("editions", []))
    seen_ids = {edition.get("id") for edition in editions}
    for state in saved_tour_states():
        edition = albo_edition_from_tour_state(state)
        if not edition or edition["id"] in seen_ids:
            continue
        editions.append(edition)
        seen_ids.add(edition["id"])
    merged["editions"] = editions
    merged["medal_table"] = medal_table_from_editions(editions)
    return merged


def read_albo_doro() -> dict:
    global ALBO_CACHE
    if ALBO_CACHE is not None:
        return merge_saved_tours_into_albo(ALBO_CACHE)
    if ALBO_CACHE_PATH.exists() and ALBO_CACHE_PATH.stat().st_mtime >= WORKBOOK_PATH.stat().st_mtime:
        try:
            ALBO_CACHE = json.loads(ALBO_CACHE_PATH.read_text())
            return merge_saved_tours_into_albo(ALBO_CACHE)
        except (OSError, json.JSONDecodeError):
            pass
    workbook = load_workbook(WORKBOOK_PATH, data_only=True)
    sheet = workbook["ALBODORO"]
    editions = []
    row = 1
    while row <= sheet.max_row:
        label = sheet.cell(row, 33).value
        if not isinstance(label, str) or not parse_year(label):
            row += 1
            continue
        start = row
        row += 1
        while row <= sheet.max_row and not sheet.cell(row, 33).value:
            row += 1
        end = row - 1
        standings = []
        for col in range(34, 46):
            names = []
            for r in range(start, end + 1):
                value = sheet.cell(r, col).value
                if value not in (None, ""):
                    names.append(str(value).strip())
            if names:
                standings.append({"rank": col - 33, "team": " / ".join(names)})
        race_slug = race_slug_from_label(label)
        year = parse_year(label)
        if race_slug and year and standings:
            editions.append(
                {
                    "id": tour_id_for(race_slug, year),
                    "label": label,
                    "race_slug": race_slug,
                    "race_name": RACE_SLUGS.get(race_slug, race_slug),
                    "year": year,
                    "standings": standings,
                }
            )

    medal_table = []
    for r in range(20, sheet.max_row + 1):
        name = sheet.cell(r, 1).value
        if name in (None, ""):
            continue
        played = sheet.cell(r, 2).value
        first = sheet.cell(r, 3).value
        second = sheet.cell(r, 4).value
        third = sheet.cell(r, 5).value
        if isinstance(played, (int, float)):
            medal_table.append(
                {
                    "name": str(name),
                    "played": int(played or 0),
                    "first": int(first or 0),
                    "second": int(second or 0),
                    "third": int(third or 0),
                }
            )
    ALBO_CACHE = {"editions": editions, "medal_table": medal_table, "links": read_albo_links()}
    DATA_DIR.mkdir(exist_ok=True)
    ALBO_CACHE_PATH.write_text(json.dumps(ALBO_CACHE, indent=2, ensure_ascii=False))
    return merge_saved_tours_into_albo(ALBO_CACHE)


def historical_state_from_albo(edition: dict, source_url: str | None = None) -> dict:
    standings = edition.get("standings", [])
    teams = edition.get("teams") or [
        {
            "id": slugify(row["team"]),
            "name": row["team"],
            "color": "#3D85C6",
            "budget": DEFAULT_TEAM_BUDGET,
            "riders": [],
        }
        for row in standings
    ]
    return migrate_state(
        {
            "meta": {
                "state_version": 2,
                "tour_id": edition["id"],
                "title": race_title(edition["race_slug"]),
                "race_slug": edition["race_slug"],
                "race_name": edition["race_name"],
                "year": edition["year"],
                "historical": True,
                "source_url": source_url or "",
            },
            "settings": {
                "team_budget": DEFAULT_TEAM_BUDGET,
                "target_riders_per_team": DEFAULT_TARGET_RIDERS,
                "starters_per_stage": DEFAULT_STARTERS_PER_STAGE,
                "captain_limit": default_captain_limit_for_year(edition["year"]),
            },
            "teams": teams,
            "auction_entries": [],
            "stages": [],
            "point_rules": load_point_rules_for(edition["race_slug"], edition["year"]),
            "lineups": {},
            "results": {},
            "result_comments": {},
            "scoring_order": {},
            "rider_seed_totals": edition.get("rider_seed_totals", {}),
            "final_standings": standings,
        }
    )


def history_export_url(url: str) -> str | None:
    parsed = urlparse(url)
    match = re.search(r"/spreadsheets/(?:u/\d+/)?d/([^/]+)", parsed.path)
    if match:
        return f"https://docs.google.com/spreadsheets/d/{match.group(1)}/export?format=xlsx"
    match = re.search(r"/file/d/([^/]+)", parsed.path)
    if match:
        return f"https://drive.google.com/uc?export=download&id={match.group(1)}"
    qs_id = parse_qs(parsed.query).get("id", [None])[0]
    if qs_id:
        return f"https://drive.google.com/uc?export=download&id={qs_id}"
    return None


def download_history_workbook(edition: dict, source_url: str) -> Path | None:
    export_url = history_export_url(source_url)
    if not export_url:
        return None
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    path = HISTORY_DIR / f"{edition['id']}.xlsx"
    if path.exists() and path.stat().st_size > 10000:
        return path
    response = requests.get(export_url, timeout=30)
    if response.status_code >= 400 or not response.content.startswith(b"PK"):
        return None
    path.write_bytes(response.content)
    return path


def standings_from_squadre(path: Path) -> list[dict]:
    workbook = load_workbook(path, data_only=True, read_only=True)
    if "squadre" not in workbook.sheetnames:
        return []
    sheet = workbook["squadre"]
    headers = [normalize_name(value).lower() for value in next(sheet.iter_rows(min_row=1, max_row=1, values_only=True))]
    owner_index = headers.index("owner") if "owner" in headers else 1
    points_index = headers.index("punti") if "punti" in headers else 3
    totals: dict[str, float] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        if len(row) <= max(owner_index, points_index):
            continue
        owner = row[owner_index]
        points_value = row[points_index]
        if not owner or not isinstance(points_value, (int, float)):
            continue
        owner_name = str(owner).strip()
        totals[owner_name] = totals.get(owner_name, 0.0) + float(points_value)
    standings = []
    for rank, (team, total) in enumerate(sorted(totals.items(), key=lambda item: item[1], reverse=True), start=1):
        standings.append({"rank": rank, "team": team, "points": total})
    return standings


def historical_rosters_from_squadre(path: Path) -> tuple[list[dict], dict[str, float]]:
    workbook = load_workbook(path, data_only=True, read_only=True)
    if "squadre" not in workbook.sheetnames:
        return [], {}
    sheet = workbook["squadre"]
    headers = [normalize_name(value).lower() for value in next(sheet.iter_rows(min_row=1, max_row=1, values_only=True))]
    owner_index = headers.index("owner") if "owner" in headers else 1
    rider_index = headers.index("corridore") if "corridore" in headers else 0
    price_index = headers.index("prezzo") if "prezzo" in headers else headers.index("valore") if "valore" in headers else 2
    points_index = headers.index("punti") if "punti" in headers else 3
    fallback_colors = [
        "#F1C232",
        "#6D9EEB",
        "#6AA84F",
        "#E69138",
        "#CC4125",
        "#9B4B07",
        "#D5A6BD",
        "#38761D",
        "#3D85C6",
        "#E06666",
    ]
    grouped: dict[str, dict] = {}
    rider_totals: dict[str, float] = {}
    for row in sheet.iter_rows(min_row=2, values_only=True):
        if len(row) <= max(owner_index, rider_index, price_index, points_index):
            continue
        rider = row[rider_index]
        owner = row[owner_index]
        price = row[price_index]
        points = row[points_index]
        if not rider or not owner:
            continue
        owner_name = str(owner).strip()
        rider_name = normalize_name(rider)
        if not owner_name or not rider_name:
            continue
        team = grouped.setdefault(
            owner_name,
            {
                "id": slugify(owner_name),
                "name": owner_name,
                "color": fallback_colors[len(grouped) % len(fallback_colors)],
                "budget": DEFAULT_TEAM_BUDGET,
                "riders": [],
            },
        )
        numeric_price = float(price) if isinstance(price, (int, float)) else 0.0
        numeric_points = float(points) if isinstance(points, (int, float)) else 0.0
        team["riders"].append(
            {
                "id": f"{team['id']}-{slugify(rider_name)}",
                "name": rider_name,
                "price": numeric_price,
            }
        )
        rider_totals[rider_name] = numeric_points
    teams = list(grouped.values())
    for team in teams:
        team["riders"].sort(key=lambda rider: rider_totals.get(normalize_name(rider["name"]), 0), reverse=True)
    return teams, rider_totals


def import_workbook_state() -> dict:
    workbook = load_workbook(WORKBOOK_PATH, data_only=True)
    state = {
        "meta": {
            "state_version": 2,
            "tour_id": tour_id_for("tour-de-france", 2026),
            "title": "FantaTour",
            "race_slug": "tour-de-france",
            "race_name": "Tour de France",
            "year": 2026,
            "source_workbook": WORKBOOK_PATH.name,
            "point_scale_source": WORKBOOK_PATH.name,
            "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "settings": {
            "team_budget": DEFAULT_TEAM_BUDGET,
            "target_riders_per_team": DEFAULT_TARGET_RIDERS,
            "starters_per_stage": DEFAULT_STARTERS_PER_STAGE,
            "captain_limit": default_captain_limit_for_year(2026),
        },
        "teams": [],
        "auction_entries": [],
        "stages": read_stages(workbook),
        "point_rules": read_point_rules(workbook),
        "lineups": {},
        "results": read_results(workbook),
        "result_comments": {},
        "scoring_order": {},
        "rider_seed_totals": read_rider_totals(workbook),
    }
    return state


def create_blank_tour_state(payload: dict, point_rules: list[dict] | None = None) -> dict:
    race_slug = payload.get("race_slug") or "tour-de-france"
    year = int(payload.get("year") or datetime.now().year)
    stage_count = max(1, min(int(payload.get("stage_count") or 21), 30))
    race_name = RACE_SLUGS.get(race_slug, race_slug)
    title = race_title(race_slug)
    rules = deepcopy(point_rules) if point_rules is not None else load_point_rules_for(race_slug, year)
    return {
        "meta": {
            "state_version": 2,
            "tour_id": tour_id_for(race_slug, year),
            "title": title,
            "race_slug": race_slug,
            "race_name": race_name,
            "year": year,
            "point_scale_source": point_scale_source(race_slug, year),
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        },
        "settings": {
            "team_budget": int(payload.get("team_budget") or DEFAULT_TEAM_BUDGET),
            "target_riders_per_team": int(payload.get("target_riders_per_team") or DEFAULT_TARGET_RIDERS),
            "starters_per_stage": int(payload.get("starters_per_stage") or DEFAULT_STARTERS_PER_STAGE),
            "captain_limit": int(payload.get("captain_limit") or default_captain_limit_for_year(year)),
        },
        "teams": [],
        "auction_entries": [],
        "stages": [
            {
                "id": stage_id,
                "name": f"Stage {stage_id}",
                "start_time": None,
                "end_time": None,
                "source_url": "",
                "locked": False,
            }
            for stage_id in range(1, stage_count + 1)
        ],
        "point_rules": rules,
        "lineups": {},
        "results": {},
        "result_comments": {},
        "scoring_order": {},
        "rider_seed_totals": {},
    }


def load_file_state() -> dict:
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text())
        if state.get("meta", {}).get("state_version") != 2:
            state = import_workbook_state()
            return state
        return migrate_state(state)
    return import_workbook_state()


def load_state() -> dict:
    if postgres_enabled():
        seed_postgres_from_files()
        state = load_current_state_from_postgres()
        if state is not None:
            return migrate_state(state)
        state = load_file_state()
        save_state(state)
        return state
    state = load_file_state()
    if not STATE_PATH.exists():
        save_state(state)
    return state


def migrate_state(state: dict) -> dict:
    meta = state.setdefault("meta", {})
    meta["state_version"] = 2
    race_slug = meta.get("race_slug", "tour-de-france")
    year = int(meta.get("year") or datetime.now().year)
    meta["tour_id"] = meta.get("tour_id") or tour_id_for(race_slug, year)
    meta["title"] = race_title(race_slug)
    meta["race_name"] = RACE_SLUGS.get(race_slug, race_slug)
    expected_scale = point_scale_source(race_slug, year)
    state.setdefault(
        "settings",
        {
            "team_budget": DEFAULT_TEAM_BUDGET,
            "target_riders_per_team": DEFAULT_TARGET_RIDERS,
            "starters_per_stage": DEFAULT_STARTERS_PER_STAGE,
            "captain_limit": default_captain_limit_for_year(year),
        },
    )
    state["settings"].setdefault("team_budget", DEFAULT_TEAM_BUDGET)
    state["settings"].setdefault("target_riders_per_team", DEFAULT_TARGET_RIDERS)
    state["settings"].setdefault("captain_limit", default_captain_limit_for_year(year))
    if state["settings"].get("starters_per_stage") in (None, 5):
        state["settings"]["starters_per_stage"] = DEFAULT_STARTERS_PER_STAGE
    state.setdefault("teams", [])
    state.setdefault("auction_entries", [])
    state.setdefault("stages", [])
    state.setdefault("point_rules", [])
    preserve_inferred_rules = any(str(rule.get("code", "")).upper().startswith("PTS") for rule in state.get("point_rules", []))
    if expected_scale and not preserve_inferred_rules:
        rules = load_point_rules_for(race_slug, year)
        if rules and (meta.get("point_scale_source") != expected_scale or not rules_match(state.get("point_rules", []), rules)):
            state["point_rules"] = rules
            meta["point_scale_source"] = expected_scale
    state.setdefault("lineups", {})
    state.setdefault("results", {})
    state.setdefault("result_comments", {})
    state.setdefault("scoring_order", {})
    state.setdefault("scoring_source_order", {})
    for stage in state["stages"]:
        stage.setdefault("end_time", None)
        stage.setdefault("source_url", "")
        stage.setdefault("locked", False)
    ensure_general_classifications_stage(state)
    move_general_classifications_to_stage_22(state)
    return state


def ensure_general_classifications_stage(state: dict) -> None:
    stages = state.setdefault("stages", [])
    for stage in stages:
        if str(stage.get("id")).upper() in {GENERAL_CLASSIFICATIONS_STAGE_ID, "GEN"}:
            stage["id"] = int(GENERAL_CLASSIFICATIONS_STAGE_ID)
            stage["name"] = "General Classifications"
            stage.setdefault("start_time", None)
            stage.setdefault("end_time", None)
            stage.setdefault("source_url", "")
            stage.setdefault("locked", False)
            return
    stages.append(
        {
            "id": int(GENERAL_CLASSIFICATIONS_STAGE_ID),
            "name": "General Classifications",
            "start_time": None,
            "end_time": None,
            "source_url": "",
            "locked": False,
        }
    )


def merge_stage_mapping(mapping: dict, source_key: str, target_key: str) -> None:
    if source_key not in mapping:
        return
    source = mapping.pop(source_key)
    if target_key not in mapping:
        mapping[target_key] = source
        return
    target = mapping[target_key]
    if isinstance(source, dict) and isinstance(target, dict):
        for rider, value in source.items():
            if rider not in target:
                target[rider] = value
            elif isinstance(target[rider], list) and isinstance(value, list):
                for item in value:
                    if item not in target[rider]:
                        target[rider].append(item)
            elif isinstance(target[rider], str) and isinstance(value, str):
                if value and value not in target[rider]:
                    target[rider] = "; ".join(part for part in [target[rider], value] if part)
    elif isinstance(source, list) and isinstance(target, list):
        for item in source:
            if item not in target:
                target.append(item)


def move_general_classifications_to_stage_22(state: dict) -> None:
    target_key = GENERAL_CLASSIFICATIONS_STAGE_ID
    for key in ("results", "result_comments", "scoring_order", "scoring_source_order"):
        mapping = state.setdefault(key, {})
        merge_stage_mapping(mapping, "GEN", target_key)


def save_state(state: dict) -> None:
    state = migrate_state(state)
    if postgres_enabled():
        save_current_state_to_postgres(state)
        return
    DATA_DIR.mkdir(exist_ok=True)
    TOURS_DIR.mkdir(exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False))
    tour_path(state["meta"]["tour_id"]).write_text(json.dumps(state, indent=2, ensure_ascii=False))


def save_tour_state(state: dict) -> None:
    state = migrate_state(state)
    if postgres_enabled():
        save_tour_to_postgres(state)
        return
    DATA_DIR.mkdir(exist_ok=True)
    TOURS_DIR.mkdir(exist_ok=True)
    tour_path(state["meta"]["tour_id"]).write_text(json.dumps(state, indent=2, ensure_ascii=False))


def delete_saved_tour(tour_id: str) -> None:
    if postgres_enabled():
        delete_tour_from_postgres(tour_id)
        return
    path = tour_path(tour_id)
    if path.exists():
        path.unlink()


def file_saved_tour_states() -> list[dict]:
    states = []
    for path in TOURS_DIR.glob("*.json"):
        try:
            states.append(migrate_state(json.loads(path.read_text())))
        except (OSError, json.JSONDecodeError):
            continue
    return states


def seed_postgres_from_files() -> None:
    if not postgres_enabled() or postgres_tour_count() > 0:
        return
    for state in file_saved_tour_states():
        save_tour_to_postgres(state)


def saved_tour_states() -> list[dict]:
    if postgres_enabled():
        return list_tour_states_from_postgres()
    return file_saved_tour_states()


def tour_summary(state: dict) -> dict:
    meta = state.get("meta", {})
    race_slug = meta.get("race_slug", "tour-de-france")
    year = int(meta.get("year") or datetime.now().year)
    return {
        "id": meta.get("tour_id") or tour_id_for(race_slug, year),
        "title": race_title(race_slug),
        "race_slug": race_slug,
        "race_name": RACE_SLUGS.get(race_slug, race_slug),
        "year": year,
        "label": f"{race_title(race_slug)} {year}",
        "saved_at": meta.get("saved_at") or meta.get("created_at") or meta.get("imported_at") or "",
    }


def list_tours(current: dict | None = None) -> list[dict]:
    tours = {}
    for state in saved_tour_states():
        tours[state["meta"]["tour_id"]] = tour_summary(state)
    if current is None and not postgres_enabled() and STATE_PATH.exists():
        try:
            current = migrate_state(json.loads(STATE_PATH.read_text()))
        except (OSError, json.JSONDecodeError):
            current = None
    elif current is None and postgres_enabled():
        current = load_current_state_from_postgres()
        current = migrate_state(current) if current else None
    if current is not None:
        tours[current["meta"]["tour_id"]] = tour_summary(current)
    race_order = {"vuelta-a-espana": 0, "tour-de-france": 1, "giro-d-italia": 2}
    return sorted(tours.values(), key=lambda item: (-int(item["year"]), race_order.get(item["race_slug"], 99), item["label"]))


def load_tour(tour_id: str) -> dict:
    if postgres_enabled():
        state = load_tour_from_postgres(tour_id)
        if state is None:
            raise FileNotFoundError("Grand tour not found")
        return migrate_state(state)
    path = tour_path(tour_id)
    if not path.exists():
        raise FileNotFoundError("Grand tour not found")
    return migrate_state(json.loads(path.read_text()))


def all_riders(state: dict) -> dict[str, dict]:
    riders = {}
    for team in state.get("teams", []):
        for rider in team.get("riders", []):
            key = normalize_name(rider.get("name"))
            riders[key] = {**rider, "team_id": team["id"], "team_name": team["name"], "team_color": team["color"]}
    return riders


def rule_map(state: dict) -> dict[str, float]:
    return {str(rule["code"]).upper(): float(rule.get("points") or 0) for rule in state.get("point_rules", [])}


def rules_match(current: list[dict], expected: list[dict]) -> bool:
    return rule_map({"point_rules": current}) == rule_map({"point_rules": expected})


def is_general_classifications_stage(stage_id: str) -> bool:
    return str(stage_id).upper() in {GENERAL_CLASSIFICATIONS_STAGE_ID, "GEN"}


def is_general_classification_code(code: str) -> bool:
    return str(code).upper().startswith(CLASSIFICATION_PREFIXES)


def is_assigned_points_code(code: str) -> bool:
    return str(code).upper().startswith("PTS")


def is_classification_code(stage_id: str, code: str) -> bool:
    code = code.upper()
    return is_general_classifications_stage(stage_id) or code in CLASSIFICATION_CODES or is_general_classification_code(code)


def lineup_multiplier(state: dict, team_id: str, stage_id: str, rider: str, code: str) -> float:
    if code.upper() == "RIT" or is_general_classifications_stage(stage_id) or is_assigned_points_code(code):
        return 1
    status = state.get("lineups", {}).get(team_id, {}).get(str(stage_id), {}).get(rider, "")
    status = str(status).upper()
    if status == "C":
        return 2
    if status == "X":
        return 1
    return 0


def compute_scores(state: dict) -> dict:
    if state.get("final_standings"):
        final_by_team = {slugify(row["team"]): row for row in state["final_standings"]}
        seed_totals = {normalize_name(rider): float(points or 0) for rider, points in state.get("rider_seed_totals", {}).items()}
        riders = []
        teams_by_id = {}
        for team in state.get("teams", []):
            team_riders = []
            for rider in team.get("riders", []):
                rider_name = normalize_name(rider.get("name"))
                rider_points = seed_totals.get(rider_name, 0.0)
                team_riders.append(
                    {
                        "rider": rider_name,
                        "team_id": team["id"],
                        "team_name": team["name"],
                        "team_color": team.get("color", "#3D85C6"),
                        "price": float(rider.get("price") or 0),
                        "points": rider_points,
                        "events": [],
                    }
                )
            team_total = sum(rider["points"] for rider in team_riders)
            final_row = final_by_team.get(team["id"], {})
            teams_by_id[team["id"]] = {
                "id": team["id"],
                "name": team["name"],
                "color": team.get("color", "#3D85C6"),
                "points": float(final_row.get("points") or team_total or max(0, 100 - int(final_row.get("rank", 100)))),
                "rank": int(final_row.get("rank", 999)),
                "spent": sum(float(r.get("price") or 0) for r in team.get("riders", [])),
                "rider_count": len(team.get("riders", [])),
                "budget": float(team.get("budget") or DEFAULT_TEAM_BUDGET),
            }
            riders.extend(team_riders)
        for row in state["final_standings"]:
            team_id = slugify(row["team"])
            if team_id not in teams_by_id:
                teams_by_id[team_id] = {
                    "id": team_id,
                    "name": row["team"],
                    "color": "#3D85C6",
                    "points": float(row.get("points") or max(0, 100 - int(row["rank"]))),
                    "rank": int(row["rank"]),
                    "spent": 0.0,
                    "rider_count": 0,
                    "budget": DEFAULT_TEAM_BUDGET,
                }
        return {
            "teams": sorted(teams_by_id.values(), key=lambda item: (item.get("rank", 999), -item.get("points", 0))),
            "riders": sorted(riders, key=lambda item: item["points"], reverse=True),
        }
    riders = all_riders(state)
    rules = rule_map(state)
    rider_scores = {
        rider: {
            "rider": rider,
            "team_id": info["team_id"],
            "team_name": info["team_name"],
            "team_color": info["team_color"],
            "price": info.get("price", 0),
            "points": 0.0,
            "events": [],
        }
        for rider, info in riders.items()
    }
    team_scores = {
        team["id"]: {
            "id": team["id"],
            "name": team["name"],
            "color": team["color"],
            "points": 0.0,
            "spent": sum(float(r.get("price") or 0) for r in team.get("riders", [])),
            "rider_count": len(team.get("riders", [])),
            "budget": float(team.get("budget") or state.get("settings", {}).get("team_budget", 250)),
        }
        for team in state.get("teams", [])
    }

    for stage_id, stage_results in state.get("results", {}).items():
        for rider, codes in stage_results.items():
            rider_key = normalize_name(rider)
            if rider_key not in rider_scores:
                continue
            team_id = rider_scores[rider_key]["team_id"]
            for code in codes if isinstance(codes, list) else [codes]:
                normalized_code = str(code).upper().strip()
                base = rules.get(normalized_code, 0)
                multiplier = lineup_multiplier(state, team_id, str(stage_id), rider_key, normalized_code)
                points = base * multiplier
                rider_scores[rider_key]["points"] += points
                rider_scores[rider_key]["events"].append(
                    {"stage": stage_id, "code": normalized_code, "base": base, "multiplier": multiplier, "points": points}
                )
                team_scores[team_id]["points"] += points

    return {
        "teams": sorted(team_scores.values(), key=lambda item: item["points"], reverse=True),
        "riders": sorted(rider_scores.values(), key=lambda item: item["points"], reverse=True),
    }


def with_computed(state: dict) -> dict:
    enriched = deepcopy(state)
    enriched["computed"] = compute_scores(enriched)
    enriched["admin"] = {"enabled": is_admin()}
    enriched["race_started"] = race_started(enriched)
    enriched["latest_started_stage"] = latest_started_stage(enriched)
    enriched["active_stage"] = active_stage(enriched)
    enriched["tours"] = list_tours(enriched)
    return enriched


def is_admin() -> bool:
    return bool(session.get("is_admin"))


def parse_dt(value: object) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def parse_pcs_datetime(date_text: str | None, time_text: str | None) -> str | None:
    if not date_text or not time_text:
        return None
    cleaned = re.sub(r"\s+", " ", f"{date_text} {time_text}").strip()
    for fmt in ("%d %B %Y %H:%M", "%d %b %Y %H:%M"):
        try:
            parsed = datetime.strptime(cleaned, fmt)
            return parsed.isoformat(timespec="minutes")
        except ValueError:
            continue
    return cleaned


def race_started(state: dict) -> bool:
    starts = [parse_dt(stage.get("start_time")) for stage in state.get("stages", [])]
    starts = [start for start in starts if start]
    if not starts:
        return False
    return datetime.now(timezone.utc) >= min(starts)


def latest_started_stage(state: dict) -> int | None:
    now = datetime.now(timezone.utc)
    started = []
    for stage in state.get("stages", []):
        start = parse_dt(stage.get("start_time"))
        if start and start <= now:
            started.append((start, int(stage.get("id", 0))))
    if started:
        return max(started, key=lambda item: item[0])[1]
    if state.get("stages"):
        return int(state["stages"][0].get("id", 1))
    return None


def stage_start_date(value: object) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value)
        match = re.match(r"^(\d{4}-\d{2}-\d{2})", text)
        if match:
            try:
                return date.fromisoformat(match.group(1))
            except ValueError:
                return None
        parsed = parse_dt(value)
    if not parsed:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=APP_TIMEZONE)
    return parsed.astimezone(APP_TIMEZONE).date()


def active_stage(state: dict) -> int | None:
    today = datetime.now(APP_TIMEZONE).date()
    current_or_past = []
    for stage in state.get("stages", []):
        start_day = stage_start_date(stage.get("start_time"))
        stage_id = int(stage.get("id", 0))
        if start_day and start_day <= today:
            current_or_past.append((start_day, stage_id))
    if current_or_past:
        return max(current_or_past, key=lambda item: item[0])[1]
    if state.get("stages"):
        return int(state["stages"][0].get("id", 1))
    return None


def team_signature(state: dict) -> list:
    return [
        {
            "id": team.get("id"),
            "name": team.get("name"),
            "color": team.get("color"),
            "budget": team.get("budget"),
            "riders": [
                {"id": rider.get("id"), "name": normalize_name(rider.get("name")), "price": rider.get("price")}
                for rider in team.get("riders", [])
            ],
        }
        for team in state.get("teams", [])
    ]


def protected_state_changes(old: dict, new: dict) -> list[str]:
    changes = []
    if old.get("point_rules") != new.get("point_rules"):
        changes.append("point scheme")
    if old.get("stages") != new.get("stages") or old.get("meta") != new.get("meta"):
        changes.append("race setup")
    old_settings = old.get("settings", {})
    new_settings = new.get("settings", {})
    for key in ("team_budget", "target_riders_per_team", "starters_per_stage", "captain_limit"):
        if old_settings.get(key) != new_settings.get(key):
            changes.append("race setup")
            break
    if race_started(old) and team_signature(old) != team_signature(new):
        changes.append("post-start auction roster")
    return sorted(set(changes))


def captain_limit_errors(state: dict) -> list[str]:
    errors = []
    riders = all_riders(state)
    limit = int(state.get("settings", {}).get("captain_limit") or DEFAULT_CAPTAIN_LIMIT)
    counts: dict[tuple[str, str], int] = {}
    for team_id, stages in state.get("lineups", {}).items():
        for stage_lineup in stages.values():
            for rider, status in stage_lineup.items():
                if str(status).upper() == "C":
                    key = (team_id, normalize_name(rider))
                    counts[key] = counts.get(key, 0) + 1
    for (team_id, rider), count in counts.items():
        if count > limit:
            rider_info = riders.get(rider, {})
            team_name = rider_info.get("team_name") or team_id
            errors.append(f"{rider} in {team_name} is captain {count} times; maximum is {limit}")
    return errors


def scrape_pcs_stage(race_slug: str, year: int, stage: int) -> dict:
    if race_slug not in RACE_SLUGS:
        raise ValueError("Unsupported race slug")
    url = f"https://www.procyclingstats.com/race/{race_slug}/{year}/stage-{stage}"
    response = fetch_pcs_page(url)
    soup = BeautifulSoup(response.text, "html.parser")
    strings = [text.strip() for text in soup.stripped_strings if text.strip()]

    labels = {
        "Date:": "date",
        "Start time:": "start_time",
        "Finish time:": "end_time",
        "Expected finish:": "end_time",
        "Finish": "end_time",
        "Distance:": "distance",
        "Departure:": "departure",
        "Arrival:": "arrival",
        "ProfileScore:": "profile_score",
        "Parcours type:": "parcours_type",
    }
    info = {}
    for index, value in enumerate(strings):
        if value in labels and index + 1 < len(strings):
            info[labels[value]] = strings[index + 1]

    title = soup.find("h1")
    subtitle = soup.select_one(".main h2, .page-title + div")
    info["title"] = title.get_text(" ", strip=True) if title else RACE_SLUGS[race_slug]
    if subtitle:
        info["subtitle"] = subtitle.get_text(" ", strip=True)
    info["url"] = url
    info["fetched_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return info


def fetch_pcs_page(url: str) -> requests.Response:
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        response = requests.get(url, headers=headers, timeout=15)
        if not pcs_response_blocked(response.status_code, response.text):
            response.raise_for_status()
            return response
    except requests.RequestException:
        response = None

    try:
        import ctypes
        from curl_cffi import requests as curl_requests

        ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation", mode=ctypes.RTLD_GLOBAL)
        curl_response = curl_requests.get(url, headers=headers, impersonate="chrome", timeout=20)
    except Exception as exc:
        detail = f" Direct PCS status was {response.status_code}." if response is not None else ""
        raise RuntimeError(f"PCS blocked the automated request and the browser-style fallback failed.{detail} {exc}") from exc

    if pcs_response_blocked(curl_response.status_code, curl_response.text):
        raise RuntimeError("PCS blocked the automated request. Try again later or enter the scoring manually.")
    if curl_response.status_code >= 400:
        raise RuntimeError(f"PCS returned HTTP {curl_response.status_code}")
    return SimpleNamespace(text=curl_response.text, url=str(curl_response.url), status_code=curl_response.status_code)


def pcs_response_blocked(status_code: int, text: str) -> bool:
    return status_code in {403, 429} or "Just a moment..." in text or "cf_chl" in text or "security verification" in text.lower()


def comparable_name(value: object) -> str:
    text = normalize_name(value)
    text = re.sub(r"[^A-Z0-9 ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def rider_match_variants(name: str) -> set[str]:
    comparable = comparable_name(name)
    variants = {comparable}
    tokens = comparable.split()
    if len(tokens) > 1 and len(tokens[-1]) == 1:
        variants.add(" ".join(tokens[:-1]))
    return {variant for variant in variants if variant}


def match_pcs_rider(pcs_name: str, rider_names: list[str]) -> str | None:
    pcs = comparable_name(pcs_name)
    if not pcs:
        return None
    exact = [name for name in rider_names if comparable_name(name) == pcs]
    if len(exact) == 1:
        return exact[0]
    candidates = []
    for name in rider_names:
        variants = rider_match_variants(name)
        if any(variant and (pcs.startswith(variant) or variant in pcs or pcs in variant) for variant in variants):
            candidates.append(name)
    return candidates[0] if len(set(candidates)) == 1 else None


def first_int(value: str) -> int | None:
    match = re.search(r"\b(\d+)\b", value or "")
    return int(match.group(1)) if match else None


def table_headers(table) -> list[str]:
    headers = []
    for cell in table.select("thead th"):
        headers.append(cell.get_text(" ", strip=True))
    if not headers:
        first_row = table.find("tr")
        if first_row:
            headers = [cell.get_text(" ", strip=True) for cell in first_row.find_all(["th", "td"])]
    return headers


def ranked_rider_rows(table) -> list[dict]:
    rows = []
    for row in table.find_all("tr"):
        cells = row.find_all(["td", "th"])
        if not cells:
            continue
        rank = first_int(cells[0].get_text(" ", strip=True))
        rider_links = [
            link
            for link in row.find_all("a")
            if re.search(r"(^|/)rider/", str(link.get("href", ""))) and link.get_text(" ", strip=True)
        ]
        if rank and rider_links:
            rows.append({"rank": rank, "riders": [link.get_text(" ", strip=True) for link in rider_links]})
    return rows


def rider_links_in(node) -> list[str]:
    riders = []
    for link in node.find_all("a"):
        if re.search(r"(^|/)rider/", str(link.get("href", ""))) and link.get_text(" ", strip=True):
            riders.append(link.get_text(" ", strip=True))
    return riders


def parse_pcs_startlist(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    seen = set()
    riders = []
    for rider in rider_links_in(soup):
        normalized = normalize_name(rider)
        if normalized and normalized not in seen:
            seen.add(normalized)
            riders.append(normalized)
    return riders


def surname_key(name: str) -> str:
    tokens = comparable_name(name).split()
    return tokens[0] if tokens else ""


def rider_initial(name: str) -> str:
    tokens = comparable_name(name).split()
    return tokens[1][0] if len(tokens) > 1 and tokens[1] else ""


def check_startlist_ambiguities(state: dict, race_slug: str, year: int) -> dict:
    url = f"https://www.procyclingstats.com/race/{race_slug}/{year}/startlist"
    riders = parse_pcs_startlist(fetch_pcs_page(url).text)
    by_surname: dict[str, list[str]] = {}
    for rider in riders:
        key = surname_key(rider)
        if key:
            by_surname.setdefault(key, []).append(rider)

    warnings = []
    unmatched = []
    for rider in sorted(all_riders(state)):
        tokens = comparable_name(rider).split()
        if not tokens:
            continue
        surname = tokens[0]
        candidates = by_surname.get(surname, [])
        if not candidates:
            unmatched.append({"rider": rider, "message": "Non trovato nella startlist PCS"})
            continue
        if len(candidates) > 1:
            initial = tokens[1][0] if len(tokens) > 1 and tokens[1] else ""
            narrowed = [candidate for candidate in candidates if not initial or rider_initial(candidate) == initial]
            if not initial:
                warnings.append(
                    {
                        "rider": rider,
                        "message": f"Cognome ambiguo: usa '{surname} iniziale'. Candidati PCS: {', '.join(candidates)}",
                    }
                )
            elif len(narrowed) != 1:
                warnings.append(
                    {
                        "rider": rider,
                        "message": f"Iniziale non sufficiente per disambiguare. Candidati PCS: {', '.join(candidates)}",
                    }
                )
    return {"url": url, "warnings": warnings, "unmatched": unmatched, "startlist_count": len(riders)}


def find_stage_result_table(soup: BeautifulSoup):
    for table in soup.find_all("table"):
        rows = ranked_rider_rows(table)
        headers = " ".join(table_headers(table)).upper()
        if rows and ("RIDER" in headers or "TEAM" in headers or "TIME" in headers):
            return table
    return None


def parse_pcs_stage_result_codes(html: str, rule_codes: set[str]) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    title_text = " ".join(
        [soup.title.get_text(" ", strip=True) if soup.title else ""]
        + [text.get_text(" ", strip=True) for text in soup.find_all(["h1", "h2"])]
    )
    if "TTT" in title_text.upper():
        proposals = []
        for rank, table in enumerate(soup.find_all("table"), start=1):
            code = f"CS{rank}"
            if code not in rule_codes:
                break
            for rider in rider_links_in(table):
                proposals.append({"pcs_name": rider, "code": code, "source": "team time trial", "rank": rank, "source_type": "stage"})
        if proposals:
            return proposals
    table = find_stage_result_table(soup)
    if not table:
        return []
    headers = " ".join(table_headers(table)).upper()
    rows = ranked_rider_rows(table)
    is_ttt = "TTT" in title_text.upper() or ("TEAM" in headers and "RIDER" not in headers)
    proposals = []
    for row in rows:
        code_prefix = "CS" if is_ttt and len(row["riders"]) > 1 else "C"
        code = f"{code_prefix}{row['rank']}"
        if code not in rule_codes:
            continue
        for rider in row["riders"]:
            proposals.append(
                {
                    "pcs_name": rider,
                    "code": code,
                    "source": "stage classification" if code_prefix == "C" else "team time trial",
                    "rank": row["rank"],
                    "source_type": "stage",
                }
            )
    return proposals


def section_heading_for_table(table) -> str:
    heading = table.find_previous(["h2", "h3", "h4"])
    return heading.get_text(" ", strip=True) if heading else ""


def parse_pcs_complementary_codes(html: str, rule_codes: set[str]) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    proposals = []
    seen_sources = set()
    for table in soup.find_all("table"):
        heading = section_heading_for_table(table)
        key = heading.lower()
        gpm_match = re.search(r"kom sprint\s*\((hc|\d+)\)", key)
        if gpm_match:
            category = gpm_match.group(1).upper()
            prefix = "HC" if category == "HC" else f"GPM{category}"
            source = f"KOM sprint category {category}"
        elif key.startswith("sprint |"):
            prefix = "TV"
            source = "intermediate sprint"
        elif "intermediate sprints classification" in key and "intermediate sprint" not in seen_sources:
            prefix = "TV"
            source = "intermediate sprint"
        elif "breakaway classification" in key:
            prefix = "AB"
            source = "breakaway"
        elif "most combative rider" in key:
            prefix = "COMB"
            source = "most combative rider"
        else:
            continue
        if source in {"breakaway", "most combative rider"} and source in seen_sources:
            continue
        seen_sources.add(source)
        for row in ranked_rider_rows(table):
            code = prefix if prefix == "COMB" else f"{prefix}{row['rank']}"
            if code not in rule_codes:
                continue
            for rider in row["riders"][:1]:
                source_type = "comb" if prefix == "COMB" else "complementary"
                proposals.append({"pcs_name": rider, "code": code, "source": source, "rank": row["rank"], "source_type": source_type})
    return proposals


def parse_pcs_classification_leaders(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    leaders = []
    unheaded_classifications = [
        {"new_code": "GN", "current_code": "G", "source": "general classification"},
        {"new_code": "PN", "current_code": "P", "source": "mountain classification"},
        {"new_code": "VN", "current_code": "V", "source": "points classification"},
    ]
    unheaded_index = 0
    for table in soup.find_all("table"):
        rows = ranked_rider_rows(table)
        if not rows:
            continue
        heading = section_heading_for_table(table).lower()
        headers = " ".join(table_headers(table)).upper()
        classification = None
        if "youth day classification" in heading:
            classification = {"new_code": "BN", "current_code": "B", "source": "youth day classification"}
        elif not heading and ("GC" in headers or "PREV" in headers or "TIMELAG" in headers):
            if unheaded_index < len(unheaded_classifications):
                classification = unheaded_classifications[unheaded_index]
                unheaded_index += 1
        if not classification:
            continue
        for rider in rows[0]["riders"][:1]:
            leaders.append({**classification, "pcs_name": rider, "rank": rows[0]["rank"]})
    return leaders


def parse_pcs_classification_codes(html: str, rule_codes: set[str], previous_html: str | None = None) -> list[dict]:
    previous_by_source = {
        leader["source"]: comparable_name(leader["pcs_name"])
        for leader in parse_pcs_classification_leaders(previous_html)
    } if previous_html else {}
    proposals = []
    for leader in parse_pcs_classification_leaders(html):
        previous_leader = previous_by_source.get(leader["source"])
        same_leader = previous_leader and previous_leader == comparable_name(leader["pcs_name"])
        code = leader["current_code"] if same_leader else leader["new_code"]
        if code not in rule_codes:
            continue
        proposals.append(
            {
                "pcs_name": leader["pcs_name"],
                "code": code,
                "source": leader["source"],
                "rank": leader["rank"],
                "source_type": "jersey",
            }
        )
    return proposals


def apply_scoring_proposals(state: dict, stage_id: int, proposals: list[dict], source_url: str, overwrite_stage: bool = False) -> dict:
    stage_key = str(stage_id)
    rider_names = sorted(all_riders(state).keys())
    state.setdefault("results", {}).setdefault(stage_key, {})
    state.setdefault("result_comments", {}).setdefault(stage_key, {})
    applied = []
    unmatched = []
    skipped = []
    seen = set()
    order = []
    source_order = []
    overwritten = False

    def reset_stage_once() -> None:
        nonlocal overwritten
        if overwritten or not overwrite_stage:
            return
        state.setdefault("results", {})[stage_key] = {}
        state.setdefault("result_comments", {})[stage_key] = {}
        state.setdefault("scoring_order", {}).pop(stage_key, None)
        state.setdefault("scoring_source_order", {}).pop(stage_key, None)
        overwritten = True

    for proposal in proposals:
        proposal_key = (comparable_name(proposal.get("pcs_name")), proposal.get("code"), proposal.get("source"))
        if proposal_key in seen:
            continue
        seen.add(proposal_key)
        matched = match_pcs_rider(proposal["pcs_name"], rider_names)
        if not matched:
            unmatched.append(proposal)
            continue
        reset_stage_once()
        source_type = proposal.get("source_type") or "manual"
        if matched not in order:
            order.append(matched)
        alternate_code = JERSEY_CODE_ALTERNATES.get(str(proposal["code"]).upper())
        source_order.append(
            {
                "rider": matched,
                "code": proposal["code"],
                "source_type": source_type,
                "source": proposal.get("source", ""),
                "rank": proposal.get("rank"),
                "order": len(source_order),
            }
        )
        current = state["results"][stage_key].setdefault(matched, [])
        if alternate_code in current:
            current.remove(alternate_code)
        if proposal["code"] in current:
            skipped.append({**proposal, "rider": matched, "reason": "already present"})
            continue
        current.append(proposal["code"])
        comment = state["result_comments"][stage_key].get(matched, "")
        addition = f"PCS {proposal['code']}: {proposal['source']}"
        if addition not in comment:
            state["result_comments"][stage_key][matched] = "; ".join(part for part in [comment, addition] if part)
        applied.append({**proposal, "rider": matched})
    state["meta"]["last_pcs_scoring_fetch"] = {
        "stage": stage_id,
        "url": source_url,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if order:
        state.setdefault("scoring_order", {})[stage_key] = order
    if source_order:
        existing_order = state.setdefault("scoring_source_order", {}).setdefault(stage_key, [])
        replacements = {
            (normalize_name(item["rider"]), str(item["code"]).upper()): JERSEY_CODE_ALTERNATES.get(str(item["code"]).upper())
            for item in source_order
            if JERSEY_CODE_ALTERNATES.get(str(item["code"]).upper())
        }
        existing_order[:] = [
            item
            for item in existing_order
            if not any(
                normalize_name(item.get("rider")) == rider and str(item.get("code", "")).upper() == alternate
                for (rider, _code), alternate in replacements.items()
            )
        ]
        existing_keys = {(normalize_name(item.get("rider")), str(item.get("code", "")).upper()) for item in existing_order}
        for item in sorted(source_order, key=lambda item: (SCORING_SOURCE_TYPE_ORDER.get(item["source_type"], 99), item["order"])):
            key = (normalize_name(item["rider"]), str(item["code"]).upper())
            if key not in existing_keys:
                existing_order.append(item)
                existing_keys.add(key)
    return {"applied": applied, "unmatched": unmatched, "skipped": skipped, "overwritten": overwritten}


def fetch_pcs_scoring(state: dict, race_slug: str, year: int, stage: int) -> dict:
    if race_slug not in RACE_SLUGS:
        raise ValueError("Unsupported race slug")
    rule_codes = {str(rule.get("code", "")).upper() for rule in state.get("point_rules", [])}
    stage_url = f"https://www.procyclingstats.com/race/{race_slug}/{year}/stage-{stage}"
    complementary_url = f"{stage_url}/info/complementary-results"
    proposals = []
    errors = []
    try:
        proposals.extend(parse_pcs_complementary_codes(fetch_pcs_page(complementary_url).text, rule_codes))
    except Exception as exc:
        errors.append({"url": complementary_url, "error": str(exc)})
    try:
        stage_html = fetch_pcs_page(stage_url).text
        proposals.extend(parse_pcs_stage_result_codes(stage_html, rule_codes))
        previous_html = None
        if stage > 1:
            previous_url = f"https://www.procyclingstats.com/race/{race_slug}/{year}/stage-{stage - 1}"
            try:
                previous_html = fetch_pcs_page(previous_url).text
            except Exception as exc:
                errors.append({"url": previous_url, "error": str(exc)})
        proposals.extend(parse_pcs_classification_codes(stage_html, rule_codes, previous_html))
    except Exception as exc:
        errors.append({"url": stage_url, "error": str(exc)})
    if not proposals and errors:
        raise RuntimeError("; ".join(item["error"] for item in errors))
    if not proposals:
        raise RuntimeError("PCS pages were fetched, but no supported scoring tables were found. PCS may be blocking automated requests or the page layout may have changed.")
    summary = apply_scoring_proposals(state, stage, proposals, stage_url, overwrite_stage=True)
    summary["errors"] = errors
    summary["source_urls"] = {"classification": stage_url, "complementary": complementary_url}
    summary["proposed"] = len(proposals)
    return summary


def merge_pcs_stage(state: dict, stage_id: int, info: dict) -> None:
    target = next((stage for stage in state.get("stages", []) if int(stage.get("id")) == int(stage_id)), None)
    if not target:
        target = {"id": int(stage_id), "name": f"Stage {stage_id}", "start_time": None, "end_time": None, "source_url": ""}
        state.setdefault("stages", []).append(target)
        state["stages"].sort(key=lambda item: int(item.get("id", 0)))
    target["source_url"] = info.get("url", target.get("source_url", ""))
    target["pcs"] = info
    if info.get("subtitle"):
        target["name"] = info["subtitle"]
    date = info.get("date")
    start_time = parse_pcs_datetime(date, info.get("start_time"))
    end_time = parse_pcs_datetime(date, info.get("end_time"))
    if start_time:
        target["start_time"] = start_time
    if end_time:
        target["end_time"] = end_time


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/state")
def api_state():
    state = load_state()
    return jsonify(with_computed(state))


@app.get("/api/tours")
def api_tours():
    state = load_state()
    return jsonify({"active": state.get("meta", {}).get("tour_id"), "tours": list_tours(state)})


@app.get("/api/albo")
def api_albo():
    return jsonify(read_albo_doro())


@app.post("/api/tours/select")
def api_select_tour():
    payload = request.get_json(force=True)
    tour_id = payload.get("tour_id")
    if not tour_id and payload.get("race") and payload.get("year"):
        tour_id = tour_id_for(payload["race"], int(payload["year"]))
    if not tour_id:
        return jsonify({"error": "Grand tour missing"}), 400
    try:
        state = load_tour(tour_id)
    except FileNotFoundError:
        return jsonify({"error": "Grand tour not found"}), 404
    save_state(state)
    return jsonify(with_computed(state))


@app.post("/api/state")
def api_save_state():
    incoming = request.get_json(force=True)
    required = {"meta", "settings", "teams", "stages", "point_rules", "lineups", "results"}
    if not required.issubset(incoming):
        return jsonify({"error": "State payload is missing required keys"}), 400
    incoming = migrate_state(incoming)
    old = load_state()
    protected = protected_state_changes(old, incoming)
    if protected and not is_admin():
        return jsonify({"error": f"Admin mode required for: {', '.join(protected)}"}), 403
    captain_errors = captain_limit_errors(incoming)
    if captain_errors:
        return jsonify({"error": "; ".join(captain_errors)}), 400
    incoming["meta"]["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_state(incoming)
    return jsonify(with_computed(incoming))


@app.post("/api/import-workbook")
def api_import_workbook():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    state = import_workbook_state()
    save_state(state)
    return jsonify(with_computed(state))


@app.post("/api/admin/new-tour")
def api_admin_new_tour():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    payload = request.get_json(force=True)
    state = create_blank_tour_state(payload)
    save_state(state)
    return jsonify(with_computed(state))


@app.post("/api/admin/delete-tour")
def api_admin_delete_tour():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    payload = request.get_json(silent=True) or {}
    current = load_state()
    tour_id = payload.get("tour_id") or current.get("meta", {}).get("tour_id")
    if not tour_id:
        return jsonify({"error": "Grand tour missing"}), 400
    delete_saved_tour(tour_id)
    remaining = [item for item in list_tours(None) if item["id"] != tour_id]
    if remaining:
        next_state = load_tour(remaining[0]["id"])
    else:
        next_state = create_blank_tour_state(
            {"race_slug": "tour-de-france", "year": datetime.now().year, "stage_count": 21},
        )
    save_state(next_state)
    return jsonify(with_computed(next_state))


@app.post("/api/admin/import-history")
def api_admin_import_history():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    albo = read_albo_doro()
    link_map = {tour_id_for(item["race_slug"], item["year"]): item["url"] for item in albo.get("links", [])}
    imported = []
    fetched = []
    fallbacks = []
    for edition in albo["editions"]:
        if edition["year"] >= 2026:
            continue
        source_url = link_map.get(edition["id"])
        source_edition = deepcopy(edition)
        workbook_path = download_history_workbook(edition, source_url) if source_url else None
        if workbook_path:
            state = historical_state_from_workbook(source_edition, workbook_path, source_url=source_url)
            fetched.append(edition["id"])
        else:
            fallbacks.append(edition["id"])
            state = historical_state_from_albo(source_edition, source_url=source_url)
        save_tour_state(state)
        imported.append(tour_summary(state))
    return jsonify(
        {
            "imported": imported,
            "count": len(imported),
            "fetched": fetched,
            "fallbacks": fallbacks,
            "tours": list_tours(load_state()),
        }
    )


@app.get("/api/admin/status")
def api_admin_status():
    return jsonify({"enabled": is_admin()})


@app.post("/api/admin/login")
def api_admin_login():
    password = str(request.get_json(force=True).get("password", ""))
    if not compare_digest(password, ADMIN_PASSWORD):
        return jsonify({"error": "Wrong password"}), 401
    session["is_admin"] = True
    return jsonify({"enabled": True})


@app.post("/api/admin/logout")
def api_admin_logout():
    session.pop("is_admin", None)
    return jsonify({"enabled": False})


@app.get("/api/pcs/stage")
def api_pcs_stage():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    race_slug = request.args.get("race", "tour-de-france")
    year = int(request.args.get("year", "2026"))
    stage = int(request.args.get("stage", "1"))
    try:
        return jsonify(scrape_pcs_stage(race_slug, year, stage))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


@app.post("/api/pcs/stages")
def api_pcs_stages():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    payload = request.get_json(silent=True) or {}
    state = load_state()
    race_slug = payload.get("race") or state.get("meta", {}).get("race_slug", "tour-de-france")
    year = int(payload.get("year") or state.get("meta", {}).get("year", 2026))
    stage_ids = payload.get("stages") or [stage.get("id") for stage in state.get("stages", [])]
    downloaded = []
    errors = []
    for stage_id in stage_ids:
        try:
            info = scrape_pcs_stage(race_slug, year, int(stage_id))
            merge_pcs_stage(state, int(stage_id), info)
            downloaded.append({"stage": int(stage_id), **info})
        except Exception as exc:
            errors.append({"stage": stage_id, "error": str(exc)})
    state["meta"]["race_slug"] = race_slug
    state["meta"]["race_name"] = RACE_SLUGS.get(race_slug, race_slug)
    state["meta"]["year"] = year
    state["meta"]["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_state(state)
    return jsonify({"downloaded": downloaded, "errors": errors, "state": with_computed(state)})


@app.post("/api/pcs/scoring")
def api_pcs_scoring():
    payload = request.get_json(silent=True) or {}
    state = load_state()
    race_slug = payload.get("race") or state.get("meta", {}).get("race_slug", "tour-de-france")
    year = int(payload.get("year") or state.get("meta", {}).get("year", 2026))
    stage = int(payload.get("stage") or 1)
    try:
        summary = fetch_pcs_scoring(state, race_slug, year, stage)
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502
    state["meta"]["saved_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_state(state)
    return jsonify({**summary, "state": with_computed(state)})


@app.post("/api/pcs/startlist-check")
def api_pcs_startlist_check():
    if not is_admin():
        return jsonify({"error": "Admin mode required"}), 403
    payload = request.get_json(silent=True) or {}
    state = load_state()
    race_slug = payload.get("race") or state.get("meta", {}).get("race_slug", "tour-de-france")
    year = int(payload.get("year") or state.get("meta", {}).get("year", 2026))
    try:
        return jsonify(check_startlist_ambiguities(state, race_slug, year))
    except Exception as exc:
        return jsonify({"error": str(exc)}), 502


if __name__ == "__main__":
    app.run(debug=True, port=5001, use_reloader=False)
