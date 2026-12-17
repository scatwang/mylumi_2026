#!/usr/bin/env python3
"""
NorCal FLL 2026 BIOGLOW Championship Analysis ETL
-------------------------------------------------
Generates Championship division analytics from `data/mylumi.db`:
- Maps all 2026 BIOGLOW Challenge QTs into the 2 official NorCal Championships:
  1. NorCal Delta Sandhill Crane Classic Championship (沙丘鹤总决赛区)
  2. NorCal Bay Checkerspot Classic Championship (湾斑蝶总决赛区)
- Computes official advancement slot counts per QT (8-10:3, 11-13:4, 14-16:5, 17-18:6)
- Computes real 2026 Robot Game scores, 3-round averages, stability (spread),
  QT ranks, division ranks, NorCal overall ranks, and projected/official advancing pools
- Joins historical team profiles from `public_teams`, `scores`, and `awards`
- Exports:
  - `data/championship_analysis.json`
  - `web/championship_data.js`
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path
from statistics import median

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "mylumi.db"
OUT_JSON = BASE_DIR / "data" / "championship_analysis.json"
OUT_JS = BASE_DIR / "web" / "championship_data.js"

# Official 2026 BIOGLOW QT -> Championship mapping
# Source: NorCal Advancement to Championship - BIOGLOW Season (Nov 5, 2026)
CRANE_IDS = {302, 303, 304, 307, 312, 313, 314}
CHECKERSPOT_IDS = {301, 305, 306, 308, 309, 310, 311}

DIVISIONS = {
    "crane": {
        "key": "crane",
        "name": "NorCal Delta Sandhill Crane Classic Championship",
        "short_name": "Delta Sandhill Crane",
        "cn_name": "沙丘鹤总决赛区",
        "icon": "🦩",
        "color": "#f472b6",
        "region_desc": "旧金山 (SF) · 东湾 (Dublin/San Ramon) · 首府/中谷 (Elk Grove/Modesto)",
        "event_ids": sorted(CRANE_IDS),
    },
    "checkerspot": {
        "key": "checkerspot",
        "name": "NorCal Bay Checkerspot Classic Championship",
        "short_name": "Bay Checkerspot",
        "cn_name": "湾斑蝶总决赛区",
        "icon": "🦋",
        "color": "#38bdf8",
        "region_desc": "南湾 (San Jose/Sunnyvale) · 半岛 (San Mateo/Palo Alto/EPA) · 东湾南 (Fremont)",
        "event_ids": sorted(CHECKERSPOT_IDS),
    },
}

SCORE_BUCKETS = [
    ("400+", 400, 9999),
    ("350-399", 350, 399.99),
    ("300-349", 300, 349.99),
    ("250-299", 250, 299.99),
    ("200-249", 200, 249.99),
    ("<200", 0, 199.99),
]


def calc_advancing_slots(team_count: int) -> int:
    """Official 2026 BIOGLOW Advancement Slot Allocation Breakdown."""
    if team_count <= 0:
        return 0
    if team_count <= 10:
        return 3
    if team_count <= 13:
        return 4
    if team_count <= 16:
        return 5
    return 6


def short_event_name(name: str) -> str:
    """Extract clean short venue name from full MyLumi event title."""
    cleaned = name
    for prefix in [
        "2026 NorCal FLL Challenge BIOGLOW QT – ",
        "2026 NorCal FLL Challenge BIOGLOW QT -  ",
        "2026 NorCal FLL Challenge BIOGLOW QT  - ",
        "2026 NorCal FLL Challenge BIOGLOW QT - ",
        "2026 NorCal FLL Challenge BIOGLOW QT- ",
    ]:
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix):]
            break
    return cleaned.strip()


def score_histogram(scores_list):
    hist = []
    for label, lo, hi in SCORE_BUCKETS:
        cnt = sum(1 for s in scores_list if lo <= s <= hi)
        hist.append({"label": label, "count": cnt})
    return hist


def to_float(val):
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def to_int(val):
    if val is None or val == "":
        return None
    try:
        return int(val)
    except (ValueError, TypeError):
        return None


def safe_avg(vals):
    nums = [to_float(v) for v in vals]
    nums = [v for v in nums if v is not None]
    return round(sum(nums) / len(nums), 1) if nums else 0.0


def safe_median(vals):
    nums = [to_float(v) for v in vals]
    nums = [v for v in nums if v is not None]
    return round(float(median(nums)), 1) if nums else 0.0


def main():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()

    # 1. Load public_teams historical profiles
    public_map = {}
    for row in cur.execute("SELECT * FROM public_teams"):
        d = dict(row)
        past_names = []
        if d.get("history_past_names"):
            try:
                past_names = json.loads(d["history_past_names"])
            except Exception:
                past_names = []
        d["past_names_list"] = past_names
        public_map[d["number"]] = d

    # 2. Load historical championship appearances & past season summary per team (pre-2026)
    hist_champs = {}
    for row in cur.execute("""
        SELECT et.team_number, e.season, e.name, s.highest_score, s.ranking
        FROM event_teams et
        JOIN events e ON et.event_id = e.id
        LEFT JOIN scores s ON s.event_id = e.id AND s.team_number = et.team_number
        WHERE e.season NOT LIKE '%BIOGLOW%'
          AND (LOWER(e.name) LIKE '%champ%' OR LOWER(e.name) LIKE '%district%')
        ORDER BY e.start_time DESC
    """):
        tn = row["team_number"]
        hist_champs.setdefault(tn, []).append({
            "season": row["season"],
            "event_name": row["name"],
            "score": row["highest_score"],
            "ranking": row["ranking"],
        })

    # Pre-2026 season count & max score (strictly prior seasons so rookies vs veterans are accurate)
    prior_stats = {}
    for row in cur.execute("""
        SELECT et.team_number,
               COUNT(DISTINCT e.season) as prior_seasons,
               COUNT(DISTINCT e.id) as prior_events,
               MAX(s.highest_score) as prior_max_score,
               MIN(s.ranking) as prior_best_rank
        FROM event_teams et
        JOIN events e ON et.event_id = e.id
        LEFT JOIN scores s ON s.event_id = e.id AND s.team_number = et.team_number
        WHERE e.season NOT LIKE '%BIOGLOW%'
        GROUP BY et.team_number
    """):
        prior_stats[row["team_number"]] = dict(row)

    prior_awards = {}
    for row in cur.execute("""
        SELECT a.team_number, COUNT(*) as cnt,
               GROUP_CONCAT(DISTINCT a.award_name) as names
        FROM awards a
        JOIN events e ON a.event_id = e.id
        WHERE e.season NOT LIKE '%BIOGLOW%' AND a.team_number IS NOT NULL
        GROUP BY a.team_number
    """):
        prior_awards[row["team_number"]] = {
            "count": row["cnt"],
            "names": row["names"] or "",
        }

    # 3. Load all 2026 BIOGLOW Challenge QTs
    all_qt_ids = sorted(CRANE_IDS | CHECKERSPOT_IDS)
    placeholders = ",".join("?" for _ in all_qt_ids)
    events_rows = cur.execute(f"""
        SELECT * FROM events
        WHERE id IN ({placeholders})
        ORDER BY start_time, id
    """, all_qt_ids).fetchall()

    # Check if official advancement or awards exist yet for 2026
    official_adv_count = cur.execute(f"""
        SELECT COUNT(*) FROM event_teams
        WHERE event_id IN ({placeholders}) AND advancing_to_next_level = 1
    """, all_qt_ids).fetchone()[0]

    official_awards_count = cur.execute(f"""
        SELECT COUNT(*) FROM awards
        WHERE event_id IN ({placeholders})
    """, all_qt_ids).fetchone()[0]

    # 4. Build per-QT and per-team records
    qt_list = []
    all_teams = []

    for ev in events_rows:
        eid = ev["id"]
        div_key = "crane" if eid in CRANE_IDS else "checkerspot"
        div_meta = DIVISIONS[div_key]
        start_date = (ev["start_time"] or "")[:10]

        # Determine weekend number
        if start_date <= "2026-11-08":
            weekend = 1
        elif start_date <= "2026-11-15":
            weekend = 2
        else:
            weekend = 3

        # Fetch teams & scores for this QT
        team_rows = cur.execute("""
            SELECT et.team_number, et.team_name, et.city, et.org_name,
                   et.advancing_to_next_level, et.advancing_wait_list,
                   s.ranking, s.ordinal, s.highest_score,
                   s.round_1, s.round_2, s.round_3, s.round_4
            FROM event_teams et
            LEFT JOIN scores s ON s.event_id = et.event_id AND s.team_number = et.team_number
            WHERE et.event_id = ?
            ORDER BY COALESCE(s.ranking, 999), COALESCE(s.highest_score, -1) DESC
        """, (eid,)).fetchall()

        # Fetch awards for this QT (if published)
        ev_awards_map = {}
        for aw in cur.execute("SELECT team_number, award_name, display_name, place_number FROM awards WHERE event_id = ?", (eid,)):
            ev_awards_map.setdefault(aw["team_number"], []).append(
                aw["display_name"] or aw["award_name"]
            )

        n_teams = len(team_rows)
        slots = calc_advancing_slots(n_teams)
        scored_vals = [to_float(r["highest_score"]) for r in team_rows]
        scored_vals = [v for v in scored_vals if v is not None]
        sorted_scores = sorted(scored_vals, reverse=True)

        # Top 3 summary for QT context
        top3 = []
        for r in team_rows[:3]:
            top3.append({
                "rank": r["ranking"],
                "team_number": r["team_number"],
                "team_name": r["team_name"],
                "score": r["highest_score"],
            })

        qt_cutoff_score = sorted_scores[slots - 1] if len(sorted_scores) >= slots and slots > 0 else None
        qt_max = max(scored_vals) if scored_vals else None
        qt_avg = safe_avg(scored_vals)
        qt_median = safe_median(scored_vals)
        qt_short = short_event_name(ev["name"])

        qt_official_adv_count = sum(1 for r in team_rows if r["advancing_to_next_level"])
        qt_has_official_adv = qt_official_adv_count > 0

        qt_list.append({
            "event_id": eid,
            "name": ev["name"],
            "short_name": qt_short,
            "venue_city": ev["venue_city"] or "",
            "start_date": start_date,
            "weekend": weekend,
            "is_complete": bool(ev["is_complete"]),
            "division": div_key,
            "division_cn": div_meta["cn_name"],
            "team_count": n_teams,
            "advancing_slots": slots,
            "official_adv_published": qt_has_official_adv,
            "official_adv_count": qt_official_adv_count,
            "max_score": qt_max,
            "avg_score": qt_avg,
            "median_score": qt_median,
            "projected_cutoff_score": qt_cutoff_score,
            "count_400": sum(1 for v in scored_vals if v >= 400),
            "count_350": sum(1 for v in scored_vals if v >= 350),
            "count_300": sum(1 for v in scored_vals if v >= 300),
            "top3": top3,
        })

        for r in team_rows:
            tn = r["team_number"]
            r1 = to_float(r["round_1"])
            r2 = to_float(r["round_2"])
            r3 = to_float(r["round_3"])
            r4 = to_float(r["round_4"])
            hs = to_float(r["highest_score"])
            rounds = [x for x in [r1, r2, r3, r4] if x is not None]
            avg3 = safe_avg(rounds) if rounds else None
            spread = round(max(rounds) - min(rounds), 1) if len(rounds) >= 2 else (0.0 if len(rounds) == 1 else None)
            min_r = min(rounds) if rounds else None

            rank = to_int(r["ranking"])
            is_official_adv = bool(r["advancing_to_next_level"])
            is_waitlist = bool(r["advancing_wait_list"])

            # Advancement status: prefer official flag per QT if published; otherwise projected by RG rank
            if qt_has_official_adv:
                if is_official_adv:
                    adv_status = "official"
                elif is_waitlist:
                    adv_status = "waitlist"
                else:
                    adv_status = "none"
            else:
                if rank is not None and rank <= slots:
                    adv_status = "projected"
                elif rank is not None and rank <= slots + 2:
                    adv_status = "bubble"
                else:
                    adv_status = "outside"

            pt = public_map.get(tn, {})
            ps = prior_stats.get(tn)
            pa = prior_awards.get(tn, {"count": 0, "names": ""})
            is_veteran = bool(ps and ps["prior_seasons"] > 0)

            all_teams.append({
                "team_number": tn,
                "team_name": r["team_name"] or pt.get("name") or f"Team {tn}",
                "city": r["city"] or pt.get("city") or "",
                "org_name": r["org_name"] or pt.get("org_name") or "",
                "division": div_key,
                "division_cn": div_meta["cn_name"],
                "division_icon": div_meta["icon"],
                "event_id": eid,
                "event_short": qt_short,
                "event_date": start_date,
                "weekend": weekend,
                "qt_team_count": n_teams,
                "qt_slots": slots,
                "qt_rank": rank,
                "qt_ordinal": r["ordinal"] or "",
                "qt_max_score": qt_max,
                "qt_avg_score": qt_avg,
                "qt_cutoff_score": qt_cutoff_score,
                "qt_top3": top3,
                "highest_score": hs,
                "round_1": r1,
                "round_2": r2,
                "round_3": r3,
                "round_4": r4,
                "avg_round_score": avg3,
                "min_round_score": min_r,
                "spread": spread,
                "adv_status": adv_status,
                "official_advancing": is_official_adv,
                "awards_2026": ev_awards_map.get(tn, []),
                "is_veteran": is_veteran,
                "prior_seasons": ps["prior_seasons"] if ps else 0,
                "prior_events": ps["prior_events"] if ps else 0,
                "prior_max_score": ps["prior_max_score"] if ps else None,
                "prior_best_rank": ps["prior_best_rank"] if ps else None,
                "prior_awards_count": pa["count"],
                "prior_championships": hist_champs.get(tn, []),
                "past_names": pt.get("past_names_list", []),
                "tier": pt.get("tier") or ("新军" if not is_veteran else ""),
                "power_score": round(float(pt.get("power_score") or 0), 1),
            })

    # 5. Compute NorCal overall rank and Division rank (tied rank by highest_score)
    valid_scores = [t["highest_score"] for t in all_teams if t["highest_score"] is not None]
    total_scored = len(valid_scores)

    div_valid_scores = {
        k: [t["highest_score"] for t in all_teams if t["division"] == k and t["highest_score"] is not None]
        for k in DIVISIONS
    }

    for t in all_teams:
        hs = t["highest_score"]
        if hs is not None:
            norcal_rank = sum(1 for v in valid_scores if v > hs) + 1
            div_rank = sum(1 for v in div_valid_scores[t["division"]] if v > hs) + 1
            t["norcal_rank"] = norcal_rank
            t["norcal_percentile"] = round((1 - (norcal_rank - 1) / total_scored) * 100, 1) if total_scored else 0
            t["division_rank"] = div_rank
            t["division_total"] = len(div_valid_scores[t["division"]])
        else:
            t["norcal_rank"] = None
            t["norcal_percentile"] = None
            t["division_rank"] = None
            t["division_total"] = len(div_valid_scores[t["division"]])

    # Sort all_teams by highest_score DESC, avg_round_score DESC
    all_teams.sort(key=lambda x: (
        -(x["highest_score"] if x["highest_score"] is not None else -1),
        -(x["avg_round_score"] if x["avg_round_score"] is not None else -1),
        x["qt_rank"] if x["qt_rank"] is not None else 999,
    ))

    # 6. Compute Division Summaries
    division_summaries = {}
    for div_key, meta in DIVISIONS.items():
        div_qts = [q for q in qt_list if q["division"] == div_key]
        div_teams = [t for t in all_teams if t["division"] == div_key]
        div_scores = sorted([t["highest_score"] for t in div_teams if t["highest_score"] is not None], reverse=True)

        adv_pool = [t for t in div_teams if t["adv_status"] in ("official", "projected")]
        adv_scores = sorted([t["highest_score"] for t in adv_pool if t["highest_score"] is not None], reverse=True)
        qt_cutoffs = [q["projected_cutoff_score"] for q in div_qts if q["projected_cutoff_score"] is not None]

        veteran_cnt = sum(1 for t in div_teams if t["is_veteran"])
        adv_veteran_cnt = sum(1 for t in adv_pool if t["is_veteran"])

        division_summaries[div_key] = {
            **meta,
            "qt_count": len(div_qts),
            "total_teams": len(div_teams),
            "total_slots": sum(q["advancing_slots"] for q in div_qts),
            "max_score": div_scores[0] if div_scores else 0,
            "top5_avg": safe_avg(div_scores[:5]),
            "top10_avg": safe_avg(div_scores[:10]),
            "adv_pool_avg": safe_avg(adv_scores),
            "adv_pool_median": safe_median(adv_scores),
            "adv_pool_min": min(adv_scores) if adv_scores else 0,
            "avg_qt_cutoff": safe_avg(qt_cutoffs),
            "overall_avg": safe_avg(div_scores),
            "overall_median": safe_median(div_scores),
            "count_400": sum(1 for s in div_scores if s >= 400),
            "count_350": sum(1 for s in div_scores if s >= 350),
            "count_300": sum(1 for s in div_scores if s >= 300),
            "veteran_count": veteran_cnt,
            "rookie_count": len(div_teams) - veteran_cnt,
            "adv_veteran_count": adv_veteran_cnt,
            "adv_rookie_count": len(adv_pool) - adv_veteran_cnt,
            "histogram_all": score_histogram(div_scores),
            "histogram_adv": score_histogram(adv_scores),
            "top_teams": [
                {
                    "team_number": t["team_number"],
                    "team_name": t["team_name"],
                    "highest_score": t["highest_score"],
                    "avg_round_score": t["avg_round_score"],
                    "event_short": t["event_short"],
                    "qt_rank": t["qt_rank"],
                    "is_veteran": t["is_veteran"],
                }
                for t in div_teams[:10]
            ],
            "qts": div_qts,
        }

    # 7. Overall NorCal 2026 Summary
    all_sorted = sorted(valid_scores, reverse=True)
    p90 = all_sorted[int(len(all_sorted) * 0.10)] if all_sorted else 0
    p75 = all_sorted[int(len(all_sorted) * 0.25)] if all_sorted else 0

    official_adv_qts = sum(1 for q in qt_list if q["official_adv_published"])
    payload = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "season": "2026 - BIOGLOW (Challenge)",
        "official_advancement_published": official_adv_count > 0,
        "official_advancement_qts": official_adv_qts,
        "official_advancement_teams": official_adv_count,
        "official_awards_published": official_awards_count > 0,
        "summary": {
            "total_qts": len(qt_list),
            "completed_qts": sum(1 for q in qt_list if q["is_complete"]),
            "total_teams": len(all_teams),
            "total_slots": sum(q["advancing_slots"] for q in qt_list),
            "max_score": all_sorted[0] if all_sorted else 0,
            "max_score_team": f"#{all_teams[0]['team_number']} {all_teams[0]['team_name']}" if all_teams else "",
            "avg_score": safe_avg(all_sorted),
            "median_score": safe_median(all_sorted),
            "p90_score": p90,
            "p75_score": p75,
            "count_400": sum(1 for s in all_sorted if s >= 400),
            "count_350": sum(1 for s in all_sorted if s >= 350),
            "count_300": sum(1 for s in all_sorted if s >= 300),
        },
        "divisions": division_summaries,
        "qts": qt_list,
        "teams": all_teams,
    }

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    OUT_JS.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_JS, "w", encoding="utf-8") as f:
        f.write("// Auto-generated by analyze_championship.py\n")
        f.write("window.CHAMPIONSHIP_DATA = ")
        json.dump(payload, f, ensure_ascii=False)
        f.write(";\n")

    print(f"Generated {OUT_JSON} and {OUT_JS}")
    print(f"Total QTs: {len(qt_list)}, Total Teams: {len(all_teams)}, Total Slots: {payload['summary']['total_slots']}")
    for k, d in division_summaries.items():
        print(f"  {d['icon']} {d['cn_name']}: {d['qt_count']} QTs, {d['total_teams']} teams, {d['total_slots']} slots, "
              f"Max={d['max_score']}, Top10Avg={d['top10_avg']}, AdvPoolAvg={d['adv_pool_avg']}, AvgCutoff={d['avg_qt_cutoff']}, 400+={d['count_400']}")


if __name__ == "__main__":
    main()
