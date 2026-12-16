from concurrent.futures import ThreadPoolExecutor, as_completed
import pandas as pd
import requests
import streamlit as st

# --- 1. PAGE CONFIGURATION ---
st.set_page_config(
    page_title="FPL Dynamic Signal Scanner", page_icon="⚽", layout="wide"
)

st.title("⚽ FPL Custom Signal & Threshold Scanner")
st.markdown(
    "Filter live Fantasy Premier League data dynamically using official FPL stats & expected data."
)


# --- 2. LOAD LIVE FPL & FIXTURE DATA ---
@st.cache_data(ttl=3600)
def load_fpl_data():
    url_bootstrap = "https://fantasy.premierleague.com/api/bootstrap-static/"
    url_fixtures = "https://fantasy.premierleague.com/api/fixtures/"

    try:
        response_b = requests.get(url_bootstrap, timeout=15)
        response_f = requests.get(url_fixtures, timeout=15)
    except Exception:
        return None, None, None, None

    if response_b.status_code != 200 or response_f.status_code != 200:
        return None, None, None, None

    data = response_b.json()
    fixtures = response_f.json()

    players = pd.DataFrame(data["elements"])
    teams_df = pd.DataFrame(data["teams"])
    element_types = pd.DataFrame(data["element_types"])

    team_mapping = teams_df.set_index("id")["short_name"].to_dict()
    players["team_name"] = players["team"].map(team_mapping)

    position_mapping = element_types.set_index("id")["singular_name"].to_dict()
    players["position"] = players["element_type"].map(position_mapping)

    players["now_cost"] = players["now_cost"] / 10.0

    return players, fixtures, teams_df, data


with st.spinner("Connecting to live FPL data & fixture feed..."):
    df_players, fixtures, teams_df, raw_data = load_fpl_data()

if df_players is None:
    st.error("Failed to fetch live data from Fantasy Premier League API. Please try again later.")
    st.stop()


# --- DEFENSIVE METRIC BUILDER ---
def build_defensive_metric(df):
    col = "clearances_blocks_interceptions"
    if col not in df.columns:
        df[col] = 0
    df["defensive_contributions"] = pd.to_numeric(df[col], errors="coerce").fillna(0)
    return df


df_players = build_defensive_metric(df_players)


def _fetch_single_player_history(pid, num_gameweeks):
    try:
        r = requests.get(
            f"https://fantasy.premierleague.com/api/element-summary/{pid}/",
            timeout=10,
        )
        if r.status_code != 200:
            return None
        history = r.json().get("history", [])
        if not history:
            return None

        gw_groups = {}
        for match in history:
            gw = match.get("round")
            if gw:
                gw_groups.setdefault(gw, []).append(match)

        sorted_gws = sorted(gw_groups.keys())
        recent_gw_keys = sorted_gws[-num_gameweeks:]

        recent_matches = []
        for gw in recent_gw_keys:
            recent_matches.extend(gw_groups[gw])

        if not recent_matches:
            return None

        sum_mins = sum(int(g.get("minutes", 0) or 0) for g in recent_matches)
        sum_goals = sum(int(g.get("goals_scored", 0) or 0) for g in recent_matches)
        sum_assists = sum(int(g.get("assists", 0) or 0) for g in recent_matches)
        sum_gi = sum_goals + sum_assists
        sum_xg = sum(float(g.get("expected_goals", 0) or 0) for g in recent_matches)
        sum_xa = sum(float(g.get("expected_assists", 0) or 0) for g in recent_matches)
        sum_inf = sum(float(g.get("influence", 0) or 0) for g in recent_matches)
        sum_creat = sum(float(g.get("creativity", 0) or 0) for g in recent_matches)
        sum_threat = sum(float(g.get("threat", 0) or 0) for g in recent_matches)
        sum_pts = sum(int(g.get("total_points", 0) or 0) for g in recent_matches)
        sum_bps = sum(int(g.get("bps", 0) or 0) for g in recent_matches)
        sum_bonus = sum(int(g.get("bonus", 0) or 0) for g in recent_matches)
        sum_cs = sum(int(g.get("clean_sheets", 0) or 0) for g in recent_matches)

        sum_def = 0
        for g in recent_matches:
            for def_key in ["defensive_contributions", "clearances_blocks_interceptions"]:
                if def_key in g:
                    sum_def += int(g.get(def_key, 0) or 0)
                    break

        form_trend_val = 0.0
        form_status = "Stable ➡️"

        if len(recent_gw_keys) >= 4:
            last_two_gws = recent_gw_keys[-2:]
            baseline_gws = recent_gw_keys[:-2]

            last_two_matches = [m for gw in last_two_gws for m in gw_groups[gw]]
            baseline_matches = [m for gw in baseline_gws for m in gw_groups[gw]]

            def get_composite_score(matches):
                n = len(matches)
                if n == 0:
                    return 0.0
                xgi = (
                    sum(
                        float(g.get("expected_goals", 0) or 0)
                        + float(g.get("expected_assists", 0) or 0)
                        for g in matches
                    )
                    / n
                )
                threat = (sum(float(g.get("threat", 0) or 0) for g in matches) / n) / 100.0
                influence = (sum(float(g.get("influence", 0) or 0) for g in matches) / n) / 100.0
                return (influence * 0.40) + (xgi * 0.30) + (threat * 0.30)

            recent_score = get_composite_score(last_two_matches)
            baseline_score = get_composite_score(baseline_matches)
            form_trend_val = round(recent_score - baseline_score, 2)

            if form_trend_val > 0.10:
                form_status = "Surging 📈"
            elif form_trend_val < -0.10:
                form_status = "Cooling 📉"
            else:
                form_status = "Stable ➡️"

        return {
            "id": pid,
            "minutes": sum_mins,
            "total_points": sum_pts,
            "goals_scored": sum_goals,
            "assists": sum_assists,
            "goal_involvements": sum_gi,
            "expected_goals": sum_xg,
            "expected_assists": sum_xa,
            "expected_goal_involvements": sum_xg + sum_xa,
            "influence": sum_inf,
            "creativity": sum_creat,
            "threat": sum_threat,
            "bps": sum_bps,
            "bonus": sum_bonus,
            "clean_sheets": sum_cs,
            "defensive_contributions": sum_def,
            "form_trend_delta": form_trend_val,
            "form_status": form_status,
        }
    except Exception:
        return None


@st.cache_data(ttl=3600)
def fetch_rolling_data(player_ids, num_gameweeks=5, max_workers=12):
    rolling_records = []
    if not player_ids:
        return pd.DataFrame()

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(_fetch_single_player_history, pid, num_gameweeks) for pid in player_ids]
        for fut in as_completed(futures):
            rec = fut.result()
            if rec is not None:
                rolling_records.append(rec)

    if rolling_records:
        return pd.DataFrame(rolling_records)
    return pd.DataFrame()


def calculate_recent_opponent_stats(opponent_id, fixtures_list, window=5):
    if not opponent_id or pd.isna(opponent_id) or not fixtures_list:
        return 1.0, 0.0, 0.0

    opponent_id = int(opponent_id)

    opp_fixtures = [
        f for f in fixtures_list
        if (f["team_h"] == opponent_id or f["team_a"] == opponent_id) and f["finished"]
    ]

    if not opp_fixtures:
        return 1.0, 0.0, 0.0

    opp_fixtures = sorted(opp_fixtures, key=lambda x: x.get("event", 0), reverse=True)
    recent_matches = opp_fixtures[:window]

    if not recent_matches:
        return 1.0, 0.0, 0.0

    total_conceded = 0
    total_scored = 0
    for match in recent_matches:
        if match["team_h"] == opponent_id:
            total_conceded += match.get("team_a_score", 0) or 0
            total_scored += match.get("team_h_score", 0) or 0
        else:
            total_conceded += match.get("team_h_score", 0) or 0
            total_scored += match.get("team_a_score", 0) or 0

    conceded_per_match = total_conceded / len(recent_matches)
    scored_per_match = total_scored / len(recent_matches)
    vulnerability_score = conceded_per_match / 1.3

    return round(vulnerability_score, 2), round(scored_per_match, 2), round(conceded_per_match, 2)


def calculate_next_3_opponents_stats(team_id, fixtures_list, teams_df, window=3):
    if not team_id or pd.isna(team_id) or not fixtures_list:
        return 0.0, 0.0, "None"

    team_id = int(team_id)

    team_fixtures = [
        f for f in fixtures_list
        if (f["team_h"] == team_id or f["team_a"] == team_id) and not f["finished"]
    ]
    team_fixtures = sorted(team_fixtures, key=lambda x: x.get("event", 999))
    next_3_fixtures = team_fixtures[:3]

    if not next_3_fixtures:
        return 0.0, 0.0, "No fixtures"

    opp_details = []
    total_opp_scored = 0
    total_opp_conceded = 0
    count = 0

    team_short_map = teams_df.set_index("id")["short_name"].to_dict()

    for f in next_3_fixtures:
        opp_id = f["team_a"] if f["team_h"] == team_id else f["team_h"]
        opp_name = team_short_map.get(opp_id, "Unknown")
        opp_details.append(opp_name)

        opp_finished = [
            fix for fix in fixtures_list
            if (fix["team_h"] == opp_id or fix["team_a"] == opp_id) and fix["finished"]
        ]
        opp_finished = sorted(opp_finished, key=lambda x: x.get("event", 0), reverse=True)[:window]

        if opp_finished:
            scored_sum = sum(
                (fix.get("team_h_score", 0) if fix["team_h"] == opp_id else fix.get("team_a_score", 0)) or 0
                for fix in opp_finished
            )
            conceded_sum = sum(
                (fix.get("team_a_score", 0) if fix["team_h"] == opp_id else fix.get("team_h_score", 0)) or 0
                for fix in opp_finished
            )
            total_opp_scored += scored_sum / len(opp_finished)
            total_opp_conceded += conceded_sum / len(opp_finished)
            count += 1

    avg_scored = round(total_opp_scored / count, 2) if count > 0 else 0.0
    avg_conceded = round(total_opp_conceded / count, 2) if count > 0 else 0.0
    opps_str = ", ".join(opp_details)

    return avg_scored, avg_conceded, opps_str


def build_team_form_multiplier(fixtures_list, teams_df, window=5):
    multipliers = {}
    if not fixtures_list or teams_df is None or teams_df.empty:
        return multipliers

    for team_id in teams_df["id"]:
        tid = int(team_id)
        finished = [
            f for f in fixtures_list
            if (f.get("team_h") == tid or f.get("team_a") == tid) and f.get("finished")
        ]
        finished = sorted(finished, key=lambda x: x.get("event", 0), reverse=True)[:window]
        if not finished:
            multipliers[tid] = 1.0
            continue

        gd_sum = 0.0
        for match in finished:
            h_goals = float(match.get("team_h_score", 0) or 0)
            a_goals = float(match.get("team_a_score", 0) or 0)
            if match.get("team_h") == tid:
                gd_sum += (h_goals - a_goals)
            else:
                gd_sum += (a_goals - h_goals)

        avg_gd = gd_sum / len(finished)
        mult = 1.0 + (avg_gd * 0.04)
        multipliers[tid] = round(max(0.92, min(1.08, mult)), 3)

    return multipliers


def build_team_att_def_form(fixtures_list, teams_df, window=5):
    att_map = {}
    def_map = {}
    summary_map = {}
    if not fixtures_list or teams_df is None or teams_df.empty:
        return att_map, def_map, summary_map

    for team_id in teams_df["id"]:
        tid = int(team_id)
        finished = [
            f for f in fixtures_list
            if (f.get("team_h") == tid or f.get("team_a") == tid) and f.get("finished")
        ]
        finished = sorted(finished, key=lambda x: x.get("event", 0), reverse=True)[:window]
        if not finished:
            att_map[tid] = 1.3
            def_map[tid] = 1.3
            summary_map[tid] = "N/A"
            continue

        gf_sum = 0.0
        ga_sum = 0.0
        for m in finished:
            h_g = float(m.get("team_h_score", 0) or 0)
            a_g = float(m.get("team_a_score", 0) or 0)
            if m.get("team_h") == tid:
                gf_sum += h_g
                ga_sum += a_g
            else:
                gf_sum += a_g
                ga_sum += h_g

        avg_gf = round(gf_sum / len(finished), 2)
        avg_ga = round(ga_sum / len(finished), 2)
        att_map[tid] = avg_gf
        def_map[tid] = avg_ga
        summary_map[tid] = f"GF {avg_gf:.2f} | GA {avg_ga:.2f}"

    return att_map, def_map, summary_map


# --- FAVORABLE FIXTURE STACK CALCULATOR ---
def check_favorable_fixture_stack(
    team_id,
    fixtures_list,
    teams_df,
    target_team_names=["Ipswich", "IPS", "Hull", "HUL", "Coventry", "COV", "Crystal Palace", "CRY", "Fulham", "Ful", "Sunderland", "SUN", "Man Utd", "MUN"],
    horizon=4,
    threshold=2,
):
    if not team_id or pd.isna(team_id) or not fixtures_list:
        return False, 0, ""

    team_id = int(team_id)

    team_fixtures = [
        f for f in fixtures_list
        if (f["team_h"] == team_id or f["team_a"] == team_id) and not f["finished"]
    ]
    team_fixtures = sorted(team_fixtures, key=lambda x: x.get("event", 999))
    next_fixtures = team_fixtures[:horizon]

    if not next_fixtures:
        return False, 0, ""

    team_short_map = teams_df.set_index("id")["short_name"].to_dict()

    matched_count = 0
    matched_opponents = []

    for f in next_fixtures:
        opp_id = f["team_a"] if f["team_h"] == team_id else f["team_h"]
        opp_name = team_short_map.get(opp_id, "")

        if any(target.lower() in opp_name.lower() for target in target_team_names):
            matched_count += 1
            matched_opponents.append(opp_name)

    is_stacked = matched_count >= threshold
    opps_str = ", ".join(matched_opponents) if matched_opponents else "None"

    return is_stacked, matched_count, opps_str


# --- 3. SIDEBAR CONTROL PANEL ---
st.sidebar.header("🔍 Filter Parameters")

forecast_horizon_mode = st.sidebar.radio(
    "Prediction Horizon",
    options=["Next 1 GW", "Next 3 GWs (Total)"],
    index=0,
)
active_pred_col = "predicted_3gw_points" if forecast_horizon_mode == "Next 3 GWs (Total)" else "predicted_gw_points"

scope_options = ["Season Totals", "Last X Gameweeks"]
data_scope = st.sidebar.radio("Data Scope", options=scope_options)

rolling_window_size = 5
if data_scope == "Last X Gameweeks":
    rolling_window_size = st.sidebar.slider(
        "Gameweek Window Size", min_value=1, max_value=10, value=3, step=1
    )
    target_sample_mins = rolling_window_size * 90.0
else:
    target_sample_mins = 450.0

no_goals_or_assists = st.sidebar.checkbox(
    "💎 No Goals or Assists (0 G + 0 A)",
    value=False,
    help="Shows only players with 0 goals and 0 assists across the selected gameweek window / scope.",
)

positions = ["All"] + list(df_players["position"].unique())
selected_position = st.sidebar.selectbox("Position", positions)

min_p, max_p = (
    float(df_players["now_cost"].min()),
    float(df_players["now_cost"].max()),
)
max_price = st.sidebar.slider(
    "Max Price (£m)", min_value=min_p, max_value=max_p, value=max_p, step=0.1
)

st.sidebar.markdown("---")
st.sidebar.subheader("Fixture & Threshold Filters")

fixture_horizon = st.sidebar.slider(
    "Fixture Horizon (Next X Games)", min_value=1, max_value=10, value=5, step=1
)

team_fdr_map = {}
next_fdr_map = {}
next_home_map = {}
next_opponent_map = {}
team_short_name_map = teams_df.set_index("id")["short_name"].to_dict()

for team_id in teams_df["id"]:
    team_fixtures = [
        f for f in fixtures
        if (f["team_h"] == team_id or f["team_a"] == team_id) and not f["finished"]
    ]
    team_fixtures = sorted(team_fixtures, key=lambda x: x.get("event", 999))
    next_fixtures = team_fixtures[:fixture_horizon]

    if next_fixtures:
        difficulties = [
            f["team_h_difficulty"] if f["team_h"] == team_id else f["team_a_difficulty"]
            for f in next_fixtures
        ]
        team_fdr_map[team_id] = round(sum(difficulties) / len(difficulties), 2)

        first_fixture = next_fixtures[0]
        is_home = first_fixture["team_h"] == team_id
        next_home_map[team_id] = is_home
        next_fdr_map[team_id] = first_fixture["team_h_difficulty"] if is_home else first_fixture["team_a_difficulty"]
        next_opponent_map[team_id] = first_fixture["team_a"] if is_home else first_fixture["team_h"]
    else:
        team_fdr_map[team_id] = 3.0
        next_fdr_map[team_id] = 3.0
        next_home_map[team_id] = True
        next_opponent_map[team_id] = None

df_players["dynamic_fdr"] = df_players["team"].map(team_fdr_map)
df_players["next_fixture_fdr"] = df_players["team"].map(next_fdr_map)
df_players["next_fixture_is_home"] = df_players["team"].map(next_home_map)
df_players["upcoming_opponent_team_id"] = df_players["team"].map(next_opponent_map)
df_players["upcoming_opponent_name"] = df_players["upcoming_opponent_team_id"].map(team_short_name_map)

team_form_multiplier_map = build_team_form_multiplier(fixtures, teams_df, window=5)
df_players["own_team_form_mult"] = df_players["team"].map(team_form_multiplier_map).fillna(1.0)

st.sidebar.markdown("---")
st.sidebar.subheader("📊 Own Team Recent Form Filter")
team_form_gws = st.sidebar.number_input(
    "Team Form Gameweeks (Last N)",
    min_value=1,
    max_value=15,
    value=5,
    step=1,
)
min_own_team_gf = st.sidebar.number_input(
    "Min Own Team Avg Goals Scored (≥)",
    min_value=0.0,
    max_value=5.0,
    value=0.0,
    step=0.1,
    format="%.1f",
)
max_own_team_ga = st.sidebar.number_input(
    "Max Own Team Avg Goals Conceded (≤)",
    min_value=0.0,
    max_value=5.0,
    value=5.0,
    step=0.1,
    format="%.1f",
)

team_gf_map, team_ga_map, team_att_def_str_map = build_team_att_def_form(
    fixtures, teams_df, window=int(team_form_gws)
)
df_players["own_team_avg_gf"] = df_players["team"].map(team_gf_map).fillna(1.3)
df_players["own_team_avg_ga"] = df_players["team"].map(team_ga_map).fillna(1.3)
df_players["own_team_att_def_str"] = df_players["team"].map(team_att_def_str_map).fillna("N/A")

team_strength_map = {}
for _, t_row in teams_df.iterrows():
    team_strength_map[int(t_row["id"])] = {
        "attack_home": float(t_row.get("strength_attack_home", 1100) or 1100),
        "attack_away": float(t_row.get("strength_attack_away", 1100) or 1100),
        "defence_home": float(t_row.get("strength_defence_home", 1100) or 1100),
        "defence_away": float(t_row.get("strength_defence_away", 1100) or 1100),
    }

opp_stats_list = df_players.apply(
    lambda row: calculate_recent_opponent_stats(
        row.get("upcoming_opponent_team_id"), fixtures, rolling_window_size
    ),
    axis=1,
)
df_players["opponent_vulnerability"] = [x[0] for x in opp_stats_list]
df_players["opp_goals_scored_per_match"] = [x[1] for x in opp_stats_list]
df_players["opp_goals_conceded_per_match"] = [x[2] for x in opp_stats_list]

next_3_stats = df_players.apply(
    lambda row: calculate_next_3_opponents_stats(row.get("team"), fixtures, teams_df),
    axis=1,
)
df_players["next_3_opps"] = [x[2] for x in next_3_stats]
df_players["next_3_opp_goals_scored_avg"] = [x[0] for x in next_3_stats]
df_players["next_3_opp_goals_conceded_avg"] = [x[1] for x in next_3_stats]

target_teams_list = ["Ipswich", "IPS", "Hull", "HUL", "Coventry", "COV", "Crystal Palace", "CRY", "Fulham", "Ful", "Sunderland", "SUN", "Man Utd", "MUN"]
stack_stats = df_players.apply(
    lambda row: check_favorable_fixture_stack(row.get("team"), fixtures, teams_df, target_team_names=target_teams_list, horizon=4, threshold=2),
    axis=1,
)
df_players["has_fixture_stack"] = [x[0] for x in stack_stats]
df_players["stack_count"] = [x[1] for x in stack_stats]
df_players["stack_opponents"] = [x[2] for x in stack_stats]
df_players["Favorable Run Flag"] = df_players.apply(
    lambda r: f"🟢 {r['stack_count']} Target Games ({r['stack_opponents']})" if r["has_fixture_stack"] else "Standard",
    axis=1,
)

st.sidebar.markdown("---")
st.sidebar.subheader("🎯 Special Fixture Filters")
favorable_stack_only = st.sidebar.checkbox(
    "Target 2+ vs Ipswich/Hull/Coventry/Palace/Fulham in Next 4",
    value=False,
    help="Filters for players whose teams face at least 2 of these specified opponents in their next 4 fixtures.",
)

max_fdr = st.sidebar.slider(
    f"Max Next {fixture_horizon} Fixture Difficulty (FDR)",
    min_value=1.0, max_value=5.0, value=5.0, step=0.1,
)

leaky_defenses_only = st.sidebar.checkbox("🎯 Target Leaky Defenses Only (Vulnerability > 1.2)", value=False)
blunt_attacks_only = st.sidebar.checkbox("🛡️ Target Blunt Opponent Attacks Only (Opp. Goals Scored < 1.0)", value=False)
min_minutes = st.sidebar.number_input("Min Minutes Played", min_value=0, value=0, step=90)

metric_options = ["Total Accumulation", "Per 90 Rates"]
metric_mode = st.sidebar.radio("Filter Threshold Mode", options=metric_options)

st.sidebar.markdown("---")
if metric_mode == "Total Accumulation":
    min_influence = st.sidebar.number_input("Min Influence", min_value=0.0, value=0.0, step=10.0)
    min_threat = st.sidebar.number_input("Min Threat", min_value=0.0, value=0.0, step=10.0)
    min_creativity = st.sidebar.number_input("Min Creativity", min_value=0.0, value=0.0, step=10.0)
    min_xgi = st.sidebar.number_input("Min Expected Goal Involvements (xGI)", min_value=0.0, value=0.0, step=0.05)
    min_def_contrib = st.sidebar.number_input("Min Defensive Contributions", min_value=0, value=0, step=5)
    min_form = st.sidebar.number_input("Min Form", min_value=0.0, value=0.0, step=0.5)
    min_bonus = st.sidebar.number_input("Min Bonus Points", min_value=0, value=0)
    min_bps = st.sidebar.number_input("Min Total BPS", min_value=0, value=0)
else:
    min_influence = st.sidebar.number_input("Min Influence Per 90", min_value=0.0, value=0.0, step=5.0)
    min_threat = st.sidebar.number_input("Min Threat Per 90", min_value=0.0, value=0.0, step=5.0)
    min_creativity = st.sidebar.number_input("Min Creativity Per 90", min_value=0.0, value=0.0, step=5.0)
    min_xgi = st.sidebar.number_input("Min xGI Per 90", min_value=0.0, value=0.0, step=0.05)
    min_def_contrib = st.sidebar.number_input("Min Def Contrib Per 90", min_value=0.0, value=0.0, step=1.0)
    min_form = st.sidebar.number_input("Min Form", min_value=0.0, value=0.0, step=0.5)
    min_bonus = st.sidebar.number_input("Min Bonus Per 90", min_value=0.0, value=0.0, step=0.1)
    min_bps = st.sidebar.number_input("Min BPS Per 90", min_value=0.0, value=0.0, step=5.0)

numeric_cols = [
    "now_cost", "total_points", "goals_scored", "assists", "influence", "threat", "creativity",
    "selected_by_percent", "form", "expected_goals", "expected_assists",
    "expected_goal_involvements", "minutes", "dynamic_fdr", "next_fixture_fdr",
    "bps", "bonus", "clean_sheets", "defensive_contributions", "opponent_vulnerability",
    "opp_goals_scored_per_match", "opp_goals_conceded_per_match",
    "next_3_opp_goals_scored_avg", "next_3_opp_goals_conceded_avg",
    "own_team_avg_gf", "own_team_avg_ga",
]
for col in numeric_cols:
    if col in df_players.columns:
        df_players[col] = pd.to_numeric(df_players[col], errors="coerce").fillna(0)

df_players["goal_involvements"] = df_players.get("goals_scored", 0) + df_players.get("assists", 0)

if "form_status" not in df_players.columns:
    df_players["form_status"] = "Stable ➡️"
if "form_trend_delta" not in df_players.columns:
    df_players["form_trend_delta"] = 0.0

if data_scope == "Last X Gameweeks":
    with st.spinner(f"Fetching last {rolling_window_size} completed gameweeks data..."):
        ids_to_fetch = df_players[df_players["minutes"] > 0]["id"].tolist()
        rolling_df = fetch_rolling_data(ids_to_fetch, num_gameweeks=rolling_window_size)
        if not rolling_df.empty:
            df_players = df_players.merge(
                rolling_df, on="id", how="left", suffixes=("", "_rolling")
            )
            for col in [
                "minutes", "total_points", "goals_scored", "assists", "goal_involvements",
                "expected_goals", "expected_assists", "expected_goal_involvements",
                "influence", "creativity", "threat", "bps", "bonus", "clean_sheets",
                "defensive_contributions", "form_trend_delta", "form_status",
            ]:
                if col + "_rolling" in df_players.columns:
                    df_players[col] = df_players[col + "_rolling"].fillna(0)
                    df_players.drop(columns=[col + "_rolling"], inplace=True)

for c in ["minutes", "total_points", "goals_scored", "assists", "goal_involvements", "expected_goal_involvements", "bps", "bonus", "clean_sheets", "influence", "threat", "creativity"]:
    if c in df_players.columns:
        df_players[c] = pd.to_numeric(df_players[c], errors="coerce").fillna(0)


def calc_per_90(row, col_name):
    return round((row[col_name] / row["minutes"]) * 90, 2) if row["minutes"] > 0 else 0.0


df_players["points_per_90"] = df_players.apply(lambda r: calc_per_90(r, "total_points"), axis=1)
df_players["bps_per_90"] = df_players.apply(lambda r: calc_per_90(r, "bps"), axis=1)
df_players["bonus_per_90"] = df_players.apply(lambda r: calc_per_90(r, "bonus"), axis=1)
df_players["influence_per_90"] = df_players.apply(lambda r: calc_per_90(r, "influence"), axis=1)
df_players["threat_per_90"] = df_players.apply(lambda r: calc_per_90(r, "threat"), axis=1)
df_players["creativity_per_90"] = df_players.apply(lambda r: calc_per_90(r, "creativity"), axis=1)
df_players["xgi_per_90"] = df_players.apply(lambda r: calc_per_90(r, "expected_goal_involvements"), axis=1)
df_players["def_contrib_per_90"] = df_players.apply(lambda r: calc_per_90(r, "defensive_contributions"), axis=1)


# --- PREDICTIVE MODEL CALCULATION ---
def score_single_fixture(
    row,
    opp_id,
    is_home,
    fdr_val,
    opp_scored_rate,
    opp_conceded_rate,
    own_team_mult,
):
    minutes = float(row.get("minutes", 0) or 0)
    target_minutes = target_sample_mins if "target_sample_mins" in globals() else 450.0
    minutes_ratio = min(minutes / target_minutes, 1.0)

    if minutes_ratio < 0.4:
        confidence = minutes_ratio * 0.5
    elif minutes_ratio < 0.6:
        confidence = minutes_ratio * 0.8
    else:
        confidence = minutes_ratio

    pos = str(row.get("position", "")).upper()
    xgi_p90 = float(row.get("xgi_per_90", 0) or 0)
    threat_p90 = float(row.get("threat_per_90", 0) or 0) / 100.0
    influence_p90 = float(row.get("influence_per_90", 0) or 0)
    bps_p90 = float(row.get("bps_per_90", 0) or 0)

    if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"]:
        attacking_pts = (xgi_p90 * 2.9) + (threat_p90 * 1.3)
    elif pos in ["DEF", "DEFENDER"]:
        attacking_pts = (xgi_p90 * 2.1) + (threat_p90 * 0.9)
    else:
        attacking_pts = (xgi_p90 * 1.5) + (threat_p90 * 0.4)

    attacking_pts = min(attacking_pts, 6.2)

    fdr = float(fdr_val if fdr_val is not None else 3.0)
    if fdr <= 3.0:
        fdr_nudge = 1.0 + ((3.0 - fdr) * 0.05)
    else:
        fdr_nudge = 1.0 - ((fdr - 3.0) * 0.11)

    opp_level_nudge = 1.0
    if opp_id and int(opp_id) in team_strength_map:
        s = team_strength_map[int(opp_id)]
        if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"]:
            opp_def = s["defence_home"] if not is_home else s["defence_away"]
            diff = 1120.0 - opp_def
            opp_level_nudge = 1.0 + (diff / 2800.0 if diff >= 0 else diff / 1600.0)
        else:
            opp_att = s["attack_home"] if not is_home else s["attack_away"]
            diff = 1120.0 - opp_att
            opp_level_nudge = 1.0 + (diff / 2800.0 if diff >= 0 else diff / 1600.0)

    opp_level_nudge = max(0.82, min(1.08, opp_level_nudge))

    opp_scored = float(opp_scored_rate if opp_scored_rate is not None else 1.2)
    opp_conceded = float(opp_conceded_rate if opp_conceded_rate is not None else 1.2)

    if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"]:
        conceded_diff = opp_conceded - 1.3
        opp_form_nudge = 1.0 + (conceded_diff * 0.06 if conceded_diff >= 0 else conceded_diff * 0.12)
    else:
        scored_diff = 1.2 - opp_scored
        opp_form_nudge = 1.0 + (scored_diff * 0.06 if scored_diff >= 0 else scored_diff * 0.12)

    opp_form_nudge = max(0.84, min(1.08, opp_form_nudge))

    fixture_factor = max(0.62, min(1.22, fdr_nudge * opp_level_nudge * opp_form_nudge))

    cs_base = 3.5 if pos in ["GKP", "DEF", "GOALKEEPER", "DEFENDER"] else (0.8 if pos in ["MID", "MIDFIELDER"] else 0.0)
    defensive_pts = cs_base * (0.75 + 0.25 * fixture_factor) * 0.5

    influence_pts = min(influence_p90 / 28.0, 1.2)
    bps_pts = min(bps_p90 / 35.0, 1.2)
    appearance_pts = 2.0 if minutes_ratio >= 0.5 else (1.0 if minutes_ratio > 0 else 0.0)

    raw_upside = attacking_pts + defensive_pts + influence_pts + bps_pts
    pts = appearance_pts + (raw_upside * confidence * fixture_factor * own_team_mult)

    if pos in ["FWD", "MID", "FORWARD", "MIDFIELDER"] and opp_conceded >= 1.8:
        pts += 0.15
    if pos in ["DEFENDER", "DEF", "GOALKEEPER", "GKP"] and opp_scored <= 0.8:
        pts += 0.15

    return round(max(0.0, min(pts, 15.0)), 2)


def calculate_predicted_points(row):
    return score_single_fixture(
        row=row,
        opp_id=row.get("upcoming_opponent_team_id"),
        is_home=bool(row.get("next_fixture_is_home", True)),
        fdr_val=row.get("next_fixture_fdr", 3.0),
        opp_scored_rate=row.get("opp_goals_scored_per_match", 1.2),
        opp_conceded_rate=row.get("opp_goals_conceded_per_match", 1.2),
        own_team_mult=row.get("own_team_form_mult", 1.0),
    )


def calculate_next_3_gw_points(row, fixtures_list, window=5):
    team_id = row.get("team")
    if not team_id or pd.isna(team_id) or not fixtures_list:
        return 0.0, 0.0

    tid = int(team_id)
    upcoming = [
        f for f in fixtures_list
        if (f.get("team_h") == tid or f.get("team_a") == tid) and not f.get("finished")
    ]
    upcoming = sorted(upcoming, key=lambda x: x.get("event", 999))[:3]
    if not upcoming:
        return 0.0, 0.0

    own_mult = float(row.get("own_team_form_mult", 1.0) or 1.0)
    total_3gw = 0.0

    for fix in upcoming:
        is_home = fix.get("team_h") == tid
        opp_id = fix.get("team_a") if is_home else fix.get("team_h")
        fdr_val = fix.get("team_h_difficulty", 3) if is_home else fix.get("team_a_difficulty", 3)
        _, opp_scored, opp_conceded = calculate_recent_opponent_stats(opp_id, fixtures_list, window=window)

        total_3gw += score_single_fixture(
            row=row,
            opp_id=opp_id,
            is_home=is_home,
            fdr_val=fdr_val,
            opp_scored_rate=opp_scored,
            opp_conceded_rate=opp_conceded,
            own_team_mult=own_mult,
        )

    return round(total_3gw, 2), round(total_3gw / len(upcoming), 2)


df_players["predicted_gw_points"] = df_players.apply(calculate_predicted_points, axis=1)

next_3_pred = df_players.apply(
    lambda r: calculate_next_3_gw_points(r, fixtures, window=rolling_window_size),
    axis=1,
)
df_players["predicted_3gw_points"] = [x[0] for x in next_3_pred]
df_players["predicted_3gw_avg"] = [x[1] for x in next_3_pred]


# --- 4. APPLY FILTERING ---
filtered_df = df_players.copy()

if selected_position != "All":
    filtered_df = filtered_df[filtered_df["position"] == selected_position]

filtered_df = filtered_df[filtered_df["now_cost"] <= max_price]
filtered_df = filtered_df[filtered_df["dynamic_fdr"] <= max_fdr]

filtered_df = filtered_df[
    (filtered_df["own_team_avg_gf"] >= min_own_team_gf)
    & (filtered_df["own_team_avg_ga"] <= max_own_team_ga)
]

if no_goals_or_assists:
    filtered_df = filtered_df[filtered_df["goal_involvements"] == 0]

if favorable_stack_only:
    filtered_df = filtered_df[filtered_df["has_fixture_stack"] == True]

if leaky_defenses_only:
    filtered_df = filtered_df[filtered_df["opponent_vulnerability"] > 1.2]

if blunt_attacks_only:
    filtered_df = filtered_df[filtered_df["opp_goals_scored_per_match"] < 1.0]

if min_minutes > 0:
    filtered_df = filtered_df[filtered_df["minutes"] >= min_minutes]
if min_form > 0:
    filtered_df = filtered_df[filtered_df["form"] >= min_form]

if metric_mode == "Total Accumulation":
    if min_influence > 0:
        filtered_df = filtered_df[filtered_df["influence"] >= min_influence]
    if min_threat > 0:
        filtered_df = filtered_df[filtered_df["threat"] >= min_threat]
    if min_creativity > 0:
        filtered_df = filtered_df[filtered_df["creativity"] >= min_creativity]
    if min_xgi > 0:
        filtered_df = filtered_df[filtered_df["expected_goal_involvements"] >= min_xgi]
    if min_def_contrib > 0:
        filtered_df = filtered_df[filtered_df["defensive_contributions"] >= min_def_contrib]
    if "bonus" in filtered_df.columns and min_bonus > 0:
        filtered_df = filtered_df[filtered_df["bonus"] >= min_bonus]
    if "bps" in filtered_df.columns and min_bps > 0:
        filtered_df = filtered_df[filtered_df["bps"] >= min_bps]
else:
    if min_influence > 0:
        filtered_df = filtered_df[filtered_df["influence_per_90"] >= min_influence]
    if min_threat > 0:
        filtered_df = filtered_df[filtered_df["threat_per_90"] >= min_threat]
    if min_creativity > 0:
        filtered_df = filtered_df[filtered_df["creativity_per_90"] >= min_creativity]
    if min_xgi > 0:
        filtered_df = filtered_df[filtered_df["xgi_per_90"] >= min_xgi]
    if min_def_contrib > 0:
        filtered_df = filtered_df[filtered_df["def_contrib_per_90"] >= min_def_contrib]
    if min_bonus > 0:
        filtered_df = filtered_df[filtered_df["bonus_per_90"] >= min_bonus]
    if min_bps > 0:
        filtered_df = filtered_df[filtered_df["bps_per_90"] >= min_bps]

filtered_df["Player"] = filtered_df["first_name"] + " " + filtered_df["second_name"]


# --- BUY / HOLD / SELL SIGNAL BUILDER ---
def get_transfer_action(row, horizon_mode="Next 1 GW", scope="Season Totals", window_size=5):
    pred_per_gw = (
        float(row.get("predicted_3gw_points", 0.0) or 0.0) / 3.0
        if horizon_mode == "Next 3 GWs (Total)"
        else float(row.get("predicted_gw_points", 0.0) or 0.0)
    )
    trend_delta = float(row.get("form_trend_delta", 0.0) or 0.0)

    if scope == "Last X Gameweeks" and window_size > 0:
        form_val = float(row.get("total_points", 0.0) or 0.0) / float(window_size)
    else:
        form_val = float(row.get("form", 0.0) or 0.0)

    fdr_val = float(row.get("dynamic_fdr", 3.0) or 3.0)
    vuln_val = float(row.get("opponent_vulnerability", 1.0) or 1.0)
    has_stack = bool(row.get("has_fixture_stack", False))
    mins_val = float(row.get("minutes", 0.0) or 0.0)

    score = 0.0

    if trend_delta > 0.10:
        score += 0.10
    elif trend_delta < -0.10:
        score -= 0.10

    if form_val >= 5.0:
        score += 0.75
    elif form_val < 2.7:
        score -= 0.75

    # Mutually exclusive FDR tiers (no compounding)
    if fdr_val <= 2.6:
        score += 1.0
    elif fdr_val <= 2.8:
        score += 0.75
    elif fdr_val <= 3.0:
        score += 0.5
    elif fdr_val >= 3.6:
        score -= 1.0

    if vuln_val > 1.2:
        score += 0.5
    if has_stack:
        score += 0.5

    if pred_per_gw >= 5.0:
        score += 0.75
    elif pred_per_gw < 3.5:
        score -= 0.75

    min_mins_threshold = min(180.0, window_size * 45.0) if scope == "Last X Gameweeks" else 180.0
    if mins_val < min_mins_threshold:
        score -= 0.5

    if score >= 1.25:
        return "🟢 Buy"
    elif score <= -1.0:
        return "🔴 Sell"
    return "🟡 Hold"


filtered_df["transfer_action"] = filtered_df.apply(
    lambda r: get_transfer_action(
        r,
        horizon_mode=forecast_horizon_mode,
        scope=data_scope,
        window_size=rolling_window_size,
    ),
    axis=1,
)

# --- PLAYER NAME SEARCH BAR (SINGLE OR COMMA-SEPARATED SQUAD LIST) ---
player_search = st.text_input(
    "🔎 Search Player(s)",
    placeholder="Type a player name (e.g., Saka) or comma-separated names (e.g., Saka, Van Hecke, Palmer)...",
)
if player_search.strip():
    search_terms = [t.strip() for t in player_search.split(",") if t.strip()]
    if search_terms:
        mask = pd.Series(False, index=filtered_df.index)
        for term in search_terms:
            mask = mask | filtered_df["Player"].str.contains(term, case=False, na=False)
        filtered_df = filtered_df[mask]

# --- TOP KPI SUMMARY CARDS ---
if not filtered_df.empty:
    st.markdown("---")
    kpi1, kpi2, kpi3 = st.columns(3)

    top_scorer = filtered_df.sort_values(by=active_pred_col, ascending=False).iloc[0]
    kpi1.metric(
        f"🔥 Top Predicted ({forecast_horizon_mode})",
        f"{top_scorer['Player']} ({top_scorer['team_name']})",
        f"{top_scorer[active_pred_col]} pts",
    )

    budget_pool = filtered_df[filtered_df["now_cost"] <= 6.5]
    if not budget_pool.empty:
        best_budget = budget_pool.sort_values(by=active_pred_col, ascending=False).iloc[0]
        kpi2.metric(
            "💎 Top Budget Pick (≤ £6.5m)",
            f"{best_budget['Player']} (£{best_budget['now_cost']}m)",
            f"{best_budget[active_pred_col]} pts",
        )
    else:
        kpi2.metric("💎 Top Budget Pick", "None in filter", "0 pts")

    if "opponent_vulnerability" in filtered_df.columns:
        softest_def = filtered_df.sort_values(by="opponent_vulnerability", ascending=False).iloc[0]
        opp_name = softest_def["upcoming_opponent_name"] if pd.notna(softest_def["upcoming_opponent_name"]) else "Unknown"
        kpi3.metric(
            "🎯 Best Fixture Target",
            f"{softest_def['Player']} vs {opp_name}",
            f"Def. Vulnerability: {softest_def['opponent_vulnerability']}",
        )
    st.markdown("---")

desired_display_columns = [
    "Player", "transfer_action", "team_name", "position", "now_cost",
    "predicted_gw_points", "predicted_3gw_points",
    "own_team_att_def_str",
    "Favorable Run Flag", "form_status", "form_trend_delta", "opponent_vulnerability",
    "opp_goals_scored_per_match", "opp_goals_conceded_per_match", "dynamic_fdr",
    "form", "total_points", "points_per_90", "goal_involvements", "expected_goal_involvements",
    "clean_sheets", "defensive_contributions", "threat", "creativity", "influence", "bonus",
    "minutes", "selected_by_percent",
]

display_columns = [col for col in desired_display_columns if col in filtered_df.columns]
filtered_df = filtered_df.sort_values(by=[active_pred_col, "form"], ascending=[False, False]).reset_index(drop=True)

# --- 5. RENDER RESULTS ---
st.subheader(f"Matching Shortlist ({len(filtered_df)} players found — sorted by {forecast_horizon_mode})")

if not filtered_df.empty:
    renamed_df = filtered_df[display_columns].rename(
        columns={
            "transfer_action": "Verdict",
            "team_name": "Team",
            "position": "Pos",
            "now_cost": "Price (£m)",
            "predicted_gw_points": "Predicted GW Pts",
            "predicted_3gw_points": "Predicted 3-GW Pts",
            "own_team_att_def_str": f"Team Form (Last {int(team_form_gws)})",
            "Favorable Run Flag": "Fixture Stack Run",
            "form_status": "Form Trend",
            "form_trend_delta": "Trend Delta (+/-)",
            "opponent_vulnerability": "Opp. Vulnerability",
            "opp_goals_scored_per_match": "Opp. Goals Scored (Last 5)",
            "opp_goals_conceded_per_match": "Opp. Goals Conceded (Last 5)",
            "dynamic_fdr": f"Next {fixture_horizon} FDR",
            "form": "Form",
            "total_points": "Points",
            "points_per_90": "Pts/90",
            "goal_involvements": "G+A",
            "expected_goal_involvements": "xGI",
            "clean_sheets": "Clean Sheets",
            "defensive_contributions": "Def Contrib",
            "threat": "Threat",
            "creativity": "Creativity",
            "influence": "Influence",
            "bonus": "Bonus",
            "minutes": "Mins",
            "selected_by_percent": "Ownership %",
        }
    )

    event = st.dataframe(
        renamed_df,
        use_container_width=True,
        on_select="rerun",
        selection_mode="multi-row",
    )

    selected_rows = getattr(event.selection, "rows", None)
    if selected_rows is None and isinstance(event.selection, dict):
        selected_rows = event.selection.get("rows", [])
    selected_indices = selected_rows or []

    if selected_indices:
        st.markdown("---")
        st.subheader("⚔️ Head-to-Head Player Comparison")
        comparison_df = renamed_df.iloc[selected_indices]
        st.dataframe(comparison_df, use_container_width=True)

    # --- NEXT 3 OPPONENTS TABLE ---
    st.markdown("---")
    st.subheader("📅 Next 3 Opponents Scoring & Conceding Averages")
    st.markdown("This table breaks down the average goals scored and conceded by each player's **next 3 upcoming opponents** (based on their recent form).")

    next_3_display_cols = [
        "Player", "transfer_action", "team_name", "position", "now_cost",
        "next_3_opps", "next_3_opp_goals_scored_avg", "next_3_opp_goals_conceded_avg",
        "predicted_gw_points", "predicted_3gw_points", "predicted_3gw_avg",
    ]
    available_next_3_cols = [col for col in next_3_display_cols if col in filtered_df.columns]

    renamed_next_3_df = filtered_df[available_next_3_cols].rename(
        columns={
            "transfer_action": "Verdict",
            "team_name": "Team",
            "position": "Pos",
            "now_cost": "Price (£m)",
            "next_3_opps": "Next 3 Opponents",
            "next_3_opp_goals_scored_avg": "Next 3 Opp. Avg Goals Scored",
            "next_3_opp_goals_conceded_avg": "Next 3 Opp. Avg Goals Conceded",
            "predicted_gw_points": "Predicted GW Pts",
            "predicted_3gw_points": "Predicted 3-GW Pts",
            "predicted_3gw_avg": "3-GW Avg/Match",
        }
    )
    st.dataframe(renamed_next_3_df, use_container_width=True)

else:
    st.warning("No players match this exact combination of filters. Try loosening your thresholds.")
```[cite: 1]

Once you paste this into GitHub and run it, leave `Min Own Team Avg Goals Scored` at `0.0` and `Max Own Team Avg Goals Conceded` at `5.0` if you just want to inspect the new `Team Form (Last N)` column first before typing in cutoffs[cite: 1].

<FollowUp label="Want to make the conceded filter apply only to defenders and GKs?" query="Update the own-team max goals conceded filter in my updated FPL scanner so it only filters DEF and GKP players instead of all positions."/>
